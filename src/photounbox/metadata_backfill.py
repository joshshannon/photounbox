"""CLI backfill engine to embed Takeout Favorites, People, GPS, and descriptions into an existing library."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import logging
from pathlib import Path
import shutil
from typing import Any, Optional

from .config import AppConfig
from .dedupe_db import DedupeDB, MediaRecord
from .drive_fetcher import (
    DriveAuthError,
    DriveFetchError,
    ExportBatch,
    GoogleDriveFetcher,
    discover_local_inbox_batches,
    is_supported_archive_name,
)
from .exif_writer import ExifToolError, ExifToolWrapper
from .extractor import (
    ExtractionError,
    InsufficientDiskSpaceError,
    discover_media_files,
    extract_batch_zips,
)
from .organizer import cleanup_empty_dirs
from .pipeline import compute_sha256
from .takeout_matcher import DirectoryJsonIndex, find_sidecar_json, parse_takeout_json

logger = logging.getLogger(__name__)

MAX_SAMPLE_UPDATES = 25


@dataclass
class MetadataBackfillSummary:
    """Structured summary returned by backfill_existing_library()."""

    dry_run: bool
    sources_scanned: int = 0
    files_scanned: int = 0
    files_matched: int = 0
    files_updated: int = 0
    already_up_to_date: int = 0
    favorites_embedded: int = 0
    people_files_updated: int = 0
    people_tags_added: int = 0
    gps_embedded: int = 0
    descriptions_embedded: int = 0
    unmatched_files: int = 0
    missing_on_disk: int = 0
    skipped_no_metadata: int = 0
    skipped_purged: int = 0
    warnings: int = 0
    errors: int = 0
    sample_updates: list[dict[str, Any]] = field(default_factory=list)

    def add_sample(
        self,
        *,
        dest_path: str,
        favorite_written: bool,
        people_added: tuple[str, ...],
        gps_written: bool,
        description_written: bool,
    ) -> None:
        if len(self.sample_updates) < MAX_SAMPLE_UPDATES:
            self.sample_updates.append(
                {
                    "dest_path": dest_path,
                    "favorite_written": favorite_written,
                    "people_added": list(people_added),
                    "gps_written": gps_written,
                    "description_written": description_written,
                }
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _resolve_target_record(
    db: DedupeDB,
    rec: MediaRecord,
    *,
    include_quarantined: bool,
) -> Optional[MediaRecord]:
    """Resolve a raw_sha256 match to the active library file (or quarantined copy if opted in)."""
    if rec.status == "active":
        return rec
    if rec.status == "purged":
        return None
    if rec.status in ("superseded", "quarantined") and rec.duplicate_of_id is not None:
        linked = db.get_by_id(rec.duplicate_of_id)
        if linked is not None and linked.status == "active":
            return linked
    if rec.status == "quarantined" and include_quarantined:
        return rec
    return None


def _process_extracted_dir(
    work_dir: Path,
    *,
    config: AppConfig,
    db: DedupeDB,
    exiftool: ExifToolWrapper,
    summary: MetadataBackfillSummary,
    dry_run: bool,
    include_quarantined: bool,
) -> None:
    tz = config.get_zoneinfo()
    discovered = discover_media_files(work_dir)
    dir_indexes: dict[Path, DirectoryJsonIndex] = {}

    for item in discovered:
        summary.files_scanned += 1
        media_path = item.path
        parent_dir = media_path.parent
        dir_index = dir_indexes.get(parent_dir)
        if dir_index is None:
            dir_index = DirectoryJsonIndex(parent_dir)
            dir_indexes[parent_dir] = dir_index

        json_path = find_sidecar_json(media_path, dir_index=dir_index)
        if json_path is None:
            summary.skipped_no_metadata += 1
            continue

        meta = parse_takeout_json(json_path)
        want_fav = bool(config.write_favorites_metadata and meta.favorited)
        want_people = meta.people if config.write_people_metadata else ()
        want_gps = meta.gps
        want_desc = meta.description

        if not (want_fav or want_people or want_gps is not None or want_desc):
            summary.skipped_no_metadata += 1
            continue

        raw_sha256 = compute_sha256(media_path)
        rec = db.get_by_raw_sha256(raw_sha256)
        if rec is None:
            summary.unmatched_files += 1
            continue
        if rec.status == "purged":
            summary.skipped_purged += 1
            continue

        target_rec = _resolve_target_record(
            db, rec, include_quarantined=include_quarantined
        )
        if target_rec is None or not target_rec.dest_path:
            summary.unmatched_files += 1
            continue

        target_path = Path(target_rec.dest_path)
        if not target_path.is_file():
            summary.missing_on_disk += 1
            continue

        summary.files_matched += 1
        try:
            res = exiftool.enrich_existing_file(
                target_path,
                tz=tz,
                favorited=want_fav,
                people=want_people,
                gps=want_gps,
                description=want_desc,
                dry_run=dry_run,
            )
        except ExifToolError as exc:
            logger.warning(
                "ExifTool backfill warning for %s: %s", target_path.name, exc
            )
            summary.warnings += 1
            continue

        if not res.updated:
            summary.already_up_to_date += 1
            continue

        summary.files_updated += 1
        if res.favorite_written:
            summary.favorites_embedded += 1
        if res.people_written:
            summary.people_files_updated += 1
            summary.people_tags_added += len(res.people_added)
        if res.gps_written:
            summary.gps_embedded += 1
        if res.description_written:
            summary.descriptions_embedded += 1

        summary.add_sample(
            dest_path=str(target_path),
            favorite_written=res.favorite_written,
            people_added=res.people_added,
            gps_written=res.gps_written,
            description_written=res.description_written,
        )

        if not dry_run:
            if target_rec.id is not None:
                db.update_metadata_after_rescue(
                    target_rec.id,
                    final_sha256=compute_sha256(target_path),
                    file_size=target_path.stat().st_size,
                    has_gps=target_rec.has_gps or res.has_gps,
                    has_description=target_rec.has_description or res.has_description,
                )


def _process_zip_batch(
    batch: ExportBatch,
    *,
    config: AppConfig,
    db: DedupeDB,
    drive_fetcher: GoogleDriveFetcher,
    exiftool: ExifToolWrapper,
    summary: MetadataBackfillSummary,
    dry_run: bool,
    include_quarantined: bool,
) -> None:
    work_dir = (
        config.staging_dir
        / "_work"
        / f"backfill__{batch.account}__{batch.batch_id}"
    )
    staging_batch_dir = config.staging_dir / batch.account / batch.batch_id
    preexisting_zips: set[Path] = (
        {
            p.resolve()
            for p in staging_batch_dir.iterdir()
            if p.is_file() and is_supported_archive_name(p.name)
        }
        if batch.is_from_drive and staging_batch_dir.is_dir()
        else set()
    )
    downloaded_for_cleanup: list[Path] = []
    try:
        if batch.is_from_drive:
            downloaded = drive_fetcher.download_batch(batch, db=db)
            if config.keep_staging_zips:
                logger.info(
                    "Keeping %d staged zip archive(s) after backfill for (%s, %s) (KEEP_STAGING_ZIPS=true)",
                    len(downloaded),
                    batch.account,
                    batch.batch_id,
                )
            else:
                downloaded_for_cleanup = [
                    p for p in downloaded if p.resolve() not in preexisting_zips
                ]
        if not batch.local_zips:
            return
        if work_dir.exists():
            shutil.rmtree(work_dir)
        extract_batch_zips(
            batch.local_zips,
            work_dir,
            disk_space_multiplier=config.disk_space_multiplier,
        )
        summary.sources_scanned += 1
        _process_extracted_dir(
            work_dir,
            config=config,
            db=db,
            exiftool=exiftool,
            summary=summary,
            dry_run=dry_run,
            include_quarantined=include_quarantined,
        )
    except (DriveAuthError, DriveFetchError, ExtractionError, InsufficientDiskSpaceError) as exc:
        logger.error(
            "Backfill failed for batch (%s, %s): %s", batch.account, batch.batch_id, exc
        )
        summary.errors += 1
    finally:
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)
        for zpath in downloaded_for_cleanup:
            try:
                zpath.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not remove temporary backfill zip %s: %s", zpath, exc)
        if downloaded_for_cleanup and staging_batch_dir.exists():
            cleanup_empty_dirs(staging_batch_dir, config.staging_dir)


def backfill_existing_library(
    config: AppConfig,
    *,
    sources: Optional[list[Path]] = None,
    account_filter: Optional[str] = None,
    local_only: bool = False,
    dry_run: bool = False,
    include_quarantined: bool = False,
    drive_fetcher: Optional[GoogleDriveFetcher] = None,
    exiftool: Optional[ExifToolWrapper] = None,
) -> MetadataBackfillSummary:
    """Backfill Takeout Favorites, People, GPS, and descriptions into existing library files.

    Matches Takeout media files to existing `/photos` records in `/data/sync.db` via exact
    `raw_sha256` (following `duplicate_of_id` to active winners when applicable), embeds only
    missing tags via persistent `exiftool -stay_open`, preserves file mtimes, and never deletes
    source zips from Google Drive or `/staging`.
    """
    summary = MetadataBackfillSummary(dry_run=dry_run)
    if not config.db_path.exists():
        logger.warning("Database %s does not exist yet; nothing to backfill", config.db_path)
        return summary

    owns_tool = exiftool is None
    tool = exiftool or ExifToolWrapper()
    fetcher = drive_fetcher or GoogleDriveFetcher(config)

    try:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            if sources:
                zip_sources: list[Path] = []
                dir_sources: list[Path] = []
                for src in sources:
                    if not src.exists():
                        logger.error("Backfill source path does not exist: %s", src)
                        summary.errors += 1
                        continue
                    if src.is_file() and is_supported_archive_name(src.name):
                        zip_sources.append(src)
                    elif src.is_dir():
                        direct_zips = sorted(
                            p
                            for p in src.iterdir()
                            if p.is_file() and is_supported_archive_name(p.name)
                        )
                        if direct_zips and not discover_media_files(src):
                            zip_sources.extend(direct_zips)
                        else:
                            dir_sources.append(src)
                    else:
                        logger.error(
                            "Unsupported backfill source path (expected .zip/.tgz/.tar.gz or directory): %s",
                            src,
                        )
                        summary.errors += 1

                if zip_sources:
                    batch = ExportBatch(
                        account=account_filter or "local",
                        batch_id="explicit_sources",
                        source="local",
                        local_zips=zip_sources,
                    )
                    _process_zip_batch(
                        batch,
                        config=config,
                        db=db,
                        drive_fetcher=fetcher,
                        exiftool=tool,
                        summary=summary,
                        dry_run=dry_run,
                        include_quarantined=include_quarantined,
                    )

                for dir_src in dir_sources:
                    summary.sources_scanned += 1
                    _process_extracted_dir(
                        dir_src,
                        config=config,
                        db=db,
                        exiftool=tool,
                        summary=summary,
                        dry_run=dry_run,
                        include_quarantined=include_quarantined,
                    )
            else:
                processed_drive_keys: set[tuple[str, str]] = set()
                if not local_only:
                    for acc in db.list_accounts(enabled_only=True):
                        if account_filter and acc.name != account_filter:
                            continue
                        try:
                            batches = fetcher.list_batches(acc, db=db)
                        except (DriveAuthError, DriveFetchError, Exception) as exc:
                            logger.error(
                                "Failed listing Drive batches for %s during backfill: %s",
                                acc.name,
                                exc,
                            )
                            summary.errors += 1
                            continue
                        for batch in batches:
                            processed_drive_keys.add((batch.account, batch.batch_id))
                            _process_zip_batch(
                                batch,
                                config=config,
                                db=db,
                                drive_fetcher=fetcher,
                                exiftool=tool,
                                summary=summary,
                                dry_run=dry_run,
                                include_quarantined=include_quarantined,
                            )

                local_batches = discover_local_inbox_batches(
                    config.staging_dir,
                    account_filter=account_filter,
                    exclude_keys=processed_drive_keys,
                )
                for batch in local_batches:
                    _process_zip_batch(
                        batch,
                        config=config,
                        db=db,
                        drive_fetcher=fetcher,
                        exiftool=tool,
                        summary=summary,
                        dry_run=dry_run,
                        include_quarantined=include_quarantined,
                    )
    finally:
        if owns_tool:
            tool.close()

    prefix = "[DRY-RUN] " if dry_run else ""
    logger.info(
        "%sMETADATA_BACKFILL_SUMMARY sources=%d scanned=%d matched=%d updated=%d "
        "already_ok=%d favorites=%d people_files=%d people_tags=%d gps=%d desc=%d warnings=%d errors=%d",
        prefix,
        summary.sources_scanned,
        summary.files_scanned,
        summary.files_matched,
        summary.files_updated,
        summary.already_up_to_date,
        summary.favorites_embedded,
        summary.people_files_updated,
        summary.people_tags_added,
        summary.gps_embedded,
        summary.descriptions_embedded,
        summary.warnings,
        summary.errors,
    )
    return summary
