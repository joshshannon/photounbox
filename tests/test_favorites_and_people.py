"""Tests for Takeout Favorites & People parsing and pipeline metadata embedding."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from photounbox.config import AppConfig, load_app_config
from photounbox.exif_writer import ExifToolWrapper
from photounbox.pipeline import SyncPipeline
from photounbox.takeout_matcher import parse_takeout_json

from conftest import TEST_TOKEN_ENCRYPTION_KEY, make_takeout_json, save_image, write_zip


def _make_rich_json(
    *,
    title: str,
    taken_ts: int,
    description: str = "",
    geo: tuple[float, float, float] | None = None,
    favorited: bool = False,
    people: list[str] | None = None,
) -> bytes:
    raw = dict(
        make_takeout_json(
            title=title,
            taken_ts=taken_ts,
            description=description,
            geo=geo,
        )
    )
    if favorited:
        raw["favorited"] = True
    if people:
        raw["people"] = [{"name": n} for n in people]
    return json.dumps(raw).encode("utf-8")


def test_parse_takeout_json_favorites_and_people_deduplication(tmp_path: Path) -> None:
    sidecar = tmp_path / "IMG_1001.jpg.supplemental-metadata.json"
    sidecar.write_text(
        json.dumps(
            {
                "title": "IMG_1001.jpg",
                "favorited": True,
                "people": [
                    {"name": "Alice"},
                    {"name": "  Bob Smith  "},
                    {"name": "alice"},
                    {"name": ""},
                    {"other": "ignored"},
                ],
                "photoTakenTime": {"timestamp": "1718452800"},
            }
        ),
        encoding="utf-8",
    )

    meta = parse_takeout_json(sidecar)
    assert meta.favorited is True
    assert meta.people == ("Alice", "Bob Smith")
    assert meta.has_people is True

    cfg_default = load_app_config({"TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY})
    assert cfg_default.write_favorites_metadata is True
    assert cfg_default.write_people_metadata is True

    cfg_off = load_app_config(
        {
            "TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY,
            "WRITE_FAVORITES_METADATA": "false",
            "WRITE_PEOPLE_METADATA": "false",
        }
    )
    assert cfg_off.write_favorites_metadata is False
    assert cfg_off.write_people_metadata is False


def test_pipeline_embeds_favorites_and_people_on_import_and_skips_exact_dupes(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """New imports embed Favorites/People, while repeat exact duplicates skip immediately
    without touching ExifTool."""
    ts = int(datetime(2024, 7, 10, 16, 0, 0, tzinfo=timezone.utc).timestamp())
    img1_bytes = save_image(tmp_path / "pic1.jpg", width=800, height=600, seed=71).read_bytes()
    img2_bytes = save_image(tmp_path / "pic2.jpg", width=800, height=600, seed=72).read_bytes()

    # First sync: pic1 has Favorite + People; pic2 has neither yet
    write_zip(
        app_config.staging_dir / "alice" / "takeout-20260711T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/PIC_1.jpg": img1_bytes,
            "Takeout/Google Photos/Photos from 2024/PIC_1.jpg.json": _make_rich_json(
                title="PIC_1.jpg",
                taken_ts=ts,
                favorited=True,
                people=["Alice", "Bob"],
            ),
            "Takeout/Google Photos/Photos from 2024/PIC_2.jpg": img2_bytes,
            "Takeout/Google Photos/Photos from 2024/PIC_2.jpg.json": _make_rich_json(
                title="PIC_2.jpg",
                taken_ts=ts + 60,
            ),
        },
    )
    res1 = SyncPipeline(app_config).run(local_only=True)
    assert res1.total_errors == 0
    assert res1.accounts["alice"].new_imported == 2

    tz = ZoneInfo(app_config.tz)
    photos = sorted(app_config.photos_dir.rglob("*.jpg"))
    assert len(photos) == 2
    pic1_dest = [p for p in photos if "PIC_1" in p.name][0]
    pic2_dest = [p for p in photos if "PIC_2" in p.name][0]

    with ExifToolWrapper() as exif:
        m1 = exif.read_metadata(pic1_dest, tz)
        assert m1.is_favorited is True
        assert m1.people == ("Alice", "Bob")

        m2 = exif.read_metadata(pic2_dest, tz)
        assert m2.is_favorited is False
        assert m2.people == ()

    # Second sync: re-exporting exact duplicate pic2 must skip immediately without calling ExifTool
    write_zip(
        app_config.staging_dir / "alice" / "takeout-20260811T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/PIC_2.jpg": img2_bytes,
            "Takeout/Google Photos/Photos from 2024/PIC_2.jpg.json": _make_rich_json(
                title="PIC_2.jpg",
                taken_ts=ts + 60,
                favorited=True,
                people=["Carol"],
            ),
        },
    )
    pipeline2 = SyncPipeline(app_config)
    with patch.object(
        pipeline2.exiftool,
        "enrich_existing_file",
        side_effect=AssertionError("Exact dupes must not invoke ExifTool enrichment"),
    ), patch.object(
        pipeline2.exiftool,
        "read_metadata",
        side_effect=AssertionError("Exact dupes must not invoke ExifTool read_metadata"),
    ):
        res2 = pipeline2.run(local_only=True)
    assert res2.total_errors == 0
    assert res2.accounts["alice"].exact_dupes_skipped_same_account == 1
    assert res2.accounts["alice"].metadata_merged == 0

    with ExifToolWrapper() as exif:
        m2_after = exif.read_metadata(pic2_dest, tz)
        assert m2_after.is_favorited is False
        assert m2_after.people == ()
