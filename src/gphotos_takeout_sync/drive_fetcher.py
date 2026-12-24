"""Google Drive fetching via rclone (OAuth 2.0) and local-inbox fallback."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import subprocess
from typing import Optional

from .config import AccountConfig, AppConfig

logger = logging.getLogger(__name__)

# Matches Google Takeout zip naming:
#   takeout-20260301T080015Z-001.zip
#   takeout-20260301T080015Z-3-001.zip
TAKEOUT_ZIP_RE = re.compile(
    r"^(takeout-\d{8}T\d{6}Z(?:-\d+)?)-(\d+)\.zip$",
    re.IGNORECASE,
)


class DriveFetchError(RuntimeError):
    """Raised when an rclone operation fails for an account."""


@dataclass(frozen=True)
class RemoteZipFile:
    """Metadata for a single .zip object on a Google Drive remote."""

    name: str
    remote_rel_path: str
    size: int
    mod_time: Optional[datetime]
    part_num: Optional[int]


@dataclass
class ExportBatch:
    """A grouped Takeout export (possibly multi-part) ready to download or extract."""

    account: str
    batch_id: str
    source: str  # "drive" or "local"
    local_zips: list[Path] = field(default_factory=list)
    remote_account: Optional[AccountConfig] = None
    remote_files: list[RemoteZipFile] = field(default_factory=list)

    @property
    def is_from_drive(self) -> bool:
        return self.source == "drive"


def parse_takeout_zip_name(filename: str) -> tuple[str, Optional[int]]:
    """Extract (batch_id, part_number) from a Takeout zip filename.

    Non-Takeout zip names return (stem, None) and are treated as single-part batches.
    """
    match = TAKEOUT_ZIP_RE.match(filename)
    if match:
        return match.group(1), int(match.group(2))
    return Path(filename).stem, None


def _parse_iso_time(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parts_are_contiguous(part_nums: list[Optional[int]]) -> bool:
    """Verify multi-part Takeout exports start at part 1 with no missing gaps."""
    numbered = [p for p in part_nums if p is not None]
    if not numbered:
        return True
    unique_sorted = sorted(set(numbered))
    if len(unique_sorted) != len(numbered):
        return False
    return unique_sorted == list(range(1, len(unique_sorted) + 1))


class RcloneDriveFetcher:
    """Fetches and cleans up Takeout zip batches from Google Drive via rclone."""

    def __init__(self, config: AppConfig, rclone_bin: str = "rclone") -> None:
        self.config = config
        self.rclone_bin = rclone_bin

    def _base_cmd(self) -> list[str]:
        return [
            self.rclone_bin,
            "--config",
            str(self.config.rclone_config_path),
        ]

    def _run_rclone(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        cmd = self._base_cmd() + args
        logger.debug("Running rclone: %s", " ".join(cmd))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise DriveFetchError(f"rclone binary not found: {self.rclone_bin}") from exc

        if proc.returncode != 0:
            stderr = (proc.stderr or "").strip()
            raise DriveFetchError(
                f"rclone failed (exit {proc.returncode}): {stderr or proc.stdout.strip()}"
            )
        return proc

    def list_batches(
        self,
        account: AccountConfig,
        *,
        now_utc: Optional[datetime] = None,
    ) -> list[ExportBatch]:
        """List complete, settled Takeout zip batches on the account's Drive remote."""
        if not self.config.rclone_config_path.exists():
            raise DriveFetchError(
                f"rclone config not found at {self.config.rclone_config_path}"
            )

        remote_target = f"{account.remote}:{account.path.strip('/')}"
        proc = self._run_rclone(
            ["lsjson", "--files-only", "--no-mimetype", remote_target]
        )

        try:
            entries = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError as exc:
            raise DriveFetchError(
                f"Invalid JSON from rclone lsjson for account {account.name}: {exc}"
            ) from exc

        grouped: dict[str, list[RemoteZipFile]] = {}
        for item in entries:
            if item.get("IsDir"):
                continue
            name = str(item.get("Name", ""))
            if not name.lower().endswith(".zip"):
                continue
            batch_id, part_num = parse_takeout_zip_name(name)
            rel_path = str(item.get("Path", name))
            size = int(item.get("Size", -1))
            mod_time = _parse_iso_time(item.get("ModTime"))
            grouped.setdefault(batch_id, []).append(
                RemoteZipFile(
                    name=name,
                    remote_rel_path=rel_path,
                    size=size,
                    mod_time=mod_time,
                    part_num=part_num,
                )
            )

        now = now_utc or datetime.now(timezone.utc)
        settle = self.config.drive_settle_seconds
        batches: list[ExportBatch] = []

        for batch_id in sorted(grouped.keys()):
            files = sorted(
                grouped[batch_id],
                key=lambda f: (f.part_num if f.part_num is not None else 0, f.name),
            )
            if not _parts_are_contiguous([f.part_num for f in files]):
                logger.warning(
                    "Deferring incomplete multi-part batch (%s, %s): found parts %s",
                    account.name,
                    batch_id,
                    [f.part_num for f in files],
                )
                continue

            if settle > 0:
                mod_times = [f.mod_time for f in files if f.mod_time is not None]
                if mod_times:
                    newest = max(mod_times)
                    age_sec = (now - newest).total_seconds()
                    if age_sec < settle:
                        logger.info(
                            "Deferring batch (%s, %s): newest part modified %.0fs ago (< settle %ds)",
                            account.name,
                            batch_id,
                            age_sec,
                            settle,
                        )
                        continue

            batches.append(
                ExportBatch(
                    account=account.name,
                    batch_id=batch_id,
                    source="drive",
                    remote_account=account,
                    remote_files=files,
                )
            )

        return batches

    def download_batch(self, batch: ExportBatch) -> list[Path]:
        """Download ALL parts of a Drive export batch into /staging/<account>/<batch_id>/."""
        if not batch.remote_account or not batch.remote_files:
            raise DriveFetchError(f"Batch ({batch.account}, {batch.batch_id}) has no remote files")

        dest_dir = self.config.staging_dir / batch.account / batch.batch_id
        dest_dir.mkdir(parents=True, exist_ok=True)

        remote_prefix = batch.remote_account.path.strip("/")
        downloaded: list[Path] = []
        for rf in batch.remote_files:
            remote_full = (
                f"{batch.remote_account.remote}:{remote_prefix}/{rf.remote_rel_path}"
                if remote_prefix
                else f"{batch.remote_account.remote}:{rf.remote_rel_path}"
            )
            local_path = dest_dir / rf.name
            if local_path.exists() and rf.size >= 0 and local_path.stat().st_size == rf.size:
                logger.info(
                    "Reusing already-staged zip %s (%d bytes)", local_path, rf.size
                )
            else:
                logger.info(
                    "Downloading %s -> %s", remote_full, local_path
                )
                self._run_rclone(["copyto", remote_full, str(local_path)])

            if not local_path.exists():
                raise DriveFetchError(f"Expected downloaded zip missing: {local_path}")
            if rf.size >= 0 and local_path.stat().st_size != rf.size:
                raise DriveFetchError(
                    f"Size mismatch for {local_path}: expected {rf.size}, got {local_path.stat().st_size}"
                )
            downloaded.append(local_path)

        batch.local_zips = downloaded
        return downloaded

    def delete_remote_batch(self, batch: ExportBatch) -> None:
        """Delete all remote zips belonging to a completed Drive batch."""
        if not batch.remote_account or not batch.remote_files:
            return
        remote_prefix = batch.remote_account.path.strip("/")
        for rf in batch.remote_files:
            remote_full = (
                f"{batch.remote_account.remote}:{remote_prefix}/{rf.remote_rel_path}"
                if remote_prefix
                else f"{batch.remote_account.remote}:{rf.remote_rel_path}"
            )
            logger.info("Deleting processed archive from Drive: %s", remote_full)
            self._run_rclone(["deletefile", remote_full])


