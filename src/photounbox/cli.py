"""CLI entrypoint for PhotoUnbox."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
import sys
import threading
from typing import Optional

import uvicorn

from . import __version__
from .config import ConfigError, load_app_config
from .coordinator import SyncAlreadyRunningError, SyncCoordinator
from .logging_utils import configure_logging
from .scheduler import start_backup_scheduler_thread, start_scheduler_thread
from .web_app import create_web_app

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="photounbox",
        description="PhotoUnbox — Unbox, merge & deduplicate Google Photos Takeout archives.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=False)

    def _add_common_flags(sub: argparse.ArgumentParser) -> None:
        sub.add_argument(
            "--account",
            default=None,
            help="Process only a single connected account name (or local staging).",
        )
        sub.add_argument(
            "--dry-run",
            action="store_true",
            default=None,
            help="Override DRY_RUN=true (log actions without writing to /photos, /dupes_review, or Drive).",
        )
        sub.add_argument(
            "--local-only",
            action="store_true",
            default=False,
            help="Skip Google Drive API polling and only process local zip archives in /staging.",
        )
        sub.add_argument(
            "--keep-staging-zips",
            action="store_true",
            default=None,
            help="Override KEEP_STAGING_ZIPS=true (retain Takeout .zip archives in /staging after completed runs).",
        )
        sub.add_argument(
            "--force-resync",
            action="store_true",
            default=False,
            help="Re-process Takeout batches even if already marked completed in /data/sync.db.",
        )
        sub.add_argument(
            "--batch",
            default=None,
            help="Limit sync to a single Takeout batch ID (e.g. takeout-20261229T030000Z).",
        )

    run_parser = subparsers.add_parser("run", help="Execute a single sync pass and exit.")
    _add_common_flags(run_parser)

    daemon_parser = subparsers.add_parser(
        "daemon",
        help="Run the built-in Web UI + background SCHEDULE_CRON scheduler (default container mode).",
    )
    _add_common_flags(daemon_parser)

    reconcile_parser = subparsers.add_parser(
        "reconcile-edits",
        help="Retroactively reconcile Google Photos edits & Pixel Portraits in the existing library.",
    )
    reconcile_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Preview changes without modifying /photos, /dupes_review, or /data/sync.db.",
    )

    scan_dupes_parser = subparsers.add_parser(
        "scan-dupes",
        help="Retroactively scan existing active /photos/ for perceptual duplicates & burst photo groups.",
    )
    scan_dupes_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Preview duplicate groups and distance distribution without moving files or updating sync.db.",
    )
    scan_dupes_parser.add_argument(
        "--threshold",
        type=int,
        default=None,
        help="Maximum 64-bit pHash Hamming distance (0-64). Defaults to PHASH_THRESHOLD (try 8-10 for bursts).",
    )
    window_group = scan_dupes_parser.add_mutually_exclusive_group()
    window_group.add_argument(
        "--window-minutes",
        type=float,
        default=None,
        help="Capture-time comparison window in minutes (e.g. 5 for burst culling).",
    )
    window_group.add_argument(
        "--window-hours",
        type=float,
        default=None,
        help="Capture-time comparison window in hours (defaults to PHASH_WINDOW_HOURS).",
    )
    scan_dupes_parser.add_argument(
        "--account",
        default=None,
        help="Limit duplicate scan to photos from a single connected account.",
    )
    scan_dupes_parser.add_argument(
        "--recompute-missing",
        action="store_true",
        default=False,
        help="Compute pHash from disk for active still images missing a stored phash in sync.db.",
    )
    scan_dupes_parser.add_argument(
        "--include-previously-kept",
        action="store_true",
        default=False,
        help="Also re-evaluate photos previously kept together during Dupes Review.",
    )

    subparsers.add_parser(
        "backup-db",
        help="Create an online hot backup of /data/sync.db into BACKUP_DIR and apply retention.",
    )

    backfill_parser = subparsers.add_parser(
        "backfill-metadata",
        help="Embed Takeout Favorites (XMP:Rating=5), People/face tags, GPS, and descriptions into existing library files.",
    )
    backfill_parser.add_argument(
        "--source",
        action="append",
        default=None,
        help="Path to a Takeout .zip archive or extracted Takeout directory (repeatable; skips Drive when set).",
    )
    backfill_parser.add_argument(
        "--account",
        default=None,
        help="Limit Drive or /staging backfill to a single account name.",
    )
    backfill_parser.add_argument(
        "--local-only",
        action="store_true",
        default=False,
        help="Skip Google Drive and only backfill from local .zip archives in /staging.",
    )
    backfill_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Preview how many library files would be updated without modifying files or sync.db.",
    )
    backfill_parser.add_argument(
        "--include-quarantined",
        action="store_true",
        default=False,
        help="Also backfill quarantined files in /dupes_review/ (default targets active /photos/ files).",
    )
    backfill_parser.add_argument(
        "--keep-staging-zips",
        action="store_true",
        default=None,
        help="Override KEEP_STAGING_ZIPS=true (retain Drive-downloaded Takeout .zip archives in /staging after backfill).",
    )

    _add_common_flags(parser)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = load_app_config()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if args.dry_run is True:
        config.dry_run = True
    if getattr(args, "keep_staging_zips", None) is True:
        config.keep_staging_zips = True

    configure_logging(config.log_level)

    command = args.command or "run"
    logger.info(
        "PhotoUnbox v%s starting (mode=%s, dry_run=%s, delete_from_drive=%s, keep_staging_zips=%s, phash=%s, edit_policy=%s, tz=%s)",
        __version__,
        command,
        config.dry_run,
        config.delete_from_drive,
        config.keep_staging_zips,
        config.enable_phash_dedupe,
        config.edit_policy,
        config.tz,
    )

    coordinator = SyncCoordinator(config)

    if command == "backup-db":
        try:
            result = coordinator.run_db_backup()
        except Exception as exc:
            logger.exception("Database backup failed: %s", exc)
            print(f"Database backup failed: {exc}", file=sys.stderr)
            return 1
        print(
            json.dumps(
                {
                    "filename": result.backup.filename,
                    "path": str(result.backup.path),
                    "size_bytes": result.backup.size_bytes,
                    "created_at": result.backup.created_at,
                    "pruned_count": result.pruned_count,
                },
                indent=2,
            )
        )
        return 0

    if command == "reconcile-edits":
        summary = coordinator.run_reconcile_edits(dry_run=bool(args.dry_run))
        print(json.dumps(summary.to_dict(), indent=2))
        return 0 if summary.errors == 0 else 1

    if command == "scan-dupes":
        window_seconds: Optional[int] = None
        if args.window_minutes is not None:
            if args.window_minutes < 0:
                print("--window-minutes must be >= 0", file=sys.stderr)
                return 2
            window_seconds = int(round(args.window_minutes * 60))
        elif args.window_hours is not None:
            if args.window_hours < 0:
                print("--window-hours must be >= 0", file=sys.stderr)
                return 2
            window_seconds = int(round(args.window_hours * 3600))
        if args.threshold is not None and not (0 <= args.threshold <= 64):
            print("--threshold must be between 0 and 64", file=sys.stderr)
            return 2
        summary = coordinator.run_scan_dupes(
            threshold=args.threshold,
            window_seconds=window_seconds,
            account=args.account,
            dry_run=bool(args.dry_run),
            recompute_missing=bool(args.recompute_missing),
            respect_ignored=not bool(args.include_previously_kept),
        )
        print(json.dumps(summary.to_dict(), indent=2))
        return 0 if summary.errors == 0 else 1

    if command == "backfill-metadata":
        source_paths = [Path(p) for p in args.source] if args.source else None
        summary = coordinator.run_backfill_metadata(
            sources=source_paths,
            account_filter=args.account,
            local_only=bool(args.local_only),
            dry_run=bool(args.dry_run),
            include_quarantined=bool(args.include_quarantined),
        )
        print(json.dumps(summary.to_dict(), indent=2))
        return 0 if summary.errors == 0 else 1

    if command == "run":
        summary = coordinator.run_blocking(
            trigger="cli",
            dry_run=config.dry_run,
            account_filter=args.account,
            local_only=args.local_only,
            force_resync=bool(args.force_resync),
            batch_filter=args.batch,
        )
        return 0 if summary.total_errors == 0 else 1

    # Daemon mode: start background cron scheduler + serve built-in Web UI
    stop_event = threading.Event()

    def _scheduled_run() -> None:
        try:
            coordinator.run_blocking(
                trigger="cron",
                dry_run=config.dry_run,
                account_filter=args.account,
                local_only=args.local_only,
            )
        except SyncAlreadyRunningError:
            logger.info("Skipping scheduled run because a manual sync is already in progress")

    start_scheduler_thread(
        config,
        _scheduled_run,
        stop_event=stop_event,
        on_next_run=lambda nxt: setattr(coordinator, "next_scheduled_run", nxt),
    )

    def _scheduled_backup() -> None:
        coordinator.run_db_backup(notify_on_failure=True)

    start_backup_scheduler_thread(
        config,
        _scheduled_backup,
        stop_event=stop_event,
        on_next_backup=lambda nxt: setattr(coordinator, "next_scheduled_backup", nxt),
    )

    app = create_web_app(config, coordinator)
    logger.info("Starting Web UI on http://%s:%d (BASE_URL=%s)", config.web_host, config.web_port, config.base_url)
    try:
        uvicorn.run(
            app,
            host=config.web_host,
            port=config.web_port,
            log_level=config.log_level.lower(),
            access_log=False,
        )
    finally:
        stop_event.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
