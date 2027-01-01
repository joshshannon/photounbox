"""Native Python Google Drive API v3 fetcher (OAuth 2.0) and local-inbox fallback."""

from __future__ import annotations

from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import quote

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload
import requests

from .config import AppConfig, SyncCancelledError, scope_allows_drive_delete
from .dedupe_db import AccountRecord, DedupeDB
from .logging_utils import RunProgressTracker

logger = logging.getLogger(__name__)

# Matches Google Takeout archive naming:
#   takeout-20260301T080015Z-001.zip
#   takeout-20260301T080015Z-3-001.zip
#   takeout-20260301T080015Z-001.tgz
#   takeout-20260301T080015Z-3-001.tar.gz
ARCHIVE_SUFFIXES: tuple[str, ...] = (".zip", ".tgz", ".tar.gz")

TAKEOUT_ZIP_RE = re.compile(
    r"^(takeout-\d{8}T\d{6}Z(?:-\d+)?)-(\d+)\.(?:zip|tgz|tar\.gz)$",
    re.IGNORECASE,
)


def is_supported_archive_name(filename: str) -> bool:
    """Return True if `filename` has a supported Takeout archive extension (.zip, .tgz, .tar.gz)."""
    return filename.lower().endswith(ARCHIVE_SUFFIXES)

DOWNLOAD_CHUNK_SIZE = 16 * 1024 * 1024  # 16 MB chunks (legacy MediaIoBaseDownload fallback)
STREAM_READ_CHUNK_SIZE = 1024 * 1024  # 1 MB streaming read buffer
PROGRESS_REPORT_INTERVAL_BYTES = 2 * 1024 * 1024  # 2 MB progress throttle
DRIVE_MEDIA_URL_TEMPLATE = "https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
DOWNLOAD_MAX_RETRIES = 5
DOWNLOAD_CONNECT_TIMEOUT = 30.0
DOWNLOAD_READ_TIMEOUT = 120.0


class DriveFetchError(RuntimeError):
    """Raised when a Google Drive API operation fails for an account."""


class DriveAuthError(DriveFetchError):
    """Raised when an account's OAuth 2.0 refresh token is invalid/revoked and needs re-auth."""


@dataclass(frozen=True)
class RemoteZipFile:
    """Metadata for a single Takeout archive (.zip, .tgz, .tar.gz) in Google Drive."""

    file_id: str
    name: str
    size: int
    mod_time: Optional[datetime]
    part_num: Optional[int]


@dataclass
class ExportBatch:
    """A grouped Takeout export (possibly multi-part) ready to download or extract."""

    account: str
    batch_id: str
    source: str  # "drive" or "local"
    local_zips: list[Path] = field(default_factory=list)
    remote_account: Optional[AccountRecord] = None
    remote_files: list[RemoteZipFile] = field(default_factory=list)

    @property
    def is_from_drive(self) -> bool:
        return self.source == "drive"


def parse_takeout_zip_name(filename: str) -> tuple[str, Optional[int]]:
    """Extract (batch_id, part_number) from a Takeout archive filename (.zip, .tgz, .tar.gz).

    Non-Takeout archive names return (stem, None) and are treated as single-part batches.
    """
    match = TAKEOUT_ZIP_RE.match(filename)
    if match:
        return match.group(1), int(match.group(2))
    lower = filename.lower()
    if lower.endswith(".tar.gz"):
        return filename[:-7], None
    return Path(filename).stem, None