def discover_local_inbox_batches(
    staging_dir: Path,
    *,
    account_filter: Optional[str] = None,
    exclude_keys: Optional[set[tuple[str, str]]] = None,
) -> list[ExportBatch]:
    """Discover manually dropped .zip archives in /staging for local-inbox fallback mode.

    Supported layouts inside staging_dir:
      - /staging/*.zip                     -> account="local"
      - /staging/<account>/*.zip           -> account=<account>
      - /staging/<account>/<batch_id>/*.zip -> account=<account>, batch_id=<batch_id>
    """
    if not staging_dir.exists():
        return []

    excluded = exclude_keys or set()
    grouped: dict[tuple[str, str], list[tuple[Optional[int], Path]]] = {}

    def _add_zip(account_name: str, zip_path: Path, explicit_batch: Optional[str] = None) -> None:
        if account_filter and account_name != account_filter:
            return
        parsed_batch, part_num = parse_takeout_zip_name(zip_path.name)
        batch_id = explicit_batch or parsed_batch
        if (account_name, batch_id) in excluded:
            return
        grouped.setdefault((account_name, batch_id), []).append((part_num, zip_path))

    for child in sorted(staging_dir.iterdir()):
        if child.name.startswith(".") or child.name.startswith("_work"):
            continue
        if child.is_file() and child.suffix.lower() == ".zip":
            _add_zip("local", child)
        elif child.is_dir():
            account_name = child.name
            for sub in sorted(child.iterdir()):
                if sub.name.startswith(".") or sub.name.startswith("_work"):
                    continue
                if sub.is_file() and sub.suffix.lower() == ".zip":
                    _add_zip(account_name, sub)
                elif sub.is_dir():
                    for grand in sorted(sub.iterdir()):
                        if grand.is_file() and grand.suffix.lower() == ".zip":
                            _add_zip(account_name, grand, explicit_batch=sub.name)

    batches: list[ExportBatch] = []
    for (account_name, batch_id), items in sorted(grouped.items()):
        part_nums = [p for p, _ in items]
        if not _parts_are_contiguous(part_nums):
            logger.warning(
                "Skipping incomplete local multi-part batch (%s, %s): parts %s",
                account_name,
                batch_id,
                part_nums,
            )
            continue
        sorted_paths = [
            p for _, p in sorted(items, key=lambda x: (x[0] if x[0] is not None else 0, x[1].name))
        ]
        batches.append(
            ExportBatch(
                account=account_name,
                batch_id=batch_id,
                source="local",
                local_zips=sorted_paths,
            )
        )

    return batches
