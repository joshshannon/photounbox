"""Structured logging, in-memory log buffer for Web UI, and summary reporting."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
import json
import logging
from pathlib import Path
import sys
import threading
import time
from typing import Any, Optional, Sequence

LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"
LOG_DATEFMT = "%Y-%m-%dT%H:%M:%S%z"


class RingBufferLogHandler(logging.Handler):
    """Thread-safe ring buffer capturing recent formatted log lines for the Web UI."""

    def __init__(self, max_entries: int = 300) -> None:
        super().__init__()
        self._buf: deque[str] = deque(maxlen=max_entries)
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:
            return
        with self._lock:
            self._buf.append(line)

    def get_lines(self, limit: int = 150) -> list[str]:
        with self._lock:
            if limit <= 0:
                return []
            return list(self._buf)[-limit:]


class _ThreadFilter(logging.Filter):
    """Allow log records emitted from the run worker thread or its child worker pool threads."""

    def __init__(self, thread_id: int, thread_name_prefix: Optional[str] = None) -> None:
        super().__init__()
        self.thread_id = thread_id
        self.thread_name_prefix = thread_name_prefix or ""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.thread == self.thread_id:
            return True
        if self.thread_name_prefix and (record.threadName or "").startswith(
            self.thread_name_prefix
        ):
            return True
        return False


class RunFileLogHandler(logging.FileHandler):
    """Writes log lines from a single sync run (and its worker pool) to /data/logs/run-<id>.log."""

    def __init__(
        self,
        log_path: Path,
        *,
        thread_id: int,
        thread_name_prefix: Optional[str] = None,
    ) -> None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(str(log_path), mode="a", encoding="utf-8")
        self.thread_id = thread_id
        self.thread_name_prefix = thread_name_prefix or ""
        self.setFormatter(logging.Formatter(fmt=LOG_FORMAT, datefmt=LOG_DATEFMT))
        self.addFilter(_ThreadFilter(thread_id, thread_name_prefix=thread_name_prefix))

    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        try:
            self.flush()
        except Exception:
            pass

    def write_direct(self, level: int, logger_name: str, message: str) -> None:
        """Append a cross-thread event (such as user cancellation) directly to this run's log."""
        rec = logging.LogRecord(
            name=logger_name,
            level=level,
            pathname=__file__,
            lineno=0,
            msg=message,
            args=(),
            exc_info=None,
        )
        rec.thread = self.thread_id
        self.handle(rec)


def run_log_path(logs_dir: Path, run_id: int) -> Path:
    """Return the canonical log file path for a given sync_runs.id."""
    return logs_dir / f"run-{int(run_id)}.log"


def prune_old_run_logs(
    logs_dir: Path,
    retention_days: int,
    *,
    active_run_id: Optional[int] = None,
    now: Optional[float] = None,
) -> int:
    """Delete /data/logs/run-*.log files older than `retention_days` (0 disables pruning)."""
    if retention_days <= 0 or not logs_dir.is_dir():
        return 0
    cutoff = (time.time() if now is None else now) - (retention_days * 86400)
    active_name = f"run-{int(active_run_id)}.log" if active_run_id is not None else None
    deleted = 0
    for path in logs_dir.glob("run-*.log"):
        if not path.is_file() or (active_name and path.name == active_name):
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                deleted += 1
        except OSError:
            continue
    return deleted


def read_run_log(
    log_path: Path,
    *,
    max_bytes: int = 512 * 1024,
) -> tuple[str, int, bool]:
    """Read a run log file safely, tailing up to `max_bytes` if oversized.

    Returns (text, total_size_bytes, truncated).
    """
    total_size = log_path.stat().st_size
    if max_bytes > 0 and total_size > max_bytes:
        with log_path.open("rb") as fh:
            fh.seek(total_size - max_bytes)
            raw = fh.read()
        text = raw.decode("utf-8", errors="replace")
        if "\n" in text:
            text = text.split("\n", 1)[1]
        return text, total_size, True
    raw = log_path.read_bytes()
    return raw.decode("utf-8", errors="replace"), total_size, False


_LOG_BUFFER = RingBufferLogHandler(max_entries=400)


