"""Tests for the built-in Web UI, OAuth callback flow, Drive API mocking, and /dupes_review/ purge."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Optional
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from photounbox.auth_session import SESSION_COOKIE_NAME, SessionManager, SessionUser, sanitize_next_path
from photounbox.config import AppConfig
from photounbox.coordinator import SyncCoordinator
from photounbox.dedupe_db import DedupeDB, MediaRecord
from photounbox.google_oauth import GoogleOAuthManager, OAuthTokenBundle, OidcUserClaims
from photounbox.pipeline import SyncPipeline
from photounbox.web_app import create_web_app

from conftest import make_takeout_json, save_image, write_zip


class _StubOAuthManager(GoogleOAuthManager):
    """Stubs outbound Google token exchange & revocation while keeping real CSRF/PKCE state logic."""

    def __init__(self, config: AppConfig, **kwargs) -> None:
        super().__init__(config, **kwargs)
        self.revoked_tokens: list[str] = []

    def exchange_code(self, *, code: str, code_verifier: Optional[str]) -> OAuthTokenBundle:
        assert code == "valid-auth-code"
        return OAuthTokenBundle(
            refresh_token="refresh-token-abc",
            token_uri="https://oauth2.googleapis.com/token",
            scopes=[self.config.google_drive_scope],
            email="alice@example.com",
        )

    def revoke_token(self, token: str, *, timeout: float = 5.0) -> bool:
        self.revoked_tokens.append(token)
        return True


def test_web_ui_oauth_connect_reconnect_and_account_crud(app_config: AppConfig) -> None:
    coordinator = SyncCoordinator(app_config)
    oauth = _StubOAuthManager(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=oauth)
    client = TestClient(app)

    # Health & landing page
    assert client.get("/healthz").json()["ok"] is True
    assert "PhotoUnbox" in client.get("/").text

    # 1. Start OAuth flow
    start_resp = client.post(
        "/api/accounts/oauth/start",
        json={"name": "alice", "drive_folder": "Takeout"},
    )
    assert start_resp.status_code == 200
    auth_url = start_resp.json()["auth_url"]
    parsed = urlparse(auth_url)
    qs = parse_qs(parsed.query)
    assert parsed.netloc == "accounts.google.com"
    assert qs["access_type"] == ["offline"]
    assert qs["prompt"] == ["consent"]
    assert qs["redirect_uri"] == ["https://photounbox.example.com/oauth/callback"]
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
    assert acc["name"] == "alice"
    assert acc["email"] == "alice@example.com"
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

    # 6. Delete account (revokes refresh token best-effort)
    deleted = client.delete(f"/api/accounts/{acc['id']}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "token_revoked": True}
    assert oauth.revoked_tokens == ["refresh-token-abc"]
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

    # Both HEIC winner and JPEG loser render valid JPEG thumbnails and populate disk cache
    t_loser = client.get(f"/api/media/thumb/{loser_id}")
    assert t_loser.status_code == 200
    assert t_loser.headers["content-type"] == "image/jpeg"
    assert t_loser.content[:2] == b"\xff\xd8"  # JPEG SOI
    assert "max-age=86400" in t_loser.headers.get("cache-control", "")

    t_winner = client.get(f"/api/media/thumb/{winner_id}")
    assert t_winner.status_code == 200
    assert t_winner.headers["content-type"] == "image/jpeg"
    assert t_winner.content[:2] == b"\xff\xd8"

    thumb_cache_dir = app_config.data_dir / ".thumb_cache"
    assert list(thumb_cache_dir.rglob(f"{loser_id}_480_*.jpg"))
    assert list(thumb_cache_dir.rglob(f"{winner_id}_480_*.jpg"))

    # Second request serves directly from disk cache
    t_loser_cached = client.get(f"/api/media/thumb/{loser_id}")
    assert t_loser_cached.status_code == 200
    assert t_loser_cached.content == t_loser.content

    # Purge quarantined loser
    purge_resp = client.post(f"/api/dupes/{loser_id}/purge")
    assert purge_resp.status_code == 200
    assert not loser_path.exists()
    assert winner_path.exists()  # Winner in /photos/ untouched!
    # Loser's cached thumbnails are evicted on purge
    assert not list(thumb_cache_dir.rglob(f"{loser_id}_*.jpg"))

    # /api/dupes now empty, and loser's raw_sha256 stays in SQLite as 'purged'
    assert client.get("/api/dupes").json()["count"] == 0
    with DedupeDB(app_config.db_path) as db:
        rec = db.get_by_id(loser_id)
        assert rec is not None
        assert rec.status == "purged"


def test_web_ui_dupes_pagination_filters_and_batch_purge(app_config: AppConfig, tmp_path: Path) -> None:
    """Verify paginated /api/dupes, account/distance/sort filters, purge-batch, and fast purge-all."""
    app_config.photos_dir.mkdir(parents=True, exist_ok=True)
    app_config.dupes_review_dir.mkdir(parents=True, exist_ok=True)

    with DedupeDB(app_config.db_path) as db:
        loser_ids: list[int] = []
        for idx, (acct, dist, fsize) in enumerate(
            [("alice", 0, 100_000), ("bob", 2, 500_000), ("alice", 4, 250_000)],
            start=1,
        ):
            winner_file = app_config.photos_dir / f"win_{idx}.jpg"
            loser_file = app_config.dupes_review_dir / f"lose_{idx}.jpg"
            save_image(winner_file, width=800, height=600, seed=100 + idx)
            save_image(loser_file, width=400, height=300, seed=100 + idx)

            winner_id = db.insert_media(
                MediaRecord(
                    raw_sha256=f"w_raw_{idx}",
                    final_sha256=f"w_fin_{idx}",
                    phash="0" * 16,
                    width=800,
                    height=600,
                    file_size=fsize * 2,
                    is_edited=False,
                    has_gps=True,
                    has_description=False,
                    original_filename=f"WIN_{idx}.jpg",
                    dest_path=str(winner_file),
                    capture_date=f"2024-06-0{idx}T12:00:00+00:00",
                    capture_epoch=1717243200 + idx * 86400,
                    source_account="alice",
                    export_batch_id="batch_1",
                    processed_at=f"2026-01-0{idx}T00:00:00+00:00",
                    status="active",
                )
            )
            loser_id = db.insert_media(
                MediaRecord(
                    raw_sha256=f"l_raw_{idx}",
                    final_sha256=f"l_fin_{idx}",
                    phash="0" * 16,
                    width=400,
                    height=300,
                    file_size=fsize,
                    is_edited=False,
                    has_gps=False,
                    has_description=False,
                    original_filename=f"LOSE_{idx}.jpg",
                    dest_path=str(loser_file),
                    capture_date=f"2024-06-0{idx}T12:00:00+00:00",
                    capture_epoch=1717243200 + idx * 86400,
                    source_account=acct,
                    export_batch_id="batch_2",
                    processed_at=f"2026-01-0{idx}T01:00:00+00:00",
                    status="quarantined",
                    duplicate_of_id=winner_id,
                    hamming_distance=dist,
                )
            )
            loser_ids.append(loser_id)

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    # Page 1 of 2 (page_size=2, sort=closest => distances 0, 2)
    p1 = client.get("/api/dupes?page=1&page_size=2&sort=closest").json()
    assert p1["total"] == 3
    assert p1["count"] == 3
    assert p1["total_pages"] == 2
    assert p1["has_more"] is True
    assert len(p1["dupes"]) == 2
    assert [d["hamming_distance"] for d in p1["dupes"]] == [0, 2]

    # Page 2 of 2 (distance 4)
    p2 = client.get("/api/dupes?page=2&page_size=2&sort=closest").json()
    assert len(p2["dupes"]) == 1
    assert p2["has_more"] is False
    assert p2["dupes"][0]["hamming_distance"] == 4

    # Offset-based infinite scroll fetch (offset=1, page_size=2 => distances 2, 4)
    off = client.get("/api/dupes?offset=1&page_size=2&sort=closest").json()
    assert off["offset"] == 1
    assert off["has_more"] is False
    assert [d["hamming_distance"] for d in off["dupes"]] == [2, 4]

    # Sort by largest file_size first (desc) and smallest first (asc)
    by_size = client.get("/api/dupes?sort=size&order=desc").json()
    assert [d["loser"]["file_size"] for d in by_size["dupes"]] == [500_000, 250_000, 100_000]
    by_size_asc = client.get("/api/dupes?sort=size&order=asc").json()
    assert [d["loser"]["file_size"] for d in by_size_asc["dupes"]] == [100_000, 250_000, 500_000]

    # Sort by Date Captured (newest desc vs oldest asc) — verifies capture_epoch, not processed_at
    by_cap_desc = client.get("/api/dupes?sort=captured&order=desc").json()
    assert [d["loser"]["original_filename"] for d in by_cap_desc["dupes"]] == [
        "LOSE_3.jpg",
        "LOSE_2.jpg",
        "LOSE_1.jpg",
    ]
    by_cap_asc = client.get("/api/dupes?sort=captured&order=asc").json()
    assert [d["loser"]["original_filename"] for d in by_cap_asc["dupes"]] == [
        "LOSE_1.jpg",
        "LOSE_2.jpg",
        "LOSE_3.jpg",
    ]
    # Closest match reversed (farthest first: 4, 2, 0)
    by_dist_desc = client.get("/api/dupes?sort=closest&order=desc").json()
    assert [d["hamming_distance"] for d in by_dist_desc["dupes"]] == [4, 2, 0]

    # Filter by account=alice (2 items) and max_distance=2 (1 item)
    alice_only = client.get("/api/dupes?account=alice").json()
    assert alice_only["total"] == 2
    alice_close = client.get("/api/dupes?account=alice&max_distance=2").json()
    assert alice_close["total"] == 1
    assert alice_close["dupes"][0]["hamming_distance"] == 0

    # Filter-aware purge-all with max_distance=0 deletes ONLY lose_1.jpg (distance 0)
    filtered_resp = client.post("/api/dupes/purge-all", json={"max_distance": 0})
    assert filtered_resp.status_code == 200
    assert filtered_resp.json()["purged_count"] == 1
    assert filtered_resp.json()["filtered"] is True
    assert not (app_config.dupes_review_dir / "lose_1.jpg").exists()
    assert (app_config.dupes_review_dir / "lose_2.jpg").exists()
    assert (app_config.dupes_review_dir / "lose_3.jpg").exists()
    assert (app_config.photos_dir / "win_1.jpg").exists()

    # Batch purge the second loser
    batch_resp = client.post("/api/dupes/purge-batch", json={"ids": [loser_ids[1]]})
    assert batch_resp.status_code == 200
    assert batch_resp.json()["purged_count"] == 1
    assert not (app_config.dupes_review_dir / "lose_2.jpg").exists()
    assert (app_config.dupes_review_dir / "lose_3.jpg").exists()

    # Unfiltered purge-all cleans up the remaining item in one transaction
    all_resp = client.post("/api/dupes/purge-all")
    assert all_resp.status_code == 200
    assert all_resp.json()["purged_count"] == 1
    assert all_resp.json()["filtered"] is False
    assert not (app_config.dupes_review_dir / "lose_3.jpg").exists()
    assert client.get("/api/dupes").json()["total"] == 0


def test_web_ui_dupes_keep_both_and_swap_winner(app_config: AppConfig, tmp_path: Path) -> None:
    """Verify Keep Both restores a quarantined file to /photos/YYYY/MM/ and Swap Winner swaps both files."""
    app_config.photos_dir.mkdir(parents=True, exist_ok=True)
    app_config.dupes_review_dir.mkdir(parents=True, exist_ok=True)

    with DedupeDB(app_config.db_path) as db:
        # Pair 1: will test Keep Both
        win1 = app_config.photos_dir / "2024" / "06" / "2024-06-01_08-00-00_WIN1.jpg"
        win1.parent.mkdir(parents=True, exist_ok=True)
        lose1 = app_config.dupes_review_dir / "alice_b2_BURST1.jpg"
        save_image(win1, width=1000, height=750, seed=201)
        save_image(lose1, width=800, height=600, seed=201)

        win1_id = db.insert_media(
            MediaRecord(
                raw_sha256="kb_win_raw",
                final_sha256="kb_win_fin",
                phash="a" * 16,
                width=1000,
                height=750,
                file_size=200_000,
                is_edited=False,
                has_gps=True,
                has_description=False,
                original_filename="WIN1.jpg",
                dest_path=str(win1),
                capture_date="2024-06-01T12:00:00+00:00",
                capture_epoch=1717243200,
                source_account="alice",
                export_batch_id="b1",
                processed_at="2026-01-01T00:00:00+00:00",
                status="active",
            )
        )
        lose1_id = db.insert_media(
            MediaRecord(
                raw_sha256="kb_lose_raw",
                final_sha256="kb_lose_fin",
                phash="a" * 16,
                width=800,
                height=600,
                file_size=120_000,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="BURST1.jpg",
                dest_path=str(lose1),
                capture_date="2024-06-01T12:00:05+00:00",
                capture_epoch=1717243205,
                source_account="alice",
                export_batch_id="b2",
                processed_at="2026-01-01T01:00:00+00:00",
                status="quarantined",
                duplicate_of_id=win1_id,
                hamming_distance=3,
            )
        )

        # Pair 2: will test Swap Winner (promotes lose2 and permanently purges win2)
        win2 = app_config.photos_dir / "2024" / "07" / "2024-07-04_10-00-00_FIREWORKS.jpg"
        win2.parent.mkdir(parents=True, exist_ok=True)
        lose2 = app_config.dupes_review_dir / "bob_b2_FIREWORKS_ALT.jpg"
        save_image(win2, width=1200, height=900, seed=202)
        save_image(lose2, width=1000, height=750, seed=202)

        win2_id = db.insert_media(
            MediaRecord(
                raw_sha256="sw_win_raw",
                final_sha256="sw_win_fin",
                phash="b" * 16,
                width=1200,
                height=900,
                file_size=300_000,
                is_edited=False,
                has_gps=True,
                has_description=False,
                original_filename="FIREWORKS.jpg",
                dest_path=str(win2),
                capture_date="2024-07-04T14:00:00+00:00",
                capture_epoch=1720101600,
                source_account="alice",
                export_batch_id="b1",
                processed_at="2026-01-02T00:00:00+00:00",
                status="active",
            )
        )
        lose2_id = db.insert_media(
            MediaRecord(
                raw_sha256="sw_lose_raw",
                final_sha256="sw_lose_fin",
                phash="b" * 16,
                width=1000,
                height=750,
                file_size=220_000,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="FIREWORKS_ALT.jpg",
                dest_path=str(lose2),
                capture_date="2024-07-04T14:00:02+00:00",
                capture_epoch=1720101602,
                source_account="bob",
                export_batch_id="b2",
                processed_at="2026-01-02T01:00:00+00:00",
                status="quarantined",
                duplicate_of_id=win2_id,
                hamming_distance=2,
            )
        )

        # Pair 3: will test Purge Both
        win3 = app_config.photos_dir / "2024" / "08" / "2024-08-10_09-00-00_BEACH.jpg"
        win3.parent.mkdir(parents=True, exist_ok=True)
        lose3 = app_config.dupes_review_dir / "bob_b2_BEACH_ALT.jpg"
        save_image(win3, width=1200, height=900, seed=203)
        save_image(lose3, width=800, height=600, seed=203)

        win3_id = db.insert_media(
            MediaRecord(
                raw_sha256="pb_win_raw",
                final_sha256="pb_win_fin",
                phash="c" * 16,
                width=1200,
                height=900,
                file_size=310_000,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="BEACH.jpg",
                dest_path=str(win3),
                capture_date="2024-08-10T13:00:00+00:00",
                capture_epoch=1723294800,
                source_account="alice",
                export_batch_id="b1",
                processed_at="2026-01-03T00:00:00+00:00",
                status="active",
            )
        )
        lose3_id = db.insert_media(
            MediaRecord(
                raw_sha256="pb_lose_raw",
                final_sha256="pb_lose_fin",
                phash="c" * 16,
                width=800,
                height=600,
                file_size=150_000,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="BEACH_ALT.jpg",
                dest_path=str(lose3),
                capture_date="2024-08-10T13:00:04+00:00",
                capture_epoch=1723294804,
                source_account="bob",
                export_batch_id="b2",
                processed_at="2026-01-03T01:00:00+00:00",
                status="quarantined",
                duplicate_of_id=win3_id,
                hamming_distance=1,
            )
        )

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    # 1. Keep Both restores lose1 into /photos/2024/06/ and keeps win1 intact
    kb_resp = client.post(f"/api/dupes/{lose1_id}/keep-both")
    assert kb_resp.status_code == 200
    kb_data = kb_resp.json()
    assert kb_data["restored"] is True
    restored_path = Path(kb_data["dest_path"])
    assert restored_path.exists()
    assert restored_path.parent == app_config.photos_dir / "2024" / "06"
    assert not lose1.exists()
    assert win1.exists()

    with DedupeDB(app_config.db_path) as db:
        rec1 = db.get_by_id(lose1_id)
        assert rec1 is not None
        assert rec1.status == "active"
        assert rec1.duplicate_of_id is None
        assert rec1.hamming_distance is None

    # Pairs 2 and 3 remain quarantined
    assert client.get("/api/dupes").json()["total"] == 2

    # 2. Swap Winner promotes lose2 into /photos/2024/07/ and permanently purges win2
    sw_resp = client.post(f"/api/dupes/{lose2_id}/swap")
    assert sw_resp.status_code == 200
    sw_data = sw_resp.json()
    assert sw_data["swapped"] is True
    assert sw_data["purged_old_winner"] is True
    assert sw_data["new_winner_id"] == lose2_id
    assert sw_data["purged_winner_id"] == win2_id
    promoted_path = Path(sw_data["new_winner_path"])
    assert promoted_path.exists()
    assert promoted_path.parent == app_config.photos_dir / "2024" / "07"
    assert not win2.exists()
    assert not lose2.exists()
    assert client.get("/api/dupes").json()["total"] == 1

    with DedupeDB(app_config.db_path) as db:
        promoted_rec = db.get_by_id(lose2_id)
        purged_old_winner = db.get_by_id(win2_id)
        assert promoted_rec is not None and promoted_rec.status == "active"
        assert promoted_rec.duplicate_of_id is None
        assert purged_old_winner is not None and purged_old_winner.status == "purged"
        assert purged_old_winner.duplicate_of_id == lose2_id
        assert purged_old_winner.hamming_distance == 2

    # 3. Purge Both deletes BOTH the quarantined file AND the active winner, preserving both hashes
    pb_resp = client.post(f"/api/dupes/{lose3_id}/purge-both")
    assert pb_resp.status_code == 200
    pb_data = pb_resp.json()
    assert pb_data["purged_both"] is True
    assert pb_data["loser_id"] == lose3_id
    assert pb_data["winner_id"] == win3_id
    assert not win3.exists()
    assert not lose3.exists()
    assert client.get("/api/dupes").json()["total"] == 0

    with DedupeDB(app_config.db_path) as db:
        r_a = db.get_by_id(lose3_id)
        r_b = db.get_by_id(win3_id)
        assert r_a is not None and r_a.status == "purged"
        assert r_b is not None and r_b.status == "purged"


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


def test_sync_run_records_skipped_and_up_to_date_statuses_for_drive_and_local(
    app_config: AppConfig,
) -> None:
    """Verify sync_runs distinguishes 'skipped' (no batches present) from 'up_to_date' (all batches already processed)."""
    from photounbox.drive_fetcher import ExportBatch, GoogleDriveFetcher, RemoteZipFile

    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref",
            enabled=True,
        )

    remote_batches: list[ExportBatch] = []

    class _FakeDriveFetcher(GoogleDriveFetcher):
        def list_batches(self, account, *, db=None):  # type: ignore[override]
            return list(remote_batches)

    coordinator = SyncCoordinator(
        app_config,
        drive_fetcher_factory=lambda cfg: _FakeDriveFetcher(cfg),
    )

    # 1. No batches present on Drive or in local staging -> status='skipped'
    coordinator.run_blocking(trigger="cron", dry_run=False, local_only=False)
    with DedupeDB(app_config.db_path) as db:
        latest = db.list_recent_runs(limit=1)[0]
    assert latest.status == "skipped"
    assert latest.summary["batches_processed"] == 0
    assert latest.summary["batches_skipped"] == 0

    # 2. Drive has batches, all already marked completed in DB -> status='up_to_date'
    with DedupeDB(app_config.db_path) as db:
        db.record_batch("alice", "takeout-20261201T030000Z", "completed", {"new_imported": 5})
        db.record_batch("alice", "takeout-20261215T030000Z", "completed", {"new_imported": 3})

    remote_batches.extend(
        [
            ExportBatch(
                account="alice",
                batch_id="takeout-20261201T030000Z",
                source="drive",
                remote_files=[
                    RemoteZipFile(
                        file_id="f1",
                        name="takeout-20261201T030000Z-001.zip",
                        size=1024,
                        mod_time=None,
                        part_num=1,
                    )
                ],
            ),
            ExportBatch(
                account="alice",
                batch_id="takeout-20261215T030000Z",
                source="drive",
                remote_files=[
                    RemoteZipFile(
                        file_id="f2",
                        name="takeout-20261215T030000Z-001.zip",
                        size=2048,
                        mod_time=None,
                        part_num=1,
                    )
                ],
            ),
        ]
    )

    coordinator.run_blocking(trigger="cron", dry_run=False, local_only=False)
    with DedupeDB(app_config.db_path) as db:
        latest = db.list_recent_runs(limit=1)[0]
    assert latest.status == "up_to_date"
    assert latest.summary["batches_processed"] == 0
    assert latest.summary["batches_skipped"] == 2


def test_api_runs_supports_status_multiselect_and_date_range_filters(
    app_config: AppConfig,
) -> None:
    """Verify GET /api/runs filters cleanly by repeated/CSV statuses and started_after/started_before."""
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path) as db:
        r_old_completed = db.start_sync_run(trigger="cron", dry_run=False)
        db.finish_sync_run(r_old_completed, status="completed", summary={"batches_processed": 1})
        r_mid_up_to_date = db.start_sync_run(trigger="cron", dry_run=False)
        db.finish_sync_run(
            r_mid_up_to_date, status="up_to_date", summary={"batches_processed": 0, "batches_skipped": 1}
        )
        r_mid_skipped = db.start_sync_run(trigger="cron", dry_run=False)
        db.finish_sync_run(
            r_mid_skipped, status="skipped", summary={"batches_processed": 0, "batches_skipped": 0}
        )
        r_recent_failed = db.start_sync_run(trigger="manual", dry_run=False)
        db.finish_sync_run(
            r_recent_failed, status="failed", summary={"errors": 1}, error_message="boom"
        )
        db._conn.execute(
            "UPDATE sync_runs SET started_at = ? WHERE id = ?",
            ("2026-06-01T10:00:00+00:00", r_old_completed),
        )
        db._conn.execute(
            "UPDATE sync_runs SET started_at = ? WHERE id = ?",
            ("2026-06-10T12:00:00+00:00", r_mid_up_to_date),
        )
        db._conn.execute(
            "UPDATE sync_runs SET started_at = ? WHERE id = ?",
            ("2026-06-15T18:30:00+00:00", r_mid_skipped),
        )
        db._conn.execute(
            "UPDATE sync_runs SET started_at = ? WHERE id = ?",
            ("2026-06-20T08:00:00+00:00", r_recent_failed),
        )
        db._conn.commit()

    app = create_web_app(app_config, SyncCoordinator(app_config))
    client = TestClient(app)

    # Unfiltered returns all 4 runs + total
    all_resp = client.get("/api/runs").json()
    assert all_resp["total"] == 4
    assert [r["id"] for r in all_resp["runs"]] == [
        r_recent_failed,
        r_mid_skipped,
        r_mid_up_to_date,
        r_old_completed,
    ]

    # Repeated status query params (multiselect)
    multi_resp = client.get("/api/runs?status=completed&status=failed").json()
    assert multi_resp["total"] == 2
    assert [r["status"] for r in multi_resp["runs"]] == ["failed", "completed"]

    # Comma-separated neutral statuses
    neutral_resp = client.get("/api/runs?status=up_to_date,skipped").json()
    assert neutral_resp["total"] == 2
    assert [r["status"] for r in neutral_resp["runs"]] == ["skipped", "up_to_date"]

    # Date-only YYYY-MM-DD range (inclusive)
    date_resp = client.get("/api/runs?started_after=2026-06-10&started_before=2026-06-15").json()
    assert date_resp["total"] == 2
    assert [r["id"] for r in date_resp["runs"]] == [r_mid_skipped, r_mid_up_to_date]

    # Combined status + ISO timestamp range + limit with accurate total
    combined_resp = client.get(
        "/api/runs?status=up_to_date&status=skipped&started_after=2026-06-05T00:00:00Z&limit=1"
    ).json()
    assert combined_resp["total"] == 2
    assert len(combined_resp["runs"]) == 1
    assert combined_resp["runs"][0]["id"] == r_mid_skipped

    # Invalid date bound returns HTTP 400
    bad_resp = client.get("/api/runs?started_after=not-a-date")
    assert bad_resp.status_code == 400


def test_web_ui_reconciles_stale_running_runs_and_supports_cancel(app_config: AppConfig) -> None:
    """Verify startup reconciles orphaned 'running' runs and /api/runs/{id}/cancel + /api/sync/cancel work."""
    # Seed an orphaned 'running' row simulating a container restart mid-run
    with DedupeDB(app_config.db_path) as db:
        orphaned_id = db.start_sync_run(trigger="manual", dry_run=True, local_only=True)

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    # Startup reconciled orphaned run -> 'interrupted'
    runs = client.get("/api/runs").json()["runs"]
    assert len(runs) == 1
    assert runs[0]["id"] == orphaned_id
    assert runs[0]["status"] == "interrupted"
    assert runs[0]["finished_at"] is not None

    # No active or stale run -> /api/sync/cancel returns 409
    assert client.post("/api/sync/cancel").status_code == 409

    # Insert another stuck 'running' row and clear it via per-run cancel endpoint
    with DedupeDB(app_config.db_path) as db:
        stale_id = db.start_sync_run(trigger="manual", dry_run=True, local_only=True)

    cancel_resp = client.post(f"/api/runs/{stale_id}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["stale_cleared"] == 1

    runs_after = client.get("/api/runs").json()["runs"]
    by_id = {r["id"]: r for r in runs_after}
    assert by_id[stale_id]["status"] == "cancelled"
    assert by_id[stale_id]["finished_at"] is not None

    # Verify cooperative cancellation of an actively blocked run
    import threading
    from photounbox.drive_fetcher import GoogleDriveFetcher

    entered = threading.Event()
    release = threading.Event()

    class _SlowFetcher(GoogleDriveFetcher):
        def list_batches(self, account, *, db=None):  # type: ignore[override]
            entered.set()
            release.wait(timeout=5.0)
            return []

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref",
        )
        db.upsert_account(
            name="bob",
            email="bob@example.com",
            drive_folder="Takeout",
            refresh_token="ref2",
        )

    slow_coord = SyncCoordinator(app_config, drive_fetcher_factory=lambda cfg: _SlowFetcher(cfg))
    slow_app = create_web_app(app_config, slow_coord)
    slow_client = TestClient(slow_app)

    assert slow_client.post("/api/sync/run", json={"dry_run": True, "local_only": False}).status_code == 202
    assert entered.wait(timeout=3.0)

    c_resp = slow_client.post("/api/sync/cancel")
    assert c_resp.status_code == 200
    assert c_resp.json()["cancelling"] is True
    active_id = c_resp.json()["run_id"]
    release.set()

    for _ in range(100):
        if not slow_client.get("/api/status").json()["running"]:
            break
        time.sleep(0.05)

    final_runs = {r["id"]: r for r in slow_client.get("/api/runs").json()["runs"]}
    assert final_runs[active_id]["status"] == "cancelled"


def test_session_manager_signing_expiry_and_next_path(app_config: AppConfig) -> None:
    mgr = SessionManager.from_config(app_config)
    secret_file = app_config.data_dir / ".session_secret"
    assert secret_file.is_file()

    # Re-instantiating loads the persisted secret cleanly
    mgr2 = SessionManager.from_config(app_config)
    user = SessionUser(
        sub="google-sub-1",
        email="Alice@Example.com",
        name="Alice Example",
        picture="https://example.com/avatar.png",
    )
    tok = mgr.create_token(user, now=1000.0)
    parsed = mgr2.verify_token(tok, now=1100.0)
    assert parsed is not None
    assert parsed.email == "alice@example.com"
    assert parsed.name == "Alice Example"
    assert parsed.picture == "https://example.com/avatar.png"

    # Tampered signature or expired token rejected
    tampered = tok[:-4] + "AAAA"
    assert mgr2.verify_token(tampered, now=1100.0) is None
    assert mgr2.verify_token(tok, now=1000.0 + mgr.ttl_seconds + 1) is None

    # Open redirect protection
    assert sanitize_next_path("/dupes?sort=captured") == "/dupes?sort=captured"
    assert sanitize_next_path("//evil.example.com") == "/"
    assert sanitize_next_path("https://evil.example.com") == "/"
    assert sanitize_next_path("/\nLocation: evil") == "/"


def test_google_oidc_login_flow_and_api_enforcement(app_config: AppConfig) -> None:
    """Verify OIDC sign-in reusing /oauth/callback, email allowlist, 401 protection, and logout."""
    app_config.auth_allowed_emails = ("alice@example.com",)

    class _StubOidcOAuthManager(_StubOAuthManager):
        def exchange_oidc_code(
            self,
            *,
            code: str,
            code_verifier: Optional[str],
            expected_nonce: str,
        ) -> OidcUserClaims:
            assert expected_nonce
            if code == "unauthorized-code":
                return OidcUserClaims(
                    sub="sub-intruder",
                    email="intruder@example.com",
                    email_verified=True,
                    name="Intruder",
                )
            if code == "unverified-code":
                return OidcUserClaims(
                    sub="sub-alice",
                    email="alice@example.com",
                    email_verified=False,
                    name="Alice Example",
                )
            assert code == "valid-oidc-code"
            return OidcUserClaims(
                sub="sub-alice",
                email="alice@example.com",
                email_verified=True,
                name="Alice Example",
                picture="https://example.com/alice.png",
            )

    coordinator = SyncCoordinator(app_config)
    oauth = _StubOidcOAuthManager(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=oauth)
    client = TestClient(app, base_url="https://photounbox.example.com")

    # Healthcheck and /api/auth/me stay accessible while API & OpenAPI doc endpoints require auth
    assert client.get("/healthz").status_code == 200
    me = client.get("/api/auth/me").json()
    assert me == {"auth_enabled": True, "authenticated": False, "user": None}
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/accounts").status_code == 401
    assert client.get("/api/runs").status_code == 401
    assert client.get("/api/dupes").status_code == 401
    assert client.get("/docs").status_code == 401
    assert client.get("/docs/oauth2-redirect").status_code == 401
    assert client.get("/redoc").status_code == 401
    assert client.get("/openapi.json").status_code == 401

    # Start OIDC login -> redirects to Google with openid email profile & existing /oauth/callback
    login_resp = client.get("/auth/login?next=/dupes", follow_redirects=False)
    assert login_resp.status_code == 302
    parsed = urlparse(login_resp.headers["location"])
    qs = parse_qs(parsed.query)
    assert parsed.netloc == "accounts.google.com"
    assert qs["redirect_uri"] == ["https://photounbox.example.com/oauth/callback"]
    assert qs["access_type"] == ["online"]
    scopes = set(qs["scope"][0].split())
    assert {"openid", "email", "profile"}.issubset(scopes)
    assert app_config.google_drive_scope not in scopes
    assert qs["nonce"][0]

    # Unauthorized email rejected without issuing cookie
    bad_email_cb = client.get(
        f"/oauth/callback?code=unauthorized-code&state={qs['state'][0]}",
        follow_redirects=False,
    )
    assert bad_email_cb.status_code == 302
    assert "auth_error=" in bad_email_cb.headers["location"]
    assert SESSION_COOKIE_NAME not in client.cookies

    # Unverified email rejected
    login_resp2 = client.get("/auth/login", follow_redirects=False)
    state2 = parse_qs(urlparse(login_resp2.headers["location"]).query)["state"][0]
    unverified_cb = client.get(
        f"/oauth/callback?code=unverified-code&state={state2}",
        follow_redirects=False,
    )
    assert unverified_cb.status_code == 302
    assert "auth_error=" in unverified_cb.headers["location"]
    assert SESSION_COOKIE_NAME not in client.cookies

    # Authorized user succeeds, gets HttpOnly session cookie, and redirects to /dupes
    login_resp3 = client.get("/auth/login?next=/dupes", follow_redirects=False)
    state3 = parse_qs(urlparse(login_resp3.headers["location"]).query)["state"][0]
    ok_cb = client.get(
        f"/oauth/callback?code=valid-oidc-code&state={state3}",
        follow_redirects=False,
    )
    assert ok_cb.status_code == 302
    assert ok_cb.headers["location"] == "/dupes"
    assert SESSION_COOKIE_NAME in client.cookies

    # Authenticated API access succeeds and returns user profile
    me_authed = client.get("/api/auth/me").json()
    assert me_authed["auth_enabled"] is True
    assert me_authed["authenticated"] is True
    assert me_authed["user"]["email"] == "alice@example.com"
    assert me_authed["user"]["name"] == "Alice Example"
    assert me_authed["user"]["picture"] == "https://example.com/alice.png"
    assert client.get("/api/status").status_code == 200
    assert client.get("/api/accounts").status_code == 200
    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 200
    openapi_resp = client.get("/openapi.json")
    assert openapi_resp.status_code == 200
    assert openapi_resp.json()["info"]["title"] == "PhotoUnbox"

    # Drive OAuth connect flow works normally while signed in
    drive_start = client.post(
        "/api/accounts/oauth/start",
        json={"name": "alice", "drive_folder": "Takeout"},
    )
    assert drive_start.status_code == 200
    drive_state = parse_qs(urlparse(drive_start.json()["auth_url"]).query)["state"][0]
    drive_cb = client.get(
        f"/oauth/callback?code=valid-auth-code&state={drive_state}",
        follow_redirects=False,
    )
    assert drive_cb.status_code == 302
    assert "notice=" in drive_cb.headers["location"]

    # Removing email from allowlist immediately invalidates active session
    app_config.auth_allowed_emails = ("bob@example.com",)
    assert client.get("/api/status").status_code == 401
    assert client.get("/docs").status_code == 401
    assert client.get("/openapi.json").status_code == 401
    app_config.auth_allowed_emails = ("alice@example.com",)
    assert client.get("/api/status").status_code == 200
    assert client.get("/docs").status_code == 200

    # Sign out clears cookie and revokes access
    logout_resp = client.post("/auth/logout")
    assert logout_resp.status_code == 200
    assert client.get("/api/status").status_code == 401
    assert client.get("/docs").status_code == 401
    assert client.get("/redoc").status_code == 401
    assert client.get("/openapi.json").status_code == 401


def test_api_docs_accessible_when_oidc_disabled(app_config: AppConfig) -> None:
    """Verify FastAPI interactive docs remain enabled when AUTH_ALLOWED_EMAILS is unset."""
    app_config.auth_allowed_emails = ()
    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=_StubOAuthManager(app_config))
    client = TestClient(app)

    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_per_run_log_capture_api_and_retention_pruning(app_config: AppConfig) -> None:
    """Verify per-run logs are written to /data/logs/run-<id>.log, served via API, and pruned by age."""
    import os
    from photounbox.logging_utils import prune_old_run_logs, read_run_log, run_log_path

    app_config.run_log_retention_days = 90
    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    # Seed an old expired log file (> 90 days old) and a recent log file
    app_config.run_logs_dir.mkdir(parents=True, exist_ok=True)
    expired_log = run_log_path(app_config.run_logs_dir, 999)
    expired_log.write_text("old expired run log\n", encoding="utf-8")
    old_mtime = time.time() - (120 * 86400)
    os.utime(expired_log, (old_mtime, old_mtime))

    # Trigger a local-only dry-run and wait for completion
    assert client.post("/api/sync/run", json={"dry_run": True, "local_only": True}).status_code == 202
    for _ in range(100):
        if not client.get("/api/status").json()["running"]:
            break
        time.sleep(0.05)

    # Expired log should have been pruned automatically when the run finished
    assert not expired_log.exists()

    runs = client.get("/api/runs").json()["runs"]
    assert len(runs) == 1
    run = runs[0]
    run_id = run["id"]
    assert run["has_log"] is True
    assert run["log_size_bytes"] > 0

    log_file = run_log_path(app_config.run_logs_dir, run_id)
    assert log_file.is_file()

    # Fetch JSON log via API
    log_resp = client.get(f"/api/runs/{run_id}/logs")
    assert log_resp.status_code == 200
    log_data = log_resp.json()
    assert log_data["run_id"] == run_id
    assert log_data["truncated"] is False
    assert log_data["running"] is False
    assert f"Starting sync run #{run_id}" in log_data["content"]
    assert f"Finished sync run #{run_id}" in log_data["content"]

    # Download raw log attachment
    dl_resp = client.get(f"/api/runs/{run_id}/logs?download=true")
    assert dl_resp.status_code == 200
    assert f"photounbox-run-{run_id}.log" in dl_resp.headers.get("content-disposition", "")
    assert f"Starting sync run #{run_id}" in dl_resp.text

    # Missing run log -> 404
    assert client.get("/api/runs/99999/logs").status_code == 404

    # Verify read_run_log truncation tails cleanly at a line boundary
    big_log = run_log_path(app_config.run_logs_dir, 888)
    big_log.write_text("\n".join(f"line-{i:04d} payload" for i in range(100)) + "\n", encoding="utf-8")
    tail_text, total_size, truncated = read_run_log(big_log, max_bytes=200)
    assert truncated is True
    assert total_size > 200
    assert "line-0099 payload" in tail_text
    assert tail_text.startswith("line-")

    # Retention 0 never deletes
    os.utime(big_log, (old_mtime, old_mtime))
    assert prune_old_run_logs(app_config.run_logs_dir, 0) == 0
    assert big_log.exists()
    assert prune_old_run_logs(app_config.run_logs_dir, 90) == 1
    assert not big_log.exists()


def test_web_ui_match_reason_filter_and_reconcile_edits_endpoint(
    app_config: AppConfig,
) -> None:
    """Verify /api/dupes match_reason filter, purge-all with match_reason, and /api/library/reconcile-edits."""
    app_config.edit_policy = "prefer_skip"
    app_config.photos_dir.mkdir(parents=True, exist_ok=True)
    app_config.dupes_review_dir.mkdir(parents=True, exist_ok=True)

    ts = int(datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc).timestamp())
    iso = "2024-06-15T12:00:00+00:00"

    edit_win = save_image(app_config.photos_dir / "2024" / "06" / "PXL_1~2.jpg", width=800, height=600, seed=51)
    edit_lose = save_image(app_config.dupes_review_dir / "alice_b1_PXL_1.jpg", width=800, height=600, seed=52)
    phash_win = save_image(app_config.photos_dir / "2024" / "06" / "IMG_2.jpg", width=800, height=600, seed=53)
    phash_lose = save_image(app_config.dupes_review_dir / "alice_b1_IMG_2_small.jpg", width=400, height=300, seed=53)

    with DedupeDB(app_config.db_path) as db:
        ew_id = db.insert_media(
            MediaRecord(
                raw_sha256="ew_1",
                final_sha256="ew_1f",
                phash="0" * 16,
                width=800,
                height=600,
                file_size=edit_win.stat().st_size,
                is_edited=True,
                has_gps=False,
                has_description=False,
                original_filename="PXL_1~2.jpg",
                dest_path=str(edit_win),
                capture_date=iso,
                capture_epoch=ts,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="active",
                base_stem="pxl_1",
                edit_rank=20,
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256="el_1",
                final_sha256="el_1f",
                phash="0" * 16,
                width=800,
                height=600,
                file_size=edit_lose.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="PXL_1.jpg",
                dest_path=str(edit_lose),
                capture_date=iso,
                capture_epoch=ts,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="quarantined",
                duplicate_of_id=ew_id,
                hamming_distance=1,
                base_stem="pxl_1",
                edit_rank=0,
                match_reason="google_edit",
            )
        )
        pw_id = db.insert_media(
            MediaRecord(
                raw_sha256="pw_2",
                final_sha256="pw_2f",
                phash="1" * 16,
                width=800,
                height=600,
                file_size=phash_win.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="IMG_2.jpg",
                dest_path=str(phash_win),
                capture_date=iso,
                capture_epoch=ts + 60,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="active",
                base_stem="img_2",
                edit_rank=0,
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256="pl_2",
                final_sha256="pl_2f",
                phash="1" * 16,
                width=400,
                height=300,
                file_size=phash_lose.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="IMG_2_small.jpg",
                dest_path=str(phash_lose),
                capture_date=iso,
                capture_epoch=ts + 60,
                source_account="alice",
                export_batch_id="b1",
                processed_at=iso,
                status="quarantined",
                duplicate_of_id=pw_id,
                hamming_distance=2,
                base_stem="img_2_small",
                edit_rank=0,
                match_reason="phash",
            )
        )

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    status_data = client.get("/api/status").json()
    assert status_data["config"]["edit_policy"] == "prefer_skip"
    assert status_data["library"]["superseded"] == 0

    # Filter by match_reason
    ge_only = client.get("/api/dupes?match_reason=google_edit").json()
    assert ge_only["total"] == 1
    assert ge_only["dupes"][0]["match_reason"] == "google_edit"
    assert ge_only["dupes"][0]["loser"]["original_filename"] == "PXL_1.jpg"

    phash_only = client.get("/api/dupes?match_reason=phash").json()
    assert phash_only["total"] == 1
    assert phash_only["dupes"][0]["match_reason"] == "phash"
    assert phash_only["dupes"][0]["loser"]["original_filename"] == "IMG_2_small.jpg"

    # Dry-run reconcile preview leaves files untouched
    preview = client.post("/api/library/reconcile-edits", json={"dry_run": True})
    assert preview.status_code == 200
    preview_data = preview.json()
    assert preview_data["dry_run"] is True
    assert preview_data["groups_matched"] == 1
    assert preview_data["dupes_originals_cleared"] == 1
    assert edit_lose.exists()

    # Live reconcile clears the superseded Google Edit original while leaving the pHash dupe untouched
    live = client.post("/api/library/reconcile-edits", json={"dry_run": False})
    assert live.status_code == 200
    assert live.json()["dupes_originals_cleared"] == 1
    assert not edit_lose.exists()
    assert phash_lose.exists()

    status_after = client.get("/api/status").json()
    assert status_after["library"]["superseded"] == 1
    assert status_after["library"]["quarantined"] == 1


def test_web_ui_live_run_progress_and_summary_overlay(app_config: AppConfig) -> None:
    """Verify RunProgressTracker live totals and /api/status + /api/runs overlay while running."""
    from photounbox.coordinator import ActiveRunInfo
    from photounbox.logging_utils import BatchSummary, RunProgressTracker, RunSummary

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    with DedupeDB(app_config.db_path) as db:
        run_id = db.start_sync_run(trigger="manual", dry_run=False, local_only=False)

    tracker = RunProgressTracker()
    run_summary = RunSummary()
    acc_summary = run_summary.get_or_create_account("alice")
    tracker.bind_run_summary(run_summary)

    # First batch in flight: processing 3 of 10 files
    b1 = BatchSummary(
        account="alice",
        batch_id="takeout-20260807T030000Z",
        total_files=10,
        new_imported=7,
        exact_dupes_skipped_same_account=2,
        phash_dupes_quarantined=1,
        errors=0,
    )
    tracker.set_active_batch(
        b1,
        account="alice",
        batch_id="takeout-20260807T030000Z",
        batch_index=1,
        total_batches=2,
    )
    tracker.update_processing(current_item="IMG_0003.HEIC", items_done=3, items_total=10)

    coordinator._active_run = ActiveRunInfo(
        run_id=run_id,
        trigger="manual",
        dry_run=False,
        account_filter=None,
        local_only=False,
        started_at="2026-08-07T03:00:00+00:00",
        cancelling=False,
        progress=tracker,
    )

    try:
        status_payload = client.get("/api/status").json()
        assert status_payload["running"] is True
        active_run = status_payload["active_run"]
        assert active_run["progress"]["phase"] == "processing"
        assert active_run["progress"]["percent"] == 30.0
        assert active_run["progress"]["items_done"] == 3
        assert active_run["progress"]["items_total"] == 10
        assert active_run["progress"]["current_item"] == "IMG_0003.HEIC"
        assert active_run["summary"]["new_imported"] == 7
        assert active_run["summary"]["exact_dupes_skipped_same_account"] == 2
        assert active_run["summary"]["phash_dupes_quarantined"] == 1

        # /api/runs overlays live summary + progress onto the running row
        runs_payload = client.get("/api/runs").json()["runs"]
        running_row = next(r for r in runs_payload if r["id"] == run_id)
        assert running_row["summary"]["new_imported"] == 7
        assert running_row["progress"]["phase"] == "processing"
        assert running_row["progress"]["percent"] == 30.0

        # Committing b1 and starting b2 must never double-count b1
        tracker.commit_active_batch(acc_summary, b1)
        b2 = BatchSummary(account="alice", batch_id="takeout-20260808T030000Z", new_imported=4)
        tracker.set_active_batch(
            b2,
            account="alice",
            batch_id="takeout-20260808T030000Z",
            batch_index=2,
            total_batches=2,
        )
        tracker.update_transfer(
            phase="downloading",
            current_item="takeout-20260808T030000Z-001.zip",
            items_done=1,
            items_total=2,
            bytes_done=512 * 1024 * 1024,
            bytes_total=1024 * 1024 * 1024,
        )
        snap = tracker.snapshot()
        assert snap["phase"] == "downloading"
        assert snap["percent"] == 50.0
        assert snap["stages"] is None
        assert tracker.snapshot_summary()["new_imported"] == 11

        # Dual-stage pipelined download + extract snapshot
        tracker.begin_pipeline_transfer(
            parts=[("part-001.zip", 1000), ("part-002.zip", 1000)],
            has_downloads=True,
            has_extraction=True,
        )
        # While downloading first part before extraction begins -> phase is "downloading"
        tracker.update_stage_part("downloading", "part-001.zip", bytes_done=400, active=True)
        dl_only_snap = client.get("/api/status").json()["active_run"]["progress"]
        assert dl_only_snap["phase"] == "downloading"
        assert dl_only_snap["percent"] == 20.0
        assert dl_only_snap["stages"]["downloading"]["status"] == "active"
        assert dl_only_snap["stages"]["extracting"]["status"] == "waiting"

        # Once part 1 finishes downloading and starts extracting alongside part 2 -> "downloading_and_extracting"
        tracker.update_stage_part(
            "downloading", "part-001.zip", bytes_done=1000, active=False, completed=True
        )
        tracker.update_stage_part(
            "downloading", "part-002.zip", bytes_done=500, active=True
        )
        tracker.update_stage_part(
            "extracting", "part-001.zip", bytes_done=500, bytes_total=1000, active=True
        )
        dual_snap = client.get("/api/status").json()["active_run"]["progress"]
        assert dual_snap["phase"] == "downloading_and_extracting"
        assert dual_snap["stages"]["downloading"]["items_done"] == 1
        assert dual_snap["stages"]["downloading"]["items_total"] == 2
        assert dual_snap["stages"]["downloading"]["active_items"] == ["part-002.zip"]
        assert dual_snap["stages"]["downloading"]["percent"] == 75.0
        assert dual_snap["stages"]["extracting"]["active_items"] == ["part-001.zip"]
        assert dual_snap["stages"]["extracting"]["percent"] == 25.0
        assert dual_snap["percent"] == 50.0

        # Once all downloads complete while extraction finishes tail part -> "extracting"
        tracker.update_stage_part(
            "downloading", "part-002.zip", bytes_done=1000, active=False, completed=True
        )
        tracker.complete_stage("downloading")
        tail_snap = client.get("/api/status").json()["active_run"]["progress"]
        assert tail_snap["phase"] == "extracting"
        assert tail_snap["stages"]["downloading"]["status"] == "completed"
        assert tail_snap["stages"]["extracting"]["status"] == "active"
    finally:
        coordinator._active_run = None


def test_web_ui_public_config_endpoint_masks_secrets_and_marks_custom(app_config: AppConfig) -> None:
    """Verify GET /api/config lists all env vars, flags overrides vs defaults, and never leaks secrets."""
    app_config.google_client_id = "demo-id.apps.googleusercontent.com"
    app_config.google_client_secret = "super-secret-oauth-value"
    app_config.auth_session_secret = "super-secret-session-value"
    app_config.ntfy_token = "tk_super_secret_ntfy_token"
    app_config.tz = "America/New_York"
    app_config.phash_threshold = 6
    app_config.keep_staging_zips = True

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    status_resp = client.get("/api/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["config"]["keep_staging_zips"] is True

    resp = client.get("/api/config")
    assert resp.status_code == 200
    raw_body = resp.text
    assert "super-secret-oauth-value" not in raw_body
    assert "super-secret-session-value" not in raw_body
    assert "tk_super_secret_ntfy_token" not in raw_body
    assert app_config.token_encryption_key not in raw_body

    data = resp.json()
    assert data["oauth_redirect_uri"] == app_config.oauth_redirect_uri
    assert len(data["sections"]) == 5

    by_env = {
        item["env"]: item
        for section in data["sections"]
        for item in section["items"]
    }
    assert by_env["TZ"]["value"] == "America/New_York"
    assert by_env["TZ"]["default_value"] == "UTC"
    assert by_env["TZ"]["is_custom"] is True

    assert by_env["KEEP_STAGING_ZIPS"]["value"] == "true"
    assert by_env["KEEP_STAGING_ZIPS"]["default_value"] == "false"
    assert by_env["KEEP_STAGING_ZIPS"]["is_custom"] is True
    assert by_env["KEEP_STAGING_ZIPS"]["bool_value"] is True

    assert by_env["PHASH_THRESHOLD"]["value"] == "6"
    assert by_env["PHASH_THRESHOLD"]["default_value"] == "4"
    assert by_env["PHASH_THRESHOLD"]["is_custom"] is True

    assert by_env["SCHEDULE_CRON"]["is_custom"] is False
    assert by_env["GOOGLE_CLIENT_SECRET"]["value"] == "Configured"
    assert by_env["GOOGLE_CLIENT_SECRET"]["is_custom"] is True
    assert by_env["TOKEN_ENCRYPTION_KEY"]["value"] == "Configured"
    assert by_env["TOKEN_ENCRYPTION_KEY"]["is_custom"] is True
    assert by_env["AUTH_SESSION_SECRET"]["value"] == "Configured"
    assert by_env["AUTH_SESSION_SECRET"]["is_custom"] is True


def test_web_ui_delete_sync_run_removes_row_and_log_and_blocks_running(
    app_config: AppConfig,
) -> None:
    """Verify DELETE /api/runs/{id} removes finished runs and their log files, but blocks active runs."""
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    app_config.run_logs_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path) as db:
        finished_id = db.start_sync_run(
            trigger="cron", dry_run=False, account_filter=None, local_only=False
        )
        db.finish_sync_run(finished_id, status="completed", summary={"batches_processed": 0})
        running_id = db.start_sync_run(
            trigger="manual", dry_run=False, account_filter=None, local_only=False
        )

    finished_log = app_config.run_logs_dir / f"run-{finished_id}.log"
    finished_log.write_text("2026-12-28 INFO Finished no-op run\n", encoding="utf-8")

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    # Re-create running row because create_web_app reconciles stale running rows on startup
    with DedupeDB(app_config.db_path) as db:
        live_running_id = db.start_sync_run(
            trigger="manual", dry_run=False, account_filter=None, local_only=False
        )
    client = TestClient(app)

    # Deleting a running run is rejected with 409 Conflict
    resp_running = client.delete(f"/api/runs/{live_running_id}")
    assert resp_running.status_code == 409

    # Deleting a finished run succeeds and cleans up its per-run log file
    resp_del = client.delete(f"/api/runs/{finished_id}")
    assert resp_del.status_code == 200
    assert resp_del.json() == {"deleted": True, "id": finished_id}
    assert not finished_log.exists()

    # Deleting again returns 404
    resp_missing = client.delete(f"/api/runs/{finished_id}")
    assert resp_missing.status_code == 404

    with DedupeDB(app_config.db_path) as db:
        assert db.get_sync_run_by_id(finished_id) is None
        assert db.get_sync_run_by_id(live_running_id) is not None
        assert db.get_sync_run_by_id(running_id) is not None


def test_web_ui_media_google_maps_redirect(app_config: AppConfig) -> None:
    """Verify GET /api/media/maps/{id} reads embedded GPS metadata and redirects to Google Maps."""
    from zoneinfo import ZoneInfo

    from photounbox.exif_writer import ExifToolWrapper
    from photounbox.takeout_matcher import GpsCoordinates

    app_config.photos_dir.mkdir(parents=True, exist_ok=True)
    with_gps = app_config.photos_dir / "2024" / "06" / "2024-06-15_12-00-00_GPS.jpg"
    without_gps = app_config.photos_dir / "2024" / "06" / "2024-06-15_12-05-00_NOGPS.jpg"
    with_gps.parent.mkdir(parents=True, exist_ok=True)
    save_image(with_gps, width=640, height=480, seed=301)
    save_image(without_gps, width=640, height=480, seed=302)

    exiftool = ExifToolWrapper()
    existing = exiftool.read_metadata(with_gps, ZoneInfo("America/New_York"))
    exiftool.apply_metadata(
        with_gps,
        taken_epoch_utc=1718452800,
        gps=GpsCoordinates(latitude=40.7128, longitude=-74.0060, altitude=10.0),
        description=None,
        existing=existing,
        tz=ZoneInfo("America/New_York"),
    )

    with DedupeDB(app_config.db_path) as db:
        gps_id = db.insert_media(
            MediaRecord(
                raw_sha256="maps_gps_raw",
                final_sha256="maps_gps_fin",
                phash="a" * 16,
                width=640,
                height=480,
                file_size=with_gps.stat().st_size,
                is_edited=False,
                has_gps=True,
                has_description=False,
                original_filename="GPS.jpg",
                dest_path=str(with_gps),
                capture_date="2024-06-15T12:00:00+00:00",
                capture_epoch=1718452800,
                source_account="alice",
                export_batch_id="b1",
                processed_at="2026-01-01T00:00:00+00:00",
                status="active",
            )
        )
        no_gps_id = db.insert_media(
            MediaRecord(
                raw_sha256="maps_nogps_raw",
                final_sha256="maps_nogps_fin",
                phash="b" * 16,
                width=640,
                height=480,
                file_size=without_gps.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="NOGPS.jpg",
                dest_path=str(without_gps),
                capture_date="2024-06-15T12:05:00+00:00",
                capture_epoch=1718453100,
                source_account="alice",
                export_batch_id="b1",
                processed_at="2026-01-01T00:00:00+00:00",
                status="active",
            )
        )

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    resp = client.get(f"/api/media/maps/{gps_id}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"].startswith("https://www.google.com/maps?q=40.7128,-74.006")

    resp_no_gps = client.get(f"/api/media/maps/{no_gps_id}", follow_redirects=False)
    assert resp_no_gps.status_code == 404

    resp_missing = client.get("/api/media/maps/999999", follow_redirects=False)
    assert resp_missing.status_code == 404


def test_web_ui_storage_and_disk_space_telemetry(app_config: AppConfig) -> None:
    """Verify /api/status and /api/storage report per-status bytes, per-account breakdown,
    SQLite DB size, mounted volume disk usage, and staging headroom."""
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    app_config.photos_dir.mkdir(parents=True, exist_ok=True)
    app_config.staging_dir.mkdir(parents=True, exist_ok=True)
    app_config.dupes_review_dir.mkdir(parents=True, exist_ok=True)
    app_config.backup_dir.mkdir(parents=True, exist_ok=True)

    with DedupeDB(app_config.db_path) as db:
        rows = [
            ("s1", "alice", "active", 5_000_000),
            ("s2", "alice", "active", 2_500_000),
            ("s3", "bob", "active", 4_000_000),
            ("s4", "bob", "quarantined", 1_200_000),
            ("s5", "alice", "purged", 800_000),
            ("s6", "bob", "superseded", 600_000),
        ]
        for sha, acc, st, size in rows:
            db.insert_media(
                MediaRecord(
                    raw_sha256=sha,
                    final_sha256=sha,
                    phash=None,
                    width=1000,
                    height=800,
                    file_size=size,
                    is_edited=False,
                    has_gps=False,
                    has_description=False,
                    original_filename=f"{sha}.jpg",
                    dest_path=str(app_config.photos_dir / f"{sha}.jpg"),
                    capture_date="2024-06-15T12:00:00+00:00",
                    capture_epoch=1718452800,
                    source_account=acc,
                    export_batch_id="b1",
                    processed_at="2026-01-01T00:00:00+00:00",
                    status=st,
                )
            )

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    status_resp = client.get("/api/status")
    assert status_resp.status_code == 200
    status_data = status_resp.json()
    lib = status_data["library"]
    assert lib["active"] == 3
    assert lib["active_bytes"] == 11_500_000
    assert lib["quarantined"] == 1
    assert lib["quarantined_bytes"] == 1_200_000
    assert lib["purged"] == 1
    assert lib["purged_bytes"] == 800_000
    assert lib["superseded"] == 1
    assert lib["superseded_bytes"] == 600_000
    assert lib["reclaimed_bytes"] == 1_400_000

    storage = status_data["storage"]
    assert storage["by_account"] == [
        {"account": "alice", "count": 2, "bytes": 7_500_000},
        {"account": "bob", "count": 1, "bytes": 4_000_000},
    ]
    assert storage["db_size_bytes"] > 0
    assert storage["disk_space_multiplier"] == app_config.disk_space_multiplier
    assert storage["staging_max_archive_bytes"] is not None
    assert storage["staging_max_archive_bytes"] > 0

    volumes_by_id = {v["id"]: v for v in storage["volumes"]}
    assert set(volumes_by_id.keys()) == {"photos", "staging", "dupes_review", "data", "backups"}
    for vol in volumes_by_id.values():
        assert vol["exists"] is True
        assert vol["fs_group"] is not None
        assert vol["total_bytes"] > 0
        assert vol["free_bytes"] >= 0
        assert 0.0 <= vol["used_percent"] <= 100.0
        assert vol["status"] in {"ok", "warning", "critical"}

    expected_headroom = int(
        volumes_by_id["staging"]["free_bytes"] / app_config.disk_space_multiplier
    )
    assert storage["staging_max_archive_bytes"] == expected_headroom

    standalone = client.get("/api/storage")
    assert standalone.status_code == 200
    standalone_data = standalone.json()
    assert standalone_data["library"]["active_bytes"] == 11_500_000
    assert standalone_data["by_account"] == storage["by_account"]
    assert len(standalone_data["volumes"]) == 5


def test_drive_quota_and_pending_batches_inspection_and_web_api(
    app_config: AppConfig,
) -> None:
    """Verify GoogleDriveFetcher.inspect_account_drive and /api/accounts/drive-status endpoints
    return Drive storage quota, /Takeout folder size, classified batch states, and handle auth errors."""
    from datetime import datetime, timedelta, timezone
    from unittest.mock import MagicMock
    from photounbox.drive_fetcher import DriveAuthError, GoogleDriveFetcher

    app_config.google_client_id = "cid"
    app_config.google_client_secret = "csec"
    app_config.drive_settle_seconds = 300
    app_config.data_dir.mkdir(parents=True, exist_ok=True)

    now = datetime(2026, 12, 29, 18, 0, 0, tzinfo=timezone.utc)
    settled_iso = (now - timedelta(minutes=20)).isoformat().replace("+00:00", "Z")
    settling_iso = (now - timedelta(seconds=90)).isoformat().replace("+00:00", "Z")

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        alice = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref-a",
            enabled=True,
        )
        bob = db.upsert_account(
            name="bob",
            email="bob@example.com",
            drive_folder="Takeout",
            refresh_token="ref-b",
            enabled=True,
        )
        archive = db.upsert_account(
            name="archive",
            email="archive@example.com",
            drive_folder="Legacy",
            refresh_token="ref-c",
            enabled=False,
        )
        # Mark one Takeout batch as already completed in SQLite
        db.record_batch("alice", "takeout-20261101T030000Z", "completed", {"new_imported": 50})

    class _FakeExec:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def execute(self) -> dict:
            return self._payload

    class _FakeDriveService:
        def __init__(self, *, quota: dict, folder_found: bool, files: list[dict]) -> None:
            self._quota = quota
            self._folder_found = folder_found
            self._files = files

        def about(self) -> Any:
            svc = self

            class _About:
                def get(self, **_kwargs: Any) -> _FakeExec:
                    return _FakeExec({"storageQuota": svc._quota})

            return _About()

        def files(self) -> Any:
            svc = self

            class _Files:
                def list(self, **kwargs: Any) -> _FakeExec:
                    q = kwargs.get("q", "")
                    if "mimeType = 'application/vnd.google-apps.folder'" in q:
                        if svc._folder_found:
                            return _FakeExec({"files": [{"id": "fld-1", "name": "Takeout"}]})
                        return _FakeExec({"files": []})
                    return _FakeExec({"files": svc._files})

            return _Files()

    alice_service = _FakeDriveService(
        quota={
            "limit": str(150 * 1024**3),
            "usage": str(126 * 1024**3),
            "usageInDrive": str(90 * 1024**3),
            "usageInDriveTrash": str(4 * 1024**3),
        },
        folder_found=True,
        files=[
            # Ready multi-part batch (2 parts, settled)
            {
                "id": "f1",
                "name": "takeout-20261229T030000Z-001.zip",
                "size": str(2 * 1024**3),
                "modifiedTime": settled_iso,
                "mimeType": "application/zip",
            },
            {
                "id": "f2",
                "name": "takeout-20261229T030000Z-002.zip",
                "size": str(1 * 1024**3),
                "modifiedTime": settled_iso,
                "mimeType": "application/zip",
            },
            # Settling batch (modified 90s ago < 300s)
            {
                "id": "f3",
                "name": "takeout-20261229T175800Z-001.zip",
                "size": str(500 * 1024**2),
                "modifiedTime": settling_iso,
                "mimeType": "application/zip",
            },
            # Incomplete batch (part 2 missing)
            {
                "id": "f4",
                "name": "takeout-20261228T030000Z-001.zip",
                "size": str(400 * 1024**2),
                "modifiedTime": settled_iso,
                "mimeType": "application/zip",
            },
            {
                "id": "f5",
                "name": "takeout-20261228T030000Z-003.zip",
                "size": str(300 * 1024**2),
                "modifiedTime": settled_iso,
                "mimeType": "application/zip",
            },
            # Already completed batch
            {
                "id": "f6",
                "name": "takeout-20261101T030000Z-001.zip",
                "size": str(800 * 1024**2),
                "modifiedTime": settled_iso,
                "mimeType": "application/zip",
            },
            # Non-zip file inside /Takeout (counted in folder total bytes/files, not zip count)
            {
                "id": "f7",
                "name": "readme.txt",
                "size": "4096",
                "modifiedTime": settled_iso,
                "mimeType": "text/plain",
            },
        ],
    )

    real_fetcher = GoogleDriveFetcher(app_config, service_factory=lambda _creds: alice_service)
    # Bypass live OAuth refresh in unit test
    real_fetcher._build_credentials = lambda acc, db=None: MagicMock()  # type: ignore[method-assign]

    with DedupeDB(app_config.db_path) as db:
        alice_rec = db.get_account_by_name("alice")
        assert alice_rec is not None
        inspected = real_fetcher.inspect_account_drive(alice_rec, db=db, now_utc=now)

    assert inspected["ok"] is True
    assert inspected["quota"]["limit_bytes"] == 150 * 1024**3
    assert inspected["quota"]["free_bytes"] == 24 * 1024**3
    assert inspected["quota"]["used_percent"] == 84.0
    assert inspected["quota"]["status"] == "warning"
    assert inspected["quota"]["trash_bytes"] == 4 * 1024**3

    assert inspected["folder"]["found"] is True
    assert inspected["folder"]["path"] == "Takeout"
    assert inspected["folder"]["total_files"] == 7
    assert inspected["folder"]["zip_count"] == 6
    expected_zip_bytes = (3 * 1024**3) + (500 + 400 + 300 + 800) * 1024**2
    assert inspected["folder"]["zip_bytes"] == expected_zip_bytes
    assert inspected["folder"]["total_bytes"] == expected_zip_bytes + 4096

    assert inspected["summary"]["ready_batches"] == 1
    assert inspected["summary"]["settling_batches"] == 1
    assert inspected["summary"]["incomplete_batches"] == 1
    assert inspected["summary"]["completed_batches"] == 1
    assert inspected["summary"]["pending_batches"] == 3

    by_id = {b["batch_id"]: b for b in inspected["batches"]}
    assert by_id["takeout-20261229T030000Z"]["state"] == "ready"
    assert by_id["takeout-20261229T030000Z"]["parts_count"] == 2
    assert by_id["takeout-20261229T175800Z"]["state"] == "settling"
    assert by_id["takeout-20261229T175800Z"]["settle_remaining_seconds"] == 210
    assert by_id["takeout-20261228T030000Z"]["state"] == "incomplete"
    assert by_id["takeout-20261228T030000Z"]["part_numbers"] == [1, 3]
    assert by_id["takeout-20261101T030000Z"]["state"] == "completed"

    # Now verify the Web API endpoints with per-account failure isolation & cache eviction
    def _inspect_for_api(acc: Any, *, db: Any = None, now_utc: Any = None) -> dict[str, Any]:
        if acc.name == "bob":
            raise DriveAuthError("OAuth refresh token revoked")
        if acc.name == "archive":
            return {
                "account_id": acc.id,
                "account_name": acc.name,
                "ok": True,
                "error": None,
                "error_kind": None,
                "checked_at": now.isoformat(),
                "quota": {
                    "limit_bytes": None,
                    "usage_bytes": 10 * 1024**3,
                    "drive_bytes": 10 * 1024**3,
                    "trash_bytes": 0,
                    "free_bytes": None,
                    "used_percent": None,
                    "status": "unlimited",
                },
                "folder": {
                    "path": acc.drive_folder,
                    "found": False,
                    "total_files": 0,
                    "total_bytes": 0,
                    "zip_count": 0,
                    "zip_bytes": 0,
                },
                "summary": {
                    "pending_batches": 0,
                    "pending_bytes": 0,
                    "ready_batches": 0,
                    "settling_batches": 0,
                    "incomplete_batches": 0,
                    "completed_batches": 0,
                },
                "batches": [],
            }
        return inspected

    api_fetcher = MagicMock(spec=GoogleDriveFetcher)
    api_fetcher.inspect_account_drive.side_effect = _inspect_for_api
    coordinator = SyncCoordinator(
        app_config,
        drive_fetcher_factory=lambda _cfg: api_fetcher,
    )
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    # Initially cache is empty (0 live Drive calls on load)
    assert client.get("/api/accounts/drive-status").json()["statuses"] == {}

    # Refresh all enabled accounts -> inspects alice (ok) & bob (needs_reauth), skips disabled archive
    refreshed = client.post("/api/accounts/drive-status/refresh").json()["statuses"]
    assert str(alice.id) in refreshed
    assert str(bob.id) in refreshed
    assert str(archive.id) not in refreshed
    assert refreshed[str(alice.id)]["ok"] is True
    assert refreshed[str(bob.id)]["ok"] is False
    assert refreshed[str(bob.id)]["error_kind"] == "needs_reauth"

    # Bob was also flagged needs_reauth in SQLite
    accounts_map = {a["name"]: a for a in client.get("/api/accounts").json()["accounts"]}
    assert accounts_map["bob"]["status"] == "needs_reauth"

    # Single-account refresh works even on a disabled account (archive)
    single_resp = client.post(f"/api/accounts/{archive.id}/drive-status")
    assert single_resp.status_code == 200
    assert single_resp.json()["status"]["quota"]["status"] == "unlimited"
    assert single_resp.json()["status"]["folder"]["found"] is False

    # Updating alice's drive_folder evicts her cached Drive status
    client.patch(f"/api/accounts/{alice.id}", json={"drive_folder": "Takeout/New"})
    cached_after_patch = client.get("/api/accounts/drive-status").json()["statuses"]
    assert str(alice.id) not in cached_after_patch
    assert str(bob.id) in cached_after_patch

    # 404 on unknown account ID
    assert client.post("/api/accounts/999999/drive-status").status_code == 404


def test_web_ui_reset_account_batches_clears_completed_flag_without_starting_sync(
    app_config: AppConfig,
) -> None:
    """DELETE /api/accounts/{id}/batches clears processed_batches rows and updates cached Drive
    batch state from completed -> ready without triggering a sync or mutating media_files."""
    from unittest.mock import MagicMock
    from photounbox.drive_fetcher import GoogleDriveFetcher

    now_iso = datetime.now(timezone.utc).isoformat()
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        alice = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref",
            enabled=True,
        )
        assert alice.id is not None
        db.record_batch("alice", "takeout-20261101T030000Z", "completed", {"new_imported": 10})
        db.record_batch("alice", "takeout-20261201T030000Z", "completed", {"new_imported": 5})

    cached_payload = {
        "account_id": alice.id,
        "account_name": "alice",
        "ok": True,
        "error": None,
        "error_kind": None,
        "checked_at": now_iso,
        "quota": {
            "limit_bytes": 100 * 1024**3,
            "usage_bytes": 40 * 1024**3,
            "drive_bytes": 30 * 1024**3,
            "trash_bytes": 0,
            "free_bytes": 60 * 1024**3,
            "used_percent": 40.0,
            "status": "ok",
        },
        "folder": {
            "path": "Takeout",
            "found": True,
            "total_files": 2,
            "total_bytes": 3 * 1024**3,
            "zip_count": 2,
            "zip_bytes": 3 * 1024**3,
        },
        "summary": {
            "pending_batches": 0,
            "pending_bytes": 0,
            "ready_batches": 0,
            "settling_batches": 0,
            "incomplete_batches": 0,
            "completed_batches": 2,
        },
        "batches": [
            {
                "batch_id": "takeout-20261101T030000Z",
                "state": "completed",
                "parts_count": 1,
                "part_numbers": [1],
                "total_bytes": 1 * 1024**3,
                "newest_modified_at": "2026-11-01T03:00:00+00:00",
                "settle_remaining_seconds": None,
            },
            {
                "batch_id": "takeout-20261201T030000Z",
                "state": "completed",
                "parts_count": 1,
                "part_numbers": [1],
                "total_bytes": 2 * 1024**3,
                "newest_modified_at": "2026-12-01T03:00:00+00:00",
                "settle_remaining_seconds": None,
            },
        ],
    }

    fake_fetcher = MagicMock(spec=GoogleDriveFetcher)
    fake_fetcher.inspect_account_drive.return_value = cached_payload
    coordinator = SyncCoordinator(
        app_config,
        drive_fetcher_factory=lambda _cfg: fake_fetcher,
    )
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    # Accounts list reports completed_batches_count == 2
    accs = client.get("/api/accounts").json()["accounts"]
    assert accs[0]["completed_batches_count"] == 2

    # Populate Drive status cache
    assert client.post(f"/api/accounts/{alice.id}/drive-status").status_code == 200

    # Clear ONLY one specific batch -> flips it to ready, keeps the other completed, does NOT start sync
    resp1 = client.delete(
        f"/api/accounts/{alice.id}/batches?batch_id=takeout-20261101T030000Z"
    )
    assert resp1.status_code == 200
    body1 = resp1.json()
    assert body1["cleared_count"] == 1
    assert body1["account"]["completed_batches_count"] == 1
    assert coordinator.is_running is False
    assert body1["drive_status"]["summary"]["pending_batches"] == 1
    assert body1["drive_status"]["summary"]["ready_batches"] == 1
    assert body1["drive_status"]["summary"]["completed_batches"] == 1
    by_id1 = {b["batch_id"]: b for b in body1["drive_status"]["batches"]}
    assert by_id1["takeout-20261101T030000Z"]["state"] == "ready"
    assert by_id1["takeout-20261201T030000Z"]["state"] == "completed"

    with DedupeDB(app_config.db_path) as db:
        assert db.is_batch_completed("alice", "takeout-20261101T030000Z") is False
        assert db.is_batch_completed("alice", "takeout-20261201T030000Z") is True

    # Clear remaining completed batches for alice
    resp2 = client.delete(f"/api/accounts/{alice.id}/batches")
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["cleared_count"] == 1
    assert body2["account"]["completed_batches_count"] == 0
    assert body2["drive_status"]["summary"]["pending_batches"] == 2
    assert body2["drive_status"]["summary"]["completed_batches"] == 0
    assert coordinator.is_running is False

    # Unknown account returns 404
    assert client.delete("/api/accounts/999999/batches").status_code == 404


def test_accounts_api_flags_readonly_scope_when_delete_from_drive_enabled(
    app_config: AppConfig,
) -> None:
    """Accounts authorized with drive.readonly are flagged needs_scope_upgrade under DELETE_FROM_DRIVE=true,
    and reconnecting under full scope clears the flag."""
    from photounbox.config import DRIVE_SCOPE_FULL, DRIVE_SCOPE_READONLY

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        ro_acc = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref-alice",
            scopes=[DRIVE_SCOPE_READONLY],
        )
        rw_acc = db.upsert_account(
            name="bob",
            email="bob@example.com",
            drive_folder="Takeout",
            refresh_token="ref-bob",
            scopes=[DRIVE_SCOPE_FULL],
        )
    assert ro_acc.id is not None and rw_acc.id is not None

    # With DELETE_FROM_DRIVE=false, neither account needs a scope upgrade
    app_config.delete_from_drive = False
    app_config.google_drive_scope = DRIVE_SCOPE_READONLY
    coordinator = SyncCoordinator(app_config)
    app_ro = create_web_app(app_config, coordinator, oauth_manager=_StubOAuthManager(app_config))
    client_ro = TestClient(app_ro)
    accs_ro = {a["name"]: a for a in client_ro.get("/api/accounts").json()["accounts"]}
    assert accs_ro["alice"]["needs_scope_upgrade"] is False
    assert accs_ro["bob"]["needs_scope_upgrade"] is False

    # After enabling DELETE_FROM_DRIVE=true, alice is flagged while bob is not
    app_config.delete_from_drive = True
    app_config.google_drive_scope = DRIVE_SCOPE_FULL
    oauth_rw = _StubOAuthManager(app_config)
    app_rw = create_web_app(app_config, coordinator, oauth_manager=oauth_rw)
    client_rw = TestClient(app_rw)
    accs_rw = {a["name"]: a for a in client_rw.get("/api/accounts").json()["accounts"]}
    assert accs_rw["alice"]["needs_scope_upgrade"] is True
    assert accs_rw["bob"]["needs_scope_upgrade"] is False

    # Reconnecting alice upgrades her stored scope to full drive and clears needs_scope_upgrade
    start_resp = client_rw.post(
        "/api/accounts/oauth/start",
        json={"name": "alice", "drive_folder": "Takeout", "reconnect_account_id": ro_acc.id},
    )
    assert start_resp.status_code == 200
    parsed = urlparse(start_resp.json()["auth_url"])
    qs = parse_qs(parsed.query)
    assert qs["scope"] == [DRIVE_SCOPE_FULL]
    cb_resp = client_rw.get(
        f"/oauth/callback?code=valid-auth-code&state={qs['state'][0]}",
        follow_redirects=False,
    )
    assert cb_resp.status_code == 302
    accs_after = {a["name"]: a for a in client_rw.get("/api/accounts").json()["accounts"]}
    assert accs_after["alice"]["scopes"] == [DRIVE_SCOPE_FULL]
    assert accs_after["alice"]["needs_scope_upgrade"] is False


def test_csrf_protection_post_only_logout_and_origin_enforcement(app_config: AppConfig) -> None:
    """Verify GET /auth/logout is rejected without clearing cookies and cross-origin mutations return 403."""
    app_config.base_url = "https://photounbox.example.com"
    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=_StubOAuthManager(app_config))
    client = TestClient(app, base_url="https://photounbox.example.com")

    # GET /auth/logout is disabled to prevent image/link logout CSRF
    get_logout = client.get("/auth/logout", follow_redirects=False)
    assert get_logout.status_code in (404, 405)
    assert "set-cookie" not in {k.lower() for k in get_logout.headers}

    # Cross-site and sibling-subdomain (same-site) Fetch Metadata requests are blocked
    for bad_headers in (
        {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example.org"},
        {"Sec-Fetch-Site": "same-site", "Origin": "https://other-app.example.com"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "null"},
        {"Origin": "https://evil.example.org"},
        {"Referer": "https://evil.example.org/phish.html"},
    ):
        resp_logout = client.post("/auth/logout", headers=bad_headers)
        assert resp_logout.status_code == 403, f"Expected 403 for {bad_headers}"
        assert resp_logout.headers["x-content-type-options"] == "nosniff"
        assert resp_logout.headers["x-frame-options"] == "DENY"

        resp_api = client.post(
            "/api/accounts/oauth/start",
            json={"name": "alice", "drive_folder": "Takeout"},
            headers=bad_headers,
        )
        assert resp_api.status_code == 403, f"Expected 403 for {bad_headers}"

    # Legitimate same-origin browser requests (modern, dev-proxy, and legacy Origin/Referer) succeed
    for good_headers in (
        {"Sec-Fetch-Site": "same-origin", "Origin": "https://photounbox.example.com"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "http://frontend:5173"},
        {"Origin": "https://photounbox.example.com"},
        {"Referer": "https://photounbox.example.com/accounts"},
        {},
    ):
        resp = client.post("/auth/logout", headers=good_headers)
        assert resp.status_code == 200, f"Expected 200 for {good_headers}"
        assert resp.json() == {"signed_out": True}


def test_security_response_headers_across_spa_media_docs_and_hsts(app_config: AppConfig) -> None:
    """Verify baseline security headers, conditional HSTS, and route-specific CSP policies."""
    from conftest import save_image

    img_path = app_config.photos_dir / "2024" / "06" / "2024-06-01_12-00-00_IMG_SEC.jpg"
    save_image(img_path, width=320, height=240, seed=42)
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        rec_id = db.insert_media(
            MediaRecord(
                raw_sha256="sec_hdr_hash",
                final_sha256="sec_hdr_final",
                phash=None,
                width=320,
                height=240,
                file_size=img_path.stat().st_size,
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="IMG_SEC.jpg",
                dest_path=str(img_path),
                capture_date="2024-06-01T12:00:00+00:00",
                capture_epoch=1717243200,
                source_account="alice",
                export_batch_id="b1",
                processed_at="2026-01-01T00:00:00+00:00",
                status="active",
            )
        )

    # 1. HTTPS BASE_URL -> HSTS enabled + strict headers on SPA, media, and docs
    app_config.base_url = "https://photounbox.example.com"
    coordinator = SyncCoordinator(app_config)
    app_https = create_web_app(app_config, coordinator, oauth_manager=_StubOAuthManager(app_config))
    client_https = TestClient(app_https, base_url="https://photounbox.example.com")

    spa_resp = client_https.get("/")
    assert spa_resp.status_code == 200
    assert spa_resp.headers["x-content-type-options"] == "nosniff"
    assert spa_resp.headers["x-frame-options"] == "DENY"
    assert spa_resp.headers["referrer-policy"] == "same-origin"
    assert "camera=()" in spa_resp.headers["permissions-policy"]
    assert spa_resp.headers["strict-transport-security"] == "max-age=31536000"
    assert "frame-ancestors 'none'" in spa_resp.headers["content-security-policy"]
    assert "https://*.googleusercontent.com" in spa_resp.headers["content-security-policy"]

    # Media endpoints get strict default-src 'none' CSP + nosniff
    for media_url in (f"/api/media/file/{rec_id}", f"/api/media/thumb/{rec_id}"):
        m_resp = client_https.get(media_url)
        assert m_resp.status_code == 200
        assert m_resp.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'none'" in m_resp.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in m_resp.headers["content-security-policy"]

    # /docs keeps Swagger CDN assets allowed while preventing framing
    docs_resp = client_https.get("/docs")
    assert docs_resp.status_code == 200
    assert "https://cdn.jsdelivr.net" in docs_resp.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in docs_resp.headers["content-security-policy"]

    # 2. HTTP BASE_URL -> HSTS must NOT be emitted
    app_config.base_url = "http://localhost:8080"
    app_http = create_web_app(app_config, coordinator, oauth_manager=_StubOAuthManager(app_config))
    client_http = TestClient(app_http, base_url="http://localhost:8080")
    http_resp = client_http.get("/")
    assert http_resp.status_code == 200
    assert "strict-transport-security" not in http_resp.headers
    assert http_resp.headers["x-content-type-options"] == "nosniff"


def test_oauth_token_revocation_on_account_delete(app_config: AppConfig, caplog) -> None:
    """Verify GoogleOAuthManager.revoke_token handles 200, 400, and outages without leaking tokens,
    and DELETE /api/accounts/{id} deletes locally even if revocation cannot reach Google."""
    from unittest.mock import patch
    from urllib.error import HTTPError, URLError

    mgr = GoogleOAuthManager(app_config)
    secret_token = "1//0g_super_secret_refresh_token_xyz"
    captured_reqs: list[object] = []

    class _FakeResp:
        def __init__(self, status: int = 200) -> None:
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    def _ok_urlopen(req, timeout=5.0):
        captured_reqs.append((req, timeout))
        return _FakeResp(200)

    with patch("photounbox.google_oauth.urlopen", side_effect=_ok_urlopen):
        assert mgr.revoke_token(secret_token) is True
    assert len(captured_reqs) == 1
    req, _ = captured_reqs[0]
    assert req.full_url == "https://oauth2.googleapis.com/revoke"
    assert req.get_method() == "POST"
    assert f"token={secret_token}".encode("ascii") in req.data or "token=1%2F%2F0g_super_secret" in req.data.decode("ascii")

    # HTTP 400 (already revoked/expired) is treated as cleanly revoked
    err_400 = HTTPError("https://oauth2.googleapis.com/revoke", 400, "Bad Request", {}, None)
    with patch("photounbox.google_oauth.urlopen", side_effect=err_400):
        assert mgr.revoke_token(secret_token) is True

    # Network error returns False, never raises, and never logs the token
    with caplog.at_level("WARNING"):
        with patch("photounbox.google_oauth.urlopen", side_effect=URLError("offline")):
            assert mgr.revoke_token(secret_token) is False
    assert secret_token not in caplog.text

    # DELETE /api/accounts/{id} still removes account locally when revocation fails
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        acc = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token=secret_token,
        )
    assert acc.id is not None

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=mgr)
    client = TestClient(app)
    with patch("photounbox.google_oauth.urlopen", side_effect=URLError("offline")):
        del_resp = client.delete(f"/api/accounts/{acc.id}")
    assert del_resp.status_code == 200
    assert del_resp.json() == {"deleted": True, "token_revoked": False}
    assert client.get("/api/accounts").json()["accounts"] == []


def test_oidc_login_csrf_cookie_binding_and_drive_state_user_binding(app_config: AppConfig) -> None:
    """Verify OIDC login requires matching HttpOnly bind cookie and Drive OAuth binds to initiating user."""
    from photounbox.google_oauth import OIDC_BIND_COOKIE_NAME

    app_config.auth_allowed_emails = ("alice@example.com", "bob@example.com")

    class _MultiUserOidcManager(_StubOAuthManager):
        def exchange_oidc_code(
            self,
            *,
            code: str,
            code_verifier: Optional[str],
            expected_nonce: str,
        ) -> OidcUserClaims:
            if code == "bob-code":
                return OidcUserClaims(
                    sub="sub-bob",
                    email="bob@example.com",
                    email_verified=True,
                    name="Bob Example",
                )
            return OidcUserClaims(
                sub="sub-alice",
                email="alice@example.com",
                email_verified=True,
                name="Alice Example",
            )

    coordinator = SyncCoordinator(app_config)
    oauth = _MultiUserOidcManager(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=oauth)

    # 1. Login CSRF: victim browser without the bind cookie cannot complete attacker's OIDC state
    attacker_client = TestClient(app, base_url="https://photounbox.example.com")
    victim_client = TestClient(app, base_url="https://photounbox.example.com")

    login_resp = attacker_client.get("/auth/login?next=/dupes", follow_redirects=False)
    assert login_resp.status_code == 302
    assert OIDC_BIND_COOKIE_NAME in attacker_client.cookies
    attacker_state = parse_qs(urlparse(login_resp.headers["location"]).query)["state"][0]

    forged_cb = victim_client.get(
        f"/oauth/callback?code=alice-code&state={attacker_state}",
        follow_redirects=False,
    )
    assert forged_cb.status_code == 302
    assert "auth_error=" in forged_cb.headers["location"]
    assert SESSION_COOKIE_NAME not in victim_client.cookies

    # 2. Legitimate browser with matching bind cookie signs in cleanly and clears the bind cookie
    alice_client = TestClient(app, base_url="https://photounbox.example.com")
    login_alice = alice_client.get("/auth/login?next=/accounts", follow_redirects=False)
    alice_state = parse_qs(urlparse(login_alice.headers["location"]).query)["state"][0]
    ok_alice = alice_client.get(
        f"/oauth/callback?code=alice-code&state={alice_state}",
        follow_redirects=False,
    )
    assert ok_alice.status_code == 302
    assert ok_alice.headers["location"] == "/accounts"
    assert SESSION_COOKIE_NAME in alice_client.cookies

    # Sign Bob in on a separate browser session
    bob_client = TestClient(app, base_url="https://photounbox.example.com")
    login_bob = bob_client.get("/auth/login", follow_redirects=False)
    bob_state = parse_qs(urlparse(login_bob.headers["location"]).query)["state"][0]
    assert bob_client.get(
        f"/oauth/callback?code=bob-code&state={bob_state}",
        follow_redirects=False,
    ).status_code == 302

    # 3. Drive OAuth state initiated by Alice cannot be completed by Bob's session
    drive_start = alice_client.post(
        "/api/accounts/oauth/start",
        json={"name": "alice-drive", "drive_folder": "Takeout"},
    )
    assert drive_start.status_code == 200
    drive_state = parse_qs(urlparse(drive_start.json()["auth_url"]).query)["state"][0]

    cross_user_cb = bob_client.get(
        f"/oauth/callback?code=valid-auth-code&state={drive_state}",
        follow_redirects=False,
    )
    assert cross_user_cb.status_code == 302
    assert "error=" in cross_user_cb.headers["location"]
    assert "mismatch" in cross_user_cb.headers["location"].lower()
    assert alice_client.get("/api/accounts").json()["accounts"] == []


def test_oauth_pending_state_maps_bounded_and_errors_sanitized(app_config: AppConfig) -> None:
    """Verify pending OAuth/OIDC maps evict oldest entries at cap and callback errors never reflect raw strings."""
    # 1. Bounded state maps
    bounded = GoogleOAuthManager(app_config, max_pending_oauth=3, max_pending_oidc=3)
    oauth_states = [bounded.start_flow(account_name=f"acc{i}")[1] for i in range(5)]
    assert len(bounded._pending) == 3
    assert oauth_states[0] not in bounded._pending
    assert oauth_states[1] not in bounded._pending
    assert oauth_states[-1] in bounded._pending

    oidc_states = [bounded.start_oidc_login()[1] for _ in range(5)]
    assert len(bounded._pending_oidc) == 3
    assert oidc_states[0] not in bounded._pending_oidc
    assert oidc_states[-1] in bounded._pending_oidc

    # 2. Reflected error sanitization & state cleanup on error callback + unexpected exception
    class _ExplodingOAuthManager(_StubOAuthManager):
        def exchange_code(self, *, code: str, code_verifier: Optional[str]) -> OAuthTokenBundle:
            raise RuntimeError("INTERNAL_SQLITE_PATH=/secret/internal/traceback")

    coordinator = SyncCoordinator(app_config)
    oauth = _ExplodingOAuthManager(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=oauth)
    client = TestClient(app, base_url="https://photounbox.example.com")

    # Start a Drive flow, then hit callback with crafted phishing error -> state discarded & text NOT reflected
    start1 = client.post(
        "/api/accounts/oauth/start",
        json={"name": "alice", "drive_folder": "Takeout"},
    )
    state1 = parse_qs(urlparse(start1.json()["auth_url"]).query)["state"][0]
    phish_cb = client.get(
        f"/oauth/callback?error=Visit+evil.example.org+now&state={state1}",
        follow_redirects=False,
    )
    assert phish_cb.status_code == 302
    assert "evil.example.org" not in phish_cb.headers["location"]
    assert state1 not in oauth._pending

    # Known Google error code maps cleanly
    denied_cb = client.get("/oauth/callback?error=access_denied", follow_redirects=False)
    assert denied_cb.status_code == 302
    assert "cancelled%20or%20denied" in denied_cb.headers["location"]

    # Unexpected exception during exchange_code does not leak internal error text into redirect URL
    start2 = client.post(
        "/api/accounts/oauth/start",
        json={"name": "alice", "drive_folder": "Takeout"},
    )
    state2 = parse_qs(urlparse(start2.json()["auth_url"]).query)["state"][0]
    boom_cb = client.get(
        f"/oauth/callback?code=valid-auth-code&state={state2}",
        follow_redirects=False,
    )
    assert boom_cb.status_code == 302
    assert "INTERNAL_SQLITE_PATH" not in boom_cb.headers["location"]
    assert "Unexpected%20OAuth%20error" in boom_cb.headers["location"]


def test_session_revocation_logout_all_and_structured_audit_logging(
    app_config: AppConfig, caplog
) -> None:
    """POST /auth/logout-all bumps per-user revocation epoch in /data/.session_epochs.json (0600)
    to invalidate only that user's active cookies while leaving other users signed in,
    and destructive actions emit structured AUDIT logs with the acting user's email."""
    import logging
    import os
    import stat
    from photounbox.auth_session import (
        SESSION_COOKIE_NAME,
        SESSION_EPOCHS_FILENAME,
        SessionManager,
        SessionRevocationStore,
        SessionUser,
    )
    from photounbox.backup_db import create_db_backup
    from photounbox.google_oauth import GoogleOAuthManager, OidcUserClaims

    app_config.auth_allowed_emails = ("alice@example.com", "bob@example.com")
    app_config.auth_session_secret = "audit-and-revocation-test-secret"
    app_config.base_url = "https://photounbox.example.com"

    class _FakeOidcOAuth(GoogleOAuthManager):
        def exchange_oidc_code(
            self, *, code: str, expected_nonce: str, code_verifier: Optional[str]
        ) -> OidcUserClaims:
            return OidcUserClaims(
                sub="sub-alice",
                email="alice@example.com",
                email_verified=True,
                name="Alice Example",
            )

        def revoke_token(self, token: str) -> bool:
            return True

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator, oauth_manager=_FakeOidcOAuth(app_config))

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        acc = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="1//audit-refresh",
        )
    backup_res = create_db_backup(app_config.db_path, app_config.backup_dir)

    # Unauthenticated POST /auth/logout-all is rejected with 401
    unauth_client = TestClient(app)
    assert unauth_client.post("/auth/logout-all").status_code == 401

    # Simulate two Alice browsers (A and B) plus Bob's browser signed in at epoch 0
    sessions = SessionManager.from_config(app_config)
    alice_user = SessionUser(sub="sub-alice", email="alice@example.com", name="Alice Example")
    bob_user = SessionUser(sub="sub-bob", email="bob@example.com", name="Bob Example")
    tok_a = sessions.create_token(alice_user, epoch=0)
    tok_b = sessions.create_token(alice_user, epoch=0)
    tok_bob = sessions.create_token(bob_user, epoch=0)

    client_a = TestClient(app)
    client_b = TestClient(app)
    client_bob = TestClient(app)
    client_a.cookies.set(SESSION_COOKIE_NAME, tok_a)
    client_b.cookies.set(SESSION_COOKIE_NAME, tok_b)
    client_bob.cookies.set(SESSION_COOKIE_NAME, tok_bob)

    assert client_a.get("/api/accounts").status_code == 200
    assert client_b.get("/api/accounts").status_code == 200
    assert client_bob.get("/api/accounts").status_code == 200

    # Perform destructive actions as Alice and verify AUDIT logs capture actor email
    with caplog.at_level(logging.INFO, logger="photounbox.web_app"):
        del_backup_resp = client_a.delete(f"/api/backups/{backup_res.backup.filename}")
        assert del_backup_resp.status_code == 200

        del_acc_resp = client_a.delete(f"/api/accounts/{acc.id}")
        assert del_acc_resp.status_code == 200

        # Alice triggers "Sign out everywhere" -> invalidates Alice A & B, leaves Bob signed in
        logout_all_resp = client_a.post("/auth/logout-all")
        assert logout_all_resp.status_code == 200
        body = logout_all_resp.json()
        assert body["signed_out"] is True
        assert body["revoked_all"] is True
        assert body["session_epoch"] == 1

    # Alice's second browser is immediately rejected, while Bob remains authenticated
    assert client_b.get("/api/accounts").status_code == 401
    assert client_b.get("/api/auth/me").json()["authenticated"] is False
    assert client_bob.get("/api/accounts").status_code == 200
    assert client_bob.get("/api/auth/me").json()["authenticated"] is True

    # Epoch persists in /data/.session_epochs.json with 0600 permissions across store reloads
    epochs_file = app_config.data_dir / SESSION_EPOCHS_FILENAME
    assert epochs_file.is_file()
    assert stat.S_IMODE(os.stat(epochs_file).st_mode) == 0o600
    reloaded_store = SessionRevocationStore.from_config(app_config)
    assert reloaded_store.get_user_epoch("sub-alice") == 1
    assert reloaded_store.get_user_epoch("sub-bob") == 0

    # Fresh OIDC login for Alice gets epoch=1 and succeeds
    fresh_client = TestClient(app, base_url="https://photounbox.example.com")
    login_resp = fresh_client.get("/auth/login", follow_redirects=False)
    state = parse_qs(urlparse(login_resp.headers["location"]).query)["state"][0]
    cb_resp = fresh_client.get(f"/oauth/callback?code=ok&state={state}", follow_redirects=False)
    assert cb_resp.status_code == 302
    assert fresh_client.get("/api/accounts").status_code == 200

    # Verify structured AUDIT log lines
    audit_lines = [rec.getMessage() for rec in caplog.records if rec.getMessage().startswith("AUDIT ")]
    assert any(
        "actor=alice@example.com" in line
        and "action=backup.delete" in line
        and f"filename={backup_res.backup.filename}" in line
        for line in audit_lines
    )
    assert any(
        "actor=alice@example.com" in line
        and "action=account.delete" in line
        and "account=alice" in line
        for line in audit_lines
    )
    assert any(
        "actor=alice@example.com" in line
        and "action=auth.logout_all" in line
        and "session_epoch=1" in line
        for line in audit_lines
    )


