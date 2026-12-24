"""Viewer-agnostic YYYY/MM/ organizer, Live Photo pairing, collision handling, and permissions."""

from __future__ import annotations

from datetime import datetime
import errno
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

UNSAFE_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename_component(value: str) -> str:
    """Replace path-unsafe characters with underscores while preserving readable names."""
    cleaned = UNSAFE_FILENAME_CHARS_RE.sub("_", value).strip(" .")
    return cleaned or "media"


def format_renamed_stem(
    pattern: str,
    dt_local: Optional[datetime],
    original_stem: str,
    *,
    account: str = "",
) -> str:
    """Render a chronological filename stem from RENAME_PATTERN.

    Supports brace tokens: {YYYY}, {MM}, {DD}, {HH}, {mm}, {ss}, {original_stem}, {stem}, {account}
    and literal template format: YYYY-MM-DD_HH-MM-SS_<original_stem>.
    """
    safe_stem = sanitize_filename_component(original_stem)
    if dt_local is None:
        return safe_stem

    tokens = {
        "YYYY": f"{dt_local.year:04d}",
        "MM": f"{dt_local.month:02d}",
        "DD": f"{dt_local.day:02d}",
        "HH": f"{dt_local.hour:02d}",
        "mm": f"{dt_local.minute:02d}",
        "ss": f"{dt_local.second:02d}",
        "SS": f"{dt_local.second:02d}",
        "original_stem": safe_stem,
        "stem": safe_stem,
        "account": sanitize_filename_component(account) if account else "",
    }

    if "{" in pattern and "}" in pattern:
        rendered = pattern
        for key, val in tokens.items():
            rendered = rendered.replace("{" + key + "}", val)
        return sanitize_filename_component(rendered)

    # Support literal template syntax such as `YYYY-MM-DD_HH-MM-SS_<original_stem>`
    rendered = pattern
    rendered = rendered.replace("<original_stem>", safe_stem)
    rendered = rendered.replace("<stem>", safe_stem)
    rendered = rendered.replace("YYYY", tokens["YYYY"])
    # Distinguish date MM vs time MM (e.g. HH-MM-SS or HH:MM:SS)
    rendered = re.sub(r"(?<=HH[-_:.])MM", tokens["mm"], rendered)
    rendered = rendered.replace("MM", tokens["MM"])
    rendered = rendered.replace("DD", tokens["DD"])
    rendered = rendered.replace("HH", tokens["HH"])
    rendered = rendered.replace("mm", tokens["mm"])
    rendered = rendered.replace("SS", tokens["ss"])
    rendered = rendered.replace("ss", tokens["ss"])
    return sanitize_filename_component(rendered)


def destination_subdir(photos_dir: Path, dt_local: Optional[datetime]) -> Path:
    """Return /photos/YYYY/MM or /photos/UnknownDate."""
    if dt_local is None:
        return photos_dir / "UnknownDate"
    return photos_dir / f"{dt_local.year:04d}" / f"{dt_local.month:02d}"


def _paths_conflict(
    dest_dir: Path,
    stem: str,
    exts: Iterable[str],
    reserved_paths: set[Path],
) -> bool:
    for ext in exts:
        candidate = dest_dir / f"{stem}{ext}"
        if candidate.exists() or candidate in reserved_paths:
            return True
    return False


def resolve_destination_path(
    photos_dir: Path,
    dt_local: Optional[datetime],
    original_filename: str,
    *,
    rename_pattern: str,
    is_edited: bool = False,
    reserved_paths: Optional[set[Path]] = None,
    companion_exts: Optional[Iterable[str]] = None,
    account: str = "",
) -> Path:
    """Compute a collision-free destination path under /photos/YYYY/MM/ (or UnknownDate/).

    If `companion_exts` is provided (for Live Photo pairs), ensures the chosen stem
    is collision-free for both the primary extension and all companion extensions.
    """
    reserved = reserved_paths if reserved_paths is not None else set()
    orig_path = Path(original_filename)
    ext = orig_path.suffix
    dest_dir = destination_subdir(photos_dir, dt_local)
    base_stem = format_renamed_stem(rename_pattern, dt_local, orig_path.stem, account=account)

    check_exts = [ext]
    if companion_exts:
        for cext in companion_exts:
            if cext.lower() != ext.lower():
                check_exts.append(cext)

    candidate_stem = base_stem
    if _paths_conflict(dest_dir, candidate_stem, check_exts, reserved):
        # For edited variants whose stem doesn't already say edited, try `_edited` first
        if is_edited and not re.search(r"[-_]edited$", base_stem, re.IGNORECASE):
            edited_stem = f"{base_stem}_edited"
            if not _paths_conflict(dest_dir, edited_stem, check_exts, reserved):
                candidate_stem = edited_stem
            else:
                counter = 2
                while _paths_conflict(dest_dir, f"{edited_stem}_{counter}", check_exts, reserved):
                    counter += 1
                candidate_stem = f"{edited_stem}_{counter}"
        else:
            counter = 2
            while _paths_conflict(dest_dir, f"{base_stem}_{counter}", check_exts, reserved):
                counter += 1
            candidate_stem = f"{base_stem}_{counter}"

    chosen = dest_dir / f"{candidate_stem}{ext}"
    for cext in check_exts:
        reserved.add(dest_dir / f"{candidate_stem}{cext}")
    return chosen