def get_recent_logs(limit: int = 150) -> list[str]:
    """Return up to `limit` recent log lines captured from the root logger."""
    return _LOG_BUFFER.get_lines(limit)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger for clean container stdout + Web UI ring buffer."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format=LOG_FORMAT,
        datefmt=LOG_DATEFMT,
        stream=sys.stdout,
        force=True,
    )
    _LOG_BUFFER.setFormatter(logging.Formatter(fmt=LOG_FORMAT, datefmt=LOG_DATEFMT))
    root = logging.getLogger()
    if _LOG_BUFFER not in root.handlers:
        root.addHandler(_LOG_BUFFER)
    # Reduce noisy Google API discovery cache warnings
    logging.getLogger("googleapiclient.discovery_cache").setLevel(logging.ERROR)


@dataclass
class BatchSummary:
    """Structured metrics for a single (account, batch_id) run."""

    account: str
    batch_id: str
    total_files: int = 0
    new_imported: int = 0
    restored_missing: int = 0
    metadata_merged: int = 0
    metadata_warnings: int = 0
    gps_written: int = 0
    exact_dupes_skipped_same_account: int = 0
    exact_dupes_skipped_cross_account: int = 0
    phash_dupes_quarantined: int = 0
    phash_upgrades_replaced: int = 0
    edits_superseded_skipped: int = 0
    edits_upgraded_replaced: int = 0
    trashed_skipped: int = 0
    trashed_removed: int = 0
    errors: int = 0
    unmatched_json: int = 0
    failure_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if not data.get("failure_reason"):
            data.pop("failure_reason", None)
        return data

    def log(self, logger: logging.Logger, *, dry_run: bool = False) -> None:
        prefix = "[DRY-RUN] " if dry_run else ""
        logger.info("%sBATCH_SUMMARY %s", prefix, json.dumps(self.to_dict(), sort_keys=False))


@dataclass
class AccountSummary:
    """Aggregated metrics across all batches for one account."""

    account: str
    batches_processed: int = 0
    batches_skipped: int = 0
    total_files: int = 0
    new_imported: int = 0
    restored_missing: int = 0
    metadata_merged: int = 0
    metadata_warnings: int = 0
    gps_written: int = 0
    exact_dupes_skipped_same_account: int = 0
    exact_dupes_skipped_cross_account: int = 0
    phash_dupes_quarantined: int = 0
    phash_upgrades_replaced: int = 0
    edits_superseded_skipped: int = 0
    edits_upgraded_replaced: int = 0
    trashed_skipped: int = 0
    trashed_removed: int = 0
    errors: int = 0
    unmatched_json: int = 0
    batch_summaries: list[BatchSummary] = field(default_factory=list)
    failed_reason: str | None = None
    failure_details: list[str] = field(default_factory=list)

    def add_batch(self, batch: BatchSummary) -> None:
        self.batches_processed += 1
        self.total_files += batch.total_files
        self.new_imported += batch.new_imported
        self.restored_missing += batch.restored_missing
        self.metadata_merged += batch.metadata_merged
        self.metadata_warnings += batch.metadata_warnings
        self.gps_written += batch.gps_written
        self.exact_dupes_skipped_same_account += batch.exact_dupes_skipped_same_account
        self.exact_dupes_skipped_cross_account += batch.exact_dupes_skipped_cross_account
        self.phash_dupes_quarantined += batch.phash_dupes_quarantined
        self.phash_upgrades_replaced += batch.phash_upgrades_replaced
        self.edits_superseded_skipped += batch.edits_superseded_skipped
        self.edits_upgraded_replaced += batch.edits_upgraded_replaced
        self.trashed_skipped += batch.trashed_skipped
        self.trashed_removed += batch.trashed_removed
        self.errors += batch.errors
        self.unmatched_json += batch.unmatched_json
        if batch.failure_reason:
            self.failure_details.append(f"{batch.batch_id}: {batch.failure_reason}")
        self.batch_summaries.append(batch)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "account": self.account,
            "batches_processed": self.batches_processed,
            "batches_skipped": self.batches_skipped,
            "total_files": self.total_files,
            "new_imported": self.new_imported,
            "restored_missing": self.restored_missing,
            "metadata_merged": self.metadata_merged,
            "metadata_warnings": self.metadata_warnings,
            "gps_written": self.gps_written,
            "exact_dupes_skipped_same_account": self.exact_dupes_skipped_same_account,
            "exact_dupes_skipped_cross_account": self.exact_dupes_skipped_cross_account,
            "phash_dupes_quarantined": self.phash_dupes_quarantined,
            "phash_upgrades_replaced": self.phash_upgrades_replaced,
            "edits_superseded_skipped": self.edits_superseded_skipped,
            "edits_upgraded_replaced": self.edits_upgraded_replaced,
            "trashed_skipped": self.trashed_skipped,
            "trashed_removed": self.trashed_removed,
            "errors": self.errors,
            "unmatched_json": self.unmatched_json,
        }
        if self.failed_reason:
            data["failed_reason"] = self.failed_reason
        return data

    def log(self, logger: logging.Logger, *, dry_run: bool = False) -> None:
        prefix = "[DRY-RUN] " if dry_run else ""
        logger.info("%sACCOUNT_SUMMARY %s", prefix, json.dumps(self.to_dict(), sort_keys=False))


