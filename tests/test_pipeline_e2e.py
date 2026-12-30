"""End-to-end tests for multi-part zips, album dedupe, disk space check, dry-run, and Drive cleanup."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from photounbox.config import AppConfig
from photounbox.dedupe_db import AccountRecord, DedupeDB
from photounbox.drive_fetcher import (
    ExportBatch,
    GoogleDriveFetcher,
    RemoteZipFile,
    discover_local_inbox_batches,
)
from photounbox.extractor import (
    InsufficientDiskSpaceError,
    check_staging_disk_space,
)
from photounbox.pipeline import SyncPipeline

from conftest import make_takeout_json, save_image, write_zip


def test_multipart_zip_splits_photo_and_json_plus_album_duplicate(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Photo in part 001 and JSON in part 002 must match cleanly; duplicate copy in an
    album folder must be ignored so only one copy ends up in /photos."""
    ts = int(datetime(2024, 5, 20, 17, 0, 0, tzinfo=timezone.utc).timestamp())  # 13:00:00 EDT
    img_bytes = save_image(tmp_path / "split.jpg", width=640, height=480, seed=77).read_bytes()

    batch_dir = app_config.staging_dir / "account_a"
    # Part 1 holds the photo (in both Photos from 2024 AND an album folder)
    write_zip(
        batch_dir / "takeout-20260501T080000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_SPLIT.jpg": img_bytes,
            "Takeout/Google Photos/Summer Vacation/IMG_SPLIT.jpg": img_bytes,
        },
    )
    # Part 2 holds the JSON sidecar!
    write_zip(
        batch_dir / "takeout-20260501T080000Z-002.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_SPLIT.jpg.supplemental-metadata.json": make_takeout_json(
                title="IMG_SPLIT.jpg",
                taken_ts=ts,
                geo=(40.7128, -74.0060, 10.0),
            ),
        },
    )

    pipeline = SyncPipeline(app_config)
    summary = pipeline.run(local_only=True)

    acc = summary.accounts["account_a"]
    assert acc.errors == 0
    assert acc.total_files == 2
    assert acc.new_imported == 1
    assert acc.exact_dupes_skipped_same_account == 1
    assert acc.gps_written == 1

    photos = list((app_config.photos_dir / "2024" / "05").glob("*.jpg"))
    assert len(photos) == 1
    assert photos[0].name == "2024-05-20_13-00-00_IMG_SPLIT.jpg"

    # Staged zips cleaned up after successful batch
    assert not list(app_config.staging_dir.rglob("*.zip"))


def test_incomplete_multipart_batch_is_deferred(tmp_path: Path) -> None:
    """If part 001 and part 003 exist without part 002, batch must be skipped safely."""
    staging = tmp_path / "staging"
    write_zip(staging / "account_a" / "takeout-20260501T080000Z-001.zip", {"a.txt": "1"})
    write_zip(staging / "account_a" / "takeout-20260501T080000Z-003.zip", {"c.txt": "3"})

    batches = discover_local_inbox_batches(staging)
    assert batches == []


def test_insufficient_disk_space_fails_gracefully(tmp_path: Path) -> None:
    zpath = write_zip(tmp_path / "big.zip", {"data.bin": b"A" * 50_000})
    fake_usage = type("Usage", (), {"total": 1000, "used": 950, "free": 50})()
    with patch("photounbox.extractor.shutil.disk_usage", return_value=fake_usage):
        with pytest.raises(InsufficientDiskSpaceError, match="Insufficient disk space"):
            check_staging_disk_space([zpath], tmp_path)


def test_dry_run_makes_zero_filesystem_or_db_mutations(
    app_config: AppConfig, tmp_path: Path
) -> None:
    app_config.dry_run = True
    img_bytes = save_image(tmp_path / "dry.jpg", seed=9).read_bytes()
    zpath = write_zip(
        app_config.staging_dir / "takeout-20260601T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_DRY.jpg": img_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_DRY.jpg.json": make_takeout_json(
                title="IMG_DRY.jpg", taken_ts=1718454600
            ),
        },
    )

    pipeline = SyncPipeline(app_config)
    summary = pipeline.run(local_only=True)

    assert summary.accounts["local"].new_imported == 1
    assert summary.total_errors == 0
    # Nothing created in /photos, /dupes_review, or /data/sync.db, and staging zip remains intact!
    assert not app_config.photos_dir.exists() or not list(app_config.photos_dir.rglob("*"))
    assert not app_config.dupes_review_dir.exists() or not list(app_config.dupes_review_dir.rglob("*"))
    assert not app_config.db_path.exists()
    assert zpath.exists()


