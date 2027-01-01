"""Disk-space guarded multi-part archive (.zip/.tgz/.tar.gz) extraction and Takeout media discovery."""

from __future__ import annotations

from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import logging
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tarfile
import threading
from typing import Callable, Optional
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
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

# Zip-bomb & extraction safety ceilings (enforced at runtime, not trusting archive headers alone)
ZIP_BOMB_RATIO_FLOOR_BYTES = 100 * 1024 * 1024  # 100 MiB minimum before ratio checks apply
ZIP_BOMB_MAX_COMPRESSION_RATIO = 100  # Max uncompressed:compressed ratio above floor
ZIP_EXTRACT_FREE_SPACE_RATIO = 0.90  # Never consume >90% of available staging free space
EXTRACT_CHUNK_BYTES = 4 * 1024 * 1024
TGZ_UNCOMPRESSED_ESTIMATE_RATIO = 1.25  # Conservative pre-check ratio for gzipped media tarballs


def is_tar_gz_archive(path: Path) -> bool:
    """Return True if `path` is a gzip-compressed tar archive (.tgz or .tar.gz)."""
    lower = path.name.lower()
    return lower.endswith(".tgz") or lower.endswith(".tar.gz")


def _validate_gzip_header(apath: Path) -> None:
    """Verify the 2-byte gzip magic header without streaming the entire archive."""
    try:
        with open(apath, "rb") as fh:
            magic = fh.read(2)
    except OSError as exc:
        raise ExtractionError(f"Could not read tar.gz archive {apath}: {exc}") from exc
    if magic != b"\x1f\x8b":
        raise ExtractionError(f"Corrupt tar.gz archive {apath}: invalid gzip header")


