"""Structured logging and per-account / combined summary reporting."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import logging
import sys
from typing import Any


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger for clean container stdout output."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        stream=sys.stdout,
        force=True,
    )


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
        self.errors += batch.errors
        self.unmatched_json += batch.unmatched_json
        self.batch_summaries.append(batch)

    def to_dict(self) -> dict[str, Any]:
        data = {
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
        totals = {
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
            "errors": self.total_errors,
            "unmatched_json": sum(a.unmatched_json for a in self.accounts.values()),
        }
        return totals

    def log(self, logger: logging.Logger, *, dry_run: bool = False) -> None:
        prefix = "[DRY-RUN] " if dry_run else ""
        logger.info("%sCOMBINED_SUMMARY %s", prefix, json.dumps(self.to_dict(), sort_keys=False))
