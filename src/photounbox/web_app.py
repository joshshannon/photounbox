"""Built-in FastAPI Web UI for OAuth account management, sync controls, and /dupes_review/."""

from __future__ import annotations

from io import BytesIO
import logging
import os
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel

from . import __version__
from .config import AppConfig
from .coordinator import SyncAlreadyRunningError, SyncCoordinator
from .dedupe_db import DedupeDB, MediaRecord
from .google_oauth import GoogleOAuthManager, OAuthFlowError
from .logging_utils import get_recent_logs
from .phash_matcher import ensure_heif_registered

logger = logging.getLogger(__name__)

STATIC_INDEX = Path(__file__).parent / "static" / "index.html"


def _resolve_frontend_dist() -> Optional[Path]:
    """Locate the built Vue/Vite/Quasar SPA dist directory if present."""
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


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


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
        "thumb_url": f"/api/media/thumb/{rec.id}" if rec.id is not None else None,
    }


def create_web_app(
    config: AppConfig,
    coordinator: SyncCoordinator,
    *,
    oauth_manager: Optional[GoogleOAuthManager] = None,
) -> FastAPI:
    """Create the FastAPI application backing the homelab Web UI."""
    app = FastAPI(title="PhotoUnbox", version=__version__)
    oauth = oauth_manager or GoogleOAuthManager(config)

    # Ensure DB exists so UI endpoints always have a valid schema
    config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(config.db_path):
        pass

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"ok": True, "version": __version__}

    frontend_dist = _resolve_frontend_dist()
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
        with DedupeDB(config.db_path) as db:
            stats = db.get_library_stats()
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
                    "started_at": active.started_at,
                }
                if active
                else None
            ),
            "next_scheduled_run": coordinator.next_scheduled_run,
            "library": stats,
            "accounts_count": accounts_count,
            "config": {
                "oauth_configured": config.oauth_configured,
                "oauth_redirect_uri": config.oauth_redirect_uri,
                "base_url": config.base_url,
                "google_drive_scope": config.google_drive_scope,
                "schedule_cron": config.schedule_cron,
                "dry_run_default": config.dry_run,
                "delete_from_drive": config.delete_from_drive,
                "enable_phash_dedupe": config.enable_phash_dedupe,
                "phash_threshold": config.phash_threshold,
                "phash_window_hours": config.phash_window_hours,
                "tz": config.tz,
            },
            "logs": get_recent_logs(log_lines),
        }

    # ------------------------------------------------------------------
    # Accounts & Google OAuth 2.0
    # ------------------------------------------------------------------

    @app.get("/api/accounts")
    def list_accounts() -> dict[str, Any]:
        with DedupeDB(config.db_path) as db:
            accounts = [a.to_public_dict() for a in db.list_accounts()]
        return {"accounts": accounts}

    @app.post("/api/accounts/oauth/start")
    def oauth_start(payload: OAuthStartRequest) -> dict[str, Any]:
        try:
            auth_url, _state = oauth.start_flow(
                account_name=payload.name,
                drive_folder=payload.drive_folder,
                reconnect_account_id=payload.reconnect_account_id,
            )
        except OAuthFlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"auth_url": auth_url}

    @app.get("/oauth/callback")
    def oauth_callback(
        code: Optional[str] = None,
        state: Optional[str] = None,
        error: Optional[str] = None,
    ) -> RedirectResponse:
        if error:
            return RedirectResponse(
                url=f"/?error={quote(f'Google OAuth cancelled or failed: {error}')}",
                status_code=302,
            )
        if not code or not state:
            return RedirectResponse(
                url=f"/?error={quote('Missing OAuth code or state parameter.')}",
                status_code=302,
            )

        try:
            pending = oauth.consume_state(state)
            bundle = oauth.exchange_code(code=code, code_verifier=pending.code_verifier)
            with DedupeDB(config.db_path) as db:
                acc = db.upsert_account(
                    name=pending.account_name,
                    email=bundle.email,
                    drive_folder=pending.drive_folder,
                    access_token=bundle.access_token,
                    refresh_token=bundle.refresh_token,
                    token_uri=bundle.token_uri,
                    token_expiry=bundle.token_expiry,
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
                url=f"/?error={quote(f'Unexpected OAuth error: {exc}')}",
                status_code=302,
            )

    @app.patch("/api/accounts/{account_id}")
    def patch_account(account_id: int, payload: AccountPatchRequest) -> dict[str, Any]:
        with DedupeDB(config.db_path) as db:
            updated = db.update_account_settings(
                account_id,
                drive_folder=payload.drive_folder,
                enabled=payload.enabled,
            )
        if updated is None:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"account": updated.to_public_dict()}

    @app.delete("/api/accounts/{account_id}")
    def delete_account(account_id: int) -> dict[str, Any]:
        with DedupeDB(config.db_path) as db:
            deleted = db.delete_account(account_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"deleted": True}

    # ------------------------------------------------------------------
    # Manual Sync Triggers & Run History
    # ------------------------------------------------------------------

    @app.post("/api/sync/run", status_code=202)
    def trigger_sync(payload: SyncTriggerRequest) -> dict[str, Any]:
        try:
            coordinator.trigger_async(
                trigger="manual",
                dry_run=payload.dry_run,
                account_filter=payload.account,
                local_only=payload.local_only,
            )
        except SyncAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "started": True,
            "dry_run": config.dry_run if payload.dry_run is None else payload.dry_run,
            "account": payload.account,
            "local_only": payload.local_only,
        }

    @app.get("/api/runs")
    def list_runs(limit: int = Query(default=25, ge=1, le=100)) -> dict[str, Any]:
        with DedupeDB(config.db_path) as db:
            runs = [r.to_dict() for r in db.list_recent_runs(limit=limit)]
        return {"runs": runs}

    # ------------------------------------------------------------------
    # /dupes_review/ Visual Side-by-Side Viewer & Purge
    # ------------------------------------------------------------------

    @app.get("/api/dupes")
    def list_dupes() -> dict[str, Any]:
        with DedupeDB(config.db_path) as db:
            pairs = db.list_quarantined_pairs()
        items = [
            {
                "loser": _serialize_media_summary(loser),
                "winner": _serialize_media_summary(winner),
                "hamming_distance": loser.hamming_distance,
            }
            for loser, winner in pairs
        ]
        return {"count": len(items), "dupes": items}

    @app.get("/api/media/thumb/{record_id}")
    def media_thumbnail(record_id: int, size: int = Query(default=480, ge=64, le=1200)) -> Response:
        with DedupeDB(config.db_path) as db:
            rec = db.get_by_id(record_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="Media record not found")

        file_path = Path(rec.dest_path)
        if not (
            _is_within(file_path, config.photos_dir)
            or _is_within(file_path, config.dupes_review_dir)
        ):
            raise HTTPException(status_code=403, detail="Media path outside allowed directories")
        if not file_path.exists() or not file_path.is_file():
            raise HTTPException(status_code=404, detail="Media file not found on disk")

        ensure_heif_registered()
        try:
            with Image.open(file_path) as img:
                transposed = ImageOps.exif_transpose(img).convert("RGB")
                transposed.thumbnail((size, size))
                buf = BytesIO()
                transposed.save(buf, format="JPEG", quality=82)
                return Response(
                    content=buf.getvalue(),
                    media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=300"},
                )
        except Exception as exc:
            raise HTTPException(
                status_code=415, detail=f"Cannot render thumbnail for {file_path.name}: {exc}"
            ) from exc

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
        return True

    @app.post("/api/dupes/{record_id}/purge")
    def purge_dupe(record_id: int) -> dict[str, Any]:
        with DedupeDB(config.db_path) as db:
            purged = _purge_single_record(db, record_id)
        if not purged:
            raise HTTPException(status_code=404, detail="Quarantined duplicate not found")
        return {"purged": True, "id": record_id}

    @app.post("/api/dupes/purge-all")
    def purge_all_dupes() -> dict[str, Any]:
        count = 0
        with DedupeDB(config.db_path) as db:
            pairs = db.list_quarantined_pairs()
            for loser, _winner in pairs:
                if loser.id is not None and _purge_single_record(db, loser.id):
                    count += 1
        return {"purged_count": count}

    # SPA history-mode catch-all (must be registered LAST after all /api and /oauth routes)
    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str) -> Response:
        if full_path.startswith(("api/", "oauth/")) or full_path in {"api", "oauth"}:
            raise HTTPException(status_code=404, detail="Not found")
        if frontend_dist is not None:
            candidate = (frontend_dist / full_path).resolve()
            if _is_within(candidate, frontend_dist) and candidate.is_file():
                return FileResponse(str(candidate))
        return _serve_spa_index()

    return app
