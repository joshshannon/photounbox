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
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="account_a",
            email="a@example.com",
            drive_folder="Takeout",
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
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="account_a",
            email="a@example.com",
            drive_folder="Takeout",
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

    # Seed sharded and legacy cached thumbnails for both records before live trashed purge
    from photounbox.thumb_cache import thumb_cache_root, thumb_shard_dir

    with DedupeDB(app_config.db_path) as db:
        all_rows = [
            db.get_by_id(i) for i in range(1, 10)
        ]
        records_by_name = {
            r.original_filename: r for r in all_rows if r is not None
        }
    own_rec = next(r for name, r in records_by_name.items() if "IMG_SHARED" not in name)
    shared_rec = next(r for name, r in records_by_name.items() if "IMG_SHARED" in name)
    assert own_rec.id is not None and shared_rec.id is not None

    own_shard = thumb_shard_dir(app_config.data_dir, own_rec.id)
    own_shard.mkdir(parents=True, exist_ok=True)
    own_sharded_thumb = own_shard / f"{own_rec.id}_480_1.jpg"
    own_sharded_thumb.write_bytes(b"thumb-own-sharded")
    own_legacy_thumb = thumb_cache_root(app_config.data_dir) / f"{own_rec.id}_480_1.jpg"
    own_legacy_thumb.write_bytes(b"thumb-own-legacy")

    shared_shard = thumb_shard_dir(app_config.data_dir, shared_rec.id)
    shared_shard.mkdir(parents=True, exist_ok=True)
    shared_sharded_thumb = shared_shard / f"{shared_rec.id}_480_1.jpg"
    shared_sharded_thumb.write_bytes(b"thumb-shared-sharded")

    # Live run removes account_a's own photo, keeps account_b's shared photo intact!
    app_config.dry_run = False
    live_summary = SyncPipeline(app_config).run(local_only=True)
    assert live_summary.accounts["account_a"].trashed_skipped == 2
    assert live_summary.accounts["account_a"].trashed_removed == 1
    remaining = list(app_config.photos_dir.rglob("*.jpg"))
    assert len(remaining) == 1
    assert "IMG_SHARED" in remaining[0].name
    assert not own_sharded_thumb.exists()
    assert not own_legacy_thumb.exists()
    assert shared_sharded_thumb.exists()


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
    assert repeat_local.total_batches_processed == 0
    assert repeat_local.total_batches_skipped == 1
    assert repeat_local.accounts["local_acc"].batches_processed == 0
    assert repeat_local.accounts["local_acc"].batches_skipped == 1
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
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="account_drive",
            email="drive@example.com",
            drive_folder="Takeout",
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
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="account_a",
            email="a@example.com",
            drive_folder="Takeout",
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