class _FakeDriveFetcher(GoogleDriveFetcher):
    def __init__(
        self,
        config: AppConfig,
        zip_source: Path,
        *,
        batch_id: str = "takeout-20260701T000000Z",
    ) -> None:
        super().__init__(config)
        self.zip_source = zip_source
        self.batch_id = batch_id
        self.downloaded_batches: list[tuple[str, str]] = []
        self.deleted_batches: list[tuple[str, str]] = []

    def list_batches(
        self, account: AccountRecord, *, db=None, now_utc=None
    ) -> list[ExportBatch]:
        return [
            ExportBatch(
                account=account.name,
                batch_id=self.batch_id,
                source="drive",
                remote_account=account,
                remote_files=[
                    RemoteZipFile(
                        file_id=f"drive-file-{self.batch_id}",
                        name=f"{self.batch_id}-001.zip",
                        size=self.zip_source.stat().st_size,
                        mod_time=None,
                        part_num=1,
                    )
                ],
            )
        ]

    def download_batch(self, batch: ExportBatch, *, db=None) -> list[Path]:
        self.downloaded_batches.append((batch.account, batch.batch_id))
        dest = self.config.staging_dir / batch.account / batch.batch_id
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / f"{batch.batch_id}-001.zip"
        out.write_bytes(self.zip_source.read_bytes())
        batch.local_zips = [out]
        return [out]

    def delete_remote_batch(self, batch: ExportBatch, *, db=None) -> None:
        self.deleted_batches.append((batch.account, batch.batch_id))


def test_delete_from_drive_flag_respected(app_config: AppConfig, tmp_path: Path) -> None:
    with DedupeDB(app_config.db_path) as db:
        db.upsert_account(
            name="account_a",
            email="a@example.com",
            drive_folder="Takeout",
            access_token="tok",
            refresh_token="ref",
        )
    img_bytes = save_image(tmp_path / "drv.jpg", seed=13).read_bytes()
    src_zip = write_zip(
        tmp_path / "drv.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_DRV.jpg": img_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_DRV.jpg.json": make_takeout_json(
                title="IMG_DRV.jpg", taken_ts=1718454600
            ),
        },
    )

    # 1. Default DELETE_FROM_DRIVE=false -> does NOT delete remote batch
    app_config.delete_from_drive = False
    fetcher1 = _FakeDriveFetcher(app_config, src_zip, batch_id="takeout-20260701T000000Z")
    SyncPipeline(app_config, drive_fetcher=fetcher1).run()
    assert fetcher1.downloaded_batches == [("account_a", "takeout-20260701T000000Z")]
    assert fetcher1.deleted_batches == []

    # 2. Subsequent run with same batch still on Drive -> skips without re-downloading!
    fetcher_skip = _FakeDriveFetcher(app_config, src_zip, batch_id="takeout-20260701T000000Z")
    skip_summary = SyncPipeline(app_config, drive_fetcher=fetcher_skip).run()
    assert fetcher_skip.downloaded_batches == []
    assert fetcher_skip.deleted_batches == []
    assert skip_summary.accounts["account_a"].batches_processed == 0

    # 3. DELETE_FROM_DRIVE=true on a new batch -> downloads & deletes remote batch after zero-error run
    app_config.delete_from_drive = True
    fetcher2 = _FakeDriveFetcher(app_config, src_zip, batch_id="takeout-20260702T000000Z")
    SyncPipeline(app_config, drive_fetcher=fetcher2).run()
    assert fetcher2.downloaded_batches == [("account_a", "takeout-20260702T000000Z")]
    assert fetcher2.deleted_batches == [("account_a", "takeout-20260702T000000Z")]


def test_dry_run_does_not_mark_drive_batch_completed(app_config: AppConfig, tmp_path: Path) -> None:
    """A dry-run must not block the subsequent live run from downloading and importing the batch."""
    with DedupeDB(app_config.db_path) as db:
        db.upsert_account(
            name="account_a",
            email="a@example.com",
            drive_folder="Takeout",
            access_token="tok",
            refresh_token="ref",
        )
    img_bytes = save_image(tmp_path / "drv2.jpg", seed=17).read_bytes()
    src_zip = write_zip(
        tmp_path / "drv2.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_DRV2.jpg": img_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_DRV2.jpg.json": make_takeout_json(
                title="IMG_DRV2.jpg", taken_ts=1718454600
            ),
        },
    )

    # Dry-run processes batch but does NOT record it as completed
    app_config.dry_run = True
    fetcher_dry = _FakeDriveFetcher(app_config, src_zip, batch_id="takeout-20260703T000000Z")
    SyncPipeline(app_config, drive_fetcher=fetcher_dry).run()
    assert fetcher_dry.downloaded_batches == [("account_a", "takeout-20260703T000000Z")]
    with DedupeDB(app_config.db_path) as db:
        assert db.is_batch_completed("account_a", "takeout-20260703T000000Z") is False

    # Live run downloads and imports it, then marks it completed so the 3rd run skips it
    app_config.dry_run = False
    fetcher_live = _FakeDriveFetcher(app_config, src_zip, batch_id="takeout-20260703T000000Z")
    live_summary = SyncPipeline(app_config, drive_fetcher=fetcher_live).run()
    assert live_summary.accounts["account_a"].new_imported == 1

    fetcher_after = _FakeDriveFetcher(app_config, src_zip, batch_id="takeout-20260703T000000Z")
    SyncPipeline(app_config, drive_fetcher=fetcher_after).run()
    assert fetcher_after.downloaded_batches == []


def test_cancel_interrupts_mid_drive_download_and_zip_extraction(
    app_config: AppConfig, tmp_path: Path, monkeypatch
) -> None:
    """Verify cancel_event aborts Drive downloads between chunks (removing .part) and zip extraction."""
    import threading
    import pytest
    from photounbox import drive_fetcher as df_mod
    from photounbox.config import SyncCancelledError
    from photounbox.extractor import extract_batch_zips

    # 1. Mid-download cancellation between chunks
    cancel_evt = threading.Event()
    chunks_fetched = 0

    class _FakeMediaDownload:
        def __init__(self, fh, request, chunksize):
            self.fh = fh

        def next_chunk(self):
            nonlocal chunks_fetched
            chunks_fetched += 1
            self.fh.write(b"x" * 1024)
            if chunks_fetched == 2:
                cancel_evt.set()
            return type("_Status", (), {"progress": lambda self: 0.1 * chunks_fetched})(), False

    class _FakeService:
        def files(self):
            return self

        def get_media(self, fileId):
            return {"fileId": fileId}

    monkeypatch.setattr(df_mod, "MediaIoBaseDownload", _FakeMediaDownload)

    acc = AccountRecord(
        id=1,
        name="account_a",
        email="a@example.com",
        refresh_token="ref",
    )
    batch = ExportBatch(
        account="account_a",
        batch_id="takeout-20260705T000000Z",
        source="drive",
        remote_account=acc,
        remote_files=[
            RemoteZipFile(
                file_id="big-file-id",
                name="takeout-20260705T000000Z-001.zip",
                size=50_000_000_000,
                mod_time=None,
                part_num=1,
            )
        ],
    )
    fetcher = GoogleDriveFetcher(app_config, service_factory=lambda _creds: _FakeService())
    monkeypatch.setattr(fetcher, "_build_credentials", lambda _acc, db=None: object())

    with pytest.raises(SyncCancelledError):
        fetcher.download_batch(batch, cancel_event=cancel_evt)

    # Stopped immediately after chunk 2 (never downloaded all chunks) and deleted .part file
    assert chunks_fetched == 2
    stage_dir = app_config.staging_dir / "account_a" / "takeout-20260705T000000Z"
    assert not (stage_dir / ".takeout-20260705T000000Z-001.zip.part").exists()
    assert not (stage_dir / "takeout-20260705T000000Z-001.zip").exists()

    # 2. Mid-extraction cancellation
    zpath = write_zip(
        tmp_path / "cancel_ext.zip",
        {
            "Takeout/Google Photos/Photos from 2024/a.jpg": b"abc",
            "Takeout/Google Photos/Photos from 2024/b.jpg": b"def",
        },
    )
    ext_cancel = threading.Event()
    ext_cancel.set()
    with pytest.raises(SyncCancelledError):
        extract_batch_zips([zpath], tmp_path / "out", cancel_event=ext_cancel)


