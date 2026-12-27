"""Structured logging, in-memory log buffer for Web UI, and summary reporting."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
import json
import logging
import sys
import threading
from typing import Any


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


_LOG_BUFFER = RingBufferLogHandler(max_entries=400)


def get_recent_logs(limit: int = 150) -> list[str]:
    """Return up to `limit` recent log lines captured from the root logger."""
    return _LOG_BUFFER.get_lines(limit)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger for clean container stdout + Web UI ring buffer."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    fmt = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"
    datefmt = "%Y-%m-%dT%H:%M:%S%z"
    logging.basicConfig(
        level=numeric_level,
        format=fmt,
        datefmt=datefmt,
        stream=sys.stdout,
        force=True,
    )
    _LOG_BUFFER.setFormatter(logging.Formatter(fmt=fmt, datefmt=datefmt))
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
    metadata_merged: int = 0
    gps_written: int = 0
    exact_dupes_skipped_same_account: int = 0
    exact_dupes_skipped_cross_account: int = 0
    phash_dupes_quarantined: int = 0
    phash_upgrades_replaced: int = 0
    trashed_skipped: int = 0
    trashed_removed: int = 0
    errors: int = 0
    unmatched_json: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def log(self, logger: logging.Logger, *, dry_run: bool = False) -> None:
        prefix = "[DRY-RUN] " if dry_run else ""
        logger.info("%sBATCH_SUMMARY %s", prefix, json.dumps(self.to_dict(), sort_keys=False))


@dataclass
class AccountSummary:
    """Aggregated metrics across all batches for one account."""

    account: str
    batches_processed: int = 0
    total_files: int = 0
    new_imported: int = 0
    metadata_merged: int = 0
    gps_written: int = 0
    exact_dupes_skipped_same_account: int = 0
    exact_dupes_skipped_cross_account: int = 0
    phash_dupes_quarantined: int = 0
    phash_upgrades_replaced: int = 0
    trashed_skipped: int = 0
    trashed_removed: int = 0
    errors: int = 0
    unmatched_json: int = 0
    batch_summaries: list[BatchSummary] = field(default_factory=list)
    failed_reason: str | None = None

    def add_batch(self, batch: BatchSummary) -> None:
        self.batches_processed += 1
        self.total_files += batch.total_files
        self.new_imported += batch.new_imported
        self.metadata_merged += batch.metadata_merged
        self.gps_written += batch.gps_written
        self.exact_dupes_skipped_same_account += batch.exact_dupes_skipped_same_account
        self.exact_dupes_skipped_cross_account += batch.exact_dupes_skipped_cross_account
        self.phash_dupes_quarantined += batch.phash_dupes_quarantined
        self.phash_upgrades_replaced += batch.phash_upgrades_replaced
        self.trashed_skipped += batch.trashed_skipped
        self.trashed_removed += batch.trashed_removed
        self.errors += batch.errors
        self.unmatched_json += batch.unmatched_json
        self.batch_summaries.append(batch)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "account": self.account,
            "batches_processed": self.batches_processed,
            "total_files": self.total_files,
            "new_imported": self.new_imported,
            "metadata_merged": self.metadata_merged,
            "gps_written": self.gps_written,
            "exact_dupes_skipped_same_account": self.exact_dupes_skipped_same_account,
            "exact_dupes_skipped_cross_account": self.exact_dupes_skipped_cross_account,
            "phash_dupes_quarantined": self.phash_dupes_quarantined,
            "phash_upgrades_replaced": self.phash_upgrades_replaced,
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "accounts_count": len(self.accounts),
            "batches_processed": sum(a.batches_processed for a in self.accounts.values()),
            "total_files": sum(a.total_files for a in self.accounts.values()),
            "new_imported": sum(a.new_imported for a in self.accounts.values()),
            "metadata_merged": sum(a.metadata_merged for a in self.accounts.values()),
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
            "trashed_skipped": sum(a.trashed_skipped for a in self.accounts.values()),
            "trashed_removed": sum(a.trashed_removed for a in self.accounts.values()),
            "errors": self.total_errors,
            "unmatched_json": sum(a.unmatched_json for a in self.accounts.values()),
        }

    def log(self, logger: logging.Logger, *, dry_run: bool = False) -> None:
        prefix = "[DRY-RUN] " if dry_run else ""
        logger.info("%sCOMBINED_SUMMARY %s", prefix, json.dumps(self.to_dict(), sort_keys=False))
