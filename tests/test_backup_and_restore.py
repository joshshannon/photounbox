"""Tests for online SQLite hot backups, retention pruning, API endpoints, and Option B self-healing restore."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import sqlite3

from fastapi.testclient import TestClient
import pytest

from photounbox.backup_db import create_db_backup, list_db_backups
from photounbox.config import AppConfig, ConfigError, load_app_config
from photounbox.coordinator import SyncCoordinator
from photounbox.dedupe_db import DedupeDB
from photounbox.pipeline import SyncPipeline
from photounbox.web_app import create_web_app

from conftest import TEST_TOKEN_ENCRYPTION_KEY, make_takeout_json, save_image, write_zip


def test_backup_config_defaults_and_validation() -> None:
    cfg = load_app_config({"TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY})
    assert cfg.backup_dir == Path("/backups")
    assert cfg.backup_cron == "0 2 * * *"
    assert cfg.backup_retention_count == 7

    custom = load_app_config(
        {
            "TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY,
            "BACKUP_DIR": "/mnt/nas/photounbox-backups",
            "BACKUP_CRON": "30 3 * * *",
            "BACKUP_RETENTION_COUNT": "14",
        }
    )
    assert custom.backup_dir == Path("/mnt/nas/photounbox-backups")
    assert custom.backup_cron == "30 3 * * *"
    assert custom.backup_retention_count == 14

    disabled = load_app_config(
        {
            "TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY,
            "BACKUP_CRON": "",
            "BACKUP_RETENTION_COUNT": "0",
        }
    )
    assert disabled.backup_cron == ""
    assert disabled.backup_retention_count == 0

    with pytest.raises(ConfigError, match="must be >= 0"):
        load_app_config(
            {
                "TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY,
                "BACKUP_RETENTION_COUNT": "-1",
            }
        )


def test_hot_sqlite_backup_in_wal_mode_and_retention_pruning(app_config: AppConfig) -> None:
    """SQLite hot backups must be valid while WAL mode is open and enforce retention count."""
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref_1",
        )
        run_id = db.start_sync_run(trigger="manual", dry_run=False, account_filter=None, local_only=True)
        db.finish_sync_run(run_id, status="completed", summary={"new_imported": 3})

        # Keep WAL connection open while creating 10 timestamped backups with retention=7
        base_time = datetime(2026, 6, 1, 2, 0, 0, tzinfo=timezone.utc)
        created_names: list[str] = []
        for idx in range(10):
            ts = base_time + timedelta(days=idx)
            res = create_db_backup(
                app_config.db_path,
                app_config.backup_dir,
                retention_count=7,
                now=ts,
            )
            # Set explicit mtime so ordering matches backup timestamp deterministically
            epoch = ts.timestamp()
            res.backup.path.touch()
            import os

            os.utime(res.backup.path, (epoch, epoch))
            created_names.append(res.backup.filename)

        # One more backup triggers pruning against the explicit mtimes
        latest_ts = base_time + timedelta(days=10)
        final_res = create_db_backup(
            app_config.db_path,
            app_config.backup_dir,
            retention_count=7,
            now=latest_ts,
        )
        created_names.append(final_res.backup.filename)

    remaining = list_db_backups(app_config.backup_dir)
    assert len(remaining) == 7
    assert remaining[0].filename == created_names[-1]

    # Verify the newest backup is a self-contained, valid SQLite DB with encrypted tokens and no access_token
    conn = sqlite3.connect(str(remaining[0].path))
    try:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()
        assert integrity == ("ok",)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(accounts);").fetchall()}
        assert "access_token" not in cols
        assert "token_expiry" not in cols
        raw_refresh = conn.execute("SELECT refresh_token FROM accounts WHERE name = 'alice';").fetchone()[0]
        assert raw_refresh.startswith("enc:aes256gcm:v1:")
        assert "ref_1" not in raw_refresh
        acc_count = conn.execute("SELECT COUNT(*) FROM accounts;").fetchone()[0]
        run_count = conn.execute("SELECT COUNT(*) FROM sync_runs;").fetchone()[0]
        assert acc_count == 1
        assert run_count == 1
    finally:
        conn.close()


def test_backup_retention_zero_keeps_all(app_config: AppConfig) -> None:
    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path):
        pass
    base_time = datetime(2026, 7, 1, 2, 0, 0, tzinfo=timezone.utc)
    for idx in range(4):
        res = create_db_backup(
            app_config.db_path,
            app_config.backup_dir,
            retention_count=0,
            now=base_time + timedelta(hours=idx),
        )
        assert res.pruned_count == 0
    assert len(list_db_backups(app_config.backup_dir)) == 4


def test_backup_web_api_endpoints_and_security(app_config: AppConfig) -> None:
    coordinator = SyncCoordinator(app_config)
    coordinator.next_scheduled_backup = "2026-12-29T02:00:00-05:00"
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    # Initial listing is empty
    resp = client.get("/api/backups")
    assert resp.status_code == 200
    body = resp.json()
    assert body["backup_dir"] == str(app_config.backup_dir)
    assert body["backup_cron"] == "0 2 * * *"
    assert body["retention_count"] == 7
    assert body["next_scheduled_backup"] == "2026-12-29T02:00:00-05:00"
    assert body["backups"] == []

    # Trigger a manual backup via POST /api/backup/db
    create_resp = client.post("/api/backup/db")
    assert create_resp.status_code == 200
    created = create_resp.json()
    filename = created["backup"]["filename"]
    assert filename.startswith("photounbox-sync-") and filename.endswith(".db")
    assert created["backup"]["size_bytes"] > 0
    assert len(created["backups"]) == 1

    # Download stored backup file
    stored_resp = client.get(f"/api/backups/{filename}")
    assert stored_resp.status_code == 200
    assert stored_resp.content.startswith(b"SQLite format 3\x00")

    # Download fresh live hot snapshot via GET /api/backup/db
    live_resp = client.get("/api/backup/db")
    assert live_resp.status_code == 200
    assert live_resp.content.startswith(b"SQLite format 3\x00")
    assert "photounbox-sync-" in live_resp.headers.get("content-disposition", "")

    # Reject invalid / traversal filenames
    bad_resp = client.get("/api/backups/not-a-backup.txt")
    assert bad_resp.status_code == 400
    missing_resp = client.get("/api/backups/photounbox-sync-19990101-000000.db")
    assert missing_resp.status_code == 404

    # DELETE /api/backups/{filename} rejects invalid names, symlinks, and missing files
    assert client.delete("/api/backups/not-a-backup.txt").status_code == 400
    assert client.delete("/api/backups/photounbox-sync-..bad.db").status_code == 400
    assert client.delete("/api/backups/photounbox-sync-19990101-000000.db").status_code == 404

    outside_target = app_config.data_dir / "outside.db"
    outside_target.write_bytes(b"keep-me")
    symlink_backup = app_config.backup_dir / "photounbox-sync-20990101-000000.db"
    symlink_backup.symlink_to(outside_target)
    assert client.delete(f"/api/backups/{symlink_backup.name}").status_code == 400
    assert outside_target.exists()
    symlink_backup.unlink()

    # Valid DELETE removes the persisted backup file from BACKUP_DIR and updates the listing
    backup_file_path = app_config.backup_dir / filename
    assert backup_file_path.is_file()
    del_resp = client.delete(f"/api/backups/{filename}")
    assert del_resp.status_code == 200
    del_body = del_resp.json()
    assert del_body["deleted"] == filename
    assert del_body["backups"] == []
    assert not backup_file_path.exists()
    assert client.get(f"/api/backups/{filename}").status_code == 404


def test_disaster_recovery_option_b_restores_missing_and_preserves_decisions(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Full Option B disaster recovery test:

    1. Import active photos, an edited/original pair (original superseded), two visual-dupe pairs
       (one quarantined, one purged), and a trashed photo.
    2. Take an online SQLite backup via create_db_backup().
    3. Wipe /photos, /dupes_review, and /data/sync.db completely, then restore only the backup DB.
    4. Dry-run reports restored_missing without writing any files.
    5. Real sync against a fresh Takeout archive automatically restores missing active &
       quarantined files to their original paths while keeping purged, superseded, and trashed
       records skipped and creating zero duplicate DB rows.
    6. A subsequent sync when files exist on disk restores 0 files.
    """
    ts_keep = int(datetime(2024, 5, 10, 14, 0, 0, tzinfo=timezone.utc).timestamp())
    ts_edit = int(datetime(2024, 5, 11, 14, 0, 0, tzinfo=timezone.utc).timestamp())
    ts_dup1 = int(datetime(2024, 5, 12, 14, 0, 0, tzinfo=timezone.utc).timestamp())
    ts_dup2 = int(datetime(2024, 5, 13, 14, 0, 0, tzinfo=timezone.utc).timestamp())
    ts_trash = int(datetime(2024, 5, 14, 14, 0, 0, tzinfo=timezone.utc).timestamp())

    img_keep = save_image(tmp_path / "keep.jpg", width=640, height=480, seed=11).read_bytes()
    img_orig = save_image(tmp_path / "orig.jpg", width=640, height=480, seed=22).read_bytes()
    img_edited = save_image(tmp_path / "edited.jpg", width=640, height=480, seed=23).read_bytes()

    # Visual dupe pair 1: keep high-res active, keep low-res quarantined
    img_dup1_hi = save_image(tmp_path / "dup1_hi.jpg", width=800, height=600, seed=33).read_bytes()
    img_dup1_lo = save_image(tmp_path / "dup1_lo.jpg", width=400, height=300, seed=33).read_bytes()

    # Visual dupe pair 2: keep high-res active, purge low-res permanently
    img_dup2_hi = save_image(tmp_path / "dup2_hi.jpg", width=800, height=600, seed=44).read_bytes()
    img_dup2_lo = save_image(tmp_path / "dup2_lo.jpg", width=400, height=300, seed=44).read_bytes()

    img_trash = save_image(tmp_path / "trash.jpg", width=640, height=480, seed=55).read_bytes()

    archive_entries = {
        "Takeout/Google Photos/Photos from 2024/IMG_KEEP.jpg": img_keep,
        "Takeout/Google Photos/Photos from 2024/IMG_KEEP.jpg.supplemental-metadata.json": make_takeout_json(
            title="IMG_KEEP.jpg",
            taken_ts=ts_keep,
            geo=(40.7128, -74.0060, 12.0),
            description="Vacation keep",
        ),
        "Takeout/Google Photos/Photos from 2024/IMG_EDIT.jpg": img_orig,
        "Takeout/Google Photos/Photos from 2024/IMG_EDIT.jpg.supplemental-metadata.json": make_takeout_json(
            title="IMG_EDIT.jpg",
            taken_ts=ts_edit,
        ),
        "Takeout/Google Photos/Photos from 2024/IMG_EDIT-edited.jpg": img_edited,
        "Takeout/Google Photos/Photos from 2024/IMG_EDIT-edited.jpg.supplemental-metadata.json": make_takeout_json(
            title="IMG_EDIT-edited.jpg",
            taken_ts=ts_edit,
        ),
        "Takeout/Google Photos/Photos from 2024/IMG_DUP1_HI.jpg": img_dup1_hi,
        "Takeout/Google Photos/Photos from 2024/IMG_DUP1_HI.jpg.supplemental-metadata.json": make_takeout_json(
            title="IMG_DUP1_HI.jpg",
            taken_ts=ts_dup1,
        ),
        "Takeout/Google Photos/Photos from 2024/IMG_DUP1_LO.jpg": img_dup1_lo,
        "Takeout/Google Photos/Photos from 2024/IMG_DUP1_LO.jpg.supplemental-metadata.json": make_takeout_json(
            title="IMG_DUP1_LO.jpg",
            taken_ts=ts_dup1 + 60,
        ),
        "Takeout/Google Photos/Photos from 2024/IMG_DUP2_HI.jpg": img_dup2_hi,
        "Takeout/Google Photos/Photos from 2024/IMG_DUP2_HI.jpg.supplemental-metadata.json": make_takeout_json(
            title="IMG_DUP2_HI.jpg",
            taken_ts=ts_dup2,
        ),
        "Takeout/Google Photos/Photos from 2024/IMG_DUP2_LO.jpg": img_dup2_lo,
        "Takeout/Google Photos/Photos from 2024/IMG_DUP2_LO.jpg.supplemental-metadata.json": make_takeout_json(
            title="IMG_DUP2_LO.jpg",
            taken_ts=ts_dup2 + 60,
        ),
        "Takeout/Google Photos/Trash/IMG_TRASH.jpg": img_trash,
        "Takeout/Google Photos/Trash/IMG_TRASH.jpg.supplemental-metadata.json": make_takeout_json(
            title="IMG_TRASH.jpg",
            taken_ts=ts_trash,
        ),
    }

    # Step 1: Initial sync
    write_zip(
        app_config.staging_dir / "alice" / "takeout-20260501T080000Z-001.zip",
        archive_entries,
    )
    initial_summary = SyncPipeline(app_config).run(local_only=True)
    assert initial_summary.total_errors == 0

    # Mark IMG_DUP2_LO as purged (simulating user purging it in Review Dupes UI)
    with DedupeDB(app_config.db_path) as db:
        rows = db._conn.execute(
            "SELECT id, original_filename, status, dest_path FROM media_files"
        ).fetchall()
        by_name = {r["original_filename"]: dict(r) for r in rows}
        assert by_name["IMG_KEEP.jpg"]["status"] == "active"
        assert by_name["IMG_EDIT-edited.jpg"]["status"] == "active"
        assert by_name["IMG_EDIT.jpg"]["status"] == "superseded"
        assert by_name["IMG_DUP1_HI.jpg"]["status"] == "active"
        assert by_name["IMG_DUP1_LO.jpg"]["status"] == "quarantined"
        assert by_name["IMG_DUP2_HI.jpg"]["status"] == "active"
        assert by_name["IMG_DUP2_LO.jpg"]["status"] == "quarantined"

        dup2_lo_id = by_name["IMG_DUP2_LO.jpg"]["id"]
        Path(by_name["IMG_DUP2_LO.jpg"]["dest_path"]).unlink(missing_ok=True)
        db.mark_purged(dup2_lo_id)

        expected_active_paths = {
            name: Path(by_name[name]["dest_path"])
            for name in ("IMG_KEEP.jpg", "IMG_EDIT-edited.jpg", "IMG_DUP1_HI.jpg", "IMG_DUP2_HI.jpg")
        }
        expected_quarantine_path = Path(by_name["IMG_DUP1_LO.jpg"]["dest_path"])
        initial_row_count = db._conn.execute("SELECT COUNT(*) FROM media_files").fetchone()[0]

    # Step 2: Take online SQLite backup
    backup_res = create_db_backup(app_config.db_path, app_config.backup_dir, retention_count=7)
    assert backup_res.backup.path.is_file()

    # Step 3: Simulate catastrophic loss of /photos, /dupes_review, and /data/sync.db
    shutil.rmtree(app_config.photos_dir)
    shutil.rmtree(app_config.dupes_review_dir)
    for p in app_config.data_dir.glob("sync.db*"):
        p.unlink()
    shutil.copy2(backup_res.backup.path, app_config.db_path)

    # Step 4: Dry-run against fresh Takeout archive must NOT recreate files on disk
    dry_zip = write_zip(
        app_config.staging_dir / "alice" / "takeout-20260601T080000Z-001.zip",
        archive_entries,
    )
    dry_cfg = AppConfig(
        data_dir=app_config.data_dir,
        staging_dir=app_config.staging_dir,
        photos_dir=app_config.photos_dir,
        dupes_review_dir=app_config.dupes_review_dir,
        backup_dir=app_config.backup_dir,
        dry_run=True,
        enable_phash_dedupe=True,
        phash_threshold=4,
        phash_window_hours=24,
        drive_settle_seconds=0,
        tz="America/New_York",
    )
    dry_summary = SyncPipeline(dry_cfg).run(local_only=True)
    assert dry_summary.total_errors == 0
    assert dry_summary.accounts["alice"].restored_missing == 5
    assert dry_summary.accounts["alice"].new_imported == 0
    assert not app_config.photos_dir.exists()
    assert not app_config.dupes_review_dir.exists()
    assert dry_zip.exists()

    # Step 5: Real sync restores the 4 active + 1 quarantined files and skips purged/superseded/trashed
    restore_summary = SyncPipeline(app_config).run(local_only=True)
    acc = restore_summary.accounts["alice"]
    assert acc.errors == 0
    assert acc.new_imported == 0
    assert acc.restored_missing == 5
    assert acc.trashed_skipped == 1

    # Verify exact expected files exist on disk
    for name, expected_path in expected_active_paths.items():
        assert expected_path.is_file(), f"Expected active photo {name} to be restored at {expected_path}"
    assert expected_quarantine_path.is_file(), "Expected quarantined photo to be restored"

    all_photos_on_disk = sorted(p.name for p in app_config.photos_dir.rglob("*.jpg"))
    all_dupes_on_disk = sorted(p.name for p in app_config.dupes_review_dir.rglob("*.jpg"))
    assert len(all_photos_on_disk) == 4
    assert len(all_dupes_on_disk) == 1
    assert not any("IMG_DUP2_LO" in n for n in all_photos_on_disk + all_dupes_on_disk)
    assert not any("IMG_TRASH" in n for n in all_photos_on_disk + all_dupes_on_disk)
    assert not any(n.endswith("_IMG_EDIT.jpg") for n in all_photos_on_disk)

    # Verify no duplicate rows were created in sync.db
    with DedupeDB(app_config.db_path) as db:
        post_row_count = db._conn.execute("SELECT COUNT(*) FROM media_files").fetchone()[0]
        assert post_row_count == initial_row_count

    # Step 6: Running sync again when files exist on disk restores 0 files
    write_zip(
        app_config.staging_dir / "alice" / "takeout-20260701T080000Z-001.zip",
        archive_entries,
    )
    second_summary = SyncPipeline(app_config).run(local_only=True)
    assert second_summary.total_errors == 0
    assert second_summary.accounts["alice"].restored_missing == 0
    assert second_summary.accounts["alice"].new_imported == 0


