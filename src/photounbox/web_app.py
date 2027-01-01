"""Built-in FastAPI Web UI for OAuth account management, sync controls, and /dupes_review/."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from io import BytesIO
import logging
import math
import mimetypes
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile
import threading
from typing import Any, Iterable, Optional
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from . import __version__
from .auth_session import (
    SESSION_COOKIE_NAME,
    SessionManager,
    SessionRevocationStore,
    SessionUser,
    sanitize_next_path,
)
from .backup_db import (
    BACKUP_PREFIX,
    BackupIntegrityError,
    create_hot_sqlite_copy,
    delete_db_backup,
    is_valid_backup_filename,
    list_db_backups,
)
from .config import AppConfig, scope_allows_drive_delete
from .coordinator import SyncAlreadyRunningError, SyncCoordinator
from .dedupe_db import DedupeDB, MediaRecord
from .drive_fetcher import (
    DriveAuthError,
    DriveFetchError,
    GoogleDriveFetcher,
    _parse_iso_time,
    _parts_are_contiguous,
)
from .exif_writer import ExifToolError, ExifToolWrapper
from .extractor import VIDEO_EXTENSIONS
from .google_oauth import (
    GoogleOAuthManager,
    OAUTH_STATE_TTL_SECONDS,
    OIDC_BIND_COOKIE_NAME,
    OAuthFlowError,
)
from .logging_utils import get_recent_logs, prune_old_run_logs, read_run_log, run_log_path
from .notifier import NotificationError, _redact_url_host_only
from .organizer import (
    atomic_move_file,
    cleanup_empty_dirs,
    resolve_destination_path,
    resolve_quarantine_path,
)
from .phash_matcher import ensure_heif_registered
from .thumb_cache import evict_thumb_cache, thumb_cache_root, thumb_shard_dir

logger = logging.getLogger(__name__)

STATIC_INDEX = Path(__file__).parent / "static" / "index.html"

mimetypes.add_type("application/manifest+json", ".webmanifest")

# Limit concurrent image decodes so low-RAM hosts (e.g. Raspberry Pi) stay responsive
_THUMB_DECODE_SEMAPHORE = threading.Semaphore(4)


def _resolve_frontend_dist() -> Optional[Path]:
    """Locate the built Vue/Vite SPA dist directory if present."""
    candidates: list[Path] = []
    env_dir = os.environ.get("FRONTEND_DIST_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.append(Path("/app/frontend_dist"))
    candidates.append(Path(__file__).resolve().parents[2] / "frontend" / "dist")
    for cand in candidates:
        if (cand / "index.html").is_file():
            return cand
    return None


class OAuthStartRequest(BaseModel):
    name: str
    drive_folder: str = "Takeout"
    reconnect_account_id: Optional[int] = None


class AccountPatchRequest(BaseModel):
    drive_folder: Optional[str] = None
    enabled: Optional[bool] = None


class SyncTriggerRequest(BaseModel):
    dry_run: Optional[bool] = None
    account: Optional[str] = None
    local_only: bool = False
    force_resync: bool = False
    batch_id: Optional[str] = None


class PurgeBatchRequest(BaseModel):
    ids: list[int]


class PurgeAllRequest(BaseModel):
    account: Optional[str] = None
    max_distance: Optional[int] = Field(default=None, ge=0, le=64)
    match_reason: Optional[str] = None
    include_group_siblings: bool = False


class RestoreAllDupesRequest(BaseModel):
    account: Optional[str] = None
    max_distance: Optional[int] = Field(default=None, ge=0, le=64)
    match_reason: Optional[str] = None
    include_group_siblings: bool = True
    remember_ignored_pairs: bool = False


class ResolveDupeGroupRequest(BaseModel):
    keep_ids: list[int] = Field(default_factory=list)
    purge_ids: list[int] = Field(default_factory=list)


class ScanDupesRequest(BaseModel):
    threshold: Optional[int] = Field(default=None, ge=0, le=64)
    window_seconds: Optional[int] = Field(default=None, ge=0, le=86400 * 30)
    account: Optional[str] = None
    dry_run: bool = True
    recompute_missing: bool = False
    respect_ignored: bool = True


class ReconcileEditsRequest(BaseModel):
    dry_run: bool = True


class LibraryPurgeRequest(BaseModel):
    ids: list[int]
    include_live_videos: bool = True


def _collect_volume_telemetry(config: AppConfig) -> tuple[list[dict[str, Any]], Optional[int]]:
    """Collect live filesystem disk usage for PhotoUnbox's mounted directories."""
    mounts: tuple[tuple[str, str, Path], ...] = (
        ("photos", "Photos Library", config.photos_dir),
        ("staging", "Staging Workspace", config.staging_dir),
        ("dupes_review", "Dupes Quarantine", config.dupes_review_dir),
        ("data", "App Data", config.data_dir),
        ("backups", "Database Backups", config.backup_dir),
    )
    device_groups: dict[int, int] = {}
    volumes: list[dict[str, Any]] = []
    staging_max_archive_bytes: Optional[int] = None

    for vol_id, label, raw_path in mounts:
        exists = raw_path.exists()
        probe = raw_path
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent

        fs_group: Optional[int] = None
        total_bytes: Optional[int] = None
        used_bytes: Optional[int] = None
        free_bytes: Optional[int] = None
        used_percent: Optional[float] = None
        status = "unknown"

        try:
            st = probe.stat()
            dev = int(st.st_dev)
            if dev not in device_groups:
                device_groups[dev] = len(device_groups) + 1
            fs_group = device_groups[dev]

            usage = shutil.disk_usage(probe)
            total_bytes = int(usage.total)
            free_bytes = int(usage.free)
            used_bytes = max(0, total_bytes - free_bytes)
            used_percent = (
                round((used_bytes / total_bytes) * 100.0, 1) if total_bytes > 0 else 0.0
            )
            if used_percent >= 92.0:
                status = "critical"
            elif used_percent >= 80.0:
                status = "warning"
            else:
                status = "ok"

            if vol_id == "staging" and config.disk_space_multiplier > 0:
                staging_max_archive_bytes = int(free_bytes / config.disk_space_multiplier)
        except OSError as exc:
            logger.debug("Could not stat disk usage for %s (%s): %s", vol_id, raw_path, exc)

        volumes.append(
            {
                "id": vol_id,
                "label": label,
                "path": str(raw_path),
                "exists": exists,
                "fs_group": fs_group,
                "total_bytes": total_bytes,
                "used_bytes": used_bytes,
                "free_bytes": free_bytes,
                "used_percent": used_percent,
                "status": status,
            }
        )

    return volumes, staging_max_archive_bytes


def _collect_storage_telemetry(
    config: AppConfig,
    by_account: list[dict[str, Any]],
) -> dict[str, Any]:
    volumes, staging_max_archive_bytes = _collect_volume_telemetry(config)
    db_size_bytes = 0
    try:
        if config.db_path.is_file():
            db_size_bytes = int(config.db_path.stat().st_size)
    except OSError:
        db_size_bytes = 0
    return {
        "by_account": by_account,
        "db_size_bytes": db_size_bytes,
        "disk_space_multiplier": config.disk_space_multiplier,
        "staging_max_archive_bytes": staging_max_archive_bytes,
        "volumes": volumes,
    }


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


_CSRF_PROTECTED_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"

_SPA_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://*.googleusercontent.com; "
    "media-src 'self' blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

_LEGACY_SPA_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://*.googleusercontent.com; "
    "media-src 'self' blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

_MEDIA_CSP = (
    "default-src 'none'; "
    "img-src 'self'; "
    "media-src 'self'; "
    "style-src 'unsafe-inline'; "
    "frame-ancestors 'none'"
)

_API_DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.jsdelivr.net; "
    "font-src 'self' data: https://fonts.gstatic.com; "
    "worker-src 'self' blob:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)


_OAUTH_ERROR_MESSAGES: dict[str, str] = {
    "access_denied": "Access was cancelled or denied in Google.",
    "invalid_request": "Google rejected the OAuth request as invalid.",
    "unauthorized_client": "This OAuth client is not authorized for this request.",
    "unsupported_response_type": "Unsupported OAuth response type.",
    "invalid_scope": "Requested Google OAuth scope is invalid.",
    "server_error": "Google encountered a temporary authentication error.",
    "temporarily_unavailable": "Google authentication is temporarily unavailable. Please try again.",
    "interaction_required": "Additional interaction is required in your Google account.",
    "login_required": "Please sign in to your Google account and try again.",
    "consent_required": "Google account consent is required to continue.",
}


def _format_oauth_error(error_code: str, *, is_oidc: bool) -> str:
    """Map Google OAuth error query codes to fixed safe messages without reflecting arbitrary input."""
    cleaned = (error_code or "").strip().lower()
    mapped = _OAUTH_ERROR_MESSAGES.get(cleaned)
    if mapped:
        return mapped
    logger.warning("Received unrecognized OAuth error code from callback: %r", error_code[:120])
    if is_oidc:
        return "Google sign-in was cancelled or failed."
    return "Google OAuth authorization was cancelled or failed."


def _normalize_origin(raw: Optional[str]) -> Optional[str]:
    """Extract normalized 'scheme://host[:port]' origin from a URL or Origin header."""
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() == "null":
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parsed.port
    except ValueError:
        return None
    default_port = 443 if scheme == "https" else 80
    netloc = host if (port is None or port == default_port) else f"{host}:{port}"
    return f"{scheme}://{netloc}"


def _allowed_request_origins(
    request: Request,
    configured_origin: Optional[str],
    *,
    allow_https_host: bool,
) -> set[str]:
    """Build the set of legitimate same-origin values for a request."""
    allowed: set[str] = set()
    if configured_origin:
        allowed.add(configured_origin)
    host_header = (request.headers.get("host") or "").strip()
    if host_header:
        req_scheme = (request.url.scheme or "http").lower()
        fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        candidate_schemes = {req_scheme}
        if allow_https_host or fwd_proto == "https":
            candidate_schemes.add("https")
        for scheme in candidate_schemes:
            if scheme in {"http", "https"}:
                norm = _normalize_origin(f"{scheme}://{host_header}")
                if norm:
                    allowed.add(norm)
    return allowed


def _record_local_datetime(rec: MediaRecord, tz_name: str) -> Optional[datetime]:
    """Resolve a MediaRecord's capture timestamp into the configured local timezone."""
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc
    if rec.capture_date:
        try:
            dt = datetime.fromisoformat(rec.capture_date)
            if dt.tzinfo is not None:
                return dt.astimezone(tz)
            return dt.replace(tzinfo=tz)
        except ValueError:
            pass
    if rec.capture_epoch is not None:
        return datetime.fromtimestamp(rec.capture_epoch, tz=timezone.utc).astimezone(tz)
    return None


def _serialize_library_item(
    rec: MediaRecord,
    tz_name: str,
    live_video: Optional[MediaRecord] = None,
) -> dict[str, Any]:
    p = Path(rec.dest_path)
    is_video = p.suffix.lower() in VIDEO_EXTENSIONS
    dt_local = _record_local_datetime(rec, tz_name)
    month_key = f"{dt_local.year:04d}-{dt_local.month:02d}" if dt_local is not None else "unknown"
    day_key = (
        f"{dt_local.year:04d}-{dt_local.month:02d}-{dt_local.day:02d}"
        if dt_local is not None
        else "unknown"
    )
    return {
        "id": rec.id,
        "original_filename": rec.original_filename,
        "dest_path": rec.dest_path,
        "filename": p.name,
        "exists": True,
        "media_type": "video" if is_video else "image",
        "width": rec.width,
        "height": rec.height,
        "file_size": rec.file_size,
        "has_gps": rec.has_gps,
        "has_description": rec.has_description,
        "capture_date": rec.capture_date,
        "capture_epoch": rec.capture_epoch,
        "month_key": month_key,
        "day_key": day_key,
        "source_account": rec.source_account,
        "export_batch_id": rec.export_batch_id,
        "processed_at": rec.processed_at,
        "is_edited": rec.is_edited,
        "thumb_url": None if is_video or rec.id is None else f"/api/media/thumb/{rec.id}",
        "file_url": f"/api/media/file/{rec.id}" if rec.id is not None else None,
        "live_video_id": live_video.id if live_video is not None else None,
        "live_video_filename": Path(live_video.dest_path).name if live_video is not None else None,
        "live_video_url": (
            f"/api/media/file/{live_video.id}"
            if live_video is not None and live_video.id is not None
            else None
        ),
    }


