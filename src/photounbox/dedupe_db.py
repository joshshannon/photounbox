"""Shared SQLite database (/data/sync.db) for OAuth accounts, dedupe tracking, and run history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from .config import ConfigError, scope_allows_drive_delete, validate_account_name
from .extractor import LIVE_PHOTO_STILL_EXTS, LIVE_PHOTO_VIDEO_EXTS, VIDEO_EXTENSIONS
from .token_crypto import (
    ENCRYPTED_TOKEN_PREFIX,
    TokenCipher,
    TokenDecryptionError,
    TokenEncryptionError,
    account_refresh_token_aad,
    keys_are_equal,
    validate_token_encryption_key,
)

LATEST_SCHEMA_VERSION = 5

MIGRATIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
"""


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    email TEXT,
    drive_folder TEXT NOT NULL DEFAULT 'Takeout',
    enabled INTEGER NOT NULL DEFAULT 1,
    refresh_token TEXT NOT NULL,
    token_uri TEXT NOT NULL DEFAULT 'https://oauth2.googleapis.com/token',
    scopes_json TEXT,
    status TEXT NOT NULL DEFAULT 'healthy',
    last_error TEXT,
    last_sync_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media_files (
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
    duplicate_of_id INTEGER REFERENCES media_files(id),
    hamming_distance INTEGER,
    base_stem TEXT,
    edit_rank INTEGER NOT NULL DEFAULT 0,
    match_reason TEXT
);

CREATE INDEX IF NOT EXISTS idx_media_raw_sha256
    ON media_files(raw_sha256);

CREATE INDEX IF NOT EXISTS idx_media_phash_window
    ON media_files(status, is_edited, capture_epoch)
    WHERE phash IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_media_account_batch
    ON media_files(source_account, export_batch_id);

CREATE INDEX IF NOT EXISTS idx_media_status
    ON media_files(status);

CREATE TABLE IF NOT EXISTS processed_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    status TEXT NOT NULL,
    stats_json TEXT,
    processed_at TEXT NOT NULL,
    UNIQUE(account, batch_id)
);

