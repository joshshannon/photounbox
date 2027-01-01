"""Thread-safe sync coordinator shared by the cron scheduler, CLI, and Web UI."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from typing import Any, Callable, Optional

from .backup_db import BackupResult, create_db_backup
from .config import AppConfig
from .dedupe_db import DedupeDB, evaluate_account_freshness, should_send_stale_export_alert
from .drive_fetcher import GoogleDriveFetcher
from .dupe_scanner import DupeScanSummary, scan_library_for_dupes
from .edit_reconciler import EditReconcileSummary, reconcile_existing_edits
from .exif_writer import ExifToolWrapper
from .logging_utils import (
    RunFileLogHandler,
    RunProgressTracker,
    RunSummary,
    prune_old_run_logs,
    run_log_path,
)
from .notifier import NtfyNotifier
from .pipeline import SyncCancelledError, SyncPipeline

logger = logging.getLogger(__name__)

ALERT_STATE_FILENAME = ".alert_state.json"
DEFAULT_STORAGE_ALERT_COOLDOWN_SECONDS = 24 * 3600
DISK_WARNING_PERCENT = 80.0
DISK_CRITICAL_PERCENT = 92.0


class _AlertCooldownStore:
    """Persists storage/quota alert cooldown state in `/data/.alert_state.json` (mode 0600)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def load(self) -> dict[str, dict[str, str]]:
        with self._lock:
            if not self.path.is_file():
                return {}
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {}
            if not isinstance(raw, dict):
                return {}
            cleaned: dict[str, dict[str, str]] = {}
            for key, entry in raw.items():
                if (
                    isinstance(key, str)
                    and isinstance(entry, dict)
                    and isinstance(entry.get("level"), str)
                    and isinstance(entry.get("last_sent_at"), str)
                ):
                    cleaned[key] = {
                        "level": entry["level"],
                        "last_sent_at": entry["last_sent_at"],
                    }
            return cleaned

    def save(self, data: dict[str, dict[str, str]]) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".alert_state-",
                suffix=".tmp",
                dir=str(self.path.parent),
            )
            tmp_path = Path(tmp_name)
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, sort_keys=True, separators=(",", ":"))
                    fh.write("\n")
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
                os.replace(tmp_path, self.path)
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise


def _should_fire_threshold_alert(
    state: dict[str, dict[str, str]],
    key: str,
    level: str,
    *,
    now: datetime,
    cooldown_seconds: int,
) -> bool:
    """Return True if a warning/critical alert should fire now (new, escalated, or cooldown elapsed)."""
    prev = state.get(key)
    if prev is None:
        return True
    prev_level = prev.get("level")
    if prev_level != "critical" and level == "critical":
        return True
    raw_ts = prev.get("last_sent_at", "")
    if raw_ts.endswith("Z"):
        raw_ts = raw_ts[:-1] + "+00:00"
    try:
        prev_dt = datetime.fromisoformat(raw_ts)
        if prev_dt.tzinfo is None:
            prev_dt = prev_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return (now - prev_dt.astimezone(timezone.utc)).total_seconds() >= max(0, int(cooldown_seconds))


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
    force_resync: bool = False
    batch_filter: Optional[str] = None
    cancelling: bool = False
    progress: RunProgressTracker = field(default_factory=RunProgressTracker)


