"""Perceptual image hashing (pHash) and winner selection using Pillow, pillow-heif, and imagehash."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Iterable, Optional

import imagehash
from PIL import Image, ImageOps

from .dedupe_db import MediaRecord

logger = logging.getLogger(__name__)

_HEIF_REGISTERED = False


def ensure_heif_registered() -> None:
    """Register pillow-heif opener once so HEIC/HEIF images open natively with Pillow."""
    global _HEIF_REGISTERED
    if _HEIF_REGISTERED:
        return
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        _HEIF_REGISTERED = True
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Failed to register pillow-heif opener: %s", exc)


@dataclass(frozen=True)
class ImageMetrics:
    """Perceptual hash and pixel dimensions extracted from a still image."""

    phash: str
    width: int
    height: int


def compute_image_metrics(file_path: Path) -> Optional[ImageMetrics]:
    """Compute 64-bit pHash and dimensions for a still image (including HEIC/HEIF)."""
    ensure_heif_registered()
    try:
        with Image.open(file_path) as img:
            transposed = ImageOps.exif_transpose(img)
            width, height = transposed.size
            rgb = transposed.convert("RGB")
            ph = str(imagehash.phash(rgb))
            return ImageMetrics(phash=ph, width=int(width), height=int(height))
    except Exception as exc:
        logger.warning("Unable to compute pHash for %s: %s", file_path.name, exc)
        return None


def hamming_distance(phash_a: str, phash_b: str) -> int:
    """Return Hamming distance (0..64) between two hex-encoded 64-bit pHashes."""
    return int(imagehash.hex_to_hash(phash_a) - imagehash.hex_to_hash(phash_b))


def find_best_phash_match(
    incoming_phash: str,
    candidates: Iterable[MediaRecord],
    *,
    threshold: int,
) -> Optional[tuple[MediaRecord, int]]:
    """Find the closest pHash match within `threshold` among candidate records."""
    best: Optional[tuple[MediaRecord, int]] = None
    for cand in candidates:
        if not cand.phash:
            continue
        try:
            dist = hamming_distance(incoming_phash, cand.phash)
        except ValueError:
            continue
        if dist > threshold:
            continue
        if best is None:
            best = (cand, dist)
        else:
            best_cand, best_dist = best
            if (dist, -cand.resolution, -cand.file_size) < (
                best_dist,
                -best_cand.resolution,
                -best_cand.file_size,
            ):
                best = (cand, dist)
    return best


def incoming_wins_over_existing(
    *,
    incoming_width: int,
    incoming_height: int,
    incoming_file_size: int,
    existing: MediaRecord,
    incoming_edit_rank: int = 0,
    prefer_same_account_edit: bool = False,
    incoming_account: Optional[str] = None,
) -> bool:
    """Winner selection between perceptual duplicates:
    0. When prefer_same_account_edit is enabled and accounts match with different edit_rank,
       the higher edit_rank (Google Photos edit / Pixel Portrait) always wins.
    1. Higher resolution (width * height)
    2. Larger file_size (less compression) when resolutions tie
    3. Incumbent (existing) wins on full tie to avoid churn
    """
    if (
        prefer_same_account_edit
        and incoming_account is not None
        and incoming_account == existing.source_account
        and incoming_edit_rank != existing.edit_rank
    ):
        return incoming_edit_rank > existing.edit_rank
    incoming_res = incoming_width * incoming_height
    existing_res = existing.resolution
    if incoming_res != existing_res:
        return incoming_res > existing_res
    if incoming_file_size != existing.file_size:
        return incoming_file_size > existing.file_size
    return False
