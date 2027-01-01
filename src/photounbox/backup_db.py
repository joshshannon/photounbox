"""Online SQLite hot backup and retention management for PhotoUnbox."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from typing import Any, Optional

logger = logging.getLogger(__name__)

BACKUP_PREFIX = "photounbox-sync-"
BACKUP_GLOB = "photounbox-sync-*.db"
PRE_RESTORE_PREFIX = "pre-restore-sync-"
SQLITE_HEADER_MAGIC = b"SQLite format 3\x00"
REQUIRED_PHOTOUNBOX_TABLES: frozenset[str] = frozenset({"accounts", "media_files", "sync_runs"})


class BackupIntegrityError(RuntimeError):
    """Raised when a SQLite backup fails integrity or schema verification."""


@dataclass(frozen=True)
class RestoreResult:
    """Result of restoring a SQLite backup over /data/sync.db."""

    source_path: Path
    target_path: Path
    size_bytes: int
    safety_backup_path: Optional[Path]
    removed_sidecars: tuple[str, ...]
    dry_run: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_path": str(self.source_path),
            "target_path": str(self.target_path),
            "size_bytes": self.size_bytes,
            "safety_backup_path": str(self.safety_backup_path) if self.safety_backup_path else None,
            "removed_sidecars": list(self.removed_sidecars),
            "dry_run": self.dry_run,
        }


def verify_sqlite_integrity(
    db_path: Path,
    *,
    require_photounbox_schema: bool = False,
) -> None:
    """Verify a SQLite file has a valid header, passes PRAGMA integrity_check, and optionally has PhotoUnbox tables."""
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite file not found at {db_path}")

    try:
        with open(db_path, "rb") as fh:
            header = fh.read(len(SQLITE_HEADER_MAGIC))
    except OSError as exc:
        raise BackupIntegrityError(f"Could not read SQLite file {db_path}: {exc}") from exc

    if header != SQLITE_HEADER_MAGIC:
        raise BackupIntegrityError(f"File {db_path} is not a valid SQLite 3 database.")

    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30.0)
        rows = conn.execute("PRAGMA integrity_check;").fetchall()
        if rows != [("ok",)]:
            details = "; ".join(str(row[0]) for row in rows[:5]) or "unknown error"
            raise BackupIntegrityError(
                f"SQLite integrity check failed for {db_path}: {details}"
            )
        if require_photounbox_schema:
            tables = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table';"
                ).fetchall()
            }
            missing = sorted(REQUIRED_PHOTOUNBOX_TABLES - tables)
            if missing:
                raise BackupIntegrityError(
                    f"SQLite file {db_path} is missing required PhotoUnbox table(s): {', '.join(missing)}"
                )
    except BackupIntegrityError:
        raise
    except sqlite3.Error as exc:
        raise BackupIntegrityError(
            f"SQLite integrity check failed for {db_path}: {exc}"
        ) from exc
    finally:
        if conn is not None:
            conn.close()


@dataclass(frozen=True)
class BackupInfo:
    """Metadata describing a single SQLite backup file."""

    filename: str
    path: Path
    size_bytes: int
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class BackupResult:
    """Result of a hot backup + retention pass."""

    backup: BackupInfo
    pruned_count: int


def create_hot_sqlite_copy(db_path: Path, dest_path: Path) -> Path:
    """Create a self-contained, consistent SQLite snapshot using SQLite's online backup API.

    Safe to call while PhotoUnbox is actively running in WAL mode; writes to a temporary file
    and atomically moves into `dest_path`.
    """
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite database not found at {db_path}")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".photounbox-backup-",
        suffix=".db.tmp",
        dir=str(dest_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)

    src_conn: Optional[sqlite3.Connection] = None
    dst_conn: Optional[sqlite3.Connection] = None
    try:
        src_conn = sqlite3.connect(str(db_path), timeout=30.0)
        dst_conn = sqlite3.connect(str(tmp_path), timeout=30.0)
        src_conn.backup(dst_conn)
        dst_conn.commit()
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()

    try:
        verify_sqlite_integrity(tmp_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, dest_path)
    return dest_path


def list_db_backups(backup_dir: Path) -> list[BackupInfo]:
    """List existing PhotoUnbox SQLite backups sorted newest-first."""
    if not backup_dir.is_dir():
        return []
    entries: list[tuple[float, str, BackupInfo]] = []
    for path in backup_dir.glob(BACKUP_GLOB):
        if not path.is_file():
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        created_iso = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
        entries.append(
            (
                st.st_mtime,
                path.name,
                BackupInfo(
                    filename=path.name,
                    path=path,
                    size_bytes=st.st_size,
                    created_at=created_iso,
                ),
            )
        )
    entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in entries]


def prune_old_backups(backup_dir: Path, retention_count: int) -> int:
    """Keep only the newest `retention_count` backups (0 disables pruning)."""
    if retention_count <= 0 or not backup_dir.is_dir():
        return 0
    existing = list_db_backups(backup_dir)
    to_remove = existing[retention_count:]
    deleted = 0
    for info in to_remove:
        try:
            info.path.unlink(missing_ok=True)
            deleted += 1
        except OSError as exc:
            logger.warning("Could not prune old backup %s: %s", info.path, exc)
    return deleted


def create_db_backup(
    db_path: Path,
    backup_dir: Path,
    *,
    retention_count: int = 7,
    now: Optional[datetime] = None,
) -> BackupResult:
    """Create a timestamped hot backup in `backup_dir` and prune backups beyond `retention_count`."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = now if now is not None else datetime.now(timezone.utc)
    stamp = ts.strftime("%Y%m%d-%H%M%S")
    dest_path = backup_dir / f"{BACKUP_PREFIX}{stamp}.db"
    suffix = 1
    while dest_path.exists():
        dest_path = backup_dir / f"{BACKUP_PREFIX}{stamp}-{suffix:02d}.db"
        suffix += 1

    create_hot_sqlite_copy(db_path, dest_path)

    st = dest_path.stat()
    info = BackupInfo(
        filename=dest_path.name,
        path=dest_path,
        size_bytes=st.st_size,
        created_at=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
    )
    pruned = prune_old_backups(backup_dir, retention_count)
    logger.info(
        "Created SQLite database backup %s (%d bytes; pruned %d old backup(s), retention=%d)",
        dest_path,
        info.size_bytes,
        pruned,
        retention_count,
    )
    return BackupResult(backup=info, pruned_count=pruned)


