"""Thread-safe sync coordinator shared by the cron scheduler, CLI, and Web UI."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import logging
import threading
from typing import Callable, Optional

from .config import AppConfig
from .dedupe_db import DedupeDB
from .drive_fetcher import GoogleDriveFetcher
from .exif_writer import ExifToolWrapper
from .logging_utils import RunSummary
from .pipeline import SyncPipeline

logger = logging.getLogger(__name__)


class SyncAlreadyRunningError(RuntimeError):
    """Raised when a sync is triggered while another sync run is already in progress."""


@dataclass
class ActiveRunInfo:
    run_id: Optional[int]
    trigger: str
    dry_run: bool
    account_filter: Optional[str]
    local_only: bool
    started_at: str


class SyncCoordinator:
    """Serializes pipeline runs across the cron daemon and Web UI requests."""

    def __init__(
        self,
        config: AppConfig,
        *,
        drive_fetcher_factory: Optional[Callable[[AppConfig], GoogleDriveFetcher]] = None,
        exiftool: Optional[ExifToolWrapper] = None,
    ) -> None:
        self.config = config
        self._drive_fetcher_factory = drive_fetcher_factory
        self._exiftool = exiftool
        self._lock = threading.Lock()
        self._active_run: Optional[ActiveRunInfo] = None
        self.next_scheduled_run: Optional[str] = None

    @property
    def is_running(self) -> bool:
        return self._active_run is not None

    @property
    def active_run(self) -> Optional[ActiveRunInfo]:
        return self._active_run

    def _begin_run(
        self,
        *,
        trigger: str,
        dry_run: bool,
        account_filter: Optional[str],
        local_only: bool,
    ) -> Optional[int]:
        """Record run start synchronously while holding self._lock (before worker starts)."""
        run_id: Optional[int] = None
        if not dry_run or self.config.db_path.exists():
            try:
                self.config.data_dir.mkdir(parents=True, exist_ok=True)
                with DedupeDB(self.config.db_path) as db:
                    run_id = db.start_sync_run(
                        trigger=trigger,
                        dry_run=dry_run,
                        account_filter=account_filter,
                        local_only=local_only,
                    )
            except Exception as exc:
                logger.warning("Could not record sync_run start in SQLite: %s", exc)

        self._active_run = ActiveRunInfo(
            run_id=run_id,
            trigger=trigger,
            dry_run=dry_run,
            account_filter=account_filter,
            local_only=local_only,
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        return run_id

    def _execute(
        self,
        *,
        run_id: Optional[int],
        dry_run: bool,
        account_filter: Optional[str],
        local_only: bool,
    ) -> RunSummary:
        run_cfg = replace(self.config, dry_run=dry_run)
        fetcher = (
            self._drive_fetcher_factory(run_cfg)
            if self._drive_fetcher_factory is not None
            else GoogleDriveFetcher(run_cfg)
        )
        pipeline = SyncPipeline(run_cfg, drive_fetcher=fetcher, exiftool=self._exiftool)

        try:
            summary = pipeline.run(account_filter=account_filter, local_only=local_only)
            final_status = "completed" if summary.total_errors == 0 else "completed_with_errors"
            if run_id is not None:
                with DedupeDB(self.config.db_path) as db:
                    db.finish_sync_run(
                        run_id,
                        status=final_status,
                        summary=summary.to_dict(),
                    )
            return summary
        except Exception as exc:
            logger.exception("Sync run failed unexpectedly: %s", exc)
            if run_id is not None:
                try:
                    with DedupeDB(self.config.db_path) as db:
                        db.finish_sync_run(
                            run_id,
                            status="failed",
                            summary={},
                            error_message=str(exc),
                        )
                except Exception:
                    pass
            raise
        finally:
            self._active_run = None
            self._lock.release()

    def run_blocking(
        self,
        *,
        trigger: str = "cron",
        dry_run: Optional[bool] = None,
        account_filter: Optional[str] = None,
        local_only: bool = False,
    ) -> RunSummary:
        """Acquire the run lock and execute one sync pass synchronously."""
        effective_dry_run = self.config.dry_run if dry_run is None else dry_run
        if not self._lock.acquire(blocking=False):
            raise SyncAlreadyRunningError("A sync run is already in progress.")
        run_id = self._begin_run(
            trigger=trigger,
            dry_run=effective_dry_run,
            account_filter=account_filter,
            local_only=local_only,
        )
        return self._execute(
            run_id=run_id,
            dry_run=effective_dry_run,
            account_filter=account_filter,
            local_only=local_only,
        )

    def trigger_async(
        self,
        *,
        trigger: str = "manual",
        dry_run: Optional[bool] = None,
        account_filter: Optional[str] = None,
        local_only: bool = False,
    ) -> None:
        """Start a sync pass in a background daemon thread; raises if already running."""
        effective_dry_run = self.config.dry_run if dry_run is None else dry_run
        if not self._lock.acquire(blocking=False):
            raise SyncAlreadyRunningError("A sync run is already in progress.")

        run_id = self._begin_run(
            trigger=trigger,
            dry_run=effective_dry_run,
            account_filter=account_filter,
            local_only=local_only,
        )

        def _worker() -> None:
            try:
                self._execute(
                    run_id=run_id,
                    dry_run=effective_dry_run,
                    account_filter=account_filter,
                    local_only=local_only,
                )
            except Exception:
                # Already logged inside _execute
                pass

        thread = threading.Thread(target=_worker, name="sync-worker", daemon=True)
        thread.start()
