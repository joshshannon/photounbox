"""Tests for Ntfy notification configuration, filtering, hooks, and Web API."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from fastapi.testclient import TestClient
import pytest

from photounbox.config import AppConfig, ConfigError, load_app_config
from photounbox.coordinator import SyncCoordinator
from photounbox.dedupe_db import DedupeDB
from photounbox.drive_fetcher import DriveAuthError, ExportBatch, GoogleDriveFetcher
from photounbox.extractor import InsufficientDiskSpaceError
from photounbox.notifier import NotificationError, NtfyNotifier, should_notify_sync_finished
from photounbox.web_app import create_web_app

from conftest import make_takeout_json, save_image, write_zip


class _FakeHTTPResponse:
    def __init__(self, status: int = 200) -> None:
        self.status = status

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


def test_ntfy_url_config_validation_and_public_section() -> None:
    cfg_default = load_app_config({})
    assert cfg_default.ntfy_url == ""
    assert cfg_default.ntfy_enabled is False

    cfg_valid = load_app_config({"NTFY_URL": "http://ntfy/photounbox/"})
    assert cfg_valid.ntfy_url == "http://ntfy/photounbox"
    assert cfg_valid.ntfy_enabled is True

    sections = {s["id"]: s for s in cfg_valid.to_public_config_sections()}
    assert "notifications" in sections
    ntfy_item = sections["notifications"]["items"][0]
    assert ntfy_item["env"] == "NTFY_URL"
    assert ntfy_item["value"] == "http://ntfy/photounbox"
    assert ntfy_item["is_custom"] is True

    with pytest.raises(ConfigError, match="http:// or https://"):
        load_app_config({"NTFY_URL": "ntfy/photounbox"})

    with pytest.raises(ConfigError, match="topic path"):
        load_app_config({"NTFY_URL": "http://ntfy"})

    with pytest.raises(ConfigError, match="topic path"):
        load_app_config({"NTFY_URL": "https://ntfy.example.com/"})


def test_should_notify_sync_finished_rules() -> None:
    empty_summary = {"batches_processed": 0, "errors": 0}
    worked_summary = {"batches_processed": 1, "errors": 0}
    errored_summary = {"batches_processed": 0, "errors": 1}

    # Manual & CLI always notify even if 0 batches
    assert should_notify_sync_finished(trigger="manual", status="completed", summary=empty_summary)
    assert should_notify_sync_finished(trigger="cli", status="completed", summary=empty_summary)

    # Cron skips silent no-op runs
    assert not should_notify_sync_finished(trigger="cron", status="completed", summary=empty_summary)

    # Cron notifies when batches processed, errors occurred, or non-completed status
    assert should_notify_sync_finished(trigger="cron", status="completed", summary=worked_summary)
    assert should_notify_sync_finished(
        trigger="cron", status="completed_with_errors", summary=errored_summary
    )
    assert should_notify_sync_finished(trigger="cron", status="failed", summary=empty_summary)
    assert should_notify_sync_finished(trigger="cron", status="cancelled", summary=empty_summary)


def test_ntfy_notifier_sends_headers_actions_and_handles_outages() -> None:
    captured: list[Any] = []

    def _fake_urlopen(req: Any, timeout: float = 10.0) -> _FakeHTTPResponse:
        captured.append((req, timeout))
        return _FakeHTTPResponse(200)

    notifier = NtfyNotifier("http://ntfy/photounbox", base_url="https://photos.example.com")
    with patch("photounbox.notifier.urlopen", side_effect=_fake_urlopen):
        ok = notifier.notify_sync_finished(
            run_id=12,
            trigger="manual",
            dry_run=False,
            status="completed",
            summary={
                "batches_processed": 2,
                "new_imported": 150,
                "restored_missing": 3,
                "exact_dupes_skipped_same_account": 10,
                "exact_dupes_skipped_cross_account": 5,
                "phash_dupes_quarantined": 7,
                "phash_upgrades_replaced": 2,
                "metadata_warnings": 4,
                "errors": 0,
            },
            duration_seconds=125.0,
        )
    assert ok is True
    assert len(captured) == 1
    req, _ = captured[0]
    assert req.full_url == "http://ntfy/photounbox"
    assert req.get_method() == "POST"
    headers = {k.lower(): v for k, v in req.header_items()}
    assert headers["title"] == "PhotoUnbox: Sync Complete"
    assert headers["priority"] == "default"
    assert headers["tags"] == "white_check_mark"
    assert headers["click"] == "https://photos.example.com/runs"
    assert "Review Dupes (7)" in headers["actions"]
    assert "https://photos.example.com/dupes" in headers["actions"]
    body = req.data.decode("utf-8")
    assert "Imported: 150" in body
    assert "Restored missing files: 3" in body
    assert "Metadata warnings (non-fatal): 4" in body

    # Outages are swallowed for background sends, but raised on send_test()
    with patch("photounbox.notifier.urlopen", side_effect=URLError("connection refused")):
        assert notifier.send(title="Hi", message="Test") is False
        with pytest.raises(NotificationError, match="Could not reach Ntfy"):
            notifier.send_test()


def test_coordinator_cron_vs_manual_and_start_notifications(
    app_config: AppConfig, tmp_path: Path
) -> None:
    app_config.ntfy_url = "http://ntfy/photounbox"
    sent: list[dict[str, Any]] = []

    notifier = NtfyNotifier.from_config(app_config)

    def _record_send(**kwargs: Any) -> bool:
        sent.append(kwargs)
        return True

    notifier.send = _record_send  # type: ignore[method-assign]
    coordinator = SyncCoordinator(app_config, notifier=notifier)

    # 1. Scheduled cron run with 0 batches -> completely silent
    coordinator.run_blocking(trigger="cron", dry_run=False, local_only=True)
    assert sent == []

    # 2. Manual run with 0 batches -> notifies on finish (no start alert)
    coordinator.run_blocking(trigger="manual", dry_run=False, local_only=True)
    assert len(sent) == 1
    assert sent[0]["title"] == "PhotoUnbox: Sync Complete"
    assert "No new Takeout batches found" in sent[0]["message"]
    sent.clear()

    # 3. Scheduled cron run WITH a new batch -> sends Sync Started (low) + Sync Complete (default)
    ts = int(datetime(2024, 7, 4, 15, 0, 0, tzinfo=timezone.utc).timestamp())
    img_bytes = save_image(tmp_path / "fireworks.jpg", width=640, height=480, seed=51).read_bytes()
    write_zip(
        app_config.staging_dir / "alice" / "takeout-20260705T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_001.jpg": img_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_001.jpg.json": make_takeout_json(
                title="IMG_001.jpg", taken_ts=ts
            ),
        },
    )
    coordinator.run_blocking(trigger="cron", dry_run=False, local_only=True)
    assert len(sent) == 2
    assert "Sync Started" in sent[0]["title"]
    assert sent[0]["priority"] == "low"
    assert sent[1]["title"] == "PhotoUnbox: Sync Complete"
    assert "Imported: 1" in sent[1]["message"]
    sent.clear()

    # 4. Subsequent cron run (already processed) -> silent again!
    coordinator.run_blocking(trigger="cron", dry_run=False, local_only=True)
    assert sent == []


def test_reauth_disk_space_backup_failure_and_interrupted_notifications(
    app_config: AppConfig, tmp_path: Path
) -> None:
    app_config.ntfy_url = "http://ntfy/photounbox"
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            access_token="tok",
            refresh_token="ref",
            token_uri="https://oauth2.googleapis.com/token",
            token_expiry=None,
            scopes=[],
        )
        # Seed a stale orphaned 'running' row for startup recovery test
        db.start_sync_run(trigger="cron", dry_run=False, account_filter=None, local_only=False)

    sent: list[dict[str, Any]] = []
    notifier = NtfyNotifier.from_config(app_config)
    notifier.send = lambda **kwargs: sent.append(kwargs) or True  # type: ignore[method-assign]

    # 1. Startup interrupted run alert
    coordinator = SyncCoordinator(app_config, notifier=notifier)
    assert coordinator.reconcile_stale_runs() == 1
    assert len(sent) == 1
    assert sent[0]["title"] == "PhotoUnbox: Interrupted Sync Detected"
    assert sent[0]["priority"] == "high"
    sent.clear()

    # 2. Backup success -> silent; backup failure -> high-priority alert
    coordinator.run_db_backup(notify_on_failure=True)
    assert sent == []

    with patch("photounbox.coordinator.create_db_backup", side_effect=OSError("No space left on device")):
        with pytest.raises(OSError):
            coordinator.run_db_backup(notify_on_failure=True)
    assert len(sent) == 1
    assert sent[0]["title"] == "PhotoUnbox: Database Backup Failed"
    assert "No space left on device" in sent[0]["message"]
    assert sent[0]["priority"] == "high"
    sent.clear()

    # 3. Account needs_reauth alert during cron sync
    reauth_fetcher = MagicMock(spec=GoogleDriveFetcher)
    reauth_fetcher.list_batches.side_effect = DriveAuthError("OAuth refresh token expired")
    coordinator_reauth = SyncCoordinator(
        app_config,
        drive_fetcher_factory=lambda _cfg: reauth_fetcher,
        notifier=notifier,
    )
    coordinator_reauth.run_blocking(trigger="cron", dry_run=False, local_only=False)
    titles = [m["title"] for m in sent]
    assert "PhotoUnbox: Re-auth Required (alice)" in titles
    assert "PhotoUnbox: Sync Completed with Errors" in titles
    sent.clear()

    # 4. InsufficientDiskSpaceError detail surfaced in run error notification
    ts = int(datetime(2024, 8, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp())
    img_bytes = save_image(tmp_path / "disk.jpg", width=640, height=480, seed=62).read_bytes()
    write_zip(
        app_config.staging_dir / "alice" / "takeout-20260802T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_DISK.jpg": img_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_DISK.jpg.json": make_takeout_json(
                title="IMG_DISK.jpg", taken_ts=ts
            ),
        },
    )
    with patch(
        "photounbox.pipeline.extract_batch_zips",
        side_effect=InsufficientDiskSpaceError("Need 500.0 GB free on /staging, only 20.0 GB available"),
    ):
        coordinator.run_blocking(trigger="cron", dry_run=False, local_only=True)
    finished_msgs = [m for m in sent if "Errors" in m["title"]]
    assert len(finished_msgs) == 1
    assert "Need 500.0 GB free on /staging" in finished_msgs[0]["message"]
    assert finished_msgs[0]["priority"] == "high"


def test_web_api_config_and_test_notification_endpoint(app_config: AppConfig) -> None:
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path):
        pass

    # Disabled NTFY_URL -> /api/notifications/test returns 400
    app_disabled = create_web_app(app_config, SyncCoordinator(app_config))
    client_disabled = TestClient(app_disabled)
    cfg_resp = client_disabled.get("/api/config")
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["ntfy_enabled"] is False
    test_disabled = client_disabled.post("/api/notifications/test")
    assert test_disabled.status_code == 400

    # Enabled NTFY_URL -> 200 on success, 502 on failure
    app_config.ntfy_url = "http://ntfy/photounbox"
    app_enabled = create_web_app(app_config, SyncCoordinator(app_config))
    client_enabled = TestClient(app_enabled)
    cfg_resp2 = client_enabled.get("/api/config")
    assert cfg_resp2.status_code == 200
    assert cfg_resp2.json()["ntfy_enabled"] is True

    with patch("photounbox.notifier.urlopen", return_value=_FakeHTTPResponse(200)):
        ok_resp = client_enabled.post("/api/notifications/test")
        assert ok_resp.status_code == 200
        assert ok_resp.json()["ok"] is True

    with patch("photounbox.notifier.urlopen", side_effect=URLError("unreachable")):
        fail_resp = client_enabled.post("/api/notifications/test")
        assert fail_resp.status_code == 502
        assert "unreachable" in fail_resp.json()["detail"]