class SyncCoordinator:
    """Serializes pipeline runs across the cron daemon and Web UI requests."""

    def __init__(
        self,
        config: AppConfig,
        *,
        drive_fetcher_factory: Optional[Callable[[AppConfig], GoogleDriveFetcher]] = None,
        exiftool: Optional[ExifToolWrapper] = None,
        notifier: Optional[NtfyNotifier] = None,
    ) -> None:
        self.config = config
        self._drive_fetcher_factory = drive_fetcher_factory
        self._exiftool = exiftool
        self.notifier = notifier or NtfyNotifier.from_config(config)
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._active_run: Optional[ActiveRunInfo] = None
        self._active_log_handler: Optional[RunFileLogHandler] = None
        self.next_scheduled_run: Optional[str] = None
        self.next_scheduled_backup: Optional[str] = None

    @property
    def is_running(self) -> bool:
        return self._active_run is not None

    @property
    def active_run(self) -> Optional[ActiveRunInfo]:
        return self._active_run

    def reconcile_stale_runs(self) -> int:
        """Mark any orphaned 'running' sync_runs rows left over from a prior container process."""
        if not self.config.db_path.exists():
            return 0
        active_id = self._active_run.run_id if self._active_run else None
        try:
            with DedupeDB(self.config.db_path, token_encryption_key=self.config.token_encryption_key) as db:
                cleared = db.reconcile_stale_running_runs(
                    active_run_id=active_id,
                    status="interrupted",
                    reason="Interrupted by container restart",
                )
            if cleared:
                logger.warning(
                    "Marked %d orphaned 'running' sync_runs record(s) as interrupted on startup",
                    cleared,
                )
                self.notifier.notify_interrupted_runs(count=cleared)
            return cleared
        except Exception as exc:
            logger.warning("Could not reconcile stale sync_runs rows: %s", exc)
            return 0

    def request_cancel(self, *, run_id: Optional[int] = None) -> dict[str, object]:
        """Request cooperative cancellation of the active run and/or clear stale 'running' rows."""
        active = self._active_run
        cancelling_active = False
        cancelled_run_id: Optional[int] = None
        stale_cleared = 0

        if active is not None and (run_id is None or run_id == active.run_id):
            active.cancelling = True
            self._cancel_event.set()
            cancelling_active = True
            cancelled_run_id = active.run_id
            logger.warning(
                "Cancellation requested for active sync run (id=%s, dry_run=%s)",
                active.run_id,
                active.dry_run,
            )
            handler = self._active_log_handler
            if handler is not None:
                handler.write_direct(
                    logging.WARNING,
                    __name__,
                    f"Cancellation requested by user for sync run #{active.run_id}",
                )

        if self.config.db_path.exists():
            try:
                with DedupeDB(self.config.db_path, token_encryption_key=self.config.token_encryption_key) as db:
                    if run_id is not None:
                        if not cancelling_active:
                            if db.cancel_stale_run_by_id(run_id, reason="Cleared stale run by user"):
                                stale_cleared = 1
                                cancelled_run_id = run_id
                    else:
                        active_id = active.run_id if active is not None else None
                        stale_cleared = db.reconcile_stale_running_runs(
                            active_run_id=active_id,
                            status="cancelled",
                            reason="Cleared stale run by user",
                        )
            except Exception as exc:
                logger.warning("Could not update stale sync_runs during cancel: %s", exc)

        return {
            "cancelling": cancelling_active,
            "run_id": cancelled_run_id,
            "stale_cleared": stale_cleared,
        }

    def _begin_run(
        self,
        *,
        trigger: str,
        dry_run: bool,
        account_filter: Optional[str],
        local_only: bool,
        force_resync: bool = False,
        batch_filter: Optional[str] = None,
    ) -> Optional[int]:
        """Record run start synchronously while holding self._lock (before worker starts)."""
        run_id: Optional[int] = None
        if not dry_run or self.config.db_path.exists():
            try:
                self.config.data_dir.mkdir(parents=True, exist_ok=True)
                with DedupeDB(self.config.db_path, token_encryption_key=self.config.token_encryption_key) as db:
                    run_id = db.start_sync_run(
                        trigger=trigger,
                        dry_run=dry_run,
                        account_filter=account_filter,
                        local_only=local_only,
                    )
            except Exception as exc:
                logger.warning("Could not record sync_run start in SQLite: %s", exc)

        self._cancel_event.clear()
        self._active_run = ActiveRunInfo(
            run_id=run_id,
            trigger=trigger,
            dry_run=dry_run,
            account_filter=account_filter,
            local_only=local_only,
            started_at=datetime.now(timezone.utc).isoformat(),
            force_resync=force_resync,
            batch_filter=batch_filter,
            cancelling=False,
        )
        return run_id

    def _execute(
        self,
        *,
        run_id: Optional[int],
        dry_run: bool,
        account_filter: Optional[str],
        local_only: bool,
        force_resync: bool = False,
        batch_filter: Optional[str] = None,
    ) -> RunSummary:
        run_cfg = replace(self.config, dry_run=dry_run)
        fetcher = (
            self._drive_fetcher_factory(run_cfg)
            if self._drive_fetcher_factory is not None
            else GoogleDriveFetcher(run_cfg)
        )
        progress_tracker = self._active_run.progress if self._active_run else RunProgressTracker()
        trigger_name = self._active_run.trigger if self._active_run else "unknown"
        started_monotonic = time.monotonic()
        pipeline = SyncPipeline(
            run_cfg,
            drive_fetcher=fetcher,
            exiftool=self._exiftool,
            cancel_event=self._cancel_event,
            progress=progress_tracker,
            notifier=self.notifier,
            trigger=trigger_name,
            run_id=run_id,
        )

        root_logger = logging.getLogger()
        pkg_logger = logging.getLogger("photounbox")
        configured_level = getattr(logging, self.config.log_level.upper(), logging.INFO)
        if pkg_logger.getEffectiveLevel() > configured_level:
            pkg_logger.setLevel(configured_level)
        run_handler: Optional[RunFileLogHandler] = None
        if run_id is not None:
            try:
                log_file = run_log_path(self.config.run_logs_dir, run_id)
                run_handler = RunFileLogHandler(
                    log_file,
                    thread_id=threading.get_ident(),
                    thread_name_prefix=f"sync-run-{run_id}-",
                )
                root_logger.addHandler(run_handler)
                self._active_log_handler = run_handler
            except Exception as exc:
                logger.warning("Could not open per-run log file for run #%s: %s", run_id, exc)
                run_handler = None

        try:
            active_info = self._active_run
            logger.info(
                "Starting sync run #%s (trigger=%s, dry_run=%s, local_only=%s, account=%s, force_resync=%s, batch=%s)",
                run_id if run_id is not None else "ad-hoc",
                active_info.trigger if active_info else "unknown",
                dry_run,
                local_only,
                account_filter or "all",
                force_resync,
                batch_filter or "all",
            )
            summary = pipeline.run(
                account_filter=account_filter,
                local_only=local_only,
                force_resync=force_resync,
                batch_filter=batch_filter,
            )
            if summary.total_errors > 0:
                final_status = "completed_with_errors"
            elif summary.total_batches_processed > 0:
                final_status = "completed"
            elif summary.total_batches_skipped > 0:
                final_status = "up_to_date"
            else:
                final_status = "skipped"
            summary_dict = summary.to_dict()
            if run_id is not None:
                with DedupeDB(self.config.db_path, token_encryption_key=self.config.token_encryption_key) as db:
                    db.finish_sync_run(
                        run_id,
                        status=final_status,
                        summary=summary_dict,
                    )
            logger.info("Finished sync run #%s with status=%s", run_id, final_status)
            self.notifier.notify_sync_finished(
                run_id=run_id,
                trigger=trigger_name,
                dry_run=dry_run,
                status=final_status,
                summary=summary_dict,
                duration_seconds=time.monotonic() - started_monotonic,
                failure_details=summary.collect_failure_details(),
            )
            if not dry_run:
                if not local_only:
                    self.check_stale_account_exports(account_filter=account_filter)
                self.check_storage_and_quota_alerts(
                    account_filter=account_filter,
                    local_only=local_only,
                    fetcher=fetcher,
                )
            return summary
        except SyncCancelledError as exc:
            logger.warning("Sync run %s cancelled cleanly: %s", run_id, exc)
            cancelled_summary = progress_tracker.snapshot_summary()
            if run_id is not None:
                try:
                    with DedupeDB(self.config.db_path, token_encryption_key=self.config.token_encryption_key) as db:
                        db.finish_sync_run(
                            run_id,
                            status="cancelled",
                            summary=cancelled_summary,
                            error_message="Cancelled by user",
                        )
                except Exception:
                    pass
            self.notifier.notify_sync_finished(
                run_id=run_id,
                trigger=trigger_name,
                dry_run=dry_run,
                status="cancelled",
                summary=cancelled_summary,
                duration_seconds=time.monotonic() - started_monotonic,
                error_message="Cancelled by user",
            )
            return RunSummary()
        except Exception as exc:
            logger.exception("Sync run failed unexpectedly: %s", exc)
            failed_summary = progress_tracker.snapshot_summary()
            if run_id is not None:
                try:
                    with DedupeDB(self.config.db_path, token_encryption_key=self.config.token_encryption_key) as db:
                        db.finish_sync_run(
                            run_id,
                            status="failed",
                            summary=failed_summary,
                            error_message=str(exc),
                        )
                except Exception:
                    pass
            self.notifier.notify_sync_finished(
                run_id=run_id,
                trigger=trigger_name,
                dry_run=dry_run,
                status="failed",
                summary=failed_summary,
                duration_seconds=time.monotonic() - started_monotonic,
                error_message=str(exc),
            )
            raise
        finally:
            if run_handler is not None:
                self._active_log_handler = None
                root_logger.removeHandler(run_handler)
                try:
                    run_handler.flush()
                    run_handler.close()
                except Exception:
                    pass
            try:
                pruned = prune_old_run_logs(
                    self.config.run_logs_dir,
                    self.config.run_log_retention_days,
                )
                if pruned:
                    logger.info(
                        "Pruned %d expired per-run log file(s) older than %d day(s)",
                        pruned,
                        self.config.run_log_retention_days,
                    )
            except Exception:
                pass
            self._cancel_event.clear()
            self._active_run = None
            self._lock.release()

    def check_stale_account_exports(
        self,
        *,
        account_filter: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> list[str]:
        """Check enabled accounts for overdue Takeout exports and emit per-account Ntfy reminders."""
        threshold = self.config.stale_export_alert_days
        if threshold <= 0 or not self.config.db_path.exists():
            return []

        now = now_utc or datetime.now(timezone.utc)
        alerted_accounts: list[str] = []
        try:
            with DedupeDB(self.config.db_path, token_encryption_key=self.config.token_encryption_key) as db:
                latest_exports = db.get_latest_export_timestamps()
                for acc in db.list_accounts(enabled_only=True):
                    if account_filter and acc.name != account_filter:
                        continue
                    freshness = evaluate_account_freshness(
                        acc,
                        latest_exports.get(acc.name),
                        threshold_days=threshold,
                        now_utc=now,
                    )
                    if not should_send_stale_export_alert(acc, freshness):
                        continue
                    days_since = freshness.days_since_export or threshold
                    logger.warning(
                        "Account %s has not received a Takeout export in %d day(s) (threshold=%d)",
                        acc.name,
                        days_since,
                        threshold,
                    )
                    if self.notifier.notify_account_stale_export(
                        account_name=acc.name,
                        days_since_export=days_since,
                        threshold_days=threshold,
                        last_export_at=freshness.last_export_at,
                        email=acc.email,
                    ):
                        alerted_accounts.append(acc.name)
        except Exception as exc:
            logger.warning("Could not evaluate stale Takeout exports: %s", exc)
        return alerted_accounts

    def check_storage_and_quota_alerts(
        self,
        *,
        account_filter: Optional[str] = None,
        local_only: bool = False,
        fetcher: Optional[GoogleDriveFetcher] = None,
        now_utc: Optional[datetime] = None,
        cooldown_seconds: int = DEFAULT_STORAGE_ALERT_COOLDOWN_SECONDS,
    ) -> list[str]:
        """Check local volume disk usage and Google Drive quotas, sending cooldown-guarded alerts."""
        if not self.notifier.enabled:
            return []

        now = now_utc or datetime.now(timezone.utc)
        store = _AlertCooldownStore(self.config.data_dir / ALERT_STATE_FILENAME)
        state = store.load()
        state_dirty = False
        fired_keys: list[str] = []

        # 1. Local volumes (deduplicated by filesystem st_dev so shared disks fire once)
        volume_specs = (
            ("Photos", self.config.photos_dir),
            ("Staging", self.config.staging_dir),
            ("Dupes Review", self.config.dupes_review_dir),
            ("Data", self.config.data_dir),
            ("Backups", self.config.backup_dir),
        )
        by_device: dict[str, dict[str, Any]] = {}
        for label, vol_path in volume_specs:
            probe = vol_path
            while not probe.exists() and probe.parent != probe:
                probe = probe.parent
            if not probe.exists():
                continue
            try:
                dev_id = str(os.stat(probe).st_dev)
                usage = shutil.disk_usage(probe)
            except OSError:
                continue
            if usage.total <= 0:
                continue
            entry = by_device.get(dev_id)
            if entry is None:
                used_pct = round(min(100.0, (usage.used / usage.total) * 100.0), 1)
                if used_pct >= DISK_CRITICAL_PERCENT:
                    level = "critical"
                elif used_pct >= DISK_WARNING_PERCENT:
                    level = "warning"
                else:
                    level = "ok"
                by_device[dev_id] = {
                    "labels": [label],
                    "used_percent": used_pct,
                    "free_bytes": usage.free,
                    "total_bytes": usage.total,
                    "status": level,
                }
            else:
                entry["labels"].append(label)

        for dev_id, info in by_device.items():
            alert_key = f"disk:{dev_id}"
            level = info["status"]
            if level not in ("warning", "critical"):
                if alert_key in state:
                    del state[alert_key]
                    state_dirty = True
                continue
            if not _should_fire_threshold_alert(
                state, alert_key, level, now=now, cooldown_seconds=cooldown_seconds
            ):
                continue
            logger.warning(
                "Local storage %s (%s) at %.1f%% used (status=%s)",
                ", ".join(info["labels"]),
                alert_key,
                info["used_percent"],
                level,
            )
            if self.notifier.notify_disk_space_warning(
                volume_labels=info["labels"],
                used_percent=info["used_percent"],
                free_bytes=info["free_bytes"],
                total_bytes=info["total_bytes"],
                status=level,
            ):
                state[alert_key] = {"level": level, "last_sent_at": now.isoformat()}
                state_dirty = True
                fired_keys.append(alert_key)

        # 2. Google Drive storage quotas for healthy enabled accounts
        if not local_only and self.config.oauth_configured and self.config.db_path.exists():
            drive_fetcher = fetcher
            if drive_fetcher is None:
                drive_fetcher = (
                    self._drive_fetcher_factory(self.config)
                    if self._drive_fetcher_factory is not None
                    else GoogleDriveFetcher(self.config)
                )
            try:
                with DedupeDB(
                    self.config.db_path, token_encryption_key=self.config.token_encryption_key
                ) as db:
                    for acc in db.list_accounts(enabled_only=True):
                        if account_filter and acc.name != account_filter:
                            continue
                        if acc.status == "needs_reauth" or acc.token_decryption_error:
                            continue
                        try:
                            quota = drive_fetcher.get_account_quota(acc, db=db)
                        except Exception as exc:
                            logger.debug(
                                "Skipping Drive quota alert check for %s: %s", acc.name, exc
                            )
                            continue
                        alert_key = f"drive:{acc.name}"
                        level = str(quota.get("status") or "unknown")
                        if level not in ("warning", "critical"):
                            if alert_key in state:
                                del state[alert_key]
                                state_dirty = True
                            continue
                        if not _should_fire_threshold_alert(
                            state, alert_key, level, now=now, cooldown_seconds=cooldown_seconds
                        ):
                            continue
                        used_pct = float(quota.get("used_percent") or 0.0)
                        free_bytes = int(quota.get("free_bytes") or 0)
                        limit_bytes = int(quota.get("limit_bytes") or 0)
                        logger.warning(
                            "Google Drive quota for %s at %.1f%% used (status=%s)",
                            acc.name,
                            used_pct,
                            level,
                        )
                        if self.notifier.notify_drive_quota_warning(
                            account_name=acc.name,
                            used_percent=used_pct,
                            free_bytes=free_bytes,
                            limit_bytes=limit_bytes,
                            status=level,
                            email=acc.email,
                        ):
                            state[alert_key] = {"level": level, "last_sent_at": now.isoformat()}
                            state_dirty = True
                            fired_keys.append(alert_key)
            except Exception as exc:
                logger.warning("Could not evaluate Google Drive quota alerts: %s", exc)

        if state_dirty:
            try:
                store.save(state)
            except OSError as exc:
                logger.warning("Could not persist alert cooldown state: %s", exc)

        return fired_keys

    def run_db_backup(self, *, notify_on_failure: bool = False) -> BackupResult:
        """Create an online SQLite hot backup in BACKUP_DIR and enforce retention."""
        try:
            return create_db_backup(
                self.config.db_path,
                self.config.backup_dir,
                retention_count=self.config.backup_retention_count,
            )
        except Exception as exc:
            if notify_on_failure:
                self.notifier.notify_backup_failed(
                    error_message=str(exc),
                    backup_dir=str(self.config.backup_dir),
                )
            raise

    def run_reconcile_edits(self, *, dry_run: bool = False) -> EditReconcileSummary:
        """Acquire the sync lock and run retroactive Google Photos edit reconciliation."""
        if not self._lock.acquire(blocking=False):
            raise SyncAlreadyRunningError("Cannot reconcile edits while a sync run is in progress.")
        try:
            return reconcile_existing_edits(
                self.config,
                dry_run=dry_run,
                exiftool=self._exiftool,
            )
        finally:
            self._lock.release()

    def run_scan_dupes(
        self,
        *,
        threshold: Optional[int] = None,
        window_seconds: Optional[int] = None,
        account: Optional[str] = None,
        dry_run: bool = False,
        recompute_missing: bool = False,
        respect_ignored: bool = True,
        include_edited: Optional[bool] = None,
    ) -> DupeScanSummary:
        """Acquire the sync lock and scan active /photos/ for perceptual duplicates & bursts."""
        if not self._lock.acquire(blocking=False):
            raise SyncAlreadyRunningError("Cannot scan for duplicates while a sync run is in progress.")
        try:
            return scan_library_for_dupes(
                self.config,
                threshold=threshold,
                window_seconds=window_seconds,
                account=account,
                dry_run=dry_run,
                recompute_missing=recompute_missing,
                respect_ignored=respect_ignored,
                include_edited=include_edited,
                exiftool=self._exiftool,
            )
        finally:
            self._lock.release()

    def run_blocking(
        self,
        *,
        trigger: str = "cron",
        dry_run: Optional[bool] = None,
        account_filter: Optional[str] = None,
        local_only: bool = False,
        force_resync: bool = False,
        batch_filter: Optional[str] = None,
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
            force_resync=force_resync,
            batch_filter=batch_filter,
        )
        return self._execute(
            run_id=run_id,
            dry_run=effective_dry_run,
            account_filter=account_filter,
            local_only=local_only,
            force_resync=force_resync,
            batch_filter=batch_filter,
        )

    def trigger_async(
        self,
        *,
        trigger: str = "manual",
        dry_run: Optional[bool] = None,
        account_filter: Optional[str] = None,
        local_only: bool = False,
        force_resync: bool = False,
        batch_filter: Optional[str] = None,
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
            force_resync=force_resync,
            batch_filter=batch_filter,
        )

        def _worker() -> None:
            try:
                self._execute(
                    run_id=run_id,
                    dry_run=effective_dry_run,
                    account_filter=account_filter,
                    local_only=local_only,
                    force_resync=force_resync,
                    batch_filter=batch_filter,
                )
            except Exception:
                # Already logged inside _execute
                pass

        thread = threading.Thread(target=_worker, name="sync-worker", daemon=True)
        thread.start()