CREATE TABLE IF NOT EXISTS sync_runs (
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


def _parse_utc_iso(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class AccountExportFreshness:
    """Computed Takeout export freshness state for a connected Google account."""

    last_export_at: Optional[str]
    days_since_export: Optional[int]
    stale_export: bool


def evaluate_account_freshness(
    account: "AccountRecord",
    last_export_at: Optional[str],
    *,
    threshold_days: int = 40,
    now_utc: Optional[datetime] = None,
) -> AccountExportFreshness:
    """Evaluate how long it has been since an account processed a Takeout export."""
    now = now_utc or datetime.now(timezone.utc)
    ref_iso = last_export_at or account.created_at
    ref_dt = _parse_utc_iso(ref_iso)
    days_since: Optional[int] = None
    if ref_dt is not None:
        elapsed_sec = max(0.0, (now - ref_dt).total_seconds())
        days_since = int(elapsed_sec // 86400)
    is_stale = bool(
        account.enabled
        and threshold_days > 0
        and days_since is not None
        and days_since >= threshold_days
    )
    return AccountExportFreshness(
        last_export_at=last_export_at,
        days_since_export=days_since,
        stale_export=is_stale,
    )


def should_send_stale_export_alert(
    account: "AccountRecord",
    freshness: AccountExportFreshness,
) -> bool:
    """Return True if an Ntfy renewal reminder should be emitted for this stale account."""
    if not freshness.stale_export or not account.enabled:
        return False
    # Accounts needing OAuth re-auth already receive urgent re-auth notifications
    if account.status == "needs_reauth":
        return False
    return True


@dataclass
class AccountRecord:
    """Connected Google Drive account stored in SQLite with encrypted OAuth 2.0 refresh token.

    `access_token` and `token_expiry` are strictly in-memory runtime values and are never persisted
    to SQLite.
    """

    name: str
    refresh_token: str
    email: Optional[str] = None
    drive_folder: str = "Takeout"
    enabled: bool = True
    access_token: Optional[str] = None
    token_uri: str = "https://oauth2.googleapis.com/token"
    token_expiry: Optional[str] = None
    scopes: list[str] | None = None
    status: str = "healthy"  # healthy | needs_reauth | error
    last_error: Optional[str] = None
    last_sync_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    id: Optional[int] = None
    token_decryption_error: Optional[str] = None

    def to_public_dict(
        self,
        *,
        last_export_at: Optional[str] = None,
        stale_threshold_days: int = 40,
        now_utc: Optional[datetime] = None,
        completed_batches_count: int = 0,
        delete_from_drive: bool = False,
    ) -> dict[str, Any]:
        """Serialize account metadata for the Web UI without leaking OAuth tokens."""
        freshness = evaluate_account_freshness(
            self,
            last_export_at,
            threshold_days=stale_threshold_days,
            now_utc=now_utc,
        )
        if self.token_decryption_error:
            effective_status = "needs_reauth"
            effective_error = (
                self.last_error
                if (self.status == "needs_reauth" and self.last_error)
                else self.token_decryption_error
            )
        else:
            effective_status = self.status
            effective_error = self.last_error
        needs_scope_upgrade = bool(
            delete_from_drive
            and self.scopes
            and not scope_allows_drive_delete(self.scopes)
        )
        return {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "drive_folder": self.drive_folder,
            "enabled": self.enabled,
            "status": effective_status,
            "last_error": effective_error,
            "last_sync_at": self.last_sync_at,
            "last_export_at": freshness.last_export_at,
            "days_since_export": freshness.days_since_export,
            "stale_export": freshness.stale_export,
            "completed_batches_count": int(completed_batches_count),
            "scopes": self.scopes or [],
            "needs_scope_upgrade": needs_scope_upgrade,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class MediaRecord:
    """Row representation of the media_files table."""

    raw_sha256: str
    final_sha256: Optional[str]
    phash: Optional[str]
    width: Optional[int]
    height: Optional[int]
    file_size: int
    is_edited: bool
    has_gps: bool
    has_description: bool
    original_filename: str
    dest_path: str
    capture_date: Optional[str]
    capture_epoch: Optional[int]
    source_account: str
    export_batch_id: str
    processed_at: str
    status: str = "active"  # active | quarantined | superseded | purged
    duplicate_of_id: Optional[int] = None
    hamming_distance: Optional[int] = None
    id: Optional[int] = None
    base_stem: Optional[str] = None
    edit_rank: int = 0
    match_reason: Optional[str] = None

    @property
    def resolution(self) -> int:
        return (self.width or 0) * (self.height or 0)


@dataclass
class SyncRunRecord:
    """Row representation of the sync_runs table."""

    id: int
    trigger: str
    dry_run: bool
    account_filter: Optional[str]
    local_only: bool
    status: str
    started_at: str
    finished_at: Optional[str]
    summary: dict[str, Any]
    error_message: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "trigger": self.trigger,
            "dry_run": self.dry_run,
            "account_filter": self.account_filter,
            "local_only": self.local_only,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "summary": self.summary,
            "error_message": self.error_message,
        }


def _row_to_account(row: sqlite3.Row, cipher: Optional[TokenCipher]) -> AccountRecord:
    scopes_raw = row["scopes_json"]
    scopes: list[str] = []
    if scopes_raw:
        try:
            parsed = json.loads(scopes_raw)
            if isinstance(parsed, list):
                scopes = [str(s) for s in parsed]
        except json.JSONDecodeError:
            scopes = []

    stored_refresh = row["refresh_token"]
    decrypted_refresh = ""
    decryption_error: Optional[str] = None
    if not stored_refresh:
        decryption_error = (
            row["last_error"]
            or "OAuth refresh token is missing — click Reconnect to re-authorize this Google account."
        )
    elif cipher is None:
        decryption_error = (
            "TOKEN_ENCRYPTION_KEY is not configured — unable to decrypt stored OAuth refresh token."
        )
    else:
        try:
            decrypted_refresh = cipher.decrypt(
                stored_refresh,
                associated_data=account_refresh_token_aad(str(row["name"])),
            )
        except TokenDecryptionError as exc:
            decryption_error = str(exc)

    return AccountRecord(
        id=row["id"],
        name=row["name"],
        email=row["email"],
        drive_folder=row["drive_folder"],
        enabled=bool(row["enabled"]),
        access_token=None,
        refresh_token=decrypted_refresh,
        token_uri=row["token_uri"],
        token_expiry=None,
        scopes=scopes,
        status=row["status"],
        last_error=row["last_error"],
        last_sync_at=row["last_sync_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        token_decryption_error=decryption_error,
    )


def _row_to_record(row: sqlite3.Row) -> MediaRecord:
    return MediaRecord(
        id=row["id"],
        raw_sha256=row["raw_sha256"],
        final_sha256=row["final_sha256"],
        phash=row["phash"],
        width=row["width"],
        height=row["height"],
        file_size=row["file_size"],
        is_edited=bool(row["is_edited"]),
        has_gps=bool(row["has_gps"]),
        has_description=bool(row["has_description"]),
        original_filename=row["original_filename"],
        dest_path=row["dest_path"],
        capture_date=row["capture_date"],
        capture_epoch=row["capture_epoch"],
        source_account=row["source_account"],
        export_batch_id=row["export_batch_id"],
        processed_at=row["processed_at"],
        status=row["status"],
        duplicate_of_id=row["duplicate_of_id"],
        hamming_distance=row["hamming_distance"],
        base_stem=row["base_stem"] if "base_stem" in row.keys() else None,
        edit_rank=int(row["edit_rank"]) if "edit_rank" in row.keys() and row["edit_rank"] is not None else 0,
        match_reason=row["match_reason"] if "match_reason" in row.keys() else None,
    )


def _row_to_sync_run(row: sqlite3.Row) -> SyncRunRecord:
    summary: dict[str, Any] = {}
    if row["summary_json"]:
        try:
            parsed = json.loads(row["summary_json"])
            if isinstance(parsed, dict):
                summary = parsed
        except json.JSONDecodeError:
            pass
    return SyncRunRecord(
        id=row["id"],
        trigger=row["trigger"],
        dry_run=bool(row["dry_run"]),
        account_filter=row["account_filter"],
        local_only=bool(row["local_only"]),
        status=row["status"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        summary=summary,
        error_message=row["error_message"],
    )


def _mig_001_initial_schema(conn: sqlite3.Connection) -> None:
    """Create initial PhotoUnbox tables and base indexes (idempotent)."""
    conn.executescript(SCHEMA_SQL)


def _mig_002_add_edit_lineage(conn: sqlite3.Connection) -> None:
    """Add Google Photos edit lineage columns and indexes to media_files (idempotent)."""
    existing_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(media_files)").fetchall()
    }
    if "base_stem" not in existing_cols:
        conn.execute("ALTER TABLE media_files ADD COLUMN base_stem TEXT")
    if "edit_rank" not in existing_cols:
        conn.execute(
            "ALTER TABLE media_files ADD COLUMN edit_rank INTEGER NOT NULL DEFAULT 0"
        )
    if "match_reason" not in existing_cols:
        conn.execute("ALTER TABLE media_files ADD COLUMN match_reason TEXT")
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_media_lineage
            ON media_files(source_account, base_stem, status, capture_epoch)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_media_match_reason
            ON media_files(status, match_reason)
        """
    )


def _mig_003_add_library_indexes(conn: sqlite3.Connection) -> None:
    """Add covering indexes for Photo Browser timeline scrubbing and Live Photo companion lookups."""
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_media_status_capture
            ON media_files(status, capture_epoch DESC, id DESC)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_media_dest_path
            ON media_files(dest_path)
        """
    )


def _mig_004_encrypt_refresh_tokens_and_drop_access_token(conn: sqlite3.Connection) -> None:
    """Drop persisted access_token/token_expiry columns and scrub legacy plaintext refresh tokens."""
    existing_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(accounts)").fetchall()
    }
    if "access_token" in existing_cols:
        conn.execute("ALTER TABLE accounts DROP COLUMN access_token")
    if "token_expiry" in existing_cols:
        conn.execute("ALTER TABLE accounts DROP COLUMN token_expiry")

    now_iso = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        UPDATE accounts
        SET refresh_token = '',
            status = 'needs_reauth',
            last_error = ?,
            updated_at = ?
        WHERE refresh_token != ''
          AND refresh_token NOT LIKE ?
        """,
        (
            "OAuth refresh token encryption was enabled — click Reconnect to re-authorize this Google account.",
            now_iso,
            f"{ENCRYPTED_TOKEN_PREFIX}%",
        ),
    )


def _mig_005_add_ignored_dupe_pairs(conn: sqlite3.Connection) -> None:
    """Create ignored_dupe_pairs table and duplicate_of_id index for grouped review & rescans."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ignored_dupe_pairs (
            media_id_a INTEGER NOT NULL REFERENCES media_files(id) ON DELETE CASCADE,
            media_id_b INTEGER NOT NULL REFERENCES media_files(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            PRIMARY KEY (media_id_a, media_id_b),
            CHECK (media_id_a < media_id_b)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ignored_dupe_pairs_b
            ON ignored_dupe_pairs(media_id_b)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_media_duplicate_of
            ON media_files(duplicate_of_id)
            WHERE duplicate_of_id IS NOT NULL
        """
    )


SCHEMA_MIGRATIONS: tuple[tuple[int, str, Callable[[sqlite3.Connection], None]], ...] = (
    (1, "initial_schema", _mig_001_initial_schema),
    (2, "add_edit_lineage_columns", _mig_002_add_edit_lineage),
    (3, "add_library_timeline_indexes", _mig_003_add_library_indexes),
    (
        4,
        "encrypt_refresh_tokens_and_drop_access_token",
        _mig_004_encrypt_refresh_tokens_and_drop_access_token,
    ),
    (5, "add_ignored_dupe_pairs", _mig_005_add_ignored_dupe_pairs),
)


def _tighten_sqlite_file_modes(db_path: Path) -> None:
    """Best-effort 0o600 permissions on SQLite DB and WAL/SHM sidecar files."""
    for candidate in (
        db_path,
        Path(f"{db_path}-wal"),
        Path(f"{db_path}-shm"),
    ):
        try:
            if candidate.exists():
                os.chmod(candidate, 0o600)
        except OSError:
            pass


class DedupeDB:
    """Persistent cross-account SQLite store for accounts, deduplication, and run history."""

    def __init__(self, db_path: Path, *, token_encryption_key: Optional[str] = None) -> None:
        self.db_path = db_path
        self.token_encryption_key = (token_encryption_key or "").strip() or None
        self._token_cipher: Optional[TokenCipher] = (
            TokenCipher(self.token_encryption_key) if self.token_encryption_key else None
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._run_migrations()
        _tighten_sqlite_file_modes(self.db_path)

    def _run_migrations(self) -> None:
        """Apply ordered, versioned SQLite schema migrations tracked via PRAGMA user_version & schema_migrations."""
        current_version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if current_version >= LATEST_SCHEMA_VERSION:
            return

        self._conn.executescript(MIGRATIONS_TABLE_SQL)
        applied_versions = {
            int(row["version"])
            for row in self._conn.execute("SELECT version FROM schema_migrations").fetchall()
        }

        ran_token_scrub_migration = False
        for version, name, migrate_fn in SCHEMA_MIGRATIONS:
            if version <= current_version and version in applied_versions:
                continue
            migrate_fn(self._conn)
            now_iso = datetime.now(timezone.utc).isoformat()
            self._conn.execute(
                """
                INSERT OR IGNORE INTO schema_migrations (version, name, applied_at)
                VALUES (?, ?, ?)
                """,
                (version, name, now_iso),
            )
            self._conn.execute(f"PRAGMA user_version = {int(version)}")
            self._conn.commit()
            if version == 4:
                ran_token_scrub_migration = True

        if ran_token_scrub_migration:
            # Rewrite DB pages so scrubbed legacy plaintext tokens do not linger in freelist pages
            try:
                self._conn.execute("VACUUM")
            except sqlite3.OperationalError:
                pass

    def get_schema_version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def list_schema_migrations(self) -> list[dict[str, Any]]:
        cur = self._conn.execute(
            "SELECT version, name, applied_at FROM schema_migrations ORDER BY version ASC"
        )
        return [
            {
                "version": int(row["version"]),
                "name": str(row["name"]),
                "applied_at": str(row["applied_at"]),
            }
            for row in cur.fetchall()
        ]

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "DedupeDB":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Accounts (OAuth 2.0)
    # ------------------------------------------------------------------

    def list_accounts(self, *, enabled_only: bool = False) -> list[AccountRecord]:
        sql = "SELECT * FROM accounts"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY name ASC"
        cur = self._conn.execute(sql)
        return [_row_to_account(r, self._token_cipher) for r in cur.fetchall()]

    def get_account_by_id(self, account_id: int) -> Optional[AccountRecord]:
        cur = self._conn.execute("SELECT * FROM accounts WHERE id = ? LIMIT 1", (account_id,))
        row = cur.fetchone()
        return _row_to_account(row, self._token_cipher) if row else None

    def get_account_by_name(self, name: str) -> Optional[AccountRecord]:
        cur = self._conn.execute("SELECT * FROM accounts WHERE name = ? LIMIT 1", (name,))
        row = cur.fetchone()
        return _row_to_account(row, self._token_cipher) if row else None

    def upsert_account(
        self,
        *,
        name: str,
        email: Optional[str],
        drive_folder: str,
        refresh_token: str,
        token_uri: str = "https://oauth2.googleapis.com/token",
        scopes: Optional[list[str]] = None,
        enabled: bool = True,
        account_id: Optional[int] = None,
    ) -> AccountRecord:
        if self._token_cipher is None:
            raise TokenEncryptionError(
                "TOKEN_ENCRYPTION_KEY is required to encrypt OAuth refresh tokens before saving."
            )
        clean_name = validate_account_name(name)
        encrypted_refresh_token = self._token_cipher.encrypt(
            refresh_token,
            associated_data=account_refresh_token_aad(clean_name),
        )
        clean_folder = drive_folder.strip().strip("/") or "Takeout"
        now_iso = datetime.now(timezone.utc).isoformat()
        scopes_json = json.dumps(scopes or [])

        if account_id is not None:
            existing = self.get_account_by_id(account_id)
            if existing is not None:
                self._conn.execute(
                    """
                    UPDATE accounts
                    SET name = ?,
                        email = COALESCE(?, email),
                        drive_folder = ?,
                        refresh_token = ?,
                        token_uri = ?,
                        scopes_json = ?,
                        status = 'healthy',
                        last_error = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        email,
                        clean_folder,
                        encrypted_refresh_token,
                        token_uri,
                        scopes_json,
                        now_iso,
                        account_id,
                    ),
                )
                self._conn.commit()
                updated = self.get_account_by_id(account_id)
                assert updated is not None
                return updated

        self._conn.execute(
            """
            INSERT INTO accounts (
                name, email, drive_folder, enabled, refresh_token,
                token_uri, scopes_json, status, last_error,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'healthy', NULL, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                email = COALESCE(excluded.email, accounts.email),
                drive_folder = excluded.drive_folder,
                refresh_token = excluded.refresh_token,
                token_uri = excluded.token_uri,
                scopes_json = excluded.scopes_json,
                status = 'healthy',
                last_error = NULL,
                updated_at = excluded.updated_at
            """,
            (
                clean_name,
                email,
                clean_folder,
                int(enabled),
                encrypted_refresh_token,
                token_uri,
                scopes_json,
                now_iso,
                now_iso,
            ),
        )
        self._conn.commit()
        rec = self.get_account_by_name(clean_name)
        assert rec is not None
        return rec

    def update_account_settings(
        self,
        account_id: int,
        *,
        drive_folder: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> Optional[AccountRecord]:
        existing = self.get_account_by_id(account_id)
        if existing is None:
            return None
        new_folder = (
            drive_folder.strip().strip("/") or "Takeout"
            if drive_folder is not None
            else existing.drive_folder
        )
        new_enabled = existing.enabled if enabled is None else enabled
        now_iso = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            UPDATE accounts
            SET drive_folder = ?, enabled = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_folder, int(new_enabled), now_iso, account_id),
        )
        self._conn.commit()
        return self.get_account_by_id(account_id)

    def update_account_status(
        self,
        account_id: int,
        *,
        status: str,
        last_error: Optional[str] = None,
        last_sync_at: Optional[str] = None,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            UPDATE accounts
            SET status = ?,
                last_error = ?,
                last_sync_at = COALESCE(?, last_sync_at),
                updated_at = ?
            WHERE id = ?
            """,
            (status, last_error, last_sync_at, now_iso, account_id),
        )
        self._conn.commit()

    def get_latest_export_timestamps(self) -> dict[str, str]:
        """Return the newest completed export timestamp (UTC ISO) per account name."""
        latest: dict[str, tuple[datetime, str]] = {}

        def _consider(account_name: str, raw_ts: Optional[str]) -> None:
            dt = _parse_utc_iso(raw_ts)
            if dt is None or not raw_ts:
                return
            existing = latest.get(account_name)
            if existing is None or dt > existing[0]:
                latest[account_name] = (dt, raw_ts)

        for row in self._conn.execute(
            """
            SELECT account, processed_at
            FROM processed_batches
            WHERE status = 'completed'
            """
        ).fetchall():
            _consider(str(row["account"]), row["processed_at"])

        for row in self._conn.execute(
            """
            SELECT source_account, MAX(processed_at) AS max_processed_at
            FROM media_files
            GROUP BY source_account
            """
        ).fetchall():
            _consider(str(row["source_account"]), row["max_processed_at"])

        return {acc: raw for acc, (_dt, raw) in latest.items()}

    def delete_account(self, account_id: int) -> bool:
        cur = self._conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        self._conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Media & Deduplication
    # ------------------------------------------------------------------

    def get_by_raw_sha256(self, raw_sha256: str) -> Optional[MediaRecord]:
        cur = self._conn.execute(
            "SELECT * FROM media_files WHERE raw_sha256 = ? LIMIT 1",
            (raw_sha256,),
        )
        row = cur.fetchone()
        return _row_to_record(row) if row else None

    def get_by_id(self, record_id: int) -> Optional[MediaRecord]:
        cur = self._conn.execute(
            "SELECT * FROM media_files WHERE id = ? LIMIT 1",
            (record_id,),
        )
        row = cur.fetchone()
        return _row_to_record(row) if row else None

    def find_phash_candidates(
        self,
        capture_epoch: int,
        window_seconds: int,
        *,
        include_edited: bool = False,
    ) -> list[MediaRecord]:
        """Return active image records within ±window_seconds of capture_epoch."""
        min_epoch = capture_epoch - window_seconds
        max_epoch = capture_epoch + window_seconds
        edited_clause = "" if include_edited else "AND is_edited = 0"
        cur = self._conn.execute(
            f"""
            SELECT * FROM media_files
            WHERE status = 'active'
              {edited_clause}
              AND phash IS NOT NULL
              AND capture_epoch IS NOT NULL
              AND capture_epoch BETWEEN ? AND ?
            """,
            (min_epoch, max_epoch),
        )
        return [_row_to_record(r) for r in cur.fetchall()]

    def find_lineage_candidates(
        self,
        *,
        source_account: str,
        base_stem: str,
        capture_epoch: Optional[int],
        window_seconds: int,
    ) -> list[MediaRecord]:
        """Return active same-account records sharing normalized base_stem within capture window."""
        if not base_stem:
            return []
        if capture_epoch is not None:
            min_epoch = capture_epoch - window_seconds
            max_epoch = capture_epoch + window_seconds
            cur = self._conn.execute(
                """
                SELECT * FROM media_files
                WHERE status = 'active'
                  AND source_account = ?
                  AND base_stem = ?
                  AND (capture_epoch IS NULL OR capture_epoch BETWEEN ? AND ?)
                """,
                (source_account, base_stem, min_epoch, max_epoch),
            )
        else:
            cur = self._conn.execute(
                """
                SELECT * FROM media_files
                WHERE status = 'active'
                  AND source_account = ?
                  AND base_stem = ?
                """,
                (source_account, base_stem),
            )
        return [_row_to_record(r) for r in cur.fetchall()]

    def insert_media(self, record: MediaRecord) -> int:
        cur = self._conn.execute(
            """
            INSERT INTO media_files (
                raw_sha256, final_sha256, phash, width, height, file_size,
                is_edited, has_gps, has_description, original_filename,
                dest_path, capture_date, capture_epoch, source_account,
                export_batch_id, processed_at, status, duplicate_of_id,
                hamming_distance, base_stem, edit_rank, match_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.raw_sha256,
                record.final_sha256,
                record.phash,
                record.width,
                record.height,
                record.file_size,
                int(record.is_edited),
                int(record.has_gps),
                int(record.has_description),
                record.original_filename,
                record.dest_path,
                record.capture_date,
                record.capture_epoch,
                record.source_account,
                record.export_batch_id,
                record.processed_at,
                record.status,
                record.duplicate_of_id,
                record.hamming_distance,
                record.base_stem,
                int(record.edit_rank),
                record.match_reason,
            ),
        )
        self._conn.commit()
        record.id = int(cur.lastrowid)
        return record.id

    def mark_quarantined(
        self,
        record_id: int,
        quarantine_path: str,
        duplicate_of_id: int,
        hamming_distance: Optional[int],
        *,
        match_reason: str = "phash",
    ) -> None:
        self._conn.execute(
            """
            UPDATE media_files
            SET status = 'quarantined',
                dest_path = ?,
                duplicate_of_id = ?,
                hamming_distance = ?,
                match_reason = ?
            WHERE id = ?
            """,
            (quarantine_path, duplicate_of_id, hamming_distance, match_reason, record_id),
        )
        self._conn.execute(
            """
            UPDATE media_files
            SET duplicate_of_id = ?
            WHERE duplicate_of_id = ? AND id != ?
            """,
            (duplicate_of_id, record_id, duplicate_of_id),
        )
        self._conn.commit()

    def mark_superseded(
        self,
        record_id: int,
        *,
        duplicate_of_id: int,
        match_reason: str = "google_edit",
        hamming_distance: Optional[int] = None,
    ) -> bool:
        """Mark an active or quarantined record as superseded by a higher-rank edit."""
        cur = self._conn.execute(
            """
            UPDATE media_files
            SET status = 'superseded',
                duplicate_of_id = ?,
                hamming_distance = COALESCE(?, hamming_distance),
                match_reason = ?
            WHERE id = ? AND status IN ('active', 'quarantined')
            """,
            (duplicate_of_id, hamming_distance, match_reason, record_id),
        )
        if cur.rowcount == 0:
            self._conn.rollback()
            return False
        self._conn.execute(
            """
            UPDATE media_files
            SET duplicate_of_id = ?
            WHERE duplicate_of_id = ? AND id != ?
            """,
            (duplicate_of_id, record_id, duplicate_of_id),
        )
        self._conn.commit()
        return True

    def promote_quarantined_and_supersede_winner(
        self,
        *,
        loser_id: int,
        loser_new_dest: str,
        winner_id: int,
        match_reason: str = "google_edit",
        hamming_distance: Optional[int] = None,
    ) -> bool:
        """Promote a quarantined edit to active in /photos/ and mark the old original superseded."""
        cur1 = self._conn.execute(
            """
            UPDATE media_files
            SET status = 'active',
                dest_path = ?,
                duplicate_of_id = NULL,
                hamming_distance = NULL,
                match_reason = NULL
            WHERE id = ? AND status = 'quarantined'
            """,
            (loser_new_dest, loser_id),
        )
        if cur1.rowcount == 0:
            self._conn.rollback()
            return False

        cur2 = self._conn.execute(
            """
            UPDATE media_files
            SET status = 'superseded',
                duplicate_of_id = ?,
                hamming_distance = COALESCE(?, hamming_distance),
                match_reason = ?
            WHERE id = ? AND status = 'active'
            """,
            (loser_id, hamming_distance, match_reason, winner_id),
        )
        if cur2.rowcount == 0:
            self._conn.rollback()
            return False

        self._conn.execute(
            """
            UPDATE media_files
            SET duplicate_of_id = ?
            WHERE duplicate_of_id = ? AND id != ?
            """,
            (loser_id, winner_id, loser_id),
        )
        self._conn.commit()
        return True

    def update_edit_lineage(
        self,
        record_id: int,
        *,
        base_stem: str,
        edit_rank: int,
        is_edited: bool,
    ) -> None:
        self._conn.execute(
            """
            UPDATE media_files
            SET base_stem = ?,
                edit_rank = ?,
                is_edited = ?
            WHERE id = ?
            """,
            (base_stem, int(edit_rank), int(is_edited), record_id),
        )
        self._conn.commit()

    def update_match_reason(self, record_id: int, match_reason: str) -> None:
        self._conn.execute(
            "UPDATE media_files SET match_reason = ? WHERE id = ?",
            (match_reason, record_id),
        )
        self._conn.commit()

    def list_reconcile_candidates(self) -> list[MediaRecord]:
        """Return all active and quarantined media rows for retroactive edit reconciliation."""
        cur = self._conn.execute(
            """
            SELECT * FROM media_files
            WHERE status IN ('active', 'quarantined')
            ORDER BY source_account ASC, id ASC
            """
        )
        return [_row_to_record(r) for r in cur.fetchall()]

    def mark_purged(self, record_id: int) -> bool:
        """Mark a quarantined duplicate as purged after deleting it from /dupes_review/.

        Keeps the raw_sha256 row so future full exports continue to skip it automatically.
        """
        cur = self._conn.execute(
            "UPDATE media_files SET status = 'purged' WHERE id = ? AND status = 'quarantined'",
            (record_id,),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def mark_purged_any(self, record_id: int) -> bool:
        """Mark an active or quarantined record as purged and detach any duplicate references."""
        cur = self._conn.execute(
            """
            UPDATE media_files
            SET status = 'purged'
            WHERE id = ? AND status IN ('active', 'quarantined')
            """,
            (record_id,),
        )
        if cur.rowcount == 0:
            self._conn.rollback()
            return False
        self._conn.execute(
            """
            UPDATE media_files
            SET duplicate_of_id = NULL
            WHERE duplicate_of_id = ? AND id != ?
            """,
            (record_id, record_id),
        )
        self._conn.commit()
        return True

    def mark_purged_any_many(self, record_ids: list[int]) -> list[int]:
        """Atomically mark active or quarantined records as purged and detach duplicate pointers."""
        unique_ids = list(dict.fromkeys(int(i) for i in record_ids))
        if not unique_ids:
            return []
        purged_ids: list[int] = []
        chunk_size = 400
        for idx in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[idx : idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"""
                SELECT id FROM media_files
                WHERE id IN ({placeholders}) AND status IN ('active', 'quarantined')
                """,
                chunk,
            ).fetchall()
            chunk_matched = [int(r["id"]) for r in rows]
            if not chunk_matched:
                continue
            m_placeholders = ",".join("?" for _ in chunk_matched)
            self._conn.execute(
                f"UPDATE media_files SET status = 'purged' WHERE id IN ({m_placeholders})",
                chunk_matched,
            )
            self._conn.execute(
                f"UPDATE media_files SET duplicate_of_id = NULL WHERE duplicate_of_id IN ({m_placeholders})",
                chunk_matched,
            )
            purged_ids.extend(chunk_matched)
        self._conn.commit()
        return purged_ids

    # ------------------------------------------------------------------
    # Library Photo Browser Queries & Live Photo Pairing
    # ------------------------------------------------------------------

    @staticmethod
    def _build_library_where(
        *,
        account: Optional[str] = None,
        media_type: Optional[str] = None,
        search: Optional[str] = None,
    ) -> tuple[str, list[Any]]:
        clauses = ["status = 'active'"]
        params: list[Any] = []
        if account:
            clauses.append("source_account = ?")
            params.append(account)
        if media_type in {"photo", "video"}:
            vid_exts = sorted(VIDEO_EXTENSIONS)
            vid_expr = " OR ".join("LOWER(dest_path) LIKE ?" for _ in vid_exts)
            vid_params = [f"%{ext}" for ext in vid_exts]
            if media_type == "video":
                clauses.append(f"({vid_expr})")
            else:
                clauses.append(f"NOT ({vid_expr})")
            params.extend(vid_params)
        if search:
            like = f"%{search.lower()}%"
            clauses.append("(LOWER(original_filename) LIKE ? OR LOWER(dest_path) LIKE ?)")
            params.extend([like, like])
        return " AND ".join(clauses), params

    @staticmethod
    def _library_order_sql(sort: str) -> str:
        if sort == "oldest":
            return "CASE WHEN capture_epoch IS NULL THEN 1 ELSE 0 END ASC, capture_epoch ASC, id ASC"
        return "CASE WHEN capture_epoch IS NULL THEN 1 ELSE 0 END ASC, capture_epoch DESC, id DESC"

    def list_library_timeline(
        self,
        *,
        tz_name: str = "UTC",
        account: Optional[str] = None,
        media_type: Optional[str] = None,
        search: Optional[str] = None,
        sort: str = "newest",
    ) -> dict[str, Any]:
        """Return ordered monthly and yearly timeline buckets with exact pagination offsets."""
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = timezone.utc

        where_sql, params = self._build_library_where(
            account=account,
            media_type=media_type,
            search=search,
        )
        order_sql = self._library_order_sql(sort)
        cur = self._conn.execute(
            f"SELECT capture_epoch, capture_date FROM media_files WHERE {where_sql} ORDER BY {order_sql}",
            params,
        )

        buckets: list[dict[str, Any]] = []
        bucket_index: dict[str, int] = {}
        years: list[dict[str, Any]] = []
        year_index: dict[int, int] = {}
        total = 0

        for row in cur:
            epoch = row["capture_epoch"]
            dt_local: Optional[datetime] = None
            if epoch is not None:
                try:
                    dt_local = datetime.fromtimestamp(int(epoch), tz=timezone.utc).astimezone(tz)
                except (OverflowError, OSError, ValueError):
                    dt_local = None
            elif row["capture_date"]:
                try:
                    parsed = datetime.fromisoformat(str(row["capture_date"]))
                    dt_local = (
                        parsed.astimezone(tz)
                        if parsed.tzinfo is not None
                        else parsed.replace(tzinfo=tz)
                    )
                except ValueError:
                    dt_local = None

            if dt_local is not None:
                key = f"{dt_local.year:04d}-{dt_local.month:02d}"
                label = dt_local.strftime("%b %Y")
                yr: Optional[int] = dt_local.year
                mo: Optional[int] = dt_local.month
            else:
                key = "unknown"
                label = "Unknown Date"
                yr = None
                mo = None

            if key not in bucket_index:
                bucket_index[key] = len(buckets)
                buckets.append(
                    {
                        "key": key,
                        "year": yr,
                        "month": mo,
                        "label": label,
                        "count": 0,
                        "offset": total,
                    }
                )
            buckets[bucket_index[key]]["count"] += 1

            if yr is not None:
                if yr not in year_index:
                    year_index[yr] = len(years)
                    years.append({"year": yr, "count": 0, "offset": total})
                years[year_index[yr]]["count"] += 1

            total += 1

        return {
            "total": total,
            "buckets": buckets,
            "years": years,
        }

    def list_library_media(
        self,
        *,
        offset: int = 0,
        limit: int = 80,
        account: Optional[str] = None,
        media_type: Optional[str] = None,
        search: Optional[str] = None,
        sort: str = "newest",
    ) -> tuple[int, list[MediaRecord]]:
        """Return (total, page_records) of active library items matching filters."""
        where_sql, params = self._build_library_where(
            account=account,
            media_type=media_type,
            search=search,
        )
        order_sql = self._library_order_sql(sort)
        total = int(
            self._conn.execute(
                f"SELECT COUNT(*) FROM media_files WHERE {where_sql}",
                params,
            ).fetchone()[0]
        )
        rows = self._conn.execute(
            f"""
            SELECT * FROM media_files
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*params, max(1, int(limit)), max(0, int(offset))],
        ).fetchall()
        return total, [_row_to_record(r) for r in rows]

    def find_live_photo_companions(
        self,
        records: list[MediaRecord],
    ) -> dict[int, list[MediaRecord]]:
        """Map active Live Photo still record IDs to any matching active companion video records."""
        candidate_to_still_ids: dict[str, list[int]] = {}
        ext_variants: list[str] = []
        for ext in sorted(LIVE_PHOTO_VIDEO_EXTS):
            ext_variants.append(ext.lower())
            ext_variants.append(ext.upper())

        for rec in records:
            if rec.id is None or rec.status != "active":
                continue
            p = Path(rec.dest_path)
            if p.suffix.lower() not in LIVE_PHOTO_STILL_EXTS:
                continue
            base_prefix = str(p.with_suffix(""))
            for ext in ext_variants:
                cand = f"{base_prefix}{ext}"
                candidate_to_still_ids.setdefault(cand, []).append(rec.id)

        if not candidate_to_still_ids:
            return {}

        all_candidates = list(candidate_to_still_ids.keys())
        result: dict[int, list[MediaRecord]] = {}
        chunk_size = 400
        for idx in range(0, len(all_candidates), chunk_size):
            chunk = all_candidates[idx : idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"""
                SELECT * FROM media_files
                WHERE status = 'active' AND dest_path IN ({placeholders})
                """,
                chunk,
            ).fetchall()
            for row in rows:
                vid = _row_to_record(row)
                for still_id in candidate_to_still_ids.get(vid.dest_path, ()):
                    if vid.id != still_id:
                        result.setdefault(still_id, []).append(vid)
        return result

    def mark_purged_both(self, loser_id: int, winner_id: int) -> bool:
        """Mark both a quarantined duplicate and its active winner as purged in one transaction.

        Keeps both raw_sha256 rows so future full exports skip both files automatically.
        """
        cur1 = self._conn.execute(
            "UPDATE media_files SET status = 'purged' WHERE id = ? AND status = 'quarantined'",
            (loser_id,),
        )
        if cur1.rowcount == 0:
            self._conn.rollback()
            return False

        cur2 = self._conn.execute(
            "UPDATE media_files SET status = 'purged' WHERE id = ? AND status = 'active'",
            (winner_id,),
        )
        if cur2.rowcount == 0:
            self._conn.rollback()
            return False

        # Detach any other quarantined copies that pointed at the purged winner
        self._conn.execute(
            """
            UPDATE media_files
            SET duplicate_of_id = NULL
            WHERE duplicate_of_id = ? AND id != ?
            """,
            (winner_id, loser_id),
        )
        self._conn.commit()
        return True

    def mark_restored_active(
        self,
        record_id: int,
        *,
        dest_path: str,
        ignore_with_ids: Optional[list[int]] = None,
    ) -> bool:
        """Restore a quarantined duplicate back to active status inside /photos/."""
        cur = self._conn.execute(
            """
            UPDATE media_files
            SET status = 'active',
                dest_path = ?,
                duplicate_of_id = NULL,
                hamming_distance = NULL,
                match_reason = NULL
            WHERE id = ? AND status = 'quarantined'
            """,
            (dest_path, record_id),
        )
        if cur.rowcount == 0:
            self._conn.rollback()
            return False
        if ignore_with_ids:
            now_iso = datetime.now(timezone.utc).isoformat()
            for partner_id in ignore_with_ids:
                if partner_id and partner_id != record_id:
                    a, b = (record_id, partner_id) if record_id < partner_id else (partner_id, record_id)
                    self._conn.execute(
                        """
                        INSERT OR IGNORE INTO ignored_dupe_pairs (media_id_a, media_id_b, created_at)
                        VALUES (?, ?, ?)
                        """,
                        (a, b, now_iso),
                    )
        self._conn.commit()
        return True

    def record_ignored_dupe_pairs(self, media_ids: list[int]) -> int:
        """Record all unordered pairs among media_ids so future scans do not re-flag them."""
        unique_ids = sorted({int(i) for i in media_ids if i is not None})
        if len(unique_ids) < 2:
            return 0
        now_iso = datetime.now(timezone.utc).isoformat()
        inserted = 0
        for i in range(len(unique_ids)):
            a = unique_ids[i]
            for j in range(i + 1, len(unique_ids)):
                b = unique_ids[j]
                cur = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO ignored_dupe_pairs (media_id_a, media_id_b, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (a, b, now_iso),
                )
                inserted += cur.rowcount
        self._conn.commit()
        return inserted

    def list_ignored_dupe_pairs(self) -> set[tuple[int, int]]:
        """Return all persisted (media_id_a, media_id_b) kept-together pairs."""
        rows = self._conn.execute(
            "SELECT media_id_a, media_id_b FROM ignored_dupe_pairs"
        ).fetchall()
        return {(int(r["media_id_a"]), int(r["media_id_b"])) for r in rows}

    def count_ignored_dupe_pairs(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM ignored_dupe_pairs").fetchone()
        return int(row[0]) if row else 0

    def update_image_metrics(
        self,
        record_id: int,
        *,
        phash: str,
        width: Optional[int],
        height: Optional[int],
    ) -> None:
        """Backfill perceptual hash and pixel dimensions on an existing media record."""
        self._conn.execute(
            """
            UPDATE media_files
            SET phash = ?,
                width = COALESCE(?, width),
                height = COALESCE(?, height)
            WHERE id = ?
            """,
            (phash, width, height, record_id),
        )
        self._conn.commit()

    def list_active_images_for_dupe_scan(
        self,
        *,
        account: Optional[str] = None,
        include_edited: bool = True,
    ) -> list[MediaRecord]:
        """Return active media rows ordered by capture_epoch for retroactive duplicate scanning."""
        clauses = ["status = 'active'"]
        params: list[Any] = []
        if account:
            clauses.append("source_account = ?")
            params.append(account)
        if not include_edited:
            clauses.append("is_edited = 0")
        where_sql = " AND ".join(clauses)
        cur = self._conn.execute(
            f"""
            SELECT * FROM media_files
            WHERE {where_sql}
            ORDER BY CASE WHEN capture_epoch IS NULL THEN 1 ELSE 0 END ASC,
                     capture_epoch ASC,
                     id ASC
            """,
            params,
        )
        return [_row_to_record(r) for r in cur.fetchall()]

    def resolve_dupe_group(
        self,
        *,
        promoted_dests: dict[int, str],
        kept_ids: list[int],
        purged_ids: list[int],
    ) -> int:
        """Atomically promote kept quarantined copies, purge unwanted copies, and record co-kept pairs.

        Returns the number of newly persisted ignored_dupe_pairs entries.
        """
        clean_kept = list(dict.fromkeys(int(i) for i in kept_ids))
        clean_purged = list(dict.fromkeys(int(i) for i in purged_ids))
        promoted_set = {int(i) for i in promoted_dests.keys()}

        try:
            for rec_id, new_dest in promoted_dests.items():
                cur = self._conn.execute(
                    """
                    UPDATE media_files
                    SET status = 'active',
                        dest_path = ?,
                        duplicate_of_id = NULL,
                        hamming_distance = NULL,
                        match_reason = NULL
                    WHERE id = ? AND status = 'quarantined'
                    """,
                    (new_dest, int(rec_id)),
                )
                if cur.rowcount == 0:
                    self._conn.rollback()
                    raise ValueError(f"Record {rec_id} is no longer quarantined")

            for rec_id in clean_purged:
                cur = self._conn.execute(
                    """
                    UPDATE media_files
                    SET status = 'purged'
                    WHERE id = ? AND status IN ('active', 'quarantined')
                    """,
                    (rec_id,),
                )
                if cur.rowcount == 0:
                    self._conn.rollback()
                    raise ValueError(f"Record {rec_id} is no longer active or quarantined")

            # Re-point any remaining quarantined rows outside this resolution that referenced a purged winner
            if clean_purged:
                new_anchor = clean_kept[0] if clean_kept else None
                placeholders = ",".join("?" for _ in clean_purged)
                excluded = list(promoted_set | set(clean_purged))
                if excluded:
                    ex_placeholders = ",".join("?" for _ in excluded)
                    self._conn.execute(
                        f"""
                        UPDATE media_files
                        SET duplicate_of_id = ?
                        WHERE status = 'quarantined'
                          AND duplicate_of_id IN ({placeholders})
                          AND id NOT IN ({ex_placeholders})
                        """,
                        [new_anchor, *clean_purged, *excluded],
                    )
                else:
                    self._conn.execute(
                        f"""
                        UPDATE media_files
                        SET duplicate_of_id = ?
                        WHERE status = 'quarantined'
                          AND duplicate_of_id IN ({placeholders})
                        """,
                        [new_anchor, *clean_purged],
                    )

            ignored_added = 0
            if len(clean_kept) >= 2:
                now_iso = datetime.now(timezone.utc).isoformat()
                sorted_kept = sorted(clean_kept)
                for i in range(len(sorted_kept)):
                    a = sorted_kept[i]
                    for j in range(i + 1, len(sorted_kept)):
                        b = sorted_kept[j]
                        cur = self._conn.execute(
                            """
                            INSERT OR IGNORE INTO ignored_dupe_pairs (media_id_a, media_id_b, created_at)
                            VALUES (?, ?, ?)
                            """,
                            (a, b, now_iso),
                        )
                        ignored_added += cur.rowcount

            self._conn.commit()
            return ignored_added
        except Exception:
            self._conn.rollback()
            raise

    def update_restored_media(
        self,
        record_id: int,
        *,
        dest_path: str,
        final_sha256: str,
        file_size: int,
        has_gps: bool,
        has_description: bool,
        processed_at: str,
    ) -> bool:
        """Refresh file metadata on an existing active/quarantined row after restoring a missing file."""
        cur = self._conn.execute(
            """
            UPDATE media_files
            SET dest_path = ?,
                final_sha256 = ?,
                file_size = ?,
                has_gps = ?,
                has_description = ?,
                processed_at = ?
            WHERE id = ? AND status IN ('active', 'quarantined')
            """,
            (
                dest_path,
                final_sha256,
                file_size,
                1 if has_gps else 0,
                1 if has_description else 0,
                processed_at,
                record_id,
            ),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def swap_quarantined_and_winner(
        self,
        *,
        loser_id: int,
        loser_new_dest: str,
        winner_id: int,
        winner_new_quarantine: str,
        hamming_distance: Optional[int],
        match_reason: Optional[str] = None,
    ) -> bool:
        """Atomically promote a quarantined file to active winner and quarantine the old winner."""
        cur1 = self._conn.execute(
            """
            UPDATE media_files
            SET status = 'active',
                dest_path = ?,
                duplicate_of_id = NULL,
                hamming_distance = NULL,
                match_reason = NULL
            WHERE id = ? AND status = 'quarantined'
            """,
            (loser_new_dest, loser_id),
        )
        if cur1.rowcount == 0:
            self._conn.rollback()
            return False

        cur2 = self._conn.execute(
            """
            UPDATE media_files
            SET status = 'quarantined',
                dest_path = ?,
                duplicate_of_id = ?,
                hamming_distance = ?,
                match_reason = COALESCE(?, match_reason)
            WHERE id = ? AND status = 'active'
            """,
            (winner_new_quarantine, loser_id, hamming_distance, match_reason, winner_id),
        )
        if cur2.rowcount == 0:
            self._conn.rollback()
            return False

        # Re-point any other quarantined copies that referenced the old winner
        self._conn.execute(
            """
            UPDATE media_files
            SET duplicate_of_id = ?
            WHERE duplicate_of_id = ? AND id != ?
            """,
            (loser_id, winner_id, loser_id),
        )
        self._conn.commit()
        return True

    def promote_quarantined_and_purge_winner(
        self,
        *,
        loser_id: int,
        loser_new_dest: str,
        winner_id: int,
        hamming_distance: Optional[int],
    ) -> bool:
        """Atomically promote a quarantined copy to active winner and purge the replaced winner."""
        cur1 = self._conn.execute(
            """
            UPDATE media_files
            SET status = 'active',
                dest_path = ?,
                duplicate_of_id = NULL,
                hamming_distance = NULL,
                match_reason = NULL
            WHERE id = ? AND status = 'quarantined'
            """,
            (loser_new_dest, loser_id),
        )
        if cur1.rowcount == 0:
            self._conn.rollback()
            return False

        cur2 = self._conn.execute(
            """
            UPDATE media_files
            SET status = 'purged',
                duplicate_of_id = ?,
                hamming_distance = ?
            WHERE id = ? AND status = 'active'
            """,
            (loser_id, hamming_distance, winner_id),
        )
        if cur2.rowcount == 0:
            self._conn.rollback()
            return False

        # Re-point any other quarantined copies that referenced the old winner
        self._conn.execute(
            """
            UPDATE media_files
            SET duplicate_of_id = ?
            WHERE duplicate_of_id = ? AND id != ?
            """,
            (loser_id, winner_id, loser_id),
        )
        self._conn.commit()
        return True

    def mark_purged_many(self, record_ids: list[int]) -> int:
        """Bulk-mark quarantined records as purged in a single SQLite transaction."""
        if not record_ids:
            return 0
        total = 0
        # Chunk to stay well under SQLite's max variable limit (999)
        for i in range(0, len(record_ids), 500):
            chunk = record_ids[i : i + 500]
            placeholders = ",".join("?" for _ in chunk)
            cur = self._conn.execute(
                f"UPDATE media_files SET status = 'purged' WHERE status = 'quarantined' AND id IN ({placeholders})",
                chunk,
            )
            total += cur.rowcount
        self._conn.commit()
        return total

    def list_all_quarantined_files(
        self,
        *,
        account: Optional[str] = None,
        max_distance: Optional[int] = None,
        match_reason: Optional[str] = None,
    ) -> list[tuple[int, str]]:
        """Return lightweight (id, dest_path) tuples for quarantined rows matching optional filters."""
        where_clauses = ["status = 'quarantined'"]
        params: list[Any] = []
        if account:
            where_clauses.append("source_account = ?")
            params.append(account)
        if max_distance is not None:
            where_clauses.append("hamming_distance IS NOT NULL AND hamming_distance <= ?")
            params.append(max_distance)
        if match_reason == "google_edit":
            where_clauses.append("match_reason = 'google_edit'")
        elif match_reason == "phash":
            where_clauses.append("(match_reason = 'phash' OR match_reason IS NULL)")
        where_sql = " AND ".join(where_clauses)
        cur = self._conn.execute(
            f"SELECT id, dest_path FROM media_files WHERE {where_sql}",
            params,
        )
        return [(int(row["id"]), str(row["dest_path"])) for row in cur.fetchall()]

    def list_quarantined_pairs_paginated(
        self,
        *,
        page: int = 1,
        page_size: int = 24,
        offset: Optional[int] = None,
        account: Optional[str] = None,
        max_distance: Optional[int] = None,
        match_reason: Optional[str] = None,
        sort: str = "closest",
        order: Optional[str] = None,
    ) -> tuple[int, list[tuple[MediaRecord, Optional[MediaRecord]]]]:
        """Return (total_count, page_of_(loser, winner)_pairs) using a single SQL LEFT JOIN."""
        where_clauses = ["q.status = 'quarantined'"]
        params: list[Any] = []

        if account:
            where_clauses.append("q.source_account = ?")
            params.append(account)
        if max_distance is not None:
            where_clauses.append("q.hamming_distance IS NOT NULL AND q.hamming_distance <= ?")
            params.append(max_distance)
        if match_reason == "google_edit":
            where_clauses.append("q.match_reason = 'google_edit'")
        elif match_reason == "phash":
            where_clauses.append("(q.match_reason = 'phash' OR q.match_reason IS NULL)")

        where_sql = " AND ".join(where_clauses)

        count_cur = self._conn.execute(
            f"SELECT COUNT(*) FROM media_files q WHERE {where_sql}",
            params,
        )
        total = int(count_cur.fetchone()[0])
        if total == 0:
            return 0, []

        # Normalize legacy sort aliases ("newest" -> "captured", "largest" -> "size")
        sort_key = {
            "closest": "closest",
            "captured": "captured",
            "newest": "captured",
            "size": "size",
            "largest": "size",
        }.get(sort, "closest")

        default_orders = {
            "closest": "asc",
            "captured": "desc",
            "size": "desc",
        }
        direction = order.lower() if order and order.lower() in {"asc", "desc"} else default_orders[sort_key]
        dir_sql = "ASC" if direction == "asc" else "DESC"

        if sort_key == "captured":
            # Keep unknown-date rows (NULL capture_epoch) at the bottom in both asc & desc
            order_sql = (
                f"q.capture_epoch IS NULL ASC, q.capture_epoch {dir_sql}, q.id {dir_sql}"
            )
        elif sort_key == "size":
            order_sql = f"q.file_size {dir_sql}, q.id {dir_sql}"
        else:
            # closest (pHash Hamming distance), with capture_epoch tie-breaker
            order_sql = (
                f"q.hamming_distance IS NULL ASC, q.hamming_distance {dir_sql}, "
                f"q.capture_epoch IS NULL ASC, q.capture_epoch DESC, q.id DESC"
            )

        effective_offset = max(0, offset) if offset is not None else max(0, (page - 1) * page_size)

        cols = (
            "id",
            "raw_sha256",
            "final_sha256",
            "phash",
            "width",
            "height",
            "file_size",
            "is_edited",
            "has_gps",
            "has_description",
            "original_filename",
            "dest_path",
            "capture_date",
            "capture_epoch",
            "source_account",
            "export_batch_id",
            "processed_at",
            "status",
            "duplicate_of_id",
            "hamming_distance",
            "base_stem",
            "edit_rank",
            "match_reason",
        )
        select_q = ", ".join(f"q.{c} AS q_{c}" for c in cols)
        select_w = ", ".join(f"w.{c} AS w_{c}" for c in cols)

        cur = self._conn.execute(
            f"""
            SELECT {select_q}, {select_w}
            FROM media_files q
            LEFT JOIN media_files w ON q.duplicate_of_id = w.id
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, effective_offset],
        )

        def _extract(row: sqlite3.Row, prefix: str) -> Optional[MediaRecord]:
            if row[f"{prefix}id"] is None:
                return None
            return MediaRecord(
                id=row[f"{prefix}id"],
                raw_sha256=row[f"{prefix}raw_sha256"],
                final_sha256=row[f"{prefix}final_sha256"],
                phash=row[f"{prefix}phash"],
                width=row[f"{prefix}width"],
                height=row[f"{prefix}height"],
                file_size=row[f"{prefix}file_size"],
                is_edited=bool(row[f"{prefix}is_edited"]),
                has_gps=bool(row[f"{prefix}has_gps"]),
                has_description=bool(row[f"{prefix}has_description"]),
                original_filename=row[f"{prefix}original_filename"],
                dest_path=row[f"{prefix}dest_path"],
                capture_date=row[f"{prefix}capture_date"],
                capture_epoch=row[f"{prefix}capture_epoch"],
                source_account=row[f"{prefix}source_account"],
                export_batch_id=row[f"{prefix}export_batch_id"],
                processed_at=row[f"{prefix}processed_at"],
                status=row[f"{prefix}status"],
                duplicate_of_id=row[f"{prefix}duplicate_of_id"],
                hamming_distance=row[f"{prefix}hamming_distance"],
                base_stem=row[f"{prefix}base_stem"],
                edit_rank=int(row[f"{prefix}edit_rank"]) if row[f"{prefix}edit_rank"] is not None else 0,
                match_reason=row[f"{prefix}match_reason"],
            )

        pairs = [(_extract(r, "q_"), _extract(r, "w_")) for r in cur.fetchall()]
        return total, [(l, w) for l, w in pairs if l is not None]

    def list_quarantined_pairs(self) -> list[tuple[MediaRecord, Optional[MediaRecord]]]:
        """Return (quarantined_loser, active_winner) pairs (single JOIN)."""
        _total, pairs = self.list_quarantined_pairs_paginated(page=1, page_size=100_000)
        return pairs

    def _collect_filtered_dupe_groups(
        self,
        *,
        account: Optional[str] = None,
        max_distance: Optional[int] = None,
        match_reason: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Group all quarantined duplicates by duplicate_of_id and apply full-group filter matching.

        When any filter is active, a group is included if ANY photo in the group matches the
        active filter criteria, and the FULL group (winner + all quarantined siblings) is returned.
        """
        cols = (
            "id",
            "raw_sha256",
            "final_sha256",
            "phash",
            "width",
            "height",
            "file_size",
            "is_edited",
            "has_gps",
            "has_description",
            "original_filename",
            "dest_path",
            "capture_date",
            "capture_epoch",
            "source_account",
            "export_batch_id",
            "processed_at",
            "status",
            "duplicate_of_id",
            "hamming_distance",
            "base_stem",
            "edit_rank",
            "match_reason",
        )
        select_q = ", ".join(f"q.{c} AS q_{c}" for c in cols)
        select_w = ", ".join(f"w.{c} AS w_{c}" for c in cols)

        cur = self._conn.execute(
            f"""
            SELECT {select_q}, {select_w}
            FROM media_files q
            LEFT JOIN media_files w ON q.duplicate_of_id = w.id
            WHERE q.status = 'quarantined'
            ORDER BY q.id ASC
            """
        )

        def _extract(row: sqlite3.Row, prefix: str) -> Optional[MediaRecord]:
            if row[f"{prefix}id"] is None:
                return None
            return MediaRecord(
                id=row[f"{prefix}id"],
                raw_sha256=row[f"{prefix}raw_sha256"],
                final_sha256=row[f"{prefix}final_sha256"],
                phash=row[f"{prefix}phash"],
                width=row[f"{prefix}width"],
                height=row[f"{prefix}height"],
                file_size=row[f"{prefix}file_size"],
                is_edited=bool(row[f"{prefix}is_edited"]),
                has_gps=bool(row[f"{prefix}has_gps"]),
                has_description=bool(row[f"{prefix}has_description"]),
                original_filename=row[f"{prefix}original_filename"],
                dest_path=row[f"{prefix}dest_path"],
                capture_date=row[f"{prefix}capture_date"],
                capture_epoch=row[f"{prefix}capture_epoch"],
                source_account=row[f"{prefix}source_account"],
                export_batch_id=row[f"{prefix}export_batch_id"],
                processed_at=row[f"{prefix}processed_at"],
                status=row[f"{prefix}status"],
                duplicate_of_id=row[f"{prefix}duplicate_of_id"],
                hamming_distance=row[f"{prefix}hamming_distance"],
                base_stem=row[f"{prefix}base_stem"],
                edit_rank=int(row[f"{prefix}edit_rank"]) if row[f"{prefix}edit_rank"] is not None else 0,
                match_reason=row[f"{prefix}match_reason"],
            )

        buckets: dict[str, dict[str, Any]] = {}
        for row in cur.fetchall():
            loser = _extract(row, "q_")
            if loser is None or loser.id is None:
                continue
            raw_winner = _extract(row, "w_")
            winner = raw_winner if (raw_winner is not None and raw_winner.status == "active") else None
            if winner is not None and winner.id is not None:
                group_key = f"winner-{winner.id}"
                anchor_id = winner.id
            elif loser.duplicate_of_id is not None:
                group_key = f"detached-{loser.duplicate_of_id}"
                anchor_id = loser.duplicate_of_id
            else:
                group_key = f"orphan-{loser.id}"
                anchor_id = loser.id

            entry = buckets.get(group_key)
            if entry is None:
                entry = {
                    "group_id": group_key,
                    "anchor_id": anchor_id,
                    "winner": winner,
                    "losers": [],
                }
                buckets[group_key] = entry
            entry["losers"].append(loser)

        filtered_groups: list[dict[str, Any]] = []
        for entry in buckets.values():
            winner: Optional[MediaRecord] = entry["winner"]
            losers: list[MediaRecord] = entry["losers"]
            losers.sort(
                key=lambda rec: (
                    rec.hamming_distance is None,
                    rec.hamming_distance if rec.hamming_distance is not None else 999,
                    -rec.resolution,
                    -rec.file_size,
                    rec.id or 0,
                )
            )

            # Full-group filter matching: include entire group if any photo matches each active filter
            if account:
                in_winner = winner is not None and winner.source_account == account
                in_losers = any(l.source_account == account for l in losers)
                if not (in_winner or in_losers):
                    continue
            if match_reason == "google_edit":
                if not any(l.match_reason == "google_edit" for l in losers):
                    continue
            elif match_reason == "phash":
                if not any((l.match_reason == "phash" or l.match_reason is None) for l in losers):
                    continue
            if max_distance is not None:
                if not any(
                    l.hamming_distance is not None and l.hamming_distance <= max_distance
                    for l in losers
                ):
                    continue

            distances = [l.hamming_distance for l in losers if l.hamming_distance is not None]
            min_dist = min(distances) if distances else None
            max_dist = max(distances) if distances else None
            reasons = sorted({(l.match_reason or "phash") for l in losers})
            cap_epoch = (
                winner.capture_epoch
                if (winner is not None and winner.capture_epoch is not None)
                else max((l.capture_epoch for l in losers if l.capture_epoch is not None), default=None)
            )
            cap_date = (
                winner.capture_date
                if (winner is not None and winner.capture_date)
                else next((l.capture_date for l in losers if l.capture_date), None)
            )
            total_quarantined_bytes = sum(l.file_size for l in losers)
            member_count = (1 if winner is not None else 0) + len(losers)

            entry.update(
                {
                    "losers": losers,
                    "min_distance": min_dist,
                    "max_distance": max_dist,
                    "match_reasons": reasons,
                    "capture_epoch": cap_epoch,
                    "capture_date": cap_date,
                    "total_quarantined_bytes": total_quarantined_bytes,
                    "member_count": member_count,
                }
            )
            filtered_groups.append(entry)

        return filtered_groups

    def list_quarantined_groups_paginated(
        self,
        *,
        page: int = 1,
        page_size: int = 12,
        offset: Optional[int] = None,
        account: Optional[str] = None,
        max_distance: Optional[int] = None,
        match_reason: Optional[str] = None,
        sort: str = "closest",
        order: Optional[str] = None,
    ) -> tuple[int, int, list[dict[str, Any]]]:
        """Return (total_groups, total_quarantined_files, page_groups) grouped by duplicate_of_id."""
        groups = self._collect_filtered_dupe_groups(
            account=account,
            max_distance=max_distance,
            match_reason=match_reason,
        )
        total_groups = len(groups)
        total_quarantined = sum(len(g["losers"]) for g in groups)
        if total_groups == 0:
            return 0, 0, []

        sort_key = {
            "closest": "closest",
            "captured": "captured",
            "newest": "captured",
            "size": "size",
            "largest": "size",
            "group_size": "group_size",
        }.get(sort, "closest")
        default_orders = {
            "closest": "asc",
            "captured": "desc",
            "size": "desc",
            "group_size": "desc",
        }
        direction = (
            order.lower()
            if order and order.lower() in {"asc", "desc"}
            else default_orders[sort_key]
        )
        is_asc = direction == "asc"

        if sort_key == "captured":
            def _cap_key(g: dict[str, Any]) -> tuple[Any, ...]:
                ep = g["capture_epoch"]
                if ep is None:
                    return (1, 0, -g["anchor_id"])
                return (0, ep if is_asc else -ep, g["anchor_id"] if is_asc else -g["anchor_id"])

            groups.sort(key=_cap_key)
        elif sort_key == "size":
            def _size_key(g: dict[str, Any]) -> tuple[Any, ...]:
                sz = g["total_quarantined_bytes"]
                return (sz if is_asc else -sz, g["anchor_id"] if is_asc else -g["anchor_id"])

            groups.sort(key=_size_key)
        elif sort_key == "group_size":
            def _gsize_key(g: dict[str, Any]) -> tuple[Any, ...]:
                cnt = g["member_count"]
                min_d = g["min_distance"] if g["min_distance"] is not None else 999
                return (cnt if is_asc else -cnt, min_d, -g["anchor_id"])

            groups.sort(key=_gsize_key)
        else:
            def _closest_key(g: dict[str, Any]) -> tuple[Any, ...]:
                md = g["min_distance"]
                ep = g["capture_epoch"]
                ep_key = (0, -ep) if ep is not None else (1, 0)
                if md is None:
                    return (1, 0, ep_key, -g["anchor_id"])
                return (0, md if is_asc else -md, ep_key, -g["anchor_id"])

            groups.sort(key=_closest_key)

        effective_offset = max(0, offset) if offset is not None else max(0, (page - 1) * page_size)
        page_slice = groups[effective_offset : effective_offset + max(1, page_size)]
        return total_groups, total_quarantined, page_slice

    def list_quarantined_files_for_matching_groups(
        self,
        *,
        account: Optional[str] = None,
        max_distance: Optional[int] = None,
        match_reason: Optional[str] = None,
    ) -> list[tuple[int, str]]:
        """Return (id, dest_path) for every quarantined file in groups matching full-group filters."""
        groups = self._collect_filtered_dupe_groups(
            account=account,
            max_distance=max_distance,
            match_reason=match_reason,
        )
        files: list[tuple[int, str]] = []
        for g in groups:
            for loser in g["losers"]:
                if loser.id is not None:
                    files.append((int(loser.id), str(loser.dest_path)))
        return files

    def update_metadata_after_rescue(
        self,
        record_id: int,
        *,
        final_sha256: str,
        file_size: int,
        has_gps: bool,
        has_description: bool,
    ) -> None:
        self._conn.execute(
            """
            UPDATE media_files
            SET final_sha256 = ?,
                file_size = ?,
                has_gps = ?,
                has_description = ?
            WHERE id = ?
            """,
            (final_sha256, file_size, int(has_gps), int(has_description), record_id),
        )
        self._conn.commit()

    def get_library_stats(self) -> dict[str, int]:
        cur = self._conn.execute(
            """
            SELECT status, COUNT(*) AS cnt, COALESCE(SUM(file_size), 0) AS total_bytes
            FROM media_files
            GROUP BY status
            """
        )
        counts: dict[str, int] = {}
        sizes: dict[str, int] = {}
        for row in cur.fetchall():
            st = str(row["status"])
            counts[st] = int(row["cnt"])
            sizes[st] = int(row["total_bytes"] or 0)
        purged_bytes = sizes.get("purged", 0)
        superseded_bytes = sizes.get("superseded", 0)
        return {
            "active": counts.get("active", 0),
            "quarantined": counts.get("quarantined", 0),
            "superseded": counts.get("superseded", 0),
            "purged": counts.get("purged", 0),
            "total": sum(counts.values()),
            "active_bytes": sizes.get("active", 0),
            "quarantined_bytes": sizes.get("quarantined", 0),
            "superseded_bytes": superseded_bytes,
            "purged_bytes": purged_bytes,
            "reclaimed_bytes": purged_bytes + superseded_bytes,
        }

    def get_storage_by_account(self) -> list[dict[str, Any]]:
        """Return active library item counts and byte totals grouped by source_account."""
        cur = self._conn.execute(
            """
            SELECT source_account, COUNT(*) AS cnt, COALESCE(SUM(file_size), 0) AS total_bytes
            FROM media_files
            WHERE status = 'active'
            GROUP BY source_account
            ORDER BY total_bytes DESC, source_account ASC
            """
        )
        return [
            {
                "account": str(row["source_account"]),
                "count": int(row["cnt"]),
                "bytes": int(row["total_bytes"] or 0),
            }
            for row in cur.fetchall()
        ]

    # ------------------------------------------------------------------
    # Batches & Run History
    # ------------------------------------------------------------------

    def record_batch(
        self,
        account: str,
        batch_id: str,
        status: str,
        stats: dict[str, Any],
        *,
        processed_at: Optional[str] = None,
    ) -> None:
        now_iso = processed_at or datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            INSERT INTO processed_batches (account, batch_id, status, stats_json, processed_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account, batch_id) DO UPDATE SET
                status = excluded.status,
                stats_json = excluded.stats_json,
                processed_at = excluded.processed_at
            """,
            (account, batch_id, status, json.dumps(stats), now_iso),
        )
        self._conn.commit()

    def is_batch_completed(self, account: str, batch_id: str) -> bool:
        cur = self._conn.execute(
            "SELECT 1 FROM processed_batches WHERE account = ? AND batch_id = ? AND status = 'completed'",
            (account, batch_id),
        )
        return cur.fetchone() is not None

    def get_completed_batch_counts(self) -> dict[str, int]:
        """Return the number of completed processed_batches rows per account name."""
        cur = self._conn.execute(
            """
            SELECT account, COUNT(*) AS cnt
            FROM processed_batches
            WHERE status = 'completed'
            GROUP BY account
            """
        )
        return {str(row["account"]): int(row["cnt"]) for row in cur.fetchall()}

    def clear_processed_batches(
        self, account: str, *, batch_id: Optional[str] = None
    ) -> int:
        """Delete processed_batches rows for an account (or single batch) so they can be resynced."""
        if batch_id is not None:
            cur = self._conn.execute(
                "DELETE FROM processed_batches WHERE account = ? AND batch_id = ?",
                (account, batch_id),
            )
        else:
            cur = self._conn.execute(
                "DELETE FROM processed_batches WHERE account = ?",
                (account,),
            )
        self._conn.commit()
        return cur.rowcount

    def start_sync_run(
        self,
        *,
        trigger: str,
        dry_run: bool,
        account_filter: Optional[str] = None,
        local_only: bool = False,
    ) -> int:
        now_iso = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            """
            INSERT INTO sync_runs (
                trigger, dry_run, account_filter, local_only, status, started_at
            ) VALUES (?, ?, ?, ?, 'running', ?)
            """,
            (trigger, int(dry_run), account_filter, int(local_only), now_iso),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def finish_sync_run(
        self,
        run_id: int,
        *,
        status: str,
        summary: dict[str, Any],
        error_message: Optional[str] = None,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            UPDATE sync_runs
            SET status = ?, finished_at = ?, summary_json = ?, error_message = ?
            WHERE id = ?
            """,
            (status, now_iso, json.dumps(summary), error_message, run_id),
        )
        self._conn.commit()

    def reconcile_stale_running_runs(
        self,
        *,
        active_run_id: Optional[int] = None,
        status: str = "interrupted",
        reason: str = "Interrupted by container restart",
    ) -> int:
        """Mark orphaned 'running' sync_runs rows (not matching active_run_id) as finished."""
        now_iso = datetime.now(timezone.utc).isoformat()
        if active_run_id is not None:
            cur = self._conn.execute(
                """
                UPDATE sync_runs
                SET status = ?, finished_at = ?, error_message = COALESCE(error_message, ?)
                WHERE status = 'running' AND id != ?
                """,
                (status, now_iso, reason, active_run_id),
            )
        else:
            cur = self._conn.execute(
                """
                UPDATE sync_runs
                SET status = ?, finished_at = ?, error_message = COALESCE(error_message, ?)
                WHERE status = 'running'
                """,
                (status, now_iso, reason),
            )
        self._conn.commit()
        return cur.rowcount

    def cancel_stale_run_by_id(
        self,
        run_id: int,
        *,
        reason: str = "Marked cancelled by user",
    ) -> bool:
        """Mark a single orphaned 'running' sync_runs row as cancelled."""
        now_iso = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            """
            UPDATE sync_runs
            SET status = 'cancelled', finished_at = ?, error_message = COALESCE(error_message, ?)
            WHERE id = ? AND status = 'running'
            """,
            (now_iso, reason, run_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    @staticmethod
    def _build_runs_where(
        *,
        statuses: Optional[list[str]] = None,
        started_after: Optional[str] = None,
        started_before: Optional[str] = None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if statuses:
            cleaned = [s.strip() for s in statuses if s and s.strip()]
            if cleaned:
                placeholders = ",".join("?" for _ in cleaned)
                clauses.append(f"status IN ({placeholders})")
                params.extend(cleaned)
        if started_after:
            clauses.append("julianday(started_at) >= julianday(?)")
            params.append(started_after)
        if started_before:
            clauses.append("julianday(started_at) <= julianday(?)")
            params.append(started_before)
        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, params

    def list_recent_runs(
        self,
        limit: int = 25,
        *,
        statuses: Optional[list[str]] = None,
        started_after: Optional[str] = None,
        started_before: Optional[str] = None,
    ) -> list[SyncRunRecord]:
        where_sql, params = self._build_runs_where(
            statuses=statuses,
            started_after=started_after,
            started_before=started_before,
        )
        cur = self._conn.execute(
            f"SELECT * FROM sync_runs{where_sql} ORDER BY id DESC LIMIT ?",
            (*params, limit),
        )
        return [_row_to_sync_run(r) for r in cur.fetchall()]

    def count_runs(
        self,
        *,
        statuses: Optional[list[str]] = None,
        started_after: Optional[str] = None,
        started_before: Optional[str] = None,
    ) -> int:
        where_sql, params = self._build_runs_where(
            statuses=statuses,
            started_after=started_after,
            started_before=started_before,
        )
        cur = self._conn.execute(
            f"SELECT COUNT(*) FROM sync_runs{where_sql}",
            params,
        )
        return int(cur.fetchone()[0])

    def get_sync_run_by_id(self, run_id: int) -> Optional[SyncRunRecord]:
        cur = self._conn.execute(
            "SELECT * FROM sync_runs WHERE id = ? LIMIT 1",
            (run_id,),
        )
        row = cur.fetchone()
        return _row_to_sync_run(row) if row is not None else None

    def delete_sync_run(self, run_id: int) -> bool:
        """Delete a non-running sync_runs history row by ID."""
        cur = self._conn.execute(
            "DELETE FROM sync_runs WHERE id = ? AND status != 'running'",
            (run_id,),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def count_all(self) -> int:
        cur = self._conn.execute("SELECT COUNT(*) FROM media_files")
        return int(cur.fetchone()[0])

    def list_all(self) -> list[MediaRecord]:
        cur = self._conn.execute("SELECT * FROM media_files ORDER BY id ASC")
        return [_row_to_record(r) for r in cur.fetchall()]


PRE_ROTATE_BACKUP_PREFIX = "pre-rotate-sync-"


@dataclass(frozen=True)
class KeyRotationResult:
    """Summary returned by rotate_token_encryption_key()."""

    db_path: Path
    accounts_total: int
    accounts_rotated: int
    accounts_skipped_empty: int
    backup_path: Optional[Path]
    dry_run: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "db_path": str(self.db_path),
            "accounts_total": self.accounts_total,
            "accounts_rotated": self.accounts_rotated,
            "accounts_skipped_empty": self.accounts_skipped_empty,
            "backup_path": str(self.backup_path) if self.backup_path else None,
            "dry_run": self.dry_run,
        }


def rotate_token_encryption_key(
    db_path: Path,
    *,
    old_key: str,
    new_key: str,
    backup_dir: Optional[Path] = None,
    create_backup: bool = True,
    dry_run: bool = False,
    now: Optional[datetime] = None,
) -> KeyRotationResult:
    """Atomically re-encrypt all stored OAuth refresh tokens in `db_path` from `old_key` to `new_key`.

    Decrypts and validates every account row before modifying the database. If any account fails
    decryption or AAD verification, no rows are modified and TokenDecryptionError is raised.
    """
    clean_old = validate_token_encryption_key(old_key)
    clean_new = validate_token_encryption_key(new_key)
    if keys_are_equal(clean_old, clean_new):
        raise ConfigError("New TOKEN_ENCRYPTION_KEY must be different from the current key.")
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite database not found at {db_path}")

    old_cipher = TokenCipher(clean_old)
    new_cipher = TokenCipher(clean_new)
    ts = now if now is not None else datetime.now(timezone.utc)
    now_iso = ts.isoformat()

    with DedupeDB(db_path, token_encryption_key=clean_old) as db:
        rows = db._conn.execute(
            "SELECT id, name, refresh_token FROM accounts ORDER BY id ASC"
        ).fetchall()

        accounts_total = len(rows)
        accounts_skipped_empty = 0
        reencrypted: list[tuple[str, str, int]] = []

        for row in rows:
            acc_id = int(row["id"])
            acc_name = str(row["name"])
            stored = row["refresh_token"]
            if not stored:
                accounts_skipped_empty += 1
                continue
            aad = account_refresh_token_aad(acc_name)
            try:
                plaintext = old_cipher.decrypt(stored, associated_data=aad)
            except TokenDecryptionError as exc:
                raise TokenDecryptionError(
                    f"Failed to decrypt refresh token for account {acc_name!r} with the old key: {exc}"
                ) from exc
            new_ciphertext = new_cipher.encrypt(plaintext, associated_data=aad)
            # Round-trip verify before touching SQLite
            if new_cipher.decrypt(new_ciphertext, associated_data=aad) != plaintext:
                raise TokenEncryptionError(
                    f"Post-encryption verification failed for account {acc_name!r}."
                )
            reencrypted.append((new_ciphertext, now_iso, acc_id))

        if dry_run:
            return KeyRotationResult(
                db_path=db_path,
                accounts_total=accounts_total,
                accounts_rotated=len(reencrypted),
                accounts_skipped_empty=accounts_skipped_empty,
                backup_path=None,
                dry_run=True,
            )

        backup_path: Optional[Path] = None
        if create_backup:
            from .backup_db import create_hot_sqlite_copy

            stamp = ts.strftime("%Y%m%d-%H%M%S")
            target_dir = backup_dir if backup_dir is not None else db_path.parent
            target_dir.mkdir(parents=True, exist_ok=True)
            candidate = target_dir / f"{PRE_ROTATE_BACKUP_PREFIX}{stamp}.db"
            suffix = 1
            while candidate.exists():
                candidate = target_dir / f"{PRE_ROTATE_BACKUP_PREFIX}{stamp}-{suffix:02d}.db"
                suffix += 1
            create_hot_sqlite_copy(db_path, candidate)
            backup_path = candidate

        if reencrypted:
            with db._conn:
                db._conn.executemany(
                    "UPDATE accounts SET refresh_token = ?, updated_at = ? WHERE id = ?",
                    reencrypted,
                )
            try:
                db._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except sqlite3.Error:
                pass
            _tighten_sqlite_file_modes(db_path)

    return KeyRotationResult(
        db_path=db_path,
        accounts_total=accounts_total,
        accounts_rotated=len(reencrypted),
        accounts_skipped_empty=accounts_skipped_empty,
        backup_path=backup_path,
        dry_run=False,
    )
