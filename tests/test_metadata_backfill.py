"""Tests for Takeout Favorites & People parsing, pipeline enrichment, and CLI backfill-metadata."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from photounbox.cli import main as cli_main
from photounbox.config import AppConfig, load_app_config
from photounbox.dedupe_db import DedupeDB
from photounbox.exif_writer import ExifToolWrapper
from photounbox.metadata_backfill import backfill_existing_library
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
    without touching ExifTool (retroactive enrichment is handled by `backfill-metadata`)."""
    from unittest.mock import patch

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


def test_backfill_metadata_cli_updates_existing_library_and_follows_winner(
    app_config: AppConfig, tmp_path: Path, monkeypatch
) -> None:
    """Backfills Favorites & People into an existing library from local Takeout zips/dirs,
    follows duplicate_of_id to active winners, preserves mtimes, leaves zips untouched,
    and is idempotent on repeat runs."""
    ts = int(datetime(2024, 9, 15, 19, 30, 0, tzinfo=timezone.utc).timestamp())
    hi_bytes = save_image(tmp_path / "hi.jpg", width=800, height=600, seed=81).read_bytes()
    lo_bytes = save_image(tmp_path / "lo.jpg", width=400, height=300, seed=81).read_bytes()

    # Step 1: Simulate an existing legacy library imported BEFORE Favorites/People were enabled
    app_config.write_favorites_metadata = False
    app_config.write_people_metadata = False

    alice_zip_entries = {
        "Takeout/Google Photos/Photos from 2024/BEACH.jpg": hi_bytes,
        "Takeout/Google Photos/Photos from 2024/BEACH.jpg.json": _make_rich_json(
            title="BEACH.jpg",
            taken_ts=ts,
            favorited=True,
            people=["Alice"],
        ),
    }
    bob_zip_entries = {
        "Takeout/Google Photos/Photos from 2024/BEACH_shared.jpg": lo_bytes,
        "Takeout/Google Photos/Photos from 2024/BEACH_shared.jpg.json": _make_rich_json(
            title="BEACH_shared.jpg",
            taken_ts=ts + 10,
            favorited=False,
            people=["Bob"],
        ),
    }
    zip_a = app_config.staging_dir / "alice" / "takeout-20260916T000000Z-001.zip"
    zip_b = app_config.staging_dir / "bob" / "takeout-20260917T000000Z-001.zip"
    write_zip(zip_a, alice_zip_entries)
    write_zip(zip_b, bob_zip_entries)

    first_run = SyncPipeline(app_config).run(local_only=True)
    assert first_run.total_errors == 0

    active_files = list(app_config.photos_dir.rglob("*.jpg"))
    assert len(active_files) == 1
    winner_path = active_files[0]
    original_mtime = winner_path.stat().st_mtime
    tz = ZoneInfo(app_config.tz)

    with ExifToolWrapper() as exif:
        before = exif.read_metadata(winner_path, tz)
        assert before.is_favorited is False
        assert before.people == ()

    # Step 2: Re-enable Favorites & People, place Takeout zips in /staging, and preview with dry-run
    app_config.write_favorites_metadata = True
    app_config.write_people_metadata = True
    write_zip(zip_a, alice_zip_entries)
    write_zip(zip_b, bob_zip_entries)

    dry_summary = backfill_existing_library(app_config, local_only=True, dry_run=True)
    assert dry_summary.errors == 0
    assert dry_summary.files_updated == 2  # both alice & bob sidecars match winner
    assert dry_summary.favorites_embedded == 1
    assert dry_summary.people_tags_added == 2
    # Dry-run made zero file mutations
    with ExifToolWrapper() as exif:
        still_before = exif.read_metadata(winner_path, tz)
        assert still_before.is_favorited is False
        assert still_before.people == ()

    # Step 3: Run live backfill via the CLI entrypoint (`photounbox backfill-metadata --local-only`)
    monkeypatch.setenv("DATA_DIR", str(app_config.data_dir))
    monkeypatch.setenv("STAGING_DIR", str(app_config.staging_dir))
    monkeypatch.setenv("PHOTOS_DIR", str(app_config.photos_dir))
    monkeypatch.setenv("DUPES_REVIEW_DIR", str(app_config.dupes_review_dir))
    monkeypatch.setenv("BACKUP_DIR", str(app_config.backup_dir))
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", app_config.token_encryption_key)
    monkeypatch.setenv("TZ", app_config.tz)

    rc = cli_main(["backfill-metadata", "--local-only"])
    assert rc == 0

    # Both Alice (from active record) AND Bob (followed from quarantined loser -> winner) embedded!
    with ExifToolWrapper() as exif:
        after = exif.read_metadata(winner_path, tz)
        assert after.is_favorited is True
        assert after.people == ("Alice", "Bob")

    # Original mtime preserved and source zips left untouched
    assert abs(winner_path.stat().st_mtime - original_mtime) <= 1
    assert zip_a.exists()
    assert zip_b.exists()

    # Running again is a 100% idempotent no-op
    repeat = backfill_existing_library(app_config, local_only=True, dry_run=False)
    assert repeat.errors == 0
    assert repeat.files_updated == 0
    assert repeat.already_up_to_date == 2

    # Also verify --source with an extracted directory works directly
    extracted_dir = tmp_path / "extracted_takeout" / "Photos from 2024"
    extracted_dir.mkdir(parents=True)
    (extracted_dir / "BEACH.jpg").write_bytes(hi_bytes)
    (extracted_dir / "BEACH.jpg.json").write_bytes(
        _make_rich_json(title="BEACH.jpg", taken_ts=ts, people=["Carol"])
    )
    src_summary = backfill_existing_library(
        app_config, sources=[tmp_path / "extracted_takeout"], dry_run=False
    )
    assert src_summary.errors == 0
    assert src_summary.files_updated == 1
    assert src_summary.people_tags_added == 1
    with ExifToolWrapper() as exif:
        assert exif.read_metadata(winner_path, tz).people == ("Alice", "Bob", "Carol")