def test_skip_trashed_photos_by_json_flag_and_trash_folder(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Verify Takeout items in Trash/Bin folders or with JSON trashed=true are skipped by default."""
    keep_bytes = save_image(tmp_path / "keep.jpg", seed=91).read_bytes()
    trashed_json_bytes = save_image(tmp_path / "trashed_json.jpg", seed=92).read_bytes()
    trashed_folder_bytes = save_image(tmp_path / "trashed_folder.jpg", seed=93).read_bytes()

    trashed_sidecar = make_takeout_json(title="IMG_TRASHED.jpg", taken_ts=1718454600)
    trashed_sidecar["trashed"] = True

    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260815T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_KEEP.jpg": keep_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_KEEP.jpg.json": make_takeout_json(
                title="IMG_KEEP.jpg", taken_ts=1718454500
            ),
            "Takeout/Google Photos/Photos from 2024/IMG_TRASHED.jpg": trashed_json_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_TRASHED.jpg.json": trashed_sidecar,
            "Takeout/Google Photos/Trash/IMG_IN_TRASH.jpg": trashed_folder_bytes,
            "Takeout/Google Photos/Trash/IMG_IN_TRASH.jpg.json": make_takeout_json(
                title="IMG_IN_TRASH.jpg", taken_ts=1718454700
            ),
        },
    )

    summary = SyncPipeline(app_config).run(local_only=True)
    acc = summary.accounts["account_a"]
    assert acc.new_imported == 1
    assert acc.trashed_skipped == 2
    assert acc.errors == 0

    imported = list(app_config.photos_dir.rglob("*.jpg"))
    assert len(imported) == 1
    assert "IMG_KEEP" in imported[0].name


def test_purge_trashed_from_library_removes_same_account_and_protects_other_account(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Verify PURGE_TRASHED_FROM_LIBRARY=true removes same-account trashed copies but protects other accounts."""
    own_bytes = save_image(tmp_path / "own.jpg", seed=94).read_bytes()
    shared_bytes = save_image(tmp_path / "shared.jpg", seed=95).read_bytes()

    # Initial import: account_a owns own.jpg, account_b owns shared.jpg
    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260901T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_OWN.jpg": own_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_OWN.jpg.json": make_takeout_json(
                title="IMG_OWN.jpg", taken_ts=1718454500
            ),
        },
    )
    write_zip(
        app_config.staging_dir / "account_b" / "takeout-20260901T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_SHARED.jpg": shared_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_SHARED.jpg.json": make_takeout_json(
                title="IMG_SHARED.jpg", taken_ts=1718454600
            ),
        },
    )
    SyncPipeline(app_config).run(local_only=True)
    assert len(list(app_config.photos_dir.rglob("*.jpg"))) == 2

    # Later export from account_a has BOTH photos trashed (one via JSON, one via Trash/ folder)
    trashed_own_meta = make_takeout_json(title="IMG_OWN.jpg", taken_ts=1718454500)
    trashed_own_meta["trashed"] = True
    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260902T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_OWN.jpg": own_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_OWN.jpg.json": trashed_own_meta,
            "Takeout/Google Photos/Trash/IMG_SHARED.jpg": shared_bytes,
            "Takeout/Google Photos/Trash/IMG_SHARED.jpg.json": make_takeout_json(
                title="IMG_SHARED.jpg", taken_ts=1718454600
            ),
        },
    )

    # First check DRY_RUN=True with purge_trashed_from_library=True -> zero disk deletions
    app_config.purge_trashed_from_library = True
    app_config.dry_run = True
    dry_summary = SyncPipeline(app_config).run(local_only=True)
    assert dry_summary.accounts["account_a"].trashed_skipped == 2
    assert dry_summary.accounts["account_a"].trashed_removed == 1
    assert len(list(app_config.photos_dir.rglob("*.jpg"))) == 2

    # Live run removes account_a's own photo, keeps account_b's shared photo intact!
    app_config.dry_run = False
    live_summary = SyncPipeline(app_config).run(local_only=True)
    assert live_summary.accounts["account_a"].trashed_skipped == 2
    assert live_summary.accounts["account_a"].trashed_removed == 1
    remaining = list(app_config.photos_dir.rglob("*.jpg"))
    assert len(remaining) == 1
    assert "IMG_SHARED" in remaining[0].name


