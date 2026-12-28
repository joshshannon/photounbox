"""Tests for Photo Library Browser APIs, ffmpeg video thumbnails, timeline scrubbing, and permanent Live Photo purge."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import shutil
import subprocess

from fastapi.testclient import TestClient
import pytest

from photounbox.backup_db import create_db_backup
from photounbox.config import AppConfig
from photounbox.coordinator import SyncCoordinator
from photounbox.dedupe_db import DedupeDB, MediaRecord
from photounbox.pipeline import SyncPipeline
from photounbox.web_app import create_web_app

from conftest import make_minimal_video, make_takeout_json, save_image, write_zip


def _create_real_mp4(path: Path) -> bool:
    """Generate a real decodable H.264 video with ffmpeg if installed; returns True on success."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=320x240:rate=24:duration=1.0",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(path),
            ],
            capture_output=True,
            timeout=20,
            check=False,
        )
        return proc.returncode == 0 and path.is_file() and path.stat().st_size > 0
    except FileNotFoundError:
        return False


def test_library_timeline_filters_video_thumbs_and_live_photo_purge(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """Verify timeline buckets, offset pagination, ffmpeg video thumbnails, Range streaming, and paired Live Photo purge."""
    coordinator = SyncCoordinator(app_config)
    app = create_web_app(app_config, coordinator)
    client = TestClient(app)

    dt_2025_08 = datetime(2025, 8, 10, 15, 0, 0, tzinfo=timezone.utc)
    dt_2025_07 = datetime(2025, 7, 14, 19, 0, 0, tzinfo=timezone.utc)
    dt_2024_06 = datetime(2024, 6, 5, 12, 0, 0, tzinfo=timezone.utc)

    p1 = app_config.photos_dir / "2025" / "08" / "2025-08-10_11-00-00_IMG_AUG.jpg"
    p1_bytes = save_image(p1, width=640, height=480, seed=101).read_bytes()

    p_live_img = app_config.photos_dir / "2025" / "07" / "2025-07-14_15-00-00_IMG_LIVE.HEIC"
    p_live_img_bytes = save_image(p_live_img, width=640, height=480, seed=102).read_bytes()

    p_live_vid = app_config.photos_dir / "2025" / "07" / "2025-07-14_15-00-00_IMG_LIVE.MOV"
    has_ffmpeg = _create_real_mp4(p_live_vid)
    if not has_ffmpeg:
        make_minimal_video(p_live_vid, unique_tag=b"live_mov")
    p_live_vid_bytes = p_live_vid.read_bytes()

    p_vid = app_config.photos_dir / "2024" / "06" / "2024-06-05_08-00-00_VID_VACATION.mp4"
    if not _create_real_mp4(p_vid):
        make_minimal_video(p_vid, unique_tag=b"vac_mp4")
    p_vid_bytes = p_vid.read_bytes()

    with DedupeDB(app_config.db_path) as db:
        id_aug = db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(p1_bytes).hexdigest(),
                final_sha256=hashlib.sha256(p1_bytes).hexdigest(),
                phash=None,
                width=640,
                height=480,
                file_size=len(p1_bytes),
                is_edited=False,
                has_gps=True,
                has_description=False,
                original_filename="IMG_AUG.jpg",
                dest_path=str(p1),
                capture_date=dt_2025_08.isoformat(),
                capture_epoch=int(dt_2025_08.timestamp()),
                source_account="alice",
                export_batch_id="batch_1",
                processed_at=dt_2025_08.isoformat(),
                status="active",
            )
        )
        id_live_img = db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(p_live_img_bytes).hexdigest(),
                final_sha256=hashlib.sha256(p_live_img_bytes).hexdigest(),
                phash=None,
                width=640,
                height=480,
                file_size=len(p_live_img_bytes),
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="IMG_LIVE.HEIC",
                dest_path=str(p_live_img),
                capture_date=dt_2025_07.isoformat(),
                capture_epoch=int(dt_2025_07.timestamp()),
                source_account="alice",
                export_batch_id="batch_1",
                processed_at=dt_2025_07.isoformat(),
                status="active",
            )
        )
        id_live_vid = db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(p_live_vid_bytes).hexdigest(),
                final_sha256=hashlib.sha256(p_live_vid_bytes).hexdigest(),
                phash=None,
                width=320,
                height=240,
                file_size=len(p_live_vid_bytes),
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="IMG_LIVE.MOV",
                dest_path=str(p_live_vid),
                capture_date=dt_2025_07.isoformat(),
                capture_epoch=int(dt_2025_07.timestamp()),
                source_account="alice",
                export_batch_id="batch_1",
                processed_at=dt_2025_07.isoformat(),
                status="active",
            )
        )
        id_vid = db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(p_vid_bytes).hexdigest(),
                final_sha256=hashlib.sha256(p_vid_bytes).hexdigest(),
                phash=None,
                width=320,
                height=240,
                file_size=len(p_vid_bytes),
                is_edited=False,
                has_gps=False,
                has_description=False,
                original_filename="VID_VACATION.mp4",
                dest_path=str(p_vid),
                capture_date=dt_2024_06.isoformat(),
                capture_epoch=int(dt_2024_06.timestamp()),
                source_account="bob",
                export_batch_id="batch_2",
                processed_at=dt_2024_06.isoformat(),
                status="active",
            )
        )

    # 1. Timeline buckets & offsets
    tl = client.get("/api/library/timeline").json()
    assert tl["total"] == 4
    assert [b["key"] for b in tl["buckets"]] == ["2025-08", "2025-07", "2024-06"]
    assert [b["offset"] for b in tl["buckets"]] == [0, 1, 3]
    assert [y["year"] for y in tl["years"]] == [2025, 2024]

    # Jump to 2024-06 offset directly
    jumped = client.get("/api/library/media", params={"offset": 3, "limit": 10}).json()
    assert len(jumped["items"]) == 1
    assert jumped["items"][0]["id"] == id_vid
    assert jumped["items"][0]["media_type"] == "video"

    # Media type & account filters
    only_videos = client.get("/api/library/media", params={"media_type": "video"}).json()
    assert only_videos["total"] == 2
    only_bob = client.get("/api/library/media", params={"account": "bob"}).json()
    assert only_bob["total"] == 1
    assert only_bob["items"][0]["id"] == id_vid

    # Live Photo still reports its paired companion video metadata
    all_items = client.get("/api/library/media").json()["items"]
    live_item = next(i for i in all_items if i["id"] == id_live_img)
    assert live_item["live_video_id"] == id_live_vid
    assert live_item["live_video_url"] == f"/api/media/file/{id_live_vid}"

    # 2. Video thumbnail via ffmpeg + Range streaming via /api/media/file/{id}
    if has_ffmpeg:
        thumb_resp = client.get(f"/api/media/thumb/{id_vid}?size=320")
        assert thumb_resp.status_code == 200
        assert thumb_resp.content.startswith(b"\xff\xd8")

    file_resp = client.get(f"/api/media/file/{id_vid}", headers={"Range": "bytes=0-15"})
    assert file_resp.status_code in (200, 206)
    assert len(file_resp.content) > 0

    # 3. Purging the Live Photo still MUST automatically purge its companion .MOV too
    purge_resp = client.post(
        "/api/library/purge",
        json={"ids": [id_live_img], "include_live_videos": True},
    )
    assert purge_resp.status_code == 200
    purge_data = purge_resp.json()
    assert purge_data["purged_count"] == 2
    assert set(purge_data["purged_ids"]) == {id_live_img, id_live_vid}
    assert purge_data["purged_live_video_ids"] == [id_live_vid]
    assert purge_data["purged_live_videos_count"] == 1
    assert not p_live_img.exists()
    assert not p_live_vid.exists()
    assert p1.exists()
    assert p_vid.exists()

    with DedupeDB(app_config.db_path) as db:
        assert db.get_by_id(id_live_img).status == "purged"
        assert db.get_by_id(id_live_vid).status == "purged"
        assert db.get_by_id(id_aug).status == "active"


