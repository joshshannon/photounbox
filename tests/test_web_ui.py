"""Tests for the built-in Web UI, OAuth callback flow, Drive API mocking, and /dupes_review/ purge."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Optional
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from gphotos_takeout_sync.config import AppConfig
from gphotos_takeout_sync.coordinator import SyncCoordinator
from gphotos_takeout_sync.dedupe_db import DedupeDB
from gphotos_takeout_sync.google_oauth import GoogleOAuthManager, OAuthTokenBundle
from gphotos_takeout_sync.pipeline import SyncPipeline
from gphotos_takeout_sync.web_app import create_web_app

from conftest import make_takeout_json, save_image, write_zip


class _StubOAuthManager(GoogleOAuthManager):
    """Stubs only the outbound Google token exchange while keeping real CSRF/PKCE state logic."""

    def exchange_code(self, *, code: str, code_verifier: Optional[str]) -> OAuthTokenBundle:
        assert code == "valid-auth-code"
        return OAuthTokenBundle(
            access_token="access-token-xyz",
            refresh_token="refresh-token-abc",
            token_uri="https://oauth2.googleapis.com/token",
            token_expiry="2030-01-01T00:00:00+00:00",
            scopes=[self.config.google_drive_scope],
            email="josh@example.com",
        )


def test_web_ui_oauth_connect_reconnect_and_account_crud(app_config: AppConfig) -> None:
    coordinator = SyncCoordinator(app_config)
    oauth = _StubOAuthManager(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=oauth)
    client = TestClient(app)

    # Health & landing page
    assert client.get("/healthz").json()["ok"] is True
    assert "gphotos-takeout-sync" in client.get("/").text

    # 1. Start OAuth flow
    start_resp = client.post(
        "/api/accounts/oauth/start",
        json={"name": "josh", "drive_folder": "Takeout"},
    )
    assert start_resp.status_code == 200
    auth_url = start_resp.json()["auth_url"]
    parsed = urlparse(auth_url)
    qs = parse_qs(parsed.query)
    assert parsed.netloc == "accounts.google.com"
    assert qs["access_type"] == ["offline"]
    assert qs["prompt"] == ["consent"]
    assert qs["redirect_uri"] == ["https://photos-sync.shannonhub.com/oauth/callback"]
    state = qs["state"][0]

    # 2. Invalid CSRF state rejected cleanly
    bad_cb = client.get("/oauth/callback?code=valid-auth-code&state=wrong-state", follow_redirects=False)
    assert bad_cb.status_code == 302
    assert "error=" in bad_cb.headers["location"]

    # 3. Valid callback saves account in SQLite & redirects with notice
    ok_cb = client.get(f"/oauth/callback?code=valid-auth-code&state={state}", follow_redirects=False)
    assert ok_cb.status_code == 302
    assert "notice=" in ok_cb.headers["location"]

    # Replaying the same state fails
    replay = client.get(f"/oauth/callback?code=valid-auth-code&state={state}", follow_redirects=False)
    assert replay.status_code == 302
    assert "error=" in replay.headers["location"]

    # 4. List accounts (verifying tokens are NEVER exposed)
    accs = client.get("/api/accounts").json()["accounts"]
    assert len(accs) == 1
    acc = accs[0]
    assert acc["name"] == "josh"
    assert acc["email"] == "josh@example.com"
    assert acc["drive_folder"] == "Takeout"
    assert acc["status"] == "healthy"
    assert "refresh_token" not in acc
    assert "access_token" not in acc

    # 5. Patch folder & enabled flag
    patched = client.patch(
        f"/api/accounts/{acc['id']}",
        json={"drive_folder": "Takeout/MyPhotos", "enabled": False},
    )
    assert patched.status_code == 200
    assert patched.json()["account"]["drive_folder"] == "Takeout/MyPhotos"
    assert patched.json()["account"]["enabled"] is False

    # 6. Delete account
    deleted = client.delete(f"/api/accounts/{acc['id']}")
    assert deleted.status_code == 200
    assert client.get("/api/accounts").json()["accounts"] == []


def test_web_ui_dupes_review_thumbnails_and_purge(app_config: AppConfig, tmp_path: Path) -> None:
    """Verify /api/dupes, HEIC+JPEG thumbnail generation, and safe purge leaving /photos untouched."""
    ts = int(datetime(2024, 9, 1, 14, 0, 0, tzinfo=timezone.utc).timestamp())
    high_res = save_image(tmp_path / "hi.heic", width=1000, height=750, seed=61).read_bytes()
    low_res = save_image(tmp_path / "lo.jpg", width=500, height=375, seed=61, quality=78).read_bytes()

    write_zip(
        app_config.staging_dir / "account_a" / "takeout-20260101T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_VIEW.heic": high_res,
            "Takeout/Google Photos/Photos from 2024/IMG_VIEW.heic.json": make_takeout_json(
                title="IMG_VIEW.heic", taken_ts=ts
            ),
        },
    )
    write_zip(
        app_config.staging_dir / "account_b" / "takeout-20260102T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_VIEW_SMALL.jpg": low_res,
            "Takeout/Google Photos/Photos from 2024/IMG_VIEW_SMALL.jpg.json": make_takeout_json(
                title="IMG_VIEW_SMALL.jpg", taken_ts=ts + 30
            ),
        },
    )

    SyncPipeline(app_config).run(local_only=True)

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    dupes_resp = client.get("/api/dupes").json()
    assert dupes_resp["count"] == 1
    pair = dupes_resp["dupes"][0]
    loser_id = pair["loser"]["id"]
    winner_id = pair["winner"]["id"]
    loser_path = Path(pair["loser"]["dest_path"])
    winner_path = Path(pair["winner"]["dest_path"])
    assert loser_path.exists()
    assert winner_path.exists()

    # Both HEIC winner and JPEG loser render valid JPEG thumbnails!
    t_loser = client.get(f"/api/media/thumb/{loser_id}")
    assert t_loser.status_code == 200
    assert t_loser.headers["content-type"] == "image/jpeg"
    assert t_loser.content[:2] == b"\xff\xd8"  # JPEG SOI

    t_winner = client.get(f"/api/media/thumb/{winner_id}")
    assert t_winner.status_code == 200
    assert t_winner.headers["content-type"] == "image/jpeg"
    assert t_winner.content[:2] == b"\xff\xd8"

    # Purge quarantined loser
    purge_resp = client.post(f"/api/dupes/{loser_id}/purge")
    assert purge_resp.status_code == 200
    assert not loser_path.exists()
    assert winner_path.exists()  # Winner in /photos/ untouched!

    # /api/dupes now empty, and loser's raw_sha256 stays in SQLite as 'purged'
    assert client.get("/api/dupes").json()["count"] == 0
    with DedupeDB(app_config.db_path) as db:
        rec = db.get_by_id(loser_id)
        assert rec is not None
        assert rec.status == "purged"


def test_web_ui_manual_sync_trigger_and_run_history(app_config: AppConfig, tmp_path: Path) -> None:
    img_bytes = save_image(tmp_path / "manual.jpg", seed=4).read_bytes()
    write_zip(
        app_config.staging_dir / "local" / "takeout-20260801T000000Z-001.zip",
        {
            "Takeout/Google Photos/Photos from 2024/IMG_MAN.jpg": img_bytes,
            "Takeout/Google Photos/Photos from 2024/IMG_MAN.jpg.json": make_takeout_json(
                title="IMG_MAN.jpg", taken_ts=1718454600
            ),
        },
    )

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    resp = client.post("/api/sync/run", json={"dry_run": False, "local_only": True})
    assert resp.status_code == 202

    # Wait for background sync thread to finish
    for _ in range(100):
        st = client.get("/api/status").json()
        if not st["running"]:
            break
        time.sleep(0.05)

    runs = client.get("/api/runs").json()["runs"]
    assert len(runs) == 1
    assert runs[0]["status"] == "completed"
    assert runs[0]["summary"]["new_imported"] == 1
