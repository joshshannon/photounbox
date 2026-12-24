"""Tests for multi-account configuration, scheduler cron parsing, and failure isolation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from gphotos_takeout_sync.config import (
    AccountConfig,
    AppConfig,
    ConfigError,
    load_accounts,
    load_app_config,
)
from gphotos_takeout_sync.drive_fetcher import (
    DriveFetchError,
    ExportBatch,
    RcloneDriveFetcher,
    RemoteZipFile,
    parse_takeout_zip_name,
)
from gphotos_takeout_sync.pipeline import SyncPipeline
from gphotos_takeout_sync.scheduler import next_cron_time, parse_cron

from conftest import make_takeout_json, save_image, write_zip


def test_load_accounts_valid_and_enabled_flags(tmp_path: Path) -> None:
    cfg = tmp_path / "accounts.yaml"
    cfg.write_text(
        """
accounts:
  - name: "alice"
    remote: "gdrive_alice"
    path: "Takeout"
    enabled: true
  - name: "bob"
    remote: "gdrive_bob"
    path: "Takeout/Photos"
    enabled: false
""",
        encoding="utf-8",
    )
    accounts = load_accounts(cfg)
    assert len(accounts) == 2
    assert accounts[0] == AccountConfig(name="alice", remote="gdrive_alice", path="Takeout", enabled=True)
    assert accounts[1] == AccountConfig(name="bob", remote="gdrive_bob", path="Takeout/Photos", enabled=False)


def test_load_accounts_rejects_duplicate_names(tmp_path: Path) -> None:
    cfg = tmp_path / "accounts.yaml"
    cfg.write_text(
        """
accounts:
  - name: "dup"
    remote: "r1"
  - name: "dup"
    remote: "r2"
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="Duplicate account name"):
        load_accounts(cfg)


def test_load_app_config_env_parsing() -> None:
    cfg = load_app_config(
        {
            "DRY_RUN": "true",
            "DELETE_FROM_DRIVE": "false",
            "ENABLE_PHASH_DEDUPE": "true",
            "PHASH_THRESHOLD": "6",
            "PHASH_WINDOW_HOURS": "48",
            "PUID": "1001",
            "PGID": "1002",
            "TZ": "America/New_York",
        }
    )
    assert cfg.dry_run is True
    assert cfg.delete_from_drive is False
    assert cfg.phash_threshold == 6
    assert cfg.phash_window_hours == 48
    assert cfg.puid == 1001
    assert cfg.pgid == 1002
    assert cfg.tz == "America/New_York"


def test_parse_takeout_zip_name_formats() -> None:
    assert parse_takeout_zip_name("takeout-20260301T080015Z-001.zip") == (
        "takeout-20260301T080015Z",
        1,
    )
    assert parse_takeout_zip_name("takeout-20260301T080015Z-3-002.zip") == (
        "takeout-20260301T080015Z-3",
        2,
    )
    assert parse_takeout_zip_name("manual_archive.zip") == ("manual_archive", None)


def test_cron_schedule_next_time() -> None:
    tz = ZoneInfo("America/New_York")
    after = datetime(2026, 3, 10, 2, 45, 0, tzinfo=tz)
    nxt = next_cron_time("0 3 * * *", after)
    assert nxt == datetime(2026, 3, 10, 3, 0, 0, tzinfo=tz)

    # Invalid 4-field cron rejected
    with pytest.raises(ConfigError):
        parse_cron("0 3 * *")


class _FailingOneAccountFetcher(RcloneDriveFetcher):
    """Simulates account_a having an expired OAuth token while account_b succeeds."""

    def __init__(self, config: AppConfig, b_zip_source: Path) -> None:
        super().__init__(config)
        self.b_zip_source = b_zip_source
        self.deleted_batches: list[tuple[str, str]] = []

    def list_batches(self, account: AccountConfig, *, now_utc=None) -> list[ExportBatch]:
        if account.name == "account_a":
            raise DriveFetchError("oauth2: token expired or revoked for gdrive_a")
        return [
            ExportBatch(
                account=account.name,
                batch_id="takeout-20260401T120000Z",
                source="drive",
                remote_account=account,
                remote_files=[
                    RemoteZipFile(
                        name="takeout-20260401T120000Z-001.zip",
                        remote_rel_path="takeout-20260401T120000Z-001.zip",
                        size=self.b_zip_source.stat().st_size,
                        mod_time=None,
                        part_num=1,
                    )
                ],
            )
        ]

    def download_batch(self, batch: ExportBatch) -> list[Path]:
        dest = self.config.staging_dir / batch.account / batch.batch_id
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / "takeout-20260401T120000Z-001.zip"
        out.write_bytes(self.b_zip_source.read_bytes())
        batch.local_zips = [out]
        return [out]

    def delete_remote_batch(self, batch: ExportBatch) -> None:
        self.deleted_batches.append((batch.account, batch.batch_id))


def test_multi_account_failure_isolation(app_config: AppConfig, tmp_path: Path) -> None:
    """An expired token on account_a must NOT prevent account_b from syncing."""
    app_config.accounts_config_path.write_text(
        """
accounts:
  - name: "account_a"
    remote: "gdrive_a"
    path: "Takeout"
    enabled: true
  - name: "account_b"
    remote: "gdrive_b"
    path: "Takeout"
    enabled: true
""",
        encoding="utf-8",
    )

    img_bytes = save_image(tmp_path / "b_img.jpg", seed=7).read_bytes()
    b_zip = write_zip(
        tmp_path / "source_b.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_B.jpg": img_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_B.jpg.supplemental-metadata.json": make_takeout_json(
                title="IMG_B.jpg",
                taken_ts=1718454600,  # 2024-06-15 12:30:00 UTC -> 08:30:00 EDT
            ),
        },
    )

    fetcher = _FailingOneAccountFetcher(app_config, b_zip)
    pipeline = SyncPipeline(app_config, drive_fetcher=fetcher)
    summary = pipeline.run()

    assert summary.accounts["account_a"].errors == 1
    assert "token expired" in (summary.accounts["account_a"].failed_reason or "")
    assert summary.accounts["account_b"].errors == 0
    assert summary.accounts["account_b"].new_imported == 1

    imported = list((app_config.photos_dir / "2024" / "06").glob("*.jpg"))
    assert len(imported) == 1
    assert imported[0].name == "2024-06-15_08-30-00_IMG_B.jpg"