def test_backfill_metadata_cleans_up_temp_drive_downloads_and_keeps_drive_intact(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Drive-fetched backfill zips are removed from /staging after processing while Drive is untouched."""
    from unittest.mock import MagicMock
    from photounbox.drive_fetcher import ExportBatch, GoogleDriveFetcher, RemoteZipFile

    ts = int(datetime(2024, 10, 1, 15, 0, 0, tzinfo=timezone.utc).timestamp())
    img_bytes = save_image(tmp_path / "drive_pic.jpg", width=800, height=600, seed=91).read_bytes()
    entries = {
        "Takeout/Google Photos/Photos from 2024/DRIVE_PIC.jpg": img_bytes,
        "Takeout/Google Photos/Photos from 2024/DRIVE_PIC.jpg.json": _make_rich_json(
            title="DRIVE_PIC.jpg", taken_ts=ts, favorited=True, people=["Alice"]
        ),
    }

    # Seed legacy active file without Favorites/People
    app_config.write_favorites_metadata = False
    app_config.write_people_metadata = False
    write_zip(app_config.staging_dir / "alice" / "takeout-20261002T000000Z-001.zip", entries)
    assert SyncPipeline(app_config).run(local_only=True).total_errors == 0

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        acc = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref",
            enabled=True,
        )

    app_config.write_favorites_metadata = True
    app_config.write_people_metadata = True

    staged_zip = (
        app_config.staging_dir
        / "alice"
        / "takeout-20261002T000000Z"
        / "takeout-20261002T000000Z-001.zip"
    )

    def _fake_download(batch: ExportBatch, **_kwargs) -> list[Path]:
        write_zip(staged_zip, entries)
        batch.local_zips = [staged_zip]
        return [staged_zip]

    fake_fetcher = MagicMock(spec=GoogleDriveFetcher)
    fake_fetcher.list_batches.return_value = [
        ExportBatch(
            account="alice",
            batch_id="takeout-20261002T000000Z",
            source="drive",
            remote_account=acc,
            remote_files=[
                RemoteZipFile(
                    file_id="f1",
                    name="takeout-20261002T000000Z-001.zip",
                    size=1024,
                    mod_time=None,
                    part_num=1,
                )
            ],
        )
    ]
    fake_fetcher.download_batch.side_effect = _fake_download

    summary = backfill_existing_library(
        app_config,
        account_filter="alice",
        local_only=False,
        dry_run=False,
        drive_fetcher=fake_fetcher,
    )
    assert summary.errors == 0
    assert summary.files_updated == 1
    assert summary.favorites_embedded == 1
    assert summary.people_tags_added == 1
    # Temp Drive zip was cleaned up from /staging, and Drive delete was NEVER called
    assert not staged_zip.exists()
    assert not staged_zip.parent.exists()
    fake_fetcher.delete_remote_batch.assert_not_called()

    dest_file = next(app_config.photos_dir.rglob("*.jpg"))
    with ExifToolWrapper() as exif:
        meta = exif.read_metadata(dest_file, ZoneInfo(app_config.tz))
        assert meta.is_favorited is True
        assert meta.people == ("Alice",)


def test_backfill_metadata_keep_staging_zips_retains_drive_downloads(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """When KEEP_STAGING_ZIPS=true, backfill-metadata retains Drive-downloaded zips in /staging."""
    from unittest.mock import MagicMock
    from photounbox.drive_fetcher import ExportBatch, GoogleDriveFetcher, RemoteZipFile

    ts = int(datetime(2024, 10, 2, 15, 0, 0, tzinfo=timezone.utc).timestamp())
    img_bytes = save_image(tmp_path / "drive_keep_bf.jpg", width=800, height=600, seed=92).read_bytes()
    entries = {
        "Takeout/Google Photos/Photos from 2024/DRIVE_KEEP_BF.jpg": img_bytes,
        "Takeout/Google Photos/Photos from 2024/DRIVE_KEEP_BF.jpg.json": _make_rich_json(
            title="DRIVE_KEEP_BF.jpg", taken_ts=ts, favorited=True, people=["Alice"]
        ),
    }

    app_config.write_favorites_metadata = False
    app_config.write_people_metadata = False
    write_zip(app_config.staging_dir / "alice" / "takeout-20261003T000000Z-001.zip", entries)
    assert SyncPipeline(app_config).run(local_only=True).total_errors == 0

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        acc = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref",
            enabled=True,
        )

    app_config.write_favorites_metadata = True
    app_config.write_people_metadata = True
    app_config.keep_staging_zips = True

    staged_zip = (
        app_config.staging_dir
        / "alice"
        / "takeout-20261003T000000Z"
        / "takeout-20261003T000000Z-001.zip"
    )

    def _fake_download(batch: ExportBatch, **_kwargs) -> list[Path]:
        write_zip(staged_zip, entries)
        batch.local_zips = [staged_zip]
        return [staged_zip]

    fake_fetcher = MagicMock(spec=GoogleDriveFetcher)
    fake_fetcher.list_batches.return_value = [
        ExportBatch(
            account="alice",
            batch_id="takeout-20261003T000000Z",
            source="drive",
            remote_account=acc,
            remote_files=[
                RemoteZipFile(
                    file_id="f2",
                    name="takeout-20261003T000000Z-001.zip",
                    size=1024,
                    mod_time=None,
                    part_num=1,
                )
            ],
        )
    ]
    fake_fetcher.download_batch.side_effect = _fake_download

    summary = backfill_existing_library(
        app_config,
        account_filter="alice",
        local_only=False,
        dry_run=False,
        drive_fetcher=fake_fetcher,
    )
    assert summary.errors == 0
    assert summary.files_updated == 1
    assert staged_zip.exists()