def test_streaming_download_resumes_via_range_and_downloads_parts_in_parallel(
    app_config: AppConfig, tmp_path: Path, monkeypatch
) -> None:
    """Streaming downloads must download multiple parts concurrently and seamlessly resume
    dropped connections using HTTP Range headers."""
    import threading
    from photounbox import drive_fetcher as df_mod

    payloads = {
        "f1": b"A" * 4096 + b"B" * 4096,
        "f2": b"C" * 8192,
        "f3": b"D" * 8192,
    }
    state_lock = threading.Lock()
    active_downloads = 0
    max_concurrent = 0
    f1_attempts = 0
    range_headers_seen: list[str] = []
    ready_events: list[tuple[str, bool]] = []
    barrier = threading.Barrier(2, timeout=5.0)

    class _FakeResp:
        def __init__(self, status_code: int, chunks: list[bytes], headers: dict[str, str]):
            self.status_code = status_code
            self._chunks = chunks
            self.headers = headers
            self.text = ""

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def iter_content(self, chunk_size: int = 1024):
            for ch in self._chunks:
                yield ch

    class _FakeSession:
        def get(self, url: str, headers: dict[str, str] | None = None, **_kwargs):
            nonlocal active_downloads, max_concurrent, f1_attempts
            file_id = url.split("/files/")[1].split("?")[0]
            hdrs = headers or {}
            if "Range" in hdrs:
                with state_lock:
                    range_headers_seen.append(hdrs["Range"])

            with state_lock:
                active_downloads += 1
                max_concurrent = max(max_concurrent, active_downloads)

            try:
                if file_id in ("f2", "f3"):
                    # Wait briefly so both workers overlap concurrently
                    barrier.wait()

                data = payloads[file_id]
                if file_id == "f1":
                    with state_lock:
                        f1_attempts += 1
                        attempt = f1_attempts
                    if attempt == 1:
                        # Drop stream halfway through on first attempt!
                        return _FakeResp(200, [data[:4096]], {})
                    assert hdrs.get("Range") == "bytes=4096-"
                    return _FakeResp(
                        206,
                        [data[4096:]],
                        {"Content-Range": f"bytes 4096-{len(data) - 1}/{len(data)}"},
                    )

                return _FakeResp(200, [data[:4096], data[4096:]], {})
            finally:
                with state_lock:
                    active_downloads -= 1

        def close(self) -> None:
            pass

    monkeypatch.setattr(df_mod.GoogleDriveFetcher, "_wait_backoff", staticmethod(lambda *a, **k: None))

    acc = AccountRecord(id=1, name="alice", email="alice@example.com", refresh_token="ref")
    batch_id = "takeout-20261101T000000Z"
    batch = ExportBatch(
        account="alice",
        batch_id=batch_id,
        source="drive",
        remote_account=acc,
        remote_files=[
            RemoteZipFile(file_id="f1", name=f"{batch_id}-001.zip", size=len(payloads["f1"]), mod_time=None, part_num=1),
            RemoteZipFile(file_id="f2", name=f"{batch_id}-002.zip", size=len(payloads["f2"]), mod_time=None, part_num=2),
            RemoteZipFile(file_id="f3", name=f"{batch_id}-003.zip", size=len(payloads["f3"]), mod_time=None, part_num=3),
        ],
    )
    app_config.download_workers = 3
    fetcher = GoogleDriveFetcher(app_config, session_factory=lambda _creds: _FakeSession())
    monkeypatch.setattr(fetcher, "_build_credentials", lambda _acc, db=None, force_refresh=False: object())

    paths = fetcher.download_batch(
        batch,
        on_part_ready=lambda rf, p, reused: ready_events.append((rf.name, reused)),
    )

    assert len(paths) == 3
    assert [p.name for p in paths] == [f"{batch_id}-001.zip", f"{batch_id}-002.zip", f"{batch_id}-003.zip"]
    assert paths[0].read_bytes() == payloads["f1"]
    assert paths[1].read_bytes() == payloads["f2"]
    assert paths[2].read_bytes() == payloads["f3"]
    assert max_concurrent >= 2
    assert range_headers_seen == ["bytes=4096-"]
    assert len(ready_events) == 3
    assert all(reused is False for _, reused in ready_events)


