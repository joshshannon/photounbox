"""Tests for Ntfy notification configuration, filtering, hooks, and Web API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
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

from conftest import TEST_TOKEN_ENCRYPTION_KEY, make_takeout_json, save_image, write_zip


def _env(**overrides: str) -> dict[str, str]:
    base = {"TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY}
    base.update(overrides)
    return base


class _FakeHTTPResponse:
    def __init__(self, status: int = 200) -> None:
        self.status = status

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


def test_ntfy_url_config_validation_and_public_section() -> None:
    cfg_default = load_app_config(_env())
    assert cfg_default.ntfy_url == ""
    assert cfg_default.ntfy_token == ""
    assert cfg_default.ntfy_enabled is False

    cfg_valid = load_app_config(
        _env(NTFY_URL="http://ntfy/photounbox/", NTFY_TOKEN="tk_secret_ntfy_token_123")
    )
    assert cfg_valid.ntfy_url == "http://ntfy/photounbox"
    assert cfg_valid.ntfy_token == "tk_secret_ntfy_token_123"
    assert cfg_valid.ntfy_enabled is True

    # Leading "Bearer " prefix is normalized cleanly
    cfg_bearer = load_app_config(
        _env(NTFY_URL="https://ntfy.example.com/photounbox", NTFY_TOKEN="Bearer tk_prefixed_456")
    )
    assert cfg_bearer.ntfy_token == "tk_prefixed_456"

    sections = {s["id"]: s for s in cfg_valid.to_public_config_sections()}
    assert "notifications" in sections
    items_by_env = {item["env"]: item for item in sections["notifications"]["items"]}
    ntfy_item = items_by_env["NTFY_URL"]
    assert ntfy_item["value"] == "http://ntfy/photounbox"
    assert ntfy_item["is_custom"] is True

    token_item = items_by_env["NTFY_TOKEN"]
    assert token_item["value"] == "Configured"
    assert token_item["value_type"] == "secret"
    assert token_item["is_custom"] is True
    assert "tk_secret_ntfy_token_123" not in str(sections)

    with pytest.raises(ConfigError, match="http:// or https://"):
        load_app_config(_env(NTFY_URL="ntfy/photounbox"))

    with pytest.raises(ConfigError, match="topic path"):
        load_app_config(_env(NTFY_URL="http://ntfy"))

    with pytest.raises(ConfigError, match="topic path"):
        load_app_config(_env(NTFY_URL="https://ntfy.example.com/"))

    # Embedded credentials and query strings are rejected without echoing the secret
    with pytest.raises(ConfigError, match="embedded credentials") as exc_userinfo:
        load_app_config(_env(NTFY_URL="https://alice:supersecretpass@ntfy.example.com/photounbox"))
    assert "supersecretpass" not in str(exc_userinfo.value)

    with pytest.raises(ConfigError, match="embedded credentials") as exc_user_only:
        load_app_config(_env(NTFY_URL="https://tk_embedded_secret@ntfy.example.com/photounbox"))
    assert "tk_embedded_secret" not in str(exc_user_only.value)

    with pytest.raises(ConfigError, match="query parameters") as exc_query:
        load_app_config(_env(NTFY_URL="https://ntfy.example.com/photounbox?auth=tk_query_secret"))
    assert "tk_query_secret" not in str(exc_query.value)

    # Control characters / empty Bearer token rejected
    with pytest.raises(ConfigError, match="single-line"):
        load_app_config(_env(NTFY_TOKEN="tk_bad\nX-Injected: 1"))
    with pytest.raises(ConfigError, match="cannot be empty"):
        load_app_config(_env(NTFY_TOKEN="Bearer   "))


def test_should_notify_sync_finished_rules() -> None:
    empty_summary = {"batches_processed": 0, "batches_skipped": 0, "errors": 0}
    up_to_date_summary = {"batches_processed": 0, "batches_skipped": 2, "errors": 0}
    worked_summary = {"batches_processed": 1, "batches_skipped": 0, "errors": 0}
    errored_summary = {"batches_processed": 0, "batches_skipped": 0, "errors": 1}

    # Manual & CLI always notify even if 0 batches
    assert should_notify_sync_finished(trigger="manual", status="completed", summary=empty_summary)
    assert should_notify_sync_finished(trigger="manual", status="skipped", summary=empty_summary)
    assert should_notify_sync_finished(trigger="manual", status="up_to_date", summary=up_to_date_summary)
    assert should_notify_sync_finished(trigger="cli", status="skipped", summary=empty_summary)
    assert should_notify_sync_finished(trigger="cli", status="up_to_date", summary=up_to_date_summary)

    # Cron skips silent no-op runs (skipped, up_to_date, and legacy 0-batch completed)
    assert not should_notify_sync_finished(trigger="cron", status="completed", summary=empty_summary)
    assert not should_notify_sync_finished(trigger="cron", status="skipped", summary=empty_summary)
    assert not should_notify_sync_finished(
        trigger="cron", status="up_to_date", summary=up_to_date_summary
    )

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
    assert "authorization" not in headers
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


def test_ntfy_notifier_sends_bearer_token_and_redacts_errors() -> None:
    captured: list[Any] = []

    def _fake_urlopen(req: Any, timeout: float = 10.0) -> _FakeHTTPResponse:
        captured.append((req, timeout))
        return _FakeHTTPResponse(200)

    cfg = load_app_config(
        _env(
            NTFY_URL="https://ntfy.example.com/photounbox",
            NTFY_TOKEN="tk_live_secret_token_789",
            BASE_URL="https://photos.example.com",
        )
    )
    notifier = NtfyNotifier.from_config(cfg)
    with patch("photounbox.notifier.urlopen", side_effect=_fake_urlopen):
        notifier.send_test()

    assert len(captured) == 1
    req, _ = captured[0]
    headers = {k.lower(): v for k, v in req.header_items()}
    assert headers["authorization"] == "Bearer tk_live_secret_token_789"

    # Network errors must never leak NTFY_TOKEN or any accidental URL credentials
    direct_notifier = NtfyNotifier(
        "https://alice:directpass@ntfy.example.com/photounbox?auth=directquery",
        ntfy_token="tk_live_secret_token_789",
    )
    with patch("photounbox.notifier.urlopen", side_effect=URLError("timeout")):
        with pytest.raises(NotificationError) as exc_info:
            direct_notifier.send_test()
    err_text = str(exc_info.value)
    assert "tk_live_secret_token_789" not in err_text
    assert "directpass" not in err_text
    assert "directquery" not in err_text
    assert "https://ntfy.example.com/photounbox" in err_text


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

    # 1. Scheduled cron run with 0 batches -> completely silent, status='skipped'
    coordinator.run_blocking(trigger="cron", dry_run=False, local_only=True)
    assert sent == []

    # 2. Manual run with 0 batches -> notifies on finish as Skipped (no start alert)
    coordinator.run_blocking(trigger="manual", dry_run=False, local_only=True)
    assert len(sent) == 1
    assert sent[0]["title"] == "PhotoUnbox: Sync Skipped"
    assert sent[0]["priority"] == "low"
    assert "No new Takeout batches found" in sent[0]["message"]
    sent.clear()

    # 3. Scheduled cron run WITH a new batch -> sends Sync Started (low) + Sync Complete (default)
    app_config.keep_staging_zips = True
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

    # 4. Subsequent cron run (retained batch already processed -> up_to_date) -> silent again!
    coordinator.run_blocking(trigger="cron", dry_run=False, local_only=True)
    assert sent == []

    # 5. Manual run when all retained batches are already processed -> notifies Sync Up to Date
    coordinator.run_blocking(trigger="manual", dry_run=False, local_only=True)
    assert len(sent) == 1
    assert sent[0]["title"] == "PhotoUnbox: Sync Up to Date"
    assert sent[0]["priority"] == "low"
    assert "1 Takeout batch already processed" in sent[0]["message"]
    sent.clear()

    with DedupeDB(app_config.db_path) as db:
        runs = db.list_recent_runs(limit=10)
    statuses_oldest_first = [r.status for r in reversed(runs)]
    assert statuses_oldest_first == ["skipped", "skipped", "completed", "up_to_date", "up_to_date"]
    assert runs[0].summary["batches_skipped"] == 1


def test_reauth_disk_space_backup_failure_and_interrupted_notifications(
    app_config: AppConfig, tmp_path: Path
) -> None:
    app_config.ntfy_url = "http://ntfy/photounbox"
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref",
            token_uri="https://oauth2.googleapis.com/token",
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


def test_stale_export_alert_config_default_custom_and_disable() -> None:
    cfg_default = load_app_config(_env())
    assert cfg_default.stale_export_alert_days == 40

    cfg_custom = load_app_config(_env(STALE_EXPORT_ALERT_DAYS="65"))
    assert cfg_custom.stale_export_alert_days == 65
    sections = {s["id"]: s for s in cfg_custom.to_public_config_sections()}
    notif_items = {item["env"]: item for item in sections["notifications"]["items"]}
    assert notif_items["STALE_EXPORT_ALERT_DAYS"]["value"] == "65 days"
    assert notif_items["STALE_EXPORT_ALERT_DAYS"]["default_value"] == "40 days"
    assert notif_items["STALE_EXPORT_ALERT_DAYS"]["is_custom"] is True

    cfg_off = load_app_config(_env(STALE_EXPORT_ALERT_DAYS="0"))
    assert cfg_off.stale_export_alert_days == 0
    sections_off = {s["id"]: s for s in cfg_off.to_public_config_sections()}
    notif_off = {item["env"]: item for item in sections_off["notifications"]["items"]}
    assert notif_off["STALE_EXPORT_ALERT_DAYS"]["value"] == "Disabled (0)"

    with pytest.raises(ConfigError):
        load_app_config(_env(STALE_EXPORT_ALERT_DAYS="-5"))


def test_per_account_stale_export_alerts_reset_and_web_api(
    app_config: AppConfig,
) -> None:
    """Checks each enabled account independently, exposes per-account stale badges via API,
    sends one Ntfy message per stale account on each sync, and clears when a fresh batch lands."""
    app_config.ntfy_url = "http://ntfy/photounbox"
    app_config.base_url = "https://photos.example.com"
    app_config.stale_export_alert_days = 40
    app_config.data_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        # 1. alice: enabled, healthy, last export 45 days ago -> STALE + Ntfy alert
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="r1",
            enabled=True,
        )
        db.record_batch(
            "alice",
            "takeout-alice-old",
            "completed",
            {"new_imported": 10},
            processed_at=(now - timedelta(days=45)).isoformat(),
        )

        # 2. bob: enabled, healthy, never exported, connected 42 days ago -> STALE + Ntfy alert
        bob = db.upsert_account(
            name="bob",
            email="bob@example.com",
            drive_folder="Takeout",
            refresh_token="r2",
            enabled=True,
        )
        db._conn.execute(
            "UPDATE accounts SET created_at = ? WHERE id = ?",
            ((now - timedelta(days=42)).isoformat(), bob.id),
        )
        db._conn.commit()

        # 3. carol: enabled, healthy, last export 12 days ago -> FRESH (no badge, no alert)
        db.upsert_account(
            name="carol",
            email="carol@example.com",
            drive_folder="Takeout",
            refresh_token="r3",
            enabled=True,
        )
        db.record_batch(
            "carol",
            "takeout-carol-fresh",
            "completed",
            {"new_imported": 5},
            processed_at=(now - timedelta(days=12)).isoformat(),
        )

        # 4. dave: disabled, last export 90 days ago -> NOT stale (disabled)
        db.upsert_account(
            name="dave",
            email="dave@example.com",
            drive_folder="Takeout",
            refresh_token="r4",
            enabled=False,
        )
        db.record_batch(
            "dave",
            "takeout-dave-old",
            "completed",
            {"new_imported": 3},
            processed_at=(now - timedelta(days=90)).isoformat(),
        )

        # 5. eve: enabled, needs_reauth, last export 60 days ago -> stale badge in UI,
        #    but skipped for stale Ntfy (already receives urgent re-auth alerts)
        eve = db.upsert_account(
            name="eve",
            email="eve@example.com",
            drive_folder="Takeout",
            refresh_token="r5",
            enabled=True,
        )
        db.update_account_status(eve.id, status="needs_reauth", last_error="revoked")
        db.record_batch(
            "eve",
            "takeout-eve-old",
            "completed",
            {"new_imported": 2},
            processed_at=(now - timedelta(days=60)).isoformat(),
        )

    notifier = NtfyNotifier.from_config(app_config)
    sent: list[dict[str, Any]] = []
    notifier.send = lambda **kwargs: sent.append(kwargs) or True  # type: ignore[method-assign]

    def _list_batches_for_account(account: Any, **_kwargs: Any) -> list[Any]:
        if account.name == "eve":
            raise DriveAuthError("OAuth refresh token revoked")
        return []

    fetcher = MagicMock(spec=GoogleDriveFetcher)
    fetcher.list_batches.side_effect = _list_batches_for_account
    coordinator = SyncCoordinator(
        app_config,
        drive_fetcher_factory=lambda _cfg: fetcher,
        notifier=notifier,
    )
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    status_resp = client.get("/api/status").json()
    assert status_resp["config"]["stale_export_alert_days"] == 40

    accounts_by_name = {a["name"]: a for a in client.get("/api/accounts").json()["accounts"]}
    assert accounts_by_name["alice"]["stale_export"] is True
    assert accounts_by_name["alice"]["days_since_export"] == 45
    assert accounts_by_name["alice"]["last_export_at"] is not None

    assert accounts_by_name["bob"]["stale_export"] is True
    assert accounts_by_name["bob"]["days_since_export"] == 42
    assert accounts_by_name["bob"]["last_export_at"] is None

    assert accounts_by_name["carol"]["stale_export"] is False
    assert accounts_by_name["carol"]["days_since_export"] == 12

    assert accounts_by_name["dave"]["stale_export"] is False
    assert accounts_by_name["dave"]["days_since_export"] == 90

    assert accounts_by_name["eve"]["stale_export"] is True
    assert accounts_by_name["eve"]["days_since_export"] == 60

    # Triggering a scheduled cron sync emits ONE renewal message per healthy stale account
    # (alice & bob) and skips eve (which receives the urgent Re-auth Required alert instead).
    coordinator.run_blocking(trigger="cron", dry_run=False, local_only=False)
    by_title = {msg["title"]: msg for msg in sent}
    assert "PhotoUnbox: Takeout Renewal Needed (alice)" in by_title
    assert "PhotoUnbox: Takeout Renewal Needed (bob)" in by_title
    assert "PhotoUnbox: Takeout Renewal Needed (eve)" not in by_title
    assert "PhotoUnbox: Re-auth Required (eve)" in by_title
    assert "45 days" in by_title["PhotoUnbox: Takeout Renewal Needed (alice)"]["message"]
    assert "alice@example.com" in by_title["PhotoUnbox: Takeout Renewal Needed (alice)"]["message"]
    assert by_title["PhotoUnbox: Takeout Renewal Needed (alice)"]["tags"] == ["calendar"]
    assert ("Open Takeout", "https://takeout.google.com/") in by_title[
        "PhotoUnbox: Takeout Renewal Needed (alice)"
    ]["actions"]
    assert "since connecting 42 days ago" in by_title["PhotoUnbox: Takeout Renewal Needed (bob)"]["message"]
    sent.clear()

    # Running again while still stale continues reminding on every sync until resolved
    alerted_again = coordinator.check_stale_account_exports()
    assert set(alerted_again) == {"alice", "bob"}
    assert len(sent) == 2
    sent.clear()

    # When a new Takeout batch completes for alice, her stale state clears and only bob alerts
    with DedupeDB(app_config.db_path) as db:
        db.record_batch("alice", "takeout-alice-new", "completed", {"new_imported": 4})

    accounts_after = {a["name"]: a for a in client.get("/api/accounts").json()["accounts"]}
    assert accounts_after["alice"]["stale_export"] is False
    assert accounts_after["alice"]["days_since_export"] == 0

    alerted_after_alice_renewed = coordinator.check_stale_account_exports()
    assert alerted_after_alice_renewed == ["bob"]
    assert len(sent) == 1
    assert sent[0]["title"] == "PhotoUnbox: Takeout Renewal Needed (bob)"


def test_generic_webhook_config_payload_auth_masking_and_dual_delivery(
    app_config: AppConfig, tmp_path: Path, monkeypatch
) -> None:
    """WEBHOOK_URL + WEBHOOK_TOKEN support JSON alert payloads, *_FILE loading, secret masking,
    host-only error redaction, independent dual delivery with Ntfy, and /api/notifications/test."""
    import json
    from unittest.mock import patch
    from urllib.error import URLError

    from fastapi.testclient import TestClient

    from photounbox.notifier import NotificationError
    from photounbox.web_app import create_web_app

    # 1. Config parsing, *_FILE support, and embedded user:pass@ rejection
    url_file = tmp_path / "webhook_url.txt"
    url_file.write_text("https://hooks.example.com/api/webhooks/12345/secret-token-xyz\n", encoding="utf-8")
    tok_file = tmp_path / "webhook_token.txt"
    tok_file.write_text("Bearer wh_secret_987\n", encoding="utf-8")

    cfg = load_app_config(
        _env(
            WEBHOOK_URL_FILE=str(url_file),
            WEBHOOK_TOKEN_FILE=str(tok_file),
        )
    )
    assert cfg.webhook_url == "https://hooks.example.com/api/webhooks/12345/secret-token-xyz"
    assert cfg.webhook_token == "wh_secret_987"
    assert cfg.webhook_enabled is True
    assert cfg.notifications_enabled is True
    assert cfg.ntfy_enabled is False

    # Embedded user:pass@ and invalid schemes are rejected without leaking credentials
    with pytest.raises(ConfigError, match="WEBHOOK_URL"):
        load_app_config(_env(WEBHOOK_URL="https://user:supersecret@hooks.example.com/hook"))
    with pytest.raises(ConfigError, match="WEBHOOK_URL"):
        load_app_config(_env(WEBHOOK_URL="ftp://hooks.example.com/hook"))

    # 2. Both WEBHOOK_URL and WEBHOOK_TOKEN are masked in public /api/config
    app_config.ntfy_url = ""
    app_config.webhook_url = "https://hooks.example.com/api/webhooks/12345/secret-token-xyz"
    app_config.webhook_token = "wh_secret_987"
    app_config.base_url = "https://photounbox.example.com"

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    cfg_body = client.get("/api/config").json()
    assert cfg_body["ntfy_enabled"] is False
    assert cfg_body["webhook_enabled"] is True
    assert cfg_body["notifications_enabled"] is True
    assert "secret-token-xyz" not in json.dumps(cfg_body)
    assert "wh_secret_987" not in json.dumps(cfg_body)
    notif_section = {s["id"]: s for s in cfg_body["sections"]}["notifications"]
    by_env = {i["env"]: i for i in notif_section["items"]}
    assert by_env["WEBHOOK_URL"]["value"] == "Configured"
    assert by_env["WEBHOOK_URL"]["value_type"] == "secret"
    assert by_env["WEBHOOK_TOKEN"]["value"] == "Configured"

    # 3. POST /api/notifications/test sends structured JSON payload + Bearer auth to WEBHOOK_URL
    captured: list[dict[str, Any]] = []

    class _FakeResp:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=10.0):
        captured.append(
            {
                "url": req.full_url,
                "method": req.get_method(),
                "headers": {k.lower(): v for k, v in req.header_items()},
                "body": req.data.decode("utf-8"),
            }
        )
        return _FakeResp()

    with patch("photounbox.notifier.urlopen", side_effect=_fake_urlopen):
        test_resp = client.post("/api/notifications/test")
    assert test_resp.status_code == 200
    assert "secret-token-xyz" not in test_resp.text
    assert "https://hooks.example.com" in test_resp.json()["message"]

    assert len(captured) == 1
    req_info = captured[0]
    assert req_info["url"] == app_config.webhook_url
    assert req_info["method"] == "POST"
    assert req_info["headers"]["content-type"] == "application/json; charset=utf-8"
    assert req_info["headers"]["authorization"] == "Bearer wh_secret_987"
    payload = json.loads(req_info["body"])
    assert payload["app"] == "photounbox"
    assert payload["event"] == "test"
    assert payload["title"] == "PhotoUnbox: Test Notification"
    assert payload["content"].startswith("**PhotoUnbox: Test Notification**")
    assert payload["text"].startswith("PhotoUnbox: Test Notification")
    assert payload["url"] == "https://photounbox.example.com/config"
    assert payload["actions"] == [
        {"label": "Open Config", "url": "https://photounbox.example.com/config"}
    ]
    assert payload["timestamp"]

    # 4. Dual delivery (Ntfy + Webhook): failure in Ntfy does not block webhook delivery,
    #    and webhook connection errors redact secret path tokens to host-only
    captured.clear()
    dual = NtfyNotifier(
        ntfy_url="http://ntfy.local/photounbox",
        webhook_url="https://hooks.example.com/api/webhooks/12345/secret-token-xyz",
        base_url="https://photounbox.example.com",
    )

    def _fail_ntfy_pass_webhook(req, timeout=10.0):
        if "ntfy.local" in req.full_url:
            raise URLError("ntfy down")
        captured.append({"url": req.full_url, "body": json.loads(req.data.decode("utf-8"))})
        return _FakeResp()

    with patch("photounbox.notifier.urlopen", side_effect=_fail_ntfy_pass_webhook):
        ok = dual.notify_backup_failed(error_message="disk full", backup_dir="/backups")
    assert ok is True
    assert len(captured) == 1
    assert captured[0]["body"]["event"] == "backup.failed"
    assert "disk full" in captured[0]["body"]["message"]

    with patch("photounbox.notifier.urlopen", side_effect=URLError("connection refused")):
        with pytest.raises(NotificationError) as exc_info:
            dual.send_test()
    assert "secret-token-xyz" not in str(exc_info.value)
    assert "https://hooks.example.com" in str(exc_info.value)


def test_proactive_disk_and_drive_quota_alerts_cooldown_escalation_and_reset(
    app_config: AppConfig, monkeypatch
) -> None:
    """Proactive storage/Drive quota alerts deduplicate shared filesystems, enforce 24h cooldown,
    escalate warning->critical immediately, clear when healthy, and persist 0600 state."""
    from collections import namedtuple
    import os
    import shutil
    import stat

    from photounbox.coordinator import ALERT_STATE_FILENAME

    app_config.ntfy_url = "http://ntfy.local/photounbox"
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="r1",
            enabled=True,
        )
        db.upsert_account(
            name="bob",
            email="bob@example.com",
            drive_folder="Takeout",
            refresh_token="r2",
            enabled=True,
        )
        db.update_account_status(
            db.get_account_by_name("bob").id,  # type: ignore[union-attr]
            status="needs_reauth",
            last_error="revoked",
        )

    Usage = namedtuple("Usage", ["total", "used", "free"])
    disk_usage_holder = [Usage(1000 * 1024**3, 850 * 1024**3, 150 * 1024**3)]  # 85% warning
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: disk_usage_holder[0])

    quota_holder: dict[str, dict[str, Any]] = {
        "alice": {
            "limit_bytes": 100 * 1024**3,
            "usage_bytes": 84 * 1024**3,
            "free_bytes": 16 * 1024**3,
            "used_percent": 84.0,
            "status": "warning",
        }
    }

    class _FakeQuotaFetcher:
        def get_account_quota(self, account, *, db=None):
            return quota_holder[account.name]

    coordinator = SyncCoordinator(app_config)
    sent: list[dict[str, Any]] = []
    coordinator.notifier.send = lambda **kwargs: sent.append(kwargs) or True  # type: ignore[method-assign]

    t0 = datetime(2026, 9, 1, 3, 0, 0, tzinfo=timezone.utc)

    # 1. First check fires 1 deduplicated local disk warning + 1 Drive warning for alice (skips bob)
    fired_1 = coordinator.check_storage_and_quota_alerts(
        fetcher=_FakeQuotaFetcher(),  # type: ignore[arg-type]
        now_utc=t0,
    )
    assert len(fired_1) == 2
    assert any(k.startswith("disk:") for k in fired_1)
    assert "drive:alice" in fired_1
    assert "drive:bob" not in fired_1
    assert len(sent) == 2
    by_event = {m["event"]: m for m in sent}
    assert by_event["storage.disk_warning"]["priority"] == "default"
    assert "85.0%" in by_event["storage.disk_warning"]["message"]
    assert by_event["storage.drive_quota_warning"]["priority"] == "default"
    assert "84.0%" in by_event["storage.drive_quota_warning"]["message"]

    # State file persisted in /data/.alert_state.json with 0600 permissions
    state_file = app_config.data_dir / ALERT_STATE_FILENAME
    assert state_file.is_file()
    assert stat.S_IMODE(os.stat(state_file).st_mode) == 0o600

    # 2. Re-running 2 hours later at same severity is suppressed by 24h cooldown
    sent.clear()
    fired_2 = coordinator.check_storage_and_quota_alerts(
        fetcher=_FakeQuotaFetcher(),  # type: ignore[arg-type]
        now_utc=t0 + timedelta(hours=2),
    )
    assert fired_2 == []
    assert sent == []

    # 3. Escalating Drive quota from warning -> critical fires immediately even within cooldown
    quota_holder["alice"] = {
        "limit_bytes": 100 * 1024**3,
        "usage_bytes": 95 * 1024**3,
        "free_bytes": 5 * 1024**3,
        "used_percent": 95.0,
        "status": "critical",
    }
    fired_3 = coordinator.check_storage_and_quota_alerts(
        fetcher=_FakeQuotaFetcher(),  # type: ignore[arg-type]
        now_utc=t0 + timedelta(hours=3),
    )
    assert fired_3 == ["drive:alice"]
    assert len(sent) == 1
    assert sent[0]["event"] == "storage.drive_quota_warning"
    assert sent[0]["priority"] == "high"
    assert "Critical Google Drive Quota" in sent[0]["title"]

    # 4. Dropping disk usage below 80% clears cooldown state so a later spike alerts immediately
    sent.clear()
    disk_usage_holder[0] = Usage(1000 * 1024**3, 500 * 1024**3, 500 * 1024**3)  # 50% ok
    assert (
        coordinator.check_storage_and_quota_alerts(
            local_only=True,
            now_utc=t0 + timedelta(hours=4),
        )
        == []
    )
    disk_usage_holder[0] = Usage(1000 * 1024**3, 930 * 1024**3, 70 * 1024**3)  # 93% critical
    fired_4 = coordinator.check_storage_and_quota_alerts(
        local_only=True,
        now_utc=t0 + timedelta(hours=5),
    )
    assert len(fired_4) == 1 and fired_4[0].startswith("disk:")
    assert sent[0]["event"] == "storage.disk_warning"
    assert sent[0]["priority"] == "high"
