"""Tests for OAuth refresh token encryption at rest, non-persistence of access_token, and v4 migration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import stat
from typing import Any, Optional
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from photounbox.config import AppConfig, ConfigError, load_app_config
from photounbox.coordinator import SyncCoordinator
from photounbox.dedupe_db import DedupeDB, LATEST_SCHEMA_VERSION
from photounbox.drive_fetcher import DriveAuthError, GoogleDriveFetcher
from photounbox.google_oauth import GoogleOAuthManager, OAuthTokenBundle
from photounbox.token_crypto import (
    ENCRYPTED_TOKEN_PREFIX,
    TokenCipher,
    TokenDecryptionError,
    TokenEncryptionError,
    account_refresh_token_aad,
    generate_token_encryption_key,
    validate_token_encryption_key,
)
from photounbox.web_app import create_web_app


def test_token_encryption_key_validation_and_cipher_roundtrip() -> None:
    import base64

    key = generate_token_encryption_key()
    assert validate_token_encryption_key(f"  {key}  ") == key

    # Both standard base64 (with +/) and URL-safe base64 (with -_) 32-byte keys are accepted
    raw_32 = bytes(range(224, 256))  # produces '+' and '/' in standard base64
    std_b64 = base64.b64encode(raw_32).decode("ascii")
    url_b64 = base64.urlsafe_b64encode(raw_32).decode("ascii")
    assert validate_token_encryption_key(std_b64) == std_b64
    assert validate_token_encryption_key(url_b64) == url_b64

    aad_alice = account_refresh_token_aad("alice")
    aad_bob = account_refresh_token_aad("bob")

    cipher = TokenCipher(std_b64)
    ciphertext_1 = cipher.encrypt("1//0gSuperSecretRefreshToken", associated_data=aad_alice)
    ciphertext_2 = cipher.encrypt("1//0gSuperSecretRefreshToken", associated_data=aad_alice)
    assert ciphertext_1.startswith(ENCRYPTED_TOKEN_PREFIX)
    assert "SuperSecretRefreshToken" not in ciphertext_1
    # Fresh random 96-bit nonce per encryption -> distinct ciphertexts
    assert ciphertext_1 != ciphertext_2
    assert cipher.decrypt(ciphertext_1, associated_data=aad_alice) == "1//0gSuperSecretRefreshToken"
    # Equivalent URL-safe encoding of the same 32-byte key decrypts cleanly
    assert TokenCipher(url_b64).decrypt(ciphertext_1, associated_data=aad_alice) == "1//0gSuperSecretRefreshToken"

    # AAD mismatch (different account name) fails GCM authentication
    with pytest.raises(TokenDecryptionError, match="integrity check failed"):
        cipher.decrypt(ciphertext_1, associated_data=aad_bob)

    # Reject missing, malformed, or wrong-length (e.g. 16-byte AES-128) keys
    with pytest.raises(ConfigError, match="TOKEN_ENCRYPTION_KEY is required"):
        validate_token_encryption_key("")
    with pytest.raises(ConfigError, match="Invalid TOKEN_ENCRYPTION_KEY"):
        validate_token_encryption_key("too-short")
    with pytest.raises(ConfigError, match="exactly 32 bytes"):
        validate_token_encryption_key(base64.b64encode(b"x" * 16).decode("ascii"))
    with pytest.raises(ConfigError, match="Invalid TOKEN_ENCRYPTION_KEY"):
        load_app_config({"TOKEN_ENCRYPTION_KEY": "not-base64!!!"})

    # Reject empty plaintext and unencrypted / wrong-key ciphertext
    with pytest.raises(TokenEncryptionError):
        cipher.encrypt("", associated_data=aad_alice)
    with pytest.raises(TokenDecryptionError, match="not encrypted"):
        cipher.decrypt("1//plaintext-legacy-token", associated_data=aad_alice)

    other_cipher = TokenCipher(generate_token_encryption_key())
    with pytest.raises(TokenDecryptionError, match="TOKEN_ENCRYPTION_KEY may have changed"):
        other_cipher.decrypt(ciphertext_1, associated_data=aad_alice)


def test_transplanting_encrypted_token_between_account_rows_fails_aad_check(
    app_config: AppConfig,
) -> None:
    """Copying alice's AES-256-GCM ciphertext into bob's SQLite row must fail AAD verification."""
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="1//alice-secret-token",
        )
        db.upsert_account(
            name="bob",
            email="bob@example.com",
            drive_folder="Takeout",
            refresh_token="1//bob-secret-token",
        )

    # Tamper directly in SQLite: transplant alice's ciphertext blob into bob's row
    conn = sqlite3.connect(str(app_config.db_path))
    try:
        alice_blob = conn.execute(
            "SELECT refresh_token FROM accounts WHERE name = 'alice'"
        ).fetchone()[0]
        conn.execute(
            "UPDATE accounts SET refresh_token = ? WHERE name = 'bob'",
            (alice_blob,),
        )
        conn.commit()
    finally:
        conn.close()

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        alice = db.get_account_by_name("alice")
        bob = db.get_account_by_name("bob")
        assert alice is not None and alice.refresh_token == "1//alice-secret-token"
        assert alice.token_decryption_error is None
        # Bob cannot decrypt Alice's transplanted ciphertext due to AAD mismatch
        assert bob is not None
        assert bob.refresh_token == ""
        assert bob.token_decryption_error is not None
        assert bob.to_public_dict()["status"] == "needs_reauth"


def test_refresh_token_encrypted_in_sqlite_and_access_token_never_persisted(
    app_config: AppConfig,
) -> None:
    secret_refresh = "1//0g-very-secret-refresh-token-value"
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION == 5
        acc = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token=secret_refresh,
        )
        assert acc.refresh_token == secret_refresh
        assert acc.access_token is None
        assert acc.token_decryption_error is None

    # Verify DB file permissions are owner-only (0600)
    mode = stat.S_IMODE(os.stat(app_config.db_path).st_mode)
    assert mode == 0o600

    # Inspect raw SQLite schema and row contents directly
    conn = sqlite3.connect(str(app_config.db_path))
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(accounts)").fetchall()}
        assert "access_token" not in cols
        assert "token_expiry" not in cols
        assert "refresh_token" in cols

        stored_refresh = conn.execute(
            "SELECT refresh_token FROM accounts WHERE name = 'alice'"
        ).fetchone()[0]
        assert stored_refresh.startswith(ENCRYPTED_TOKEN_PREFIX)
        assert secret_refresh not in stored_refresh
    finally:
        conn.close()

    # Refuses to write accounts if DedupeDB is opened without a key
    with DedupeDB(app_config.db_path) as keyless_db:
        with pytest.raises(TokenEncryptionError, match="TOKEN_ENCRYPTION_KEY"):
            keyless_db.upsert_account(
                name="bob",
                email="bob@example.com",
                drive_folder="Takeout",
                refresh_token="1//bob-token",
            )


def test_wrong_key_marks_needs_reauth_gracefully_and_reconnect_recovers(
    app_config: AppConfig,
) -> None:
    """Changing TOKEN_ENCRYPTION_KEY must not crash /api/accounts; accounts show needs_reauth
    and recover cleanly after reconnecting via OAuth."""
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="1//old-refresh-token",
        )

    # Rotate to a brand new encryption key
    rotated_key = generate_token_encryption_key()
    app_config.token_encryption_key = rotated_key

    # 1. Reading accounts via DedupeDB & Web UI does not crash and surfaces needs_reauth
    class _ReconnectOAuthManager(GoogleOAuthManager):
        def exchange_code(self, *, code: str, code_verifier: Optional[str]) -> OAuthTokenBundle:
            return OAuthTokenBundle(
                refresh_token="1//new-reconnected-refresh-token",
                token_uri="https://oauth2.googleapis.com/token",
                scopes=[self.config.google_drive_scope],
                email="alice@example.com",
            )

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=_ReconnectOAuthManager(app_config))
    client = TestClient(app)

    accounts = client.get("/api/accounts").json()["accounts"]
    assert len(accounts) == 1
    assert accounts[0]["status"] == "needs_reauth"
    assert "TOKEN_ENCRYPTION_KEY" in (accounts[0]["last_error"] or "")
    assert "refresh_token" not in accounts[0]
    assert "access_token" not in accounts[0]
    account_id = accounts[0]["id"]

    # 2. Attempting Drive access raises DriveAuthError and persists needs_reauth
    fetcher = GoogleDriveFetcher(app_config)
    with DedupeDB(app_config.db_path, token_encryption_key=rotated_key) as db:
        alice = db.get_account_by_name("alice")
        assert alice is not None
        assert alice.refresh_token == ""
        assert alice.token_decryption_error is not None
        with pytest.raises(DriveAuthError, match="TOKEN_ENCRYPTION_KEY"):
            fetcher.list_batches(alice, db=db)

    # 3. Reconnecting via OAuth callback re-encrypts with the new key and restores healthy status
    start_resp = client.post(
        "/api/accounts/oauth/start",
        json={"name": "alice", "drive_folder": "Takeout", "reconnect_account_id": account_id},
    )
    assert start_resp.status_code == 200
    from urllib.parse import parse_qs, urlparse

    state = parse_qs(urlparse(start_resp.json()["auth_url"]).query)["state"][0]
    cb = client.get(f"/oauth/callback?code=valid&state={state}", follow_redirects=False)
    assert cb.status_code == 302
    assert "notice=" in cb.headers["location"]

    with DedupeDB(app_config.db_path, token_encryption_key=rotated_key) as db:
        recovered = db.get_account_by_id(account_id)
        assert recovered is not None
        assert recovered.status == "healthy"
        assert recovered.last_error is None
        assert recovered.token_decryption_error is None
        assert recovered.refresh_token == "1//new-reconnected-refresh-token"


def test_schema_v3_upgrade_drops_access_token_and_scrubs_plaintext_refresh_tokens(
    app_config: AppConfig,
) -> None:
    """Upgrading a legacy v3 DB drops access_token/token_expiry, scrubs plaintext refresh tokens,
    marks accounts needs_reauth, and preserves account metadata & media records."""
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    legacy_access = "ya29.legacy-plaintext-access-token"
    legacy_refresh = "1//legacy-plaintext-refresh-token"

    # Build a realistic v3 database manually
    conn = sqlite3.connect(str(app_config.db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            CREATE TABLE accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                email TEXT,
                drive_folder TEXT NOT NULL DEFAULT 'Takeout',
                enabled INTEGER NOT NULL DEFAULT 1,
                access_token TEXT,
                refresh_token TEXT NOT NULL,
                token_uri TEXT NOT NULL DEFAULT 'https://oauth2.googleapis.com/token',
                token_expiry TEXT,
                scopes_json TEXT,
                status TEXT NOT NULL DEFAULT 'healthy',
                last_error TEXT,
                last_sync_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE media_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                raw_sha256 TEXT NOT NULL UNIQUE,
                final_sha256 TEXT,
                phash TEXT,
                width INTEGER,
                height INTEGER,
                file_size INTEGER NOT NULL,
                is_edited INTEGER NOT NULL DEFAULT 0,
                has_gps INTEGER NOT NULL DEFAULT 0,
                has_description INTEGER NOT NULL DEFAULT 0,
                original_filename TEXT NOT NULL,
                dest_path TEXT NOT NULL,
                capture_date TEXT,
                capture_epoch INTEGER,
                source_account TEXT NOT NULL,
                export_batch_id TEXT NOT NULL,
                processed_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                duplicate_of_id INTEGER,
                hamming_distance INTEGER,
                base_stem TEXT,
                edit_rank INTEGER NOT NULL DEFAULT 0,
                match_reason TEXT
            );
            CREATE TABLE processed_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account TEXT NOT NULL,
                batch_id TEXT NOT NULL,
                status TEXT NOT NULL,
                stats_json TEXT,
                processed_at TEXT NOT NULL,
                UNIQUE(account, batch_id)
            );
            CREATE TABLE sync_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trigger TEXT NOT NULL,
                dry_run INTEGER NOT NULL DEFAULT 0,
                account_filter TEXT,
                local_only INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                summary_json TEXT,
                error_message TEXT
            );
            """
        )
        now_iso = datetime.now(timezone.utc).isoformat()
        for ver, name in (
            (1, "initial_schema"),
            (2, "add_edit_lineage_columns"),
            (3, "add_library_timeline_indexes"),
        ):
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (ver, name, now_iso),
            )
        conn.execute(
            """
            INSERT INTO accounts (
                name, email, drive_folder, enabled, access_token, refresh_token,
                token_uri, token_expiry, scopes_json, status, created_at, updated_at
            ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, '[]', 'healthy', ?, ?)
            """,
            (
                "alice",
                "alice@example.com",
                "Takeout/Photos",
                legacy_access,
                legacy_refresh,
                "https://oauth2.googleapis.com/token",
                now_iso,
                now_iso,
                now_iso,
            ),
        )
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
    finally:
        conn.close()

    # Opening DedupeDB applies migrations v4 -> latest
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION
        acc = db.get_account_by_name("alice")
        assert acc is not None
        assert acc.email == "alice@example.com"
        assert acc.drive_folder == "Takeout/Photos"
        assert acc.status == "needs_reauth"
        assert acc.refresh_token == ""
        assert "Reconnect" in (acc.last_error or "")

    # Verify legacy plaintext tokens are completely absent from the SQLite file on disk
    raw_db_bytes = app_config.db_path.read_bytes()
    assert legacy_access.encode("utf-8") not in raw_db_bytes
    assert legacy_refresh.encode("utf-8") not in raw_db_bytes


