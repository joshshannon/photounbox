"""Populate local .dev-data/ with realistic demo accounts, runs, and /dupes_review/ image pairs."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import math
import os
from pathlib import Path
import shutil

from PIL import Image, ImageDraw
import pillow_heif

from photounbox.dedupe_db import DedupeDB, MediaRecord

pillow_heif.register_heif_opener()


def _draw_landscape_scene(width: int, height: int, *, variant: str) -> Image.Image:
    """Render an attractive synthetic landscape photo (for visual Dupes Review screenshots)."""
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


def _save_photo(path: Path, width: int, height: int, *, variant: str, quality: int = 92) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = _draw_landscape_scene(width, height, variant=variant)
    if path.suffix.lower() in {".heic", ".heif"}:
        pillow_heif.from_pillow(img).save(str(path), quality=quality)
    else:
        img.save(path, format="JPEG", quality=quality)
    return path.read_bytes()


def seed_dev_environment(
    *,
    data_dir: Path,
    photos_dir: Path,
    dupes_dir: Path,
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

    with DedupeDB(db_path) as db:
        if db.count_all() > 0 or len(db.list_accounts()) > 0:
            print("Dev database already seeded; skipping (pass --reset to recreate).")
            return

        now = datetime.now(timezone.utc)

        # 1. Demo connected accounts
        acc_alice = db.upsert_account(
            name="alice",
            email="alice@example.com",
            drive_folder="Takeout",
            access_token="dev-access-token-alice",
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
            access_token="dev-access-token-bob",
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
            access_token="dev-access-token-archive",
            refresh_token="dev-refresh-token-archive",
            enabled=False,
        )
        db.update_account_status(
            acc_archive.id,
            status="healthy",
            last_error=None,
            last_sync_at=(now - timedelta(days=30)).isoformat(),
        )

        # 2. Active photos + 2 perceptual duplicate pairs in /dupes_review/
        dt1 = datetime(2025, 7, 14, 19, 22, 10, tzinfo=timezone.utc)
        w1_path = photos_dir / "2025" / "07" / "2025-07-14_15-22-10_IMG_4821.HEIC"
        l1_path = dupes_dir / "bob_takeout-20260715T080000Z_IMG_4821_shared.jpg"
        w1_bytes = _save_photo(w1_path, 1600, 1000, variant="sunset", quality=92)
        l1_bytes = _save_photo(l1_path, 800, 500, variant="sunset", quality=68)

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
                export_batch_id="takeout-20260715T080000Z",
                processed_at=(now - timedelta(hours=4)).isoformat(),
                status="quarantined",
                duplicate_of_id=w1_id,
                hamming_distance=1,
            )
        )

        dt2 = datetime(2025, 8, 3, 15, 40, 0, tzinfo=timezone.utc)
        w2_path = photos_dir / "2025" / "08" / "2025-08-03_11-40-00_PXL_20250803_154000.jpg"
        l2_path = dupes_dir / "alice_takeout-20260805T030000Z_PXL_20250803_compressed.jpg"
        w2_bytes = _save_photo(w2_path, 1920, 1200, variant="alpine", quality=94)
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
                export_batch_id="takeout-20260805T030000Z",
                processed_at=(now - timedelta(hours=6)).isoformat(),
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

        # Add a couple more active & purged records so KPI counters look realistic
        for idx in range(3, 18):
            fake_hash = hashlib.sha256(f"demo-active-{idx}".encode()).hexdigest()
            db.insert_media(
                MediaRecord(
                    raw_sha256=fake_hash,
                    final_sha256=fake_hash,
                    phash=None,
                    width=4032,
                    height=3024,
                    file_size=2_850_000 + idx * 45_000,
                    is_edited=False,
                    has_gps=True,
                    has_description=False,
                    original_filename=f"IMG_{5000 + idx}.HEIC",
                    dest_path=str(photos_dir / "2025" / "08" / f"2025-08-10_12-00-{idx:02d}_IMG_{5000 + idx}.HEIC"),
                    capture_date=(dt2 + timedelta(days=idx)).isoformat(),
                    capture_epoch=int((dt2 + timedelta(days=idx)).timestamp()),
                    source_account="alice" if idx % 2 == 0 else "bob",
                    export_batch_id="takeout-20260805T030000Z",
                    processed_at=(now - timedelta(hours=10)).isoformat(),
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
                    processed_at=(now - timedelta(days=12)).isoformat(),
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

    seed_dev_environment(
        data_dir=Path(os.environ.get("DATA_DIR", "/data")),
        photos_dir=Path(os.environ.get("PHOTOS_DIR", "/photos")),
        dupes_dir=Path(os.environ.get("DUPES_REVIEW_DIR", "/dupes_review")),
        reset=args.reset,
    )


if __name__ == "__main__":
    main()
