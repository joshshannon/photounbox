"""Online SQLite hot backup and retention management for PhotoUnbox."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Optional

from .organizer import apply_ownership

logger = logging.getLogger(__name__)

BACKUP_PREFIX = "photounbox-sync-"
BACKUP_GLOB = "photounbox-sync-*.db"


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
    puid: Optional[int] = None,
    pgid: Optional[int] = None,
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
    apply_ownership(dest_path, puid, pgid)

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
