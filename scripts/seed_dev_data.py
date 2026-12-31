"""Populate local .dev-data/ with realistic demo accounts, runs, and /dupes_review/ image pairs."""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import math
import os
from pathlib import Path
import shutil
import subprocess

from PIL import Image, ImageDraw
import pillow_heif

from photounbox.dedupe_db import DedupeDB, MediaRecord

pillow_heif.register_heif_opener()


def _draw_landscape_scene(width: int, height: int, *, variant: str) -> Image.Image:
    """Render an attractive synthetic landscape photo (for visual Dupes Review & Library screenshots)."""
    img = Image.new("RGB", (width, height))
    px = img.load()

    if variant == "sunset":
        for y in range(height):
            t = y / max(1, height - 1)
            if t < 0.58:
                u = t / 0.58
                r = int(28 + 220 * u)
                g = int(42 + 100 * u)
                b = int(110 + 40 * (1 - u))
            else:
                u = (t - 0.58) / 0.42
                r = int(20 + 60 * (1 - u))
                g = int(38 + 45 * (1 - u))
                b = int(85 + 35 * (1 - u))
            for x in range(width):
                wave = int(8 * math.sin(x * 0.02 + y * 0.03))
                px[x, y] = (
                    max(0, min(255, r + wave)),
                    max(0, min(255, g + wave // 2)),
                    max(0, min(255, b)),
                )
        draw = ImageDraw.Draw(img)
        sun_r = min(width, height) // 7
        sx, sy = int(width * 0.65), int(height * 0.44)
        draw.ellipse([sx - sun_r, sy - sun_r, sx + sun_r, sy + sun_r], fill=(255, 220, 120))
        draw.polygon(
            [
                (0, int(height * 0.6)),
                (int(width * 0.28), int(height * 0.36)),
                (int(width * 0.55), int(height * 0.6)),
            ],
            fill=(40, 32, 62),
        )
        draw.polygon(
            [
                (int(width * 0.38), int(height * 0.6)),
                (int(width * 0.72), int(height * 0.42)),
                (width, int(height * 0.6)),
            ],
            fill=(58, 42, 74),
        )
    elif variant == "aurora":
        for y in range(height):
            t = y / max(1, height - 1)
            for x in range(width):
                u = x / max(1, width - 1)
                band = math.sin(u * 6.0 + t * 2.5) * 0.5 + 0.5
                r = int(16 + 40 * band * (1 - t))
                g = int(30 + 185 * band * (1 - t * 0.7))
                b = int(60 + 140 * (1 - t * 0.5))
                px[x, y] = (min(255, r), min(255, g), min(255, b))
        draw = ImageDraw.Draw(img)
        draw.polygon(
            [(0, height), (0, int(height * 0.72)), (int(width * 0.35), int(height * 0.54)), (int(width * 0.7), int(height * 0.7)), (width, int(height * 0.58)), (width, height)],
            fill=(15, 24, 34),
        )
    elif variant == "desert":
        for y in range(height):
            t = y / max(1, height - 1)
            if t < 0.52:
                u = t / 0.52
                r = int(95 + 140 * u)
                g = int(145 + 65 * u)
                b = int(215 - 60 * u)
            else:
                u = (t - 0.52) / 0.48
                r = int(218 - 35 * u)
                g = int(154 - 45 * u)
                b = int(92 - 28 * u)
            for x in range(width):
                px[x, y] = (r, g, b)
        draw = ImageDraw.Draw(img)
        draw.ellipse([int(width * 0.18), int(height * 0.14), int(width * 0.30), int(height * 0.26)], fill=(255, 244, 196))
        draw.polygon(
            [(0, int(height * 0.62)), (int(width * 0.45), int(height * 0.48)), (width, int(height * 0.65)), (width, height), (0, height)],
            fill=(196, 128, 72),
        )
    elif variant == "forest":
        for y in range(height):
            t = y / max(1, height - 1)
            r = int(42 + 65 * (1 - t))
            g = int(92 + 95 * (1 - t * 0.6))
            b = int(58 + 85 * (1 - t))
            for x in range(width):
                px[x, y] = (r, g, b)
        draw = ImageDraw.Draw(img)
        for idx in range(6):
            tx = int(width * (0.08 + idx * 0.17))
            top_y = int(height * (0.28 + (idx % 3) * 0.08))
            draw.polygon([(tx, top_y), (tx - width // 11, height), (tx + width // 11, height)], fill=(22, 54, 36))
    else:
        # Coastal alpine daytime scene
        for y in range(height):
            t = y / max(1, height - 1)
            if t < 0.55:
                u = t / 0.55
                r = int(70 + 115 * u)
                g = int(145 + 85 * u)
                b = int(235 + 15 * u)
            else:
                u = (t - 0.55) / 0.45
                r = int(24 + 35 * (1 - u))
                g = int(118 + 60 * (1 - u))
                b = int(155 + 45 * (1 - u))
            for x in range(width):
                px[x, y] = (r, g, b)
        draw = ImageDraw.Draw(img)
        draw.polygon(
            [
                (0, int(height * 0.58)),
                (int(width * 0.22), int(height * 0.25)),
                (int(width * 0.48), int(height * 0.58)),
            ],
            fill=(78, 102, 128),
        )
        draw.polygon(
            [
                (int(width * 0.16), int(height * 0.34)),
                (int(width * 0.22), int(height * 0.25)),
                (int(width * 0.29), int(height * 0.34)),
            ],
            fill=(242, 246, 252),
        )
        draw.polygon(
            [
                (int(width * 0.4), int(height * 0.58)),
                (int(width * 0.76), int(height * 0.3)),
                (width, int(height * 0.58)),
            ],
            fill=(62, 90, 114),
        )
        # Sailboat silhouette
        bx, by = int(width * 0.64), int(height * 0.74)
        s = max(12, min(width, height) // 12)
        draw.polygon([(bx, by - s * 2), (bx, by), (bx + s, by)], fill=(250, 250, 250))
        draw.polygon([(bx - s, by + 3), (bx + s * 1.4, by + 3), (bx + s, by + s // 2), (bx - s // 2, by + s // 2)], fill=(195, 65, 50))

    return img


# Embedded tiny (1.4–2.0 KB) VP9-in-MP4 320x180 clips (+faststart) so local dev
# seeding and Playwright E2E tests produce real browser-decodable video posters
# without requiring ffmpeg in the container image.
_DEMO_VP9_CLIPS_B64: dict[str, str] = {
    "live": (
        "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"
    ),
    "standalone": (
        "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"
    ),
}


def _save_demo_video(path: Path, *, variant: str = "standalone") -> bytes:
    """Write a real browser-playable VP9 MP4 clip without requiring ffmpeg."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = base64.b64decode(_DEMO_VP9_CLIPS_B64[variant])
    path.write_bytes(raw)
    return raw


def _save_photo(path: Path, width: int, height: int, *, variant: str, quality: int = 92) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = _draw_landscape_scene(width, height, variant=variant)
    if path.suffix.lower() in {".heic", ".heif"}:
        pillow_heif.from_pillow(img).save(str(path), quality=quality)
    else:
        img.save(path, format="JPEG", quality=quality)
    return path.read_bytes()


def _embed_demo_exif(path: Path, tag_args: list[str]) -> bytes:
    """Best-effort embed realistic EXIF/XMP/IPTC tags into a seeded demo photo when exiftool exists."""
    exiftool_bin = shutil.which("exiftool")
    if exiftool_bin and tag_args:
        subprocess.run(
            [exiftool_bin, "-m", "-overwrite_original", *tag_args, str(path)],
            check=False,
            capture_output=True,
        )
    return path.read_bytes()


def seed_dev_environment(
    *,
    data_dir: Path,
    photos_dir: Path,
    dupes_dir: Path,
    token_encryption_key: str,
    reset: bool = False,
) -> None:
    db_path = data_dir / "sync.db"
    if reset:
        for d in (data_dir, photos_dir, dupes_dir):
            if d.exists():
                for child in d.iterdir():
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink(missing_ok=True)

    data_dir.mkdir(parents=True, exist_ok=True)
    photos_dir.mkdir(parents=True, exist_ok=True)
    dupes_dir.mkdir(parents=True, exist_ok=True)

    with DedupeDB(db_path, token_encryption_key=token_encryption_key) as db:
        if db.count_all() > 0 or len(db.list_accounts()) > 0:
            print("Dev database already seeded; skipping (pass --reset to recreate).")
            return

        now = datetime.now(timezone.utc)

        # 1. Demo connected accounts
        acc_alice = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            refresh_token="dev-refresh-token-alice",
            enabled=True,
        )
        db.update_account_status(
            acc_alice.id,
            status="healthy",
            last_error=None,
            last_sync_at=(now - timedelta(hours=4)).isoformat(),
        )

        acc_bob = db.upsert_account(
            name="bob",
            email="bob@example.com",
            drive_folder="Takeout",
            refresh_token="dev-refresh-token-bob",
            enabled=True,
        )
        db.update_account_status(
            acc_bob.id,
            status="needs_reauth",
            last_error="OAuth refresh token expired or revoked — click Reconnect to re-authorize.",
            last_sync_at=(now - timedelta(days=3)).isoformat(),
        )

        acc_archive = db.upsert_account(
            name="archive",
            email="family-archive@example.com",
            drive_folder="Takeout/LegacyPhotos",
            refresh_token="dev-refresh-token-archive",
            enabled=False,
        )
        db.update_account_status(
            acc_archive.id,
            status="healthy",
            last_error=None,
            last_sync_at=(now - timedelta(days=30)).isoformat(),
        )

        # Record completed Takeout export batches per account (alice=fresh, bob=46d stale, archive=60d disabled)
        alice_export_iso = (now - timedelta(hours=4)).isoformat()
        bob_export_iso = (now - timedelta(days=46)).isoformat()
        archive_export_iso = (now - timedelta(days=60)).isoformat()
        db.record_batch(
            "alice",
            "takeout-20260805T030000Z",
            "completed",
            {"new_imported": 12},
            processed_at=alice_export_iso,
        )
        db.record_batch(
            "bob",
            "takeout-20260620T030000Z",
            "completed",
            {"new_imported": 8},
            processed_at=bob_export_iso,
        )
        db.record_batch(
            "archive",
            "takeout-20260606T030000Z",
            "completed",
            {"new_imported": 1},
            processed_at=archive_export_iso,
        )

        # 2. Active photos + 2 perceptual duplicate groups in /dupes_review/ (one 3-photo burst + one 2-photo pair)
        dt1 = datetime(2025, 7, 14, 19, 22, 10, tzinfo=timezone.utc)
        w1_path = photos_dir / "2025" / "07" / "2025-07-14_15-22-10_IMG_4821.HEIC"
        l1_path = dupes_dir / "bob_takeout-20260715T080000Z_IMG_4821_shared.jpg"
        l1b_path = dupes_dir / "alice_takeout-20260715T080000Z_IMG_4821_burst2.jpg"
        _save_photo(w1_path, 1600, 1000, variant="sunset", quality=92)
        w1_bytes = _embed_demo_exif(
            w1_path,
            [
                "-EXIF:Make=Apple",
                "-EXIF:Model=iPhone 15 Pro",
                "-EXIF:LensModel=iPhone 15 Pro back triple camera 6.765mm f/1.78",
                "-EXIF:Software=18.2",
                "-EXIF:FNumber=1.8",
                "-EXIF:ExposureTime=0.004",
                "-EXIF:ISO=100",
                "-EXIF:FocalLength=6.8",
                "-EXIF:FocalLengthIn35mmFormat=24",
                "-EXIF:ExposureCompensation=0.3",
                "-EXIF:Flash#=16",
                "-EXIF:WhiteBalance#=0",
                "-EXIF:ColorSpace#=1",
                "-EXIF:DateTimeOriginal=2025:07:14 15:22:10",
                "-EXIF:OffsetTimeOriginal=-04:00",
                "-EXIF:GPSLatitude=37.7749",
                "-EXIF:GPSLatitudeRef=N",
                "-EXIF:GPSLongitude=122.4194",
                "-EXIF:GPSLongitudeRef=W",
                "-EXIF:GPSAltitude=18.5",
                "-EXIF:GPSAltitudeRef=0",
                "-EXIF:ImageDescription=Golden hour over the coastal ridge after our summer hike.",
                "-XMP:Description=Golden hour over the coastal ridge after our summer hike.",
                "-XMP:Rating=5",
                "-XMP-iptcExt:PersonInImage+=Alice Example",
                "-XMP-iptcExt:PersonInImage+=Bob Example",
                "-XMP-dc:Subject+=Alice Example",
                "-XMP-dc:Subject+=Bob Example",
                "-XMP-dc:Subject+=Summer Trip",
            ],
        )
        l1_bytes = _save_photo(l1_path, 800, 500, variant="sunset", quality=68)
        l1b_bytes = _save_photo(l1b_path, 1200, 750, variant="sunset", quality=78)

        w1_id = db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(w1_bytes).hexdigest(),
                final_sha256=hashlib.sha256(w1_bytes).hexdigest(),
                phash="a1b2c3d4e5f60718",
                width=1600,
                height=1000,
                file_size=len(w1_bytes),
                is_edited=False,
                has_gps=True,
                has_description=True,
                original_filename="IMG_4821.HEIC",
                dest_path=str(w1_path),
                capture_date=dt1.isoformat(),
                capture_epoch=int(dt1.timestamp()),
                source_account="alice",
                export_batch_id="takeout-20260715T080000Z",
                processed_at=(now - timedelta(hours=5)).isoformat(),
                status="active",
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(l1_bytes).hexdigest(),
                final_sha256=hashlib.sha256(l1_bytes).hexdigest(),
                phash="a1b2c3d4e5f60719",
                width=800,
                height=500,
                file_size=len(l1_bytes),
                is_edited=False,
                has_gps=False,
                has_description=True,
                original_filename="IMG_4821_shared.jpg",
                dest_path=str(l1_path),
                capture_date=(dt1 + timedelta(minutes=2)).isoformat(),
                capture_epoch=int((dt1 + timedelta(minutes=2)).timestamp()),
                source_account="bob",
                export_batch_id="takeout-20260620T030000Z",
                processed_at=bob_export_iso,
                status="quarantined",
                duplicate_of_id=w1_id,
                hamming_distance=1,
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(l1b_bytes).hexdigest(),
                final_sha256=hashlib.sha256(l1b_bytes).hexdigest(),
                phash="a1b2c3d4e5f6071f",
                width=1200,
                height=750,
                file_size=len(l1b_bytes),
                is_edited=False,
                has_gps=True,
                has_description=False,
                original_filename="IMG_4821_burst2.jpg",
                dest_path=str(l1b_path),
                capture_date=(dt1 + timedelta(seconds=4)).isoformat(),
                capture_epoch=int((dt1 + timedelta(seconds=4)).timestamp()),
                source_account="alice",
                export_batch_id="takeout-20260715T080000Z",
                processed_at=(now - timedelta(hours=5)).isoformat(),
                status="quarantined",
                duplicate_of_id=w1_id,
                hamming_distance=3,
            )
        )

        dt2 = datetime(2025, 8, 3, 15, 40, 0, tzinfo=timezone.utc)
        w2_path = photos_dir / "2025" / "08" / "2025-08-03_11-40-00_PXL_20250803_154000.jpg"
        l2_path = dupes_dir / "alice_takeout-20260805T030000Z_PXL_20250803_compressed.jpg"
        _save_photo(w2_path, 1920, 1200, variant="alpine", quality=94)
        w2_bytes = _embed_demo_exif(
            w2_path,
            [
                "-EXIF:Make=Google",
                "-EXIF:Model=Pixel 9 Pro",
                "-EXIF:FNumber=1.7",
                "-EXIF:ExposureTime=0.001",
                "-EXIF:ISO=50",
                "-EXIF:FocalLength=6.9",
                "-EXIF:FocalLengthIn35mmFormat=24",
                "-EXIF:DateTimeOriginal=2025:08:03 11:40:00",
                "-EXIF:OffsetTimeOriginal=-04:00",
                "-EXIF:GPSLatitude=47.6062",
                "-EXIF:GPSLatitudeRef=N",
                "-EXIF:GPSLongitude=122.3321",
                "-EXIF:GPSLongitudeRef=W",
            ],
        )
        l2_bytes = _save_photo(l2_path, 960, 600, variant="alpine", quality=62)

        w2_id = db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(w2_bytes).hexdigest(),
                final_sha256=hashlib.sha256(w2_bytes).hexdigest(),
                phash="f0e1d2c3b4a59687",
                width=1920,
                height=1200,
                file_size=len(w2_bytes),
                is_edited=False,
                has_gps=True,
                has_description=False,
                original_filename="PXL_20250803_154000.jpg",
                dest_path=str(w2_path),
                capture_date=dt2.isoformat(),
                capture_epoch=int(dt2.timestamp()),
                source_account="bob",
                export_batch_id="takeout-20260620T030000Z",
                processed_at=bob_export_iso,
                status="active",
            )
        )
        db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(l2_bytes).hexdigest(),
                final_sha256=hashlib.sha256(l2_bytes).hexdigest(),
                phash="f0e1d2c3b4a59685",
                width=960,
                height=600,
                file_size=len(l2_bytes),
                is_edited=False,
                has_gps=True,
                has_description=False,
                original_filename="PXL_20250803_compressed.jpg",
                dest_path=str(l2_path),
                capture_date=(dt2 + timedelta(seconds=45)).isoformat(),
                capture_epoch=int((dt2 + timedelta(seconds=45)).timestamp()),
                source_account="alice",
                export_batch_id="takeout-20260805T030000Z",
                processed_at=(now - timedelta(hours=4)).isoformat(),
                status="quarantined",
                duplicate_of_id=w2_id,
                hamming_distance=2,
            )
        )

        # Paired Live Photo companion video for IMG_4821.HEIC (same folder & stem)
        w1_live_path = photos_dir / "2025" / "07" / "2025-07-14_15-22-10_IMG_4821.MOV"
        w1_live_bytes = _save_demo_video(w1_live_path, variant="live")
        db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(w1_live_bytes).hexdigest(),
                final_sha256=hashlib.sha256(w1_live_bytes).hexdigest(),
                phash=None,
                width=320,
                height=180,
                file_size=len(w1_live_bytes),
                is_edited=False,
                has_gps=True,
                has_description=False,
                original_filename="IMG_4821.MOV",
                dest_path=str(w1_live_path),
                capture_date=dt1.isoformat(),
                capture_epoch=int(dt1.timestamp()),
                source_account="alice",
                export_batch_id="takeout-20260715T080000Z",
                processed_at=(now - timedelta(hours=5)).isoformat(),
                status="active",
            )
        )

        # Standalone video clip in Aug 2025
        vid_dt = datetime(2025, 8, 9, 18, 15, 0, tzinfo=timezone.utc)
        vid_path = photos_dir / "2025" / "08" / "2025-08-09_14-15-00_VID_20250809.mp4"
        vid_bytes = _save_demo_video(vid_path, variant="standalone")
        db.insert_media(
            MediaRecord(
                raw_sha256=hashlib.sha256(vid_bytes).hexdigest(),
                final_sha256=hashlib.sha256(vid_bytes).hexdigest(),
                phash=None,
                width=320,
                height=180,
                file_size=len(vid_bytes),
                is_edited=False,
                has_gps=True,
                has_description=False,
                original_filename="VID_20250809.mp4",
                dest_path=str(vid_path),
                capture_date=vid_dt.isoformat(),
                capture_epoch=int(vid_dt.timestamp()),
                source_account="bob",
                export_batch_id="takeout-20260620T030000Z",
                processed_at=bob_export_iso,
                status="active",
            )
        )

        # Real active photos distributed across multiple years/months for Photo Browser & timeline scrubber
        # Includes a 2-shot aurora burst 4s apart (pHash distance 6) so "Scan Library" previews a burst out-of-the-box
        gallery_specs = [
            (datetime(2025, 8, 18, 16, 10, 0, tzinfo=timezone.utc), "alice", "aurora", "IMG_5101.jpg", "1020304050607080"),
            (datetime(2025, 8, 18, 16, 10, 4, tzinfo=timezone.utc), "alice", "aurora", "IMG_5101_burst.jpg", "10203040506070bf"),
            (datetime(2025, 8, 16, 14, 30, 0, tzinfo=timezone.utc), "bob", "desert", "IMG_5102.jpg", None),
            (datetime(2025, 8, 12, 11, 5, 0, tzinfo=timezone.utc), "alice", "forest", "IMG_5103.jpg", None),
            (datetime(2025, 7, 22, 19, 45, 0, tzinfo=timezone.utc), "bob", "alpine", "IMG_5104.jpg", None),
            (datetime(2025, 7, 19, 13, 20, 0, tzinfo=timezone.utc), "alice", "sunset", "IMG_5105.jpg", None),
            (datetime(2025, 4, 11, 15, 0, 0, tzinfo=timezone.utc), "alice", "forest", "IMG_5106.jpg", None),
            (datetime(2025, 4, 8, 12, 10, 0, tzinfo=timezone.utc), "bob", "desert", "IMG_5107.jpg", None),
            (datetime(2024, 12, 24, 20, 15, 0, tzinfo=timezone.utc), "alice", "aurora", "IMG_5108.jpg", None),
            (datetime(2024, 12, 19, 17, 40, 0, tzinfo=timezone.utc), "bob", "sunset", "IMG_5109.jpg", None),
            (datetime(2024, 6, 15, 14, 5, 0, tzinfo=timezone.utc), "alice", "alpine", "IMG_5110.jpg", None),
            (datetime(2024, 6, 10, 10, 30, 0, tzinfo=timezone.utc), "bob", "forest", "IMG_5111.jpg", None),
            (datetime(2023, 9, 4, 18, 0, 0, tzinfo=timezone.utc), "archive", "desert", "IMG_5112.jpg", None),
        ]
        for idx, (g_dt, g_acc, g_var, g_name, g_phash) in enumerate(gallery_specs, start=1):
            g_path = (
                photos_dir
                / f"{g_dt.year:04d}"
                / f"{g_dt.month:02d}"
                / f"{g_dt.strftime('%Y-%m-%d_%H-%M-%S')}_{g_name}"
            )
            g_bytes = _save_photo(g_path, 960, 720, variant=g_var, quality=86 if idx != 2 else 74)
            g_hash = hashlib.sha256(g_bytes + f"-{idx}".encode()).hexdigest()
            db.insert_media(
                MediaRecord(
                    raw_sha256=g_hash,
                    final_sha256=hashlib.sha256(g_bytes).hexdigest(),
                    phash=g_phash,
                    width=960,
                    height=720,
                    file_size=len(g_bytes),
                    is_edited=False,
                    has_gps=(idx % 2 == 0),
                    has_description=False,
                    original_filename=g_name,
                    dest_path=str(g_path),
                    capture_date=g_dt.isoformat(),
                    capture_epoch=int(g_dt.timestamp()),
                    source_account=g_acc,
                    export_batch_id="takeout-20260805T030000Z",
                    processed_at=(
                        bob_export_iso
                        if g_acc == "bob"
                        else archive_export_iso
                        if g_acc == "archive"
                        else (now - timedelta(hours=10)).isoformat()
                    ),
                    status="active",
                )
            )

        for idx in range(1, 4):
            purged_hash = hashlib.sha256(f"demo-purged-{idx}".encode()).hexdigest()
            db.insert_media(
                MediaRecord(
                    raw_sha256=purged_hash,
                    final_sha256=purged_hash,
                    phash="0011223344556677",
                    width=640,
                    height=480,
                    file_size=142_000,
                    is_edited=False,
                    has_gps=False,
                    has_description=False,
                    original_filename=f"OLD_MSG_{idx}.jpg",
                    dest_path=str(dupes_dir / f"purged_{idx}.jpg"),
                    capture_date=dt1.isoformat(),
                    capture_epoch=int(dt1.timestamp()),
                    source_account="bob",
                    export_batch_id="takeout-20260601T030000Z",
                    processed_at=(now - timedelta(days=52)).isoformat(),
                    status="purged",
                    duplicate_of_id=w1_id,
                    hamming_distance=3,
                )
            )

        # 3. Historical sync runs
        r1 = db.start_sync_run(trigger="cron", dry_run=False)
        db.finish_sync_run(
            r1,
            status="completed",
            summary={
                "accounts_count": 2,
                "batches_processed": 2,
                "total_files": 148,
                "new_imported": 94,
                "metadata_merged": 91,
                "gps_written": 78,
                "exact_dupes_skipped_same_account": 18,
                "exact_dupes_skipped_cross_account": 33,
                "phash_dupes_quarantined": 2,
                "phash_upgrades_replaced": 1,
                "errors": 0,
                "unmatched_json": 3,
            },
        )
        r2 = db.start_sync_run(trigger="manual", dry_run=True, account_filter="alice")
        db.finish_sync_run(
            r2,
            status="completed",
            summary={
                "accounts_count": 1,
                "batches_processed": 1,
                "total_files": 22,
                "new_imported": 4,
                "metadata_merged": 4,
                "gps_written": 4,
                "exact_dupes_skipped_same_account": 18,
                "exact_dupes_skipped_cross_account": 0,
                "phash_dupes_quarantined": 0,
                "phash_upgrades_replaced": 0,
                "errors": 0,
                "unmatched_json": 0,
            },
        )
        r3 = db.start_sync_run(trigger="cron", dry_run=False)
        db.finish_sync_run(
            r3,
            status="completed_with_errors",
            summary={
                "accounts_count": 2,
                "batches_processed": 1,
                "total_files": 12,
                "new_imported": 12,
                "metadata_merged": 12,
                "gps_written": 10,
                "exact_dupes_skipped_same_account": 0,
                "exact_dupes_skipped_cross_account": 0,
                "phash_dupes_quarantined": 0,
                "phash_upgrades_replaced": 0,
                "errors": 1,
                "unmatched_json": 0,
            },
        )

        # Backdate seeded run timestamps so durations & chronological ordering look realistic
        db._conn.execute(
            "UPDATE sync_runs SET started_at = ?, finished_at = ? WHERE id = ?",
            (
                (now - timedelta(days=2, hours=5)).isoformat(),
                (now - timedelta(days=2, hours=5) + timedelta(minutes=2, seconds=14)).isoformat(),
                r1,
            ),
        )
        db._conn.execute(
            "UPDATE sync_runs SET started_at = ?, finished_at = ? WHERE id = ?",
            (
                (now - timedelta(days=1, hours=3)).isoformat(),
                (now - timedelta(days=1, hours=3) + timedelta(seconds=18)).isoformat(),
                r2,
            ),
        )
        db._conn.execute(
            "UPDATE sync_runs SET started_at = ?, finished_at = ? WHERE id = ?",
            (
                (now - timedelta(hours=4)).isoformat(),
                (now - timedelta(hours=4) + timedelta(seconds=42)).isoformat(),
                r3,
            ),
        )
        db._conn.commit()

        # 4. Sample per-run log files under /data/logs/
        logs_dir = data_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / f"run-{r1}.log").write_text(
            "\n".join(
                [
                    "2026-08-05T03:00:01-0400 INFO    [photounbox.coordinator] Starting sync run #1 (trigger=cron, dry_run=False, local_only=False, account=all)",
                    "2026-08-05T03:00:02-0400 INFO    [photounbox.drive_fetcher] Account 'alice': found 1 settled batch (takeout-20260805T030000Z)",
                    "2026-08-05T03:00:18-0400 INFO    [photounbox.pipeline] Extracted 148 media files; merging Takeout JSON metadata via exiftool",
                    "2026-08-05T03:00:42-0400 INFO    [photounbox.pipeline] Quarantined lower-res perceptual duplicate IMG_4821_shared.jpg (Hamming=1)",
                    "2026-08-05T03:00:45-0400 INFO    [photounbox.pipeline] COMBINED_SUMMARY {\"accounts_count\": 2, \"new_imported\": 94, \"errors\": 0}",
                    "2026-08-05T03:00:45-0400 INFO    [photounbox.coordinator] Finished sync run #1 with status=completed",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (logs_dir / f"run-{r2}.log").write_text(
            "\n".join(
                [
                    "2026-08-06T10:15:00-0400 INFO    [photounbox.coordinator] Starting sync run #2 (trigger=manual, dry_run=True, local_only=False, account=alice)",
                    "2026-08-06T10:15:02-0400 INFO    [photounbox.pipeline] [DRY-RUN] Account 'alice': 4 new files planned, 18 exact duplicates skipped",
                    "2026-08-06T10:15:03-0400 INFO    [photounbox.coordinator] Finished sync run #2 with status=completed",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (logs_dir / f"run-{r3}.log").write_text(
            "\n".join(
                [
                    "2026-08-07T03:00:01-0400 INFO    [photounbox.coordinator] Starting sync run #3 (trigger=cron, dry_run=False, local_only=False, account=all)",
                    "2026-08-07T03:00:02-0400 INFO    [photounbox.drive_fetcher] Account 'alice': imported 12 new files from takeout-20260807T030000Z",
                    "2026-08-07T03:00:04-0400 WARNING [photounbox.pipeline] Account 'bob' failed authentication: OAuth refresh token expired or revoked",
                    "2026-08-07T03:00:04-0400 ERROR   [photounbox.pipeline] Account 'bob' marked Needs Re-auth; continuing with remaining accounts",
                    "2026-08-07T03:00:05-0400 INFO    [photounbox.coordinator] Finished sync run #3 with status=completed_with_errors",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

    print(f"Seeded local dev environment in {data_dir}, {photos_dir}, {dupes_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed local dev data for UI/Playwright testing.")
    parser.add_argument("--reset", action="store_true", help="Wipe and recreate dev data.")
    args = parser.parse_args()

    token_key = os.environ.get(
        "TOKEN_ENCRYPTION_KEY",
        "cGhvdG91bmJveC1kZXYtZW5jcnlwdGlvbi1rZXktMDE=",
    )
    seed_dev_environment(
        data_dir=Path(os.environ.get("DATA_DIR", "/data")),
        photos_dir=Path(os.environ.get("PHOTOS_DIR", "/photos")),
        dupes_dir=Path(os.environ.get("DUPES_REVIEW_DIR", "/dupes_review")),
        token_encryption_key=token_key,
        reset=args.reset,
    )


if __name__ == "__main__":
    main()