def test_backup_integrity_check_catches_corruption_and_triggers_alert(
    app_config: AppConfig, tmp_path: Path, monkeypatch
) -> None:
    """create_hot_sqlite_copy fails cleanly on integrity failure and coordinator fires notify_backup_failed."""
    from photounbox import backup_db as backup_mod
    from photounbox.backup_db import BackupIntegrityError, verify_sqlite_integrity

    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key):
        pass

    # Non-SQLite file and schema-less SQLite DB both fail verification
    bad_file = tmp_path / "garbage.db"
    bad_file.write_bytes(b"not a sqlite database")
    with pytest.raises(BackupIntegrityError, match="not a valid SQLite 3 database"):
        verify_sqlite_integrity(bad_file)

    empty_sqlite = tmp_path / "other.db"
    conn = sqlite3.connect(str(empty_sqlite))
    conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY);")
    conn.commit()
    conn.close()
    verify_sqlite_integrity(empty_sqlite, require_photounbox_schema=False)
    with pytest.raises(BackupIntegrityError, match="missing required PhotoUnbox table"):
        verify_sqlite_integrity(empty_sqlite, require_photounbox_schema=True)

    # Simulate failed PRAGMA integrity_check during backup creation -> cleans temp file & notifies
    monkeypatch.setattr(
        backup_mod,
        "verify_sqlite_integrity",
        lambda _path, **_kw: (_ for _ in ()).throw(BackupIntegrityError("database disk image is malformed")),
    )
    alerts: list[str] = []
    coordinator = SyncCoordinator(app_config)
    monkeypatch.setattr(
        coordinator.notifier,
        "notify_backup_failed",
        lambda *, error_message, backup_dir: alerts.append(f"{backup_dir}:{error_message}"),
    )

    with pytest.raises(BackupIntegrityError, match="malformed"):
        coordinator.run_db_backup(notify_on_failure=True)

    assert alerts and "malformed" in alerts[0]
    assert list_db_backups(app_config.backup_dir) == []
    assert not list(app_config.backup_dir.glob(".photounbox-backup-*.tmp"))


