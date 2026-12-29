"""Real ExifTool tests for image/video timezone handling, EXIF preservation, and metadata rescue."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
from zoneinfo import ZoneInfo

import pytest

from photounbox.exif_writer import ExifToolError, ExifToolWrapper
from photounbox.takeout_matcher import GpsCoordinates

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


def test_stay_open_reuses_single_worker_pid_and_closes_cleanly(tmp_path: Path) -> None:
    """Persistent -stay_open mode reuses one exiftool PID across reads/writes and reaps on exit."""
    img1 = save_image(tmp_path / "one.jpg", seed=10)
    img2 = save_image(tmp_path / "two.jpg", seed=11)
    tz = ZoneInfo("America/New_York")
    epoch = int(datetime(2024, 8, 12, 18, 0, 0, tzinfo=timezone.utc).timestamp())

    with ExifToolWrapper() as exif:
        assert exif.is_running is False
        assert exif.worker_pid is None

        existing1 = exif.read_metadata(img1, tz)
        pid_after_first = exif.worker_pid
        assert pid_after_first is not None
        assert exif.is_running is True

        exif.apply_metadata(
            img1,
            taken_epoch_utc=epoch,
            gps=GpsCoordinates(latitude=40.7128, longitude=-74.0060),
            description="Persistent worker test",
            existing=existing1,
            tz=tz,
        )
        assert exif.worker_pid == pid_after_first

        existing2 = exif.read_metadata(img2, tz)
        assert exif.worker_pid == pid_after_first

        exif.apply_metadata(
            img2,
            taken_epoch_utc=epoch + 60,
            gps=None,
            description="Second image",
            existing=existing2,
            tz=tz,
        )
        assert exif.worker_pid == pid_after_first

        reread1 = exif.read_metadata(img1, tz)
        assert reread1.description == "Persistent worker test"
        assert reread1.has_gps is True
        assert exif.worker_pid == pid_after_first

    assert exif.is_running is False
    assert exif.worker_pid is None


def test_stay_open_restarts_automatically_after_worker_crash(tmp_path: Path) -> None:
    """If the persistent exiftool process dies unexpectedly, the next command restarts it transparently."""
    img = save_image(tmp_path / "recover.jpg", seed=12)
    tz = ZoneInfo("UTC")

    with ExifToolWrapper() as exif:
        exif.read_metadata(img, tz)
        first_pid = exif.worker_pid
        assert first_pid is not None

        os.kill(first_pid, signal.SIGKILL)
        # Reap/wait briefly so OS marks process exited before next call
        proc = exif._proc_ref[0]
        assert proc is not None
        proc.wait(timeout=5)

        epoch = int(datetime(2024, 9, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp())
        res = exif.apply_metadata(
            img,
            taken_epoch_utc=epoch,
            gps=None,
            description="Recovered cleanly",
            existing=exif.read_metadata(img, tz),
            tz=tz,
        )
        assert res.metadata_written is True
        second_pid = exif.worker_pid
        assert second_pid is not None
        assert second_pid != first_pid

        reread = exif.read_metadata(img, tz)
        assert reread.description == "Recovered cleanly"


def test_stay_open_survives_per_file_write_error(tmp_path: Path) -> None:
    """A misnamed/unwritable file raises ExifToolError without breaking the persistent worker."""
    good_jpg = save_image(tmp_path / "good.jpg", seed=13)
    fake_png = tmp_path / "misnamed.png"
    fake_png.write_bytes(good_jpg.read_bytes())
    tz = ZoneInfo("UTC")
    epoch = int(datetime(2024, 10, 5, 14, 0, 0, tzinfo=timezone.utc).timestamp())

    with ExifToolWrapper() as exif:
        existing_bad = exif.read_metadata(fake_png, tz)
        pid_before = exif.worker_pid
        assert pid_before is not None

        with pytest.raises(ExifToolError, match="Not a valid PNG"):
            exif.apply_metadata(
                fake_png,
                taken_epoch_utc=epoch,
                gps=None,
                description="Should fail",
                existing=existing_bad,
                tz=tz,
            )

        # Persistent worker remains alive and handles the next valid image cleanly
        assert exif.worker_pid == pid_before
        existing_good = exif.read_metadata(good_jpg, tz)
        res = exif.apply_metadata(
            good_jpg,
            taken_epoch_utc=epoch,
            gps=None,
            description="After error",
            existing=existing_good,
            tz=tz,
        )
        assert res.metadata_written is True
        assert exif.worker_pid == pid_before
        assert exif.read_metadata(good_jpg, tz).description == "After error"


def test_stay_open_multiline_description_and_unicode_filename(tmp_path: Path) -> None:
    """Multi-line descriptions safely fall back to one-shot mode without disturbing stay_open."""
    img = save_image(tmp_path / "café_🌅_(1).jpg", seed=14)
    tz = ZoneInfo("UTC")
    epoch = int(datetime(2024, 11, 2, 16, 30, 0, tzinfo=timezone.utc).timestamp())
    caption = "First line\nSecond line with #hashtag & 日本語"

    with ExifToolWrapper() as exif:
        existing = exif.read_metadata(img, tz)
        pid_before = exif.worker_pid
        assert pid_before is not None

        res = exif.apply_metadata(
            img,
            taken_epoch_utc=epoch,
            gps=None,
            description=caption,
            existing=existing,
            tz=tz,
        )
        assert res.metadata_written is True
        # One-shot fallback did not break or restart the persistent worker
        assert exif.worker_pid == pid_before

        reread = exif.read_metadata(img, tz)
        assert reread.description == caption


def test_oneshot_mode_never_spawns_persistent_worker(tmp_path: Path) -> None:
    """stay_open=False executes via one-shot subprocesses and leaves no worker running."""
    img = save_image(tmp_path / "oneshot.jpg", seed=15)
    tz = ZoneInfo("UTC")
    exif = ExifToolWrapper(stay_open=False)

    meta = exif.read_metadata(img, tz)
    assert meta.width == 400
    assert meta.height == 300
    assert exif.is_running is False
    assert exif.worker_pid is None


def test_missing_exiftool_binary_raises_error(tmp_path: Path) -> None:
    img = save_image(tmp_path / "bin.jpg", seed=16)
    exif = ExifToolWrapper(exiftool_bin="definitely-missing-exiftool-binary")
    with pytest.raises(ExifToolError, match="not found"):
        exif.read_metadata(img, ZoneInfo("UTC"))


def test_favorites_and_people_metadata_embedded_idempotently_on_image_and_video(
    tmp_path: Path,
) -> None:
    """Embeds XMP:Rating=5 and People tags without clobbering existing keywords, idempotently."""
    img = save_image(tmp_path / "family.jpg", seed=17)
    vid = make_minimal_video(tmp_path / "family.mov")
    tz = ZoneInfo("America/New_York")
    epoch = int(datetime(2024, 12, 25, 18, 0, 0, tzinfo=timezone.utc).timestamp())

    # Pre-seed an unrelated keyword on the JPEG to ensure non-destructive merging
    subprocess.run(
        [
            "exiftool",
            "-m",
            "-overwrite_original",
            "-XMP-dc:Subject+=Holidays",
            "-IPTC:Keywords+=Holidays",
            str(img),
        ],
        check=True,
        capture_output=True,
    )

    with ExifToolWrapper() as exif:
        for _ in range(2):
            existing_img = exif.read_metadata(img, tz)
            res = exif.apply_metadata(
                img,
                taken_epoch_utc=epoch,
                gps=None,
                description="Holiday dinner",
                existing=existing_img,
                tz=tz,
                favorited=True,
                people=("Alice", "Bob Smith", "alice"),
            )
            assert res.favorite_written is True
            assert res.people_written is True

        tags = _raw_exiftool_tags(img)
        assert tags["XMP-xmp:Rating"] == 5
        assert tags["XMP-iptcExt:PersonInImage"] == ["Alice", "Bob Smith"]
        assert tags["XMP-dc:Subject"] == ["Holidays", "Alice", "Bob Smith"]
        assert tags["IPTC:Keywords"] == ["Holidays", "Alice", "Bob Smith"]

        reread_img = exif.read_metadata(img, tz)
        assert reread_img.is_favorited is True
        assert reread_img.people == ("Alice", "Bob Smith")

        # Video receives XMP:Rating=5, XMP-iptcExt:PersonInImage, and XMP-dc:Subject cleanly
        existing_vid = exif.read_metadata(vid, tz)
        res_vid = exif.apply_metadata(
            vid,
            taken_epoch_utc=epoch,
            gps=None,
            description=None,
            existing=existing_vid,
            tz=tz,
            favorited=True,
            people=("Alice", "Carol"),
        )
        assert res_vid.favorite_written is True
        assert res_vid.people_written is True

        reread_vid = exif.read_metadata(vid, tz)
        assert reread_vid.is_favorited is True
        assert reread_vid.people == ("Alice", "Carol")

        # Enriching an already-enriched image is a clean no-op
        noop = exif.enrich_existing_file(
            img, tz=tz, favorited=True, people=("Alice", "Bob Smith")
        )
        assert noop.updated is False

        # Adding a new person preserves mtime and appends without duplicates
        before_mtime = img.stat().st_mtime
        added = exif.enrich_existing_file(
            img, tz=tz, favorited=True, people=("Alice", "Carol")
        )
        assert added.updated is True
        assert added.favorite_written is False
        assert added.people_added == ("Carol",)
        assert abs(img.stat().st_mtime - before_mtime) <= 1
        assert exif.read_metadata(img, tz).people == ("Alice", "Bob Smith", "Carol")


def test_rescue_metadata_copies_favorite_and_people_tags(tmp_path: Path) -> None:
    loser = save_image(tmp_path / "loser_fav.jpg", width=400, height=300, seed=18)
    winner = save_image(tmp_path / "winner_plain.jpg", width=800, height=600, seed=18)
    tz = ZoneInfo("UTC")
    epoch = int(datetime(2024, 5, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp())

    with ExifToolWrapper() as exif:
        exif.apply_metadata(
            loser,
            taken_epoch_utc=epoch,
            gps=None,
            description=None,
            existing=exif.read_metadata(loser, tz),
            tz=tz,
            favorited=True,
            people=("Alice", "Bob"),
        )
        exif.apply_metadata(
            winner,
            taken_epoch_utc=epoch,
            gps=None,
            description=None,
            existing=exif.read_metadata(winner, tz),
            tz=tz,
        )

        exif.rescue_metadata(
            loser,
            winner,
            rescue_gps=False,
            rescue_description=False,
            tz=tz,
            rescue_favorite=True,
            rescue_people=True,
        )
        rescued = exif.read_metadata(winner, tz)
        assert rescued.is_favorited is True
        assert rescued.people == ("Alice", "Bob")


def test_read_detailed_metadata_extracts_camera_exposure_gps_and_rich_tags(tmp_path: Path) -> None:
    """Verify read_detailed_metadata parses camera, lens, exposure, GPS, caption, favorite, and people."""
    img = save_image(tmp_path / "portrait.jpg", width=800, height=600, seed=42)
    subprocess.run(
        [
            "exiftool",
            "-m",
            "-overwrite_original",
            "-EXIF:Make=Apple",
            "-EXIF:Model=iPhone 15 Pro",
            "-EXIF:LensModel=iPhone 15 Pro back triple camera 6.765mm f/1.78",
            "-EXIF:Software=18.2",
            "-EXIF:FNumber=1.8",
            "-EXIF:ExposureTime=0.004",
            "-EXIF:ISO=100",
            "-EXIF:FocalLength=6.8",
            "-EXIF:FocalLengthIn35mmFormat=24",
            "-EXIF:ExposureCompensation=0.5",
            "-EXIF:Flash#=16",
            "-EXIF:WhiteBalance#=0",
            "-EXIF:ColorSpace#=1",
            "-EXIF:DateTimeOriginal=2025:07:14 15:22:10",
            "-EXIF:OffsetTimeOriginal=-04:00",
            "-EXIF:GPSLatitude=37.7749",
            "-EXIF:GPSLatitudeRef=N",
            "-EXIF:GPSLongitude=122.4194",
            "-EXIF:GPSLongitudeRef=W",
            "-EXIF:GPSAltitude=18.5",
            "-EXIF:GPSAltitudeRef=0",
            "-EXIF:ImageDescription=Coastal ridge sunset",
            "-XMP:Rating=5",
            "-XMP-iptcExt:PersonInImage+=Alice Example",
            "-XMP-dc:Subject+=Alice Example",
            "-XMP-dc:Subject+=Hiking",
            str(img),
        ],
        check=True,
        capture_output=True,
    )

    with ExifToolWrapper() as exif:
        detailed = exif.read_detailed_metadata(img, ZoneInfo("America/New_York"))
        data = detailed.to_dict()

    assert data["exif_available"] is True
    assert data["camera_make"] == "Apple"
    assert data["camera_model"] == "iPhone 15 Pro"
    assert "6.765mm" in (data["lens_model"] or "")
    assert data["software"] == "18.2"
    assert data["aperture"] == 1.8
    assert data["shutter_speed"] == "1/250 s"
    assert data["iso"] == 100
    assert data["focal_length_mm"] == 6.8
    assert data["focal_length_35mm"] == 24
    assert data["exposure_bias"] == 0.5
    assert data["flash"] == "Off"
    assert data["white_balance"] == "Auto"
    assert data["color_space"] == "sRGB"
    assert data["timezone_offset"] == "-04:00"
    assert data["description"] == "Coastal ridge sunset"
    assert data["favorited"] is True
    assert data["rating"] == 5
    assert data["people"] == ["Alice Example"]
    assert data["keywords"] == ["Alice Example", "Hiking"]
    assert data["file_type"] == "JPEG"
    assert data["mime_type"] == "image/jpeg"
    assert data["width"] == 800
    assert data["height"] == 600
    assert data["megapixels"] == 0.48
    assert data["gps"] is not None
    assert abs(data["gps"]["latitude"] - 37.7749) < 0.001
    assert abs(data["gps"]["longitude"] - (-122.4194)) < 0.001
    assert data["gps"]["maps_url"].startswith("https://www.google.com/maps?q=37.7749")