def is_valid_backup_filename(filename: str) -> bool:
    """Return True if `filename` is a strict PhotoUnbox backup basename (`photounbox-sync-*.db`)."""
    if not filename or "/" in filename or "\\" in filename or "\x00" in filename or ".." in filename:
        return False
    return (
        filename.startswith(BACKUP_PREFIX)
        and filename.endswith(".db")
        and len(filename) > len(BACKUP_PREFIX) + 3
    )


def delete_db_backup(backup_dir: Path, filename: str) -> Path:
    """Delete a stored PhotoUnbox SQLite backup file from `backup_dir`."""
    if not is_valid_backup_filename(filename):
        raise ValueError("Invalid backup filename")
    candidate = backup_dir / filename
    if candidate.is_symlink():
        raise ValueError("Refusing to delete symlink backup path")
    resolved_dir = backup_dir.resolve()
    resolved_target = candidate.resolve()
    try:
        resolved_target.relative_to(resolved_dir)
    except ValueError as exc:
        raise ValueError("Backup path escapes backup directory") from exc
    if not resolved_target.is_file():
        raise FileNotFoundError(f"Backup file not found: {filename}")
    resolved_target.unlink()
    logger.info("Deleted SQLite database backup %s", resolved_target)
    return resolved_target


def resolve_backup_source(
    backup_arg: Optional[str],
    backup_dir: Path,
    *,
    use_latest: bool = False,
) -> Path:
    """Resolve a user-supplied backup path/filename or `--latest` into a concrete backup file Path."""
    if use_latest and backup_arg:
        raise ValueError("Specify either a backup path/filename or --latest, not both.")
    if use_latest:
        existing = list_db_backups(backup_dir)
        if not existing:
            raise FileNotFoundError(f"No PhotoUnbox backups found in {backup_dir}.")
        return existing[0].path
    if not backup_arg or not backup_arg.strip():
        raise ValueError("Provide a backup file path/filename or pass --latest.")

    raw = Path(backup_arg.strip())
    if raw.is_file():
        return raw
    candidate = backup_dir / raw.name if raw.parent == Path(".") else backup_dir / raw
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"Backup file not found: {backup_arg}")