def test_drive_fetcher_caches_access_token_in_memory_without_persisting(
    app_config: AppConfig,
) -> None:
    """GoogleDriveFetcher refreshes once in memory and reuses the token without writing it to SQLite."""
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        acc = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="1//valid-refresh",
        )

    refresh_calls = 0

    def _fake_refresh(self_creds: Any, _request: Any) -> None:
        nonlocal refresh_calls
        refresh_calls += 1
        self_creds.token = "ya29.ephemeral-in-memory-token"
        self_creds.expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None)

    fetcher = GoogleDriveFetcher(app_config)
    with patch("google.oauth2.credentials.Credentials.refresh", new=_fake_refresh):
        with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
            fresh_acc_1 = db.get_account_by_id(acc.id)
            assert fresh_acc_1 is not None
            creds1 = fetcher._build_credentials(fresh_acc_1, db=db)
            assert creds1.token == "ya29.ephemeral-in-memory-token"

            # Second call with a freshly loaded AccountRecord reuses fetcher's in-memory cache
            fresh_acc_2 = db.get_account_by_id(acc.id)
            assert fresh_acc_2 is not None
            assert fresh_acc_2.access_token is None
            creds2 = fetcher._build_credentials(fresh_acc_2, db=db)
            assert creds2.token == "ya29.ephemeral-in-memory-token"

    assert refresh_calls == 1
    assert b"ya29.ephemeral-in-memory-token" not in app_config.db_path.read_bytes()