def test_pipelined_download_and_extract_overlaps_reused_and_downloaded_parts(
    app_config: AppConfig, tmp_path: Path, monkeypatch
) -> None:
    """In a multi-part Drive batch, already-staged parts start extracting while remaining
    parts are still downloading, cross-part photo+JSON still match, and _work is cleaned up."""
    import threading
    from photounbox import pipeline as pipeline_mod
    from photounbox.extractor import extract_single_zip as real_extract_single_zip
    from photounbox.logging_utils import RunProgressTracker

    ts = int(datetime(2024, 7, 15, 16, 0, 0, tzinfo=timezone.utc).timestamp())
    img1 = save_image(tmp_path / "p1.jpg", width=640, height=480, seed=201).read_bytes()
    img2 = save_image(tmp_path / "p2.jpg", width=640, height=480, seed=202).read_bytes()

    batch_id = "takeout-20261102T000000Z"
    # Part 1 is already staged on disk; Part 2 holds img2; Part 3 holds img2's JSON sidecar
    p1_path = write_zip(
        app_config.staging_dir / "alice" / batch_id / f"{batch_id}-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_P1.jpg": img1,
            "Takeout/Google Photos/Photos from 2024/IMG_P1.jpg.json": make_takeout_json(
                title="IMG_P1.jpg", taken_ts=ts
            ),
        },
    )
    p2_bytes = write_zip(
        tmp_path / "src_p2.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_P2.jpg": img2,
            "Takeout/archive_browser.html": b"<html>part2</html>",
        },
    ).read_bytes()
    p3_bytes = write_zip(
        tmp_path / "src_p3.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_P2.jpg.supplemental-metadata.json": make_takeout_json(
                title="IMG_P2.jpg", taken_ts=ts + 120, geo=(40.7128, -74.006, 10.0)
            ),
            "Takeout/archive_browser.html": b"<html>part3</html>",
        },
    ).read_bytes()

    part1_extracted = threading.Event()
    observed_overlap = False

    def _tracking_extract(zpath: Path, *args, **kwargs):
        res = real_extract_single_zip(zpath, *args, **kwargs)
        if zpath.name == f"{batch_id}-001.zip":
            part1_extracted.set()
        return res

    monkeypatch.setattr(pipeline_mod, "extract_single_zip", _tracking_extract)

    payloads = {"f2": p2_bytes, "f3": p3_bytes}

    class _FakeResp:
        def __init__(self, data: bytes):
            self.status_code = 200
            self.headers: dict[str, str] = {}
            self.text = ""
            self._data = data

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def iter_content(self, chunk_size: int = 1024):
            yield self._data

    class _OverlapSession:
        def get(self, url: str, **_kwargs):
            nonlocal observed_overlap
            file_id = url.split("/files/")[1].split("?")[0]
            if file_id == "f2":
                # Verify part 1 actually extracted while part 2 is still in the downloader!
                if part1_extracted.wait(timeout=5.0):
                    observed_overlap = True
            return _FakeResp(payloads[file_id])

        def close(self) -> None:
            pass

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        acc = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref",
        )

    class _StreamingListFetcher(GoogleDriveFetcher):
        def list_batches(self, account, *, db=None, now_utc=None):
            return [
                ExportBatch(
                    account=account.name,
                    batch_id=batch_id,
                    source="drive",
                    remote_account=account,
                    remote_files=[
                        RemoteZipFile("f1", f"{batch_id}-001.zip", p1_path.stat().st_size, None, 1),
                        RemoteZipFile("f2", f"{batch_id}-002.zip", len(p2_bytes), None, 2),
                        RemoteZipFile("f3", f"{batch_id}-003.zip", len(p3_bytes), None, 3),
                    ],
                )
            ]

    app_config.download_workers = 2
    app_config.extract_workers = 2
    fetcher = _StreamingListFetcher(app_config, session_factory=lambda _creds: _OverlapSession())
    monkeypatch.setattr(fetcher, "_build_credentials", lambda _acc, db=None, force_refresh=False: object())

    tracker = RunProgressTracker()
    summary = SyncPipeline(app_config, drive_fetcher=fetcher, progress=tracker).run()

    assert observed_overlap is True, "Reused part 1 should extract before part 2 finishes downloading"
    assert summary.total_errors == 0
    assert summary.accounts["alice"].new_imported == 2
    assert summary.accounts["alice"].gps_written == 1
    assert summary.accounts["alice"].unmatched_json == 0
    assert not (app_config.staging_dir / "_work").exists()


def test_pre_download_disk_space_check_fails_fast_before_downloading(
    app_config: AppConfig, monkeypatch
) -> None:
    """If staging lacks space for remaining downloads + extraction, fail before any HTTP download."""
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref",
        )

    download_called = False

    def _fail_session(_creds):
        nonlocal download_called
        download_called = True
        raise AssertionError("Download session should never be opened when disk space is insufficient")

    class _LargeBatchFetcher(GoogleDriveFetcher):
        def list_batches(self, account, *, db=None, now_utc=None):
            return [
                ExportBatch(
                    account=account.name,
                    batch_id="takeout-20261103T000000Z",
                    source="drive",
                    remote_account=account,
                    remote_files=[
                        RemoteZipFile("f1", "takeout-20261103T000000Z-001.zip", 50_000_000_000, None, 1),
                    ],
                )
            ]

    fake_usage = type("Usage", (), {"total": 1000, "used": 950, "free": 50})()
    fetcher = _LargeBatchFetcher(app_config, session_factory=_fail_session)
    with patch("photounbox.extractor.shutil.disk_usage", return_value=fake_usage):
        summary = SyncPipeline(app_config, drive_fetcher=fetcher).run()

    assert download_called is False
    assert summary.total_errors == 1
    assert any("Insufficient disk space" in d for d in summary.collect_failure_details())


