"""Tests for Stage 1 exact raw_sha256 dedupe and Stage 2 pHash dedupe, rescue, and upgrades."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from gphotos_takeout_sync.config import AppConfig
from gphotos_takeout_sync.dedupe_db import DedupeDB
from gphotos_takeout_sync.exif_writer import ExifToolWrapper
from gphotos_takeout_sync.pipeline import SyncPipeline

from conftest import make_minimal_video, make_takeout_json, save_image, write_zip


def test_cross_account_exact_dedupe_uses_raw_sha256_before_exif_writes(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Identical raw image in account_a and account_b with DIFFERENT JSON metadata
    must still match on raw_sha256 (computed before exiftool runs)."""
    raw_bytes = save_image(tmp_path / "shared.jpg", width=640, height=480, seed=11).read_bytes()
    ts = int(datetime(2024, 8, 10, 16, 0, 0, tzinfo=timezone.utc).timestamp())

    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260101T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_SHARED.jpg": raw_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_SHARED.jpg.json": make_takeout_json(
                title="IMG_SHARED.jpg",
                taken_ts=ts,
                description="Account A caption",
            ),
        },
    )
    write_zip(
        app_config.staging_dir / "account_b" / "takeout-20260102T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_SHARED.jpg": raw_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_SHARED.jpg.json": make_takeout_json(
                title="IMG_SHARED.jpg",
                taken_ts=ts,
                description="Account B different caption",
            ),
        },
    )

    pipeline = SyncPipeline(app_config)
    summary = pipeline.run(local_only=True)

    assert summary.accounts["account_a"].new_imported == 1
    assert summary.accounts["account_b"].new_imported == 0
    assert summary.accounts["account_b"].exact_dupes_skipped_cross_account == 1

    # Re-exporting from account_a again triggers exact_dupes_skipped_same_account
    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20270101T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_SHARED.jpg": raw_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_SHARED.jpg.json": make_takeout_json(
                title="IMG_SHARED.jpg",
                taken_ts=ts,
            ),
        },
    )
    summary2 = pipeline.run(local_only=True)
    assert summary2.accounts["account_a"].new_imported == 0
    assert summary2.accounts["account_a"].exact_dupes_skipped_same_account == 1


def test_phash_quarantine_higher_res_wins_and_rescues_metadata(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """When high-res photo is already imported without GPS and low-res arrives WITH GPS,
    low-res is quarantined into /dupes_review/ and its GPS is rescued into the winner."""
    ts = int(datetime(2024, 9, 1, 14, 0, 0, tzinfo=timezone.utc).timestamp())

    # High-res HEIC (1200x900) without GPS
    high_res = save_image(tmp_path / "hi.heic", width=1200, height=900, seed=42).read_bytes()
    # Low-res JPEG (600x450) of the exact same scene WITH GPS and description
    low_res = save_image(tmp_path / "lo.jpg", width=600, height=450, seed=42, quality=80).read_bytes()

    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260101T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_BEACH.heic": high_res,
            "Takeout/Google Photos/Photos from 2024/IMG_BEACH.heic.json": make_takeout_json(
                title="IMG_BEACH.heic",
                taken_ts=ts,
            ),
        },
    )
    write_zip(
        app_config.staging_dir / "account_b" / "takeout-20260102T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_BEACH_SMALL.jpg": low_res,
            "Takeout/Google Photos/Photos from 2024/IMG_BEACH_SMALL.jpg.json": make_takeout_json(
                title="IMG_BEACH_SMALL.jpg",
                taken_ts=ts + 120,  # 2 minutes apart, well within ±24h window
                geo=(33.8688, 151.2093, 5.0),
                description="Sydney beach",
            ),
        },
    )

    pipeline = SyncPipeline(app_config)
    summary = pipeline.run(local_only=True)

    assert summary.accounts["account_a"].new_imported == 1
    assert summary.accounts["account_b"].new_imported == 0
    assert summary.accounts["account_b"].phash_dupes_quarantined == 1

    photos = list((app_config.photos_dir / "2024" / "09").glob("*"))
    quarantined = list(app_config.dupes_review_dir.glob("*"))
    assert len(photos) == 1
    assert photos[0].suffix.lower() == ".heic"
    assert len(quarantined) == 1
    assert quarantined[0].suffix.lower() == ".jpg"

    # Verify GPS and description were rescued into the winning HEIC file
    meta = ExifToolWrapper().read_metadata(photos[0], ZoneInfo("America/New_York"))
    assert meta.has_gps is True
    assert pytest.approx(meta.gps.latitude, abs=1e-3) == 33.8688
    assert meta.description == "Sydney beach"

    with DedupeDB(app_config.db_path) as db:
        rows = db.list_all()
        assert len(rows) == 2
        active = [r for r in rows if r.status == "active"]
        q = [r for r in rows if r.status == "quarantined"]
        assert len(active) == 1 and len(q) == 1
        assert active[0].has_gps is True
        assert active[0].has_description is True
        assert q[0].duplicate_of_id == active[0].id
        assert q[0].hamming_distance is not None and q[0].hamming_distance <= 4


