"""Disk-space guarded multi-part zip extraction and Takeout media discovery."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import re
import shutil
import threading
from typing import Optional
import zipfile

from .config import SyncCancelledError
from .logging_utils import RunProgressTracker

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".heic",
        ".heif",
        ".webp",
        ".gif",
        ".tif",
        ".tiff",
        ".bmp",
        ".dng",
        ".cr2",
        ".cr3",
        ".nef",
        ".arw",
        ".orf",
        ".rw2",
        ".pef",
        ".raf",
        ".srw",
    }
)

PHASH_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".heic",
        ".heif",
        ".webp",
        ".tif",
        ".tiff",
        ".bmp",
        ".gif",
    }
)

VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".mp4",
        ".mov",
        ".m4v",
        ".3gp",
        ".3g2",
        ".avi",
        ".mkv",
        ".webm",
        ".mts",
        ".m2ts",
        ".mpg",
        ".mpeg",
        ".wmv",
    }
)

MEDIA_EXTENSIONS: frozenset[str] = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS

LIVE_PHOTO_STILL_EXTS: frozenset[str] = frozenset({".heic", ".heif", ".jpg", ".jpeg"})
LIVE_PHOTO_VIDEO_EXTS: frozenset[str] = frozenset({".mov", ".mp4"})

YEAR_FOLDER_RE = re.compile(r"^Photos from \d{4}$", re.IGNORECASE)


class InsufficientDiskSpaceError(RuntimeError):
    """Raised when staging does not have enough free disk space to extract safely."""


class ExtractionError(RuntimeError):
    """Raised when a zip archive is corrupt or unsafe to extract."""


@dataclass(frozen=True)
class DiscoveredMedia:
    """A media file discovered in an extracted Takeout working directory."""

    path: Path
    media_type: str  # "image" or "video"
    is_canonical_year_folder: bool
    live_photo_pair_key: str | None  # shared key when still+video share dir & stem


def is_image_file(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTENSIONS


def is_video_file(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def is_phash_eligible_image(path: Path) -> bool:
    return path.suffix.lower() in PHASH_IMAGE_EXTENSIONS


def _format_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{num} B"


def check_staging_disk_space(
    zip_paths: list[Path],
    target_dir: Path,
    *,
    multiplier: float = 2.5,
) -> tuple[int, int]:
    """Verify sufficient free disk space before extracting a multi-part batch.

    Returns (required_bytes, available_bytes) or raises InsufficientDiskSpaceError.
    """
    total_compressed = 0
    total_uncompressed = 0
    for zpath in zip_paths:
        if not zpath.exists():
            raise ExtractionError(f"Zip archive not found: {zpath}")
        total_compressed += zpath.stat().st_size
        try:
            with zipfile.ZipFile(zpath, "r") as zf:
                for info in zf.infolist():
                    total_uncompressed += max(0, info.file_size)
        except zipfile.BadZipFile as exc:
            raise ExtractionError(f"Corrupt zip archive {zpath}: {exc}") from exc

    required = max(
        int(total_uncompressed * 1.25),
        int(total_compressed * multiplier),
    )
    check_path = target_dir
    while not check_path.exists() and check_path.parent != check_path:
        check_path = check_path.parent
    available = shutil.disk_usage(check_path).free

    if available < required:
        raise InsufficientDiskSpaceError(
            f"Insufficient disk space in {check_path}: need ~{_format_bytes(required)} "
            f"(compressed={_format_bytes(total_compressed)}, "
            f"uncompressed={_format_bytes(total_uncompressed)}), "
            f"available={_format_bytes(available)}"
        )

    logger.info(
        "Disk space check passed for %d zip(s): need ~%s, available %s",
        len(zip_paths),
        _format_bytes(required),
        _format_bytes(available),
    )
    return required, available


def extract_batch_zips(
    zip_paths: list[Path],
    extract_dir: Path,
    *,
    disk_space_multiplier: float = 2.5,
    cancel_event: Optional[threading.Event] = None,
    progress: Optional[RunProgressTracker] = None,
) -> Path:
    """Extract all zip parts of a Takeout batch into one unified working directory."""
    extract_dir.mkdir(parents=True, exist_ok=True)
    check_staging_disk_space(zip_paths, extract_dir, multiplier=disk_space_multiplier)

    total_zips = len(zip_paths)
    total_uncompressed = 0
    if progress is not None:
        for zpath in zip_paths:
            try:
                with zipfile.ZipFile(zpath, "r") as zf:
                    for info in zf.infolist():
                        total_uncompressed += max(0, info.file_size)
            except zipfile.BadZipFile:
                pass
        progress.update_transfer(
            phase="extracting",
            current_item=zip_paths[0].name if zip_paths else None,
            items_done=0,
            items_total=total_zips,
            bytes_done=0,
            bytes_total=total_uncompressed,
            percent=0.0 if (total_uncompressed > 0 or total_zips > 0) else 100.0,
            detail=f"Extracting {total_zips} archive(s)...",
        )

    extracted_bytes = 0
    last_reported_bytes = 0
    resolved_root = extract_dir.resolve()
    for zip_idx, zpath in enumerate(zip_paths, 1):
        if cancel_event is not None and cancel_event.is_set():
            raise SyncCancelledError("Sync run cancelled by user during zip extraction.")
        logger.info("Extracting %s -> %s", zpath.name, extract_dir)
        if progress is not None:
            progress.update_transfer(
                phase="extracting",
                current_item=zpath.name,
                items_done=zip_idx,
                items_total=total_zips,
                bytes_done=extracted_bytes,
                bytes_total=total_uncompressed,
            )
        try:
            with zipfile.ZipFile(zpath, "r") as zf:
                for member in zf.infolist():
                    if cancel_event is not None and cancel_event.is_set():
                        raise SyncCancelledError(
                            "Sync run cancelled by user during zip extraction."
                        )
                    # Normalize and defend against zip-slip path traversal
                    member_path = (resolved_root / member.filename).resolve()
                    try:
                        member_path.relative_to(resolved_root)
                    except ValueError as exc:
                        raise ExtractionError(
                            f"Unsafe zip member path {member.filename!r} in {zpath}"
                        ) from exc

                    if member.is_dir():
                        member_path.mkdir(parents=True, exist_ok=True)
                        continue

                    member_path.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, "r") as src, open(member_path, "wb") as dst:
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise SyncCancelledError(
                                    "Sync run cancelled by user during zip extraction."
                                )
                            chunk = src.read(4 * 1024 * 1024)
                            if not chunk:
                                break
                            dst.write(chunk)
                            extracted_bytes += len(chunk)
                            if progress is not None and (
                                extracted_bytes - last_reported_bytes >= 2 * 1024 * 1024
                            ):
                                last_reported_bytes = extracted_bytes
                                progress.update_transfer(
                                    phase="extracting",
                                    current_item=zpath.name,
                                    items_done=zip_idx,
                                    items_total=total_zips,
                                    bytes_done=min(total_uncompressed, extracted_bytes)
                                    if total_uncompressed > 0
                                    else extracted_bytes,
                                    bytes_total=total_uncompressed,
                                )
            if progress is not None:
                last_reported_bytes = extracted_bytes
                progress.update_transfer(
                    phase="extracting",
                    current_item=zpath.name,
                    items_done=zip_idx,
                    items_total=total_zips,
                    bytes_done=min(total_uncompressed, extracted_bytes)
                    if total_uncompressed > 0
                    else extracted_bytes,
                    bytes_total=total_uncompressed,
                )
        except zipfile.BadZipFile as exc:
            raise ExtractionError(f"Failed to extract {zpath}: {exc}") from exc

    return extract_dir


def discover_media_files(extract_dir: Path) -> list[DiscoveredMedia]:
    """Find all unique media files in an extracted Takeout tree.

    Canonical `Photos from YYYY` folders are sorted ahead of album folders so that
    when Takeout duplicates an item into both places, the canonical copy is always
    imported first and the album copy is cleanly deduplicated. Within each folder,
    still images are ordered before videos so Live Photo companions pair cleanly.
    """
    candidates: list[tuple[Path, str, bool]] = []
    # Map (parent_dir, lower_stem) -> set of roles ("still", "video")
    pair_roles: dict[tuple[Path, str], set[str]] = {}

    for path in extract_dir.rglob("*"):
        if not path.is_file():
            continue
        if any(part == "__MACOSX" or part.startswith("._") for part in path.parts):
            continue
        ext = path.suffix.lower()
        if ext not in MEDIA_EXTENSIONS:
            continue

        media_type = "image" if ext in IMAGE_EXTENSIONS else "video"
        is_year_folder = bool(YEAR_FOLDER_RE.match(path.parent.name))
        candidates.append((path, media_type, is_year_folder))

        key = (path.parent, path.stem.lower())
        if ext in LIVE_PHOTO_STILL_EXTS:
            pair_roles.setdefault(key, set()).add("still")
        elif ext in LIVE_PHOTO_VIDEO_EXTS:
            pair_roles.setdefault(key, set()).add("video")

    paired_keys = {k for k, roles in pair_roles.items() if {"still", "video"} <= roles}

    discovered: list[DiscoveredMedia] = []
    for path, media_type, is_year_folder in candidates:
        ext = path.suffix.lower()
        key = (path.parent, path.stem.lower())
        pair_id: str | None = None
        if key in paired_keys and (
            ext in LIVE_PHOTO_STILL_EXTS or ext in LIVE_PHOTO_VIDEO_EXTS
        ):
            pair_id = f"{path.parent.resolve()}::{path.stem.lower()}"

        discovered.append(
            DiscoveredMedia(
                path=path,
                media_type=media_type,
                is_canonical_year_folder=is_year_folder,
                live_photo_pair_key=pair_id,
            )
        )

    # Sort: canonical year folders first, then directory, then normalized base_stem,
    # then images before videos (for Live Photo pairing), then HIGHER edit_rank first
    # so edits land cleanly ahead of superseded originals, then deterministic path order.
    from .takeout_matcher import parse_edit_lineage

    lineage_cache: dict[Path, tuple[str, int]] = {}
    for d in discovered:
        lin = parse_edit_lineage(d.path.name)
        lineage_cache[d.path] = (lin.base_stem, lin.edit_rank)

    discovered.sort(
        key=lambda d: (
            0 if d.is_canonical_year_folder else 1,
            str(d.path.parent).lower(),
            lineage_cache[d.path][0],
            0 if d.media_type == "image" else 1,
            -lineage_cache[d.path][1],
            d.path.name.lower(),
        )
    )
    return discovered