def test_parallel_extract_batch_zips_and_worker_thread_log_capture(
    tmp_path: Path
) -> None:
    """Parallel zip extraction handles shared member paths safely, and RunFileLogHandler
    captures log lines emitted from worker threads sharing its thread_name_prefix."""
    import logging
    import threading
    from photounbox.extractor import extract_batch_zips
    from photounbox.logging_utils import RunFileLogHandler

    z1 = write_zip(
        tmp_path / "p1.zip",
        {
            "Takeout/archive_browser.html": b"<html>1</html>",
            "Takeout/Google Photos/Photos from 2024/a.jpg": b"aaa",
        },
    )
    z2 = write_zip(
        tmp_path / "p2.zip",
        {
            "Takeout/archive_browser.html": b"<html>2</html>",
            "Takeout/Google Photos/Photos from 2024/b.jpg": b"bbb",
        },
    )
    z3 = write_zip(
        tmp_path / "p3.zip",
        {
            "Takeout/archive_browser.html": b"<html>3</html>",
            "Takeout/Google Photos/Photos from 2024/c.jpg": b"ccc",
        },
    )

    log_path = tmp_path / "run-42.log"
    handler = RunFileLogHandler(
        log_path,
        thread_id=threading.get_ident(),
        thread_name_prefix="sync-run-42-",
    )
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        out = extract_batch_zips(
            [z1, z2, z3],
            tmp_path / "work",
            max_workers=2,
            thread_name_prefix="sync-run-42-ext",
        )
        # Log from an unrelated thread must NOT leak into run-42.log
        unrelated_done = threading.Event()

        def _other_thread() -> None:
            logging.getLogger("photounbox.test").info("UNRELATED_THREAD_MSG")
            unrelated_done.set()

        t = threading.Thread(target=_other_thread, name="unrelated-http-worker")
        t.start()
        t.join(timeout=5.0)
        assert unrelated_done.is_set()
    finally:
        root.removeHandler(handler)
        handler.close()

    assert (out / "Takeout/Google Photos/Photos from 2024/a.jpg").read_bytes() == b"aaa"
    assert (out / "Takeout/Google Photos/Photos from 2024/b.jpg").read_bytes() == b"bbb"
    assert (out / "Takeout/Google Photos/Photos from 2024/c.jpg").read_bytes() == b"ccc"
    assert (out / "Takeout/archive_browser.html").is_file()

    log_text = log_path.read_text(encoding="utf-8")
    assert "Extracting p1.zip" in log_text
    assert "Extracting p2.zip" in log_text
    assert "Extracting p3.zip" in log_text
    assert "UNRELATED_THREAD_MSG" not in log_text


