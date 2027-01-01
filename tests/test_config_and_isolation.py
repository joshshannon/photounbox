"""Tests for config, SQLite accounts, Drive API fetcher, cron parser, and failure isolation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from photounbox.config import (
    AppConfig,
    ConfigError,
    DRIVE_SCOPE_FULL,
    DRIVE_SCOPE_READONLY,
    load_app_config,
)
from photounbox.dedupe_db import AccountRecord, DedupeDB
from photounbox.drive_fetcher import (
    DriveAuthError,
    DriveFetchError,
    ExportBatch,
    GoogleDriveFetcher,
    RemoteZipFile,
    parse_takeout_zip_name,
)
from photounbox.pipeline import SyncPipeline
from photounbox.scheduler import next_cron_time, parse_cron

from conftest import TEST_TOKEN_ENCRYPTION_KEY, make_takeout_json, save_image, write_zip


def _env(**overrides: str) -> dict[str, str]:
    base = {"TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY}
    base.update(overrides)
    return base


def test_sqlite_accounts_crud_and_enabled_flags(app_config: AppConfig) -> None:
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        a = db.upsert_account(
            name="alice",
            email="alice@gmail.com",
            drive_folder="Takeout",
            refresh_token="ref_a",
            enabled=True,
        )
        b = db.upsert_account(
            name="bob",
            email="bob@gmail.com",
            drive_folder="Takeout/Photos",
            refresh_token="ref_b",
            enabled=False,
        )
        assert a.id is not None and b.id is not None
        assert a.refresh_token == "ref_a"
        assert b.refresh_token == "ref_b"
        assert a.access_token is None
        assert len(db.list_accounts()) == 2
        assert [acc.name for acc in db.list_accounts(enabled_only=True)] == ["alice"]

        # Public serialization never leaks OAuth tokens
        pub = a.to_public_dict()
        assert "refresh_token" not in pub
        assert "access_token" not in pub
        assert pub["email"] == "alice@gmail.com"


def test_load_app_config_env_parsing() -> None:
    cfg = load_app_config(
        _env(
            GOOGLE_CLIENT_ID="cid-123",
            GOOGLE_CLIENT_SECRET="sec-456",
            BASE_URL="https://photounbox.example.com/",
            DRY_RUN="true",
            DELETE_FROM_DRIVE="false",
            KEEP_STAGING_ZIPS="true",
            ENABLE_PHASH_DEDUPE="true",
            PHASH_THRESHOLD="6",
            PHASH_WINDOW_HOURS="48",
            TZ="America/New_York",
        )
    )
    assert cfg.oauth_configured is True
    assert cfg.token_encryption_key == TEST_TOKEN_ENCRYPTION_KEY
    assert cfg.oauth_redirect_uri == "https://photounbox.example.com/oauth/callback"
    assert cfg.dry_run is True
    assert cfg.delete_from_drive is False
    assert cfg.keep_staging_zips is True
    assert load_app_config(_env()).keep_staging_zips is False
    assert cfg.phash_threshold == 6
    assert cfg.phash_window_hours == 48
    assert cfg.tz == "America/New_York"
    assert cfg.run_log_retention_days == 90
    assert cfg.auth_enabled is False
    assert cfg.auth_allowed_emails == ()

    cfg_zero = load_app_config(_env(RUN_LOG_RETENTION_DAYS="0"))
    assert cfg_zero.run_log_retention_days == 0
    cfg_30 = load_app_config(_env(RUN_LOG_RETENTION_DAYS="30"))
    assert cfg_30.run_log_retention_days == 30

    # EDIT_POLICY defaults to prefer_skip and validates allowed values
    assert cfg.edit_policy == "prefer_skip"
    assert load_app_config(_env(EDIT_POLICY="PREFER_QUARANTINE")).edit_policy == "prefer_quarantine"
    assert load_app_config(_env(EDIT_POLICY="keep_both")).edit_policy == "keep_both"
    with pytest.raises(ConfigError, match="Invalid EDIT_POLICY"):
        load_app_config(_env(EDIT_POLICY="delete_everything"))

    # DOWNLOAD_WORKERS / EXTRACT_WORKERS defaults and validation
    assert cfg.download_workers == 3
    assert cfg.extract_workers == 2
    cfg_workers = load_app_config(_env(DOWNLOAD_WORKERS="4", EXTRACT_WORKERS="1"))
    assert cfg_workers.download_workers == 4
    assert cfg_workers.extract_workers == 1
    with pytest.raises(ConfigError, match="must be >= 1"):
        load_app_config(_env(DOWNLOAD_WORKERS="0"))
    with pytest.raises(ConfigError, match="must be >= 1"):
        load_app_config(_env(EXTRACT_WORKERS="0"))

    # TOKEN_ENCRYPTION_KEY is strictly required and validated as a 32-byte AES-256-GCM key
    with pytest.raises(ConfigError, match="TOKEN_ENCRYPTION_KEY is required"):
        load_app_config({})
    with pytest.raises(ConfigError, match="Invalid TOKEN_ENCRYPTION_KEY"):
        load_app_config({"TOKEN_ENCRYPTION_KEY": "not-a-valid-key"})


def test_google_drive_scope_auto_defaults_from_delete_from_drive() -> None:
    """GOOGLE_DRIVE_SCOPE auto-defaults to least privilege based on DELETE_FROM_DRIVE."""
    # Default DELETE_FROM_DRIVE=false -> drive.readonly (not marked custom)
    cfg_ro = load_app_config(_env())
    assert cfg_ro.delete_from_drive is False
    assert cfg_ro.google_drive_scope == DRIVE_SCOPE_READONLY
    items_ro = {
        item["env"]: item
        for section in cfg_ro.to_public_config_sections()
        for item in section["items"]
    }
    assert items_ro["GOOGLE_DRIVE_SCOPE"]["value"] == DRIVE_SCOPE_READONLY
    assert items_ro["GOOGLE_DRIVE_SCOPE"]["default_value"] == DRIVE_SCOPE_READONLY
    assert items_ro["GOOGLE_DRIVE_SCOPE"]["is_custom"] is False

    # DELETE_FROM_DRIVE=true with unset/empty GOOGLE_DRIVE_SCOPE -> full drive (not marked custom)
    cfg_rw = load_app_config(_env(DELETE_FROM_DRIVE="true", GOOGLE_DRIVE_SCOPE=""))
    assert cfg_rw.delete_from_drive is True
    assert cfg_rw.google_drive_scope == DRIVE_SCOPE_FULL
    items_rw = {
        item["env"]: item
        for section in cfg_rw.to_public_config_sections()
        for item in section["items"]
    }
    assert items_rw["GOOGLE_DRIVE_SCOPE"]["value"] == DRIVE_SCOPE_FULL
    assert items_rw["GOOGLE_DRIVE_SCOPE"]["default_value"] == DRIVE_SCOPE_FULL
    assert items_rw["GOOGLE_DRIVE_SCOPE"]["is_custom"] is False

    # Explicit override with DELETE_FROM_DRIVE=false honors manual full scope and marks custom
    cfg_override = load_app_config(
        _env(DELETE_FROM_DRIVE="false", GOOGLE_DRIVE_SCOPE=DRIVE_SCOPE_FULL)
    )
    assert cfg_override.google_drive_scope == DRIVE_SCOPE_FULL
    items_ov = {
        item["env"]: item
        for section in cfg_override.to_public_config_sections()
        for item in section["items"]
    }
    assert items_ov["GOOGLE_DRIVE_SCOPE"]["default_value"] == DRIVE_SCOPE_READONLY
    assert items_ov["GOOGLE_DRIVE_SCOPE"]["is_custom"] is True

    # Explicit contradiction: DELETE_FROM_DRIVE=true + drive.readonly fails fast at startup
    with pytest.raises(ConfigError, match="DELETE_FROM_DRIVE=true is incompatible"):
        load_app_config(
            _env(DELETE_FROM_DRIVE="true", GOOGLE_DRIVE_SCOPE=DRIVE_SCOPE_READONLY)
        )


def test_delete_remote_batch_rejects_readonly_scope_account(app_config: AppConfig) -> None:
    """Deleting from Drive raises an actionable error before API calls when account is read-only."""
    deleted_ids: list[str] = []

    class _FakeFiles:
        def delete(self, *, fileId: str):
            deleted_ids.append(fileId)
            return type("Req", (), {"execute": lambda _self: {}})()

    fake_service = type("Svc", (), {"files": lambda _self: _FakeFiles()})()
    fetcher = GoogleDriveFetcher(app_config, service_factory=lambda _creds: fake_service)

    ro_account = AccountRecord(
        id=1,
        name="alice",
        email="alice@example.com",
        drive_folder="Takeout",
        access_token="valid-token",
        refresh_token="refresh-tok",
        token_expiry="2099-01-01T00:00:00+00:00",
        scopes=[DRIVE_SCOPE_READONLY],
    )
    batch = ExportBatch(
        account="alice",
        batch_id="takeout-20260901T100000Z",
        source="drive",
        remote_account=ro_account,
        remote_files=[
            RemoteZipFile(
                file_id="z1",
                name="takeout-20260901T100000Z-001.zip",
                size=100,
                mod_time=None,
                part_num=1,
            )
        ],
    )

    with pytest.raises(DriveFetchError, match="Reconnect"):
        fetcher.delete_remote_batch(batch)
    assert deleted_ids == []


def test_load_app_config_oidc_auth_settings() -> None:
    cfg = load_app_config(
        _env(
            GOOGLE_CLIENT_ID="cid-123",
            GOOGLE_CLIENT_SECRET="sec-456",
            AUTH_ALLOWED_EMAILS=" Alice@Example.com , bob@example.com, alice@example.com ",
            AUTH_SESSION_TTL_HOURS="72",
            AUTH_SESSION_SECRET="custom-secret-value",
        )
    )
    assert cfg.auth_enabled is True
    assert cfg.auth_allowed_emails == ("alice@example.com", "bob@example.com")
    assert cfg.is_email_allowed("ALICE@example.com") is True
    assert cfg.is_email_allowed("eve@example.com") is False
    assert cfg.auth_session_ttl_hours == 72
    assert cfg.auth_session_secret == "custom-secret-value"

    with pytest.raises(ConfigError, match="AUTH_ALLOWED_EMAILS requires GOOGLE_CLIENT_ID"):
        load_app_config(_env(AUTH_ALLOWED_EMAILS="alice@example.com"))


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

    with pytest.raises(ConfigError):
        parse_cron("0 3 * *")


class _FailingOneAccountFetcher(GoogleDriveFetcher):
    """Simulates account_a having a revoked OAuth refresh token while account_b succeeds."""

    def __init__(self, config: AppConfig, b_zip_source: Path) -> None:
        super().__init__(config)
        self.b_zip_source = b_zip_source
        self.deleted_batches: list[tuple[str, str]] = []

    def list_batches(
        self, account: AccountRecord, *, db=None, now_utc=None
    ) -> list[ExportBatch]:
        if account.name == "account_a":
            raise DriveAuthError("oauth2: token expired or revoked for account_a")
        return [
            ExportBatch(
                account=account.name,
                batch_id="takeout-20260401T120000Z",
                source="drive",
                remote_account=account,
                remote_files=[
                    RemoteZipFile(
                        file_id="file_id_b_1",
                        name="takeout-20260401T120000Z-001.zip",
                        size=self.b_zip_source.stat().st_size,
                        mod_time=None,
                        part_num=1,
                    )
                ],
            )
        ]

    def download_batch(self, batch: ExportBatch, *, db=None) -> list[Path]:
        dest = self.config.staging_dir / batch.account / batch.batch_id
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / "takeout-20260401T120000Z-001.zip"
        out.write_bytes(self.b_zip_source.read_bytes())
        batch.local_zips = [out]
        return [out]

    def delete_remote_batch(self, batch: ExportBatch, *, db=None) -> None:
        self.deleted_batches.append((batch.account, batch.batch_id))


def test_multi_account_failure_isolation_and_needs_reauth_status(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """A revoked token on account_a must mark it needs_reauth and NOT block account_b."""
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="account_a",
            email="a@gmail.com",
            drive_folder="Takeout",
            refresh_token="revoked",
        )
        db.upsert_account(
            name="account_b",
            email="b@gmail.com",
            drive_folder="Takeout",
            refresh_token="good_refresh",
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

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        acc_a = db.get_account_by_name("account_a")
        acc_b = db.get_account_by_name("account_b")
        assert acc_a is not None and acc_a.status == "needs_reauth"
        assert acc_b is not None and acc_b.status == "healthy"
        assert acc_b.last_sync_at is not None

    imported = list((app_config.photos_dir / "2024" / "06").glob("*.jpg"))
    assert len(imported) == 1
    assert imported[0].name == "2024-06-15_08-30-00_IMG_B.jpg"


class _FakeDriveFilesResource:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)
        self.deleted_ids: list[str] = []

    def list(self, **kwargs):
        resp = self._responses.pop(0)
        return type("Req", (), {"execute": lambda _self: resp})()

    def delete(self, *, fileId: str):
        self.deleted_ids.append(fileId)
        return type("Req", (), {"execute": lambda _self: {}})()


def test_google_drive_fetcher_folder_traversal_and_multipart_grouping(
    app_config: AppConfig,
) -> None:
    """Verify GoogleDriveFetcher resolves nested Drive folders and groups contiguous parts."""
    fake_files = _FakeDriveFilesResource(
        [
            # 1. Resolve "Takeout" folder
            {"files": [{"id": "folder_takeout", "name": "Takeout"}]},
            # 2. List contents of "Takeout" folder: 1 complete 2-part batch + 1 incomplete batch
            {
                "files": [
                    {
                        "id": "z1",
                        "name": "takeout-20260901T100000Z-001.zip",
                        "size": "100",
                        "modifiedTime": "2026-09-01T10:00:00Z",
                        "mimeType": "application/zip",
                    },
                    {
                        "id": "z2",
                        "name": "takeout-20260901T100000Z-002.zip",
                        "size": "200",
                        "modifiedTime": "2026-09-01T10:01:00Z",
                        "mimeType": "application/zip",
                    },
                    # Incomplete batch missing part 002 -> deferred!
                    {
                        "id": "bad1",
                        "name": "takeout-20260902T100000Z-001.zip",
                        "size": "50",
                        "modifiedTime": "2026-09-02T10:00:00Z",
                        "mimeType": "application/zip",
                    },
                    {
                        "id": "bad3",
                        "name": "takeout-20260902T100000Z-003.zip",
                        "size": "50",
                        "modifiedTime": "2026-09-02T10:02:00Z",
                        "mimeType": "application/zip",
                    },
                ]
            },
        ]
    )
    fake_service = type("Svc", (), {"files": lambda _self: fake_files})()
    fetcher = GoogleDriveFetcher(app_config, service_factory=lambda _creds: fake_service)

    account = AccountRecord(
        id=1,
        name="alice",
        email="alice@example.com",
        drive_folder="Takeout",
        access_token="valid-token",
        refresh_token="refresh-tok",
        token_expiry="2099-01-01T00:00:00+00:00",
    )

    batches = fetcher.list_batches(account)
    assert len(batches) == 1
    assert batches[0].batch_id == "takeout-20260901T100000Z"
    assert [rf.file_id for rf in batches[0].remote_files] == ["z1", "z2"]

    fetcher.delete_remote_batch(batches[0])
    assert fake_files.deleted_ids == ["z1", "z2"]


def test_package_version_matches_metadata() -> None:
    import re
    import tomllib

    import photounbox

    assert photounbox.__version__ != "0.0.0+dev"
    assert re.match(r"^\d+\.\d+\.\d+", photounbox.__version__)

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    if pyproject.is_file():
        declared = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
        assert photounbox.__version__ == declared


def test_docker_entrypoint_handles_all_cli_subcommands() -> None:
    """Every CLI subcommand registered in cli.py must be dispatched by docker/entrypoint.sh."""
    import argparse
    import re
    import subprocess

    from photounbox.cli import build_parser

    candidates = [
        Path(__file__).resolve().parents[1] / "docker" / "entrypoint.sh",
        Path("/usr/local/bin/docker-entrypoint.sh"),
    ]
    entrypoint = next((p for p in candidates if p.is_file()), None)
    assert entrypoint is not None, "docker/entrypoint.sh not found in workspace or container"

    parser = build_parser()
    subcommands: set[str] = set()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            subcommands.update(action.choices.keys())
    assert "scan-dupes" in subcommands

    script = entrypoint.read_text(encoding="utf-8")
    match = re.search(r"case\s+\"\$1\"\s+in\s+([^\n)]+)\)", script)
    assert match is not None, "Could not find subcommand case pattern in docker/entrypoint.sh"
    handled = set(match.group(1).strip().split("|"))
    missing = subcommands - handled
    assert not missing, f"CLI subcommands missing from docker/entrypoint.sh: {sorted(missing)}"

    # Verify invoking scan-dupes directly through the entrypoint routes to `photounbox scan-dupes`
    res = subprocess.run(
        ["/bin/sh", str(entrypoint), "scan-dupes", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "scan-dupes" in res.stdout


def test_secret_file_env_vars_loading_and_validation(tmp_path: Path) -> None:
    """Verify *_FILE secret support for Docker/K8s secrets, conflict detection, and error handling."""
    key_file = tmp_path / "token_key"
    key_file.write_text(f"{TEST_TOKEN_ENCRYPTION_KEY}\n", encoding="utf-8")
    client_sec_file = tmp_path / "google_client_secret"
    client_sec_file.write_text("GOCSPX-from-secret-file\n", encoding="utf-8")
    session_sec_file = tmp_path / "session_secret"
    session_sec_file.write_text("hmac-from-secret-file\n", encoding="utf-8")
    ntfy_tok_file = tmp_path / "ntfy_token"
    ntfy_tok_file.write_text("tk_from_secret_file\n", encoding="utf-8")

    cfg = load_app_config(
        {
            "TOKEN_ENCRYPTION_KEY_FILE": str(key_file),
            "GOOGLE_CLIENT_ID": "cid-123",
            "GOOGLE_CLIENT_SECRET_FILE": str(client_sec_file),
            "AUTH_ALLOWED_EMAILS": "alice@example.com",
            "AUTH_SESSION_SECRET_FILE": str(session_sec_file),
            "NTFY_URL": "https://ntfy.example.com/photounbox",
            "NTFY_TOKEN_FILE": str(ntfy_tok_file),
        }
    )
    assert cfg.token_encryption_key == TEST_TOKEN_ENCRYPTION_KEY
    assert cfg.google_client_secret == "GOCSPX-from-secret-file"
    assert cfg.auth_session_secret == "hmac-from-secret-file"
    assert cfg.ntfy_token == "tk_from_secret_file"

    # Setting both <NAME> and <NAME>_FILE fails fast
    with pytest.raises(ConfigError, match="not both"):
        load_app_config(
            {
                "TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY,
                "TOKEN_ENCRYPTION_KEY_FILE": str(key_file),
            }
        )

    # Missing secret file fails cleanly
    with pytest.raises(ConfigError, match="does not exist"):
        load_app_config({"TOKEN_ENCRYPTION_KEY_FILE": str(tmp_path / "missing_secret")})

    # Empty secret file fails cleanly
    empty_file = tmp_path / "empty_secret"
    empty_file.write_text("   \n", encoding="utf-8")
    with pytest.raises(ConfigError, match="is empty"):
        load_app_config(
            {
                "TOKEN_ENCRYPTION_KEY_FILE": str(key_file),
                "NTFY_TOKEN_FILE": str(empty_file),
            }
        )