def restore_db_backup(
    source_path: Path,
    db_path: Path,
    *,
    backup_dir: Optional[Path] = None,
    create_safety_backup: bool = True,
    dry_run: bool = False,
    now: Optional[datetime] = None,
) -> RestoreResult:
    """Verify a SQLite backup and atomically restore it over `db_path`, clearing WAL/SHM sidecars."""
    if not source_path.is_file():
        raise FileNotFoundError(f"Backup file not found at {source_path}")
    if db_path.exists() and source_path.resolve() == db_path.resolve():
        raise ValueError("Source backup path cannot be the live sync.db path.")

    verify_sqlite_integrity(source_path, require_photounbox_schema=True)
    size_bytes = source_path.stat().st_size

    sidecars = (Path(f"{db_path}-wal"), Path(f"{db_path}-shm"))
    existing_sidecars = tuple(p.name for p in sidecars if p.exists())

    if dry_run:
        return RestoreResult(
            source_path=source_path,
            target_path=db_path,
            size_bytes=size_bytes,
            safety_backup_path=None,
            removed_sidecars=existing_sidecars,
            dry_run=True,
        )

    db_path.parent.mkdir(parents=True, exist_ok=True)

    safety_path: Optional[Path] = None
    if create_safety_backup and db_path.is_file():
        ts = now if now is not None else datetime.now(timezone.utc)
        stamp = ts.strftime("%Y%m%d-%H%M%S")
        safety_dir = backup_dir if backup_dir is not None else db_path.parent
        safety_dir.mkdir(parents=True, exist_ok=True)
        candidate = safety_dir / f"{PRE_RESTORE_PREFIX}{stamp}.db"
        suffix = 1
        while candidate.exists():
            candidate = safety_dir / f"{PRE_RESTORE_PREFIX}{stamp}-{suffix:02d}.db"
            suffix += 1
        try:
            create_hot_sqlite_copy(db_path, candidate)
        except Exception as exc:
            logger.warning(
                "Could not hot-copy existing DB before restore (%s); copying raw file to %s",
                exc,
                candidate,
            )
            shutil.copy2(db_path, candidate)
            try:
                os.chmod(candidate, 0o600)
            except OSError:
                pass
        safety_path = candidate

    fd, tmp_name = tempfile.mkstemp(
        prefix=".photounbox-restore-",
        suffix=".db.tmp",
        dir=str(db_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(source_path, tmp_path)
        verify_sqlite_integrity(tmp_path, require_photounbox_schema=True)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        removed: list[str] = []
        for sidecar in sidecars:
            if sidecar.exists():
                sidecar.unlink(missing_ok=True)
                removed.append(sidecar.name)
        os.replace(tmp_path, db_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass

    logger.info(
        "Restored SQLite database %s from %s (%d bytes; safety_backup=%s; removed_sidecars=%s)",
        db_path,
        source_path,
        size_bytes,
        safety_path,
        removed,
    )
    return RestoreResult(
        source_path=source_path,
        target_path=db_path,
        size_bytes=size_bytes,
        safety_backup_path=safety_path,
        removed_sidecars=tuple(removed),
        dry_run=False,
    )
