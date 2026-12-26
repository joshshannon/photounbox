"""CLI entrypoint for gphotos-takeout-sync."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from typing import Optional

import uvicorn

from . import __version__
from .config import ConfigError, load_app_config
from .coordinator import SyncAlreadyRunningError, SyncCoordinator
from .logging_utils import configure_logging
from .scheduler import start_scheduler_thread
from .web_app import create_web_app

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
            help="Process only a single connected account name (or local inbox).",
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

    run_parser = subparsers.add_parser("run", help="Execute a single sync pass and exit.")
    _add_common_flags(run_parser)

    daemon_parser = subparsers.add_parser(
        "daemon",
        help="Run the built-in Web UI + background SCHEDULE_CRON scheduler (default container mode).",
    )
    _add_common_flags(daemon_parser)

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

    coordinator = SyncCoordinator(config)

    if command == "run":
        summary = coordinator.run_blocking(
            trigger="cli",
            dry_run=config.dry_run,
            account_filter=args.account,
            local_only=args.local_only,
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
