"""End-to-end multi-account Google Photos Takeout sync pipeline."""

from __future__ import annotations

from concurrent.futures import CancelledError, Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import inspect
import logging
import os
from pathlib import Path
import shutil
import threading
from typing import Any, Optional
from zoneinfo import ZoneInfo

from .config import AppConfig, SyncCancelledError
from .dedupe_db import AccountRecord, DedupeDB, MediaRecord
from .drive_fetcher import (
    DriveAuthError,
    DriveFetchError,
    ExportBatch,
    GoogleDriveFetcher,
    RemoteZipFile,
    discover_local_inbox_batches,
)
from .exif_writer import ExifToolError, ExifToolWrapper
from .extractor import (
    DiscoveredMedia,
    ExtractionError,
    InsufficientDiskSpaceError,
    check_pre_download_disk_space,
    discover_media_files,
    extract_batch_zips,
    extract_single_zip,
    is_phash_eligible_image,
)
from .logging_utils import BatchSummary, RunProgressTracker, RunSummary
from .notifier import NtfyNotifier
from .organizer import (
    apply_ownership,
    atomic_move_file,
    cleanup_empty_dirs,
    resolve_destination_path,
    resolve_paired_video_path,
    resolve_quarantine_path,
)
from .phash_matcher import (
    compute_image_metrics,
    find_best_phash_match,
    hamming_distance,
    incoming_wins_over_existing,
)
from .takeout_matcher import (
    DirectoryJsonIndex,
    TakeoutMetadata,
    find_sidecar_json,
    is_trashed_takeout_path,
    parse_edit_lineage,
    parse_takeout_json,
)

logger = logging.getLogger(__name__)


def compute_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hex digest using streaming reads."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class _LivePairPlacement:
    dest_dir: Path
    stem: str
    resolved_dt_utc: Optional[datetime]