def test_phash_upgrade_replaces_old_lower_res_file_and_rescues_metadata(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """When low-res is imported first (with GPS) and high-res arrives later (without GPS),
    high-res replaces low-res in /photos, old file moves to /dupes_review/, and GPS is rescued."""
    ts = int(datetime(2024, 10, 5, 18, 0, 0, tzinfo=timezone.utc).timestamp())
    low_res = save_image(tmp_path / "lo.jpg", width=480, height=360, seed=19, quality=75).read_bytes()
    high_res = save_image(tmp_path / "hi.jpg", width=1280, height=960, seed=19, quality=95).read_bytes()

    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260101T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_UP.jpg": low_res,
            "Takeout/Google Photos/Photos from 2024/IMG_UP.jpg.json": make_takeout_json(
                title="IMG_UP.jpg",
                taken_ts=ts,
                geo=(35.6762, 139.6503, 40.0),
                description="Tokyo tower",
            ),
        },
    )
    pipeline = SyncPipeline(app_config)
    s1 = pipeline.run(local_only=True)
    assert s1.accounts["account_a"].new_imported == 1

    # Now account_b delivers the higher-res original without GPS/description
    write_zip(
        app_config.staging_dir / "account_b" / "takeout-20260102T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_UP.jpg": high_res,
            "Takeout/Google Photos/Photos from 2024/IMG_UP.jpg.json": make_takeout_json(
                title="IMG_UP.jpg",
                taken_ts=ts,
            ),
        },
    )
    s2 = pipeline.run(local_only=True)
    assert s2.accounts["account_b"].phash_upgrades_replaced == 1
    assert s2.accounts["account_b"].new_imported == 0

    photos = list((app_config.photos_dir / "2024" / "10").glob("*.jpg"))
    quarantined = list(app_config.dupes_review_dir.glob("*.jpg"))
    assert len(photos) == 1
    assert len(quarantined) == 1
    # Upgraded photo cleanly reuses the canonical filename without _2
    assert photos[0].name == "2024-10-05_14-00-00_IMG_UP.jpg"

    # Verify GPS + description rescued into the upgraded high-res file
    meta = ExifToolWrapper().read_metadata(photos[0], ZoneInfo("America/New_York"))
    assert meta.width == 1280 and meta.height == 960
    assert meta.has_gps is True
    assert pytest.approx(meta.gps.latitude, abs=1e-3) == 35.6762
    assert meta.description == "Tokyo tower"

    with DedupeDB(app_config.db_path) as db:
        rows = db.list_all()
        old_rec = [r for r in rows if r.source_account == "account_a"][0]
        new_rec = [r for r in rows if r.source_account == "account_b"][0]
        assert old_rec.status == "quarantined"
        assert old_rec.dest_path == str(quarantined[0])
        assert old_rec.duplicate_of_id == new_rec.id
        assert new_rec.status == "active"
        assert new_rec.dest_path == str(photos[0])