@dataclass
class RunSummary:
    """Combined summary across all accounts in a pipeline run."""

    accounts: dict[str, AccountSummary] = field(default_factory=dict)

    def get_or_create_account(self, account: str) -> AccountSummary:
        if account not in self.accounts:
            self.accounts[account] = AccountSummary(account=account)
        return self.accounts[account]

    @property
    def total_errors(self) -> int:
        return sum(acc.errors for acc in self.accounts.values())

    @property
    def total_batches_processed(self) -> int:
        return sum(acc.batches_processed for acc in self.accounts.values())

    @property
    def total_batches_skipped(self) -> int:
        return sum(acc.batches_skipped for acc in self.accounts.values())

    def collect_failure_details(self) -> list[str]:
        details: list[str] = []
        for acc in self.accounts.values():
            if acc.failed_reason:
                entry = f"{acc.account}: {acc.failed_reason}"
                if entry not in details:
                    details.append(entry)
            for item in acc.failure_details:
                entry = f"{acc.account}: {item}"
                if entry not in details:
                    details.append(entry)
        return details

    def to_dict(self) -> dict[str, Any]:
        return {
            "accounts_count": len(self.accounts),
            "batches_processed": self.total_batches_processed,
            "batches_skipped": self.total_batches_skipped,
            "total_files": sum(a.total_files for a in self.accounts.values()),
            "new_imported": sum(a.new_imported for a in self.accounts.values()),
            "restored_missing": sum(a.restored_missing for a in self.accounts.values()),
            "metadata_merged": sum(a.metadata_merged for a in self.accounts.values()),
            "metadata_warnings": sum(a.metadata_warnings for a in self.accounts.values()),
            "gps_written": sum(a.gps_written for a in self.accounts.values()),
            "exact_dupes_skipped_same_account": sum(
                a.exact_dupes_skipped_same_account for a in self.accounts.values()
            ),
            "exact_dupes_skipped_cross_account": sum(
                a.exact_dupes_skipped_cross_account for a in self.accounts.values()
            ),
            "phash_dupes_quarantined": sum(
                a.phash_dupes_quarantined for a in self.accounts.values()
            ),
            "phash_upgrades_replaced": sum(
                a.phash_upgrades_replaced for a in self.accounts.values()
            ),
            "edits_superseded_skipped": sum(
                a.edits_superseded_skipped for a in self.accounts.values()
            ),
            "edits_upgraded_replaced": sum(
                a.edits_upgraded_replaced for a in self.accounts.values()
            ),
            "trashed_skipped": sum(a.trashed_skipped for a in self.accounts.values()),
            "trashed_removed": sum(a.trashed_removed for a in self.accounts.values()),
            "errors": self.total_errors,
            "unmatched_json": sum(a.unmatched_json for a in self.accounts.values()),
        }

    def log(self, logger: logging.Logger, *, dry_run: bool = False) -> None:
        prefix = "[DRY-RUN] " if dry_run else ""
        logger.info("%sCOMBINED_SUMMARY %s", prefix, json.dumps(self.to_dict(), sort_keys=False))


