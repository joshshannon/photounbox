"""Tests for versioned SQLite schema migrations and thumbnail cache eviction."""

from __future__ import annotations

from pathlib import Path
import sqlite3

from photounbox.dedupe_db import DedupeDB, LATEST_SCHEMA_VERSION
from photounbox.thumb_cache import evict_thumb_cache, thumb_cache_root, thumb_shard_dir


def test_sqlite_versioned_migration_upgrades_legacy_unversioned_db(tmp_path: Path) -> None:
    """A pre-migration SQLite DB (user_version=0, missing edit lineage columns) upgrades cleanly."""
    db_path = tmp_path / "sync.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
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
            duplicate_of_id INTEGER REFERENCES media_files(id),
            hamming_distance INTEGER
        );
        INSERT INTO media_files (
            raw_sha256, file_size, original_filename, dest_path,
            source_account, export_batch_id, processed_at, status
        ) VALUES (
            'legacy_hash_1', 1234, 'IMG_LEGACY.jpg', '/photos/2024/01/IMG_LEGACY.jpg',
            'alice', 'batch_0', '2025-01-01T00:00:00+00:00', 'active'
        );
        """
    )
    conn.commit()
    conn.close()

    with DedupeDB(db_path) as db:
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION
        migrations = db.list_schema_migrations()
        assert [m["version"] for m in migrations] == list(range(1, LATEST_SCHEMA_VERSION + 1))
        assert migrations[1]["name"] == "add_edit_lineage_columns"

        rec = db.get_by_raw_sha256("legacy_hash_1")
        assert rec is not None
        assert rec.base_stem is None
        assert rec.edit_rank == 0
        assert rec.match_reason is None

    # Re-opening hits fast user_version short-circuit without duplicating migration rows
    with DedupeDB(db_path) as db2:
        assert db2.get_schema_version() == LATEST_SCHEMA_VERSION
        assert len(db2.list_schema_migrations()) == LATEST_SCHEMA_VERSION


def test_evict_thumb_cache_clears_sharded_and_legacy_files(tmp_path: Path) -> None:
    """Shared thumb_cache helper evicts both sharded and legacy flat thumbnails cleanly."""
    data_dir = tmp_path / "data"
    # Safe no-op when cache dir doesn't exist yet
    assert evict_thumb_cache(data_dir, [1, None, 257]) == 0

    # IDs 1 and 257 share shard 01; ID 2 lives in shard 02 and should be untouched
    shard_01 = thumb_shard_dir(data_dir, 1)
    shard_02 = thumb_shard_dir(data_dir, 2)
    shard_01.mkdir(parents=True, exist_ok=True)
    shard_02.mkdir(parents=True, exist_ok=True)
    root = thumb_cache_root(data_dir)

    t1_sharded = shard_01 / "1_480_100.jpg"
    t1_legacy = root / "1_480_100.jpg"
    t257_sharded = shard_01 / "257_960_200.jpg"
    t2_sharded = shard_02 / "2_480_300.jpg"
    for p in (t1_sharded, t1_legacy, t257_sharded, t2_sharded):
        p.write_bytes(b"jpg")

    removed = evict_thumb_cache(data_dir, [1, None, 1, 257])
    assert removed == 3
    assert not t1_sharded.exists()
    assert not t1_legacy.exists()
    assert not t257_sharded.exists()
    assert t2_sharded.exists()