class SyncPipeline:
    """Orchestrates Drive fetch, extraction, metadata merge, dedupe, organization, and cleanup."""

    def __init__(
        self,
        config: AppConfig,
        *,
        drive_fetcher: Optional[GoogleDriveFetcher] = None,
        exiftool: Optional[ExifToolWrapper] = None,
        cancel_event: Optional[threading.Event] = None,
        progress: Optional[RunProgressTracker] = None,
        notifier: Optional[NtfyNotifier] = None,
        trigger: str = "manual",
        run_id: Optional[int] = None,
    ) -> None:
        self.config = config
        self.drive_fetcher = drive_fetcher or GoogleDriveFetcher(config)
        self._owns_exiftool = exiftool is None
        self.exiftool = exiftool or ExifToolWrapper()
        self.cancel_event = cancel_event
        self.progress = progress
        self.notifier = notifier
        self.trigger = trigger
        self.run_id = run_id
        self.tz: ZoneInfo = config.get_zoneinfo()

    def _check_cancelled(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise SyncCancelledError("Sync run cancelled by user.")

    def run(
        self,
        *,
        account_filter: Optional[str] = None,
        local_only: bool = False,
        force_resync: bool = False,
        batch_filter: Optional[str] = None,
    ) -> RunSummary:
        """Run one complete sync pass across all enabled accounts + local staging inbox."""
        summary = RunSummary()
        if self.progress is not None:
            self.progress.bind_run_summary(summary)
            self.progress.set_phase("discovering", detail="Checking configured accounts...")

        if not self.config.dry_run:
            self.config.data_dir.mkdir(parents=True, exist_ok=True)
            self.config.photos_dir.mkdir(parents=True, exist_ok=True)
            self.config.dupes_review_dir.mkdir(parents=True, exist_ok=True)
            self.config.staging_dir.mkdir(parents=True, exist_ok=True)

        # In dry-run mode, never create or mutate /data/sync.db if it doesn't exist;
        # if it does exist, open it read-only in effect (we never call write methods in dry-run).
        db: Optional[DedupeDB] = None
        if not self.config.dry_run or self.config.db_path.exists():
            db = DedupeDB(self.config.db_path)

        # In-run state ensures DRY_RUN accurately tracks intra-run exact & pHash dupes
        # without mutating SQLite or disk.
        seen_hashes_in_run: dict[str, str] = {}  # raw_sha256 -> source_account
        dry_run_phash_records: list[MediaRecord] = []
        reserved_photo_paths: set[Path] = set()
        reserved_quarantine_paths: set[Path] = set()
        processed_drive_keys: set[tuple[str, str]] = set()
        notified_scheduled_start = False
        is_scheduled_trigger = (self.trigger or "").strip().lower() not in {"manual", "cli"}

        try:
            # 1. Process configured Google Drive accounts from SQLite (with per-account failure isolation)
            if not local_only and db is not None:
                accounts = self._load_filtered_accounts(db, account_filter)
                for account in accounts:
                    self._check_cancelled()
                    acc_summary = summary.get_or_create_account(account.name)
                    if self.progress is not None:
                        self.progress.set_phase(
                            "discovering",
                            account=account.name,
                            detail=f"Checking Google Drive exports for {account.name}...",
                        )
                    try:
                        batches = self.drive_fetcher.list_batches(account, db=db)
                    except DriveAuthError as exc:
                        logger.error(
                            "Account %s needs OAuth re-authentication (isolated; continuing others): %s",
                            account.name,
                            exc,
                        )
                        if account.id is not None:
                            db.update_account_status(
                                account.id, status="needs_reauth", last_error=str(exc)
                            )
                        if self.notifier is not None:
                            self.notifier.notify_account_needs_reauth(
                                account_name=account.name,
                                error_message=str(exc),
                            )
                        acc_summary.errors += 1
                        acc_summary.failed_reason = str(exc)
                        acc_summary.log(logger, dry_run=self.config.dry_run)
                        continue
                    except (DriveFetchError, Exception) as exc:
                        logger.error(
                            "Account %s failed while listing Drive exports (isolated; continuing others): %s",
                            account.name,
                            exc,
                        )
                        if account.id is not None:
                            db.update_account_status(
                                account.id, status="error", last_error=str(exc)
                            )
                        acc_summary.errors += 1
                        acc_summary.failed_reason = str(exc)
                        acc_summary.log(logger, dry_run=self.config.dry_run)
                        continue

                    if not batches:
                        logger.info("No ready Drive export batches for account %s", account.name)

                    pending_batches = []
                    for batch in batches:
                        if batch_filter and batch.batch_id != batch_filter:
                            continue
                        processed_drive_keys.add((batch.account, batch.batch_id))
                        if db.is_batch_completed(batch.account, batch.batch_id):
                            if not force_resync:
                                logger.info(
                                    "Skipping already-completed Drive batch (%s, %s)",
                                    batch.account,
                                    batch.batch_id,
                                )
                                acc_summary.batches_skipped += 1
                                continue
                            logger.info(
                                "Force-resyncing already-completed Drive batch (%s, %s)",
                                batch.account,
                                batch.batch_id,
                            )
                        pending_batches.append(batch)

                    if (
                        pending_batches
                        and is_scheduled_trigger
                        and not notified_scheduled_start
                        and self.notifier is not None
                    ):
                        total_bytes = sum(
                            max(0, rf.size)
                            for b in pending_batches
                            for rf in b.remote_files
                        )
                        self.notifier.notify_sync_started(
                            run_id=self.run_id,
                            trigger=self.trigger,
                            dry_run=self.config.dry_run,
                            account=account.name,
                            batch_count=len(pending_batches),
                            total_bytes=total_bytes,
                        )
                        notified_scheduled_start = True

                    for batch_idx, batch in enumerate(pending_batches, 1):
                        self._check_cancelled()
                        batch_summary = self._process_batch(
                            batch,
                            db=db,
                            seen_hashes_in_run=seen_hashes_in_run,
                            dry_run_phash_records=dry_run_phash_records,
                            reserved_photo_paths=reserved_photo_paths,
                            reserved_quarantine_paths=reserved_quarantine_paths,
                            batch_index=batch_idx,
                            total_batches=len(pending_batches),
                        )
                        if self.progress is not None:
                            self.progress.commit_active_batch(acc_summary, batch_summary)
                        else:
                            acc_summary.add_batch(batch_summary)

                    if account.id is not None:
                        sync_now = datetime.now(timezone.utc).isoformat()
                        if acc_summary.errors == 0:
                            db.update_account_status(
                                account.id,
                                status="healthy",
                                last_error=None,
                                last_sync_at=sync_now,
                            )
                        else:
                            db.update_account_status(
                                account.id,
                                status="error",
                                last_error=f"{acc_summary.errors} error(s) during last sync",
                                last_sync_at=sync_now,
                            )

                    acc_summary.log(logger, dry_run=self.config.dry_run)

            # 2. Local-inbox fallback mode: process manually dropped zips in /staging
            if self.progress is not None:
                self.progress.set_phase("discovering", detail="Scanning local staging inbox...")
            local_batches = discover_local_inbox_batches(
                self.config.staging_dir,
                account_filter=account_filter,
                exclude_keys=processed_drive_keys,
            )
            if batch_filter:
                local_batches = [b for b in local_batches if b.batch_id == batch_filter]
            local_accounts_touched: set[str] = set()
            if self.config.keep_staging_zips and db is not None and not force_resync:
                pending_local_batches: list[ExportBatch] = []
                for batch in local_batches:
                    if db.is_batch_completed(batch.account, batch.batch_id):
                        logger.info(
                            "Skipping already-completed staged batch (%s, %s) (KEEP_STAGING_ZIPS=true)",
                            batch.account,
                            batch.batch_id,
                        )
                        acc_summary = summary.get_or_create_account(batch.account)
                        acc_summary.batches_skipped += 1
                        local_accounts_touched.add(batch.account)
                        continue
                    pending_local_batches.append(batch)
                local_batches = pending_local_batches
            if (
                local_batches
                and is_scheduled_trigger
                and not notified_scheduled_start
                and self.notifier is not None
            ):
                total_local_bytes = sum(
                    p.stat().st_size
                    for b in local_batches
                    for p in b.local_zips
                    if p.exists()
                )
                local_accounts = sorted({b.account for b in local_batches})
                account_label = (
                    local_accounts[0]
                    if len(local_accounts) == 1
                    else ", ".join(local_accounts)
                )
                self.notifier.notify_sync_started(
                    run_id=self.run_id,
                    trigger=self.trigger,
                    dry_run=self.config.dry_run,
                    account=account_label,
                    batch_count=len(local_batches),
                    total_bytes=total_local_bytes,
                )
                notified_scheduled_start = True

            for batch_idx, batch in enumerate(local_batches, 1):
                self._check_cancelled()
                acc_summary = summary.get_or_create_account(batch.account)
                local_accounts_touched.add(batch.account)
                batch_summary = self._process_batch(
                    batch,
                    db=db,
                    seen_hashes_in_run=seen_hashes_in_run,
                    dry_run_phash_records=dry_run_phash_records,
                    reserved_photo_paths=reserved_photo_paths,
                    reserved_quarantine_paths=reserved_quarantine_paths,
                    batch_index=batch_idx,
                    total_batches=len(local_batches),
                )
                if self.progress is not None:
                    self.progress.commit_active_batch(acc_summary, batch_summary)
                else:
                    acc_summary.add_batch(batch_summary)

            for acc_name in sorted(local_accounts_touched):
                summary.accounts[acc_name].log(logger, dry_run=self.config.dry_run)

        finally:
            if self._owns_exiftool:
                self.exiftool.close()
            if db is not None:
                db.close()
                if not self.config.dry_run:
                    apply_ownership(self.config.db_path, self.config.puid, self.config.pgid)

        summary.log(logger, dry_run=self.config.dry_run)
        return summary

    def _load_filtered_accounts(
        self, db: DedupeDB, account_filter: Optional[str]
    ) -> list[AccountRecord]:
        accounts = db.list_accounts()
        selected: list[AccountRecord] = []
        for acc in accounts:
            if account_filter and acc.name != account_filter:
                continue
            if not acc.enabled:
                logger.info("Skipping disabled account %s", acc.name)
                continue
            selected.append(acc)
        return selected

    def _supports_pipelined_download(self) -> bool:
        """Return True if the configured drive_fetcher.download_batch accepts `on_part_ready`."""
        try:
            sig = inspect.signature(self.drive_fetcher.download_batch)
        except (TypeError, ValueError):
            return False
        return "on_part_ready" in sig.parameters

    def _download_and_extract_batch(
        self,
        batch: ExportBatch,
        *,
        work_dir: Path,
        db: Optional[DedupeDB],
    ) -> bool:
        """Download (if from Drive) and extract all parts of a single batch into `work_dir`.

        For Drive batches using the native fetcher, downloads run concurrently while each
        already-staged or newly finished archive part is immediately extracted in parallel.
        Returns False if the batch has no zip archives to process.
        """
        run_tag = f"sync-run-{self.run_id}" if self.run_id is not None else "sync"
        dl_prefix = f"{run_tag}-dl"
        ext_prefix = f"{run_tag}-ext"

        if not batch.is_from_drive:
            if not batch.local_zips:
                logger.warning("Batch (%s, %s) has no zip files", batch.account, batch.batch_id)
                return False
            if work_dir.exists():
                shutil.rmtree(work_dir)
            extract_batch_zips(
                batch.local_zips,
                work_dir,
                disk_space_multiplier=self.config.disk_space_multiplier,
                max_workers=self.config.extract_workers,
                cancel_event=self.cancel_event,
                progress=self.progress,
                thread_name_prefix=ext_prefix,
            )
            return True

        # Fallback for custom Drive fetcher subclasses/fakes without `on_part_ready`
        if not self._supports_pipelined_download():
            try:
                self.drive_fetcher.download_batch(
                    batch,
                    db=db,
                    cancel_event=self.cancel_event,
                    progress=self.progress,
                )
            except TypeError:
                try:
                    self.drive_fetcher.download_batch(
                        batch,
                        db=db,
                        cancel_event=self.cancel_event,
                    )
                except TypeError:
                    self.drive_fetcher.download_batch(batch, db=db)

            if not batch.local_zips:
                logger.warning("Batch (%s, %s) has no zip files", batch.account, batch.batch_id)
                return False
            if work_dir.exists():
                shutil.rmtree(work_dir)
            extract_batch_zips(
                batch.local_zips,
                work_dir,
                disk_space_multiplier=self.config.disk_space_multiplier,
                max_workers=self.config.extract_workers,
                cancel_event=self.cancel_event,
                progress=self.progress,
                thread_name_prefix=ext_prefix,
            )
            return True

        if not batch.remote_files:
            logger.warning("Batch (%s, %s) has no zip files", batch.account, batch.batch_id)
            return False

        # Upfront disk space check before downloading any bytes from Drive
        dest_dir = self.config.staging_dir / batch.account / batch.batch_id
        total_compressed = 0
        remaining_download = 0
        has_pending_downloads = False
        for rf in batch.remote_files:
            size = max(0, rf.size)
            total_compressed += size
            reused = self.drive_fetcher.find_reused_staged_zip(batch, rf)
            if reused is None:
                has_pending_downloads = True
                tmp_path = dest_dir / f".{rf.name}.part"
                already_partial = 0
                if tmp_path.is_file():
                    p_size = tmp_path.stat().st_size
                    if rf.size < 0 or p_size <= rf.size:
                        already_partial = p_size
                remaining_download += max(0, size - already_partial)

        if total_compressed > 0:
            check_pre_download_disk_space(
                self.config.staging_dir,
                total_compressed_bytes=total_compressed,
                remaining_download_bytes=remaining_download,
                multiplier=self.config.disk_space_multiplier,
            )

        if work_dir.exists():
            shutil.rmtree(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)

        if self.progress is not None:
            self.progress.begin_pipeline_transfer(
                parts=[(rf.name, max(0, rf.size)) for rf in batch.remote_files],
                has_downloads=has_pending_downloads,
                has_extraction=True,
                detail=(
                    f"Downloading & extracting {len(batch.remote_files)} archive part(s)..."
                    if has_pending_downloads
                    else f"Extracting {len(batch.remote_files)} staged archive part(s)..."
                ),
            )

        extract_workers = max(1, min(int(self.config.extract_workers), len(batch.remote_files)))
        pipeline_abort = threading.Event()
        path_locks = [threading.Lock() for _ in range(256)]
        extract_futures: list[Future[int]] = []
        futures_lock = threading.Lock()
        first_extract_error: list[BaseException] = []

        def _extract_worker(zpath: Path) -> int:
            try:
                return extract_single_zip(
                    zpath,
                    work_dir,
                    check_part_disk_space=True,
                    path_locks=path_locks,
                    cancel_event=self.cancel_event,
                    abort_event=pipeline_abort,
                    progress=self.progress,
                )
            except BaseException as exc:
                pipeline_abort.set()
                with futures_lock:
                    if not first_extract_error or isinstance(exc, SyncCancelledError):
                        first_extract_error.append(exc)
                raise

        download_error: Optional[BaseException] = None
        with ThreadPoolExecutor(
            max_workers=extract_workers, thread_name_prefix=ext_prefix
        ) as extract_pool:

            def _on_part_ready(_rf: RemoteZipFile, local_path: Path, _reused: bool) -> None:
                if pipeline_abort.is_set() or (
                    self.cancel_event is not None and self.cancel_event.is_set()
                ):
                    return
                with futures_lock:
                    if not pipeline_abort.is_set():
                        extract_futures.append(extract_pool.submit(_extract_worker, local_path))

            try:
                self.drive_fetcher.download_batch(
                    batch,
                    db=db,
                    cancel_event=self.cancel_event,
                    abort_event=pipeline_abort,
                    progress=self.progress,
                    on_part_ready=_on_part_ready,
                    max_workers=self.config.download_workers,
                    thread_name_prefix=dl_prefix,
                )
            except BaseException as exc:
                download_error = exc
                pipeline_abort.set()
                with futures_lock:
                    for fut in extract_futures:
                        fut.cancel()

            # Wait for all submitted extraction tasks to finish or unwind cleanly
            for fut in as_completed(list(extract_futures)):
                try:
                    fut.result()
                except CancelledError:
                    continue
                except BaseException as exc:
                    pipeline_abort.set()
                    with futures_lock:
                        if not first_extract_error or isinstance(exc, SyncCancelledError):
                            first_extract_error.append(exc)

        if self.cancel_event is not None and self.cancel_event.is_set():
            raise SyncCancelledError("Sync run cancelled by user.")
        if first_extract_error:
            # Prefer the root extraction error if extraction aborted downloads
            if download_error is not None and "Aborted download due to pipeline failure" in str(
                download_error
            ):
                raise first_extract_error[0]
            if download_error is None:
                raise first_extract_error[0]
        if download_error is not None:
            raise download_error

        if not batch.local_zips:
            logger.warning("Batch (%s, %s) has no zip files", batch.account, batch.batch_id)
            return False

        if self.progress is not None:
            self.progress.complete_stage("extracting")
        return True

    def _process_batch(
        self,
        batch: ExportBatch,
        *,
        db: Optional[DedupeDB],
        seen_hashes_in_run: dict[str, str],
        dry_run_phash_records: list[MediaRecord],
        reserved_photo_paths: set[Path],
        reserved_quarantine_paths: set[Path],
        batch_index: int = 1,
        total_batches: int = 1,
    ) -> BatchSummary:
        batch_summary = BatchSummary(account=batch.account, batch_id=batch.batch_id)
        if self.progress is not None:
            self.progress.set_active_batch(
                batch_summary,
                account=batch.account,
                batch_id=batch.batch_id,
                batch_index=batch_index,
                total_batches=total_batches,
            )
        work_dir = (
            self.config.staging_dir
            / "_work"
            / f"{batch.account}__{batch.batch_id}"
        )

        fatal_error = False
        try:
            has_archives = self._download_and_extract_batch(batch, work_dir=work_dir, db=db)
            if not has_archives:
                return batch_summary

            discovered = discover_media_files(work_dir)
            batch_summary.total_files = len(discovered)
            if self.progress is not None:
                self.progress.set_phase(
                    "processing",
                    account=batch.account,
                    batch_id=batch.batch_id,
                    batch_index=batch_index,
                    total_batches=total_batches,
                    current_item=discovered[0].path.name if discovered else None,
                    items_done=0,
                    items_total=len(discovered),
                    percent=0.0 if discovered else 100.0,
                )

            # Build per-directory JSON index and Live Photo companion extension map
            dir_indexes: dict[Path, DirectoryJsonIndex] = {}
            pair_extensions: dict[str, list[str]] = {}
            for item in discovered:
                if item.live_photo_pair_key:
                    pair_extensions.setdefault(item.live_photo_pair_key, []).append(
                        item.path.suffix
                    )

            live_placements: dict[str, _LivePairPlacement] = {}

            for file_idx, item in enumerate(discovered, 1):
                self._check_cancelled()
                try:
                    self._process_single_media(
                        item,
                        work_dir=work_dir,
                        batch=batch,
                        batch_summary=batch_summary,
                        db=db,
                        dir_indexes=dir_indexes,
                        pair_extensions=pair_extensions,
                        live_placements=live_placements,
                        seen_hashes_in_run=seen_hashes_in_run,
                        dry_run_phash_records=dry_run_phash_records,
                        reserved_photo_paths=reserved_photo_paths,
                        reserved_quarantine_paths=reserved_quarantine_paths,
                    )
                except SyncCancelledError:
                    raise
                except Exception as exc:
                    logger.error(
                        "Error processing %s in (%s, %s): %s",
                        item.path.name,
                        batch.account,
                        batch.batch_id,
                        exc,
                    )
                    batch_summary.errors += 1
                finally:
                    if self.progress is not None:
                        self.progress.update_processing(
                            current_item=item.path.name,
                            items_done=file_idx,
                            items_total=len(discovered),
                        )

        except SyncCancelledError:
            logger.warning("Batch (%s, %s) cancelled by user; retaining staging/Drive files", batch.account, batch.batch_id)
            raise
        except (DriveFetchError, InsufficientDiskSpaceError, ExtractionError) as exc:
            logger.error("Batch (%s, %s) failed: %s", batch.account, batch.batch_id, exc)
            batch_summary.errors += 1
            batch_summary.failure_reason = str(exc)
            fatal_error = True
        except Exception as exc:
            logger.exception("Unexpected error in batch (%s, %s): %s", batch.account, batch.batch_id, exc)
            batch_summary.errors += 1
            batch_summary.failure_reason = str(exc)
            fatal_error = True
        finally:
            if work_dir.exists():
                shutil.rmtree(work_dir, ignore_errors=True)
            work_root = self.config.staging_dir / "_work"
            if work_root.exists():
                try:
                    work_root.rmdir()
                except OSError:
                    pass

        batch_summary.log(logger, dry_run=self.config.dry_run)

        # Safe cleanup ONLY when batch succeeded with zero errors and NOT dry-run
        if not fatal_error and batch_summary.errors == 0:
            if not self.config.dry_run:
                if self.progress is not None:
                    self.progress.set_phase(
                        "cleaning_up",
                        account=batch.account,
                        batch_id=batch.batch_id,
                        batch_index=batch_index,
                        total_batches=total_batches,
                        detail=f"Finalizing batch {batch.batch_id}...",
                    )
                if db is not None:
                    db.record_batch(
                        batch.account,
                        batch.batch_id,
                        "completed",
                        batch_summary.to_dict(),
                    )
                self._cleanup_completed_batch(batch, db=db)
        else:
            if not self.config.dry_run and db is not None:
                db.record_batch(
                    batch.account,
                    batch.batch_id,
                    "failed",
                    batch_summary.to_dict(),
                )
            logger.warning(
                "Retaining staging/Drive files for (%s, %s) due to %d error(s)",
                batch.account,
                batch.batch_id,
                batch_summary.errors,
            )

        return batch_summary

    def _process_single_media(
        self,
        item: DiscoveredMedia,
        *,
        work_dir: Path,
        batch: ExportBatch,
        batch_summary: BatchSummary,
        db: Optional[DedupeDB],
        dir_indexes: dict[Path, DirectoryJsonIndex],
        pair_extensions: dict[str, list[str]],
        live_placements: dict[str, _LivePairPlacement],
        seen_hashes_in_run: dict[str, str],
        dry_run_phash_records: list[MediaRecord],
        reserved_photo_paths: set[Path],
        reserved_quarantine_paths: set[Path],
    ) -> None:
        media_path = item.path

        # Skip Google Photos Trash/Bin folder items before importing
        if self.config.skip_trashed and is_trashed_takeout_path(media_path, work_dir):
            self._handle_trashed_media(
                media_path,
                reason="Trash/Bin folder",
                batch=batch,
                batch_summary=batch_summary,
                db=db,
            )
            return

        # Match Google Takeout JSON sidecar early so `"trashed": true` items are skipped cleanly
        parent_dir = media_path.parent
        if parent_dir not in dir_indexes:
            dir_indexes[parent_dir] = DirectoryJsonIndex(parent_dir)
        json_path = find_sidecar_json(media_path, dir_index=dir_indexes[parent_dir])
        if json_path is not None:
            takeout_meta = parse_takeout_json(json_path)
            if self.config.skip_trashed and takeout_meta.trashed:
                self._handle_trashed_media(
                    media_path,
                    reason="JSON trashed=true",
                    batch=batch,
                    batch_summary=batch_summary,
                    db=db,
                )
                return
        else:
            takeout_meta = TakeoutMetadata(json_path=None)

        # Stage 1: Compute raw_sha256 BEFORE exiftool touches the file
        raw_sha256 = compute_sha256(media_path)

        existing_exact = db.get_by_raw_sha256(raw_sha256) if db is not None else None
        if existing_exact is not None:
            existing_path = Path(existing_exact.dest_path) if existing_exact.dest_path else None
            if (
                existing_exact.status in ("active", "quarantined")
                and (existing_path is None or not existing_path.is_file())
            ):
                if raw_sha256 in seen_hashes_in_run:
                    if existing_exact.source_account == batch.account:
                        batch_summary.exact_dupes_skipped_same_account += 1
                    else:
                        batch_summary.exact_dupes_skipped_cross_account += 1
                    return
                seen_hashes_in_run[raw_sha256] = batch.account
                self._restore_missing_media(
                    item,
                    existing=existing_exact,
                    takeout_meta=takeout_meta,
                    batch=batch,
                    batch_summary=batch_summary,
                    db=db,
                    live_placements=live_placements,
                )
                return

            if existing_exact.source_account == batch.account:
                batch_summary.exact_dupes_skipped_same_account += 1
            else:
                batch_summary.exact_dupes_skipped_cross_account += 1

            # If a Live Photo still was already imported earlier, let its companion video still find it
            if (
                item.live_photo_pair_key
                and item.media_type == "image"
                and existing_exact.status == "active"
                and existing_path is not None
            ):
                existing_dt = (
                    datetime.fromtimestamp(existing_exact.capture_epoch, tz=timezone.utc)
                    if existing_exact.capture_epoch is not None
                    else None
                )
                live_placements[item.live_photo_pair_key] = _LivePairPlacement(
                    dest_dir=existing_path.parent,
                    stem=existing_path.stem,
                    resolved_dt_utc=existing_dt,
                )
            logger.debug(
                "Skipping exact duplicate %s (raw_sha256=%s, status=%s, original account=%s)",
                media_path.name,
                raw_sha256[:12],
                existing_exact.status,
                existing_exact.source_account,
            )
            return

        if raw_sha256 in seen_hashes_in_run:
            prior_account = seen_hashes_in_run[raw_sha256]
            if prior_account == batch.account:
                batch_summary.exact_dupes_skipped_same_account += 1
            else:
                batch_summary.exact_dupes_skipped_cross_account += 1
            return

        # Track in-run hash (prevents intra-batch / dry-run double imports)
        seen_hashes_in_run[raw_sha256] = batch.account

        lineage = parse_edit_lineage(media_path.name)
        is_edited = lineage.is_edited
        base_stem = lineage.base_stem
        edit_rank = lineage.edit_rank

        if json_path is None:
            batch_summary.unmatched_json += 1
            logger.warning(
                "No JSON sidecar matched for %s (account=%s, batch=%s); falling back to embedded EXIF",
                media_path.name,
                batch.account,
                batch.batch_id,
            )

        # Read existing embedded metadata BEFORE writing
        existing_embedded = self.exiftool.read_metadata(media_path, self.tz)

        # If this is a Live Photo companion video with no own timestamp, inherit paired still's timestamp
        taken_epoch = takeout_meta.taken_timestamp
        if (
            taken_epoch is None
            and existing_embedded.capture_dt_utc is None
            and item.live_photo_pair_key
            and item.media_type == "video"
            and item.live_photo_pair_key in live_placements
        ):
            paired_dt = live_placements[item.live_photo_pair_key].resolved_dt_utc
            if paired_dt is not None:
                taken_epoch = int(paired_dt.timestamp())

        # Merge metadata into extracted working copy via exiftool
        fav_to_write = bool(self.config.write_favorites_metadata and takeout_meta.favorited)
        people_to_write = (
            takeout_meta.people if self.config.write_people_metadata else ()
        )
        try:
            write_res = self.exiftool.apply_metadata(
                media_path,
                taken_epoch_utc=taken_epoch,
                gps=takeout_meta.gps,
                description=takeout_meta.description,
                existing=existing_embedded,
                tz=self.tz,
                favorited=fav_to_write,
                people=people_to_write,
            )
        except ExifToolError as exc:
            # Non-fatal per-file exiftool quirk (e.g. misnamed file type, read-only container,
            # or truncated video): log warning, fall back to filesystem mtime, and still import
            # without failing the batch or retaining staging/Drive archives.
            logger.warning("ExifTool write warning for %s: %s", media_path.name, exc)
            batch_summary.metadata_warnings += 1
            resolved_dt = (
                datetime.fromtimestamp(taken_epoch, tz=timezone.utc)
                if taken_epoch is not None
                else existing_embedded.capture_dt_utc
            )
            if resolved_dt is not None:
                os.utime(media_path, (resolved_dt.timestamp(), resolved_dt.timestamp()))
            from .exif_writer import MetadataWriteResult

            write_res = MetadataWriteResult(
                metadata_written=False,
                gps_written=False,
                description_written=False,
                resolved_dt_utc=resolved_dt,
                has_gps=existing_embedded.has_gps,
                has_description=existing_embedded.has_description,
            )

        if write_res.metadata_written:
            batch_summary.metadata_merged += 1
        if write_res.gps_written:
            batch_summary.gps_written += 1

        resolved_dt_utc = write_res.resolved_dt_utc
        capture_epoch = int(resolved_dt_utc.timestamp()) if resolved_dt_utc is not None else None
        capture_date_iso = resolved_dt_utc.isoformat() if resolved_dt_utc is not None else None
        dt_local = resolved_dt_utc.astimezone(self.tz) if resolved_dt_utc is not None else None

        final_sha256 = compute_sha256(media_path)
        file_size = media_path.stat().st_size

        # Compute perceptual hash + dimensions for eligible still images
        phash_hex: Optional[str] = None
        width = existing_embedded.width
        height = existing_embedded.height
        if is_phash_eligible_image(media_path):
            metrics = compute_image_metrics(media_path)
            if metrics is not None:
                phash_hex = metrics.phash
                width = metrics.width
                height = metrics.height

        prefer_edits = self.config.edit_policy != "keep_both"
        window_sec = self.config.phash_window_hours * 3600

        # Stage 2A: Same-account Google Photos edit / Pixel Portrait lineage matching
        # Catches cropped, rotated, re-encoded, and cross-extension (.HEIC -> .jpg) edits
        # even when pHash distance exceeds threshold or resolution drops.
        if (
            prefer_edits
            and is_phash_eligible_image(media_path)
            and base_stem
        ):
            lineage_candidates: list[MediaRecord] = []
            if db is not None:
                lineage_candidates.extend(
                    db.find_lineage_candidates(
                        source_account=batch.account,
                        base_stem=base_stem,
                        capture_epoch=capture_epoch,
                        window_seconds=window_sec,
                    )
                )
            if self.config.dry_run:
                lineage_candidates.extend(
                    r
                    for r in dry_run_phash_records
                    if r.status == "active"
                    and r.source_account == batch.account
                    and r.base_stem == base_stem
                    and (
                        capture_epoch is None
                        or r.capture_epoch is None
                        or abs(r.capture_epoch - capture_epoch) <= window_sec
                    )
                )

            best_lineage: Optional[tuple[MediaRecord, Optional[int]]] = None
            for cand in lineage_candidates:
                if cand.edit_rank == edit_rank:
                    continue
                cand_dist: Optional[int] = None
                if phash_hex and cand.phash:
                    try:
                        cand_dist = hamming_distance(phash_hex, cand.phash)
                    except ValueError:
                        cand_dist = None
                # When timestamps are missing on either side, require pHash confirmation
                if capture_epoch is None or cand.capture_epoch is None:
                    if cand_dist is None or cand_dist > self.config.phash_threshold:
                        continue
                if best_lineage is None:
                    best_lineage = (cand, cand_dist)
                else:
                    prev_cand, _ = best_lineage
                    cand_tdiff = (
                        abs(cand.capture_epoch - capture_epoch)
                        if capture_epoch is not None and cand.capture_epoch is not None
                        else window_sec + 1
                    )
                    prev_tdiff = (
                        abs(prev_cand.capture_epoch - capture_epoch)
                        if capture_epoch is not None and prev_cand.capture_epoch is not None
                        else window_sec + 1
                    )
                    if (-cand.edit_rank, cand_tdiff, -cand.resolution, -cand.file_size) < (
                        -prev_cand.edit_rank,
                        prev_tdiff,
                        -prev_cand.resolution,
                        -prev_cand.file_size,
                    ):
                        best_lineage = (cand, cand_dist)

            if best_lineage is not None:
                existing_rec, dist = best_lineage
                incoming_wins = edit_rank > existing_rec.edit_rank
                self._resolve_duplicate_match(
                    incoming_wins=incoming_wins,
                    existing_rec=existing_rec,
                    dist=dist,
                    match_reason="google_edit",
                    supersede_loser=(self.config.edit_policy == "prefer_skip"),
                    item=item,
                    media_path=media_path,
                    batch=batch,
                    batch_summary=batch_summary,
                    db=db,
                    raw_sha256=raw_sha256,
                    final_sha256=final_sha256,
                    phash_hex=phash_hex,
                    width=width,
                    height=height,
                    file_size=file_size,
                    is_edited=is_edited,
                    base_stem=base_stem,
                    edit_rank=edit_rank,
                    write_res=write_res,
                    capture_date_iso=capture_date_iso,
                    capture_epoch=capture_epoch,
                    dt_local=dt_local,
                    resolved_dt_utc=resolved_dt_utc,
                    pair_extensions=pair_extensions,
                    live_placements=live_placements,
                    dry_run_phash_records=dry_run_phash_records,
                    reserved_photo_paths=reserved_photo_paths,
                    reserved_quarantine_paths=reserved_quarantine_paths,
                )
                return

        # Stage 2B: Perceptual image deduplication (still images only, date-windowed)
        if (
            self.config.enable_phash_dedupe
            and is_phash_eligible_image(media_path)
            and (prefer_edits or not is_edited)
            and phash_hex is not None
            and capture_epoch is not None
        ):
            candidates: list[MediaRecord] = []
            if db is not None:
                candidates.extend(
                    db.find_phash_candidates(
                        capture_epoch, window_sec, include_edited=prefer_edits
                    )
                )
            if self.config.dry_run:
                candidates.extend(
                    r
                    for r in dry_run_phash_records
                    if r.status == "active"
                    and (prefer_edits or not r.is_edited)
                    and r.phash is not None
                    and r.capture_epoch is not None
                    and abs(r.capture_epoch - capture_epoch) <= window_sec
                )

            match = find_best_phash_match(
                phash_hex,
                candidates,
                threshold=self.config.phash_threshold,
            )
            if match is not None:
                existing_rec, dist = match
                inc_w = width or 0
                inc_h = height or 0
                is_same_account_edit_pair = (
                    prefer_edits
                    and batch.account == existing_rec.source_account
                    and edit_rank != existing_rec.edit_rank
                )
                incoming_wins = incoming_wins_over_existing(
                    incoming_width=inc_w,
                    incoming_height=inc_h,
                    incoming_file_size=file_size,
                    existing=existing_rec,
                    incoming_edit_rank=edit_rank,
                    prefer_same_account_edit=prefer_edits,
                    incoming_account=batch.account,
                )
                self._resolve_duplicate_match(
                    incoming_wins=incoming_wins,
                    existing_rec=existing_rec,
                    dist=dist,
                    match_reason="google_edit" if is_same_account_edit_pair else "phash",
                    supersede_loser=(
                        is_same_account_edit_pair and self.config.edit_policy == "prefer_skip"
                    ),
                    item=item,
                    media_path=media_path,
                    batch=batch,
                    batch_summary=batch_summary,
                    db=db,
                    raw_sha256=raw_sha256,
                    final_sha256=final_sha256,
                    phash_hex=phash_hex,
                    width=width,
                    height=height,
                    file_size=file_size,
                    is_edited=is_edited,
                    base_stem=base_stem,
                    edit_rank=edit_rank,
                    write_res=write_res,
                    capture_date_iso=capture_date_iso,
                    capture_epoch=capture_epoch,
                    dt_local=dt_local,
                    resolved_dt_utc=resolved_dt_utc,
                    pair_extensions=pair_extensions,
                    live_placements=live_placements,
                    dry_run_phash_records=dry_run_phash_records,
                    reserved_photo_paths=reserved_photo_paths,
                    reserved_quarantine_paths=reserved_quarantine_paths,
                )
                return

        # Place unique media into /photos/YYYY/MM/ (keeping Live Photo pairs aligned)
        if (
            item.live_photo_pair_key
            and item.media_type == "video"
            and item.live_photo_pair_key in live_placements
        ):
            placement = live_placements[item.live_photo_pair_key]
            # Claim the slot pre-reserved by the paired still image
            reserved_photo_paths.discard(
                placement.dest_dir / f"{placement.stem}{media_path.suffix}"
            )
            dest_path = resolve_paired_video_path(
                placement.dest_dir,
                placement.stem,
                media_path.suffix,
                reserved_paths=reserved_photo_paths,
            )
        else:
            companion_exts = (
                pair_extensions.get(item.live_photo_pair_key)
                if item.live_photo_pair_key and item.media_type == "image"
                else None
            )
            dest_path = resolve_destination_path(
                self.config.photos_dir,
                dt_local,
                media_path.name,
                rename_pattern=self.config.rename_pattern,
                is_edited=is_edited,
                reserved_paths=reserved_photo_paths,
                companion_exts=companion_exts,
                account=batch.account,
            )
            if item.live_photo_pair_key and item.media_type == "image":
                live_placements[item.live_photo_pair_key] = _LivePairPlacement(
                    dest_dir=dest_path.parent,
                    stem=dest_path.stem,
                    resolved_dt_utc=resolved_dt_utc,
                )

        new_record = MediaRecord(
            raw_sha256=raw_sha256,
            final_sha256=final_sha256,
            phash=phash_hex,
            width=width,
            height=height,
            file_size=file_size,
            is_edited=is_edited,
            has_gps=write_res.has_gps,
            has_description=write_res.has_description,
            original_filename=media_path.name,
            dest_path=str(dest_path),
            capture_date=capture_date_iso,
            capture_epoch=capture_epoch,
            source_account=batch.account,
            export_batch_id=batch.batch_id,
            processed_at=datetime.now(timezone.utc).isoformat(),
            status="active",
            base_stem=base_stem,
            edit_rank=edit_rank,
        )

        if self.config.dry_run:
            logger.info("[DRY-RUN] Would import %s -> %s", media_path.name, dest_path)
            if is_phash_eligible_image(media_path) and (prefer_edits or not is_edited):
                dry_run_phash_records.append(new_record)
        else:
            atomic_move_file(
                media_path,
                dest_path,
                root_dir=self.config.photos_dir,
                puid=self.config.puid,
                pgid=self.config.pgid,
            )
            if db is not None:
                db.insert_media(new_record)

        batch_summary.new_imported += 1

    def _resolve_duplicate_match(
        self,
        *,
        incoming_wins: bool,
        existing_rec: MediaRecord,
        dist: Optional[int],
        match_reason: str,
        supersede_loser: bool,
        item: DiscoveredMedia,
        media_path: Path,
        batch: ExportBatch,
        batch_summary: BatchSummary,
        db: Optional[DedupeDB],
        raw_sha256: str,
        final_sha256: str,
        phash_hex: Optional[str],
        width: Optional[int],
        height: Optional[int],
        file_size: int,
        is_edited: bool,
        base_stem: str,
        edit_rank: int,
        write_res: Any,
        capture_date_iso: Optional[str],
        capture_epoch: Optional[int],
        dt_local: Optional[datetime],
        resolved_dt_utc: Optional[datetime],
        pair_extensions: dict[str, list[str]],
        live_placements: dict[str, _LivePairPlacement],
        dry_run_phash_records: list[MediaRecord],
        reserved_photo_paths: set[Path],
        reserved_quarantine_paths: set[Path],
    ) -> None:
        """Handle winner/loser resolution, metadata rescue, quarantine vs supersede for Stage 2A/2B."""
        if not incoming_wins:
            # Existing copy wins -> rescue missing metadata from incoming loser into existing winner
            rescue_gps = write_res.has_gps and not existing_rec.has_gps
            rescue_desc = write_res.has_description and not existing_rec.has_description
            rescue_fav = bool(self.config.write_favorites_metadata and write_res.favorite_written)
            rescue_people = bool(self.config.write_people_metadata and write_res.people_written)
            if (rescue_gps or rescue_desc or rescue_fav or rescue_people) and not self.config.dry_run:
                existing_file = Path(existing_rec.dest_path)
                if existing_file.exists():
                    try:
                        gps_ok, desc_ok = self.exiftool.rescue_metadata(
                            media_path,
                            existing_file,
                            rescue_gps=rescue_gps,
                            rescue_description=rescue_desc,
                            tz=self.tz,
                            rescue_favorite=rescue_fav,
                            rescue_people=rescue_people,
                        )
                    except ExifToolError as exc:
                        logger.warning(
                            "ExifTool metadata rescue warning (%s -> %s): %s",
                            media_path.name,
                            existing_file.name,
                            exc,
                        )
                        batch_summary.metadata_warnings += 1
                        gps_ok, desc_ok = False, False
                    if (
                        (gps_ok or desc_ok or rescue_fav or rescue_people)
                        and db is not None
                        and existing_rec.id is not None
                    ):
                        db.update_metadata_after_rescue(
                            existing_rec.id,
                            final_sha256=compute_sha256(existing_file),
                            file_size=existing_file.stat().st_size,
                            has_gps=existing_rec.has_gps or gps_ok,
                            has_description=existing_rec.has_description or desc_ok,
                        )
                        logger.info(
                            "Rescued metadata (gps=%s, desc=%s) from loser %s into winner %s",
                            gps_ok,
                            desc_ok,
                            media_path.name,
                            existing_file.name,
                        )

            if supersede_loser:
                if self.config.dry_run:
                    logger.info(
                        "[DRY-RUN] Would skip superseded original %s (kept edit=%s)",
                        media_path.name,
                        existing_rec.dest_path,
                    )
                else:
                    if db is not None:
                        db.insert_media(
                            MediaRecord(
                                raw_sha256=raw_sha256,
                                final_sha256=final_sha256,
                                phash=phash_hex,
                                width=width,
                                height=height,
                                file_size=file_size,
                                is_edited=is_edited,
                                has_gps=write_res.has_gps,
                                has_description=write_res.has_description,
                                original_filename=media_path.name,
                                dest_path="",
                                capture_date=capture_date_iso,
                                capture_epoch=capture_epoch,
                                source_account=batch.account,
                                export_batch_id=batch.batch_id,
                                processed_at=datetime.now(timezone.utc).isoformat(),
                                status="superseded",
                                duplicate_of_id=existing_rec.id,
                                hamming_distance=dist,
                                base_stem=base_stem,
                                edit_rank=edit_rank,
                                match_reason=match_reason,
                            )
                        )
                    logger.info(
                        "Skipped superseded original %s (kept edit=%s)",
                        media_path.name,
                        existing_rec.original_filename,
                    )
                batch_summary.edits_superseded_skipped += 1
                return

            quarantine_path = resolve_quarantine_path(
                self.config.dupes_review_dir,
                batch.account,
                batch.batch_id,
                media_path.name,
                reserved_paths=reserved_quarantine_paths,
            )
            if self.config.dry_run:
                logger.info(
                    "[DRY-RUN] Would quarantine %s dupe (dist=%s) %s -> %s (winner=%s)",
                    match_reason,
                    dist,
                    media_path.name,
                    quarantine_path,
                    existing_rec.dest_path,
                )
            else:
                atomic_move_file(
                    media_path,
                    quarantine_path,
                    root_dir=self.config.dupes_review_dir,
                    puid=self.config.puid,
                    pgid=self.config.pgid,
                )
                if db is not None:
                    db.insert_media(
                        MediaRecord(
                            raw_sha256=raw_sha256,
                            final_sha256=final_sha256,
                            phash=phash_hex,
                            width=width,
                            height=height,
                            file_size=file_size,
                            is_edited=is_edited,
                            has_gps=write_res.has_gps,
                            has_description=write_res.has_description,
                            original_filename=media_path.name,
                            dest_path=str(quarantine_path),
                            capture_date=capture_date_iso,
                            capture_epoch=capture_epoch,
                            source_account=batch.account,
                            export_batch_id=batch.batch_id,
                            processed_at=datetime.now(timezone.utc).isoformat(),
                            status="quarantined",
                            duplicate_of_id=existing_rec.id,
                            hamming_distance=dist,
                            base_stem=base_stem,
                            edit_rank=edit_rank,
                            match_reason=match_reason,
                        )
                    )
            batch_summary.phash_dupes_quarantined += 1
            return

        # Incoming copy wins -> UPGRADE!
        existing_file = Path(existing_rec.dest_path) if existing_rec.dest_path else None
        rescue_gps = existing_rec.has_gps and not write_res.has_gps
        rescue_desc = existing_rec.has_description and not write_res.has_description
        rescue_fav = bool(self.config.write_favorites_metadata and not write_res.favorite_written)
        rescue_people = bool(self.config.write_people_metadata)
        final_has_gps = write_res.has_gps
        final_has_desc = write_res.has_description

        if (
            (rescue_gps or rescue_desc or rescue_fav or rescue_people)
            and existing_file is not None
            and existing_file.exists()
        ):
            try:
                gps_ok, desc_ok = self.exiftool.rescue_metadata(
                    existing_file,
                    media_path,
                    rescue_gps=rescue_gps,
                    rescue_description=rescue_desc,
                    tz=self.tz,
                    rescue_favorite=rescue_fav,
                    rescue_people=rescue_people,
                )
            except ExifToolError as exc:
                logger.warning(
                    "ExifTool metadata rescue warning (%s -> %s): %s",
                    existing_file.name,
                    media_path.name,
                    exc,
                )
                batch_summary.metadata_warnings += 1
                gps_ok, desc_ok = False, False
            if gps_ok or desc_ok or rescue_fav or rescue_people:
                final_has_gps = final_has_gps or gps_ok
                final_has_desc = final_has_desc or desc_ok
                final_sha256 = compute_sha256(media_path)
                file_size = media_path.stat().st_size
                logger.info(
                    "Rescued metadata (gps=%s, desc=%s) from replaced %s into upgraded %s",
                    gps_ok,
                    desc_ok,
                    existing_file.name,
                    media_path.name,
                )

        companion_exts = (
            pair_extensions.get(item.live_photo_pair_key)
            if item.live_photo_pair_key
            else None
        )

        if supersede_loser:
            if self.config.dry_run:
                if existing_file is not None:
                    reserved_photo_paths.discard(existing_file)
                new_dest_path = resolve_destination_path(
                    self.config.photos_dir,
                    dt_local,
                    media_path.name,
                    rename_pattern=self.config.rename_pattern,
                    is_edited=is_edited,
                    reserved_paths=reserved_photo_paths,
                    companion_exts=companion_exts,
                    account=batch.account,
                )
                logger.info(
                    "[DRY-RUN] Would replace superseded original %s with edit %s -> %s",
                    existing_rec.dest_path,
                    media_path.name,
                    new_dest_path,
                )
                existing_rec.status = "superseded"
                dry_run_phash_records.append(
                    MediaRecord(
                        raw_sha256=raw_sha256,
                        final_sha256=final_sha256,
                        phash=phash_hex,
                        width=width,
                        height=height,
                        file_size=file_size,
                        is_edited=is_edited,
                        has_gps=final_has_gps,
                        has_description=final_has_desc,
                        original_filename=media_path.name,
                        dest_path=str(new_dest_path),
                        capture_date=capture_date_iso,
                        capture_epoch=capture_epoch,
                        source_account=batch.account,
                        export_batch_id=batch.batch_id,
                        processed_at=datetime.now(timezone.utc).isoformat(),
                        status="active",
                        base_stem=base_stem,
                        edit_rank=edit_rank,
                    )
                )
            else:
                new_dest_path = resolve_destination_path(
                    self.config.photos_dir,
                    dt_local,
                    media_path.name,
                    rename_pattern=self.config.rename_pattern,
                    is_edited=is_edited,
                    reserved_paths=reserved_photo_paths,
                    companion_exts=companion_exts,
                    account=batch.account,
                )
                # Place winning edit safely FIRST before deleting superseded original
                atomic_move_file(
                    media_path,
                    new_dest_path,
                    root_dir=self.config.photos_dir,
                    puid=self.config.puid,
                    pgid=self.config.pgid,
                )
                if existing_file is not None and existing_file.exists():
                    try:
                        existing_file.resolve().relative_to(self.config.photos_dir.resolve())
                        if existing_file.resolve() != new_dest_path.resolve():
                            old_parent = existing_file.parent
                            existing_file.unlink()
                            cleanup_empty_dirs(old_parent, self.config.photos_dir)
                    except ValueError:
                        logger.warning(
                            "Refusing to delete superseded original outside /photos/: %s",
                            existing_file,
                        )
                    reserved_photo_paths.discard(existing_file)

                if existing_rec.id is not None:
                    thumb_cache_dir = self.config.data_dir / ".thumb_cache"
                    if thumb_cache_dir.is_dir():
                        for cached in thumb_cache_dir.glob(f"{existing_rec.id}_*.jpg"):
                            try:
                                cached.unlink(missing_ok=True)
                            except OSError:
                                pass

                if db is not None:
                    new_rec = MediaRecord(
                        raw_sha256=raw_sha256,
                        final_sha256=final_sha256,
                        phash=phash_hex,
                        width=width,
                        height=height,
                        file_size=file_size,
                        is_edited=is_edited,
                        has_gps=final_has_gps,
                        has_description=final_has_desc,
                        original_filename=media_path.name,
                        dest_path=str(new_dest_path),
                        capture_date=capture_date_iso,
                        capture_epoch=capture_epoch,
                        source_account=batch.account,
                        export_batch_id=batch.batch_id,
                        processed_at=datetime.now(timezone.utc).isoformat(),
                        status="active",
                        base_stem=base_stem,
                        edit_rank=edit_rank,
                    )
                    new_id = db.insert_media(new_rec)
                    if existing_rec.id is not None:
                        db.mark_superseded(
                            existing_rec.id,
                            duplicate_of_id=new_id,
                            match_reason=match_reason,
                            hamming_distance=dist,
                        )

            if item.live_photo_pair_key and item.media_type == "image":
                live_placements[item.live_photo_pair_key] = _LivePairPlacement(
                    dest_dir=new_dest_path.parent,
                    stem=new_dest_path.stem,
                    resolved_dt_utc=resolved_dt_utc,
                )

            batch_summary.edits_upgraded_replaced += 1
            return

        old_quarantine_path = resolve_quarantine_path(
            self.config.dupes_review_dir,
            existing_rec.source_account,
            existing_rec.export_batch_id,
            existing_rec.original_filename,
            reserved_paths=reserved_quarantine_paths,
        )

        if self.config.dry_run:
            if existing_file is not None:
                reserved_photo_paths.discard(existing_file)
            new_dest_path = resolve_destination_path(
                self.config.photos_dir,
                dt_local,
                media_path.name,
                rename_pattern=self.config.rename_pattern,
                is_edited=is_edited,
                reserved_paths=reserved_photo_paths,
                companion_exts=companion_exts,
                account=batch.account,
            )
            logger.info(
                "[DRY-RUN] Would upgrade %s match (dist=%s): move old %s -> %s, place new %s -> %s",
                match_reason,
                dist,
                existing_rec.dest_path,
                old_quarantine_path,
                media_path.name,
                new_dest_path,
            )
            existing_rec.status = "quarantined"
            dry_run_phash_records.append(
                MediaRecord(
                    raw_sha256=raw_sha256,
                    final_sha256=final_sha256,
                    phash=phash_hex,
                    width=width,
                    height=height,
                    file_size=file_size,
                    is_edited=is_edited,
                    has_gps=final_has_gps,
                    has_description=final_has_desc,
                    original_filename=media_path.name,
                    dest_path=str(new_dest_path),
                    capture_date=capture_date_iso,
                    capture_epoch=capture_epoch,
                    source_account=batch.account,
                    export_batch_id=batch.batch_id,
                    processed_at=datetime.now(timezone.utc).isoformat(),
                    status="active",
                    base_stem=base_stem,
                    edit_rank=edit_rank,
                )
            )
        else:
            if existing_file is not None and existing_file.exists():
                old_parent = existing_file.parent
                atomic_move_file(
                    existing_file,
                    old_quarantine_path,
                    root_dir=self.config.dupes_review_dir,
                    puid=self.config.puid,
                    pgid=self.config.pgid,
                )
                cleanup_empty_dirs(old_parent, self.config.photos_dir)
            if existing_file is not None:
                reserved_photo_paths.discard(existing_file)

            new_dest_path = resolve_destination_path(
                self.config.photos_dir,
                dt_local,
                media_path.name,
                rename_pattern=self.config.rename_pattern,
                is_edited=is_edited,
                reserved_paths=reserved_photo_paths,
                companion_exts=companion_exts,
                account=batch.account,
            )

            atomic_move_file(
                media_path,
                new_dest_path,
                root_dir=self.config.photos_dir,
                puid=self.config.puid,
                pgid=self.config.pgid,
            )
            if db is not None:
                new_rec = MediaRecord(
                    raw_sha256=raw_sha256,
                    final_sha256=final_sha256,
                    phash=phash_hex,
                    width=width,
                    height=height,
                    file_size=file_size,
                    is_edited=is_edited,
                    has_gps=final_has_gps,
                    has_description=final_has_desc,
                    original_filename=media_path.name,
                    dest_path=str(new_dest_path),
                    capture_date=capture_date_iso,
                    capture_epoch=capture_epoch,
                    source_account=batch.account,
                    export_batch_id=batch.batch_id,
                    processed_at=datetime.now(timezone.utc).isoformat(),
                    status="active",
                    base_stem=base_stem,
                    edit_rank=edit_rank,
                )
                new_id = db.insert_media(new_rec)
                if existing_rec.id is not None:
                    db.mark_quarantined(
                        existing_rec.id,
                        str(old_quarantine_path),
                        duplicate_of_id=new_id,
                        hamming_distance=dist,
                        match_reason=match_reason,
                    )

        if item.live_photo_pair_key and item.media_type == "image":
            live_placements[item.live_photo_pair_key] = _LivePairPlacement(
                dest_dir=new_dest_path.parent,
                stem=new_dest_path.stem,
                resolved_dt_utc=resolved_dt_utc,
            )

        if match_reason == "google_edit":
            batch_summary.edits_upgraded_replaced += 1
        else:
            batch_summary.phash_upgrades_replaced += 1

    def _resolve_restore_target(self, existing: MediaRecord) -> Path:
        """Resolve a safe restoration destination inside photos_dir or dupes_review_dir."""
        base_root = (
            self.config.photos_dir
            if existing.status == "active"
            else self.config.dupes_review_dir
        ).resolve()

        recorded = Path(existing.dest_path) if existing.dest_path else None
        if recorded is not None:
            try:
                resolved = recorded.resolve()
                resolved.relative_to(base_root)
                return resolved
            except ValueError:
                pass

            # Handle cases where the container mount root changed (e.g. /photos/2024/06/file.jpg)
            parts = recorded.parts
            if existing.status == "active" and len(parts) >= 3:
                candidate = (base_root / parts[-3] / parts[-2] / parts[-1]).resolve()
                try:
                    candidate.relative_to(base_root)
                    return candidate
                except ValueError:
                    pass
            return (base_root / recorded.name).resolve()

        return (base_root / existing.original_filename).resolve()

    def _restore_missing_media(
        self,
        item: DiscoveredMedia,
        *,
        existing: MediaRecord,
        takeout_meta: TakeoutMetadata,
        batch: ExportBatch,
        batch_summary: BatchSummary,
        db: Optional[DedupeDB],
        live_placements: dict[str, _LivePairPlacement],
    ) -> None:
        """Self-heal a previously imported active/quarantined file missing from disk."""
        media_path = item.path
        target_path = self._resolve_restore_target(existing)

        existing_embedded = self.exiftool.read_metadata(media_path, self.tz)
        taken_epoch = takeout_meta.taken_timestamp
        if taken_epoch is None and existing.capture_epoch is not None:
            taken_epoch = existing.capture_epoch
        if (
            taken_epoch is None
            and existing_embedded.capture_dt_utc is None
            and item.live_photo_pair_key
            and item.media_type == "video"
            and item.live_photo_pair_key in live_placements
        ):
            paired_dt = live_placements[item.live_photo_pair_key].resolved_dt_utc
            if paired_dt is not None:
                taken_epoch = int(paired_dt.timestamp())

        fav_to_write = bool(self.config.write_favorites_metadata and takeout_meta.favorited)
        people_to_write = (
            takeout_meta.people if self.config.write_people_metadata else ()
        )
        try:
            write_res = self.exiftool.apply_metadata(
                media_path,
                taken_epoch_utc=taken_epoch,
                gps=takeout_meta.gps,
                description=takeout_meta.description,
                existing=existing_embedded,
                tz=self.tz,
                favorited=fav_to_write,
                people=people_to_write,
            )
        except ExifToolError as exc:
            logger.warning("ExifTool write warning while restoring %s: %s", media_path.name, exc)
            batch_summary.metadata_warnings += 1
            resolved_dt = (
                datetime.fromtimestamp(taken_epoch, tz=timezone.utc)
                if taken_epoch is not None
                else existing_embedded.capture_dt_utc
            )
            if resolved_dt is not None:
                os.utime(media_path, (resolved_dt.timestamp(), resolved_dt.timestamp()))
            from .exif_writer import MetadataWriteResult

            write_res = MetadataWriteResult(
                metadata_written=False,
                gps_written=False,
                description_written=False,
                resolved_dt_utc=resolved_dt,
                has_gps=existing_embedded.has_gps,
                has_description=existing_embedded.has_description,
            )

        if write_res.metadata_written:
            batch_summary.metadata_merged += 1
        if write_res.gps_written:
            batch_summary.gps_written += 1

        if item.live_photo_pair_key and item.media_type == "image" and existing.status == "active":
            live_placements[item.live_photo_pair_key] = _LivePairPlacement(
                dest_dir=target_path.parent,
                stem=target_path.stem,
                resolved_dt_utc=write_res.resolved_dt_utc,
            )

        if self.config.dry_run:
            batch_summary.restored_missing += 1
            logger.info(
                "[DRY-RUN] Would restore missing %s file %s -> %s (raw_sha256=%s)",
                existing.status,
                media_path.name,
                target_path,
                existing.raw_sha256[:12],
            )
            return

        final_sha256 = compute_sha256(media_path)
        file_size = media_path.stat().st_size
        restore_root = (
            self.config.photos_dir
            if existing.status == "active"
            else self.config.dupes_review_dir
        )
        atomic_move_file(
            media_path,
            target_path,
            root_dir=restore_root,
            puid=self.config.puid,
            pgid=self.config.pgid,
        )
        if db is not None and existing.id is not None:
            db.update_restored_media(
                existing.id,
                dest_path=str(target_path),
                final_sha256=final_sha256,
                file_size=file_size,
                has_gps=bool(existing_embedded.has_gps or write_res.gps_written),
                has_description=bool(
                    existing_embedded.has_description or write_res.description_written
                ),
                processed_at=datetime.now(timezone.utc).isoformat(),
            )
        batch_summary.restored_missing += 1
        logger.info(
            "Restored missing %s file %s -> %s (raw_sha256=%s, account=%s)",
            existing.status,
            media_path.name,
            target_path,
            existing.raw_sha256[:12],
            batch.account,
        )

    def _handle_trashed_media(
        self,
        media_path: Path,
        *,
        reason: str,
        batch: ExportBatch,
        batch_summary: BatchSummary,
        db: Optional[DedupeDB],
    ) -> None:
        """Skip a trashed Takeout item and optionally purge a previously imported copy from the same account."""
        batch_summary.trashed_skipped += 1
        if not self.config.purge_trashed_from_library or db is None:
            logger.info(
                "Skipping trashed media (%s): %s (account=%s, batch=%s)",
                reason,
                media_path.name,
                batch.account,
                batch.batch_id,
            )
            return

        raw_sha256 = compute_sha256(media_path)
        existing = db.get_by_raw_sha256(raw_sha256)
        if existing is None or existing.id is None or existing.status not in {"active", "quarantined"}:
            logger.info(
                "Skipping trashed media (%s): %s (not active in library; account=%s, batch=%s)",
                reason,
                media_path.name,
                batch.account,
                batch.batch_id,
            )
            return

        # Multi-account guardrail: never delete another account's copy of a shared photo
        if existing.source_account != batch.account:
            logger.info(
                "Skipping trashed media (%s): %s owned by account %s (not %s); keeping library copy",
                reason,
                media_path.name,
                existing.source_account,
                batch.account,
            )
            return

        existing_path = Path(existing.dest_path)
        allowed_root = (
            self.config.photos_dir if existing.status == "active" else self.config.dupes_review_dir
        )
        try:
            existing_path.resolve().relative_to(allowed_root.resolve())
        except ValueError:
            logger.warning(
                "Refusing to remove trashed file outside %s: %s",
                allowed_root,
                existing_path,
            )
            return

        if self.config.dry_run:
            batch_summary.trashed_removed += 1
            logger.info(
                "[DRY-RUN] Would remove previously imported trashed file %s (record=%d, account=%s)",
                existing_path,
                existing.id,
                batch.account,
            )
            return

        if existing_path.exists():
            existing_path.unlink()
            if existing.status == "active":
                cleanup_empty_dirs(existing_path.parent, self.config.photos_dir)

        thumb_cache_dir = self.config.data_dir / ".thumb_cache"
        if thumb_cache_dir.is_dir():
            for cached in thumb_cache_dir.glob(f"{existing.id}_*.jpg"):
                try:
                    cached.unlink(missing_ok=True)
                except OSError:
                    pass

        db.mark_purged_any(existing.id)
        batch_summary.trashed_removed += 1
        logger.info(
            "Removed previously imported trashed file (%s): %s (record=%d, account=%s)",
            reason,
            existing_path,
            existing.id,
            batch.account,
        )

    def _cleanup_completed_batch(
        self, batch: ExportBatch, *, db: Optional[DedupeDB] = None
    ) -> None:
        """Remove local staging zips (unless KEEP_STAGING_ZIPS=true) and Drive zips (if DELETE_FROM_DRIVE=true) after a clean batch."""
        if self.config.keep_staging_zips:
            logger.info(
                "Keeping %d staged zip archive(s) for (%s, %s) (KEEP_STAGING_ZIPS=true)",
                len(batch.local_zips),
                batch.account,
                batch.batch_id,
            )
        else:
            for zpath in batch.local_zips:
                try:
                    zpath.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("Failed to remove staged zip %s: %s", zpath, exc)
                cleanup_empty_dirs(zpath.parent, self.config.staging_dir)

        if batch.is_from_drive and self.config.delete_from_drive:
            try:
                self.drive_fetcher.delete_remote_batch(batch, db=db)
            except DriveFetchError as exc:
                logger.error(
                    "Failed to delete processed Drive archives for (%s, %s): %s",
                    batch.account,
                    batch.batch_id,
                    exc,
                )