@dataclass
class _TransferStageState:
    """Thread-unsafe internal tracker for one concurrent transfer stage (caller holds lock)."""

    items_total: int = 0
    part_bytes: dict[str, int] = field(default_factory=dict)
    part_totals: dict[str, int] = field(default_factory=dict)
    active_parts: list[str] = field(default_factory=list)
    completed_parts: set[str] = field(default_factory=set)
    reused_parts: set[str] = field(default_factory=set)
    started_at: Optional[float] = None
    samples: deque[tuple[float, int]] = field(default_factory=deque)
    completed: bool = False
    detail: Optional[str] = None

    @property
    def bytes_done(self) -> int:
        return sum(self.part_bytes.values())

    @property
    def bytes_total(self) -> int:
        return sum(self.part_totals.values())

    @property
    def active_transfer_bytes(self) -> int:
        return sum(v for k, v in self.part_bytes.items() if k not in self.reused_parts)

    @property
    def status(self) -> str:
        if self.completed or (self.items_total > 0 and len(self.completed_parts) >= self.items_total):
            return "completed"
        if self.active_parts or self.completed_parts:
            return "active"
        return "waiting"

    @property
    def percent(self) -> Optional[float]:
        if self.status == "completed":
            return 100.0
        total = self.bytes_total
        if total > 0:
            return round(max(0.0, min(100.0, (self.bytes_done / total) * 100.0)), 1)
        if self.items_total > 0:
            return round(
                max(0.0, min(100.0, (len(self.completed_parts) / self.items_total) * 100.0)),
                1,
            )
        return None

    def record_sample(self, now: float) -> None:
        transferred = self.active_transfer_bytes
        if self.started_at is None:
            self.started_at = now
        if self.samples and (now - self.samples[-1][0]) < 0.2:
            self.samples[-1] = (now, transferred)
        else:
            self.samples.append((now, transferred))
        cutoff = now - 8.0
        while len(self.samples) > 2 and self.samples[1][0] < cutoff:
            self.samples.popleft()

    def speed_bps(self, now: float) -> Optional[float]:
        if self.status != "active" or not self.active_parts:
            return None
        cutoff = now - 8.0
        while len(self.samples) > 2 and self.samples[1][0] < cutoff:
            self.samples.popleft()
        if len(self.samples) >= 2:
            dt = self.samples[-1][0] - self.samples[0][0]
            db = self.samples[-1][1] - self.samples[0][1]
            if dt >= 0.35 and db > 0:
                return round(db / dt, 1)
        if self.started_at is not None:
            dt = now - self.started_at
            transferred = self.active_transfer_bytes
            if dt >= 0.35 and transferred > 0:
                return round(transferred / dt, 1)
        return None

    def to_dict(self, now: float) -> dict[str, Any]:
        return {
            "status": self.status,
            "items_done": len(self.completed_parts),
            "items_total": self.items_total,
            "active_count": len(self.active_parts),
            "active_items": list(self.active_parts),
            "bytes_done": self.bytes_done,
            "bytes_total": self.bytes_total,
            "percent": self.percent,
            "speed_bps": self.speed_bps(now),
            "detail": self.detail,
        }