def test_exiftool_write_warning_does_not_fail_batch_or_block_cleanup(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Non-fatal ExifTool write warnings (e.g. JPEG bytes misnamed .png) must still import,
    record metadata_warnings without incrementing errors, mark the batch completed, clean up
    staging zips, and also work cleanly during missing-file restores."""
    ts = int(datetime(2024, 6, 15, 16, 0, 0, tzinfo=timezone.utc).timestamp())
    valid_bytes = save_image(tmp_path / "valid.jpg", width=640, height=480, seed=101).read_bytes()
    # Real JPEG bytes stored with a .png extension — ExifTool rejects writes with
    # "Not a valid PNG (looks more like a JPEG)".
    misnamed_jpeg_bytes = save_image(
        tmp_path / "misnamed_src.jpg", width=640, height=480, seed=102
    ).read_bytes()

    app_config.keep_staging_zips = False
    zip_path = app_config.staging_dir / "account_a" / "takeout-20260903T000000Z-1-001.zip"
    write_zip(
        zip_path,
        {
            "Takeout/Google Photos/Photos from 2024/IMG_VALID.jpg": valid_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_VALID.jpg.json": make_takeout_json(
                title="IMG_VALID.jpg", taken_ts=ts
            ),
            "Takeout/Google Photos/Photos from 2024/IMG_MISNAMED.png": misnamed_jpeg_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_MISNAMED.png.json": make_takeout_json(
                title="IMG_MISNAMED.png", taken_ts=ts
            ),
        },
    )

    summary = SyncPipeline(app_config).run(local_only=True)
    acc = summary.accounts["account_a"]
    assert acc.new_imported == 2
    assert acc.metadata_warnings == 1
    assert acc.errors == 0
    assert summary.total_errors == 0
    assert summary.to_dict()["metadata_warnings"] == 1

    # Staging zip cleaned up & batch recorded as completed (will not loop on next run)
    assert not zip_path.exists()
    with DedupeDB(app_config.db_path) as db:
        assert db.is_batch_completed("account_a", "takeout-20260903T000000Z-1")

    imported_pngs = list(app_config.photos_dir.rglob("*IMG_MISNAMED*.png"))
    assert len(imported_pngs) == 1
    assert abs(imported_pngs[0].stat().st_mtime - ts) <= 2

    # Remove the misnamed file from /photos and verify self-healing restore also succeeds cleanly
    imported_pngs[0].unlink()
    restore_zip = app_config.staging_dir / "account_a" / "takeout-20260904T000000Z-1-001.zip"
    write_zip(
        restore_zip,
        {
            "Takeout/Google Photos/Photos from 2024/IMG_MISNAMED.png": misnamed_jpeg_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_MISNAMED.png.json": make_takeout_json(
                title="IMG_MISNAMED.png", taken_ts=ts
            ),
        },
    )

    restore_summary = SyncPipeline(app_config).run(local_only=True)
    restore_acc = restore_summary.accounts["account_a"]
    assert restore_acc.restored_missing == 1
    assert restore_acc.metadata_warnings == 1
    assert restore_acc.errors == 0
    assert not restore_zip.exists()
    assert imported_pngs[0].exists()
    assert abs(imported_pngs[0].stat().st_mtime - ts) <= 2


def test_exiftool_rescue_warning_does_not_fail_batch(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """An ExifToolError during duplicate metadata rescue must be recorded as a warning,
    still complete duplicate quarantine, and not fail the batch."""
    from photounbox.exif_writer import ExifToolError

    ts = int(datetime(2024, 6, 16, 12, 0, 0, tzinfo=timezone.utc).timestamp())
    hi_bytes = save_image(tmp_path / "hi.jpg", width=800, height=600, seed=111).read_bytes()
    lo_bytes = save_image(tmp_path / "lo.jpg", width=400, height=300, seed=111).read_bytes()

    app_config.keep_staging_zips = False
    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260905T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_HI.jpg": hi_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_HI.jpg.json": make_takeout_json(
                title="IMG_HI.jpg", taken_ts=ts
            ),
        },
    )
    first = SyncPipeline(app_config).run(local_only=True)
    assert first.total_errors == 0

    zip2 = app_config.staging_dir / "account_b" / "takeout-20260906T000000Z-001.zip"
    write_zip(
        zip2,
        {
            "Takeout/Google Photos/Photos from 2024/IMG_LO.jpg": lo_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_LO.jpg.json": make_takeout_json(
                title="IMG_LO.jpg",
                taken_ts=ts + 30,
                geo=(40.7128, -74.0060, 10.0),
                description="GPS from loser",
            ),
        },
    )

    pipeline = SyncPipeline(app_config)
    with patch.object(
        pipeline.exiftool,
        "rescue_metadata",
        side_effect=ExifToolError("Not a valid HEIC (looks more like a JPEG)"),
    ):
        second = pipeline.run(local_only=True)

    acc_b = second.accounts["account_b"]
    assert acc_b.phash_dupes_quarantined == 1
    assert acc_b.metadata_warnings == 1
    assert acc_b.errors == 0
    assert not zip2.exists()
    with DedupeDB(app_config.db_path) as db:
        assert db.is_batch_completed("account_b", "takeout-20260906T000000Z")
    # SyncPipeline owns its default ExifToolWrapper and shuts down the persistent worker on exit
    assert pipeline.exiftool.is_running is False


def test_keep_staging_zips_retains_local_and_drive_archives_and_skips_completed(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """KEEP_STAGING_ZIPS=true must retain staged zips after zero-error runs, remain
    independent of DELETE_FROM_DRIVE, avoid re-processing completed batches on subsequent
    runs, and allow fast re-runs after resetting /data/sync.db without re-downloading."""
    import shutil

    ts = int(datetime(2024, 8, 10, 15, 0, 0, tzinfo=timezone.utc).timestamp())
    local_bytes = save_image(tmp_path / "keep_local.jpg", seed=121).read_bytes()
    drive_bytes = save_image(tmp_path / "keep_drive.jpg", seed=122).read_bytes()

    app_config.keep_staging_zips = True

    # 1. Local-inbox batch: retained after completion, skipped on repeat run, re-runnable after DB reset
    local_zip = write_zip(
        app_config.staging_dir / "local_acc" / "takeout-20261001T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_LOCAL_KEEP.jpg": local_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_LOCAL_KEEP.jpg.json": make_takeout_json(
                title="IMG_LOCAL_KEEP.jpg", taken_ts=ts
            ),
        },
    )

    first_local = SyncPipeline(app_config).run(local_only=True)
    assert first_local.total_errors == 0
    assert first_local.accounts["local_acc"].new_imported == 1
    assert local_zip.exists()
    # Extracted _work directory is still cleaned up
    assert not (app_config.staging_dir / "_work").exists()

    # Repeat local-only run with same DB skips already-completed staged batch cleanly
    repeat_local = SyncPipeline(app_config).run(local_only=True)
    assert repeat_local.total_errors == 0
    assert repeat_local.accounts == {}
    assert local_zip.exists()

    # Wipe /photos and /data/sync.db -> retained local zip is immediately re-processed without re-copying
    shutil.rmtree(app_config.photos_dir)
    for db_file in app_config.data_dir.glob("sync.db*"):
        db_file.unlink()
    rerun_local = SyncPipeline(app_config).run(local_only=True)
    assert rerun_local.total_errors == 0
    assert rerun_local.accounts["local_acc"].new_imported == 1
    assert local_zip.exists()

    # 2. Drive batch with KEEP_STAGING_ZIPS=true AND DELETE_FROM_DRIVE=true
    with DedupeDB(app_config.db_path) as db:
        db.upsert_account(
            name="account_drive",
            email="drive@example.com",
            drive_folder="Takeout",
            access_token="tok",
            refresh_token="ref",
        )
    drive_src_zip = write_zip(
        tmp_path / "drive_keep.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_DRIVE_KEEP.jpg": drive_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_DRIVE_KEEP.jpg.json": make_takeout_json(
                title="IMG_DRIVE_KEEP.jpg", taken_ts=ts + 60
            ),
        },
    )
    app_config.delete_from_drive = True
    fetcher1 = _FakeDriveFetcher(
        app_config, drive_src_zip, batch_id="takeout-20261002T000000Z"
    )
    drive_run = SyncPipeline(app_config, drive_fetcher=fetcher1).run(account_filter="account_drive")
    assert drive_run.total_errors == 0
    assert drive_run.accounts["account_drive"].new_imported == 1
    assert fetcher1.deleted_batches == [("account_drive", "takeout-20261002T000000Z")]

    staged_drive_zip = (
        app_config.staging_dir
        / "account_drive"
        / "takeout-20261002T000000Z"
        / "takeout-20261002T000000Z-001.zip"
    )
    assert staged_drive_zip.exists()

    # Next run after Drive archive was deleted must NOT re-process the retained staged copy
    class _EmptyDriveFetcher(GoogleDriveFetcher):
        def list_batches(self, account, *, db=None, now_utc=None):
            return []

    after_delete_run = SyncPipeline(
        app_config, drive_fetcher=_EmptyDriveFetcher(app_config)
    ).run(account_filter="account_drive")
    assert after_delete_run.total_errors == 0
    assert after_delete_run.accounts["account_drive"].batches_processed == 0
    assert staged_drive_zip.exists()


def test_drive_download_reuses_staged_zips_and_cli_flag(
    app_config: AppConfig, tmp_path: Path, monkeypatch
) -> None:
    """GoogleDriveFetcher.download_batch must reuse matching-size zips in both
    /staging/<account>/<batch_id>/ and /staging/<account>/ with zero Drive API calls,
    and re-download only when missing or size-mismatched."""
    from photounbox import drive_fetcher as df_mod
    from photounbox.cli import build_parser

    # Verify CLI --keep-staging-zips parser support on run, daemon, and backfill-metadata
    parser = build_parser()
    assert parser.parse_args(["run", "--keep-staging-zips"]).keep_staging_zips is True
    assert parser.parse_args(["daemon", "--keep-staging-zips"]).keep_staging_zips is True
    assert parser.parse_args(["backfill-metadata", "--keep-staging-zips"]).keep_staging_zips is True
    assert parser.parse_args(["run"]).keep_staging_zips is None

    z1_content = b"PK\x03\x04part-one-archive-bytes"
    z2_content = b"PK\x03\x04part-two-archive-bytes-flat"
    batch_id = "takeout-20261005T000000Z"

    # Part 1 staged under /staging/<account>/<batch_id>/, Part 2 staged flat under /staging/<account>/
    p1 = app_config.staging_dir / "alice" / batch_id / f"{batch_id}-001.zip"
    p1.parent.mkdir(parents=True, exist_ok=True)
    p1.write_bytes(z1_content)

    p2 = app_config.staging_dir / "alice" / f"{batch_id}-002.zip"
    p2.write_bytes(z2_content)

    acc = AccountRecord(id=1, name="alice", email="alice@example.com", refresh_token="ref")
    batch = ExportBatch(
        account="alice",
        batch_id=batch_id,
        source="drive",
        remote_account=acc,
        remote_files=[
            RemoteZipFile(
                file_id="id1",
                name=p1.name,
                size=len(z1_content),
                mod_time=None,
                part_num=1,
            ),
            RemoteZipFile(
                file_id="id2",
                name=p2.name,
                size=len(z2_content),
                mod_time=None,
                part_num=2,
            ),
        ],
    )

    service_calls = 0

    def _fail_if_called(_creds):
        nonlocal service_calls
        service_calls += 1
        raise AssertionError("Drive service should not be initialized when all parts are staged")

    fetcher = GoogleDriveFetcher(app_config, service_factory=_fail_if_called)
    monkeypatch.setattr(fetcher, "_build_credentials", lambda _acc, db=None: object())

    reused = fetcher.download_batch(batch)
    assert service_calls == 0
    assert reused == [p1, p2]
    assert batch.local_zips == [p1, p2]

    # Now corrupt/truncate part 1 -> only part 1 should be downloaded while part 2 is still reused
    p1.write_bytes(b"short")
    downloaded_ids: list[str] = []

    class _FakeMediaDownload:
        def __init__(self, fh, request, chunksize):
            self.fh = fh
            self.file_id = request["fileId"]

        def next_chunk(self):
            downloaded_ids.append(self.file_id)
            self.fh.write(z1_content)
            return type("_Status", (), {"progress": lambda self: 1.0})(), True

    class _FakeService:
        def files(self):
            return self

        def get_media(self, fileId):
            return {"fileId": fileId}

    monkeypatch.setattr(df_mod, "MediaIoBaseDownload", _FakeMediaDownload)
    fetcher2 = GoogleDriveFetcher(app_config, service_factory=lambda _creds: _FakeService())
    monkeypatch.setattr(fetcher2, "_build_credentials", lambda _acc, db=None: object())

    refreshed = fetcher2.download_batch(batch)
    assert downloaded_ids == ["id1"]
    assert refreshed == [p1, p2]
    assert p1.read_bytes() == z1_content


def test_force_resync_and_clear_processed_batches_reprocesses_completed_drive_batch(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Clearing processed_batches or passing force_resync=True allows a previously completed
    Drive batch to be reprocessed cleanly without duplicating media."""
    with DedupeDB(app_config.db_path) as db:
        db.upsert_account(
            name="account_a",
            email="a@example.com",
            drive_folder="Takeout",
            access_token="tok",
            refresh_token="ref",
        )
    img_bytes = save_image(tmp_path / "resync.jpg", seed=141).read_bytes()
    src_zip = write_zip(
        tmp_path / "resync.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_RESYNC.jpg": img_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_RESYNC.jpg.json": make_takeout_json(
                title="IMG_RESYNC.jpg", taken_ts=1718454600
            ),
        },
    )

    batch_id = "takeout-20261010T000000Z"
    fetcher1 = _FakeDriveFetcher(app_config, src_zip, batch_id=batch_id)
    first = SyncPipeline(app_config, drive_fetcher=fetcher1).run()
    assert first.accounts["account_a"].new_imported == 1

    # Normal repeat run skips completed batch
    fetcher2 = _FakeDriveFetcher(app_config, src_zip, batch_id=batch_id)
    skipped = SyncPipeline(app_config, drive_fetcher=fetcher2).run()
    assert skipped.accounts["account_a"].batches_processed == 0

    # force_resync=True with batch_filter re-runs the completed batch idempotently
    fetcher3 = _FakeDriveFetcher(app_config, src_zip, batch_id=batch_id)
    forced = SyncPipeline(app_config, drive_fetcher=fetcher3).run(
        force_resync=True, batch_filter=batch_id
    )
    assert forced.accounts["account_a"].batches_processed == 1
    assert forced.accounts["account_a"].exact_dupes_skipped_same_account == 1

    # Deleting from processed_batches lets the next normal sync pick it up again (e.g. to restore a missing file)
    imported_photo = next(app_config.photos_dir.rglob("*.jpg"))
    imported_photo.unlink()
    with DedupeDB(app_config.db_path) as db:
        assert db.clear_processed_batches("account_a", batch_id=batch_id) == 1
    fetcher4 = _FakeDriveFetcher(app_config, src_zip, batch_id=batch_id)
    restored = SyncPipeline(app_config, drive_fetcher=fetcher4).run()
    assert restored.accounts["account_a"].batches_processed == 1
    assert restored.accounts["account_a"].restored_missing == 1
    assert imported_photo.is_file()