def resolve_paired_video_path(
    dest_dir: Path,
    paired_stem: str,
    video_ext: str,
    *,
    reserved_paths: Optional[set[Path]] = None,
) -> Path:
    """Resolve the destination path for a Live Photo companion video sharing its still's stem."""
    reserved = reserved_paths if reserved_paths is not None else set()
    candidate = dest_dir / f"{paired_stem}{video_ext}"
    if candidate.exists() or candidate in reserved:
        counter = 2
        while (dest_dir / f"{paired_stem}_{counter}{video_ext}").exists() or (
            dest_dir / f"{paired_stem}_{counter}{video_ext}"
        ) in reserved:
            counter += 1
        candidate = dest_dir / f"{paired_stem}_{counter}{video_ext}"
    reserved.add(candidate)
    return candidate


def resolve_quarantine_path(
    dupes_review_dir: Path,
    account: str,
    batch_id: str,
    original_filename: str,
    *,
    reserved_paths: Optional[set[Path]] = None,
) -> Path:
    """Compute a non-colliding path inside /dupes_review/ for a pHash loser."""
    reserved = reserved_paths if reserved_paths is not None else set()
    orig = Path(original_filename)
    stem = sanitize_filename_component(f"{account}_{batch_id}_{orig.stem}")
    ext = orig.suffix
    candidate = dupes_review_dir / f"{stem}{ext}"
    if candidate.exists() or candidate in reserved:
        counter = 2
        while (dupes_review_dir / f"{stem}_{counter}{ext}").exists() or (
            dupes_review_dir / f"{stem}_{counter}{ext}"
        ) in reserved:
            counter += 1
        candidate = dupes_review_dir / f"{stem}_{counter}{ext}"
    reserved.add(candidate)
    return candidate


def apply_ownership(path: Path, puid: Optional[int], pgid: Optional[int]) -> None:
    """Apply PUID/PGID ownership when configured and permitted."""
    if puid is None and pgid is None:
        return
    uid = puid if puid is not None else -1
    gid = pgid if pgid is not None else -1
    try:
        os.chown(path, uid, gid)
    except PermissionError:
        logger.debug("Skipping chown on %s (insufficient privileges)", path)
    except OSError as exc:
        logger.debug("Could not chown %s: %s", path, exc)


def ensure_dir_with_ownership(
    directory: Path,
    *,
    stop_at: Path,
    puid: Optional[int],
    pgid: Optional[int],
) -> None:
    """Create directory hierarchy and apply PUID/PGID to created directories."""
    missing: list[Path] = []
    cur = directory
    stop_resolved = stop_at.resolve()
    while not cur.exists():
        missing.append(cur)
        if cur.resolve() == stop_resolved or cur.parent == cur:
            break
        cur = cur.parent

    directory.mkdir(parents=True, exist_ok=True)
    for d in reversed(missing):
        apply_ownership(d, puid, pgid)


def atomic_move_file(
    src: Path,
    dst: Path,
    *,
    root_dir: Path,
    puid: Optional[int] = None,
    pgid: Optional[int] = None,
) -> None:
    """Move a file atomically across or within filesystems without leaving temp artifacts."""
    ensure_dir_with_ownership(dst.parent, stop_at=root_dir, puid=puid, pgid=pgid)
    try:
        os.replace(src, dst)
        apply_ownership(dst, puid, pgid)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise

    # Cross-device move: copy to hidden temp file in dst.parent, preserve metadata, then atomically replace
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(dst.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        apply_ownership(tmp_path, puid, pgid)
        os.replace(tmp_path, dst)
        src.unlink(missing_ok=True)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def cleanup_empty_dirs(start_dir: Path, stop_at: Path) -> None:
    """Remove empty parent directories up to (but never including) stop_at."""
    stop_resolved = stop_at.resolve()
    cur = start_dir
    while cur.exists() and cur.is_dir():
        if cur.resolve() == stop_resolved:
            break
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent
