"""Tests for chronological YYYY/MM/ organizer, collisions, RENAME_PATTERN, and Live Photo pairing."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from gphotos_takeout_sync.config import AppConfig
from gphotos_takeout_sync.organizer import format_renamed_stem, resolve_destination_path
from gphotos_takeout_sync.pipeline import SyncPipeline

from conftest import make_minimal_video, make_takeout_json, save_image, write_zip


def test_rename_pattern_brace_and_literal_formats() -> None:
    dt = datetime(2024, 3, 9, 7, 5, 42, tzinfo=ZoneInfo("America/New_York"))
    assert (
        format_renamed_stem("{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}", dt, "IMG_0001")
        == "2024-03-09_07-05-42_IMG_0001"
    )
    assert (
        format_renamed_stem("YYYY-MM-DD_HH-MM-SS_<original_stem>", dt, "IMG_0001")
        == "2024-03-09_07-05-42_IMG_0001"
    )
    assert format_renamed_stem("{YYYY}-{MM}-{DD}_{original_stem}", None, "NO_DATE") == "NO_DATE"


def test_collision_handling_normal_and_edited(tmp_path: Path) -> None:
    photos_dir = tmp_path / "photos"
    dt = datetime(2024, 6, 1, 10, 0, 0, tzinfo=ZoneInfo("UTC"))
    pattern = "{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}"

    p1 = resolve_destination_path(photos_dir, dt, "IMG_100.jpg", rename_pattern=pattern)
    p1.parent.mkdir(parents=True, exist_ok=True)
    p1.write_bytes(b"first")

    # Second distinct non-edited file with same timestamp & stem -> `_2`
    p2 = resolve_destination_path(photos_dir, dt, "IMG_100.jpg", rename_pattern=pattern)
    assert p2.name == "2024-06-01_10-00-00_IMG_100_2.jpg"
    p2.write_bytes(b"second")

    # Third -> `_3`
    p3 = resolve_destination_path(photos_dir, dt, "IMG_100.jpg", rename_pattern=pattern)
    assert p3.name == "2024-06-01_10-00-00_IMG_100_3.jpg"

    # Edited file colliding without `-edited` in stem -> `_edited`
    p_ed = resolve_destination_path(
        photos_dir, dt, "IMG_100.jpg", rename_pattern=pattern, is_edited=True
    )
    assert p_ed.name == "2024-06-01_10-00-00_IMG_100_edited.jpg"


def test_live_photo_heic_and_mov_pair_naming_and_placement(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """HEIC + companion MOV in same Takeout folder stay paired with identical renamed stems,
    even when MOV lacks its own JSON sidecar."""
    ts = int(datetime(2024, 12, 25, 16, 30, 0, tzinfo=timezone.utc).timestamp())  # 11:30:00 EST
    heic_bytes = save_image(tmp_path / "IMG_LIVE.HEIC", width=800, height=600, seed=55).read_bytes()
    mov_bytes = make_minimal_video(tmp_path / "IMG_LIVE.MOV", unique_tag=b"live1").read_bytes()

    # Also test a second distinct Live Photo pair with the SAME original name & timestamp to test paired collision
    heic_bytes_2 = save_image(tmp_path / "IMG_LIVE_2.HEIC", width=800, height=600, seed=99).read_bytes()
    mov_bytes_2 = make_minimal_video(tmp_path / "IMG_LIVE_2.MOV", unique_tag=b"live2").read_bytes()

    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260101T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_LIVE.HEIC": heic_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_LIVE.HEIC.supplemental-metadata.json": make_takeout_json(
                title="IMG_LIVE.HEIC", taken_ts=ts
            ),
            # Note: NO separate JSON for IMG_LIVE.MOV!
            "Takeout/Google Photos/Photos from 2024/IMG_LIVE.MOV": mov_bytes,
        },
    )
    write_zip(
        app_config.staging_dir / "account_b" / "takeout-20260102T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_LIVE.HEIC": heic_bytes_2,
            "Takeout/Google Photos/Photos from 2024/IMG_LIVE.HEIC.json": make_takeout_json(
                title="IMG_LIVE.HEIC", taken_ts=ts
            ),
            "Takeout/Google Photos/Photos from 2024/IMG_LIVE.MOV": mov_bytes_2,
        },
    )

    pipeline = SyncPipeline(app_config)
    summary = pipeline.run(local_only=True)
    assert summary.total_errors == 0
    assert summary.accounts["account_a"].new_imported == 2
    assert summary.accounts["account_b"].new_imported == 2

    out_dir = app_config.photos_dir / "2024" / "12"
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == [
        "2024-12-25_11-30-00_IMG_LIVE.HEIC",
        "2024-12-25_11-30-00_IMG_LIVE.MOV",
        "2024-12-25_11-30-00_IMG_LIVE_2.HEIC",
        "2024-12-25_11-30-00_IMG_LIVE_2.MOV",
    ]


def test_unknown_date_fallback_and_clean_photos_tree(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Media with no JSON and no embedded EXIF date goes into /photos/UnknownDate/
    and zero JSON/album/temp artifacts appear in /photos."""
    img_bytes = save_image(tmp_path / "mystery.png", width=300, height=200, seed=8).read_bytes()
    write_zip(
        app_config.staging_dir / "local" / "manual.zip",
        {
            "Takeout/Google Photos/My Cool Album/mystery.png": img_bytes,
            "Takeout/Google Photos/My Cool Album/metadata.json": {"title": "My Cool Album"},
        },
    )

    pipeline = SyncPipeline(app_config)
    summary = pipeline.run(local_only=True)
    assert summary.accounts["local"].new_imported == 1
    assert summary.accounts["local"].unmatched_json == 1

    all_files = [p for p in app_config.photos_dir.rglob("*") if p.is_file()]
    assert len(all_files) == 1
    assert all_files[0] == app_config.photos_dir / "UnknownDate" / "mystery.png"
    # No .json files or album directories anywhere in /photos
    assert not list(app_config.photos_dir.rglob("*.json"))
    assert not (app_config.photos_dir / "My Cool Album").exists()