def _serialize_media_summary(rec: Optional[MediaRecord]) -> Optional[dict[str, Any]]:
    if rec is None:
        return None
    p = Path(rec.dest_path)
    return {
        "id": rec.id,
        "original_filename": rec.original_filename,
        "dest_path": rec.dest_path,
        "filename": p.name,
        "exists": p.exists(),
        "width": rec.width,
        "height": rec.height,
        "file_size": rec.file_size,
        "has_gps": rec.has_gps,
        "has_description": rec.has_description,
        "capture_date": rec.capture_date,
        "source_account": rec.source_account,
        "export_batch_id": rec.export_batch_id,
        "processed_at": rec.processed_at,
        "status": rec.status,
        "hamming_distance": rec.hamming_distance,
        "is_edited": rec.is_edited,
        "edit_rank": rec.edit_rank,
        "base_stem": rec.base_stem,
        "match_reason": rec.match_reason,
        "thumb_url": (
            None
            if p.suffix.lower() in VIDEO_EXTENSIONS or rec.id is None
            else f"/api/media/thumb/{rec.id}"
        ),
    }


def create_web_app(
    config: AppConfig,
    coordinator: SyncCoordinator,
    *,
    oauth_manager: Optional[GoogleOAuthManager] = None,
) -> FastAPI:
    """Create the FastAPI application backing the homelab Web UI."""
    web_exiftool_lock = threading.Lock()
    web_exiftool_ref: list[Optional[ExifToolWrapper]] = [None]

    def _get_exiftool() -> ExifToolWrapper:
        if coordinator._exiftool is not None:
            return coordinator._exiftool
        with web_exiftool_lock:
            if web_exiftool_ref[0] is None:
                web_exiftool_ref[0] = ExifToolWrapper(stay_open=True)
            return web_exiftool_ref[0]

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        try:
            yield
        finally:
            with web_exiftool_lock:
                wrapper = web_exiftool_ref[0]
                web_exiftool_ref[0] = None
            if wrapper is not None:
                wrapper.close()

    app = FastAPI(title="PhotoUnbox", version=__version__, lifespan=_lifespan)
    oauth = oauth_manager or GoogleOAuthManager(config)
    sessions = SessionManager.from_config(config) if config.auth_enabled else None
    session_revocations = SessionRevocationStore.from_config(config) if config.auth_enabled else None
    cookie_secure = config.base_url.lower().startswith("https://")
    configured_origin = _normalize_origin(config.base_url)
    frontend_dist = _resolve_frontend_dist()
    default_spa_csp = _SPA_CSP if frontend_dist is not None else _LEGACY_SPA_CSP

    def _get_authenticated_user(request: Request) -> Optional[SessionUser]:
        if sessions is None or session_revocations is None:
            return None
        token = request.cookies.get(SESSION_COOKIE_NAME)
        if not token:
            return None
        user = sessions.verify_token(
            token,
            min_epoch_for_sub=session_revocations.get_user_epoch,
        )
        if user is None or not config.is_email_allowed(user.email):
            return None
        return user

    def _audit_log(request: Request, action: str, **details: Any) -> None:
        actor = getattr(request.state, "user", None)
        if actor is None and config.auth_enabled:
            actor = _get_authenticated_user(request)
        actor_label = actor.email if isinstance(actor, SessionUser) else "anonymous"
        parts = [f"actor={actor_label}", f"action={action}"]
        for key, val in details.items():
            if val is not None:
                parts.append(f"{key}={val}")
        logger.info("AUDIT %s", " ".join(parts))

    _PROTECTED_DOC_PREFIXES = ("/docs", "/redoc", "/openapi.json")

    def _is_doc_path(path: str) -> bool:
        for prefix in _PROTECTED_DOC_PREFIXES:
            if path == prefix or path.startswith(f"{prefix}/"):
                return True
        return False

    def _is_oidc_protected_path(path: str) -> bool:
        if (path == "/api" or path.startswith("/api/")) and path != "/api/auth/me":
            return True
        return _is_doc_path(path)

    def _is_csrf_protected_path(path: str) -> bool:
        return (
            path == "/api"
            or path.startswith("/api/")
            or path == "/auth"
            or path.startswith("/auth/")
        )

    # Middleware order (Starlette executes last-registered outermost):
    #   add_security_headers -> enforce_csrf_origin -> enforce_oidc_auth -> route handler

    @app.middleware("http")
    async def enforce_oidc_auth(request: Request, call_next):
        if not config.auth_enabled:
            return await call_next(request)
        if _is_oidc_protected_path(request.url.path):
            user = _get_authenticated_user(request)
            if user is None:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Authentication required"},
                )
            request.state.user = user
        return await call_next(request)

    @app.middleware("http")
    async def enforce_csrf_origin(request: Request, call_next):
        if request.method.upper() in _CSRF_PROTECTED_METHODS and _is_csrf_protected_path(
            request.url.path
        ):
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            origin_header = request.headers.get("origin")
            referer_header = request.headers.get("referer")

            if sec_fetch_site and sec_fetch_site not in {"same-origin", "none"}:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Cross-origin request blocked"},
                )

            if origin_header is not None:
                parsed_origin = _normalize_origin(origin_header)
                if parsed_origin is None:
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Invalid or null Origin header"},
                    )
                if sec_fetch_site != "same-origin":
                    allowed = _allowed_request_origins(
                        request,
                        configured_origin,
                        allow_https_host=cookie_secure,
                    )
                    if parsed_origin not in allowed:
                        return JSONResponse(
                            status_code=403,
                            content={"detail": "Cross-origin request blocked"},
                        )
            elif referer_header is not None and sec_fetch_site != "same-origin":
                parsed_referer = _normalize_origin(referer_header)
                allowed = _allowed_request_origins(
                    request,
                    configured_origin,
                    allow_https_host=cookie_secure,
                )
                if parsed_referer is None or parsed_referer not in allowed:
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Cross-origin request blocked"},
                    )
        return await call_next(request)

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", _PERMISSIONS_POLICY)
        if cookie_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if path.startswith(("/api/media/file/", "/api/media/thumb/")):
            response.headers.setdefault("Content-Security-Policy", _MEDIA_CSP)
        elif _is_doc_path(path) and path != "/openapi.json":
            response.headers.setdefault("Content-Security-Policy", _API_DOCS_CSP)
        else:
            response.headers.setdefault("Content-Security-Policy", default_spa_csp)
        return response

    # Ensure DB exists, warn about read-only scopes if Drive deletion is enabled,
    # reconcile orphaned runs, and prune expired per-run log files
    config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
        if config.delete_from_drive:
            for acc in db.list_accounts(enabled_only=True):
                if acc.scopes and not scope_allows_drive_delete(acc.scopes):
                    logger.warning(
                        "Account %r is authorized with read-only Drive scope (%s) while "
                        "DELETE_FROM_DRIVE=true — click Reconnect in the Web UI to grant "
                        "Drive delete permissions.",
                        acc.name,
                        ", ".join(acc.scopes),
                    )
    coordinator.reconcile_stale_runs()
    prune_old_run_logs(config.run_logs_dir, config.run_log_retention_days)

    def _probe_sqlite() -> str:
        if not config.db_path.is_file():
            return "missing"
        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(f"file:{config.db_path}?mode=ro", uri=True, timeout=2.0)
            conn.execute("SELECT 1 FROM accounts LIMIT 1;").fetchone()
            return "ok"
        except sqlite3.Error as exc:
            logger.warning("Health probe SQLite check failed: %s", exc)
            return "error"
        finally:
            if conn is not None:
                conn.close()

    def _probe_dir_writable(path: Path) -> str:
        if path.exists():
            if not path.is_dir():
                logger.warning("Health probe volume path is not a directory: %s", path)
                return "not_a_directory"
            probe_dir = path
        else:
            probe_dir = path
            while not probe_dir.exists() and probe_dir.parent != probe_dir:
                probe_dir = probe_dir.parent
            if not probe_dir.is_dir():
                logger.warning("Health probe ancestor is not a directory for %s", path)
                return "not_a_directory"
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=".photounbox-health-", dir=str(probe_dir))
            os.close(fd)
            Path(tmp_name).unlink(missing_ok=True)
            return "ok"
        except OSError as exc:
            logger.warning("Health probe write check failed for %s: %s", path, exc)
            return "unwritable"

    def _build_health_response() -> JSONResponse:
        db_status = _probe_sqlite()
        volume_checks = {
            "data": _probe_dir_writable(config.data_dir),
            "staging": _probe_dir_writable(config.staging_dir),
            "photos": _probe_dir_writable(config.photos_dir),
            "dupes_review": _probe_dir_writable(config.dupes_review_dir),
            "backups": _probe_dir_writable(config.backup_dir),
        }
        all_ok = db_status == "ok" and all(v == "ok" for v in volume_checks.values())
        payload = {
            "ok": all_ok,
            "version": __version__,
            "checks": {
                "database": db_status,
                "volumes": volume_checks,
            },
        }
        return JSONResponse(content=payload, status_code=200 if all_ok else 503)

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        return _build_health_response()

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        return _build_health_response()

    # ------------------------------------------------------------------
    # Optional Google OIDC Web UI Authentication
    # ------------------------------------------------------------------

    @app.get("/api/auth/me")
    def auth_me(request: Request) -> dict[str, Any]:
        if not config.auth_enabled:
            return {
                "auth_enabled": False,
                "authenticated": True,
                "user": None,
            }
        user = _get_authenticated_user(request)
        return {
            "auth_enabled": True,
            "authenticated": user is not None,
            "user": user.to_dict() if user is not None else None,
        }

    @app.get("/auth/login")
    def auth_login(
        request: Request,
        next: Optional[str] = Query(default="/"),
    ) -> RedirectResponse:
        clean_next = sanitize_next_path(next)
        if not config.auth_enabled:
            return RedirectResponse(url=clean_next, status_code=302)
        if _get_authenticated_user(request) is not None:
            return RedirectResponse(url=clean_next, status_code=302)
        bind_token = secrets.token_urlsafe(32)
        try:
            auth_url, _state = oauth.start_oidc_login(
                next_path=clean_next,
                bind_token=bind_token,
            )
        except OAuthFlowError as exc:
            logger.error("Failed to start Google OIDC sign-in: %s", exc)
            return RedirectResponse(
                url=f"/?auth_error={quote('Could not start Google sign-in. Check Google OAuth configuration.')}",
                status_code=302,
            )
        resp = RedirectResponse(url=auth_url, status_code=302)
        resp.set_cookie(
            key=OIDC_BIND_COOKIE_NAME,
            value=bind_token,
            max_age=OAUTH_STATE_TTL_SECONDS,
            httponly=True,
            samesite="lax",
            secure=cookie_secure,
            path="/oauth/callback",
        )
        return resp

    @app.post("/auth/logout")
    def auth_logout_post(request: Request) -> JSONResponse:
        _audit_log(request, "auth.logout")
        resp = JSONResponse({"signed_out": True})
        resp.delete_cookie(
            key=SESSION_COOKIE_NAME,
            path="/",
            httponly=True,
            samesite="lax",
            secure=cookie_secure,
        )
        return resp

    @app.post("/auth/logout-all")
    def auth_logout_all_post(request: Request) -> JSONResponse:
        new_epoch = 0
        if config.auth_enabled:
            user = _get_authenticated_user(request)
            if user is None:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Authentication required"},
                )
            request.state.user = user
            if session_revocations is not None:
                new_epoch = session_revocations.bump_user_epoch(user.sub)
        _audit_log(request, "auth.logout_all", session_epoch=new_epoch)
        resp = JSONResponse(
            {
                "signed_out": True,
                "revoked_all": True,
                "session_epoch": new_epoch,
            }
        )
        resp.delete_cookie(
            key=SESSION_COOKIE_NAME,
            path="/",
            httponly=True,
            samesite="lax",
            secure=cookie_secure,
        )
        return resp

    if frontend_dist is not None and (frontend_dist / "assets").is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=str(frontend_dist / "assets")),
            name="frontend-assets",
        )

    def _serve_spa_index() -> Response:
        if frontend_dist is not None and (frontend_dist / "index.html").is_file():
            return FileResponse(str(frontend_dist / "index.html"))
        if STATIC_INDEX.exists():
            return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>PhotoUnbox</h1><p>UI asset missing.</p>", status_code=500)

    @app.get("/", response_class=HTMLResponse)
    def index() -> Response:
        return _serve_spa_index()

    @app.get("/api/status")
    def api_status(log_lines: int = Query(default=120, ge=0, le=400)) -> dict[str, Any]:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            stats = db.get_library_stats()
            by_account = db.get_storage_by_account()
            accounts_count = len(db.list_accounts())
        active = coordinator.active_run
        return {
            "version": __version__,
            "running": coordinator.is_running,
            "active_run": (
                {
                    "run_id": active.run_id,
                    "trigger": active.trigger,
                    "dry_run": active.dry_run,
                    "account_filter": active.account_filter,
                    "local_only": active.local_only,
                    "force_resync": active.force_resync,
                    "batch_filter": active.batch_filter,
                    "started_at": active.started_at,
                    "cancelling": active.cancelling,
                    "progress": active.progress.snapshot(),
                    "summary": active.progress.snapshot_summary(),
                }
                if active
                else None
            ),
            "next_scheduled_run": coordinator.next_scheduled_run,
            "next_scheduled_backup": coordinator.next_scheduled_backup,
            "library": stats,
            "storage": _collect_storage_telemetry(config, by_account),
            "accounts_count": accounts_count,
            "config": {
                "oauth_configured": config.oauth_configured,
                "oauth_redirect_uri": config.oauth_redirect_uri,
                "auth_enabled": config.auth_enabled,
                "base_url": config.base_url,
                "google_drive_scope": config.google_drive_scope,
                "schedule_cron": config.schedule_cron,
                "backup_dir": str(config.backup_dir),
                "backup_cron": config.backup_cron,
                "backup_retention_count": config.backup_retention_count,
                "dry_run_default": config.dry_run,
                "delete_from_drive": config.delete_from_drive,
                "keep_staging_zips": config.keep_staging_zips,
                "download_workers": config.download_workers,
                "extract_workers": config.extract_workers,
                "skip_trashed": config.skip_trashed,
                "purge_trashed_from_library": config.purge_trashed_from_library,
                "enable_phash_dedupe": config.enable_phash_dedupe,
                "phash_threshold": config.phash_threshold,
                "phash_window_hours": config.phash_window_hours,
                "edit_policy": config.edit_policy,
                "run_log_retention_days": config.run_log_retention_days,
                "stale_export_alert_days": config.stale_export_alert_days,
                "tz": config.tz,
            },
            "logs": get_recent_logs(log_lines),
        }

    @app.get("/api/storage")
    def api_storage() -> dict[str, Any]:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            stats = db.get_library_stats()
            by_account = db.get_storage_by_account()
        return {
            "library": stats,
            **_collect_storage_telemetry(config, by_account),
        }

    @app.get("/api/config")
    def api_config() -> dict[str, Any]:
        return {
            "version": __version__,
            "oauth_redirect_uri": config.oauth_redirect_uri,
            "ntfy_enabled": config.ntfy_enabled,
            "webhook_enabled": config.webhook_enabled,
            "notifications_enabled": config.notifications_enabled,
            "sections": config.to_public_config_sections(),
        }

    @app.post("/api/notifications/test")
    def api_test_notification() -> dict[str, Any]:
        if not config.notifications_enabled:
            raise HTTPException(
                status_code=400,
                detail="Neither NTFY_URL nor WEBHOOK_URL is configured in the container environment.",
            )
        try:
            coordinator.notifier.send_test()
        except NotificationError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        targets: list[str] = []
        if config.ntfy_enabled:
            targets.append(config.ntfy_url)
        if config.webhook_enabled:
            targets.append(f"webhook ({_redact_url_host_only(config.webhook_url)})")
        return {
            "ok": True,
            "message": f"Test notification sent to {' and '.join(targets)}",
        }

    # ------------------------------------------------------------------
    # SQLite Database Backups (/backups)
    # ------------------------------------------------------------------

    def _unlink_quietly(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    @app.get("/api/backups")
    def api_list_backups() -> dict[str, Any]:
        backups = [b.to_dict() for b in list_db_backups(config.backup_dir)]
        return {
            "backup_dir": str(config.backup_dir),
            "backup_cron": config.backup_cron,
            "retention_count": config.backup_retention_count,
            "next_scheduled_backup": coordinator.next_scheduled_backup,
            "backups": backups,
        }

    @app.post("/api/backup/db")
    def api_create_db_backup() -> dict[str, Any]:
        if not config.db_path.is_file():
            raise HTTPException(status_code=404, detail="Database file does not exist yet")
        try:
            result = coordinator.run_db_backup()
        except (OSError, BackupIntegrityError, sqlite3.Error) as exc:
            raise HTTPException(status_code=500, detail=f"Backup failed: {exc}") from exc
        backups = [b.to_dict() for b in list_db_backups(config.backup_dir)]
        return {
            "backup": result.backup.to_dict(),
            "pruned_count": result.pruned_count,
            "backups": backups,
        }

    @app.get("/api/backup/db")
    def api_download_live_db_backup() -> FileResponse:
        if not config.db_path.is_file():
            raise HTTPException(status_code=404, detail="Database file does not exist yet")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        fd, tmp_name = tempfile.mkstemp(prefix="photounbox-download-", suffix=".db")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            create_hot_sqlite_copy(config.db_path, tmp_path)
        except Exception as exc:
            _unlink_quietly(tmp_path)
            raise HTTPException(status_code=500, detail=f"Could not create backup snapshot: {exc}") from exc
        return FileResponse(
            str(tmp_path),
            media_type="application/x-sqlite3",
            filename=f"{BACKUP_PREFIX}{stamp}.db",
            background=BackgroundTask(_unlink_quietly, tmp_path),
        )

    @app.get("/api/backups/{filename}")
    def api_download_stored_backup(filename: str) -> FileResponse:
        if not is_valid_backup_filename(filename):
            raise HTTPException(status_code=400, detail="Invalid backup filename")
        target = (config.backup_dir / filename).resolve()
        if not _is_within(target, config.backup_dir) or not target.is_file():
            raise HTTPException(status_code=404, detail="Backup file not found")
        return FileResponse(
            str(target),
            media_type="application/x-sqlite3",
            filename=filename,
        )

    @app.delete("/api/backups/{filename}")
    def api_delete_stored_backup(filename: str, request: Request) -> dict[str, Any]:
        try:
            delete_db_backup(config.backup_dir, filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Backup file not found") from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not delete backup: {exc}") from exc
        _audit_log(request, "backup.delete", filename=filename)
        backups = [b.to_dict() for b in list_db_backups(config.backup_dir)]
        return {
            "deleted": filename,
            "backups": backups,
        }

    # ------------------------------------------------------------------
    # Accounts, Google OAuth 2.0 & On-Demand Drive Quota / Pending Batches
    # ------------------------------------------------------------------

    drive_status_cache: dict[int, dict[str, Any]] = {}
    drive_status_lock = threading.Lock()

    def _build_drive_fetcher() -> GoogleDriveFetcher:
        if coordinator._drive_fetcher_factory is not None:
            return coordinator._drive_fetcher_factory(config)
        return GoogleDriveFetcher(config)

    def _inspect_single_account(db: DedupeDB, acc_id: int) -> Optional[dict[str, Any]]:
        acc = db.get_account_by_id(acc_id)
        if acc is None:
            return None
        checked_at = datetime.now(timezone.utc).isoformat()
        fetcher = _build_drive_fetcher()
        try:
            result = fetcher.inspect_account_drive(acc, db=db)
        except DriveAuthError as exc:
            logger.warning("Drive check flagged account %s as needs_reauth: %s", acc.name, exc)
            if acc.id is not None:
                db.update_account_status(acc.id, status="needs_reauth", last_error=str(exc))
            result = {
                "account_id": acc.id,
                "account_name": acc.name,
                "ok": False,
                "error": str(exc),
                "error_kind": "needs_reauth",
                "checked_at": checked_at,
                "quota": None,
                "folder": None,
                "summary": None,
                "batches": [],
            }
        except (DriveFetchError, Exception) as exc:
            logger.warning("Drive check failed for account %s: %s", acc.name, exc)
            result = {
                "account_id": acc.id,
                "account_name": acc.name,
                "ok": False,
                "error": str(exc),
                "error_kind": "error",
                "checked_at": checked_at,
                "quota": None,
                "folder": None,
                "summary": None,
                "batches": [],
            }
        with drive_status_lock:
            drive_status_cache[acc_id] = result
        return result

    @app.get("/api/accounts")
    def list_accounts() -> dict[str, Any]:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            latest_exports = db.get_latest_export_timestamps()
            completed_counts = db.get_completed_batch_counts()
            accounts = [
                a.to_public_dict(
                    last_export_at=latest_exports.get(a.name),
                    stale_threshold_days=config.stale_export_alert_days,
                    completed_batches_count=completed_counts.get(a.name, 0),
                    delete_from_drive=config.delete_from_drive,
                )
                for a in db.list_accounts()
            ]
        return {"accounts": accounts}

    @app.get("/api/accounts/drive-status")
    def get_cached_accounts_drive_status() -> dict[str, Any]:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            valid_ids = {a.id for a in db.list_accounts() if a.id is not None}
        with drive_status_lock:
            # Prune removed accounts from cache
            for stale_id in list(drive_status_cache.keys()):
                if stale_id not in valid_ids:
                    drive_status_cache.pop(stale_id, None)
            statuses = {str(k): v for k, v in drive_status_cache.items()}
        return {"statuses": statuses}

    @app.post("/api/accounts/drive-status/refresh")
    def refresh_all_accounts_drive_status(
        include_disabled: bool = Query(default=False),
    ) -> dict[str, Any]:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            accounts = db.list_accounts(enabled_only=not include_disabled)
            for acc in accounts:
                if acc.id is not None:
                    _inspect_single_account(db, acc.id)
            valid_ids = {a.id for a in db.list_accounts() if a.id is not None}
        with drive_status_lock:
            for stale_id in list(drive_status_cache.keys()):
                if stale_id not in valid_ids:
                    drive_status_cache.pop(stale_id, None)
            statuses = {str(k): v for k, v in drive_status_cache.items()}
        return {"statuses": statuses}

    @app.post("/api/accounts/{account_id}/drive-status")
    def refresh_single_account_drive_status(account_id: int) -> dict[str, Any]:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            result = _inspect_single_account(db, account_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"status": result}

    @app.post("/api/accounts/oauth/start")
    def oauth_start(request: Request, payload: OAuthStartRequest) -> dict[str, Any]:
        current_user = getattr(request.state, "user", None)
        initiated_by_sub = current_user.sub if isinstance(current_user, SessionUser) else None
        try:
            auth_url, _state = oauth.start_flow(
                account_name=payload.name,
                drive_folder=payload.drive_folder,
                reconnect_account_id=payload.reconnect_account_id,
                initiated_by_sub=initiated_by_sub,
            )
        except OAuthFlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"auth_url": auth_url}

    def _clear_oidc_bind_cookie(resp: RedirectResponse) -> RedirectResponse:
        resp.delete_cookie(
            key=OIDC_BIND_COOKIE_NAME,
            path="/oauth/callback",
            httponly=True,
            samesite="lax",
            secure=cookie_secure,
        )
        return resp

    @app.get("/oauth/callback")
    def oauth_callback(
        request: Request,
        code: Optional[str] = None,
        state: Optional[str] = None,
        error: Optional[str] = None,
    ) -> RedirectResponse:
        is_oidc = bool(state and oauth.is_oidc_state(state))

        if error:
            oauth.discard_state(state)
            safe_error_msg = _format_oauth_error(error, is_oidc=is_oidc)
            if is_oidc:
                return _clear_oidc_bind_cookie(
                    RedirectResponse(
                        url=f"/?auth_error={quote(safe_error_msg)}",
                        status_code=302,
                    )
                )
            return RedirectResponse(
                url=f"/?error={quote(safe_error_msg)}",
                status_code=302,
            )
        if not code or not state:
            err_param = (
                "auth_error"
                if (config.auth_enabled and _get_authenticated_user(request) is None)
                else "error"
            )
            return RedirectResponse(
                url=f"/?{err_param}={quote('Missing OAuth code or state parameter.')}",
                status_code=302,
            )

        if is_oidc:
            try:
                bind_cookie = request.cookies.get(OIDC_BIND_COOKIE_NAME)
                pending_oidc = oauth.consume_oidc_state(state, bind_token=bind_cookie)
                claims = oauth.exchange_oidc_code(
                    code=code,
                    code_verifier=pending_oidc.code_verifier,
                    expected_nonce=pending_oidc.nonce,
                )
                if not claims.email_verified:
                    logger.warning("Rejected OIDC sign-in for unverified email %s", claims.email)
                    return _clear_oidc_bind_cookie(
                        RedirectResponse(
                            url=f"/?auth_error={quote('Your Google account email is not verified.')}",
                            status_code=302,
                        )
                    )
                if not config.is_email_allowed(claims.email):
                    logger.warning("Rejected OIDC sign-in for unauthorized email %s", claims.email)
                    return _clear_oidc_bind_cookie(
                        RedirectResponse(
                            url=f"/?auth_error={quote(f'Access denied: {claims.email} is not authorized to access PhotoUnbox.')}",
                            status_code=302,
                        )
                    )
                if sessions is None:
                    return _clear_oidc_bind_cookie(
                        RedirectResponse(url=pending_oidc.next_path, status_code=302)
                    )

                session_user = SessionUser(
                    sub=claims.sub,
                    email=claims.email,
                    name=claims.name,
                    picture=claims.picture,
                )
                user_epoch = (
                    session_revocations.get_user_epoch(session_user.sub)
                    if session_revocations is not None
                    else 0
                )
                token = sessions.create_token(
                    session_user,
                    epoch=user_epoch,
                )
                resp = RedirectResponse(url=pending_oidc.next_path, status_code=302)
                _clear_oidc_bind_cookie(resp)
                resp.set_cookie(
                    key=SESSION_COOKIE_NAME,
                    value=token,
                    max_age=sessions.ttl_seconds,
                    httponly=True,
                    samesite="lax",
                    secure=cookie_secure,
                    path="/",
                )
                logger.info("Signed in Web UI user %s via Google OIDC", claims.email)
                return resp
            except OAuthFlowError as exc:
                logger.error("OIDC callback error: %s", exc)
                return _clear_oidc_bind_cookie(
                    RedirectResponse(url=f"/?auth_error={quote(str(exc))}", status_code=302)
                )
            except Exception as exc:
                logger.exception("Unexpected error in OIDC callback: %s", exc)
                return _clear_oidc_bind_cookie(
                    RedirectResponse(
                        url=f"/?auth_error={quote('Unexpected sign-in error. Check PhotoUnbox server logs for details.')}",
                        status_code=302,
                    )
                )

        current_user: Optional[SessionUser] = None
        if config.auth_enabled:
            current_user = _get_authenticated_user(request)
            if current_user is None:
                return RedirectResponse(
                    url=f"/?auth_error={quote('Please sign in before connecting a Google Drive account.')}",
                    status_code=302,
                )

        try:
            pending = oauth.consume_state(
                state,
                expected_sub=current_user.sub if current_user is not None else None,
            )
            bundle = oauth.exchange_code(code=code, code_verifier=pending.code_verifier)
            with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
                acc = db.upsert_account(
                    name=pending.account_name,
                    email=bundle.email,
                    drive_folder=pending.drive_folder,
                    refresh_token=bundle.refresh_token,
                    token_uri=bundle.token_uri,
                    scopes=bundle.scopes,
                    account_id=pending.reconnect_account_id,
                )
            logger.info(
                "Connected Google Drive account %r (%s), folder=%r",
                acc.name,
                acc.email or "unknown email",
                acc.drive_folder,
            )
            msg = f"Connected account '{acc.name}'" + (f" ({acc.email})" if acc.email else "")
            return RedirectResponse(url=f"/?notice={quote(msg)}", status_code=302)
        except OAuthFlowError as exc:
            logger.error("OAuth callback error: %s", exc)
            return RedirectResponse(url=f"/?error={quote(str(exc))}", status_code=302)
        except Exception as exc:
            logger.exception("Unexpected error in OAuth callback: %s", exc)
            return RedirectResponse(
                url=f"/?error={quote('Unexpected OAuth error. Check PhotoUnbox server logs for details.')}",
                status_code=302,
            )

    @app.patch("/api/accounts/{account_id}")
    def patch_account(account_id: int, payload: AccountPatchRequest) -> dict[str, Any]:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            updated = db.update_account_settings(
                account_id,
                drive_folder=payload.drive_folder,
                enabled=payload.enabled,
            )
            latest_exports = db.get_latest_export_timestamps() if updated is not None else {}
            completed_counts = db.get_completed_batch_counts() if updated is not None else {}
        if updated is None:
            raise HTTPException(status_code=404, detail="Account not found")
        if payload.drive_folder is not None:
            with drive_status_lock:
                drive_status_cache.pop(account_id, None)
        return {
            "account": updated.to_public_dict(
                last_export_at=latest_exports.get(updated.name),
                stale_threshold_days=config.stale_export_alert_days,
                completed_batches_count=completed_counts.get(updated.name, 0),
                delete_from_drive=config.delete_from_drive,
            )
        }

    def _recompute_cached_drive_status_after_reset(
        cached: dict[str, Any],
        *,
        cleared_batch_id: Optional[str],
    ) -> dict[str, Any]:
        """Reclassify cleared 'completed' batches in a cached Drive inspection payload without a Drive call."""
        if not cached.get("ok") or not isinstance(cached.get("batches"), list):
            return cached
        now = datetime.now(timezone.utc)
        settle = config.drive_settle_seconds
        updated_batches: list[dict[str, Any]] = []
        ready_count = 0
        settling_count = 0
        incomplete_count = 0
        completed_count = 0
        pending_bytes = 0

        for raw_batch in cached["batches"]:
            batch = dict(raw_batch)
            b_id = str(batch.get("batch_id", ""))
            state = str(batch.get("state", ""))
            batch_bytes = max(0, int(batch.get("total_bytes") or 0))
            if state == "completed" and (cleared_batch_id is None or b_id == cleared_batch_id):
                part_nums = [int(p) for p in (batch.get("part_numbers") or []) if p is not None]
                newest_mod = _parse_iso_time(batch.get("newest_modified_at"))
                settle_remaining: Optional[int] = None
                if not _parts_are_contiguous(part_nums):
                    state = "incomplete"
                elif settle > 0 and newest_mod is not None:
                    age_sec = (now - newest_mod).total_seconds()
                    if age_sec < settle:
                        state = "settling"
                        settle_remaining = max(1, int(settle - age_sec))
                    else:
                        state = "ready"
                else:
                    state = "ready"
                batch["state"] = state
                batch["settle_remaining_seconds"] = settle_remaining

            if state == "completed":
                completed_count += 1
            elif state == "incomplete":
                incomplete_count += 1
                pending_bytes += batch_bytes
            elif state == "settling":
                settling_count += 1
                pending_bytes += batch_bytes
            else:
                ready_count += 1
                pending_bytes += batch_bytes
            updated_batches.append(batch)

        state_order = {"ready": 0, "settling": 1, "incomplete": 2, "completed": 3}
        updated_batches.sort(key=lambda b: (state_order.get(b["state"], 9), b["batch_id"]))

        updated = dict(cached)
        updated["batches"] = updated_batches
        updated["summary"] = {
            "pending_batches": ready_count + settling_count + incomplete_count,
            "pending_bytes": pending_bytes,
            "ready_batches": ready_count,
            "settling_batches": settling_count,
            "incomplete_batches": incomplete_count,
            "completed_batches": completed_count,
        }
        return updated

    @app.delete("/api/accounts/{account_id}/batches")
    def reset_account_batches(
        account_id: int,
        request: Request,
        batch_id: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        """Clear processed_batches completed flag(s) for an account without starting a sync."""
        if coordinator.is_running:
            raise HTTPException(
                status_code=409,
                detail="Cannot clear synced batch status while a sync run is in progress.",
            )
        clean_batch_id = batch_id.strip() if batch_id else None
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            acc = db.get_account_by_id(account_id)
            if acc is None:
                raise HTTPException(status_code=404, detail="Account not found")
            cleared = db.clear_processed_batches(acc.name, batch_id=clean_batch_id or None)
            latest_exports = db.get_latest_export_timestamps()
            completed_counts = db.get_completed_batch_counts()

        logger.info(
            "Cleared %d processed_batches row(s) for account=%s (batch_id=%s)",
            cleared,
            acc.name,
            clean_batch_id or "all",
        )
        _audit_log(
            request,
            "account.reset_batches",
            account_id=account_id,
            account=acc.name,
            batch_id=clean_batch_id or "all",
            cleared=cleared,
        )

        updated_drive_status: Optional[dict[str, Any]] = None
        with drive_status_lock:
            cached = drive_status_cache.get(account_id)
            if cached is not None:
                updated_drive_status = _recompute_cached_drive_status_after_reset(
                    cached,
                    cleared_batch_id=clean_batch_id or None,
                )
                drive_status_cache[account_id] = updated_drive_status

        return {
            "account_id": account_id,
            "account_name": acc.name,
            "batch_id": clean_batch_id or None,
            "cleared_count": cleared,
            "account": acc.to_public_dict(
                last_export_at=latest_exports.get(acc.name),
                stale_threshold_days=config.stale_export_alert_days,
                completed_batches_count=completed_counts.get(acc.name, 0),
                delete_from_drive=config.delete_from_drive,
            ),
            "drive_status": updated_drive_status,
        }

    @app.delete("/api/accounts/{account_id}")
    def delete_account(account_id: int, request: Request) -> dict[str, Any]:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            existing = db.get_account_by_id(account_id)
            if existing is None:
                raise HTTPException(status_code=404, detail="Account not found")
            refresh_token = existing.refresh_token
            deleted = db.delete_account(account_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Account not found")
        with drive_status_lock:
            drive_status_cache.pop(account_id, None)
        token_revoked = oauth.revoke_token(refresh_token) if refresh_token else False
        _audit_log(
            request,
            "account.delete",
            account_id=account_id,
            account=existing.name,
            token_revoked=token_revoked,
        )
        return {"deleted": True, "token_revoked": token_revoked}

    # ------------------------------------------------------------------
    # Manual Sync Triggers & Run History
    # ------------------------------------------------------------------

    @app.post("/api/sync/run", status_code=202)
    def trigger_sync(payload: SyncTriggerRequest) -> dict[str, Any]:
        clean_batch_id = payload.batch_id.strip() if payload.batch_id else None
        try:
            coordinator.trigger_async(
                trigger="manual",
                dry_run=payload.dry_run,
                account_filter=payload.account,
                local_only=payload.local_only,
                force_resync=payload.force_resync,
                batch_filter=clean_batch_id or None,
            )
        except SyncAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "started": True,
            "dry_run": config.dry_run if payload.dry_run is None else payload.dry_run,
            "account": payload.account,
            "local_only": payload.local_only,
            "force_resync": payload.force_resync,
            "batch_id": clean_batch_id or None,
        }

    @app.post("/api/sync/cancel")
    def cancel_sync() -> dict[str, Any]:
        result = coordinator.request_cancel()
        if not result["cancelling"] and not result["stale_cleared"]:
            raise HTTPException(status_code=409, detail="No running sync to cancel")
        return result

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run_by_id(run_id: int) -> dict[str, Any]:
        result = coordinator.request_cancel(run_id=run_id)
        if not result["cancelling"] and not result["stale_cleared"]:
            raise HTTPException(status_code=404, detail="Running sync run not found")
        return result

    def _normalize_run_date_bound(
        raw: Optional[str],
        *,
        param_name: str,
        end_of_day: bool = False,
    ) -> Optional[str]:
        if raw is None:
            return None
        cleaned = raw.strip()
        if not cleaned:
            return None
        # Support date-only YYYY-MM-DD as well as full ISO-8601 timestamps
        if len(cleaned) == 10 and cleaned[4] == "-" and cleaned[7] == "-":
            try:
                base = datetime.strptime(cleaned, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail=f"Invalid {param_name} date: {raw!r}"
                ) from exc
            if end_of_day:
                base = base.replace(hour=23, minute=59, second=59, microsecond=999999)
            return base.isoformat()
        iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
        try:
            dt = datetime.fromisoformat(iso_candidate)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"Invalid {param_name} timestamp: {raw!r}"
            ) from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()

    @app.get("/api/runs")
    def list_runs(
        limit: int = Query(default=25, ge=1, le=500),
        status: Optional[list[str]] = Query(default=None),
        started_after: Optional[str] = Query(default=None),
        started_before: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        normalized_statuses: list[str] = []
        if status:
            for entry in status:
                for token in entry.split(","):
                    cleaned = token.strip()
                    if cleaned and cleaned not in normalized_statuses:
                        normalized_statuses.append(cleaned)
        after_iso = _normalize_run_date_bound(
            started_after, param_name="started_after", end_of_day=False
        )
        before_iso = _normalize_run_date_bound(
            started_before, param_name="started_before", end_of_day=True
        )
        active = coordinator.active_run
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            total = db.count_runs(
                statuses=normalized_statuses or None,
                started_after=after_iso,
                started_before=before_iso,
            )
            runs = []
            for r in db.list_recent_runs(
                limit=limit,
                statuses=normalized_statuses or None,
                started_after=after_iso,
                started_before=before_iso,
            ):
                item = r.to_dict()
                if active is not None and active.run_id == r.id and item.get("status") == "running":
                    item["summary"] = active.progress.snapshot_summary()
                    item["progress"] = active.progress.snapshot()
                log_file = run_log_path(config.run_logs_dir, r.id)
                if log_file.is_file():
                    item["has_log"] = True
                    try:
                        item["log_size_bytes"] = log_file.stat().st_size
                    except OSError:
                        item["log_size_bytes"] = None
                else:
                    item["has_log"] = False
                    item["log_size_bytes"] = None
                runs.append(item)
        return {"runs": runs, "total": total}

    @app.get("/api/runs/{run_id}/logs", response_model=None)
    def get_run_logs(
        run_id: int,
        download: bool = Query(default=False),
    ) -> Any:
        if run_id < 1:
            raise HTTPException(status_code=400, detail="Invalid run ID")
        log_file = run_log_path(config.run_logs_dir, run_id)
        if not _is_within(log_file, config.run_logs_dir) or not log_file.is_file():
            raise HTTPException(status_code=404, detail="No log file recorded for this run")
        if download:
            return FileResponse(
                str(log_file),
                media_type="text/plain; charset=utf-8",
                filename=f"photounbox-run-{run_id}.log",
            )
        content, size_bytes, truncated = read_run_log(log_file)
        active = coordinator.active_run
        return {
            "run_id": run_id,
            "content": content,
            "size_bytes": size_bytes,
            "truncated": truncated,
            "running": bool(active is not None and active.run_id == run_id),
        }

    @app.delete("/api/runs/{run_id}")
    def delete_run(run_id: int, request: Request) -> dict[str, Any]:
        if run_id < 1:
            raise HTTPException(status_code=400, detail="Invalid run ID")
        active = coordinator.active_run
        if active is not None and active.run_id == run_id:
            raise HTTPException(
                status_code=409,
                detail="Cannot delete a sync run while it is currently running.",
            )
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            existing = db.get_sync_run_by_id(run_id)
            if existing is None:
                raise HTTPException(status_code=404, detail="Sync run not found")
            if existing.status == "running":
                raise HTTPException(
                    status_code=409,
                    detail="Cannot delete a sync run marked as running. Stop or clear it first.",
                )
            deleted = db.delete_sync_run(run_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Sync run not found")

        log_file = run_log_path(config.run_logs_dir, run_id)
        if _is_within(log_file, config.run_logs_dir):
            try:
                log_file.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not delete log file for run #%d: %s", run_id, exc)
        _audit_log(request, "run.delete", run_id=run_id)
        return {"deleted": True, "id": run_id}

    # ------------------------------------------------------------------
    # /dupes_review/ Visual Side-by-Side Viewer & Purge
    # ------------------------------------------------------------------

    thumb_cache_dir = thumb_cache_root(config.data_dir)
    media_path_cache: OrderedDict[int, Path] = OrderedDict()
    media_path_cache_lock = threading.Lock()
    MAX_PATH_CACHE_ENTRIES = 4096

    media_metadata_cache: OrderedDict[int, tuple[int, int, dict[str, Any]]] = OrderedDict()
    media_metadata_cache_lock = threading.Lock()
    MAX_METADATA_CACHE_ENTRIES = 256

    def _cache_media_path(record_id: Optional[int], dest_path: str) -> None:
        if record_id is None:
            return
        path = Path(dest_path)
        with media_path_cache_lock:
            media_path_cache[record_id] = path
            media_path_cache.move_to_end(record_id)
            while len(media_path_cache) > MAX_PATH_CACHE_ENTRIES:
                media_path_cache.popitem(last=False)

    def _evict_media_path(record_ids: Iterable[int]) -> None:
        with media_path_cache_lock:
            for rec_id in record_ids:
                media_path_cache.pop(rec_id, None)

    def _resolve_media_path(record_id: int, *, bypass_cache: bool = False) -> Optional[Path]:
        if not bypass_cache:
            with media_path_cache_lock:
                cached = media_path_cache.get(record_id)
                if cached is not None:
                    media_path_cache.move_to_end(record_id)
                    return cached
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            rec = db.get_by_id(record_id)
        if rec is None:
            _evict_media_path([record_id])
            return None
        path = Path(rec.dest_path)
        _cache_media_path(record_id, rec.dest_path)
        return path

    def _thumb_shard_dir(record_id: int) -> Path:
        return thumb_shard_dir(config.data_dir, record_id)

    def _evict_thumb_cache(record_ids: Iterable[int]) -> None:
        ids = list(record_ids)
        _evict_media_path(ids)
        with media_metadata_cache_lock:
            for rec_id in ids:
                media_metadata_cache.pop(rec_id, None)
        evict_thumb_cache(config.data_dir, ids)

    @app.get("/api/dupes")
    def list_dupes(
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=12, ge=1, le=100),
        offset: Optional[int] = Query(default=None, ge=0),
        account: Optional[str] = Query(default=None),
        max_distance: Optional[int] = Query(default=None, ge=0, le=64),
        match_reason: Optional[str] = Query(default=None),
        sort: str = Query(default="closest"),
        order: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        sort_aliases = {
            "closest": "closest",
            "captured": "captured",
            "newest": "captured",
            "size": "size",
            "largest": "size",
        }
        clean_sort = sort_aliases.get(sort, "closest")
        default_order = "asc" if clean_sort == "closest" else "desc"
        clean_order = order.lower() if order and order.lower() in {"asc", "desc"} else default_order
        clean_account = account.strip() if account and account.strip() else None
        clean_reason = (
            match_reason.strip().lower()
            if match_reason and match_reason.strip().lower() in {"phash", "google_edit"}
            else None
        )
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            total, pairs = db.list_quarantined_pairs_paginated(
                page=page,
                page_size=page_size,
                offset=offset,
                account=clean_account,
                max_distance=max_distance,
                match_reason=clean_reason,
                sort=clean_sort,
                order=clean_order,
            )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        effective_offset = offset if offset is not None else (page - 1) * page_size
        items = [
            {
                "loser": _serialize_media_summary(loser),
                "winner": _serialize_media_summary(winner),
                "hamming_distance": loser.hamming_distance,
                "match_reason": loser.match_reason or "phash",
            }
            for loser, winner in pairs
        ]
        return {
            "count": total,
            "total": total,
            "page": page,
            "page_size": page_size,
            "offset": effective_offset,
            "has_more": (effective_offset + len(items)) < total,
            "total_pages": total_pages,
            "sort": clean_sort,
            "order": clean_order,
            "dupes": items,
        }

    @app.get("/api/dupes/groups")
    def list_dupe_groups(
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=12, ge=1, le=100),
        offset: Optional[int] = Query(default=None, ge=0),
        account: Optional[str] = Query(default=None),
        max_distance: Optional[int] = Query(default=None, ge=0, le=64),
        match_reason: Optional[str] = Query(default=None),
        sort: str = Query(default="closest"),
        order: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        """Return quarantined duplicates grouped by winner (duplicate_of_id).

        When filters are active, any group where at least one photo matches is returned in full.
        """
        sort_aliases = {
            "closest": "closest",
            "captured": "captured",
            "newest": "captured",
            "size": "size",
            "largest": "size",
            "group_size": "group_size",
        }
        clean_sort = sort_aliases.get(sort, "closest")
        default_order = "asc" if clean_sort == "closest" else "desc"
        clean_order = order.lower() if order and order.lower() in {"asc", "desc"} else default_order
        clean_account = account.strip() if account and account.strip() else None
        clean_reason = (
            match_reason.strip().lower()
            if match_reason and match_reason.strip().lower() in {"phash", "google_edit"}
            else None
        )
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            total_groups, total_quarantined, raw_groups = db.list_quarantined_groups_paginated(
                page=page,
                page_size=page_size,
                offset=offset,
                account=clean_account,
                max_distance=max_distance,
                match_reason=clean_reason,
                sort=clean_sort,
                order=clean_order,
            )

        total_pages = math.ceil(total_groups / page_size) if total_groups > 0 else 0
        effective_offset = offset if offset is not None else (page - 1) * page_size

        serialized_groups: list[dict[str, Any]] = []
        for g in raw_groups:
            winner_summary = _serialize_media_summary(g["winner"])
            loser_summaries = [
                s
                for s in (_serialize_media_summary(l) for l in g["losers"])
                if s is not None
            ]
            members: list[dict[str, Any]] = []
            if winner_summary is not None:
                members.append({**winner_summary, "is_winner": True, "distance": 0})
            for ls in loser_summaries:
                members.append(
                    {
                        **ls,
                        "is_winner": False,
                        "distance": ls.get("hamming_distance"),
                    }
                )
            serialized_groups.append(
                {
                    "group_id": g["group_id"],
                    "member_count": g["member_count"],
                    "quarantined_count": len(loser_summaries),
                    "min_distance": g["min_distance"],
                    "max_distance": g["max_distance"],
                    "match_reasons": g["match_reasons"],
                    "capture_date": g["capture_date"],
                    "total_quarantined_bytes": g["total_quarantined_bytes"],
                    "winner": winner_summary,
                    "losers": loser_summaries,
                    "members": members,
                }
            )

        return {
            "count": total_groups,
            "total": total_groups,
            "total_groups": total_groups,
            "total_quarantined": total_quarantined,
            "page": page,
            "page_size": page_size,
            "offset": effective_offset,
            "has_more": (effective_offset + len(serialized_groups)) < total_groups,
            "total_pages": total_pages,
            "sort": clean_sort,
            "order": clean_order,
            "groups": serialized_groups,
        }

    @app.post("/api/dupes/groups/resolve")
    def resolve_dupe_group(payload: ResolveDupeGroupRequest, request: Request) -> dict[str, Any]:
        """Atomically keep selected photo IDs in /photos/ and permanently purge unselected IDs.

        When 2+ photos are kept together, their pairwise IDs are stored in ignored_dupe_pairs
        so future library scans will not re-quarantine them.
        """
        keep_ids = list(dict.fromkeys(int(i) for i in payload.keep_ids))
        purge_ids = list(dict.fromkeys(int(i) for i in payload.purge_ids))
        if not keep_ids and not purge_ids:
            raise HTTPException(
                status_code=400,
                detail="At least one keep_id or purge_id must be provided.",
            )
        overlap = set(keep_ids) & set(purge_ids)
        if overlap:
            raise HTTPException(
                status_code=400,
                detail=f"Record IDs cannot appear in both keep_ids and purge_ids: {sorted(overlap)}",
            )

        all_ids = [*keep_ids, *purge_ids]
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            records: dict[int, MediaRecord] = {}
            for rec_id in all_ids:
                rec = db.get_by_id(rec_id)
                if rec is None:
                    raise HTTPException(status_code=404, detail=f"Media record {rec_id} not found")
                if rec.status not in ("active", "quarantined"):
                    raise HTTPException(
                        status_code=409,
                        detail=f"Media record {rec_id} has status '{rec.status}' and cannot be resolved.",
                    )
                file_path = Path(rec.dest_path)
                expected_root = (
                    config.photos_dir if rec.status == "active" else config.dupes_review_dir
                )
                if not _is_within(file_path, expected_root):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Refusing to modify file outside expected directory for record {rec_id}.",
                    )
                if rec_id in keep_ids and rec.status == "quarantined" and not file_path.is_file():
                    raise HTTPException(
                        status_code=404,
                        detail=f"Quarantined file missing on disk for '{rec.original_filename}'.",
                    )
                records[rec_id] = rec

            # Stage any active files marked for purge into /dupes_review/ first for rollback safety
            staged_active_purges: list[tuple[int, Path, Path]] = []  # (id, orig_photos_path, staged_path)
            promoted_moves: list[tuple[int, Path, Path]] = []  # (id, orig_quarantine_path, new_photos_path)
            reserved_photo_paths: set[Path] = set()
            reserved_staging_paths: set[Path] = set()

            def _rollback_moves() -> None:
                for _rid, orig_q, new_p in reversed(promoted_moves):
                    try:
                        if new_p.is_file():
                            atomic_move_file(new_p, orig_q)
                    except Exception:
                        logger.exception("Failed rolling back promoted file %s -> %s", new_p, orig_q)
                for _rid, orig_p, staged_p in reversed(staged_active_purges):
                    try:
                        if staged_p.is_file():
                            atomic_move_file(staged_p, orig_p)
                    except Exception:
                        logger.exception("Failed rolling back staged active file %s -> %s", staged_p, orig_p)

            try:
                for rec_id in purge_ids:
                    rec = records[rec_id]
                    if rec.status == "active":
                        src_path = Path(rec.dest_path)
                        if src_path.is_file():
                            stage_path = resolve_quarantine_path(
                                config.dupes_review_dir,
                                rec.source_account,
                                rec.export_batch_id,
                                rec.original_filename,
                                reserved_paths=reserved_staging_paths,
                            )
                            atomic_move_file(src_path, stage_path)
                            staged_active_purges.append((rec_id, src_path, stage_path))

                promoted_dests: dict[int, str] = {}
                for rec_id in keep_ids:
                    rec = records[rec_id]
                    if rec.status == "quarantined":
                        src_path = Path(rec.dest_path)
                        dt_local = _record_local_datetime(rec, config.tz)
                        dest_path = resolve_destination_path(
                            config.photos_dir,
                            dt_local,
                            rec.original_filename,
                            rename_pattern=config.rename_pattern,
                            is_edited=rec.is_edited,
                            reserved_paths=reserved_photo_paths,
                            account=rec.source_account,
                        )
                        atomic_move_file(src_path, dest_path)
                        promoted_moves.append((rec_id, src_path, dest_path))
                        promoted_dests[rec_id] = str(dest_path)
            except Exception:
                _rollback_moves()
                raise

            try:
                ignored_added = db.resolve_dupe_group(
                    promoted_dests=promoted_dests,
                    kept_ids=keep_ids,
                    purged_ids=purge_ids,
                )
            except ValueError as exc:
                _rollback_moves()
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except Exception:
                _rollback_moves()
                raise

            # DB transaction succeeded -> permanently delete purged files from disk
            for _rid, orig_p, staged_p in staged_active_purges:
                staged_p.unlink(missing_ok=True)
                cleanup_empty_dirs(orig_p.parent, config.photos_dir)

            for rec_id in purge_ids:
                rec = records[rec_id]
                if rec.status == "quarantined":
                    q_path = Path(rec.dest_path)
                    if q_path.exists():
                        q_path.unlink(missing_ok=True)

        _evict_thumb_cache(all_ids)
        logger.info(
            "Resolved dupe group: kept=%d (promoted=%d) purged=%d ignored_pairs_added=%d",
            len(keep_ids),
            len(promoted_dests),
            len(purge_ids),
            ignored_added,
        )
        _audit_log(
            request,
            "dupes.resolve_group",
            kept=len(keep_ids),
            promoted=len(promoted_dests),
            purged=len(purge_ids),
        )
        return {
            "resolved": True,
            "kept_ids": keep_ids,
            "promoted_ids": list(promoted_dests.keys()),
            "purged_ids": purge_ids,
            "ignored_pairs_added": ignored_added,
            "restored_paths": {str(k): v for k, v in promoted_dests.items()},
        }

    @app.post("/api/dupes/scan")
    def scan_library_dupes_api(
        payload: Optional[ScanDupesRequest] = Body(default=None),
    ) -> dict[str, Any]:
        """Scan existing active /photos/ for perceptual duplicates & burst groups (preview or live)."""
        req = payload or ScanDupesRequest()
        try:
            summary = coordinator.run_scan_dupes(
                threshold=req.threshold,
                window_seconds=req.window_seconds,
                account=req.account,
                dry_run=bool(req.dry_run),
                recompute_missing=bool(req.recompute_missing),
                respect_ignored=bool(req.respect_ignored),
            )
        except SyncAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not req.dry_run and summary.photos_quarantined > 0:
            # Clear cached paths so thumbnail endpoints immediately read updated /dupes_review/ paths
            with media_path_cache_lock:
                media_path_cache.clear()
        return summary.to_dict()

    @app.get("/api/media/thumb/{record_id}")
    def media_thumbnail(record_id: int, size: int = Query(default=480, ge=64, le=1200)) -> Response:
        file_path = _resolve_media_path(record_id)
        if file_path is None:
            raise HTTPException(status_code=404, detail="Media record not found")

        try:
            src_stat = file_path.stat()
        except OSError:
            # Re-check DB once in case a background sync/reconcile moved the file
            file_path = _resolve_media_path(record_id, bypass_cache=True)
            if file_path is None:
                raise HTTPException(status_code=404, detail="Media record not found")
            try:
                src_stat = file_path.stat()
            except OSError as exc:
                raise HTTPException(status_code=404, detail="Media file not found on disk") from exc

        if not (
            _is_within(file_path, config.photos_dir)
            or _is_within(file_path, config.dupes_review_dir)
        ):
            raise HTTPException(status_code=403, detail="Media path outside allowed directories")
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="Media file not found on disk")

        if file_path.suffix.lower() in VIDEO_EXTENSIONS:
            raise HTTPException(
                status_code=415,
                detail=(
                    f"Server-side video thumbnails are disabled for {file_path.name}; "
                    f"stream video via /api/media/file/{record_id}"
                ),
            )

        cache_headers = {"Cache-Control": "private, max-age=86400"}
        cache_filename = f"{record_id}_{size}_{src_stat.st_mtime_ns}.jpg"
        shard_dir = _thumb_shard_dir(record_id)
        cache_path = shard_dir / cache_filename
        if cache_path.is_file():
            return FileResponse(str(cache_path), media_type="image/jpeg", headers=cache_headers)
        legacy_cache_path = thumb_cache_dir / cache_filename
        if legacy_cache_path.is_file():
            return FileResponse(str(legacy_cache_path), media_type="image/jpeg", headers=cache_headers)

        ensure_heif_registered()
        is_grid_thumb = size <= 480
        resampling = Image.Resampling.BILINEAR if is_grid_thumb else Image.Resampling.LANCZOS
        with _THUMB_DECODE_SEMAPHORE:
            # Re-check cache after acquiring semaphore in case a peer request finished it
            if cache_path.is_file():
                return FileResponse(str(cache_path), media_type="image/jpeg", headers=cache_headers)
            try:
                with Image.open(file_path) as img:
                    if (img.format or "").upper() == "JPEG":
                        try:
                            img.draft("RGB", (size, size))
                        except Exception:
                            pass
                    transposed = ImageOps.exif_transpose(img).convert("RGB")
                    transposed.thumbnail((size, size), resampling)
                    buf = BytesIO()
                    transposed.save(
                        buf,
                        format="JPEG",
                        quality=80,
                        optimize=not is_grid_thumb,
                    )
                    jpeg_bytes = buf.getvalue()
            except Exception as exc:
                raise HTTPException(
                    status_code=415, detail=f"Cannot render thumbnail for {file_path.name}: {exc}"
                ) from exc

            try:
                shard_dir.mkdir(parents=True, exist_ok=True)
                # Clean stale mtime variants inside this 1/256 shard bucket only
                for old_cached in shard_dir.glob(f"{record_id}_{size}_*.jpg"):
                    if old_cached != cache_path:
                        old_cached.unlink(missing_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".tmp_{record_id}_{size}_",
                    suffix=".jpg",
                    dir=str(shard_dir),
                )
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(jpeg_bytes)
                    os.replace(tmp_name, cache_path)
                except Exception:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
                    raise
                return FileResponse(str(cache_path), media_type="image/jpeg", headers=cache_headers)
            except OSError:
                return Response(
                    content=jpeg_bytes,
                    media_type="image/jpeg",
                    headers=cache_headers,
                )

    @app.get("/api/media/file/{record_id}")
    def media_file(
        record_id: int,
        download: bool = Query(default=False),
    ) -> FileResponse:
        """Serve an original photo or Range-streamable video from /photos or /dupes_review."""
        file_path = _resolve_media_path(record_id)
        if file_path is None:
            raise HTTPException(status_code=404, detail="Media record not found")

        if not file_path.is_file():
            file_path = _resolve_media_path(record_id, bypass_cache=True)
            if file_path is None:
                raise HTTPException(status_code=404, detail="Media record not found")
            if not file_path.is_file():
                raise HTTPException(status_code=404, detail="Media file not found on disk")

        if not (
            _is_within(file_path, config.photos_dir)
            or _is_within(file_path, config.dupes_review_dir)
        ):
            raise HTTPException(status_code=403, detail="Media path outside allowed directories")

        guessed_type, _ = mimetypes.guess_type(file_path.name)
        media_type = guessed_type or "application/octet-stream"
        headers = {"Cache-Control": "private, max-age=3600"}
        if download:
            return FileResponse(
                str(file_path),
                media_type=media_type,
                filename=file_path.name,
                headers=headers,
            )
        return FileResponse(
            str(file_path),
            media_type=media_type,
            headers=headers,
        )

    @app.get("/api/media/metadata/{record_id}")
    def media_metadata(record_id: int) -> dict[str, Any]:
        """Return PhotoUnbox DB details plus rich embedded EXIF/XMP/IPTC/QuickTime metadata."""
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            rec = db.get_by_id(record_id)
            if rec is None:
                raise HTTPException(status_code=404, detail="Media record not found")
            companions = db.find_live_photo_companions([rec]) if rec.status == "active" else {}

        file_path = Path(rec.dest_path)
        if not (
            _is_within(file_path, config.photos_dir)
            or _is_within(file_path, config.dupes_review_dir)
        ):
            raise HTTPException(status_code=403, detail="Media path outside allowed directories")
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="Media file not found on disk")

        try:
            file_stat = file_path.stat()
            mtime_ns = file_stat.st_mtime_ns
            actual_size = file_stat.st_size
        except OSError as exc:
            raise HTTPException(status_code=404, detail="Media file not found on disk") from exc

        exif_dict: Optional[dict[str, Any]] = None
        with media_metadata_cache_lock:
            cached = media_metadata_cache.get(record_id)
            if cached is not None and cached[0] == mtime_ns and cached[1] == actual_size:
                media_metadata_cache.move_to_end(record_id)
                exif_dict = dict(cached[2])

        if exif_dict is None:
            try:
                detailed = _get_exiftool().read_detailed_metadata(file_path, config.get_zoneinfo())
                exif_dict = detailed.to_dict()
            except ExifToolError as exc:
                logger.warning("Could not read detailed EXIF for record %d (%s): %s", record_id, file_path.name, exc)
                exif_dict = {
                    "exif_available": False,
                    "capture_date_utc": None,
                    "capture_date_raw": None,
                    "timezone_offset": None,
                    "gps": None,
                    "description": None,
                    "rating": None,
                    "favorited": False,
                    "people": [],
                    "keywords": [],
                    "width": rec.width,
                    "height": rec.height,
                    "megapixels": (
                        round((rec.width * rec.height) / 1_000_000.0, 2)
                        if rec.width and rec.height
                        else None
                    ),
                    "file_type": file_path.suffix.lstrip(".").upper() or None,
                    "mime_type": mimetypes.guess_type(file_path.name)[0],
                    "orientation": None,
                    "color_space": None,
                    "camera_make": None,
                    "camera_model": None,
                    "lens_model": None,
                    "software": None,
                    "focal_length_mm": None,
                    "focal_length_35mm": None,
                    "aperture": None,
                    "exposure_time": None,
                    "shutter_speed": None,
                    "iso": None,
                    "exposure_bias": None,
                    "flash": None,
                    "white_balance": None,
                    "duration_seconds": None,
                    "frame_rate": None,
                    "video_codec": None,
                    "audio_codec": None,
                    "bitrate_bps": None,
                }
            else:
                with media_metadata_cache_lock:
                    media_metadata_cache[record_id] = (mtime_ns, actual_size, dict(exif_dict))
                    media_metadata_cache.move_to_end(record_id)
                    while len(media_metadata_cache) > MAX_METADATA_CACHE_ENTRIES:
                        media_metadata_cache.popitem(last=False)

        is_video = file_path.suffix.lower() in VIDEO_EXTENSIONS
        live_video = companions.get(rec.id, [None])[0] if rec.id is not None else None
        width = rec.width or exif_dict.get("width")
        height = rec.height or exif_dict.get("height")
        if exif_dict.get("megapixels") is None and width and height:
            exif_dict["megapixels"] = round((int(width) * int(height)) / 1_000_000.0, 2)

        return {
            "record": {
                "id": rec.id,
                "original_filename": rec.original_filename,
                "filename": file_path.name,
                "dest_path": rec.dest_path,
                "media_type": "video" if is_video else "image",
                "status": rec.status,
                "file_size": actual_size,
                "width": width,
                "height": height,
                "has_gps": bool(rec.has_gps or exif_dict.get("gps") is not None),
                "has_description": bool(rec.has_description or exif_dict.get("description")),
                "capture_date": rec.capture_date,
                "capture_epoch": rec.capture_epoch,
                "source_account": rec.source_account,
                "export_batch_id": rec.export_batch_id,
                "processed_at": rec.processed_at,
                "is_edited": rec.is_edited,
                "edit_rank": rec.edit_rank,
                "base_stem": rec.base_stem,
                "match_reason": rec.match_reason,
                "raw_sha256": rec.raw_sha256,
                "final_sha256": rec.final_sha256,
                "phash": rec.phash,
                "file_url": f"/api/media/file/{rec.id}" if rec.id is not None else None,
                "live_video": (
                    {
                        "id": live_video.id,
                        "filename": Path(live_video.dest_path).name,
                        "dest_path": live_video.dest_path,
                        "file_size": live_video.file_size,
                        "file_url": f"/api/media/file/{live_video.id}",
                    }
                    if live_video is not None and live_video.id is not None
                    else None
                ),
            },
            "exif": exif_dict,
        }

    @app.get("/api/media/maps/{record_id}")
    def media_google_maps(record_id: int) -> RedirectResponse:
        """Read embedded GPS coordinates from a media file and redirect to Google Maps."""
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            rec = db.get_by_id(record_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="Media record not found")

        file_path = Path(rec.dest_path)
        if not (
            _is_within(file_path, config.photos_dir)
            or _is_within(file_path, config.dupes_review_dir)
        ):
            raise HTTPException(status_code=403, detail="Media path outside allowed directories")
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="Media file not found on disk")

        try:
            meta = _get_exiftool().read_metadata(file_path, config.get_zoneinfo())
        except ExifToolError as exc:
            raise HTTPException(
                status_code=500, detail=f"Could not read GPS metadata: {exc}"
            ) from exc

        if meta.gps is None:
            raise HTTPException(
                status_code=404,
                detail="No GPS coordinates found in this media file",
            )

        lat = f"{meta.gps.latitude:.7f}".rstrip("0").rstrip(".")
        lon = f"{meta.gps.longitude:.7f}".rstrip("0").rstrip(".")
        return RedirectResponse(
            url=f"https://www.google.com/maps?q={lat},{lon}",
            status_code=302,
        )

    # ------------------------------------------------------------------
    # Photo Library Browser (/photos) & Permanent Purge
    # ------------------------------------------------------------------

    @app.get("/api/library/timeline")
    def api_library_timeline(
        account: Optional[str] = Query(default=None),
        media_type: Optional[str] = Query(default=None),
        search: Optional[str] = Query(default=None),
        sort: str = Query(default="newest"),
    ) -> dict[str, Any]:
        clean_account = account.strip() if account and account.strip() else None
        clean_type = (
            media_type.strip().lower()
            if media_type and media_type.strip().lower() in {"photo", "video"}
            else None
        )
        clean_search = search.strip() if search and search.strip() else None
        clean_sort = "oldest" if sort == "oldest" else "newest"
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            timeline = db.list_library_timeline(
                tz_name=config.tz,
                account=clean_account,
                media_type=clean_type,
                search=clean_search,
                sort=clean_sort,
            )
        return {
            **timeline,
            "sort": clean_sort,
        }

    @app.get("/api/library/media")
    def api_library_media(
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=80, ge=1, le=200),
        account: Optional[str] = Query(default=None),
        media_type: Optional[str] = Query(default=None),
        search: Optional[str] = Query(default=None),
        sort: str = Query(default="newest"),
    ) -> dict[str, Any]:
        clean_account = account.strip() if account and account.strip() else None
        clean_type = (
            media_type.strip().lower()
            if media_type and media_type.strip().lower() in {"photo", "video"}
            else None
        )
        clean_search = search.strip() if search and search.strip() else None
        clean_sort = "oldest" if sort == "oldest" else "newest"
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            total, records = db.list_library_media(
                offset=offset,
                limit=limit,
                account=clean_account,
                media_type=clean_type,
                search=clean_search,
                sort=clean_sort,
            )
            companions = db.find_live_photo_companions(records)

        items = []
        for rec in records:
            _cache_media_path(rec.id, rec.dest_path)
            live_video = companions.get(rec.id, [None])[0] if rec.id is not None else None
            if live_video is not None:
                _cache_media_path(live_video.id, live_video.dest_path)
            items.append(_serialize_library_item(rec, config.tz, live_video=live_video))
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "has_more": (offset + len(items)) < total,
            "sort": clean_sort,
            "items": items,
        }

    @app.post("/api/library/purge")
    def api_library_purge(payload: LibraryPurgeRequest, request: Request) -> dict[str, Any]:
        """Permanently delete active /photos items (plus paired Live Photo videos) and mark purged."""
        unique_ids = list(dict.fromkeys(int(i) for i in payload.ids))
        if not unique_ids:
            return {
                "purged_count": 0,
                "purged_ids": [],
                "purged_live_video_ids": [],
                "purged_live_videos_count": 0,
            }

        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            primary_records: list[MediaRecord] = []
            for rec_id in unique_ids:
                rec = db.get_by_id(rec_id)
                if rec is None or rec.status != "active":
                    continue
                primary_records.append(rec)

            if not primary_records:
                return {
                    "purged_count": 0,
                    "purged_ids": [],
                    "purged_live_video_ids": [],
                    "purged_live_videos_count": 0,
                }

            primary_id_set = {rec.id for rec in primary_records if rec.id is not None}
            live_video_records: list[MediaRecord] = []
            seen_live_ids: set[int] = set()
            if payload.include_live_videos:
                companions_map = db.find_live_photo_companions(primary_records)
                for comps in companions_map.values():
                    for comp in comps:
                        if (
                            comp.id is not None
                            and comp.id not in primary_id_set
                            and comp.id not in seen_live_ids
                        ):
                            seen_live_ids.add(comp.id)
                            live_video_records.append(comp)

            all_targets = [*primary_records, *live_video_records]
            paths_to_delete: list[tuple[int, Path]] = []
            for rec in all_targets:
                if rec.id is None:
                    continue
                file_path = Path(rec.dest_path)
                if not _is_within(file_path, config.photos_dir):
                    raise HTTPException(
                        status_code=400,
                        detail="Refusing to delete file outside /photos/",
                    )
                paths_to_delete.append((rec.id, file_path))

            for _rec_id, file_path in paths_to_delete:
                if file_path.exists():
                    file_path.unlink()
                    cleanup_empty_dirs(file_path.parent, config.photos_dir)

            target_ids = [rec_id for rec_id, _ in paths_to_delete]
            purged_ids = db.mark_purged_any_many(target_ids)

        _evict_thumb_cache(purged_ids)
        purged_set = set(purged_ids)
        purged_live_ids = [
            rec.id
            for rec in live_video_records
            if rec.id is not None and rec.id in purged_set
        ]
        logger.info(
            "Purged %d active library file(s) from /photos (including %d paired Live Photo video(s))",
            len(purged_ids),
            len(purged_live_ids),
        )
        _audit_log(
            request,
            "library.purge",
            purged_count=len(purged_ids),
            live_videos=len(purged_live_ids),
        )
        return {
            "purged_count": len(purged_ids),
            "purged_ids": purged_ids,
            "purged_live_video_ids": purged_live_ids,
            "purged_live_videos_count": len(purged_live_ids),
        }

    def _purge_single_record(db: DedupeDB, record_id: int) -> bool:
        rec = db.get_by_id(record_id)
        if rec is None or rec.status != "quarantined":
            return False
        file_path = Path(rec.dest_path)
        # Strict safety check: ONLY ever delete files inside /dupes_review/
        if not _is_within(file_path, config.dupes_review_dir):
            raise HTTPException(
                status_code=400,
                detail="Refusing to delete file outside /dupes_review/",
            )
        if file_path.exists():
            file_path.unlink()
        db.mark_purged(record_id)
        _evict_thumb_cache([record_id])
        return True

    @app.post("/api/dupes/purge-batch")
    def purge_batch_dupes(payload: PurgeBatchRequest, request: Request) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(payload.ids))
        if not unique_ids:
            return {"purged_count": 0}
        purged_ids: list[int] = []
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            to_delete: list[tuple[int, Path]] = []
            for record_id in unique_ids:
                rec = db.get_by_id(record_id)
                if rec is None or rec.status != "quarantined":
                    continue
                file_path = Path(rec.dest_path)
                if not _is_within(file_path, config.dupes_review_dir):
                    raise HTTPException(
                        status_code=400,
                        detail="Refusing to delete file outside /dupes_review/",
                    )
                to_delete.append((record_id, file_path))

            for record_id, file_path in to_delete:
                if file_path.exists():
                    file_path.unlink()
                purged_ids.append(record_id)

            if purged_ids:
                db.mark_purged_many(purged_ids)
        _evict_thumb_cache(purged_ids)
        _audit_log(request, "dupes.purge_batch", purged_count=len(purged_ids))
        return {"purged_count": len(purged_ids)}

    @app.post("/api/dupes/purge-all")
    def purge_all_dupes(
        request: Request,
        payload: Optional[PurgeAllRequest] = Body(default=None),
    ) -> dict[str, Any]:
        clean_account = (
            payload.account.strip()
            if payload and payload.account and payload.account.strip()
            else None
        )
        max_distance = payload.max_distance if payload is not None else None
        clean_reason = (
            payload.match_reason.strip().lower()
            if payload
            and payload.match_reason
            and payload.match_reason.strip().lower() in {"phash", "google_edit"}
            else None
        )
        include_group_siblings = bool(payload.include_group_siblings) if payload is not None else False
        purged_ids: list[int] = []
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            if include_group_siblings and (
                clean_account is not None or max_distance is not None or clean_reason is not None
            ):
                rows = db.list_quarantined_files_for_matching_groups(
                    account=clean_account,
                    max_distance=max_distance,
                    match_reason=clean_reason,
                )
            else:
                rows = db.list_all_quarantined_files(
                    account=clean_account,
                    max_distance=max_distance,
                    match_reason=clean_reason,
                )
            to_delete: list[tuple[int, Path]] = []
            for record_id, dest_path in rows:
                file_path = Path(dest_path)
                if not _is_within(file_path, config.dupes_review_dir):
                    raise HTTPException(
                        status_code=400,
                        detail="Refusing to delete file outside /dupes_review/",
                    )
                to_delete.append((record_id, file_path))

            for record_id, file_path in to_delete:
                if file_path.exists():
                    file_path.unlink()
                purged_ids.append(record_id)

            if purged_ids:
                db.mark_purged_many(purged_ids)
        _evict_thumb_cache(purged_ids)
        filtered = bool(
            clean_account is not None or max_distance is not None or clean_reason is not None
        )
        _audit_log(
            request,
            "dupes.purge_all",
            purged_count=len(purged_ids),
            filtered=filtered,
            account=clean_account,
        )
        return {
            "purged_count": len(purged_ids),
            "filtered": filtered,
        }

    @app.post("/api/dupes/restore-all")
    def restore_all_dupes(
        request: Request,
        payload: Optional[RestoreAllDupesRequest] = Body(default=None),
    ) -> dict[str, Any]:
        """Restore all (or filtered) quarantined duplicates back to /photos/YYYY/MM/ as active.

        Optionally records co-kept group pairs in ignored_dupe_pairs when remember_ignored_pairs=True.
        """
        clean_account = (
            payload.account.strip()
            if payload and payload.account and payload.account.strip()
            else None
        )
        max_distance = payload.max_distance if payload is not None else None
        clean_reason = (
            payload.match_reason.strip().lower()
            if payload
            and payload.match_reason
            and payload.match_reason.strip().lower() in {"phash", "google_edit"}
            else None
        )
        remember_ignored = bool(payload.remember_ignored_pairs) if payload is not None else False
        has_filters = bool(
            clean_account is not None or max_distance is not None or clean_reason is not None
        )

        restored_ids: list[int] = []
        missing_count = 0
        ignored_pairs_added = 0
        reserved_photo_paths: set[Path] = set()

        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            groups = db._collect_filtered_dupe_groups(
                account=clean_account,
                max_distance=max_distance,
                match_reason=clean_reason,
            )

            # Validate all target paths before moving any files
            for g in groups:
                for loser in g["losers"]:
                    src_path = Path(loser.dest_path)
                    if not _is_within(src_path, config.dupes_review_dir):
                        raise HTTPException(
                            status_code=400,
                            detail="Refusing to move file outside /dupes_review/",
                        )

            for g in groups:
                winner = g["winner"]
                group_restored_ids: list[int] = []
                for loser in g["losers"]:
                    if loser.id is None:
                        continue
                    src_path = Path(loser.dest_path)
                    if not src_path.is_file():
                        missing_count += 1
                        continue
                    dt_local = _record_local_datetime(loser, config.tz)
                    dest_path = resolve_destination_path(
                        config.photos_dir,
                        dt_local,
                        loser.original_filename,
                        rename_pattern=config.rename_pattern,
                        is_edited=loser.is_edited,
                        reserved_paths=reserved_photo_paths,
                        account=loser.source_account,
                    )
                    atomic_move_file(src_path, dest_path)
                    if db.mark_restored_active(loser.id, dest_path=str(dest_path)):
                        restored_ids.append(loser.id)
                        group_restored_ids.append(loser.id)

                if remember_ignored and group_restored_ids:
                    kept_group_ids = list(group_restored_ids)
                    if winner is not None and winner.id is not None:
                        kept_group_ids.insert(0, winner.id)
                    if len(kept_group_ids) >= 2:
                        ignored_pairs_added += db.record_ignored_dupe_pairs(kept_group_ids)

        if restored_ids:
            _evict_thumb_cache(restored_ids)
        logger.info(
            "Restored %d quarantined duplicate(s) to /photos/ (missing=%d, filtered=%s, remember_ignored=%s, ignored_pairs_added=%d)",
            len(restored_ids),
            missing_count,
            has_filters,
            remember_ignored,
            ignored_pairs_added,
        )
        _audit_log(
            request,
            "dupes.restore_all",
            restored_count=len(restored_ids),
            filtered=has_filters,
            remember_ignored=remember_ignored,
        )
        return {
            "restored_count": len(restored_ids),
            "missing_count": missing_count,
            "ignored_pairs_added": ignored_pairs_added,
            "filtered": has_filters,
            "remember_ignored_pairs": remember_ignored,
        }

    @app.post("/api/library/reconcile-edits")
    def api_reconcile_edits(
        payload: Optional[ReconcileEditsRequest] = Body(default=None),
    ) -> dict[str, Any]:
        dry_run = True if payload is None else bool(payload.dry_run)
        try:
            summary = coordinator.run_reconcile_edits(dry_run=dry_run)
        except SyncAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return summary.to_dict()

    @app.post("/api/dupes/{record_id}/purge")
    def purge_dupe(record_id: int, request: Request) -> dict[str, Any]:
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            purged = _purge_single_record(db, record_id)
        if not purged:
            raise HTTPException(status_code=404, detail="Quarantined duplicate not found")
        _audit_log(request, "dupes.purge", record_id=record_id)
        return {"purged": True, "id": record_id}

    @app.post("/api/dupes/{record_id}/purge-both")
    def purge_both_dupes(record_id: int, request: Request) -> dict[str, Any]:
        """Permanently delete both the quarantined copy and its kept winner, keeping both hashes."""
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            loser = db.get_by_id(record_id)
            if loser is None or loser.status != "quarantined":
                raise HTTPException(status_code=404, detail="Quarantined duplicate not found")
            loser_path = Path(loser.dest_path)
            if not _is_within(loser_path, config.dupes_review_dir):
                raise HTTPException(
                    status_code=400,
                    detail="Refusing to delete file outside /dupes_review/",
                )

            winner = (
                db.get_by_id(loser.duplicate_of_id)
                if loser.duplicate_of_id is not None
                else None
            )
            if winner is None or winner.id is None or winner.status != "active":
                raise HTTPException(
                    status_code=409,
                    detail="Current winner record is unavailable; purge the quarantined copy directly instead.",
                )
            winner_path = Path(winner.dest_path)
            if not _is_within(winner_path, config.photos_dir):
                raise HTTPException(
                    status_code=400,
                    detail="Refusing to delete winner file outside /photos/",
                )

            if loser_path.exists():
                loser_path.unlink()
            if winner_path.exists():
                winner_path.unlink()
                cleanup_empty_dirs(winner_path.parent, config.photos_dir)

            ok = db.mark_purged_both(record_id, winner.id)
            if not ok:
                raise HTTPException(status_code=409, detail="Could not mark both records purged")

        _evict_thumb_cache([record_id, winner.id])
        logger.info(
            "Purged both quarantined duplicate %d (%s) and winner %d (%s)",
            record_id,
            loser_path.name,
            winner.id,
            winner_path.name,
        )
        _audit_log(request, "dupes.purge_both", loser_id=record_id, winner_id=winner.id)
        return {"purged_both": True, "loser_id": record_id, "winner_id": winner.id}

    @app.post("/api/dupes/{record_id}/keep-both")
    def keep_both_dupe(record_id: int, request: Request) -> dict[str, Any]:
        """Restore a quarantined duplicate into /photos/YYYY/MM/ and mark it active."""
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            rec = db.get_by_id(record_id)
            if rec is None or rec.status != "quarantined":
                raise HTTPException(status_code=404, detail="Quarantined duplicate not found")
            src_path = Path(rec.dest_path)
            if not _is_within(src_path, config.dupes_review_dir):
                raise HTTPException(
                    status_code=400,
                    detail="Refusing to move file outside /dupes_review/",
                )
            if not src_path.is_file():
                raise HTTPException(status_code=404, detail="Quarantined file not found on disk")

            dt_local = _record_local_datetime(rec, config.tz)
            dest_path = resolve_destination_path(
                config.photos_dir,
                dt_local,
                rec.original_filename,
                rename_pattern=config.rename_pattern,
                is_edited=rec.is_edited,
                account=rec.source_account,
            )
            atomic_move_file(src_path, dest_path)
            ignore_ids = [rec.duplicate_of_id] if rec.duplicate_of_id is not None else None
            db.mark_restored_active(
                record_id,
                dest_path=str(dest_path),
                ignore_with_ids=ignore_ids,
            )

        _evict_thumb_cache([record_id])
        logger.info("Restored quarantined duplicate %d to %s (Keep Both)", record_id, dest_path)
        _audit_log(request, "dupes.keep_both", record_id=record_id)
        return {"restored": True, "id": record_id, "dest_path": str(dest_path)}

    @app.post("/api/dupes/{record_id}/swap")
    def swap_dupe_winner(record_id: int, request: Request) -> dict[str, Any]:
        """Promote a quarantined duplicate to /photos/ and permanently purge the replaced winner."""
        with DedupeDB(config.db_path, token_encryption_key=config.token_encryption_key) as db:
            loser = db.get_by_id(record_id)
            if loser is None or loser.status != "quarantined":
                raise HTTPException(status_code=404, detail="Quarantined duplicate not found")
            loser_src = Path(loser.dest_path)
            if not _is_within(loser_src, config.dupes_review_dir):
                raise HTTPException(
                    status_code=400,
                    detail="Refusing to move file outside /dupes_review/",
                )
            if not loser_src.is_file():
                raise HTTPException(status_code=404, detail="Quarantined file not found on disk")

            winner = (
                db.get_by_id(loser.duplicate_of_id)
                if loser.duplicate_of_id is not None
                else None
            )
            if winner is None or winner.id is None or winner.status != "active":
                raise HTTPException(
                    status_code=409,
                    detail="Current winner record is unavailable; use Keep Both to restore this file instead.",
                )
            winner_src = Path(winner.dest_path)
            if not _is_within(winner_src, config.photos_dir):
                raise HTTPException(
                    status_code=400,
                    detail="Refusing to move winner file outside /photos/",
                )
            if not winner_src.is_file():
                raise HTTPException(
                    status_code=409,
                    detail="Current winner file is missing on disk; use Keep Both to restore this file instead.",
                )

            # Stage the old winner temporarily in /dupes_review/ so we can roll back safely
            # if promoting the quarantined copy fails, then purge it once promotion succeeds.
            winner_staging = resolve_quarantine_path(
                config.dupes_review_dir,
                winner.source_account,
                winner.export_batch_id,
                winner.original_filename,
            )
            atomic_move_file(winner_src, winner_staging)
            try:
                dt_local = _record_local_datetime(loser, config.tz)
                loser_dest = resolve_destination_path(
                    config.photos_dir,
                    dt_local,
                    loser.original_filename,
                    rename_pattern=config.rename_pattern,
                    is_edited=loser.is_edited,
                    account=loser.source_account,
                )
                atomic_move_file(loser_src, loser_dest)
            except Exception:
                # Best-effort rollback of the winner move if promoting the loser fails
                try:
                    atomic_move_file(winner_staging, winner_src)
                except Exception:
                    logger.exception("Failed rolling back winner move during swap")
                raise

            hamming = loser.hamming_distance
            swapped = db.promote_quarantined_and_purge_winner(
                loser_id=record_id,
                loser_new_dest=str(loser_dest),
                winner_id=winner.id,
                hamming_distance=hamming,
            )
            if not swapped:
                # Roll back file moves if DB transition failed
                try:
                    atomic_move_file(loser_dest, loser_src)
                    atomic_move_file(winner_staging, winner_src)
                except Exception:
                    logger.exception("Failed rolling back files after DB swap error")
                raise HTTPException(status_code=409, detail="Could not swap duplicate pair state")

            # Promotion & DB purge succeeded -> permanently remove the replaced winner from disk
            winner_staging.unlink(missing_ok=True)
            cleanup_empty_dirs(winner_src.parent, config.photos_dir)

        _evict_thumb_cache([record_id, winner.id])
        logger.info(
            "Swapped duplicate pair: promoted %d -> %s and purged replaced winner %d",
            record_id,
            loser_dest,
            winner.id,
        )
        _audit_log(request, "dupes.swap", promoted_id=record_id, purged_winner_id=winner.id)
        return {
            "swapped": True,
            "purged_old_winner": True,
            "new_winner_id": record_id,
            "new_winner_path": str(loser_dest),
            "purged_winner_id": winner.id,
        }

    # SPA history-mode catch-all (must be registered LAST after all /api, /auth, and /oauth routes)
    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str) -> Response:
        if full_path.startswith(("api/", "auth/", "oauth/")) or full_path in {"api", "auth", "oauth"}:
            raise HTTPException(status_code=404, detail="Not found")
        if frontend_dist is not None:
            candidate = (frontend_dist / full_path).resolve()
            if _is_within(candidate, frontend_dist) and candidate.is_file():
                return FileResponse(str(candidate))
        return _serve_spa_index()

    return app