def test_phash_tie_breaker_file_size_date_window_and_edited_skip(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Verify:
    1. Same resolution -> larger file_size wins (less compression).
    2. Outside ±24h date window -> NOT merged.
    3. `-edited` file -> skipped from pHash dedupe and kept alongside original.
    4. Videos -> never pHash deduped.
    """
    ts = int(datetime(2024, 11, 10, 15, 0, 0, tzinfo=timezone.utc).timestamp())
    same_res_compressed = save_image(tmp_path / "q60.jpg", width=640, height=480, seed=31, quality=50).read_bytes()
    same_res_large = save_image(tmp_path / "q98.jpg", width=640, height=480, seed=31, quality=98).read_bytes()
    assert len(same_res_large) > len(same_res_compressed)

    # Slightly tweaked quality to avoid raw_sha256 match for edited & out-of-window tests
    edited_bytes = save_image(tmp_path / "ed.jpg", width=640, height=480, seed=31, quality=85).read_bytes()
    far_date_bytes = save_image(tmp_path / "far.jpg", width=640, height=480, seed=31, quality=70).read_bytes()

    vid1 = make_minimal_video(tmp_path / "v1.mp4", unique_tag=b"aaa1").read_bytes()
    vid2 = make_minimal_video(tmp_path / "v2.mp4", unique_tag=b"bbb2").read_bytes()

    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260101T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_A.jpg": same_res_compressed,
            "Takeout/Google Photos/Photos from 2024/IMG_A.jpg.json": make_takeout_json(
                title="IMG_A.jpg", taken_ts=ts
            ),
            "Takeout/Google Photos/Photos from 2024/IMG_A-edited.jpg": edited_bytes,
            # No separate JSON for -edited -> inherits IMG_A.jpg's timestamp
            "Takeout/Google Photos/Photos from 2024/IMG_FAR.jpg": far_date_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_FAR.jpg.json": make_takeout_json(
                title="IMG_FAR.jpg", taken_ts=ts + 72 * 3600  # +72 hours (> 24h window)
            ),
            "Takeout/Google Photos/Photos from 2024/VID_1.mp4": vid1,
            "Takeout/Google Photos/Photos from 2024/VID_1.mp4.json": make_takeout_json(
                title="VID_1.mp4", taken_ts=ts
            ),
            "Takeout/Google Photos/Photos from 2024/VID_2.mp4": vid2,
            "Takeout/Google Photos/Photos from 2024/VID_2.mp4.json": make_takeout_json(
                title="VID_2.mp4", taken_ts=ts
            ),
        },
    )
    # Batch 2 brings same-resolution larger file_size copy
    write_zip(
        app_config.staging_dir / "account_b" / "takeout-20260102T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_A_HQ.jpg": same_res_large,
            "Takeout/Google Photos/Photos from 2024/IMG_A_HQ.jpg.json": make_takeout_json(
                title="IMG_A_HQ.jpg", taken_ts=ts + 60
            ),
        },
    )

    pipeline = SyncPipeline(app_config)
    summary = pipeline.run(local_only=True)

    # account_a imported: IMG_A, IMG_A-edited (skipped pHash!), IMG_FAR (outside 24h!), VID_1, VID_2
    assert summary.accounts["account_a"].new_imported == 5
    assert summary.accounts["account_a"].phash_dupes_quarantined == 0
    # account_b upgraded IMG_A with larger-file-size IMG_A_HQ
    assert summary.accounts["account_b"].phash_upgrades_replaced == 1

    # Confirm IMG_A-edited, IMG_FAR, IMG_A_HQ, VID_1, VID_2 are all present in /photos/2024/11/
    photo_names = sorted(p.name for p in (app_config.photos_dir / "2024" / "11").glob("*"))
    assert len(photo_names) == 5
    assert any("IMG_A-edited" in n for n in photo_names)
    assert any("IMG_FAR" in n for n in photo_names)
    assert any("IMG_A_HQ" in n for n in photo_names)
