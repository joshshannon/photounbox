"""Shared SQLite deduplication and metadata tracking database (/data/sync.db)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Optional


SCHEMA_SQL = """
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
    hamming_distance INTEGER
);

CREATE INDEX IF NOT EXISTS idx_media_raw_sha256
    ON media_files(raw_sha256);

CREATE INDEX IF NOT EXISTS idx_media_phash_window
    ON media_files(status, is_edited, capture_epoch)
    WHERE phash IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_media_account_batch
    ON media_files(source_account, export_batch_id);

CREATE TABLE IF NOT EXISTS processed_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    status TEXT NOT NULL,
    stats_json TEXT,
    processed_at TEXT NOT NULL,
    UNIQUE(account, batch_id)
);
"""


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
    status: str = "active"
    duplicate_of_id: Optional[int] = None
    hamming_distance: Optional[int] = None
    id: Optional[int] = None

    @property
    def resolution(self) -> int:
        return (self.width or 0) * (self.height or 0)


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
    )


class DedupeDB:
    """Persistent cross-account SQLite store for exact & perceptual deduplication."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "DedupeDB":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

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
        self, capture_epoch: int, window_seconds: int
    ) -> list[MediaRecord]:
        """Return active, non-edited image records within ±window_seconds of capture_epoch."""
        min_epoch = capture_epoch - window_seconds
        max_epoch = capture_epoch + window_seconds
        cur = self._conn.execute(
            """
            SELECT * FROM media_files
            WHERE status = 'active'
              AND is_edited = 0
              AND phash IS NOT NULL
              AND capture_epoch IS NOT NULL
              AND capture_epoch BETWEEN ? AND ?
            """,
            (min_epoch, max_epoch),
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
                hamming_distance
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
        hamming_distance: int,
    ) -> None:
        self._conn.execute(
            """
            UPDATE media_files
            SET status = 'quarantined',
                dest_path = ?,
                duplicate_of_id = ?,
                hamming_distance = ?
            WHERE id = ?
            """,
            (quarantine_path, duplicate_of_id, hamming_distance, record_id),
        )
        self._conn.commit()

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

    def record_batch(
        self,
        account: str,
        batch_id: str,
        status: str,
        stats: dict[str, Any],
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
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

    def count_all(self) -> int:
        cur = self._conn.execute("SELECT COUNT(*) FROM media_files")
        return int(cur.fetchone()[0])

    def list_all(self) -> list[MediaRecord]:
        cur = self._conn.execute("SELECT * FROM media_files ORDER BY id ASC")
        return [_row_to_record(r) for r in cur.fetchall()]
