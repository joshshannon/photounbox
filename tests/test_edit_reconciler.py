"""Tests for versioned SQLite schema migrations and retroactive Google Photos edit reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from photounbox.config import AppConfig
from photounbox.dedupe_db import DedupeDB, LATEST_SCHEMA_VERSION, MediaRecord
from photounbox.edit_reconciler import reconcile_existing_edits
from photounbox.exif_writer import ExifToolWrapper
from photounbox.takeout_matcher import GpsCoordinates

from conftest import save_image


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


def _seed_reconcile_library(app_config: AppConfig) -> dict[str, Path]:
    """Populate a realistic legacy library covering all 3 reconciliation cases + cross-account guard."""
    ts = int(datetime(2024, 5, 10, 14, 0, 0, tzinfo=timezone.utc).timestamp())
    iso = "2024-05-10T14:00:00+00:00"
    photos_dir = app_config.photos_dir / "2024" / "05"
    photos_dir.mkdir(parents=True, exist_ok=True)
    app_config.dupes_review_dir.mkdir(parents=True, exist_ok=True)
    exiftool = ExifToolWrapper()
    tz = ZoneInfo("America/New_York")

    # Case 1: Original is active in /photos/ WITH GPS, while cropped ~2 edit was wrongly quarantined!
    c1_orig = save_image(photos_dir / "2024-05-10_10-00-00_PXL_CASE1.jpg", width=1000, height=750, seed=11)
    exiftool.apply_metadata(
        c1_orig,
        taken_epoch_utc=ts,
        gps=GpsCoordinates(latitude=37.7749, longitude=-122.4194, altitude=10.0),
        description="Golden Gate",
        existing=exiftool.read_metadata(c1_orig, tz),
        tz=tz,
    )
    c1_edit = save_image(app_config.dupes_review_dir / "alice_b1_PXL_CASE1~2.jpg", width=600, height=450, seed=12)

    # Case 2: Both active in /photos/ (legacy -edited skipped dedupe + Pixel Portrait pair)
    c2_orig = save_image(photos_dir / "2024-05-10_10-05-00_PXL_CASE2.PORTRAIT.ORIGINAL.jpg", width=900, height=700, seed=21)
    c2_port = save_image(photos_dir / "2024-05-10_10-05-00_PXL_CASE2.PORTRAIT.jpg", width=900, height=700, seed=22)

    # Case 3: Edit is already active winner in /photos/, original is sitting in /dupes_review/
    c3_edit = save_image(photos_dir / "2024-05-10_10-10-00_PXL_CASE3~2.jpg", width=900, height=700, seed=31)
    c3_orig = save_image(app_config.dupes_review_dir / "alice_b1_PXL_CASE3.jpg", width=900, height=700, seed=32)

    # Guardrail: Cross-account pair (alice original + bob ~2 edit) must NOT be merged!
    c4_alice = save_image(photos_dir / "2024-05-10_10-15-00_PXL_CROSS.jpg", width=900, height=700, seed=41)
    c4_bob = save_image(photos_dir / "2024-05-10_10-15-00_PXL_CROSS~2.jpg", width=600, height=450, seed=42)

    with DedupeDB(app_config.db_path) as db:
        c1_orig_id = db.insert_media(
            MediaRecord(
                raw_sha256="c1_orig",
                final_sha256="c1_orig_f",
                phash="0" * 16,
                width=1000,
                height=750,
                file_size=c1_orig.stat().st_size,
                is_edited=False,
                has_gps=True,
                has_description=True,
                original_filename="PXL_CASE1.jpg",
                dest_path=str(c1_orig),
                capture_date=iso,
                capture_epoch=ts,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="active",
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256="c1_edit",
                final_sha256="c1_edit_f",
                phash="0" * 16,
                width=600,
                height=450,
                file_size=c1_edit.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="PXL_CASE1~2.jpg",
                dest_path=str(c1_edit),
                capture_date=iso,
                capture_epoch=ts,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="quarantined",
                duplicate_of_id=c1_orig_id,
                hamming_distance=2,
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256="c2_orig",
                final_sha256="c2_orig_f",
                phash="1" * 16,
                width=900,
                height=700,
                file_size=c2_orig.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="PXL_CASE2.PORTRAIT.ORIGINAL.jpg",
                dest_path=str(c2_orig),
                capture_date=iso,
                capture_epoch=ts + 300,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="active",
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256="c2_port",
                final_sha256="c2_port_f",
                phash="2" * 16,
                width=900,
                height=700,
                file_size=c2_port.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="PXL_CASE2.PORTRAIT.jpg",
                dest_path=str(c2_port),
                capture_date=iso,
                capture_epoch=ts + 300,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="active",
            )
        )
        c3_edit_id = db.insert_media(
            MediaRecord(
                raw_sha256="c3_edit",
                final_sha256="c3_edit_f",
                phash="3" * 16,
                width=900,
                height=700,
                file_size=c3_edit.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="PXL_CASE3~2.jpg",
                dest_path=str(c3_edit),
                capture_date=iso,
                capture_epoch=ts + 600,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="active",
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256="c3_orig",
                final_sha256="c3_orig_f",
                phash="3" * 16,
                width=900,
                height=700,
                file_size=c3_orig.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="PXL_CASE3.jpg",
                dest_path=str(c3_orig),
                capture_date=iso,
                capture_epoch=ts + 600,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="quarantined",
                duplicate_of_id=c3_edit_id,
                hamming_distance=1,
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256="c4_alice",
                final_sha256="c4_alice_f",
                phash="4" * 16,
                width=900,
                height=700,
                file_size=c4_alice.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="PXL_CROSS.jpg",
                dest_path=str(c4_alice),
                capture_date=iso,
                capture_epoch=ts + 900,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="active",
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256="c4_bob",
                final_sha256="c4_bob_f",
                phash="5" * 16,
                width=600,
                height=450,
                file_size=c4_bob.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="PXL_CROSS~2.jpg",
                dest_path=str(c4_bob),
                capture_date=iso,
                capture_epoch=ts + 900,
                source_account="bob",
                export_batch_id="b1",
                processed_at=iso,
                status="active",
            )
        )

    return {
        "c1_orig": c1_orig,
        "c1_edit": c1_edit,
        "c2_orig": c2_orig,
        "c2_port": c2_port,
        "c3_edit": c3_edit,
        "c3_orig": c3_orig,
        "c4_alice": c4_alice,
        "c4_bob": c4_bob,
    }


def test_reconcile_existing_edits_dry_run_and_live_prefer_skip(app_config: AppConfig) -> None:
    """Verify dry-run previews accurately with zero mutations, then live prefer_skip cleans up all 3 cases."""
    app_config.edit_policy = "prefer_skip"
    paths = _seed_reconcile_library(app_config)

    # 1. Dry-run preview makes zero disk or DB changes
    dry = reconcile_existing_edits(app_config, dry_run=True)
    assert dry.dry_run is True
    assert dry.groups_matched == 3
    assert dry.edits_promoted_from_quarantine == 1
    assert dry.photos_originals_removed == 2
    assert dry.dupes_originals_cleared == 1
    assert dry.metadata_rescued == 1
    assert dry.errors == 0
    for p in paths.values():
        assert p.exists()

    # 2. Live execution applies all actions
    live = reconcile_existing_edits(app_config, dry_run=False)
    assert live.dry_run is False
    assert live.groups_matched == 3
    assert live.edits_promoted_from_quarantine == 1
    assert live.photos_originals_removed == 2
    assert live.dupes_originals_cleared == 1
    assert live.metadata_rescued == 1
    assert live.errors == 0

    # Verify Case 1: edit promoted to /photos/ with rescued GPS + caption, original removed
    assert not paths["c1_orig"].exists()
    assert not paths["c1_edit"].exists()
    promoted = list((app_config.photos_dir / "2024" / "05").glob("*PXL_CASE1~2.jpg"))
    assert len(promoted) == 1
    meta = ExifToolWrapper().read_metadata(promoted[0], ZoneInfo("America/New_York"))
    assert meta.has_gps is True
    assert meta.description == "Golden Gate"

    # Verify Case 2: Portrait kept, .ORIGINAL removed
    assert not paths["c2_orig"].exists()
    assert paths["c2_port"].exists()

    # Verify Case 3: ~2 kept, quarantined original cleared from /dupes_review/
    assert paths["c3_edit"].exists()
    assert not paths["c3_orig"].exists()

    # Verify cross-account guardrail: both alice & bob files untouched!
    assert paths["c4_alice"].exists()
    assert paths["c4_bob"].exists()

    with DedupeDB(app_config.db_path) as db:
        stats = db.get_library_stats()
        assert stats["active"] == 5
        assert stats["superseded"] == 3
        assert stats["quarantined"] == 0

    # 3. Re-running live reconciliation is a clean no-op
    again = reconcile_existing_edits(app_config, dry_run=False)
    assert again.total_actions == 0
    assert again.groups_matched == 0


def test_reconcile_existing_edits_prefer_quarantine_and_keep_both(app_config: AppConfig) -> None:
    """Verify prefer_quarantine moves originals to /dupes_review/ tagged google_edit, and keep_both is a no-op."""
    paths = _seed_reconcile_library(app_config)

    # keep_both makes zero file changes
    app_config.edit_policy = "keep_both"
    kb = reconcile_existing_edits(app_config, dry_run=False)
    assert kb.total_actions == 0
    for p in paths.values():
        assert p.exists()

    # prefer_quarantine promotes quarantined edit and quarantines/tags all 3 originals as google_edit
    app_config.edit_policy = "prefer_quarantine"
    res = reconcile_existing_edits(app_config, dry_run=False)
    assert res.groups_matched == 3
    assert res.edits_promoted_from_quarantine == 1
    assert res.photos_originals_quarantined == 2
    assert res.dupes_tagged_as_edit == 1
    assert res.errors == 0

    with DedupeDB(app_config.db_path) as db:
        total, pairs = db.list_quarantined_pairs_paginated(match_reason="google_edit")
        assert total == 3
        assert all(loser.match_reason == "google_edit" for loser, _ in pairs)


def test_evict_thumb_cache_clears_sharded_and_legacy_files(tmp_path: Path) -> None:
    """Shared thumb_cache helper evicts both sharded and legacy flat thumbnails cleanly."""
    from photounbox.thumb_cache import evict_thumb_cache, thumb_cache_root, thumb_shard_dir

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


def test_reconcile_existing_edits_evicts_sharded_thumbnails(app_config: AppConfig) -> None:
    """Reconciling edits must evict sharded thumbnails for superseded/moved records."""
    from photounbox.thumb_cache import thumb_shard_dir

    _seed_reconcile_library(app_config)
    with DedupeDB(app_config.db_path) as db:
        c2_orig = db.get_by_raw_sha256("c2_orig")
        c4_alice = db.get_by_raw_sha256("c4_alice")
    assert c2_orig is not None and c2_orig.id is not None
    assert c4_alice is not None and c4_alice.id is not None

    orig_shard = thumb_shard_dir(app_config.data_dir, c2_orig.id)
    orig_shard.mkdir(parents=True, exist_ok=True)
    orig_thumb = orig_shard / f"{c2_orig.id}_480_1.jpg"
    orig_thumb.write_bytes(b"superseded-thumb")

    keep_shard = thumb_shard_dir(app_config.data_dir, c4_alice.id)
    keep_shard.mkdir(parents=True, exist_ok=True)
    keep_thumb = keep_shard / f"{c4_alice.id}_480_1.jpg"
    keep_thumb.write_bytes(b"untouched-thumb")

    app_config.edit_policy = "prefer_skip"
    res = reconcile_existing_edits(app_config, dry_run=False)
    assert res.errors == 0
    assert not orig_thumb.exists()
    assert keep_thumb.exists()