def test_healthz_and_readyz_verify_sqlite_and_volume_writability(
    app_config: AppConfig, monkeypatch
) -> None:
    """/healthz and /readyz verify SQLite readability and volume writability, returning 503 when degraded."""
    import errno
    import tempfile

    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    # 1. Healthy state -> 200 OK with database + all 5 volumes ok
    for endpoint in ("/healthz", "/readyz"):
        resp = client.get(endpoint)
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["checks"]["database"] == "ok"
        assert body["checks"]["volumes"] == {
            "data": "ok",
            "staging": "ok",
            "photos": "ok",
            "dupes_review": "ok",
            "backups": "ok",
        }

    # 2. Unwritable volume (simulated EROFS) -> 503 with safe status string (no raw host path leaked)
    app_config.staging_dir.mkdir(parents=True, exist_ok=True)
    real_mkstemp = tempfile.mkstemp

    def _fail_staging_write(*args, **kwargs):
        if kwargs.get("dir") == str(app_config.staging_dir):
            raise OSError(errno.EROFS, "Read-only file system")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", _fail_staging_write)
    degraded_resp = client.get("/readyz")
    assert degraded_resp.status_code == 503
    degraded = degraded_resp.json()
    assert degraded["ok"] is False
    assert degraded["checks"]["database"] == "ok"
    assert degraded["checks"]["volumes"]["staging"] == "unwritable"
    assert str(app_config.staging_dir) not in degraded_resp.text
    monkeypatch.undo()

    # 3. Non-directory volume path -> 503 not_a_directory
    app_config.backup_dir.write_text("not a dir", encoding="utf-8")
    bad_dir_resp = client.get("/healthz")
    assert bad_dir_resp.status_code == 503
    assert bad_dir_resp.json()["checks"]["volumes"]["backups"] == "not_a_directory"
    app_config.backup_dir.unlink()

    # 4. Corrupt SQLite database -> 503 database=error
    app_config.db_path.write_bytes(b"corrupted-not-sqlite")
    bad_db_resp = client.get("/healthz")
    assert bad_db_resp.status_code == 503
    assert bad_db_resp.json()["ok"] is False
    assert bad_db_resp.json()["checks"]["database"] == "error"