def test_sqlite_db_and_wal_shm_permissions_are_0600(app_config: AppConfig) -> None:
    """Verify sync.db and active WAL/SHM sidecar files are restricted to 0o600."""
    import stat

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="1//perm-test-token",
        )
        # Re-open while first connection holds WAL/SHM active
        with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key):
            for candidate in (
                app_config.db_path,
                Path(f"{app_config.db_path}-wal"),
                Path(f"{app_config.db_path}-shm"),
            ):
                if candidate.exists():
                    mode = stat.S_IMODE(candidate.stat().st_mode)
                    assert mode == 0o600, f"Expected 0o600 on {candidate.name}, got {oct(mode)}"


def test_rotate_key_cli_atomically_reencrypts_and_guards_errors(
    app_config: AppConfig, tmp_path: Path, monkeypatch
) -> None:
    """photounbox rotate-key re-encrypts all accounts atomically, preserves AAD, creates a safety
    backup, skips empty needs_reauth rows, and aborts cleanly without partial writes on error."""
    from photounbox.cli import main as cli_main
    from photounbox.dedupe_db import rotate_token_encryption_key

    old_key = app_config.token_encryption_key
    new_key = generate_token_encryption_key()
    third_key = generate_token_encryption_key()

    with DedupeDB(app_config.db_path, token_encryption_key=old_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="1//alice-original-refresh",
        )
        db.upsert_account(
            name="bob",
            email="bob@example.com",
            drive_folder="Takeout",
            refresh_token="1//bob-original-refresh",
        )
        # Insert an account with an empty refresh_token (simulating scrubbed needs_reauth row)
        now_iso = datetime.now(timezone.utc).isoformat()
        db._conn.execute(
            """
            INSERT INTO accounts (
                name, email, drive_folder, enabled, refresh_token, token_uri, scopes_json,
                status, last_error, created_at, updated_at
            ) VALUES ('empty_acct', 'empty@example.com', 'Takeout', 1, '', 'https://oauth2.googleapis.com/token',
                      '[]', 'needs_reauth', 'Reconnect required', ?, ?)
            """,
            (now_iso, now_iso),
        )
        db._conn.commit()

    # Record original ciphertexts so we can assert zero modification on dry-run & failure
    def _raw_tokens() -> dict[str, str]:
        conn = sqlite3.connect(str(app_config.db_path))
        try:
            return {
                row[0]: row[1]
                for row in conn.execute("SELECT name, refresh_token FROM accounts").fetchall()
            }
        finally:
            conn.close()

    orig_raw = _raw_tokens()

    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", old_key)
    monkeypatch.setenv("DATA_DIR", str(app_config.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(app_config.backup_dir))
    monkeypatch.setenv("STAGING_DIR", str(app_config.staging_dir))
    monkeypatch.setenv("PHOTOS_DIR", str(app_config.photos_dir))
    monkeypatch.setenv("DUPES_REVIEW_DIR", str(app_config.dupes_review_dir))

    # 1. Reject missing new key, identical key, and conflicting new-key sources (exit code 2)
    assert cli_main(["rotate-key"]) == 2
    assert cli_main(["rotate-key", "--new-key", old_key]) == 2
    new_key_file = tmp_path / "new.key"
    new_key_file.write_text(f"  {new_key}\n", encoding="utf-8")
    assert cli_main(["rotate-key", "--new-key", new_key, "--new-key-file", str(new_key_file)]) == 2

    # 2. Wrong old key fails with exit code 1 and leaves DB completely untouched
    wrong_key = generate_token_encryption_key()
    assert cli_main(["rotate-key", "--old-key", wrong_key, "--new-key-file", str(new_key_file)]) == 1
    assert _raw_tokens() == orig_raw

    # 3. Dry-run succeeds with exit code 0, creates no backup, and does not touch DB
    assert cli_main(["rotate-key", "--new-key-file", str(new_key_file), "--dry-run"]) == 0
    assert _raw_tokens() == orig_raw
    assert list(app_config.backup_dir.glob("pre-rotate-sync-*.db")) == []

    # 4. Live rotation via NEW_TOKEN_ENCRYPTION_KEY env var re-encrypts alice & bob, skips empty_acct,
    #    and saves a pre-rotate-sync-*.db backup still decryptable with old_key
    monkeypatch.setenv("NEW_TOKEN_ENCRYPTION_KEY", new_key)
    assert cli_main(["rotate-key"]) == 0
    monkeypatch.delenv("NEW_TOKEN_ENCRYPTION_KEY")

    rotated_raw = _raw_tokens()
    assert rotated_raw["alice"] != orig_raw["alice"]
    assert rotated_raw["bob"] != orig_raw["bob"]
    assert rotated_raw["empty_acct"] == ""
    assert rotated_raw["alice"].startswith(ENCRYPTED_TOKEN_PREFIX)
    assert b"alice-original-refresh" not in app_config.db_path.read_bytes()

    # Safety backup exists and decrypts cleanly with old_key
    safety_backups = list(app_config.backup_dir.glob("pre-rotate-sync-*.db"))
    assert len(safety_backups) == 1
    with DedupeDB(safety_backups[0], token_encryption_key=old_key) as backup_db:
        assert backup_db.get_account_by_name("alice").refresh_token == "1//alice-original-refresh"

    # Live DB now decrypts cleanly with new_key and fails with old_key
    with DedupeDB(app_config.db_path, token_encryption_key=new_key) as db_new:
        assert db_new.get_account_by_name("alice").refresh_token == "1//alice-original-refresh"
        assert db_new.get_account_by_name("bob").refresh_token == "1//bob-original-refresh"
        empty_acc = db_new.get_account_by_name("empty_acct")
        assert empty_acc is not None and empty_acc.refresh_token == ""

    with DedupeDB(app_config.db_path, token_encryption_key=old_key) as db_old:
        assert db_old.get_account_by_name("alice").token_decryption_error is not None

    # 5. Atomic rollback verification: if one account has corrupted ciphertext, NO account is rotated
    conn = sqlite3.connect(str(app_config.db_path))
    try:
        conn.execute(
            "UPDATE accounts SET refresh_token = 'enc:aes256gcm:v1:corrupted!!!' WHERE name = 'bob'"
        )
        conn.commit()
    finally:
        conn.close()
    before_corrupt_attempt = _raw_tokens()
    with pytest.raises(TokenDecryptionError, match="bob"):
        rotate_token_encryption_key(
            app_config.db_path,
            old_key=new_key,
            new_key=third_key,
            create_backup=False,
        )
    assert _raw_tokens() == before_corrupt_attempt
