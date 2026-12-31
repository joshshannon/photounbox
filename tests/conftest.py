"""Shared pytest fixtures and media-generation helpers."""

from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import zipfile
from typing import Any, Optional

from PIL import Image, ImageDraw
import pillow_heif
import pytest

from photounbox.config import AppConfig

pillow_heif.register_heif_opener()


def make_test_image(
    width: int = 400,
    height: int = 300,
    *,
    seed: int = 1,
) -> Image.Image:
    """Create a rich, high-entropy synthetic image with distinct perceptual structure."""
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    for y in range(height):
        yn = y / max(1, height - 1)
        for x in range(width):
            xn = x / max(1, width - 1)
            r = int(127.5 + 127.5 * math.sin((xn * 5.0 + seed * 1.3) * math.pi))
            g = int(127.5 + 127.5 * math.cos((yn * 4.0 + seed * 2.1) * math.pi))
            b = int(127.5 + 127.5 * math.sin(((xn + yn) * 3.0 + seed * 0.7) * math.pi))
            pixels[x, y] = (r, g, b)

    draw = ImageDraw.Draw(img)
    # Add asymmetric shapes scaled proportionally so resizing preserves pHash
    cx = int(width * (0.2 + 0.1 * (seed % 5)))
    cy = int(height * (0.25 + 0.1 * ((seed * 2) % 4)))
    rad = max(8, min(width, height) // 5)
    draw.rectangle(
        [cx, cy, cx + rad, cy + rad],
        fill=(240, 40, 40),
        outline=(10, 10, 10),
        width=max(2, rad // 12),
    )
    draw.ellipse(
        [width - cx - rad, height - cy - rad, width - cx, height - cy],
        fill=(30, 210, 240),
    )
    return img


def save_image(
    path: Path,
    *,
    width: int = 400,
    height: int = 300,
    seed: int = 1,
    quality: int = 92,
) -> Path:
    """Save a synthetic image as JPEG, PNG, or HEIC based on extension."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = make_test_image(width, height, seed=seed)
    ext = path.suffix.lower()
    if ext in {".jpg", ".jpeg"}:
        img.save(path, format="JPEG", quality=quality)
    elif ext == ".png":
        img.save(path, format="PNG")
    elif ext in {".heic", ".heif"}:
        heif_file = pillow_heif.from_pillow(img)
        heif_file.save(str(path), quality=quality)
    else:
        img.save(path)
    return path


def _mp4_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def make_minimal_video(path: Path, *, unique_tag: bytes = b"vid1") -> Path:
    """Create a minimal valid QuickTime/MP4 container that ExifTool can read and write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = path.suffix.lower()
    brand = b"qt  " if ext == ".mov" else b"isom"
    ftyp = _mp4_box(b"ftyp", brand + struct.pack(">I", 0x200) + brand + b"iso2mp41")

    # Minimal mvhd v0 (100 bytes payload)
    # version(1)+flags(3) + create(4)+mod(4)+timescale(4)+duration(4) + rate(4)+vol(2)+reserved(10)
    # + matrix(36) + pre_defined(24) + next_track_id(4) = 100 bytes
    matrix = struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
    mvhd_payload = (
        struct.pack(">4xIIII", 0, 0, 1000, 1000)
        + struct.pack(">IH10x", 0x00010000, 0x0100)
        + matrix
        + (b"\x00" * 24)
        + struct.pack(">I", 2)
    )
    mvhd = _mp4_box(b"mvhd", mvhd_payload)
    moov = _mp4_box(b"moov", mvhd)
    mdat = _mp4_box(b"mdat", b"\x00\x00\x00\x01" + unique_tag)

    path.write_bytes(ftyp + moov + mdat)
    return path


def make_takeout_json(
    *,
    title: str,
    taken_ts: Optional[int] = None,
    creation_ts: Optional[int] = None,
    geo: Optional[tuple[float, float, float]] = None,
    geo_exif: Optional[tuple[float, float, float]] = None,
    description: str = "",
) -> dict[str, Any]:
    """Build a realistic Google Takeout JSON sidecar payload."""
    data: dict[str, Any] = {
        "title": title,
        "description": description,
    }
    if taken_ts is not None:
        data["photoTakenTime"] = {"timestamp": str(taken_ts)}
    if creation_ts is not None:
        data["creationTime"] = {"timestamp": str(creation_ts)}
    if geo is not None:
        data["geoData"] = {
            "latitude": geo[0],
            "longitude": geo[1],
            "altitude": geo[2],
            "latitudeSpan": 0.0,
            "longitudeSpan": 0.0,
        }
    else:
        data["geoData"] = {"latitude": 0.0, "longitude": 0.0, "altitude": 0.0}
    if geo_exif is not None:
        data["geoDataExif"] = {
            "latitude": geo_exif[0],
            "longitude": geo_exif[1],
            "altitude": geo_exif[2],
        }
    else:
        data["geoDataExif"] = {"latitude": 0.0, "longitude": 0.0, "altitude": 0.0}
    return data


def write_zip(zip_path: Path, entries: dict[str, bytes | str | dict[str, Any]]) -> Path:
    """Create a zip archive from a mapping of archive paths to contents."""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, content in entries.items():
            if isinstance(content, dict):
                zf.writestr(arcname, json.dumps(content))
            elif isinstance(content, str):
                zf.writestr(arcname, content.encode("utf-8"))
            else:
                zf.writestr(arcname, content)
    return zip_path


TEST_TOKEN_ENCRYPTION_KEY = "cGhvdG91bmJveC10ZXN0LWVuY3J5cHRpb24ta2V5MDE="


@pytest.fixture
def app_config(tmp_path: Path) -> AppConfig:
    """Return an isolated AppConfig backed by pytest tmp_path."""
    return AppConfig(
        data_dir=tmp_path / "data",
        staging_dir=tmp_path / "staging",
        photos_dir=tmp_path / "photos",
        dupes_review_dir=tmp_path / "dupes_review",
        backup_dir=tmp_path / "backups",
        google_client_id="test-client-id.apps.googleusercontent.com",
        google_client_secret="test-client-secret",
        token_encryption_key=TEST_TOKEN_ENCRYPTION_KEY,
        base_url="https://photounbox.example.com",
        dry_run=False,
        delete_from_drive=False,
        keep_staging_zips=False,
        enable_phash_dedupe=True,
        phash_threshold=4,
        phash_window_hours=24,
        drive_settle_seconds=0,
        tz="America/New_York",
    )