class ExtractionByteBudget:
    """Thread-safe shared runtime byte ceiling across concurrent zip extraction workers."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max(0, int(max_bytes))
        self._lock = threading.Lock()
        self._used_bytes = 0

    @classmethod
    def from_target_dir(
        cls,
        target_dir: Path,
        *,
        max_bytes: Optional[int] = None,
        free_space_ratio: float = ZIP_EXTRACT_FREE_SPACE_RATIO,
    ) -> "ExtractionByteBudget":
        if max_bytes is not None:
            return cls(max_bytes)
        available = _available_disk_bytes(target_dir)
        return cls(int(available * free_space_ratio))

    @property
    def used_bytes(self) -> int:
        with self._lock:
            return self._used_bytes

    def consume(self, delta: int, *, zpath: Path) -> int:
        if delta <= 0:
            return self.used_bytes
        with self._lock:
            self._used_bytes += delta
            if self._used_bytes > self.max_bytes:
                raise ExtractionError(
                    f"Extraction byte limit exceeded while extracting {zpath.name}: "
                    f"{_format_bytes(self._used_bytes)} > limit {_format_bytes(self.max_bytes)}"
                )
            return self._used_bytes


def _available_disk_bytes(target_dir: Path) -> int:
    check_path = target_dir
    while not check_path.exists() and check_path.parent != check_path:
        check_path = check_path.parent
    return shutil.disk_usage(check_path).free


def _check_compression_ratio(
    uncompressed_bytes: int,
    compressed_bytes: int,
    zpath: Path,
    *,
    ratio_floor_bytes: int = ZIP_BOMB_RATIO_FLOOR_BYTES,
    max_ratio: int = ZIP_BOMB_MAX_COMPRESSION_RATIO,
) -> None:
    if uncompressed_bytes <= ratio_floor_bytes:
        return
    effective_compressed = max(1, int(compressed_bytes))
    if uncompressed_bytes > effective_compressed * max_ratio:
        raise ExtractionError(
            f"Suspected zip bomb in {zpath.name}: {_format_bytes(uncompressed_bytes)} uncompressed "
            f"from {_format_bytes(compressed_bytes)} archive exceeds {max_ratio}x ratio limit"
        )


def _validate_zip_member(
    member: zipfile.ZipInfo,
    resolved_root: Path,
    zpath: Path,
) -> Path:
    """Validate zip member metadata and path against symlinks, special files, and zip-slip."""
    raw_name = member.filename
    if not raw_name or "\x00" in raw_name:
        raise ExtractionError(f"Unsafe zip member path {raw_name!r} in {zpath}")
    if raw_name.startswith(("/", "\\")) or WINDOWS_DRIVE_RE.match(raw_name):
        raise ExtractionError(f"Unsafe absolute zip member path {raw_name!r} in {zpath}")

    unix_mode = member.external_attr >> 16
    if unix_mode != 0:
        if stat.S_ISLNK(unix_mode):
            raise ExtractionError(f"Unsafe zip symlink member {raw_name!r} in {zpath}")
        if (
            stat.S_ISFIFO(unix_mode)
            or stat.S_ISCHR(unix_mode)
            or stat.S_ISBLK(unix_mode)
            or stat.S_ISSOCK(unix_mode)
        ):
            raise ExtractionError(f"Unsafe zip special-file member {raw_name!r} in {zpath}")

    normalized = raw_name.replace("\\", "/")
    rel_parts = [p for p in PurePosixPath(normalized).parts if p not in ("", ".")]
    if any(p == ".." for p in rel_parts):
        raise ExtractionError(f"Unsafe zip member path {raw_name!r} in {zpath}")
    if not rel_parts:
        if member.is_dir():
            return resolved_root
        raise ExtractionError(f"Unsafe zip member path {raw_name!r} in {zpath}")

    # Verify no existing parent or target path component inside extract_dir is a symlink
    cur = resolved_root
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise ExtractionError(
                f"Refusing to extract through symlink {cur} for member {raw_name!r} in {zpath}"
            )

    member_path = cur.resolve()
    try:
        member_path.relative_to(resolved_root)
    except ValueError as exc:
        raise ExtractionError(f"Unsafe zip member path {raw_name!r} in {zpath}") from exc
    if not member.is_dir() and member_path == resolved_root:
        raise ExtractionError(f"Unsafe zip member path {raw_name!r} in {zpath}")
    return member_path


def _validate_tar_member(
    member: tarfile.TarInfo,
    resolved_root: Path,
    apath: Path,
) -> Path:
    """Validate tar member metadata and path against symlinks, hardlinks, special files, and traversal."""
    raw_name = member.name
    if not raw_name or "\x00" in raw_name:
        raise ExtractionError(f"Unsafe tar member path {raw_name!r} in {apath}")
    if raw_name.startswith(("/", "\\")) or WINDOWS_DRIVE_RE.match(raw_name):
        raise ExtractionError(f"Unsafe absolute tar member path {raw_name!r} in {apath}")

    if member.issym() or member.islnk():
        raise ExtractionError(f"Unsafe tar link member {raw_name!r} in {apath}")
    if member.isfifo() or member.isdev() or (not member.isreg() and not member.isdir()):
        raise ExtractionError(f"Unsafe tar special-file member {raw_name!r} in {apath}")

    normalized = raw_name.replace("\\", "/")
    rel_parts = [p for p in PurePosixPath(normalized).parts if p not in ("", ".")]
    if any(p == ".." for p in rel_parts):
        raise ExtractionError(f"Unsafe tar member path {raw_name!r} in {apath}")
    if not rel_parts:
        if member.isdir():
            return resolved_root
        raise ExtractionError(f"Unsafe tar member path {raw_name!r} in {apath}")

    # Verify no existing parent or target path component inside extract_dir is a symlink
    cur = resolved_root
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise ExtractionError(
                f"Refusing to extract through symlink {cur} for member {raw_name!r} in {apath}"
            )

    member_path = cur.resolve()
    try:
        member_path.relative_to(resolved_root)
    except ValueError as exc:
        raise ExtractionError(f"Unsafe tar member path {raw_name!r} in {apath}") from exc
    if not member.isdir() and member_path == resolved_root:
        raise ExtractionError(f"Unsafe tar member path {raw_name!r} in {apath}")
    return member_path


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
    ratio_floor_bytes: int = ZIP_BOMB_RATIO_FLOOR_BYTES,
    max_compression_ratio: int = ZIP_BOMB_MAX_COMPRESSION_RATIO,
) -> tuple[int, int]:
    """Verify sufficient free disk space before extracting a multi-part batch.

    Returns (required_bytes, available_bytes) or raises InsufficientDiskSpaceError.
    """
    total_compressed = 0
    total_uncompressed = 0
    for zpath in zip_paths:
        if not zpath.exists():
            raise ExtractionError(f"Zip archive not found: {zpath}")
        part_compressed = zpath.stat().st_size
        total_compressed += part_compressed
        if is_tar_gz_archive(zpath):
            _validate_gzip_header(zpath)
            part_uncompressed = int(part_compressed * TGZ_UNCOMPRESSED_ESTIMATE_RATIO)
        else:
            try:
                with zipfile.ZipFile(zpath, "r") as zf:
                    part_uncompressed = sum(max(0, info.file_size) for info in zf.infolist())
            except zipfile.BadZipFile as exc:
                raise ExtractionError(f"Corrupt zip archive {zpath}: {exc}") from exc
            _check_compression_ratio(
                part_uncompressed,
                part_compressed,
                zpath,
                ratio_floor_bytes=ratio_floor_bytes,
                max_ratio=max_compression_ratio,
            )
        total_uncompressed += part_uncompressed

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


def check_pre_download_disk_space(
    target_dir: Path,
    *,
    total_compressed_bytes: int,
    remaining_download_bytes: int,
    multiplier: float = 2.5,
) -> tuple[int, int]:
    """Fail fast before downloading a Drive batch if staging lacks space for zips + extraction.

    Equates mathematically to `available_after_download >= total_compressed * multiplier`:
        available_before >= remaining_download_bytes + total_compressed_bytes * multiplier.
    """
    compressed = max(0, int(total_compressed_bytes))
    remaining = max(0, int(remaining_download_bytes))
    required = remaining + int(compressed * multiplier)

    check_path = target_dir
    while not check_path.exists() and check_path.parent != check_path:
        check_path = check_path.parent
    available = shutil.disk_usage(check_path).free

    if available < required:
        raise InsufficientDiskSpaceError(
            f"Insufficient disk space in {check_path}: need ~{_format_bytes(required)} "
            f"(remaining_download={_format_bytes(remaining)}, "
            f"batch_compressed={_format_bytes(compressed)}, multiplier={multiplier:g}x), "
            f"available={_format_bytes(available)}"
        )

    logger.info(
        "Pre-download disk space check passed: need ~%s (remaining_download=%s, batch_compressed=%s), available %s",
        _format_bytes(required),
        _format_bytes(remaining),
        _format_bytes(compressed),
        _format_bytes(available),
    )
    return required, available


def extract_single_zip(
    zpath: Path,
    extract_dir: Path,
    *,
    check_part_disk_space: bool = False,
    path_locks: Optional[list[threading.Lock]] = None,
    cancel_event: Optional[threading.Event] = None,
    abort_event: Optional[threading.Event] = None,
    progress: Optional[RunProgressTracker] = None,
    max_extract_bytes: Optional[int] = None,
    byte_budget: Optional[ExtractionByteBudget] = None,
    ratio_floor_bytes: int = ZIP_BOMB_RATIO_FLOOR_BYTES,
    max_compression_ratio: int = ZIP_BOMB_MAX_COMPRESSION_RATIO,
) -> int:
    """Extract one zip archive safely into `extract_dir` (thread-safe when `path_locks` is shared)."""

    def _check_stop() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise SyncCancelledError("Sync run cancelled by user during zip extraction.")
        if abort_event is not None and abort_event.is_set():
            raise ExtractionError("Aborted extraction due to pipeline failure.")

    _check_stop()
    if not zpath.exists():
        raise ExtractionError(f"Zip archive not found: {zpath}")

    extract_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = extract_dir.resolve()
    compressed_size = zpath.stat().st_size
    budget = byte_budget or ExtractionByteBudget.from_target_dir(
        extract_dir, max_bytes=max_extract_bytes
    )
    logger.info("Extracting %s -> %s", zpath.name, extract_dir)

    if is_tar_gz_archive(zpath):
        return _extract_single_tgz(
            zpath,
            extract_dir,
            resolved_root=resolved_root,
            compressed_size=compressed_size,
            budget=budget,
            check_part_disk_space=check_part_disk_space,
            path_locks=path_locks,
            check_stop=_check_stop,
            progress=progress,
            ratio_floor_bytes=ratio_floor_bytes,
            max_compression_ratio=max_compression_ratio,
        )

    extracted_bytes = 0
    last_reported_bytes = 0

    try:
        with zipfile.ZipFile(zpath, "r") as zf:
            members = zf.infolist()
            part_uncompressed = sum(max(0, m.file_size) for m in members)

            _check_compression_ratio(
                part_uncompressed,
                compressed_size,
                zpath,
                ratio_floor_bytes=ratio_floor_bytes,
                max_ratio=max_compression_ratio,
            )

            if check_part_disk_space and part_uncompressed > 0:
                check_path = extract_dir
                while not check_path.exists() and check_path.parent != check_path:
                    check_path = check_path.parent
                available = shutil.disk_usage(check_path).free
                part_required = int(part_uncompressed * 1.1)
                if available < part_required:
                    raise InsufficientDiskSpaceError(
                        f"Insufficient disk space in {check_path} while extracting {zpath.name}: "
                        f"need ~{_format_bytes(part_required)} "
                        f"(uncompressed={_format_bytes(part_uncompressed)}), "
                        f"available={_format_bytes(available)}"
                    )

            if progress is not None:
                progress.update_stage_part(
                    "extracting",
                    zpath.name,
                    bytes_done=0,
                    bytes_total=part_uncompressed,
                    active=True,
                )

            for member in members:
                _check_stop()
                member_path = _validate_zip_member(member, resolved_root, zpath)

                if member.is_dir():
                    member_path.mkdir(parents=True, exist_ok=True)
                    continue

                member_path.parent.mkdir(parents=True, exist_ok=True)
                lock = (
                    path_locks[hash(member_path) % len(path_locks)]
                    if path_locks
                    else None
                )
                declared_size = max(0, int(member.file_size))

                def _write_member() -> None:
                    nonlocal extracted_bytes, last_reported_bytes
                    member_bytes = 0
                    try:
                        with zf.open(member, "r") as src, open(member_path, "wb") as dst:
                            while True:
                                _check_stop()
                                read_size = min(
                                    EXTRACT_CHUNK_BYTES,
                                    (declared_size - member_bytes) + 1,
                                )
                                chunk = src.read(read_size)
                                if not chunk:
                                    break
                                chunk_len = len(chunk)
                                member_bytes += chunk_len
                                if member_bytes > declared_size:
                                    raise ExtractionError(
                                        f"Zip member {member.filename!r} in {zpath.name} exceeded "
                                        f"declared size ({_format_bytes(member_bytes)} > "
                                        f"{_format_bytes(declared_size)})"
                                    )
                                extracted_bytes += chunk_len
                                _check_compression_ratio(
                                    extracted_bytes,
                                    compressed_size,
                                    zpath,
                                    ratio_floor_bytes=ratio_floor_bytes,
                                    max_ratio=max_compression_ratio,
                                )
                                budget.consume(chunk_len, zpath=zpath)
                                dst.write(chunk)
                                if progress is not None and (
                                    extracted_bytes - last_reported_bytes >= 2 * 1024 * 1024
                                ):
                                    last_reported_bytes = extracted_bytes
                                    progress.update_stage_part(
                                        "extracting",
                                        zpath.name,
                                        bytes_done=extracted_bytes,
                                        bytes_total=part_uncompressed,
                                        active=True,
                                    )
                    except BaseException:
                        try:
                            member_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise

                if lock is not None:
                    with lock:
                        _write_member()
                else:
                    _write_member()

        if progress is not None:
            progress.update_stage_part(
                "extracting",
                zpath.name,
                bytes_done=part_uncompressed if part_uncompressed > 0 else extracted_bytes,
                bytes_total=part_uncompressed if part_uncompressed > 0 else extracted_bytes,
                active=False,
                completed=True,
            )
    except zipfile.BadZipFile as exc:
        raise ExtractionError(f"Failed to extract {zpath}: {exc}") from exc

    return extracted_bytes


def _extract_single_tgz(
    apath: Path,
    extract_dir: Path,
    *,
    resolved_root: Path,
    compressed_size: int,
    budget: ExtractionByteBudget,
    check_part_disk_space: bool,
    path_locks: Optional[list[threading.Lock]],
    check_stop: Callable[[], None],
    progress: Optional[RunProgressTracker],
    ratio_floor_bytes: int,
    max_compression_ratio: int,
) -> int:
    """Stream-extract one gzip-compressed tar archive (.tgz / .tar.gz) with full safety checks."""
    _validate_gzip_header(apath)
    estimated_uncompressed = int(compressed_size * TGZ_UNCOMPRESSED_ESTIMATE_RATIO)

    if check_part_disk_space and estimated_uncompressed > 0:
        available = _available_disk_bytes(extract_dir)
        part_required = int(estimated_uncompressed * 1.1)
        if available < part_required:
            raise InsufficientDiskSpaceError(
                f"Insufficient disk space in {extract_dir} while extracting {apath.name}: "
                f"need ~{_format_bytes(part_required)} "
                f"(estimated_uncompressed={_format_bytes(estimated_uncompressed)}), "
                f"available={_format_bytes(available)}"
            )

    if progress is not None:
        progress.update_stage_part(
            "extracting",
            apath.name,
            bytes_done=0,
            bytes_total=estimated_uncompressed,
            active=True,
        )

    extracted_bytes = 0
    last_reported_bytes = 0

    try:
        with tarfile.open(apath, "r:gz") as tf:
            for member in tf:
                check_stop()
                member_path = _validate_tar_member(member, resolved_root, apath)

                if member.isdir():
                    member_path.mkdir(parents=True, exist_ok=True)
                    continue

                member_path.parent.mkdir(parents=True, exist_ok=True)
                lock = (
                    path_locks[hash(member_path) % len(path_locks)]
                    if path_locks
                    else None
                )
                declared_size = max(0, int(member.size))
                _check_compression_ratio(
                    extracted_bytes + declared_size,
                    compressed_size,
                    apath,
                    ratio_floor_bytes=ratio_floor_bytes,
                    max_ratio=max_compression_ratio,
                )

                def _write_tar_member() -> None:
                    nonlocal extracted_bytes, last_reported_bytes
                    member_bytes = 0
                    src = tf.extractfile(member)
                    if src is None:
                        raise ExtractionError(
                            f"Could not extract tar member {member.name!r} from {apath.name}"
                        )
                    try:
                        with src, open(member_path, "wb") as dst:
                            while True:
                                check_stop()
                                read_size = min(
                                    EXTRACT_CHUNK_BYTES,
                                    (declared_size - member_bytes) + 1,
                                )
                                chunk = src.read(read_size)
                                if not chunk:
                                    break
                                chunk_len = len(chunk)
                                member_bytes += chunk_len
                                if member_bytes > declared_size:
                                    raise ExtractionError(
                                        f"Tar member {member.name!r} in {apath.name} exceeded "
                                        f"declared size ({_format_bytes(member_bytes)} > "
                                        f"{_format_bytes(declared_size)})"
                                    )
                                extracted_bytes += chunk_len
                                _check_compression_ratio(
                                    extracted_bytes,
                                    compressed_size,
                                    apath,
                                    ratio_floor_bytes=ratio_floor_bytes,
                                    max_ratio=max_compression_ratio,
                                )
                                budget.consume(chunk_len, zpath=apath)
                                dst.write(chunk)
                                if progress is not None and (
                                    extracted_bytes - last_reported_bytes >= 2 * 1024 * 1024
                                ):
                                    last_reported_bytes = extracted_bytes
                                    progress.update_stage_part(
                                        "extracting",
                                        apath.name,
                                        bytes_done=extracted_bytes,
                                        bytes_total=max(estimated_uncompressed, extracted_bytes),
                                        active=True,
                                    )
                    except BaseException:
                        try:
                            member_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise

                if lock is not None:
                    with lock:
                        _write_tar_member()
                else:
                    _write_tar_member()

        if progress is not None:
            final_total = max(estimated_uncompressed, extracted_bytes)
            progress.update_stage_part(
                "extracting",
                apath.name,
                bytes_done=final_total,
                bytes_total=final_total,
                active=False,
                completed=True,
            )
    except (tarfile.TarError, EOFError, OSError) as exc:
        if isinstance(exc, (ExtractionError, InsufficientDiskSpaceError, SyncCancelledError)):
            raise
        raise ExtractionError(f"Failed to extract {apath}: {exc}") from exc

    return extracted_bytes


def extract_batch_zips(
    zip_paths: list[Path],
    extract_dir: Path,
    *,
    disk_space_multiplier: float = 2.5,
    max_workers: int = 1,
    cancel_event: Optional[threading.Event] = None,
    progress: Optional[RunProgressTracker] = None,
    thread_name_prefix: Optional[str] = None,
    max_extract_bytes: Optional[int] = None,
) -> Path:
    """Extract all zip parts of a Takeout batch into one unified working directory."""
    extract_dir.mkdir(parents=True, exist_ok=True)
    check_staging_disk_space(zip_paths, extract_dir, multiplier=disk_space_multiplier)
    budget = ExtractionByteBudget.from_target_dir(extract_dir, max_bytes=max_extract_bytes)

    if progress is not None:
        parts_info: list[tuple[str, int]] = []
        for zpath in zip_paths:
            part_uncompressed = 0
            if is_tar_gz_archive(zpath):
                part_uncompressed = (
                    int(zpath.stat().st_size * TGZ_UNCOMPRESSED_ESTIMATE_RATIO)
                    if zpath.exists()
                    else 0
                )
            else:
                try:
                    with zipfile.ZipFile(zpath, "r") as zf:
                        part_uncompressed = sum(max(0, info.file_size) for info in zf.infolist())
                except zipfile.BadZipFile:
                    part_uncompressed = zpath.stat().st_size if zpath.exists() else 0
            parts_info.append((zpath.name, part_uncompressed))
        progress.begin_pipeline_transfer(
            parts=parts_info,
            has_downloads=False,
            has_extraction=True,
            detail=f"Extracting {len(zip_paths)} archive(s)...",
        )

    worker_count = max(1, min(int(max_workers), len(zip_paths))) if zip_paths else 1
    if worker_count == 1:
        for zpath in zip_paths:
            extract_single_zip(
                zpath,
                extract_dir,
                check_part_disk_space=False,
                cancel_event=cancel_event,
                progress=progress,
                byte_budget=budget,
            )
    else:
        path_locks = [threading.Lock() for _ in range(256)]
        abort_event = threading.Event()
        first_error: Optional[BaseException] = None
        prefix = thread_name_prefix or "sync-ext"
        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix=prefix) as pool:
            future_map = {
                pool.submit(
                    extract_single_zip,
                    zpath,
                    extract_dir,
                    check_part_disk_space=False,
                    path_locks=path_locks,
                    cancel_event=cancel_event,
                    abort_event=abort_event,
                    progress=progress,
                    byte_budget=budget,
                ): zpath
                for zpath in zip_paths
            }
            for fut in as_completed(future_map):
                try:
                    fut.result()
                except CancelledError:
                    continue
                except BaseException as exc:
                    abort_event.set()
                    if first_error is None or isinstance(exc, SyncCancelledError):
                        first_error = exc
                    for other in future_map:
                        other.cancel()

        if cancel_event is not None and cancel_event.is_set():
            raise SyncCancelledError("Sync run cancelled by user during zip extraction.")
        if first_error is not None:
            raise first_error

    if progress is not None:
        progress.complete_stage("extracting")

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
