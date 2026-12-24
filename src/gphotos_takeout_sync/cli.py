"""CLI entrypoint for gphotos-takeout-sync."""

from __future__ import annotations

import argparse
import logging
import sys
from typing import Optional

from . import __version__
from .config import ConfigError, load_app_config
from .logging_utils import configure_logging
from .pipeline import SyncPipeline
from .scheduler import run_daemon_loop

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gphotos-takeout-sync",
        description="Multi-account, viewer-agnostic Google Photos Takeout sync container.",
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
            help="Process only a single account name from accounts.yaml (or local inbox).",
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
            help="Skip Google Drive rclone polling and only process local zip archives in /staging.",
        )

    run_parser = subparsers.add_parser("run", help="Execute a single sync pass and exit.")
    _add_common_flags(run_parser)

    daemon_parser = subparsers.add_parser(
        "daemon", help="Run continuously on SCHEDULE_CRON (default container mode)."
    )
    _add_common_flags(daemon_parser)

    # Allow top-level flags when invoked without explicit subcommand (defaults to `run`)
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

    configure_logging(config.log_level)

    command = args.command or "run"
    logger.info(
        "gphotos-takeout-sync v%s starting (mode=%s, dry_run=%s, delete_from_drive=%s, phash=%s, tz=%s)",
        __version__,
        command,
        config.dry_run,
        config.delete_from_drive,
        config.enable_phash_dedupe,
        config.tz,
    )

    def _execute_once() -> int:
        pipeline = SyncPipeline(config)
        summary = pipeline.run(
            account_filter=args.account,
            local_only=args.local_only,
        )
        return 0 if summary.total_errors == 0 else 1

    if command == "daemon":
        return run_daemon_loop(config, _execute_once)
    return _execute_once()


if __name__ == "__main__":
    raise SystemExit(main())