def test_zip_extraction_rejects_symlinks_special_files_and_path_traversal(tmp_path: Path) -> None:
    """Zip extraction must block Unix symlinks, special files, zip-slip, and pre-existing symlink dirs."""
    import stat
    import zipfile
    from photounbox.extractor import ExtractionError, extract_single_zip

    # 1. Unix symlink member
    sym_zip = tmp_path / "symlink.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        info = zipfile.ZipInfo("Takeout/link.jpg")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    out_sym = tmp_path / "out_sym"
    with pytest.raises(ExtractionError, match="symlink"):
        extract_single_zip(sym_zip, out_sym)
    assert not list(out_sym.rglob("*"))

    # 2. Unix FIFO / special-file member
    fifo_zip = tmp_path / "fifo.zip"
    with zipfile.ZipFile(fifo_zip, "w") as zf:
        info = zipfile.ZipInfo("Takeout/pipe")
        info.create_system = 3
        info.external_attr = (stat.S_IFIFO | 0o644) << 16
        zf.writestr(info, b"")
    with pytest.raises(ExtractionError, match="special-file"):
        extract_single_zip(fifo_zip, tmp_path / "out_fifo")

    # 3. Zip-slip, absolute, and drive-letter member names (plus direct null-byte check)
    from photounbox.extractor import _validate_zip_member

    for idx, bad_name in enumerate(("../escape.txt", "/etc/passwd", "C:/windows/evil.txt")):
        bad_zip = tmp_path / f"bad_{idx}.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            info = zipfile.ZipInfo(bad_name)
            zf.writestr(info, b"nope")
        with pytest.raises(ExtractionError, match="Unsafe"):
            extract_single_zip(bad_zip, tmp_path / f"out_bad_{idx}")

    null_info = zipfile.ZipInfo("Takeout/ok.jpg")
    null_info.filename = "Takeout/bad\x00.jpg"
    with pytest.raises(ExtractionError, match="Unsafe"):
        _validate_zip_member(null_info, (tmp_path / "out_null").resolve(), tmp_path / "null.zip")

    # 4. Pre-existing symlink directory inside extract_dir must not be traversed
    outside = tmp_path / "outside"
    outside.mkdir()
    trapped_out = tmp_path / "out_trapped"
    trapped_out.mkdir()
    (trapped_out / "Takeout").symlink_to(outside)
    normal_zip = write_zip(tmp_path / "normal.zip", {"Takeout/photo.jpg": b"data"})
    with pytest.raises(ExtractionError, match="through symlink"):
        extract_single_zip(normal_zip, trapped_out)
    assert not (outside / "photo.jpg").exists()


