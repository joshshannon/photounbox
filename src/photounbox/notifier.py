"""Lightweight stdlib-only Ntfy push notification client for PhotoUnbox."""

from __future__ import annotations

import logging
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .config import AppConfig

logger = logging.getLogger(__name__)


class NotificationError(RuntimeError):
    """Raised when sending an Ntfy notification fails and raise_on_error=True."""


def _format_duration_human(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "0s"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _format_bytes_human(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    size = float(num_bytes)
    idx = 0
    while size >= 1024.0 and idx < len(units) - 1:
        size /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(size)} B"
    return f"{size:.1f} {units[idx]}"


def _ascii_header(value: str) -> str:
    """Ensure HTTP header values are clean single-line ASCII for http.client safety."""
    single_line = " ".join(value.splitlines()).strip()
    return single_line.encode("ascii", errors="ignore").decode("ascii")


def _redact_url_credentials(url: str) -> str:
    """Strip any accidental URL userinfo or query string before logging or surfacing errors."""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port is not None else host
    return urlunsplit((parts.scheme, netloc or parts.netloc, parts.path, "", ""))


def should_notify_sync_finished(
    *,
    trigger: str,
    status: str,
    summary: dict[str, Any],
    failure_details: Optional[list[str]] = None,
) -> bool:
    """Return True when a finished sync run should emit an Ntfy notification.

    - Manual and CLI runs always notify.
    - Scheduled / cron runs notify whenever at least 1 batch was processed,
      any error occurred, or the run did not complete cleanly (failed / cancelled /
      completed_with_errors). Silent no-op cron runs (skipped / up_to_date, or
      0 batches with 0 errors) are suppressed.
    """
    normalized_trigger = (trigger or "").strip().lower()
    if normalized_trigger in {"manual", "cli"}:
        return True
    if status not in {"completed", "skipped", "up_to_date"}:
        return True
    if int(summary.get("batches_processed", 0) or 0) > 0:
        return True
    if int(summary.get("errors", 0) or 0) > 0:
        return True
    if failure_details:
        return True
    return False


class NtfyNotifier:
    """Sends push notifications to a configured Ntfy topic URL (e.g. http://ntfy/photounbox)."""

    def __init__(
        self,
        ntfy_url: str = "",
        *,
        ntfy_token: str = "",
        base_url: str = "",
        timeout_seconds: float = 10.0,
    ) -> None:
        self.ntfy_url = (ntfy_url or "").strip().rstrip("/")
        raw_token = (ntfy_token or "").strip()
        if raw_token.lower() == "bearer":
            raw_token = ""
        elif raw_token.lower().startswith("bearer "):
            raw_token = raw_token[7:].strip()
        self.ntfy_token = raw_token
        self.base_url = (base_url or "").strip().rstrip("/")
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_config(cls, config: AppConfig) -> "NtfyNotifier":
        return cls(
            ntfy_url=config.ntfy_url,
            ntfy_token=config.ntfy_token,
            base_url=config.base_url,
        )

    @property
    def enabled(self) -> bool:
        return bool(self.ntfy_url)

    def _app_url(self, path: str) -> Optional[str]:
        if not self.base_url:
            return None
        clean_path = path if path.startswith("/") else f"/{path}"
        return f"{self.base_url}{clean_path}"

    def send(
        self,
        *,
        title: str,
        message: str,
        priority: str = "default",
        tags: Optional[list[str]] = None,
        click_path: Optional[str] = None,
        actions: Optional[list[tuple[str, str]]] = None,
        raise_on_error: bool = False,
    ) -> bool:
        """POST a notification to the configured Ntfy URL.

        Never raises unless `raise_on_error=True`, so Ntfy outages cannot disrupt
        sync runs, backups, or startup.
        """
        if not self.enabled:
            if raise_on_error:
                raise NotificationError("NTFY_URL is not configured.")
            return False

        headers: dict[str, str] = {
            "Content-Type": "text/plain; charset=utf-8",
            "Title": _ascii_header(title),
            "Priority": _ascii_header(priority),
        }
        if self.ntfy_token:
            headers["Authorization"] = f"Bearer {_ascii_header(self.ntfy_token)}"
        if tags:
            headers["Tags"] = _ascii_header(",".join(tags))
        if click_path:
            click_url = self._app_url(click_path)
            if click_url:
                headers["Click"] = _ascii_header(click_url)
        if actions:
            formatted_actions: list[str] = []
            for label, path in actions:
                url = (
                    path
                    if path.startswith(("http://", "https://"))
                    else self._app_url(path)
                )
                if url:
                    safe_label = _ascii_header(label).replace(",", "").replace(";", "")
                    formatted_actions.append(f"view, {safe_label}, {_ascii_header(url)}")
            if formatted_actions:
                headers["Actions"] = "; ".join(formatted_actions)

        req = Request(
            self.ntfy_url,
            data=message.encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urlopen(req, timeout=self.timeout_seconds) as resp:
                status_code = getattr(resp, "status", 200)
                if status_code >= 400:
                    raise NotificationError(f"Ntfy returned HTTP {status_code}")
            return True
        except HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace").strip()
            except Exception:
                pass
            err_msg = f"Ntfy HTTP {exc.code}: {detail or exc.reason}"
            if raise_on_error:
                raise NotificationError(err_msg) from exc
            logger.warning("Failed to send Ntfy notification (%s): %s", title, err_msg)
            return False
        except (URLError, OSError, TimeoutError) as exc:
            err_msg = f"Could not reach Ntfy at {_redact_url_credentials(self.ntfy_url)}: {exc}"
            if raise_on_error:
                raise NotificationError(err_msg) from exc
            logger.warning("Failed to send Ntfy notification (%s): %s", title, err_msg)
            return False
        except Exception as exc:
            err_msg = f"Unexpected error sending Ntfy notification: {exc}"
            if raise_on_error:
                raise NotificationError(err_msg) from exc
            logger.warning("Failed to send Ntfy notification (%s): %s", title, err_msg)
            return False

    def notify_sync_started(
        self,
        *,
        run_id: Optional[int],
        trigger: str,
        dry_run: bool,
        account: str,
        batch_count: int,
        total_bytes: int = 0,
    ) -> bool:
        """Notify when a scheduled sync discovers new Takeout batches to process."""
        if not self.enabled or batch_count <= 0:
            return False
        dry_prefix = "[DRY-RUN] " if dry_run else ""
        batch_word = "batch" if batch_count == 1 else "batches"
        title = f"PhotoUnbox: {dry_prefix}Sync Started ({batch_count} {batch_word})"

        lines = [
            f"Found {batch_count} new Takeout {batch_word} for {account}.",
        ]
        if total_bytes > 0:
            lines.append(f"Archive size: {_format_bytes_human(total_bytes)}")
        meta_parts = [f"Trigger: {trigger}"]
        if run_id is not None:
            meta_parts.append(f"Run #{run_id}")
        lines.append(" | ".join(meta_parts))

        return self.send(
            title=title,
            message="\n".join(lines),
            priority="low",
            tags=["arrows_counterclockwise"],
            click_path="/runs",
            actions=[("View Progress", "/runs")],
        )

    def notify_sync_finished(
        self,
        *,
        run_id: Optional[int],
        trigger: str,
        dry_run: bool,
        status: str,
        summary: dict[str, Any],
        duration_seconds: Optional[float] = None,
        error_message: Optional[str] = None,
        failure_details: Optional[list[str]] = None,
    ) -> bool:
        """Notify when a sync run completes, fails, or is cancelled."""
        if not self.enabled:
            return False
        if not should_notify_sync_finished(
            trigger=trigger,
            status=status,
            summary=summary,
            failure_details=failure_details,
        ):
            return False

        dry_prefix = "[DRY-RUN] " if dry_run else ""
        if status == "failed":
            title = f"PhotoUnbox: {dry_prefix}Sync Failed"
            priority = "high"
            tags = ["rotating_light"]
        elif status == "completed_with_errors":
            title = f"PhotoUnbox: {dry_prefix}Sync Completed with Errors"
            priority = "high"
            tags = ["warning"]
        elif status == "cancelled":
            title = f"PhotoUnbox: {dry_prefix}Sync Cancelled"
            priority = "low"
            tags = ["octagonal_sign"]
        elif status == "up_to_date":
            title = f"PhotoUnbox: {dry_prefix}Sync Up to Date"
            priority = "low"
            tags = ["white_check_mark"]
        elif status == "skipped":
            title = f"PhotoUnbox: {dry_prefix}Sync Skipped"
            priority = "low"
            tags = ["fast_forward"]
        elif dry_run:
            title = "PhotoUnbox: [DRY-RUN] Sync Complete"
            priority = "low"
            tags = ["test_tube"]
        else:
            title = "PhotoUnbox: Sync Complete"
            priority = "default"
            tags = ["white_check_mark"]

        batches = int(summary.get("batches_processed", 0) or 0)
        batches_skipped = int(summary.get("batches_skipped", 0) or 0)
        imported = int(summary.get("new_imported", 0) or 0)
        restored = int(summary.get("restored_missing", 0) or 0)
        exact_dupes = int(summary.get("exact_dupes_skipped_same_account", 0) or 0) + int(
            summary.get("exact_dupes_skipped_cross_account", 0) or 0
        )
        quarantined = int(summary.get("phash_dupes_quarantined", 0) or 0)
        upgraded = int(summary.get("phash_upgrades_replaced", 0) or 0)
        meta_warnings = int(summary.get("metadata_warnings", 0) or 0)
        errors = int(summary.get("errors", 0) or 0)

        header_parts: list[str] = []
        if run_id is not None:
            header_parts.append(f"Run #{run_id}")
        header_parts.append(f"Trigger: {trigger}")
        if duration_seconds is not None:
            header_parts.append(f"Duration: {_format_duration_human(duration_seconds)}")

        lines: list[str] = [" | ".join(header_parts)]
        if status == "up_to_date" and batches == 0 and errors == 0:
            batch_word = "batch" if batches_skipped == 1 else "batches"
            if batches_skipped > 0:
                lines.append(
                    f"Already up to date — {batches_skipped:,} Takeout {batch_word} already processed."
                )
            else:
                lines.append("Already up to date — all Takeout batches have been processed.")
        elif status in {"skipped", "completed"} and batches == 0 and errors == 0:
            lines.append("No new Takeout batches found to process.")
        else:
            lines.append(f"Batches: {batches:,} | Imported: {imported:,}")
            if restored > 0:
                lines.append(f"Restored missing files: {restored:,}")
            dup_parts = [f"Exact dupes skipped: {exact_dupes:,}"]
            if quarantined > 0 or upgraded > 0:
                dup_parts.append(f"Visual dupes: {quarantined:,} review, {upgraded:,} upgraded")
            lines.append(" | ".join(dup_parts))
            if meta_warnings > 0:
                lines.append(f"Metadata warnings (non-fatal): {meta_warnings:,}")
            if errors > 0:
                lines.append(f"Errors: {errors:,}")

        details: list[str] = []
        if error_message:
            details.append(error_message.strip())
        if failure_details:
            for item in failure_details:
                cleaned = item.strip()
                if cleaned and cleaned not in details:
                    details.append(cleaned)
        if details:
            # Keep message compact even if multiple errors happened
            for detail in details[:3]:
                lines.append(f"Detail: {detail}")
            if len(details) > 3:
                lines.append(f"...and {len(details) - 3} more error(s)")

        actions: list[tuple[str, str]] = [("View Runs", "/runs")]
        if quarantined > 0 and not dry_run:
            actions.append((f"Review Dupes ({quarantined})", "/dupes"))

        return self.send(
            title=title,
            message="\n".join(lines),
            priority=priority,
            tags=tags,
            click_path="/runs",
            actions=actions,
        )

    def notify_account_needs_reauth(
        self,
        *,
        account_name: str,
        error_message: str,
    ) -> bool:
        """Alert immediately when a connected Google Drive account requires OAuth reconnection."""
        if not self.enabled:
            return False
        return self.send(
            title=f"PhotoUnbox: Re-auth Required ({account_name})",
            message=(
                f"Google Drive account '{account_name}' needs to be reconnected before future "
                f"Takeout exports can sync.\nDetail: {error_message}"
            ),
            priority="high",
            tags=["key"],
            click_path="/accounts",
            actions=[("Reconnect Account", "/accounts")],
        )

    def notify_account_stale_export(
        self,
        *,
        account_name: str,
        days_since_export: int,
        threshold_days: int,
        last_export_at: Optional[str] = None,
        email: Optional[str] = None,
    ) -> bool:
        """Alert when an enabled account has not received a new Takeout export within threshold_days."""
        if not self.enabled:
            return False
        acct_label = f"'{account_name}' ({email})" if email else f"'{account_name}'"
        day_word = "day" if days_since_export == 1 else "days"
        if last_export_at:
            detail = (
                f"No new Google Takeout export has been processed for {acct_label} in "
                f"{days_since_export} {day_word} (threshold: {threshold_days} days).\n"
                "Google Takeout schedules expire after 1 year — verify or renew the scheduled export."
            )
        else:
            detail = (
                f"No Google Takeout export has been processed for {acct_label} since connecting "
                f"{days_since_export} {day_word} ago (threshold: {threshold_days} days).\n"
                "Verify that a scheduled Google Photos Takeout export is active for this account."
            )
        return self.send(
            title=f"PhotoUnbox: Takeout Renewal Needed ({account_name})",
            message=detail,
            priority="default",
            tags=["calendar"],
            click_path="/accounts",
            actions=[
                ("View Accounts", "/accounts"),
                ("Open Takeout", "https://takeout.google.com/"),
            ],
        )

    def notify_backup_failed(
        self,
        *,
        error_message: str,
        backup_dir: str,
    ) -> bool:
        """Alert when an automated SQLite database backup fails."""
        if not self.enabled:
            return False
        return self.send(
            title="PhotoUnbox: Database Backup Failed",
            message=(
                f"Failed to create scheduled SQLite backup in {backup_dir}.\n"
                f"Error: {error_message}"
            ),
            priority="high",
            tags=["rotating_light"],
            click_path="/config",
            actions=[("View Backups", "/config")],
        )

    def notify_interrupted_runs(self, *, count: int) -> bool:
        """Alert on startup if PhotoUnbox recovered from an interrupted sync run."""
        if not self.enabled or count <= 0:
            return False
        run_word = "run was" if count == 1 else "runs were"
        return self.send(
            title="PhotoUnbox: Interrupted Sync Detected",
            message=(
                f"PhotoUnbox restarted while {count} sync {run_word} still in progress. "
                "The interrupted run has been marked cleanly and can now be restarted."
            ),
            priority="high",
            tags=["warning"],
            click_path="/runs",
            actions=[("View Runs", "/runs")],
        )

    def send_test(self) -> None:
        """Send a synchronous test notification, raising NotificationError on failure."""
        self.send(
            title="PhotoUnbox: Test Notification",
            message="Ntfy notifications are configured and working for PhotoUnbox.",
            priority="default",
            tags=["bell"],
            click_path="/config",
            actions=[("Open Config", "/config")],
            raise_on_error=True,
        )