def test_purged_library_photo_and_live_video_never_return_on_sync_or_restore(
    app_config: AppConfig, tmp_path: Path
) -> None:
    """End-to-end guarantee: a photo + paired Live video purged from Photo Browser stay skipped
    forever across subsequent Takeout syncs and Option B SQLite disaster-recovery restores."""
    ts1 = int(datetime(2024, 9, 1, 14, 0, 0, tzinfo=timezone.utc).timestamp())
    ts2 = int(datetime(2024, 9, 2, 14, 0, 0, tzinfo=timezone.utc).timestamp())

    img_keep = save_image(tmp_path / "keep.jpg", width=640, height=480, seed=201).read_bytes()
    img_live = save_image(tmp_path / "live.heic", width=640, height=480, seed=202).read_bytes()
    vid_live_src = tmp_path / "live.mov"
    make_minimal_video(vid_live_src, unique_tag=b"live_pair_purge_test")
    vid_live = vid_live_src.read_bytes()

    archive_entries = {
        "Takeout/Google Photos/Photos from 2024/IMG_KEEP.jpg": img_keep,
        "Takeout/Google Photos/Photos from 2024/IMG_KEEP.jpg.supplemental-metadata.json": make_takeout_json(
            title="IMG_KEEP.jpg", taken_ts=ts1
        ),
        "Takeout/Google Photos/Photos from 2024/IMG_LIVE.HEIC": img_live,
        "Takeout/Google Photos/Photos from 2024/IMG_LIVE.HEIC.supplemental-metadata.json": make_takeout_json(
            title="IMG_LIVE.HEIC", taken_ts=ts2
        ),
        "Takeout/Google Photos/Photos from 2024/IMG_LIVE.MOV": vid_live,
    }

    # Step 1: Initial sync imports all 3 active files
    write_zip(app_config.staging_dir / "alice" / "takeout-20260901T080000Z-001.zip", archive_entries)
    s1 = SyncPipeline(app_config).run(local_only=True)
    assert s1.total_errors == 0
    assert s1.accounts["alice"].new_imported == 3

    # Step 2: Purge IMG_LIVE.HEIC via /api/library/purge -> deletes both HEIC and paired MOV
    coordinator = SyncCoordinator(app_config)
    client = TestClient(create_web_app(app_config, coordinator))
    media_items = client.get("/api/library/media").json()["items"]
    live_still = next(i for i in media_items if i["original_filename"] == "IMG_LIVE.HEIC")
    assert live_still["live_video_id"] is not None

    purge_res = client.post("/api/library/purge", json={"ids": [live_still["id"]]})
    assert purge_res.status_code == 200
    assert purge_res.json()["purged_count"] == 2
    assert purge_res.json()["purged_live_videos_count"] == 1

    # Step 3: Back up DB, wipe /photos + /data/sync.db, restore DB backup, re-run sync
    backup = create_db_backup(app_config.db_path, app_config.backup_dir)
    shutil.rmtree(app_config.photos_dir)
    for p in app_config.data_dir.glob("sync.db*"):
        p.unlink()
    shutil.copy2(backup.backup.path, app_config.db_path)

    write_zip(app_config.staging_dir / "alice" / "takeout-20261001T080000Z-001.zip", archive_entries)
    s2 = SyncPipeline(app_config).run(local_only=True)
    assert s2.total_errors == 0
    assert s2.accounts["alice"].new_imported == 0
    assert s2.accounts["alice"].restored_missing == 1

    # Only IMG_KEEP.jpg is restored; IMG_LIVE.HEIC and IMG_LIVE.MOV remain permanently gone!
    restored_files = [p.name for p in app_config.photos_dir.rglob("*") if p.is_file()]
    assert len(restored_files) == 1
    assert restored_files[0].endswith("_IMG_KEEP.jpg")