def _parse_iso_time(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parts_are_contiguous(part_nums: list[Optional[int]]) -> bool:
    """Verify multi-part Takeout exports start at part 1 with no missing gaps."""
    numbered = [p for p in part_nums if p is not None]
    if not numbered:
        return True
    unique_sorted = sorted(set(numbered))
    if len(unique_sorted) != len(numbered):
        return False
    return unique_sorted == list(range(1, len(unique_sorted) + 1))


def _parse_optional_nonneg_int(raw: Any) -> Optional[int]:
    if raw is None or raw == "":
        return None
    try:
        val = int(raw)
        return val if val >= 0 else None
    except (TypeError, ValueError):
        return None


def _escape_drive_query_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _parse_storage_quota(quota_raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize Google Drive `about.storageQuota` fields and compute usage percent/status."""
    quota_limit = _parse_optional_nonneg_int(quota_raw.get("limit"))
    quota_usage = _parse_optional_nonneg_int(quota_raw.get("usage"))
    quota_drive = _parse_optional_nonneg_int(quota_raw.get("usageInDrive"))
    quota_trash = _parse_optional_nonneg_int(quota_raw.get("usageInDriveTrash"))

    quota_free: Optional[int] = None
    quota_used_percent: Optional[float] = None
    if quota_limit is not None and quota_limit > 0 and quota_usage is not None:
        quota_free = max(0, quota_limit - quota_usage)
        quota_used_percent = round(min(100.0, (quota_usage / quota_limit) * 100.0), 1)
        if quota_used_percent >= 92.0:
            quota_status = "critical"
        elif quota_used_percent >= 80.0:
            quota_status = "warning"
        else:
            quota_status = "ok"
    elif quota_limit is None and quota_usage is not None:
        quota_status = "unlimited"
    else:
        quota_status = "unknown"

    return {
        "limit_bytes": quota_limit,
        "usage_bytes": quota_usage,
        "drive_bytes": quota_drive,
        "trash_bytes": quota_trash,
        "free_bytes": quota_free,
        "used_percent": quota_used_percent,
        "status": quota_status,
    }


class GoogleDriveFetcher:
    """Fetches and cleans up Takeout zip batches directly via Google Drive API v3."""

    def __init__(
        self,
        config: AppConfig,
        *,
        service_factory: Optional[Callable[[Credentials], Any]] = None,
        session_factory: Optional[Callable[[Credentials], Any]] = None,
    ) -> None:
        self.config = config
        self._custom_service_factory = service_factory is not None
        self._service_factory = service_factory or self._default_service_factory
        self._session_factory = session_factory
        self._auth_lock = threading.Lock()
        # In-memory short-lived access token cache (never persisted to SQLite)
        self._token_cache: dict[tuple[Optional[int], str], tuple[str, Optional[datetime]]] = {}

    @staticmethod
    def _default_service_factory(creds: Credentials) -> Any:
        return build("drive", "v3", credentials=creds, cache_discovery=False)

    @staticmethod
    def _default_session_factory(creds: Credentials) -> Any:
        return AuthorizedSession(creds)

    def _persist_account_status(
        self,
        db: Optional[DedupeDB],
        account_id: Optional[int],
        *,
        status: str,
        last_error: Optional[str],
    ) -> None:
        if db is None or account_id is None:
            return
        if isinstance(db, DedupeDB):
            with DedupeDB(
                db.db_path,
                token_encryption_key=self.config.token_encryption_key,
            ) as write_db:
                write_db.update_account_status(account_id, status=status, last_error=last_error)
        else:
            db.update_account_status(account_id, status=status, last_error=last_error)

    def _build_credentials(
        self,
        account: AccountRecord,
        *,
        db: Optional[DedupeDB] = None,
        force_refresh: bool = False,
    ) -> Credentials:
        with self._auth_lock:
            if not self.config.oauth_configured:
                raise DriveAuthError(
                    "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are not configured."
                )

            if account.token_decryption_error or not account.refresh_token:
                msg = (
                    account.token_decryption_error
                    or f"OAuth refresh token is missing for account {account.name} — click Reconnect to re-authorize."
                )
                self._persist_account_status(
                    db, account.id, status="needs_reauth", last_error=msg
                )
                raise DriveAuthError(msg)

            cache_key = (account.id, account.name)
            cached_token: Optional[str] = None
            cached_expiry: Optional[datetime] = None
            if not force_refresh and cache_key in self._token_cache:
                cached_token, cached_expiry = self._token_cache[cache_key]
            elif not force_refresh and account.access_token:
                cached_token = account.access_token
                if account.token_expiry:
                    parsed = _parse_iso_time(account.token_expiry)
                    if parsed is not None:
                        # google-auth compares against naive UTC utcnow()
                        cached_expiry = parsed.astimezone(timezone.utc).replace(tzinfo=None)

            creds = Credentials(
                token=cached_token,
                refresh_token=account.refresh_token,
                token_uri=account.token_uri or "https://oauth2.googleapis.com/token",
                client_id=self.config.google_client_id,
                client_secret=self.config.google_client_secret,
                scopes=account.scopes or [self.config.google_drive_scope],
                expiry=cached_expiry,
            )

            if force_refresh or not creds.valid:
                try:
                    creds.refresh(Request())
                except RefreshError as exc:
                    self._token_cache.pop(cache_key, None)
                    msg = f"OAuth refresh token expired or revoked for account {account.name}: {exc}"
                    self._persist_account_status(
                        db, account.id, status="needs_reauth", last_error=msg
                    )
                    raise DriveAuthError(msg) from exc
                except Exception as exc:
                    msg = f"Failed to refresh OAuth token for account {account.name}: {exc}"
                    self._persist_account_status(db, account.id, status="error", last_error=msg)
                    raise DriveFetchError(msg) from exc

                refreshed_expiry: Optional[datetime] = None
                new_expiry_iso: Optional[str] = None
                if creds.expiry is not None:
                    dt = creds.expiry
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    new_expiry_iso = dt.astimezone(timezone.utc).isoformat()
                    refreshed_expiry = dt.astimezone(timezone.utc).replace(tzinfo=None)
                if creds.token:
                    self._token_cache[cache_key] = (creds.token, refreshed_expiry)
                # Keep refreshed access token in memory only (never persisted to SQLite)
                account.access_token = creds.token
                account.token_expiry = new_expiry_iso
                if account.status != "healthy" or account.last_error:
                    self._persist_account_status(
                        db, account.id, status="healthy", last_error=None
                    )
                    account.status = "healthy"
                    account.last_error = None

            return creds

    def _get_service(
        self,
        account: AccountRecord,
        *,
        db: Optional[DedupeDB] = None,
    ) -> Any:
        creds = self._build_credentials(account, db=db)
        return self._service_factory(creds)

    def _resolve_folder_id(self, service: Any, folder_path: str) -> Optional[str]:
        segments = [seg.strip() for seg in folder_path.strip("/").split("/") if seg.strip()]
        if not segments:
            return "root"

        parent_id = "root"
        for seg in segments:
            escaped = _escape_drive_query_literal(seg)
            query = (
                f"name = '{escaped}' "
                f"and '{parent_id}' in parents "
                "and mimeType = 'application/vnd.google-apps.folder' "
                "and trashed = false"
            )
            resp = (
                service.files()
                .list(
                    q=query,
                    spaces="drive",
                    fields="files(id, name)",
                    pageSize=10,
                )
                .execute()
            )
            files = resp.get("files", [])
            if not files:
                return None
            parent_id = files[0]["id"]
        return parent_id

    def _list_folder_entries(self, service: Any, folder_id: str) -> list[dict[str, Any]]:
        query = f"'{folder_id}' in parents and trashed = false"
        entries: list[dict[str, Any]] = []
        page_token: Optional[str] = None
        while True:
            resp = (
                service.files()
                .list(
                    q=query,
                    spaces="drive",
                    fields="nextPageToken, files(id, name, size, modifiedTime, mimeType)",
                    pageSize=200,
                    pageToken=page_token,
                )
                .execute()
            )
            entries.extend(resp.get("files", []))
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return entries

    def get_account_quota(
        self,
        account: AccountRecord,
        *,
        db: Optional[DedupeDB] = None,
    ) -> dict[str, Any]:
        """Fetch only Google Drive storageQuota for `account` (lightweight single API call)."""
        service = self._get_service(account, db=db)
        try:
            about_resp = service.about().get(fields="storageQuota").execute()
            quota_raw = about_resp.get("storageQuota") if isinstance(about_resp, dict) else {}
            if not isinstance(quota_raw, dict):
                quota_raw = {}
        except HttpError as exc:
            raise DriveFetchError(
                f"Google Drive API error reading storage quota for {account.name}: {exc}"
            ) from exc
        return _parse_storage_quota(quota_raw)

    def inspect_account_drive(
        self,
        account: AccountRecord,
        *,
        db: Optional[DedupeDB] = None,
        now_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Query Google Drive storage quota, registered folder size, and Takeout batch states."""
        now = now_utc or datetime.now(timezone.utc)
        service = self._get_service(account, db=db)

        try:
            about_resp = service.about().get(fields="storageQuota").execute()
            quota_raw = about_resp.get("storageQuota") if isinstance(about_resp, dict) else {}
            if not isinstance(quota_raw, dict):
                quota_raw = {}

            folder_id = self._resolve_folder_id(service, account.drive_folder)
            entries = self._list_folder_entries(service, folder_id) if folder_id is not None else []
        except HttpError as exc:
            raise DriveFetchError(
                f"Google Drive API error inspecting {account.drive_folder!r} for {account.name}: {exc}"
            ) from exc

        quota_info = _parse_storage_quota(quota_raw)

        folder_total_files = 0
        folder_total_bytes = 0
        folder_zip_count = 0
        folder_zip_bytes = 0
        grouped: dict[str, list[RemoteZipFile]] = {}

        for item in entries:
            if item.get("mimeType") == "application/vnd.google-apps.folder":
                continue
            folder_total_files += 1
            size_val = _parse_optional_nonneg_int(item.get("size"))
            if size_val is not None:
                folder_total_bytes += size_val
            name = str(item.get("name", ""))
            if not is_supported_archive_name(name):
                continue
            folder_zip_count += 1
            if size_val is not None:
                folder_zip_bytes += size_val
            batch_id, part_num = parse_takeout_zip_name(name)
            mod_time = _parse_iso_time(item.get("modifiedTime"))
            grouped.setdefault(batch_id, []).append(
                RemoteZipFile(
                    file_id=str(item["id"]),
                    name=name,
                    size=size_val if size_val is not None else -1,
                    mod_time=mod_time,
                    part_num=part_num,
                )
            )

        settle = self.config.drive_settle_seconds
        batches_info: list[dict[str, Any]] = []
        ready_count = 0
        settling_count = 0
        incomplete_count = 0
        completed_count = 0
        pending_bytes = 0

        for batch_id in sorted(grouped.keys(), reverse=True):
            files = sorted(
                grouped[batch_id],
                key=lambda f: (f.part_num if f.part_num is not None else 0, f.name),
            )
            batch_bytes = sum(max(0, f.size) for f in files)
            part_numbers = [f.part_num for f in files if f.part_num is not None]
            mod_times = [f.mod_time for f in files if f.mod_time is not None]
            newest_mod = max(mod_times) if mod_times else None
            settle_remaining: Optional[int] = None

            is_completed = bool(db is not None and db.is_batch_completed(account.name, batch_id))
            if is_completed:
                state = "completed"
                completed_count += 1
            elif not _parts_are_contiguous([f.part_num for f in files]):
                state = "incomplete"
                incomplete_count += 1
                pending_bytes += batch_bytes
            else:
                if settle > 0 and newest_mod is not None:
                    age_sec = (now - newest_mod).total_seconds()
                    if age_sec < settle:
                        state = "settling"
                        settle_remaining = max(1, int(settle - age_sec))
                        settling_count += 1
                        pending_bytes += batch_bytes
                    else:
                        state = "ready"
                        ready_count += 1
                        pending_bytes += batch_bytes
                else:
                    state = "ready"
                    ready_count += 1
                    pending_bytes += batch_bytes

            batches_info.append(
                {
                    "batch_id": batch_id,
                    "state": state,
                    "parts_count": len(files),
                    "part_numbers": part_numbers,
                    "total_bytes": batch_bytes,
                    "newest_modified_at": newest_mod.isoformat() if newest_mod else None,
                    "settle_remaining_seconds": settle_remaining,
                }
            )

        state_order = {"ready": 0, "settling": 1, "incomplete": 2, "completed": 3}
        batches_info.sort(key=lambda b: (state_order.get(b["state"], 9), b["batch_id"]))

        return {
            "account_id": account.id,
            "account_name": account.name,
            "ok": True,
            "error": None,
            "error_kind": None,
            "checked_at": now.isoformat(),
            "quota": quota_info,
            "folder": {
                "path": account.drive_folder,
                "found": folder_id is not None,
                "total_files": folder_total_files,
                "total_bytes": folder_total_bytes,
                "zip_count": folder_zip_count,
                "zip_bytes": folder_zip_bytes,
            },
            "summary": {
                "pending_batches": ready_count + settling_count + incomplete_count,
                "pending_bytes": pending_bytes,
                "ready_batches": ready_count,
                "settling_batches": settling_count,
                "incomplete_batches": incomplete_count,
                "completed_batches": completed_count,
            },
            "batches": batches_info,
        }

    def list_batches(
        self,
        account: AccountRecord,
        *,
        db: Optional[DedupeDB] = None,
        now_utc: Optional[datetime] = None,
    ) -> list[ExportBatch]:
        """List complete, settled Takeout zip batches in the account's Google Drive folder."""
        service = self._get_service(account, db=db)
        try:
            folder_id = self._resolve_folder_id(service, account.drive_folder)
            if folder_id is None:
                logger.info(
                    "Drive folder %r not found for account %s; nothing to sync",
                    account.drive_folder,
                    account.name,
                )
                return []

            entries = self._list_folder_entries(service, folder_id)
        except HttpError as exc:
            raise DriveFetchError(
                f"Google Drive API error listing {account.drive_folder!r} for {account.name}: {exc}"
            ) from exc

        grouped: dict[str, list[RemoteZipFile]] = {}
        for item in entries:
            if item.get("mimeType") == "application/vnd.google-apps.folder":
                continue
            name = str(item.get("name", ""))
            if not is_supported_archive_name(name):
                continue
            batch_id, part_num = parse_takeout_zip_name(name)
            size = int(item.get("size", -1)) if item.get("size") is not None else -1
            mod_time = _parse_iso_time(item.get("modifiedTime"))
            grouped.setdefault(batch_id, []).append(
                RemoteZipFile(
                    file_id=str(item["id"]),
                    name=name,
                    size=size,
                    mod_time=mod_time,
                    part_num=part_num,
                )
            )

        now = now_utc or datetime.now(timezone.utc)
        settle = self.config.drive_settle_seconds
        batches: list[ExportBatch] = []

        for batch_id in sorted(grouped.keys()):
            files = sorted(
                grouped[batch_id],
                key=lambda f: (f.part_num if f.part_num is not None else 0, f.name),
            )
            if not _parts_are_contiguous([f.part_num for f in files]):
                logger.warning(
                    "Deferring incomplete multi-part batch (%s, %s): found parts %s",
                    account.name,
                    batch_id,
                    [f.part_num for f in files],
                )
                continue

            if settle > 0:
                mod_times = [f.mod_time for f in files if f.mod_time is not None]
                if mod_times:
                    newest = max(mod_times)
                    age_sec = (now - newest).total_seconds()
                    if age_sec < settle:
                        logger.info(
                            "Deferring batch (%s, %s): newest part modified %.0fs ago (< settle %ds)",
                            account.name,
                            batch_id,
                            age_sec,
                            settle,
                        )
                        continue

            batches.append(
                ExportBatch(
                    account=account.name,
                    batch_id=batch_id,
                    source="drive",
                    remote_account=account,
                    remote_files=files,
                )
            )

        return batches

    def find_reused_staged_zip(self, batch: ExportBatch, rf: RemoteZipFile) -> Optional[Path]:
        """Return an existing matching-size zip in /staging for `rf`, or None if it must be downloaded."""
        if rf.size < 0:
            return None
        dest_dir = self.config.staging_dir / batch.account / batch.batch_id
        account_dir = self.config.staging_dir / batch.account
        local_path = dest_dir / rf.name
        fallback_path = account_dir / rf.name
        if local_path.is_file() and local_path.stat().st_size == rf.size:
            return local_path
        if fallback_path.is_file() and fallback_path.stat().st_size == rf.size:
            return fallback_path
        return None

    def _use_streaming_downloader(self, creds: Any) -> bool:
        if self._session_factory is not None:
            return True
        if self._custom_service_factory:
            return False
        return isinstance(creds, Credentials)

    @staticmethod
    def _is_retryable_http_status(status_code: int, body_snippet: str) -> bool:
        if status_code == 429 or 500 <= status_code < 600:
            return True
        if status_code == 403:
            lowered = body_snippet.lower()
            if "ratelimitexceeded" in lowered or "userratelimitexceeded" in lowered:
                return True
        return False

    @staticmethod
    def _wait_backoff(
        delay: float,
        cancel_event: Optional[threading.Event],
        abort_event: Optional[threading.Event],
    ) -> None:
        deadline = time.monotonic() + delay
        while True:
            if (cancel_event is not None and cancel_event.is_set()) or (
                abort_event is not None and abort_event.is_set()
            ):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            step = min(remaining, 0.25)
            if cancel_event is not None:
                cancel_event.wait(step)
            elif abort_event is not None:
                abort_event.wait(step)
            else:
                time.sleep(step)

    def _download_part_streaming(
        self,
        batch: ExportBatch,
        rf: RemoteZipFile,
        *,
        local_path: Path,
        tmp_path: Path,
        creds: Any,
        db: Optional[DedupeDB],
        cancel_event: Optional[threading.Event],
        abort_event: Optional[threading.Event],
        report_progress: Callable[[int, bool], None],
    ) -> int:
        """Stream a single Drive file directly to disk with automatic HTTP Range resume."""
        assert batch.remote_account is not None
        url = DRIVE_MEDIA_URL_TEMPLATE.format(file_id=quote(rf.file_id, safe=""))
        factory = self._session_factory or self._default_session_factory
        current_creds = creds
        session = factory(current_creds)

        def _check_stop() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise SyncCancelledError("Sync run cancelled by user during Drive download.")
            if abort_event is not None and abort_event.is_set():
                raise DriveFetchError("Aborted download due to pipeline failure.")

        last_pct = -1
        try:
            for attempt in range(1, DOWNLOAD_MAX_RETRIES + 1):
                _check_stop()
                resume_offset = 0
                if tmp_path.is_file():
                    existing_size = tmp_path.stat().st_size
                    if rf.size >= 0 and existing_size == rf.size:
                        tmp_path.replace(local_path)
                        report_progress(existing_size, True)
                        return existing_size
                    if rf.size >= 0 and existing_size > rf.size:
                        logger.warning(
                            "Discarding oversized partial file %s (%d > expected %d)",
                            tmp_path.name,
                            existing_size,
                            rf.size,
                        )
                        tmp_path.unlink(missing_ok=True)
                    elif existing_size > 0:
                        resume_offset = existing_size
                        logger.info(
                            "Resuming Drive download %s from byte %d (attempt %d/%d)",
                            rf.name,
                            resume_offset,
                            attempt,
                            DOWNLOAD_MAX_RETRIES,
                        )

                headers = {"Range": f"bytes={resume_offset}-"} if resume_offset > 0 else {}
                try:
                    with session.get(
                        url,
                        headers=headers,
                        stream=True,
                        timeout=(DOWNLOAD_CONNECT_TIMEOUT, DOWNLOAD_READ_TIMEOUT),
                    ) as resp:
                        status_code = int(resp.status_code)
                        if status_code == 401 and attempt < DOWNLOAD_MAX_RETRIES:
                            logger.info(
                                "Drive returned 401 for %s; refreshing OAuth token and retrying",
                                rf.name,
                            )
                            try:
                                session.close()
                            except Exception:
                                pass
                            current_creds = self._build_credentials(
                                batch.remote_account, db=db, force_refresh=True
                            )
                            session = factory(current_creds)
                            continue

                        if status_code == 416:
                            if rf.size >= 0 and resume_offset >= rf.size:
                                tmp_path.replace(local_path)
                                report_progress(resume_offset, True)
                                return resume_offset
                            tmp_path.unlink(missing_ok=True)
                            continue

                        if status_code >= 400:
                            snippet = ""
                            try:
                                snippet = (resp.text or "")[:300]
                            except Exception:
                                pass
                            if (
                                self._is_retryable_http_status(status_code, snippet)
                                and attempt < DOWNLOAD_MAX_RETRIES
                            ):
                                delay = min(30.0, float(2**attempt))
                                logger.warning(
                                    "Transient HTTP %d downloading %s (attempt %d/%d); retrying in %.0fs",
                                    status_code,
                                    rf.name,
                                    attempt,
                                    DOWNLOAD_MAX_RETRIES,
                                    delay,
                                )
                                self._wait_backoff(delay, cancel_event, abort_event)
                                continue
                            raise DriveFetchError(
                                f"HTTP {status_code} downloading {rf.name} (id={rf.file_id}): {snippet}"
                            )

                        if status_code == 206 and resume_offset > 0:
                            content_range = str(resp.headers.get("Content-Range", ""))
                            if not content_range.startswith(f"bytes {resume_offset}-"):
                                logger.warning(
                                    "Unexpected Content-Range %r for %s at offset %d; restarting from 0",
                                    content_range,
                                    rf.name,
                                    resume_offset,
                                )
                                resume_offset = 0
                                open_mode = "wb"
                                bytes_written = 0
                            else:
                                open_mode = "ab"
                                bytes_written = resume_offset
                        else:
                            # 200 OK (or fresh start) -> write from byte 0
                            open_mode = "wb"
                            bytes_written = 0

                        if bytes_written > 0:
                            report_progress(bytes_written, False)
                            if rf.size > 0:
                                last_pct = max(last_pct, int((bytes_written / rf.size) * 100))

                        last_reported = bytes_written
                        with open(tmp_path, open_mode) as fh:
                            for chunk in resp.iter_content(chunk_size=STREAM_READ_CHUNK_SIZE):
                                _check_stop()
                                if not chunk:
                                    continue
                                fh.write(chunk)
                                bytes_written += len(chunk)
                                if bytes_written - last_reported >= PROGRESS_REPORT_INTERVAL_BYTES:
                                    last_reported = bytes_written
                                    report_progress(bytes_written, False)
                                if rf.size > 0:
                                    pct = int((bytes_written / rf.size) * 100)
                                    if pct >= last_pct + 5:
                                        logger.info("Download %s: %d%%", rf.name, min(100, pct))
                                        last_pct = pct

                    _check_stop()
                    actual_size = tmp_path.stat().st_size if tmp_path.exists() else 0
                    if rf.size >= 0 and actual_size < rf.size:
                        if attempt < DOWNLOAD_MAX_RETRIES:
                            delay = min(30.0, float(2**attempt))
                            logger.warning(
                                "Drive stream for %s ended early at %d / %d bytes (attempt %d/%d); resuming in %.0fs",
                                rf.name,
                                actual_size,
                                rf.size,
                                attempt,
                                DOWNLOAD_MAX_RETRIES,
                                delay,
                            )
                            self._wait_backoff(delay, cancel_event, abort_event)
                            continue
                        raise DriveFetchError(
                            f"Size mismatch for {local_path}: expected {rf.size}, got {actual_size}"
                        )
                    if rf.size >= 0 and actual_size > rf.size:
                        tmp_path.unlink(missing_ok=True)
                        raise DriveFetchError(
                            f"Size mismatch for {local_path}: expected {rf.size}, got {actual_size}"
                        )

                    if last_pct < 100:
                        logger.info("Download %s: 100%%", rf.name)
                    tmp_path.replace(local_path)
                    report_progress(actual_size, True)
                    return actual_size
                except SyncCancelledError:
                    tmp_path.unlink(missing_ok=True)
                    logger.warning("Aborted Drive download of %s due to cancellation", rf.name)
                    raise
                except DriveFetchError:
                    raise
                except (requests.RequestException, OSError) as exc:
                    if attempt < DOWNLOAD_MAX_RETRIES:
                        delay = min(30.0, float(2**attempt))
                        logger.warning(
                            "Network error downloading %s (attempt %d/%d): %s; retrying in %.0fs",
                            rf.name,
                            attempt,
                            DOWNLOAD_MAX_RETRIES,
                            exc,
                            delay,
                        )
                        self._wait_backoff(delay, cancel_event, abort_event)
                        continue
                    raise DriveFetchError(
                        f"Failed downloading {rf.name} (id={rf.file_id}) for {batch.account}: {exc}"
                    ) from exc

            raise DriveFetchError(
                f"Exhausted retries downloading {rf.name} (id={rf.file_id}) for {batch.account}"
            )
        finally:
            try:
                session.close()
            except Exception:
                pass

    def _download_part_legacy(
        self,
        batch: ExportBatch,
        rf: RemoteZipFile,
        *,
        local_path: Path,
        tmp_path: Path,
        creds: Any,
        cancel_event: Optional[threading.Event],
        abort_event: Optional[threading.Event],
        report_progress: Callable[[int, bool], None],
    ) -> int:
        """Fallback downloader using googleapiclient MediaIoBaseDownload (used for custom service_factory)."""

        def _check_stop() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise SyncCancelledError("Sync run cancelled by user during Drive download.")
            if abort_event is not None and abort_event.is_set():
                raise DriveFetchError("Aborted download due to pipeline failure.")

        service = self._service_factory(creds)
        try:
            request = service.files().get_media(fileId=rf.file_id)
            with open(tmp_path, "wb") as fh:
                downloader = MediaIoBaseDownload(fh, request, chunksize=DOWNLOAD_CHUNK_SIZE)
                done = False
                last_pct = -1
                while not done:
                    _check_stop()
                    status, done = downloader.next_chunk()
                    if status:
                        part_frac = float(status.progress())
                        pct = int(part_frac * 100)
                        resumable = getattr(status, "resumable_progress", None)
                        if isinstance(resumable, (int, float)) and resumable >= 0:
                            part_done = int(resumable)
                        else:
                            part_done = int(part_frac * max(0, rf.size))
                        report_progress(part_done, False)
                        if pct >= last_pct + 5 or done:
                            logger.info("Download %s: %d%%", rf.name, pct)
                            last_pct = pct
            _check_stop()
            tmp_path.replace(local_path)
        except SyncCancelledError:
            tmp_path.unlink(missing_ok=True)
            logger.warning("Aborted Drive download of %s due to cancellation", rf.name)
            raise
        except DriveFetchError:
            tmp_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            raise DriveFetchError(
                f"Failed downloading {rf.name} (id={rf.file_id}) for {batch.account}: {exc}"
            ) from exc

        actual_size = local_path.stat().st_size
        if rf.size >= 0 and actual_size != rf.size:
            raise DriveFetchError(
                f"Size mismatch for {local_path}: expected {rf.size}, got {actual_size}"
            )
        report_progress(actual_size, True)
        return actual_size

    def download_batch(
        self,
        batch: ExportBatch,
        *,
        db: Optional[DedupeDB] = None,
        cancel_event: Optional[threading.Event] = None,
        abort_event: Optional[threading.Event] = None,
        progress: Optional[RunProgressTracker] = None,
        on_part_ready: Optional[Callable[[RemoteZipFile, Path, bool], None]] = None,
        max_workers: Optional[int] = None,
        thread_name_prefix: Optional[str] = None,
    ) -> list[Path]:
        """Download ALL parts of a Drive export batch into /staging/<account>/<batch_id>/.

        Supports concurrent multi-part streaming downloads with HTTP Range resume and an
        optional `on_part_ready(remote_file, local_path, reused)` callback invoked as each
        archive becomes available on disk so extraction can run in parallel.
        """
        if not batch.remote_account or not batch.remote_files:
            raise DriveFetchError(f"Batch ({batch.account}, {batch.batch_id}) has no remote files")

        def _check_cancelled() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise SyncCancelledError("Sync run cancelled by user during Drive download.")

        _check_cancelled()
        dest_dir = self.config.staging_dir / batch.account / batch.batch_id

        total_parts = len(batch.remote_files)
        use_stage_progress = False
        if progress is not None:
            snap = progress.snapshot()
            stages = snap.get("stages")
            if isinstance(stages, dict):
                # Pipeline already initialized stage tracking (e.g. dual-stage or extract-only)
                use_stage_progress = "downloading" in stages
            else:
                progress.begin_pipeline_transfer(
                    parts=[(rf.name, max(0, rf.size)) for rf in batch.remote_files],
                    has_downloads=True,
                    has_extraction=False,
                    detail=f"Checking {total_parts} archive part(s)...",
                )
                use_stage_progress = True

        # Partition into already-staged (reused) vs pending remote parts
        results: list[Optional[Path]] = [None] * total_parts
        pending: list[tuple[int, RemoteZipFile]] = []

        for idx, rf in enumerate(batch.remote_files):
            _check_cancelled()
            reused_path = self.find_reused_staged_zip(batch, rf)
            if reused_path is not None:
                logger.info("Reusing already-staged zip %s (%d bytes)", reused_path, rf.size)
                results[idx] = reused_path
                if progress is not None and use_stage_progress:
                    progress.update_stage_part(
                        "downloading",
                        rf.name,
                        bytes_done=max(0, rf.size),
                        bytes_total=max(0, rf.size),
                        completed=True,
                        reused=True,
                    )
                if on_part_ready is not None:
                    on_part_ready(rf, reused_path, True)
            else:
                pending.append((idx, rf))

        if pending:
            # Refresh / validate credentials once upfront on the caller thread
            creds = self._build_credentials(batch.remote_account, db=db)
            use_streaming = self._use_streaming_downloader(creds)
            dest_dir.mkdir(parents=True, exist_ok=True)

            worker_limit = (
                max_workers if max_workers is not None else self.config.download_workers
            )
            worker_count = max(1, min(int(worker_limit), len(pending)))
            internal_abort = abort_event or threading.Event()

            def _download_one(idx: int, rf: RemoteZipFile) -> tuple[int, Path]:
                _check_cancelled()
                if internal_abort.is_set():
                    raise DriveFetchError("Aborted download due to pipeline failure.")
                local_path = dest_dir / rf.name
                tmp_path = dest_dir / f".{rf.name}.part"
                logger.info(
                    "Downloading Drive file %s (id=%s) -> %s", rf.name, rf.file_id, local_path
                )
                if progress is not None and use_stage_progress:
                    progress.update_stage_part(
                        "downloading",
                        rf.name,
                        bytes_done=0,
                        bytes_total=max(0, rf.size) if rf.size >= 0 else None,
                        active=True,
                    )

                def _report(part_bytes: int, is_done: bool) -> None:
                    if progress is not None and use_stage_progress:
                        progress.update_stage_part(
                            "downloading",
                            rf.name,
                            bytes_done=part_bytes,
                            bytes_total=max(part_bytes, rf.size) if rf.size < 0 else None,
                            active=not is_done,
                            completed=is_done,
                        )

                if use_streaming:
                    self._download_part_streaming(
                        batch,
                        rf,
                        local_path=local_path,
                        tmp_path=tmp_path,
                        creds=creds,
                        db=db,
                        cancel_event=cancel_event,
                        abort_event=internal_abort,
                        report_progress=_report,
                    )
                else:
                    self._download_part_legacy(
                        batch,
                        rf,
                        local_path=local_path,
                        tmp_path=tmp_path,
                        creds=creds,
                        cancel_event=cancel_event,
                        abort_event=internal_abort,
                        report_progress=_report,
                    )

                if on_part_ready is not None:
                    on_part_ready(rf, local_path, False)
                return idx, local_path

            if worker_count == 1:
                for idx, rf in pending:
                    _, local_path = _download_one(idx, rf)
                    results[idx] = local_path
            else:
                first_error: Optional[BaseException] = None
                prefix = thread_name_prefix or "sync-dl"
                with ThreadPoolExecutor(
                    max_workers=worker_count, thread_name_prefix=prefix
                ) as pool:
                    future_map = {
                        pool.submit(_download_one, idx, rf): (idx, rf) for idx, rf in pending
                    }
                    for fut in as_completed(future_map):
                        try:
                            idx, local_path = fut.result()
                            results[idx] = local_path
                        except CancelledError:
                            continue
                        except BaseException as exc:
                            internal_abort.set()
                            if first_error is None or isinstance(exc, SyncCancelledError):
                                first_error = exc
                            for other in future_map:
                                other.cancel()

                if cancel_event is not None and cancel_event.is_set():
                    raise SyncCancelledError("Sync run cancelled by user during Drive download.")
                if first_error is not None:
                    raise first_error

        if progress is not None and use_stage_progress:
            progress.complete_stage("downloading")

        downloaded = [p for p in results if p is not None]
        batch.local_zips = downloaded
        return downloaded

    def delete_remote_batch(
        self,
        batch: ExportBatch,
        *,
        db: Optional[DedupeDB] = None,
    ) -> None:
        """Permanently delete processed Takeout zip files for a completed batch from Google Drive."""
        if not batch.remote_account or not batch.remote_files:
            return
        if batch.remote_account.scopes and not scope_allows_drive_delete(
            batch.remote_account.scopes
        ):
            raise DriveFetchError(
                f"Cannot delete processed Drive archives for account {batch.remote_account.name!r}: "
                f"connected with read-only scope ({', '.join(batch.remote_account.scopes)}). "
                "Click Reconnect on this account in the Web UI to grant Drive delete permissions, "
                "or set DELETE_FROM_DRIVE=false."
            )
        service = self._get_service(batch.remote_account, db=db)
        for rf in batch.remote_files:
            logger.info("Deleting processed archive from Drive: %s (id=%s)", rf.name, rf.file_id)
            try:
                service.files().delete(fileId=rf.file_id).execute()
            except HttpError as exc:
                status_code = getattr(getattr(exc, "resp", None), "status", None)
                if status_code == 403 and "insufficient" in str(exc).lower():
                    raise DriveFetchError(
                        f"Insufficient Google Drive permissions to delete {rf.name} for account "
                        f"{batch.remote_account.name!r} — click Reconnect in the Web UI to grant "
                        "Drive delete permissions, or set DELETE_FROM_DRIVE=false."
                    ) from exc
                raise DriveFetchError(
                    f"Failed deleting Drive file {rf.name} (id={rf.file_id}): {exc}"
                ) from exc


def discover_local_inbox_batches(
    staging_dir: Path,
    *,
    account_filter: Optional[str] = None,
    exclude_keys: Optional[set[tuple[str, str]]] = None,
) -> list[ExportBatch]:
    """Discover manually dropped Takeout archives (.zip, .tgz, .tar.gz) in /staging.

    Supported layouts inside staging_dir:
      - /staging/*.(zip|tgz|tar.gz)                     -> account="local"
      - /staging/<account>/*.(zip|tgz|tar.gz)           -> account=<account>
      - /staging/<account>/<batch_id>/*.(zip|tgz|tar.gz) -> account=<account>, batch_id=<batch_id>
    """
    if not staging_dir.exists():
        return []

    excluded = exclude_keys or set()
    grouped: dict[tuple[str, str], list[tuple[Optional[int], Path]]] = {}

    def _add_zip(account_name: str, zip_path: Path, explicit_batch: Optional[str] = None) -> None:
        if account_filter and account_name != account_filter:
            return
        parsed_batch, part_num = parse_takeout_zip_name(zip_path.name)
        batch_id = explicit_batch or parsed_batch
        if (account_name, batch_id) in excluded:
            return
        grouped.setdefault((account_name, batch_id), []).append((part_num, zip_path))

    for child in sorted(staging_dir.iterdir()):
        if child.name.startswith(".") or child.name.startswith("_work"):
            continue
        if child.is_file() and is_supported_archive_name(child.name):
            _add_zip("local", child)
        elif child.is_dir():
            account_name = child.name
            for sub in sorted(child.iterdir()):
                if sub.name.startswith(".") or sub.name.startswith("_work"):
                    continue
                if sub.is_file() and is_supported_archive_name(sub.name):
                    _add_zip(account_name, sub)
                elif sub.is_dir():
                    for grand in sorted(sub.iterdir()):
                        if grand.is_file() and is_supported_archive_name(grand.name):
                            _add_zip(account_name, grand, explicit_batch=sub.name)

    batches: list[ExportBatch] = []
    for (account_name, batch_id), items in sorted(grouped.items()):
        part_nums = [p for p, _ in items]
        if not _parts_are_contiguous(part_nums):
            logger.warning(
                "Skipping incomplete local multi-part batch (%s, %s): parts %s",
                account_name,
                batch_id,
                part_nums,
            )
            continue
        sorted_paths = [
            p for _, p in sorted(items, key=lambda x: (x[0] if x[0] is not None else 0, x[1].name))
        ]
        batches.append(
            ExportBatch(
                account=account_name,
                batch_id=batch_id,
                source="local",
                local_zips=sorted_paths,
            )
        )

    return batches
