"""Shared sharded thumbnail cache path helpers and eviction for /data/.thumb_cache."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

THUMB_CACHE_DIRNAME = ".thumb_cache"


def thumb_cache_root(data_dir: Path) -> Path:
    """Return the root thumbnail cache directory under `data_dir`."""
    return data_dir / THUMB_CACHE_DIRNAME


def thumb_shard_dir(data_dir: Path, record_id: int) -> Path:
    """Return the 1/256 shard subdirectory for a given media record ID."""
    return thumb_cache_root(data_dir) / f"{record_id % 256:02x}"


def evict_thumb_cache(data_dir: Path, record_ids: Iterable[Optional[int]]) -> int:
    """Delete both sharded and legacy flat cached thumbnails for the given record IDs.

    Returns the number of cached thumbnail files removed. Safe to call when the cache
    directory does not exist or when individual entries are None.
    """
    cache_dir = thumb_cache_root(data_dir)
    if not cache_dir.is_dir():
        return 0

    removed = 0
    seen: set[int] = set()
    for raw_id in record_ids:
        if raw_id is None:
            continue
        rec_id = int(raw_id)
        if rec_id in seen:
            continue
        seen.add(rec_id)

        shard_dir = thumb_shard_dir(data_dir, rec_id)
        if shard_dir.is_dir():
            for cached in shard_dir.glob(f"{rec_id}_*.jpg"):
                try:
                    cached.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    pass
        for cached in cache_dir.glob(f"{rec_id}_*.jpg"):
            try:
                cached.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed
