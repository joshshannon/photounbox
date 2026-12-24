"""Real ExifTool tests for image/video timezone handling, EXIF preservation, and metadata rescue."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

import pytest

from gphotos_takeout_sync.exif_writer import ExifToolWrapper
from gphotos_takeout_sync.takeout_matcher import GpsCoordinates

from conftest import make_minimal_video, save_image


def _raw_exiftool_tags(path: Path) -> dict:
    proc = subprocess.run(
        ["exiftool", "-j", "-n", "-G1", "-s", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)[0]


def test_image_timezone_conversion_gps_description_and_mtime(tmp_path: Path) -> None:
    """UTC timestamp converts to configured TZ (EDT -04:00) for EXIF DateTimeOriginal."""
    img = save_image(tmp_path / "summer.jpg", seed=2)
    exif = ExifToolWrapper()
    tz = ZoneInfo("America/New_York")

    # 2024-07-04 20:15:30 UTC == 2024-07-04 16:15:30-04:00 (EDT)
    utc_epoch = int(datetime(2024, 7, 4, 20, 15, 30, tzinfo=timezone.utc).timestamp())
    existing = exif.read_metadata(img, tz)
    res = exif.apply_metadata(
        img,
        taken_epoch_utc=utc_epoch,
        gps=GpsCoordinates(latitude=42.3601, longitude=-71.0589, altitude=18.5),
        description="Fireworks over the river",
        existing=existing,
        tz=tz,
    )

    assert res.metadata_written is True
    assert res.gps_written is True
    assert res.description_written is True
    assert res.has_gps is True
    assert res.has_description is True
    assert int(img.stat().st_mtime) == utc_epoch

    tags = _raw_exiftool_tags(img)
    assert tags["ExifIFD:DateTimeOriginal"] == "2024:07:04 16:15:30"
    assert tags["ExifIFD:OffsetTimeOriginal"] == "-04:00"
    assert tags["IFD0:ImageDescription"] == "Fireworks over the river"
    assert tags["GPS:GPSLatitudeRef"] == "N"
    assert tags["GPS:GPSLongitudeRef"] == "W"
    assert pytest.approx(tags["Composite:GPSLatitude"], abs=1e-4) == 42.3601
    assert pytest.approx(tags["Composite:GPSLongitude"], abs=1e-4) == -71.0589

    # Round-trip read returns exact UTC epoch
    reread = exif.read_metadata(img, tz)
    assert reread.capture_dt_utc == datetime(2024, 7, 4, 20, 15, 30, tzinfo=timezone.utc)
    assert reread.has_gps is True
    assert reread.description == "Fireworks over the river"


def test_video_timezone_quicktime_utc_and_keys_creation_date(tmp_path: Path) -> None:
    """Videos write QuickTime:CreateDate in UTC and Keys:CreationDate with explicit TZ offset."""
    vid = make_minimal_video(tmp_path / "clip.mov")
    exif = ExifToolWrapper()
    tz = ZoneInfo("America/New_York")

    # 2024-01-15 23:00:00 UTC == 2024-01-15 18:00:00-05:00 (EST)
    utc_epoch = int(datetime(2024, 1, 15, 23, 0, 0, tzinfo=timezone.utc).timestamp())
    existing = exif.read_metadata(vid, tz)
    res = exif.apply_metadata(
        vid,
        taken_epoch_utc=utc_epoch,
        gps=GpsCoordinates(latitude=34.0522, longitude=-118.2437, altitude=90.0),
        description="Winter sunset",
        existing=existing,
        tz=tz,
    )

    assert res.metadata_written is True
    assert res.gps_written is True
    assert int(vid.stat().st_mtime) == utc_epoch

    tags = _raw_exiftool_tags(vid)
    # QuickTime atom stays strictly UTC so viewers do not shift by 5 hours
    assert tags["QuickTime:CreateDate"] == "2024:01:15 23:00:00"
    # Keys:CreationDate carries explicit EST local time + offset
    assert tags["Keys:CreationDate"] == "2024:01:15 18:00:00-05:00"

    # Reading back returns the exact original UTC timestamp without shift
    reread = exif.read_metadata(vid, tz)
    assert reread.capture_dt_utc == datetime(2024, 1, 15, 23, 0, 0, tzinfo=timezone.utc)
    assert reread.has_gps is True
    assert pytest.approx(reread.gps.latitude, abs=1e-4) == 34.0522
    assert pytest.approx(reread.gps.longitude, abs=1e-4) == -118.2437


def test_preserves_existing_exif_gps_and_description_when_json_missing(tmp_path: Path) -> None:
    """Never overwrite valid embedded EXIF/GPS/description with empty/missing JSON values."""
    img = save_image(tmp_path / "embedded.jpg", seed=5)
    exif = ExifToolWrapper()
    tz = ZoneInfo("America/New_York")

    orig_epoch = int(datetime(2023, 11, 20, 15, 0, 0, tzinfo=timezone.utc).timestamp())
    # Pre-seed valid embedded EXIF date, GPS, and description
    exif.apply_metadata(
        img,
        taken_epoch_utc=orig_epoch,
        gps=GpsCoordinates(latitude=51.5074, longitude=-0.1278, altitude=None),
        description="Original camera caption",
        existing=exif.read_metadata(img, tz),
        tz=tz,
    )

    # Now apply an empty JSON (no timestamp, no GPS, no description)
    existing = exif.read_metadata(img, tz)
    res = exif.apply_metadata(
        img,
        taken_epoch_utc=None,
        gps=None,
        description=None,
        existing=existing,
        tz=tz,
    )

    assert res.metadata_written is False
    assert res.resolved_dt_utc == datetime(2023, 11, 20, 15, 0, 0, tzinfo=timezone.utc)
    assert res.has_gps is True
    assert res.has_description is True

    after = exif.read_metadata(img, tz)
    assert after.capture_dt_utc == datetime(2023, 11, 20, 15, 0, 0, tzinfo=timezone.utc)
    assert after.has_gps is True
    assert pytest.approx(after.gps.latitude, abs=1e-4) == 51.5074
    assert after.description == "Original camera caption"


def test_rescue_metadata_copies_missing_gps_and_description(tmp_path: Path) -> None:
    loser = save_image(tmp_path / "loser.jpg", width=400, height=300, seed=3)
    winner = save_image(tmp_path / "winner.jpg", width=800, height=600, seed=3)
    exif = ExifToolWrapper()
    tz = ZoneInfo("UTC")

    epoch = int(datetime(2024, 5, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp())
    exif.apply_metadata(
        loser,
        taken_epoch_utc=epoch,
        gps=GpsCoordinates(latitude=48.8566, longitude=2.3522, altitude=35.0),
        description="Paris trip",
        existing=exif.read_metadata(loser, tz),
        tz=tz,
    )
    exif.apply_metadata(
        winner,
        taken_epoch_utc=epoch,
        gps=None,
        description=None,
        existing=exif.read_metadata(winner, tz),
        tz=tz,
    )

    gps_rescued, desc_rescued = exif.rescue_metadata(
        loser, winner, rescue_gps=True, rescue_description=True, tz=tz
    )
    assert gps_rescued is True
    assert desc_rescued is True

    winner_meta = exif.read_metadata(winner, tz)
    assert winner_meta.has_gps is True
    assert pytest.approx(winner_meta.gps.latitude, abs=1e-4) == 48.8566
    assert winner_meta.description == "Paris trip"
