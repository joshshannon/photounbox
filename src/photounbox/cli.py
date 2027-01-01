"""CLI entrypoint for PhotoUnbox."""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import sys
import threading
from typing import Optional

import uvicorn

from . import __version__
from .backup_db import BackupIntegrityError, resolve_backup_source, restore_db_backup
from .config import ConfigError, _read_secret_env, load_app_config
from .coordinator import SyncAlreadyRunningError, SyncCoordinator
from .dedupe_db import rotate_token_encryption_key
from .logging_utils import configure_logging
from .scheduler import start_backup_scheduler_thread, start_scheduler_thread
from .token_crypto import TokenDecryptionError, TokenEncryptionError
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

    restore_parser = subparsers.add_parser(
        "restore-db",
        help="Verify and restore a SQLite backup over /data/sync.db (run while daemon is stopped).",
    )
    restore_parser.add_argument(
        "backup",
        nargs="?",
        default=None,
        help="Path to a .db backup file or bare filename inside BACKUP_DIR.",
    )
    restore_parser.add_argument(
        "--latest",
        action="store_true",
        default=False,
        help="Restore the newest photounbox-sync-*.db snapshot in BACKUP_DIR.",
    )
    restore_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Verify backup integrity and schema without modifying /data/sync.db.",
    )
    restore_parser.add_argument(
        "--no-safety-backup",
        action="store_true",
        default=False,
        help="Skip saving a pre-restore safety copy of the existing /data/sync.db.",
    )

    rotate_parser = subparsers.add_parser(
        "rotate-key",
        help="Re-encrypt stored OAuth refresh tokens in /data/sync.db from old key to new key.",
    )
    rotate_parser.add_argument(
        "--old-key",
        default=None,
        help="Current base64 TOKEN_ENCRYPTION_KEY (defaults to container TOKEN_ENCRYPTION_KEY / *_FILE).",
    )
    rotate_parser.add_argument(
        "--old-key-file",
        default=None,
        help="Path to file containing the current TOKEN_ENCRYPTION_KEY.",
    )
    rotate_parser.add_argument(
        "--new-key",
        default=None,
        help="New base64 TOKEN_ENCRYPTION_KEY (or set NEW_TOKEN_ENCRYPTION_KEY / *_FILE).",
    )
    rotate_parser.add_argument(
        "--new-key-file",
        default=None,
        help="Path to file containing the new TOKEN_ENCRYPTION_KEY.",
    )
    rotate_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Verify decryption of all stored accounts and validate the new key without modifying sync.db.",
    )
    rotate_parser.add_argument(
        "--no-backup",
        action="store_true",
        default=False,
        help="Skip saving a pre-rotate-sync-*.db safety backup before re-encrypting.",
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

    if command == "restore-db":
        try:
            source_path = resolve_backup_source(
                args.backup,
                config.backup_dir,
                use_latest=bool(args.latest),
            )
            restore_res = restore_db_backup(
                source_path,
                config.db_path,
                backup_dir=config.backup_dir,
                create_safety_backup=not bool(args.no_safety_backup),
                dry_run=bool(args.dry_run),
            )
        except (ValueError, FileNotFoundError) as exc:
            print(f"Restore error: {exc}", file=sys.stderr)
            return 2
        except (BackupIntegrityError, OSError) as exc:
            logger.error("Database restore failed: %s", exc)
            print(f"Database restore failed: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(restore_res.to_dict(), indent=2))
        return 0

    if command == "rotate-key":
        def _read_cli_key_file(path_str: str, label: str) -> str:
            key_path = Path(path_str)
            try:
                if not key_path.is_file():
                    raise ConfigError(f"{label} {path_str!r} does not exist or is not a file.")
                content = key_path.read_text(encoding="utf-8").strip()
            except ConfigError:
                raise
            except (OSError, UnicodeDecodeError) as exc:
                raise ConfigError(
                    f"Could not read {label} {path_str!r}: {type(exc).__name__}"
                ) from exc
            if not content:
                raise ConfigError(f"{label} {path_str!r} is empty.")
            return content

        try:
            if args.old_key and args.old_key_file:
                raise ConfigError("Specify either --old-key or --old-key-file, not both.")
            if args.old_key_file:
                old_key = _read_cli_key_file(args.old_key_file, "--old-key-file")
            elif args.old_key:
                old_key = args.old_key.strip()
            else:
                old_key = config.token_encryption_key

            env_new_key = _read_secret_env(os.environ, "NEW_TOKEN_ENCRYPTION_KEY")
            new_sources = [
                bool(args.new_key),
                bool(args.new_key_file),
                bool(env_new_key),
            ]
            if sum(new_sources) > 1:
                raise ConfigError(
                    "Specify only one new key source: --new-key, --new-key-file, "
                    "or NEW_TOKEN_ENCRYPTION_KEY(_FILE)."
                )
            if args.new_key_file:
                new_key = _read_cli_key_file(args.new_key_file, "--new-key-file")
            elif args.new_key:
                new_key = args.new_key.strip()
            elif env_new_key:
                new_key = env_new_key
            else:
                raise ConfigError(
                    "A new key is required via --new-key-file, --new-key, "
                    "NEW_TOKEN_ENCRYPTION_KEY, or NEW_TOKEN_ENCRYPTION_KEY_FILE."
                )

            rotate_res = rotate_token_encryption_key(
                config.db_path,
                old_key=old_key,
                new_key=new_key,
                backup_dir=config.backup_dir,
                create_backup=not bool(args.no_backup),
                dry_run=bool(args.dry_run),
            )
        except (ConfigError, FileNotFoundError) as exc:
            print(f"Key rotation error: {exc}", file=sys.stderr)
            return 2
        except (TokenDecryptionError, TokenEncryptionError, BackupIntegrityError, OSError) as exc:
            logger.error("Key rotation failed: %s", exc)
            print(f"Key rotation failed: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(rotate_res.to_dict(), indent=2))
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
