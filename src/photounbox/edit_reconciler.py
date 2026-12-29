"""Retroactive Google Photos edit & Pixel Portrait reconciliation for existing libraries."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from .config import AppConfig
from .dedupe_db import DedupeDB, MediaRecord
from .exif_writer import ExifToolError, ExifToolWrapper
from .extractor import is_phash_eligible_image
from .organizer import (
    atomic_move_file,
    cleanup_empty_dirs,
    resolve_destination_path,
    resolve_quarantine_path,
)
from .phash_matcher import hamming_distance
from .pipeline import compute_sha256
from .takeout_matcher import parse_edit_lineage

logger = logging.getLogger(__name__)

MAX_SAMPLE_ACTIONS = 25


@dataclass
class EditReconcileSummary:
    """Structured summary returned by reconcile_existing_edits()."""

    dry_run: bool
    edit_policy: str
    groups_matched: int = 0
    lineage_backfilled: int = 0
    edits_promoted_from_quarantine: int = 0
    photos_originals_removed: int = 0
    photos_originals_quarantined: int = 0
    dupes_originals_cleared: int = 0
    dupes_tagged_as_edit: int = 0
    metadata_rescued: int = 0
    errors: int = 0
    sample_actions: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total_actions(self) -> int:
        return (
            self.edits_promoted_from_quarantine
            + self.photos_originals_removed
            + self.photos_originals_quarantined
            + self.dupes_originals_cleared
            + self.dupes_tagged_as_edit
        )

    def add_sample(
        self,
        *,
        action: str,
        account: str,
        winner_filename: str,
        loser_filename: str,
        loser_status: str,
    ) -> None:
        if len(self.sample_actions) < MAX_SAMPLE_ACTIONS:
            self.sample_actions.append(
                {
                    "action": action,
                    "account": account,
                    "winner_filename": winner_filename,
                    "loser_filename": loser_filename,
                    "loser_status": loser_status,
                }
            )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["total_actions"] = self.total_actions
        return data


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _record_local_datetime(rec: MediaRecord, tz: ZoneInfo) -> Optional[datetime]:
    if rec.capture_date:
        try:
            dt = datetime.fromisoformat(rec.capture_date)
            if dt.tzinfo is not None:
                return dt.astimezone(tz)
            return dt.replace(tzinfo=tz)
        except ValueError:
            pass
    if rec.capture_epoch is not None:
        return datetime.fromtimestamp(rec.capture_epoch, tz=timezone.utc).astimezone(tz)
    return None


def _evict_thumb_cache(data_dir: Path, record_id: Optional[int]) -> None:
    if record_id is None:
        return
    thumb_cache_dir = data_dir / ".thumb_cache"
    if not thumb_cache_dir.is_dir():
        return
    for cached in thumb_cache_dir.glob(f"{record_id}_*.jpg"):
        try:
            cached.unlink(missing_ok=True)
        except OSError:
            pass


def _safe_hamming(rec_a: MediaRecord, rec_b: MediaRecord) -> Optional[int]:
    if not rec_a.phash or not rec_b.phash:
        return None
    try:
        return hamming_distance(rec_a.phash, rec_b.phash)
    except ValueError:
        return None


def _can_link_lineage(
    a: MediaRecord,
    b: MediaRecord,
    *,
    window_seconds: int,
    phash_threshold: int,
) -> bool:
    """Return True if two same-account eligible records form a valid edit/original pair."""
    if a.source_account != b.source_account:
        return False
    if a.edit_rank == b.edit_rank:
        return False
    if not a.base_stem or a.base_stem != b.base_stem:
        return False
    if a.capture_epoch is not None and b.capture_epoch is not None:
        return abs(a.capture_epoch - b.capture_epoch) <= window_seconds
    dist = _safe_hamming(a, b)
    return dist is not None and dist <= phash_threshold


def reconcile_existing_edits(
    config: AppConfig,
    *,
    dry_run: bool = False,
    exiftool: Optional[ExifToolWrapper] = None,
) -> EditReconcileSummary:
    """Scan existing active & quarantined records in sync.db and reconcile Google Photos edits.

    Operates strictly within the same `source_account` and respects `config.edit_policy`:
    - `prefer_skip`: promotes higher-rank edits to /photos/, removes superseded originals from
      /photos/ and /dupes_review/, and records them as `status='superseded'` so future exports skip them.
    - `prefer_quarantine`: promotes higher-rank edits to /photos/, moves superseded originals to
      /dupes_review/ tagged `match_reason='google_edit'`.
    - `keep_both`: backfills lineage columns only without moving or deleting files.
    """
    summary = EditReconcileSummary(dry_run=dry_run, edit_policy=config.edit_policy)
    if not config.db_path.exists():
        return summary

    owns_tool = exiftool is None
    tool = exiftool or ExifToolWrapper()
    tz = config.get_zoneinfo()
    window_sec = config.phash_window_hours * 3600

    try:
        return _reconcile_existing_edits_with_tool(
            config=config,
            summary=summary,
            tool=tool,
            tz=tz,
            window_sec=window_sec,
            dry_run=dry_run,
        )
    finally:
        if owns_tool:
            tool.close()


def _reconcile_existing_edits_with_tool(
    *,
    config: AppConfig,
    summary: EditReconcileSummary,
    tool: ExifToolWrapper,
    tz: ZoneInfo,
    window_sec: int,
    dry_run: bool,
) -> EditReconcileSummary:

    with DedupeDB(config.db_path) as db:
        all_rows = db.list_reconcile_candidates()
        if not all_rows:
            return summary

        eligible_by_id: dict[int, MediaRecord] = {}
        for rec in all_rows:
            if rec.id is None:
                continue
            lin = parse_edit_lineage(rec.original_filename)
            needs_backfill = (
                rec.base_stem != lin.base_stem
                or rec.edit_rank != lin.edit_rank
                or rec.is_edited != lin.is_edited
            )
            if needs_backfill:
                rec.base_stem = lin.base_stem
                rec.edit_rank = lin.edit_rank
                rec.is_edited = lin.is_edited
                summary.lineage_backfilled += 1
                if not dry_run:
                    db.update_edit_lineage(
                        rec.id,
                        base_stem=lin.base_stem,
                        edit_rank=lin.edit_rank,
                        is_edited=lin.is_edited,
                    )

            if is_phash_eligible_image(Path(rec.original_filename)):
                eligible_by_id[rec.id] = rec

        if config.edit_policy == "keep_both":
            return summary

        # Union-Find to group same-account edit families
        parent: dict[int, int] = {rid: rid for rid in eligible_by_id}

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(x: int, y: int) -> None:
            rx, ry = find(x), find(y)
            if rx != ry:
                parent[ry] = rx

        # 1. Link by normalized (source_account, base_stem)
        by_account_stem: dict[tuple[str, str], list[MediaRecord]] = {}
        for rec in eligible_by_id.values():
            if rec.base_stem:
                by_account_stem.setdefault((rec.source_account, rec.base_stem), []).append(rec)

        for bucket in by_account_stem.values():
            if len(bucket) < 2:
                continue
            ranks = {r.edit_rank for r in bucket}
            if len(ranks) < 2:
                continue
            for i in range(len(bucket)):
                for j in range(i + 1, len(bucket)):
                    a, b = bucket[i], bucket[j]
                    if a.id is not None and b.id is not None and _can_link_lineage(
                        a, b, window_seconds=window_sec, phash_threshold=config.phash_threshold
                    ):
                        union(a.id, b.id)

        # 2. Also link existing same-account quarantined pairs where edit_rank differs
        for rec in eligible_by_id.values():
            if (
                rec.id is not None
                and rec.status == "quarantined"
                and rec.duplicate_of_id is not None
                and rec.duplicate_of_id in eligible_by_id
            ):
                partner = eligible_by_id[rec.duplicate_of_id]
                if (
                    partner.id is not None
                    and partner.source_account == rec.source_account
                    and partner.edit_rank != rec.edit_rank
                ):
                    union(rec.id, partner.id)

        # Collect connected components
        components: dict[int, list[MediaRecord]] = {}
        for rid, rec in eligible_by_id.items():
            components.setdefault(find(rid), []).append(rec)

        reserved_photo_paths: set[Path] = set()
        reserved_quarantine_paths: set[Path] = set()

        def _rescue_from_loser(loser: MediaRecord, winner: MediaRecord, winner_file: Path) -> None:
            rescue_gps = loser.has_gps and not winner.has_gps
            rescue_desc = loser.has_description and not winner.has_description
            if not (rescue_gps or rescue_desc):
                return
            if not loser.dest_path:
                return
            loser_file = Path(loser.dest_path)
            if not loser_file.is_file() or not winner_file.is_file():
                return
            if dry_run:
                summary.metadata_rescued += 1
                winner.has_gps = winner.has_gps or rescue_gps
                winner.has_description = winner.has_description or rescue_desc
                return
            try:
                gps_ok, desc_ok = tool.rescue_metadata(
                    loser_file,
                    winner_file,
                    rescue_gps=rescue_gps,
                    rescue_description=rescue_desc,
                    tz=tz,
                    rescue_favorite=config.write_favorites_metadata,
                    rescue_people=config.write_people_metadata,
                )
                if gps_ok or desc_ok:
                    winner.has_gps = winner.has_gps or gps_ok
                    winner.has_description = winner.has_description or desc_ok
                    summary.metadata_rescued += 1
                    if winner.id is not None:
                        db.update_metadata_after_rescue(
                            winner.id,
                            final_sha256=compute_sha256(winner_file),
                            file_size=winner_file.stat().st_size,
                            has_gps=winner.has_gps,
                            has_description=winner.has_description,
                        )
            except ExifToolError as exc:
                logger.warning(
                    "Metadata rescue warning during edit reconcile (%s -> %s): %s",
                    loser.original_filename,
                    winner.original_filename,
                    exc,
                )

        for group in components.values():
            if len(group) < 2:
                continue
            if len({r.edit_rank for r in group}) < 2:
                continue

            # Candidate winners must exist on disk inside allowed directories
            valid_winners: list[MediaRecord] = []
            for rec in group:
                if not rec.dest_path:
                    continue
                p = Path(rec.dest_path)
                allowed_root = (
                    config.photos_dir if rec.status == "active" else config.dupes_review_dir
                )
                if p.is_file() and _is_within(p, allowed_root):
                    valid_winners.append(rec)
            if not valid_winners:
                continue

            valid_winners.sort(
                key=lambda r: (
                    r.edit_rank,
                    1 if r.status == "active" else 0,
                    r.resolution,
                    r.file_size,
                    -(r.id or 0),
                ),
                reverse=True,
            )
            winner = valid_winners[0]
            if winner.id is None:
                continue

            losers = [r for r in group if r.id != winner.id and r.edit_rank < winner.edit_rank]
            if not losers:
                continue

            group_had_action = False
            winner_file = Path(winner.dest_path)
            handled_loser_ids: set[int] = set()

            try:
                # Case 1: Winner is currently quarantined in /dupes_review/ -> promote to /photos/
                if winner.status == "quarantined":
                    active_orig = next((r for r in losers if r.status == "active"), None)
                    for loser in losers:
                        _rescue_from_loser(loser, winner, winner_file)

                    dt_local = _record_local_datetime(winner, tz)
                    new_winner_dest = resolve_destination_path(
                        config.photos_dir,
                        dt_local,
                        winner.original_filename,
                        rename_pattern=config.rename_pattern,
                        is_edited=winner.is_edited,
                        reserved_paths=reserved_photo_paths,
                        account=winner.source_account,
                    )

                    if not dry_run:
                        atomic_move_file(
                            winner_file,
                            new_winner_dest,
                            root_dir=config.photos_dir,
                            puid=config.puid,
                            pgid=config.pgid,
                        )
                        _evict_thumb_cache(config.data_dir, winner.id)

                    if active_orig is not None and active_orig.id is not None:
                        handled_loser_ids.add(active_orig.id)
                        orig_path = Path(active_orig.dest_path) if active_orig.dest_path else None
                        dist = _safe_hamming(winner, active_orig)

                        if config.edit_policy == "prefer_skip":
                            if not dry_run:
                                if (
                                    orig_path is not None
                                    and orig_path.is_file()
                                    and _is_within(orig_path, config.photos_dir)
                                    and orig_path.resolve() != new_winner_dest.resolve()
                                ):
                                    old_parent = orig_path.parent
                                    orig_path.unlink()
                                    cleanup_empty_dirs(old_parent, config.photos_dir)
                                _evict_thumb_cache(config.data_dir, active_orig.id)
                                db.promote_quarantined_and_supersede_winner(
                                    loser_id=winner.id,
                                    loser_new_dest=str(new_winner_dest),
                                    winner_id=active_orig.id,
                                    match_reason="google_edit",
                                    hamming_distance=dist,
                                )
                            summary.photos_originals_removed += 1
                            summary.add_sample(
                                action="promote_edit_and_remove_original",
                                account=winner.source_account,
                                winner_filename=winner.original_filename,
                                loser_filename=active_orig.original_filename,
                                loser_status="active",
                            )
                        else:
                            orig_q_path = resolve_quarantine_path(
                                config.dupes_review_dir,
                                active_orig.source_account,
                                active_orig.export_batch_id,
                                active_orig.original_filename,
                                reserved_paths=reserved_quarantine_paths,
                            )
                            if not dry_run:
                                if (
                                    orig_path is not None
                                    and orig_path.is_file()
                                    and _is_within(orig_path, config.photos_dir)
                                ):
                                    old_parent = orig_path.parent
                                    atomic_move_file(
                                        orig_path,
                                        orig_q_path,
                                        root_dir=config.dupes_review_dir,
                                        puid=config.puid,
                                        pgid=config.pgid,
                                    )
                                    cleanup_empty_dirs(old_parent, config.photos_dir)
                                _evict_thumb_cache(config.data_dir, active_orig.id)
                                db.swap_quarantined_and_winner(
                                    loser_id=winner.id,
                                    loser_new_dest=str(new_winner_dest),
                                    winner_id=active_orig.id,
                                    winner_new_quarantine=str(orig_q_path),
                                    hamming_distance=dist,
                                    match_reason="google_edit",
                                )
                            summary.photos_originals_quarantined += 1
                            summary.add_sample(
                                action="promote_edit_and_quarantine_original",
                                account=winner.source_account,
                                winner_filename=winner.original_filename,
                                loser_filename=active_orig.original_filename,
                                loser_status="active",
                            )
                    else:
                        if not dry_run:
                            db.mark_restored_active(winner.id, dest_path=str(new_winner_dest))
                        summary.add_sample(
                            action="promote_edit",
                            account=winner.source_account,
                            winner_filename=winner.original_filename,
                            loser_filename=losers[0].original_filename,
                            loser_status=losers[0].status,
                        )

                    winner.status = "active"
                    winner.dest_path = str(new_winner_dest)
                    winner_file = new_winner_dest
                    summary.edits_promoted_from_quarantine += 1
                    group_had_action = True

                # Case 2 & 3: Handle all remaining losers against the active winner
                for loser in losers:
                    if loser.id is None or loser.id in handled_loser_ids:
                        continue
                    _rescue_from_loser(loser, winner, winner_file)
                    dist = _safe_hamming(winner, loser)
                    loser_path = Path(loser.dest_path) if loser.dest_path else None

                    if loser.status == "active":
                        if config.edit_policy == "prefer_skip":
                            if not dry_run:
                                if (
                                    loser_path is not None
                                    and loser_path.is_file()
                                    and _is_within(loser_path, config.photos_dir)
                                    and loser_path.resolve() != winner_file.resolve()
                                ):
                                    old_parent = loser_path.parent
                                    loser_path.unlink()
                                    cleanup_empty_dirs(old_parent, config.photos_dir)
                                _evict_thumb_cache(config.data_dir, loser.id)
                                db.mark_superseded(
                                    loser.id,
                                    duplicate_of_id=winner.id,
                                    match_reason="google_edit",
                                    hamming_distance=dist,
                                )
                            summary.photos_originals_removed += 1
                            summary.add_sample(
                                action="remove_duplicate_original_from_photos",
                                account=winner.source_account,
                                winner_filename=winner.original_filename,
                                loser_filename=loser.original_filename,
                                loser_status="active",
                            )
                            group_had_action = True
                        else:
                            q_path = resolve_quarantine_path(
                                config.dupes_review_dir,
                                loser.source_account,
                                loser.export_batch_id,
                                loser.original_filename,
                                reserved_paths=reserved_quarantine_paths,
                            )
                            if not dry_run:
                                if (
                                    loser_path is not None
                                    and loser_path.is_file()
                                    and _is_within(loser_path, config.photos_dir)
                                ):
                                    old_parent = loser_path.parent
                                    atomic_move_file(
                                        loser_path,
                                        q_path,
                                        root_dir=config.dupes_review_dir,
                                        puid=config.puid,
                                        pgid=config.pgid,
                                    )
                                    cleanup_empty_dirs(old_parent, config.photos_dir)
                                _evict_thumb_cache(config.data_dir, loser.id)
                                db.mark_quarantined(
                                    loser.id,
                                    str(q_path),
                                    duplicate_of_id=winner.id,
                                    hamming_distance=dist,
                                    match_reason="google_edit",
                                )
                            summary.photos_originals_quarantined += 1
                            summary.add_sample(
                                action="quarantine_original_from_photos",
                                account=winner.source_account,
                                winner_filename=winner.original_filename,
                                loser_filename=loser.original_filename,
                                loser_status="active",
                            )
                            group_had_action = True

                    elif loser.status == "quarantined":
                        if config.edit_policy == "prefer_skip":
                            if not dry_run:
                                if (
                                    loser_path is not None
                                    and loser_path.is_file()
                                    and _is_within(loser_path, config.dupes_review_dir)
                                ):
                                    loser_path.unlink()
                                _evict_thumb_cache(config.data_dir, loser.id)
                                db.mark_superseded(
                                    loser.id,
                                    duplicate_of_id=winner.id,
                                    match_reason="google_edit",
                                    hamming_distance=dist,
                                )
                            summary.dupes_originals_cleared += 1
                            summary.add_sample(
                                action="clear_superseded_original_from_dupes",
                                account=winner.source_account,
                                winner_filename=winner.original_filename,
                                loser_filename=loser.original_filename,
                                loser_status="quarantined",
                            )
                            group_had_action = True
                        else:
                            if loser.match_reason != "google_edit" or loser.duplicate_of_id != winner.id:
                                if not dry_run:
                                    db.mark_quarantined(
                                        loser.id,
                                        loser.dest_path,
                                        duplicate_of_id=winner.id,
                                        hamming_distance=dist if dist is not None else loser.hamming_distance,
                                        match_reason="google_edit",
                                    )
                                summary.dupes_tagged_as_edit += 1
                                summary.add_sample(
                                    action="tag_quarantined_original_as_google_edit",
                                    account=winner.source_account,
                                    winner_filename=winner.original_filename,
                                    loser_filename=loser.original_filename,
                                    loser_status="quarantined",
                                )
                                group_had_action = True

                if group_had_action:
                    summary.groups_matched += 1
            except Exception as exc:
                logger.exception(
                    "Error reconciling edit group for winner %s (id=%s): %s",
                    winner.original_filename,
                    winner.id,
                    exc,
                )
                summary.errors += 1

    prefix = "[DRY-RUN] " if dry_run else ""
    logger.info(
        "%sEDIT_RECONCILE_SUMMARY policy=%s groups=%d promoted=%d photos_removed=%d "
        "photos_quarantined=%d dupes_cleared=%d dupes_tagged=%d rescued=%d errors=%d",
        prefix,
        summary.edit_policy,
        summary.groups_matched,
        summary.edits_promoted_from_quarantine,
        summary.photos_originals_removed,
        summary.photos_originals_quarantined,
        summary.dupes_originals_cleared,
        summary.dupes_tagged_as_edit,
        summary.metadata_rescued,
        summary.errors,
    )
    return summary