class RunProgressTracker:
    """Thread-safe live progress and running-totals tracker for an active sync run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._phase: str = "starting"
        self._account: Optional[str] = None
        self._batch_id: Optional[str] = None
        self._batch_index: int = 0
        self._total_batches: int = 0
        self._current_item: Optional[str] = None
        self._items_done: int = 0
        self._items_total: int = 0
        self._bytes_done: int = 0
        self._bytes_total: int = 0
        self._percent: Optional[float] = None
        self._detail: Optional[str] = "Starting sync run..."
        self._run_summary: Optional[RunSummary] = None
        self._active_batch_summary: Optional[BatchSummary] = None
        self._download_stage: Optional[_TransferStageState] = None
        self._extract_stage: Optional[_TransferStageState] = None

    def bind_run_summary(self, run_summary: RunSummary) -> None:
        with self._lock:
            self._run_summary = run_summary

    def set_active_batch(
        self,
        batch_summary: Optional[BatchSummary],
        *,
        account: Optional[str] = None,
        batch_id: Optional[str] = None,
        batch_index: Optional[int] = None,
        total_batches: Optional[int] = None,
    ) -> None:
        with self._lock:
            self._active_batch_summary = batch_summary
            if account is not None:
                self._account = account
            if batch_id is not None:
                self._batch_id = batch_id
            if batch_index is not None:
                self._batch_index = batch_index
            if total_batches is not None:
                self._total_batches = total_batches

    def commit_active_batch(self, acc_summary: AccountSummary, batch_summary: BatchSummary) -> None:
        """Atomically fold `batch_summary` into `acc_summary` and clear the in-flight slot."""
        with self._lock:
            acc_summary.add_batch(batch_summary)
            if self._active_batch_summary is batch_summary:
                self._active_batch_summary = None

    def set_phase(
        self,
        phase: str,
        *,
        account: Optional[str] = None,
        batch_id: Optional[str] = None,
        batch_index: Optional[int] = None,
        total_batches: Optional[int] = None,
        current_item: Optional[str] = None,
        items_done: int = 0,
        items_total: int = 0,
        bytes_done: int = 0,
        bytes_total: int = 0,
        percent: Optional[float] = None,
        detail: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._phase = phase
            if account is not None:
                self._account = account
            if batch_id is not None:
                self._batch_id = batch_id
            if batch_index is not None:
                self._batch_index = batch_index
            if total_batches is not None:
                self._total_batches = total_batches
            self._current_item = current_item
            self._items_done = max(0, items_done)
            self._items_total = max(0, items_total)
            self._bytes_done = max(0, bytes_done)
            self._bytes_total = max(0, bytes_total)
            self._percent = None if percent is None else round(max(0.0, min(100.0, percent)), 1)
            self._detail = detail
            self._download_stage = None
            self._extract_stage = None

    def _sync_stage_summary_locked(self) -> None:
        dl = self._download_stage
        ex = self._extract_stage
        if dl is not None and ex is not None:
            dl_status = dl.status
            ex_status = ex.status
            dl_pct = dl.percent if dl.percent is not None else 0.0
            ex_pct = ex.percent if ex.percent is not None else 0.0
            if dl_status == "completed" and ex_status != "completed":
                self._phase = "extracting"
                self._percent = round(max(0.0, min(100.0, ex_pct)), 1)
            elif ex_status == "waiting" and dl_status != "completed":
                self._phase = "downloading"
                self._percent = round(max(0.0, min(100.0, dl_pct)), 1)
            else:
                self._phase = "downloading_and_extracting"
                self._percent = round(max(0.0, min(100.0, (dl_pct + ex_pct) / 2.0)), 1)
            self._items_done = len(ex.completed_parts)
            self._items_total = ex.items_total
            self._bytes_done = dl.bytes_done + ex.bytes_done
            self._bytes_total = dl.bytes_total + ex.bytes_total
            active_all = dl.active_parts + [p for p in ex.active_parts if p not in dl.active_parts]
            self._current_item = active_all[0] if active_all else self._current_item
        elif dl is not None:
            self._phase = "downloading"
            self._percent = dl.percent
            self._items_done = len(dl.completed_parts)
            self._items_total = dl.items_total
            self._bytes_done = dl.bytes_done
            self._bytes_total = dl.bytes_total
            self._current_item = dl.active_parts[0] if dl.active_parts else self._current_item
        elif ex is not None:
            self._phase = "extracting"
            self._percent = ex.percent
            self._items_done = len(ex.completed_parts)
            self._items_total = ex.items_total
            self._bytes_done = ex.bytes_done
            self._bytes_total = ex.bytes_total
            self._current_item = ex.active_parts[0] if ex.active_parts else self._current_item

    def begin_pipeline_transfer(
        self,
        *,
        parts: Sequence[tuple[str, int]],
        has_downloads: bool,
        has_extraction: bool = True,
        detail: Optional[str] = None,
    ) -> None:
        """Initialize single- or dual-stage concurrent progress tracking for a batch."""
        part_totals = {name: max(0, int(size)) for name, size in parts}
        count = len(parts)
        with self._lock:
            self._download_stage = (
                _TransferStageState(
                    items_total=count,
                    part_totals=dict(part_totals),
                    detail=f"Downloading {count} archive part(s)...",
                )
                if has_downloads
                else None
            )
            self._extract_stage = (
                _TransferStageState(
                    items_total=count,
                    part_totals=dict(part_totals),
                    detail=(
                        "Waiting for first archive..."
                        if has_downloads
                        else f"Extracting {count} archive(s)..."
                    ),
                )
                if has_extraction
                else None
            )
            self._current_item = parts[0][0] if parts else None
            self._detail = detail
            self._sync_stage_summary_locked()

    def update_stage_part(
        self,
        stage: str,
        part_name: str,
        *,
        bytes_done: Optional[int] = None,
        bytes_total: Optional[int] = None,
        active: Optional[bool] = None,
        completed: bool = False,
        reused: bool = False,
        detail: Optional[str] = None,
    ) -> None:
        """Thread-safely update byte/part progress for one concurrent worker."""
        now = time.monotonic()
        with self._lock:
            target = (
                self._download_stage
                if stage == "downloading"
                else self._extract_stage
                if stage == "extracting"
                else None
            )
            if target is None:
                return
            if bytes_total is not None:
                target.part_totals[part_name] = max(0, int(bytes_total))
            if reused:
                target.reused_parts.add(part_name)
            if bytes_done is not None:
                capped = max(0, int(bytes_done))
                known_total = target.part_totals.get(part_name, 0)
                if known_total > 0:
                    capped = min(known_total, capped)
                target.part_bytes[part_name] = capped
            if active is True:
                if part_name not in target.active_parts:
                    target.active_parts.append(part_name)
                if not reused:
                    target.record_sample(now)
            elif active is False:
                if part_name in target.active_parts:
                    target.active_parts.remove(part_name)
            if completed:
                if part_name in target.active_parts:
                    target.active_parts.remove(part_name)
                target.completed_parts.add(part_name)
                if bytes_done is None and part_name in target.part_totals:
                    target.part_bytes[part_name] = target.part_totals[part_name]
                if not reused:
                    target.record_sample(now)
            elif not reused and bytes_done is not None:
                target.record_sample(now)
            if detail is not None:
                target.detail = detail
            self._sync_stage_summary_locked()

    def complete_stage(self, stage: str, *, detail: Optional[str] = None) -> None:
        """Mark a pipeline stage as fully completed."""
        with self._lock:
            target = (
                self._download_stage
                if stage == "downloading"
                else self._extract_stage
                if stage == "extracting"
                else None
            )
            if target is None:
                return
            target.completed = True
            target.active_parts.clear()
            if detail is not None:
                target.detail = detail
            self._sync_stage_summary_locked()

    def update_transfer(
        self,
        *,
        phase: str,
        current_item: Optional[str],
        items_done: int,
        items_total: int,
        bytes_done: int,
        bytes_total: int,
        percent: Optional[float] = None,
        detail: Optional[str] = None,
    ) -> None:
        if percent is None:
            if bytes_total > 0:
                percent = (bytes_done / bytes_total) * 100.0
            elif items_total > 0:
                percent = (items_done / items_total) * 100.0
        with self._lock:
            self._download_stage = None
            self._extract_stage = None
            self._phase = phase
            self._current_item = current_item
            self._items_done = max(0, items_done)
            self._items_total = max(0, items_total)
            self._bytes_done = max(0, bytes_done)
            self._bytes_total = max(0, bytes_total)
            self._percent = None if percent is None else round(max(0.0, min(100.0, percent)), 1)
            if detail is not None:
                self._detail = detail

    def update_processing(
        self,
        *,
        current_item: Optional[str],
        items_done: int,
        items_total: int,
    ) -> None:
        percent = (items_done / items_total) * 100.0 if items_total > 0 else 100.0
        with self._lock:
            self._download_stage = None
            self._extract_stage = None
            self._phase = "processing"
            self._current_item = current_item
            self._items_done = max(0, items_done)
            self._items_total = max(0, items_total)
            self._bytes_done = 0
            self._bytes_total = 0
            self._percent = round(max(0.0, min(100.0, percent)), 1)
            self._detail = None

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            stages: Optional[dict[str, Any]] = None
            if self._download_stage is not None or self._extract_stage is not None:
                stages = {}
                if self._download_stage is not None:
                    stages["downloading"] = self._download_stage.to_dict(now)
                if self._extract_stage is not None:
                    stages["extracting"] = self._extract_stage.to_dict(now)
            return {
                "phase": self._phase,
                "account": self._account,
                "batch_id": self._batch_id,
                "batch_index": self._batch_index,
                "total_batches": self._total_batches,
                "current_item": self._current_item,
                "items_done": self._items_done,
                "items_total": self._items_total,
                "bytes_done": self._bytes_done,
                "bytes_total": self._bytes_total,
                "percent": self._percent,
                "detail": self._detail,
                "stages": stages,
            }

    def snapshot_summary(self) -> dict[str, Any]:
        """Return live cumulative RunSummary counts (completed batches + current in-flight batch)."""
        with self._lock:
            base = (
                self._run_summary.to_dict()
                if self._run_summary is not None
                else RunSummary().to_dict()
            )
            active = self._active_batch_summary
            if active is not None:
                base["batches_processed"] = base.get("batches_processed", 0) + 1
                for key in (
                    "total_files",
                    "new_imported",
                    "restored_missing",
                    "metadata_merged",
                    "metadata_warnings",
                    "gps_written",
                    "exact_dupes_skipped_same_account",
                    "exact_dupes_skipped_cross_account",
                    "phash_dupes_quarantined",
                    "phash_upgrades_replaced",
                    "edits_superseded_skipped",
                    "edits_upgraded_replaced",
                    "trashed_skipped",
                    "trashed_removed",
                    "errors",
                    "unmatched_json",
                ):
                    base[key] = base.get(key, 0) + getattr(active, key, 0)
            return base
