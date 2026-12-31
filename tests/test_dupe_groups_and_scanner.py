"""Tests for grouped Dupes Review, atomic group resolution, ignored_dupe_pairs, and scan-dupes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from fastapi.testclient import TestClient

from photounbox.cli import main as cli_main
from photounbox.config import AppConfig
from photounbox.coordinator import SyncCoordinator
from photounbox.dedupe_db import DedupeDB, LATEST_SCHEMA_VERSION, MediaRecord
from photounbox.dupe_scanner import scan_library_for_dupes
from photounbox.web_app import create_web_app

from conftest import save_image


def _insert_photo(
    db: DedupeDB,
    *,
    path: Path,
    raw_sha: str,
    phash: str | None,
    width: int,
    height: int,
    capture_dt: datetime,
    account: str = "alice",
    status: str = "active",
    duplicate_of_id: int | None = None,
    hamming_distance: int | None = None,
    match_reason: str | None = None,
    has_gps: bool = False,
    seed: int = 1,
    quality: int = 85,
) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    save_image(path, width=width, height=height, seed=seed, quality=quality)
    file_size = path.stat().st_size
    return db.insert_media(
        MediaRecord(
            raw_sha256=raw_sha,
            final_sha256=f"fin-{raw_sha}",
            phash=phash,
            width=width,
            height=height,
            file_size=file_size,
            is_edited=False,
            has_gps=has_gps,
            has_description=False,
            original_filename=path.name,
            dest_path=str(path),
            capture_date=capture_dt.isoformat(),
            capture_epoch=int(capture_dt.timestamp()),
            source_account=account,
            export_batch_id="takeout-20260801T000000Z",
            processed_at="2026-08-02T00:00:00+00:00",
            status=status,
            duplicate_of_id=duplicate_of_id,
            hamming_distance=hamming_distance,
            match_reason=match_reason,
        )
    )


def test_grouped_dupes_api_full_group_filtering_and_sorting(app_config: AppConfig) -> None:
    """Verify /api/dupes/groups groups by duplicate_of_id and returns full groups when any member matches filters."""
    app_config.photos_dir.mkdir(parents=True, exist_ok=True)
    app_config.dupes_review_dir.mkdir(parents=True, exist_ok=True)

    dt_burst = datetime(2025, 7, 14, 15, 0, 0, tzinfo=timezone.utc)
    dt_pair = datetime(2025, 8, 3, 12, 0, 0, tzinfo=timezone.utc)

    with DedupeDB(app_config.db_path) as db:
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION

        # Group 1: 4-photo burst (winner=alice, losers=bob d=1, alice d=3, bob d=7)
        w1 = _insert_photo(
            db,
            path=app_config.photos_dir / "2025" / "07" / "BURST_WIN.jpg",
            raw_sha="g1-w",
            phash="0000000000000000",
            width=1600,
            height=1200,
            capture_dt=dt_burst,
            account="alice",
            seed=10,
            quality=95,
        )
        _insert_photo(
            db,
            path=app_config.dupes_review_dir / "BURST_L1.jpg",
            raw_sha="g1-l1",
            phash="0000000000000001",
            width=1200,
            height=900,
            capture_dt=dt_burst + timedelta(seconds=2),
            account="bob",
            status="quarantined",
            duplicate_of_id=w1,
            hamming_distance=1,
            seed=10,
            quality=80,
        )
        _insert_photo(
            db,
            path=app_config.dupes_review_dir / "BURST_L2.jpg",
            raw_sha="g1-l2",
            phash="0000000000000007",
            width=1000,
            height=750,
            capture_dt=dt_burst + timedelta(seconds=4),
            account="alice",
            status="quarantined",
            duplicate_of_id=w1,
            hamming_distance=3,
            seed=10,
            quality=75,
        )
        _insert_photo(
            db,
            path=app_config.dupes_review_dir / "BURST_L3.jpg",
            raw_sha="g1-l3",
            phash="000000000000007f",
            width=800,
            height=600,
            capture_dt=dt_burst + timedelta(seconds=6),
            account="bob",
            status="quarantined",
            duplicate_of_id=w1,
            hamming_distance=7,
            seed=10,
            quality=70,
        )

        # Group 2: 2-photo pair (winner=bob, loser=bob d=5, google_edit)
        w2 = _insert_photo(
            db,
            path=app_config.photos_dir / "2025" / "08" / "PAIR_WIN.jpg",
            raw_sha="g2-w",
            phash="ffffffffffffffff",
            width=1920,
            height=1080,
            capture_dt=dt_pair,
            account="bob",
            seed=20,
            quality=95,
        )
        _insert_photo(
            db,
            path=app_config.dupes_review_dir / "PAIR_L1.jpg",
            raw_sha="g2-l1",
            phash="ffffffffffffffe0",
            width=1000,
            height=750,
            capture_dt=dt_pair + timedelta(seconds=5),
            account="bob",
            status="quarantined",
            duplicate_of_id=w2,
            hamming_distance=5,
            match_reason="google_edit",
            seed=20,
            quality=70,
        )

    client = TestClient(create_web_app(app_config, SyncCoordinator(app_config)))

    # Unfiltered returns 2 groups covering 4 quarantined files
    res = client.get("/api/dupes/groups").json()
    assert res["total_groups"] == 2
    assert res["total_quarantined"] == 4
    assert len(res["groups"]) == 2
    assert res["groups"][0]["member_count"] == 4
    assert res["groups"][0]["quarantined_count"] == 3
    assert res["groups"][0]["min_distance"] == 1
    assert res["groups"][0]["max_distance"] == 7
    assert res["groups"][0]["members"][0]["is_winner"] is True
    assert [m["distance"] for m in res["groups"][0]["members"]] == [0, 1, 3, 7]

    # Full-group filter: max_distance=1 matches Group 1 and returns ALL 4 members (including d=3 and d=7)
    dist_filtered = client.get("/api/dupes/groups?max_distance=1").json()
    assert dist_filtered["total_groups"] == 1
    assert dist_filtered["total_quarantined"] == 3
    assert dist_filtered["groups"][0]["member_count"] == 4
    assert len(dist_filtered["groups"][0]["losers"]) == 3

    # Full-group filter: account=alice matches Group 1 (contains alice winner + alice loser) and returns bob's siblings too
    alice_filtered = client.get("/api/dupes/groups?account=alice").json()
    assert alice_filtered["total_groups"] == 1
    assert alice_filtered["groups"][0]["member_count"] == 4

    # Match reason filter: google_edit matches only Group 2
    edit_filtered = client.get("/api/dupes/groups?match_reason=google_edit").json()
    assert edit_filtered["total_groups"] == 1
    assert edit_filtered["groups"][0]["group_id"] == f"winner-{w2}"

    # Sort by group_size desc puts 4-photo burst first, asc puts 2-photo pair first
    by_gsize_asc = client.get("/api/dupes/groups?sort=group_size&order=asc").json()
    assert [g["member_count"] for g in by_gsize_asc["groups"]] == [2, 4]
    by_gsize_desc = client.get("/api/dupes/groups?sort=group_size&order=desc").json()
    assert [g["member_count"] for g in by_gsize_desc["groups"]] == [4, 2]

    # Purge-all with include_group_siblings=True and max_distance=1 purges all 3 quarantined copies of Group 1
    purge_resp = client.post(
        "/api/dupes/purge-all",
        json={"max_distance": 1, "include_group_siblings": True},
    )
    assert purge_resp.status_code == 200
    assert purge_resp.json()["purged_count"] == 3
    assert client.get("/api/dupes/groups").json()["total_groups"] == 1


def test_resolve_dupe_group_keep_subset_swap_and_remember_kept_pairs(app_config: AppConfig) -> None:
    """Verify POST /api/dupes/groups/resolve atomically keeps selected shots, purges unselected,
    and records co-kept pairs in ignored_dupe_pairs so future scans skip them."""
    app_config.photos_dir.mkdir(parents=True, exist_ok=True)
    app_config.dupes_review_dir.mkdir(parents=True, exist_ok=True)
    dt = datetime(2025, 9, 10, 14, 0, 0, tzinfo=timezone.utc)

    with DedupeDB(app_config.db_path) as db:
        # 4-photo burst: keep winner + loser2, purge loser1 + loser3
        w_path = app_config.photos_dir / "2025" / "09" / "SHOT_1.jpg"
        l1_path = app_config.dupes_review_dir / "SHOT_2.jpg"
        l2_path = app_config.dupes_review_dir / "SHOT_3.jpg"
        l3_path = app_config.dupes_review_dir / "SHOT_4.jpg"

        w_id = _insert_photo(db, path=w_path, raw_sha="s1", phash="0000000000000000", width=1600, height=1200, capture_dt=dt, seed=31, quality=95)
        l1_id = _insert_photo(db, path=l1_path, raw_sha="s2", phash="0000000000000001", width=1400, height=1050, capture_dt=dt + timedelta(seconds=1), status="quarantined", duplicate_of_id=w_id, hamming_distance=1, seed=31, quality=85)
        l2_id = _insert_photo(db, path=l2_path, raw_sha="s3", phash="0000000000000003", width=1400, height=1050, capture_dt=dt + timedelta(seconds=2), status="quarantined", duplicate_of_id=w_id, hamming_distance=2, seed=31, quality=84)
        l3_id = _insert_photo(db, path=l3_path, raw_sha="s4", phash="0000000000000007", width=1000, height=750, capture_dt=dt + timedelta(seconds=3), status="quarantined", duplicate_of_id=w_id, hamming_distance=3, seed=31, quality=75)

        # Second 3-photo burst: swap winner (purge original winner + l4, keep ONLY l5)
        w2_path = app_config.photos_dir / "2025" / "09" / "ALT_1.jpg"
        l4_path = app_config.dupes_review_dir / "ALT_2.jpg"
        l5_path = app_config.dupes_review_dir / "ALT_3.jpg"
        dt2 = dt + timedelta(days=2)
        w2_id = _insert_photo(db, path=w2_path, raw_sha="a1", phash="1111111111111111", width=1600, height=1200, capture_dt=dt2, seed=32, quality=95)
        l4_id = _insert_photo(db, path=l4_path, raw_sha="a2", phash="1111111111111110", width=1200, height=900, capture_dt=dt2 + timedelta(seconds=1), status="quarantined", duplicate_of_id=w2_id, hamming_distance=1, seed=32, quality=80)
        l5_id = _insert_photo(db, path=l5_path, raw_sha="a3", phash="1111111111111113", width=1200, height=900, capture_dt=dt2 + timedelta(seconds=2), status="quarantined", duplicate_of_id=w2_id, hamming_distance=1, seed=32, quality=82)

    client = TestClient(create_web_app(app_config, SyncCoordinator(app_config)))

    # 1. Resolve burst 1: keep w_id + l2_id, purge l1_id + l3_id
    r1 = client.post(
        "/api/dupes/groups/resolve",
        json={"keep_ids": [w_id, l2_id], "purge_ids": [l1_id, l3_id]},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["resolved"] is True
    assert d1["kept_ids"] == [w_id, l2_id]
    assert d1["promoted_ids"] == [l2_id]
    assert d1["purged_ids"] == [l1_id, l3_id]
    assert d1["ignored_pairs_added"] == 1
    restored_l2 = Path(d1["restored_paths"][str(l2_id)])
    assert restored_l2.is_file()
    assert w_path.is_file()
    assert not l1_path.exists()
    assert not l2_path.exists()
    assert not l3_path.exists()

    with DedupeDB(app_config.db_path) as db:
        assert db.get_by_id(w_id).status == "active"  # type: ignore[union-attr]
        assert db.get_by_id(l2_id).status == "active"  # type: ignore[union-attr]
        assert db.get_by_id(l1_id).status == "purged"  # type: ignore[union-attr]
        assert db.get_by_id(l3_id).status == "purged"  # type: ignore[union-attr]
        expected_pair = (min(w_id, l2_id), max(w_id, l2_id))
        assert expected_pair in db.list_ignored_dupe_pairs()

    # 2. Resolve burst 2: swap winner -> keep ONLY l5_id, purge w2_id + l4_id
    r2 = client.post(
        "/api/dupes/groups/resolve",
        json={"keep_ids": [l5_id], "purge_ids": [w2_id, l4_id]},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["kept_ids"] == [l5_id]
    assert d2["promoted_ids"] == [l5_id]
    assert d2["purged_ids"] == [w2_id, l4_id]
    assert d2["ignored_pairs_added"] == 0
    assert Path(d2["restored_paths"][str(l5_id)]).is_file()
    assert not w2_path.exists()
    assert not l4_path.exists()
    assert not l5_path.exists()

    # Queue is now completely empty
    assert client.get("/api/dupes/groups").json()["total_groups"] == 0

    # 3. Running scan-dupes again skips (w_id, l2_id) because they were explicitly kept together!
    scan_res = scan_library_for_dupes(
        app_config,
        threshold=8,
        window_seconds=300,
        dry_run=True,
    )
    assert scan_res.groups_found == 0
    assert scan_res.ignored_pairs_skipped == 1

    # Explicitly disabling respect_ignored DOES find them again
    scan_forced = scan_library_for_dupes(
        app_config,
        threshold=8,
        window_seconds=300,
        dry_run=True,
        respect_ignored=False,
    )
    assert scan_forced.groups_found == 1
    assert scan_forced.photos_quarantined == 1


def test_scan_library_for_dupes_clustering_cli_and_api(
    app_config: AppConfig, monkeypatch, capsys
) -> None:
    """Verify scan-dupes clusters multi-photo bursts, supports dry-run & live via CLI & API,
    recomputes missing pHashes, and never merges ignored pairs transitively."""
    app_config.photos_dir.mkdir(parents=True, exist_ok=True)
    app_config.dupes_review_dir.mkdir(parents=True, exist_ok=True)

    dt1 = datetime(2025, 6, 1, 10, 0, 0, tzinfo=timezone.utc)
    dt2 = datetime(2025, 6, 1, 15, 0, 0, tzinfo=timezone.utc)

    with DedupeDB(app_config.db_path) as db:
        # 3-photo burst taken 5 seconds apart, pHash distances 6 (above default threshold 4, within burst threshold 8)
        b1 = _insert_photo(db, path=app_config.photos_dir / "2025" / "06" / "BURST_A.jpg", raw_sha="b1", phash="0000000000000000", width=1600, height=1200, capture_dt=dt1, seed=51, quality=95)
        b2 = _insert_photo(db, path=app_config.photos_dir / "2025" / "06" / "BURST_B.jpg", raw_sha="b2", phash="000000000000003f", width=1200, height=900, capture_dt=dt1 + timedelta(seconds=3), seed=51, quality=85)
        b3 = _insert_photo(db, path=app_config.photos_dir / "2025" / "06" / "BURST_C.jpg", raw_sha="b3", phash="000000000000001f", width=1000, height=750, capture_dt=dt1 + timedelta(seconds=6), seed=51, quality=80)

        # Unrelated photo 5 hours later with identical phash — outside 5-minute burst window!
        far_id = _insert_photo(db, path=app_config.photos_dir / "2025" / "06" / "FAR_SAME_HASH.jpg", raw_sha="far", phash="0000000000000000", width=1200, height=900, capture_dt=dt2, seed=51, quality=85)

        # Pair with missing pHash (tests --recompute-missing)
        dt3 = datetime(2025, 6, 5, 11, 0, 0, tzinfo=timezone.utc)
        _insert_photo(db, path=app_config.photos_dir / "2025" / "06" / "NOPH_1.jpg", raw_sha="np1", phash=None, width=1000, height=750, capture_dt=dt3, seed=77, quality=94)
        _insert_photo(db, path=app_config.photos_dir / "2025" / "06" / "NOPH_2.jpg", raw_sha="np2", phash=None, width=600, height=450, capture_dt=dt3 + timedelta(seconds=10), seed=77, quality=72)

    # 1. Dry-run via CLI at threshold=8, window=5 minutes finds ONLY the 3-photo burst (not far_id, not missing-phash)
    monkeypatch.setenv("DATA_DIR", str(app_config.data_dir))
    monkeypatch.setenv("STAGING_DIR", str(app_config.staging_dir))
    monkeypatch.setenv("PHOTOS_DIR", str(app_config.photos_dir))
    monkeypatch.setenv("DUPES_REVIEW_DIR", str(app_config.dupes_review_dir))
    monkeypatch.setenv("BACKUP_DIR", str(app_config.backup_dir))
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", app_config.token_encryption_key)
    monkeypatch.setenv("TZ", app_config.tz)

    rc = cli_main(["scan-dupes", "--dry-run", "--threshold", "8", "--window-minutes", "5"])
    assert rc == 0
    raw_out = capsys.readouterr().out
    cli_out = json.loads(raw_out[raw_out.index("{") :])
    assert cli_out["dry_run"] is True
    assert cli_out["groups_found"] == 1
    assert cli_out["photos_quarantined"] == 2
    assert cli_out["largest_group_size"] == 3
    assert cli_out["group_size_breakdown"] == {"2": 0, "3": 1, "4+": 0}
    assert cli_out["missing_phash_count"] == 2
    # Dry-run left all files untouched in /photos/
    assert (app_config.photos_dir / "2025" / "06" / "BURST_B.jpg").is_file()
    assert (app_config.photos_dir / "2025" / "06" / "BURST_C.jpg").is_file()

    # 2. Preview + Live scan via Web API with recompute_missing=True finds BOTH groups (3-photo burst + 2-photo pair)
    client = TestClient(create_web_app(app_config, SyncCoordinator(app_config)))
    preview = client.post(
        "/api/dupes/scan",
        json={"threshold": 8, "window_seconds": 300, "dry_run": True, "recompute_missing": True},
    )
    assert preview.status_code == 200
    p_data = preview.json()
    assert p_data["groups_found"] == 2
    assert p_data["photos_quarantined"] == 3
    assert p_data["phashes_computed"] == 2
    assert len(p_data["sample_groups"]) == 2

    live = client.post(
        "/api/dupes/scan",
        json={"threshold": 8, "window_seconds": 300, "dry_run": False, "recompute_missing": True},
    )
    assert live.status_code == 200
    l_data = live.json()
    assert l_data["dry_run"] is False
    assert l_data["groups_found"] == 2
    assert l_data["photos_quarantined"] == 3
    assert l_data["errors"] == 0

    # Winner b1 stays active in /photos/, b2 & b3 are quarantined pointing to b1, far_id untouched
    with DedupeDB(app_config.db_path) as db:
        assert db.get_by_id(b1).status == "active"  # type: ignore[union-attr]
        assert db.get_by_id(b2).status == "quarantined"  # type: ignore[union-attr]
        assert db.get_by_id(b2).duplicate_of_id == b1  # type: ignore[union-attr]
        assert db.get_by_id(b3).status == "quarantined"  # type: ignore[union-attr]
        assert db.get_by_id(b3).duplicate_of_id == b1  # type: ignore[union-attr]
        assert db.get_by_id(far_id).status == "active"  # type: ignore[union-attr]

    # /api/dupes/groups now surfaces both newly scanned groups!
    groups_resp = client.get("/api/dupes/groups?sort=group_size&order=desc").json()
    assert groups_resp["total_groups"] == 2
    assert groups_resp["total_quarantined"] == 3
    assert [g["member_count"] for g in groups_resp["groups"]] == [3, 2]


def test_restore_all_dupes_undo_vs_remember_ignored_and_filtered(app_config: AppConfig) -> None:
    """Verify POST /api/dupes/restore-all supports filtered full-group restores, undo mode
    (remember_ignored_pairs=False), and permanent keep mode (remember_ignored_pairs=True)."""
    app_config.photos_dir.mkdir(parents=True, exist_ok=True)
    app_config.dupes_review_dir.mkdir(parents=True, exist_ok=True)
    dt1 = datetime(2025, 7, 14, 15, 0, 0, tzinfo=timezone.utc)
    dt2 = datetime(2025, 8, 3, 12, 0, 0, tzinfo=timezone.utc)

    with DedupeDB(app_config.db_path) as db:
        # Group 1: 3-photo burst (distances 1 and 3)
        w1 = _insert_photo(db, path=app_config.photos_dir / "2025" / "07" / "G1_W.jpg", raw_sha="ra-g1-w", phash="0000000000000000", width=1600, height=1200, capture_dt=dt1, seed=81, quality=95)
        l1a = _insert_photo(db, path=app_config.dupes_review_dir / "G1_L1.jpg", raw_sha="ra-g1-l1", phash="0000000000000001", width=1200, height=900, capture_dt=dt1 + timedelta(seconds=2), status="quarantined", duplicate_of_id=w1, hamming_distance=1, seed=81, quality=80)
        l1b = _insert_photo(db, path=app_config.dupes_review_dir / "G1_L2.jpg", raw_sha="ra-g1-l2", phash="0000000000000007", width=1000, height=750, capture_dt=dt1 + timedelta(seconds=4), status="quarantined", duplicate_of_id=w1, hamming_distance=3, seed=81, quality=75)

        # Group 2: 2-photo pair (distance 4)
        w2 = _insert_photo(db, path=app_config.photos_dir / "2025" / "08" / "G2_W.jpg", raw_sha="ra-g2-w", phash="ffffffffffffffff", width=1600, height=1200, capture_dt=dt2, seed=82, quality=95)
        l2 = _insert_photo(db, path=app_config.dupes_review_dir / "G2_L1.jpg", raw_sha="ra-g2-l1", phash="fffffffffffffff0", width=1000, height=750, capture_dt=dt2 + timedelta(seconds=2), status="quarantined", duplicate_of_id=w2, hamming_distance=4, seed=82, quality=75)

    client = TestClient(create_web_app(app_config, SyncCoordinator(app_config)))

    # 1. Filtered Restore in Undo mode (max_distance=1 -> restores FULL Group 1: both l1a & l1b, 0 ignored pairs)
    r1 = client.post(
        "/api/dupes/restore-all",
        json={"max_distance": 1, "remember_ignored_pairs": False},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["restored_count"] == 2
    assert d1["missing_count"] == 0
    assert d1["ignored_pairs_added"] == 0
    assert d1["filtered"] is True
    assert d1["remember_ignored_pairs"] is False

    with DedupeDB(app_config.db_path) as db:
        r_l1a = db.get_by_id(l1a)
        r_l1b = db.get_by_id(l1b)
        r_l2 = db.get_by_id(l2)
        assert r_l1a is not None and r_l1a.status == "active" and Path(r_l1a.dest_path).is_file()
        assert r_l1b is not None and r_l1b.status == "active" and Path(r_l1b.dest_path).is_file()
        assert r_l2 is not None and r_l2.status == "quarantined"
        assert db.count_ignored_dupe_pairs() == 0

    # Undo mode allows a future scan-dupes run to re-discover Group 1
    rescan_undo = scan_library_for_dupes(app_config, threshold=4, window_seconds=300, dry_run=True)
    assert rescan_undo.groups_found == 1
    assert rescan_undo.photos_quarantined == 2

    # 2. Unfiltered Restore with remember_ignored_pairs=True restores Group 2 AND saves (w2, l2)
    r2 = client.post(
        "/api/dupes/restore-all",
        json={"remember_ignored_pairs": True},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["restored_count"] == 1
    assert d2["ignored_pairs_added"] == 1
    assert d2["filtered"] is False
    assert d2["remember_ignored_pairs"] is True

    with DedupeDB(app_config.db_path) as db:
        r_l2_after = db.get_by_id(l2)
        assert r_l2_after is not None and r_l2_after.status == "active"
        assert (min(w2, l2), max(w2, l2)) in db.list_ignored_dupe_pairs()

    # Future scan-dupes finds Group 1 (undo mode) but SKIPS Group 2 (remembered!)
    rescan_after = scan_library_for_dupes(app_config, threshold=4, window_seconds=300, dry_run=True)
    assert rescan_after.groups_found == 1
    assert rescan_after.ignored_pairs_skipped == 1