def test_restore_db_cli_verifies_cleans_sidecars_and_saves_safety_copy(
    app_config: AppConfig, tmp_path: Path, monkeypatch
) -> None:
    """photounbox restore-db supports --dry-run, --latest, bare filename, safety backup, and WAL/SHM cleanup."""
    import os
    from photounbox.cli import main as cli_main

    app_config.data_dir.mkdir(parents=True, exist_ok=True)
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="ref_original",
        )

    backup_res = create_db_backup(app_config.db_path, app_config.backup_dir, retention_count=7)

    # Mutate live DB after backup (add a second account) and create stale WAL/SHM sidecars
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        db.upsert_account(
            name="bob",
            email="bob@example.com",
            drive_folder="Takeout",
            refresh_token="ref_new",
        )
    wal_path = Path(f"{app_config.db_path}-wal")
    shm_path = Path(f"{app_config.db_path}-shm")
    wal_path.write_bytes(b"stale-wal-bytes")
    shm_path.write_bytes(b"stale-shm-bytes")

    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", app_config.token_encryption_key)
    monkeypatch.setenv("DATA_DIR", str(app_config.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(app_config.backup_dir))
    monkeypatch.setenv("STAGING_DIR", str(app_config.staging_dir))
    monkeypatch.setenv("PHOTOS_DIR", str(app_config.photos_dir))
    monkeypatch.setenv("DUPES_REVIEW_DIR", str(app_config.dupes_review_dir))

    # 1. Dry-run verifies without modifying DB or deleting sidecars
    rc_dry = cli_main(["restore-db", "--latest", "--dry-run"])
    assert rc_dry == 0
    assert wal_path.exists() and shm_path.exists()
    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as db:
        assert sorted(a.name for a in db.list_accounts()) == ["alice", "bob"]

    # Re-create sidecars (closing WAL connection above may have checkpointed/removed them)
    wal_path.write_bytes(b"stale-wal-bytes")
    shm_path.write_bytes(b"stale-shm-bytes")

    # 2. Corrupt backup is rejected with exit code 1 and leaves live DB untouched
    corrupt_path = tmp_path / "corrupt.db"
    corrupt_path.write_bytes(b"not sqlite")
    assert cli_main(["restore-db", str(corrupt_path)]) == 1
    assert wal_path.exists()

    # 3. Missing args / conflicting args return exit code 2
    assert cli_main(["restore-db"]) == 2
    assert cli_main(["restore-db", backup_res.backup.filename, "--latest"]) == 2

    # 4. Live restore using bare backup filename cleans WAL/SHM, saves safety backup, and restores alice-only state
    rc_live = cli_main(["restore-db", backup_res.backup.filename])
    assert rc_live == 0
    assert not wal_path.exists()
    assert not shm_path.exists()
    assert (os.stat(app_config.db_path).st_mode & 0o777) == 0o600

    safety_files = list(app_config.backup_dir.glob("pre-restore-sync-*.db"))
    assert len(safety_files) == 1
    with DedupeDB(safety_files[0], token_encryption_key=app_config.token_encryption_key) as safety_db:
        assert sorted(a.name for a in safety_db.list_accounts()) == ["alice", "bob"]

    with DedupeDB(app_config.db_path, token_encryption_key=app_config.token_encryption_key) as restored_db:
        assert sorted(a.name for a in restored_db.list_accounts()) == ["alice"]