def test_zip_extraction_blocks_lying_header_and_zip_bomb_ceilings(tmp_path: Path) -> None:
    """Extraction enforces actual per-member file_size, compression ratio above floor, and byte budgets."""
    import struct
    import zipfile
    from photounbox.extractor import ExtractionError, extract_batch_zips, extract_single_zip

    # 1. Crafted zip with lying file_size header (claims 16 bytes, stream expands to 16 KiB)
    # Use deterministic incompressible bytes so compressed stream spans multiple ZipExtFile
    # read buffers and triggers our runtime declared-size guard mid-stream before CRC EOF.
    import hashlib

    real_payload = b"".join(hashlib.sha256(i.to_bytes(4, "big")).digest() for i in range(512))
    raw_zip_path = tmp_path / "lying.zip"
    with zipfile.ZipFile(raw_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Takeout/bomb.txt", real_payload)

    raw_bytes = bytearray(raw_zip_path.read_bytes())
    real_len_le = struct.pack("<I", len(real_payload))
    fake_len_le = struct.pack("<I", 16)
    # Patch uncompressed size in both local file header (offset 22) and central directory (offset +24)
    lh_idx = raw_bytes.index(b"PK\x03\x04")
    assert raw_bytes[lh_idx + 22 : lh_idx + 26] == real_len_le
    raw_bytes[lh_idx + 22 : lh_idx + 26] = fake_len_le
    cd_idx = raw_bytes.index(b"PK\x01\x02")
    assert raw_bytes[cd_idx + 24 : cd_idx + 28] == real_len_le
    raw_bytes[cd_idx + 24 : cd_idx + 28] = fake_len_le
    raw_zip_path.write_bytes(raw_bytes)

    out_lying = tmp_path / "out_lying"
    with pytest.raises(ExtractionError, match="exceeded declared size|Bad CRC-32"):
        extract_single_zip(raw_zip_path, out_lying)
    assert not (out_lying / "Takeout" / "bomb.txt").exists()

    # 2. Small highly-compressible archive extracts cleanly under default 100 MiB floor,
    #    but fails ratio check when floor is lowered below its uncompressed size
    comp_zip = tmp_path / "compressible.zip"
    with zipfile.ZipFile(comp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Takeout/repeat.json", b'{"title":"a"}' * 5000)  # ~65 KB -> <500 bytes compressed
    out_small = tmp_path / "out_small"
    assert extract_single_zip(comp_zip, out_small) == len(b'{"title":"a"}' * 5000)
    assert (out_small / "Takeout" / "repeat.json").is_file()

    with pytest.raises(ExtractionError, match="Suspected zip bomb"):
        extract_single_zip(
            comp_zip,
            tmp_path / "out_ratio_fail",
            ratio_floor_bytes=1024,
            max_compression_ratio=20,
        )
    with pytest.raises(ExtractionError, match="Suspected zip bomb"):
        check_staging_disk_space(
            [comp_zip],
            tmp_path,
            ratio_floor_bytes=1024,
            max_compression_ratio=20,
        )

    # 3. Runtime max_extract_bytes ceiling aborts mid-stream and cleans up partial file
    cap_zip = write_zip(tmp_path / "cap.zip", {"Takeout/big.bin": b"X" * 4096})
    out_cap = tmp_path / "out_cap"
    with pytest.raises(ExtractionError, match="byte limit exceeded"):
        extract_single_zip(cap_zip, out_cap, max_extract_bytes=1024)
    assert not (out_cap / "Takeout" / "big.bin").exists()

    # 4. Shared byte budget across parallel batch extraction workers
    p1 = write_zip(tmp_path / "part1.zip", {"Takeout/a.bin": b"1" * 1000})
    p2 = write_zip(tmp_path / "part2.zip", {"Takeout/b.bin": b"2" * 1000})
    with pytest.raises(ExtractionError, match="byte limit exceeded"):
        extract_batch_zips([p1, p2], tmp_path / "out_batch_cap", max_workers=2, max_extract_bytes=1500)


def _write_tgz(path: Path, entries: dict[str, bytes | str | dict]) -> Path:
    import io
    import json
    import tarfile

    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tf:
        # Include a leading "./" directory entry like Linux GNU tar commonly produces
        root_dir = tarfile.TarInfo("./")
        root_dir.type = tarfile.DIRTYPE
        tf.addfile(root_dir)
        for name, content in entries.items():
            if isinstance(content, dict):
                data = json.dumps(content).encode("utf-8")
            elif isinstance(content, str):
                data = content.encode("utf-8")
            else:
                data = content
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def test_tgz_and_tar_gz_end_to_end_local_and_drive_discovery(
    tmp_path: Path,
    app_config: AppConfig,
) -> None:
    """Multi-part .tgz and .tar.gz archives work across Drive discovery, local staging, and full pipeline."""
    from datetime import datetime, timezone
    from photounbox.dedupe_db import AccountRecord
    from photounbox.drive_fetcher import (
        GoogleDriveFetcher,
        discover_local_inbox_batches,
        is_supported_archive_name,
        parse_takeout_zip_name,
    )

    # 1. Filename recognition and batch/part parsing
    assert is_supported_archive_name("takeout-20260701T030000Z-001.tgz")
    assert is_supported_archive_name("takeout-20260701T030000Z-3-002.TAR.GZ")
    assert not is_supported_archive_name("notes.txt")
    assert parse_takeout_zip_name("takeout-20260701T030000Z-001.tgz") == (
        "takeout-20260701T030000Z",
        1,
    )
    assert parse_takeout_zip_name("takeout-20260701T030000Z-3-002.tar.gz") == (
        "takeout-20260701T030000Z-3",
        2,
    )
    assert parse_takeout_zip_name("manual_export.tar.gz") == ("manual_export", None)

    # 2. Local staging multi-part .tgz batch (part 1 has photo, part 2 has JSON sidecar)
    img_bytes = save_image(tmp_path / "src_tgz.jpg", seed=41).read_bytes()
    ts = int(datetime(2025, 8, 19, 14, 30, 0, tzinfo=timezone.utc).timestamp())
    meta_payload = make_takeout_json(
        title="IMG_TGZ.jpg", taken_ts=ts, description="Tarball photo"
    )

    part1 = _write_tgz(
        app_config.staging_dir / "alice" / "takeout-20260701T030000Z-001.tgz",
        {"Takeout/Google Photos/Photos from 2025/IMG_TGZ.jpg": img_bytes},
    )
    part2 = _write_tgz(
        app_config.staging_dir / "alice" / "takeout-20260701T030000Z-002.tgz",
        {"Takeout/Google Photos/Photos from 2025/IMG_TGZ.jpg.supplemental-metadata.json": meta_payload},
    )
    single_tar_gz = _write_tgz(
        app_config.staging_dir / "bob" / "custom_backup.tar.gz",
        {
            "Takeout/Google Photos/Photos from 2025/IMG_TARGZ.jpg": save_image(
                tmp_path / "src_targz.jpg", seed=42
            ).read_bytes()
        },
    )

    batches = discover_local_inbox_batches(app_config.staging_dir)
    assert [(b.account, b.batch_id, len(b.local_zips)) for b in batches] == [
        ("alice", "takeout-20260701T030000Z", 2),
        ("bob", "custom_backup", 1),
    ]

    summary = SyncPipeline(app_config).run(local_only=True)
    assert summary.total_errors == 0
    assert summary.to_dict()["new_imported"] == 2
    assert summary.accounts["alice"].new_imported == 1
    assert summary.accounts["bob"].new_imported == 1
    assert not part1.exists()
    assert not part2.exists()
    assert not single_tar_gz.exists()

    # Verify timestamp from part 2 JSON was applied to part 1 photo
    imported_files = sorted(p.name for p in (app_config.photos_dir / "2025" / "08").glob("*.jpg"))
    assert any("IMG_TGZ" in name for name in imported_files)

    # 3. Google Drive list_batches and inspect_account_drive_status recognize .tgz & .tar.gz
    fake_entries = [
        {
            "id": "f1",
            "name": "takeout-20260702T030000Z-001.tgz",
            "size": "1048576",
            "modifiedTime": "2026-07-02T03:00:00Z",
            "mimeType": "application/gzip",
        },
        {
            "id": "f2",
            "name": "takeout-20260702T030000Z-002.tar.gz",
            "size": "2097152",
            "modifiedTime": "2026-07-02T03:01:00Z",
            "mimeType": "application/gzip",
        },
        {
            "id": "f3",
            "name": "README.txt",
            "size": "128",
            "modifiedTime": "2026-07-02T03:01:00Z",
            "mimeType": "text/plain",
        },
    ]

    class _FakeDriveService:
        def about(self):
            class _Get:
                def get(self, **_kwargs):
                    return self

                def execute(self):
                    return {"storageQuota": {"limit": "10000000", "usage": "4000000"}}

            return _Get()

    fetcher = GoogleDriveFetcher(app_config, service_factory=lambda _acc, _db=None: _FakeDriveService())
    fetcher._resolve_folder_id = lambda _svc, _path: "folder-123"  # type: ignore[method-assign]
    fetcher._list_folder_entries = lambda _svc, _fid: fake_entries  # type: ignore[method-assign]

    acc = AccountRecord(
        id=1,
        name="alice",
        refresh_token="dummy",
        access_token="fake-access-token",
        token_expiry="2099-01-01T00:00:00Z",
        email="alice@example.com",
        drive_folder="Takeout",
        enabled=True,
        scopes=["https://www.googleapis.com/auth/drive.readonly"],
    )
    now_utc = datetime(2026, 7, 2, 4, 0, 0, tzinfo=timezone.utc)
    drive_batches = fetcher.list_batches(acc, now_utc=now_utc)
    assert len(drive_batches) == 1
    assert drive_batches[0].batch_id == "takeout-20260702T030000Z"
    assert [rf.name for rf in drive_batches[0].remote_files] == [
        "takeout-20260702T030000Z-001.tgz",
        "takeout-20260702T030000Z-002.tar.gz",
    ]

    status = fetcher.inspect_account_drive(acc, now_utc=now_utc)
    assert status["folder"]["zip_count"] == 2
    assert status["folder"]["zip_bytes"] == 1048576 + 2097152
    assert status["summary"]["ready_batches"] == 1


def test_tgz_extraction_rejects_symlinks_hardlinks_traversal_and_bombs(tmp_path: Path) -> None:
    """Tar.gz extraction enforces identical symlink, hardlink, special-file, traversal, corrupt, and bomb guards."""
    import io
    import tarfile
    from photounbox.extractor import ExtractionError, extract_batch_zips, extract_single_zip

    # 1. Symlink member
    sym_tgz = tmp_path / "symlink.tgz"
    with tarfile.open(sym_tgz, "w:gz") as tf:
        info = tarfile.TarInfo("Takeout/link.jpg")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    out_sym = tmp_path / "out_sym"
    with pytest.raises(ExtractionError, match="link member"):
        extract_single_zip(sym_tgz, out_sym)
    assert not list(out_sym.rglob("*"))

    # 2. Hardlink member
    lnk_tgz = tmp_path / "hardlink.tgz"
    with tarfile.open(lnk_tgz, "w:gz") as tf:
        info = tarfile.TarInfo("Takeout/hard.jpg")
        info.type = tarfile.LNKTYPE
        info.linkname = "Takeout/other.jpg"
        tf.addfile(info)
    with pytest.raises(ExtractionError, match="link member"):
        extract_single_zip(lnk_tgz, tmp_path / "out_lnk")

    # 3. FIFO special file
    fifo_tgz = tmp_path / "fifo.tgz"
    with tarfile.open(fifo_tgz, "w:gz") as tf:
        info = tarfile.TarInfo("Takeout/pipe")
        info.type = tarfile.FIFOTYPE
        tf.addfile(info)
    with pytest.raises(ExtractionError, match="special-file"):
        extract_single_zip(fifo_tgz, tmp_path / "out_fifo")

    # 4. Path traversal, absolute path, Windows drive path
    for idx, bad_name in enumerate(("../escape.txt", "/etc/passwd", "C:/windows/evil.txt")):
        bad_tgz = tmp_path / f"bad_{idx}.tgz"
        with tarfile.open(bad_tgz, "w:gz") as tf:
            info = tarfile.TarInfo(bad_name)
            info.size = 4
            tf.addfile(info, io.BytesIO(b"nope"))
        with pytest.raises(ExtractionError, match="Unsafe"):
            extract_single_zip(bad_tgz, tmp_path / f"out_bad_{idx}")

    # 5. Pre-existing symlink directory inside extract_dir
    outside = tmp_path / "outside"
    outside.mkdir()
    trapped_out = tmp_path / "out_trapped"
    trapped_out.mkdir()
    (trapped_out / "Takeout").symlink_to(outside)
    normal_tgz = _write_tgz(tmp_path / "normal.tgz", {"Takeout/photo.jpg": b"data"})
    with pytest.raises(ExtractionError, match="through symlink"):
        extract_single_zip(normal_tgz, trapped_out)
    assert not (outside / "photo.jpg").exists()

    # 6. Corrupt non-gzip file with .tgz extension rejected upfront
    corrupt_tgz = tmp_path / "corrupt.tgz"
    corrupt_tgz.write_bytes(b"not a gzip stream at all")
    with pytest.raises(ExtractionError, match="invalid gzip header"):
        check_staging_disk_space([corrupt_tgz], tmp_path)
    with pytest.raises(ExtractionError, match="invalid gzip header"):
        extract_single_zip(corrupt_tgz, tmp_path / "out_corrupt")

    # 7. Compression ratio bomb & runtime byte budget with partial-file cleanup
    comp_tgz = _write_tgz(tmp_path / "compressible.tgz", {"Takeout/repeat.json": b'{"a":1}' * 10000})
    with pytest.raises(ExtractionError, match="Suspected zip bomb"):
        extract_single_zip(
            comp_tgz,
            tmp_path / "out_ratio_fail",
            ratio_floor_bytes=1024,
            max_compression_ratio=20,
        )

    cap_tgz = _write_tgz(tmp_path / "cap.tgz", {"Takeout/big.bin": b"X" * 4096})
    out_cap = tmp_path / "out_cap"
    with pytest.raises(ExtractionError, match="byte limit exceeded"):
        extract_single_zip(cap_tgz, out_cap, max_extract_bytes=1024)
    assert not (out_cap / "Takeout" / "big.bin").exists()

    p1 = _write_tgz(tmp_path / "p1.tgz", {"Takeout/a.bin": b"1" * 1000})
    p2 = _write_tgz(tmp_path / "p2.tgz", {"Takeout/b.bin": b"2" * 1000})
    with pytest.raises(ExtractionError, match="byte limit exceeded"):
        extract_batch_zips([p1, p2], tmp_path / "out_batch_cap", max_workers=2, max_extract_bytes=1500)
