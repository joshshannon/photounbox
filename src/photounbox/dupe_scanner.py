"""Retroactive perceptual duplicate & burst scanner for existing /photos/ libraries."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import logging
from pathlib import Path
from typing import Any, Optional

from .config import AppConfig
from .dedupe_db import DedupeDB, MediaRecord
from .exif_writer import ExifToolError, ExifToolWrapper
from .extractor import is_phash_eligible_image
from .organizer import atomic_move_file, cleanup_empty_dirs, resolve_quarantine_path
from .phash_matcher import compute_image_metrics
from .pipeline import compute_sha256

logger = logging.getLogger(__name__)

MAX_SAMPLE_GROUPS = 15


@dataclass
class DupeScanSummary:
    """Structured summary returned by scan_library_for_dupes()."""

    dry_run: bool
    threshold: int
    window_seconds: int
    account_filter: Optional[str] = None
    respect_ignored: bool = True
    scanned_active_photos: int = 0
    eligible_with_phash: int = 0
    missing_phash_count: int = 0
    phashes_computed: int = 0
    ignored_pairs_skipped: int = 0
    groups_found: int = 0
    total_photos_in_groups: int = 0
    photos_quarantined: int = 0
    largest_group_size: int = 0
    metadata_rescued: int = 0
    errors: int = 0
    group_size_breakdown: dict[str, int] = field(
        default_factory=lambda: {"2": 0, "3": 0, "4+": 0}
    )
    distance_histogram: dict[str, int] = field(
        default_factory=lambda: {"0": 0, "1-4": 0, "5-8": 0, "9-12": 0, "13+": 0}
    )
    sample_groups: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _evict_thumb_cache(data_dir: Path, record_id: Optional[int]) -> None:
    if record_id is None:
        return
    thumb_cache_dir = data_dir / ".thumb_cache"
    if not thumb_cache_dir.is_dir():
        return
    shard_dir = thumb_cache_dir / f"{record_id % 256:02x}"
    if shard_dir.is_dir():
        for cached in shard_dir.glob(f"{record_id}_*.jpg"):
            try:
                cached.unlink(missing_ok=True)
            except OSError:
                pass
    for cached in thumb_cache_dir.glob(f"{record_id}_*.jpg"):
        try:
            cached.unlink(missing_ok=True)
        except OSError:
            pass


def _distance_bucket(dist: int) -> str:
    if dist == 0:
        return "0"
    if dist <= 4:
        return "1-4"
    if dist <= 8:
        return "5-8"
    if dist <= 12:
        return "9-12"
    return "13+"


def _parse_phash_int(phash: Optional[str]) -> Optional[int]:
    if not phash:
        return None
    try:
        return int(phash.strip(), 16)
    except ValueError:
        return None


def scan_library_for_dupes(
    config: AppConfig,
    *,
    threshold: Optional[int] = None,
    window_seconds: Optional[int] = None,
    account: Optional[str] = None,
    dry_run: bool = False,
    recompute_missing: bool = False,
    respect_ignored: bool = True,
    include_edited: Optional[bool] = None,
    exiftool: Optional[ExifToolWrapper] = None,
) -> DupeScanSummary:
    """Scan existing active photos in sync.db for perceptual duplicates & burst clusters.

    Clusters active images within ``window_seconds`` whose 64-bit pHash Hamming distance
    is ``<= threshold``. Respects previously co-kept decisions stored in ``ignored_dupe_pairs``
    when ``respect_ignored=True``. In live mode (``dry_run=False``), moves non-winning copies
    from ``/photos/`` into ``/dupes_review/`` pointing to the chosen winner via ``duplicate_of_id``.
    """
    effective_threshold = config.phash_threshold if threshold is None else int(threshold)
    effective_threshold = max(0, min(64, effective_threshold))
    effective_window = (
        config.phash_window_hours * 3600 if window_seconds is None else max(0, int(window_seconds))
    )
    clean_account = account.strip() if account and account.strip() else None
    prefer_edits = config.edit_policy != "keep_both"
    effective_include_edited = prefer_edits if include_edited is None else bool(include_edited)

    summary = DupeScanSummary(
        dry_run=dry_run,
        threshold=effective_threshold,
        window_seconds=effective_window,
        account_filter=clean_account,
        respect_ignored=respect_ignored,
    )
    if not config.db_path.exists():
        return summary

    owns_tool = exiftool is None
    tool: Optional[ExifToolWrapper] = exiftool
    tz = config.get_zoneinfo()

    try:
        with DedupeDB(
            config.db_path, token_encryption_key=config.token_encryption_key
        ) as db:
            active_rows = db.list_active_images_for_dupe_scan(
                account=clean_account,
                include_edited=effective_include_edited,
            )
            if not active_rows:
                return summary

            # Track existing quarantined children per active winner for tie-breaking stability
            existing_child_counts: dict[int, int] = {}
            for row in db._conn.execute(
                """
                SELECT duplicate_of_id, COUNT(*) AS cnt
                FROM media_files
                WHERE status = 'quarantined' AND duplicate_of_id IS NOT NULL
                GROUP BY duplicate_of_id
                """
            ).fetchall():
                existing_child_counts[int(row["duplicate_of_id"])] = int(row["cnt"])

            ignored_pairs = db.list_ignored_dupe_pairs() if respect_ignored else set()
            ignored_adj: dict[int, set[int]] = {}
            for a, b in ignored_pairs:
                ignored_adj.setdefault(a, set()).add(b)
                ignored_adj.setdefault(b, set()).add(a)

            candidates: list[tuple[MediaRecord, int]] = []
            hash_map: dict[int, int] = {}

            for rec in active_rows:
                if rec.id is None or not rec.dest_path:
                    continue
                file_path = Path(rec.dest_path)
                if not is_phash_eligible_image(file_path):
                    continue
                if not _is_within(file_path, config.photos_dir) or not file_path.is_file():
                    continue

                summary.scanned_active_photos += 1
                ph_int = _parse_phash_int(rec.phash)
                if ph_int is None:
                    summary.missing_phash_count += 1
                    if recompute_missing:
                        metrics = compute_image_metrics(file_path)
                        if metrics is not None:
                            rec.phash = metrics.phash
                            rec.width = rec.width or metrics.width
                            rec.height = rec.height or metrics.height
                            ph_int = _parse_phash_int(metrics.phash)
                            summary.phashes_computed += 1
                            if not dry_run:
                                db.update_image_metrics(
                                    rec.id,
                                    phash=metrics.phash,
                                    width=metrics.width,
                                    height=metrics.height,
                                )

                if ph_int is None or rec.capture_epoch is None:
                    continue

                candidates.append((rec, ph_int))
                hash_map[rec.id] = ph_int

            summary.eligible_with_phash = len(candidates)
            if len(candidates) < 2:
                return summary

            # Candidates are ordered by capture_epoch ASC, id ASC
            candidates.sort(key=lambda item: (item[0].capture_epoch or 0, item[0].id or 0))

            # Union-Find with component member tracking so ignored_dupe_pairs are never merged transitively
            parent: dict[int, int] = {rec.id: rec.id for rec, _ in candidates if rec.id is not None}
            comp_members: dict[int, set[int]] = {
                rec.id: {rec.id} for rec, _ in candidates if rec.id is not None
            }

            def find(x: int) -> int:
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            def components_conflict(rx: int, ry: int) -> bool:
                if not ignored_adj:
                    return False
                mx = comp_members[rx]
                my = comp_members[ry]
                smaller, larger = (mx, my) if len(mx) <= len(my) else (my, mx)
                for mid in smaller:
                    blocked = ignored_adj.get(mid)
                    if blocked and not blocked.isdisjoint(larger):
                        return True
                return False

            def union(x: int, y: int) -> bool:
                rx, ry = find(x), find(y)
                if rx == ry:
                    return True
                if components_conflict(rx, ry):
                    return False
                if len(comp_members[rx]) < len(comp_members[ry]):
                    rx, ry = ry, rx
                parent[ry] = rx
                comp_members[rx].update(comp_members.pop(ry))
                return True

            left = 0
            for i in range(len(candidates)):
                rec_i, hash_i = candidates[i]
                assert rec_i.id is not None and rec_i.capture_epoch is not None
                epoch_i = rec_i.capture_epoch
                while left < i:
                    epoch_l = candidates[left][0].capture_epoch
                    if epoch_l is not None and (epoch_i - epoch_l) <= effective_window:
                        break
                    left += 1

                for j in range(left, i):
                    rec_j, hash_j = candidates[j]
                    assert rec_j.id is not None
                    dist = (hash_i ^ hash_j).bit_count()
                    if dist > effective_threshold:
                        continue
                    pair_key = (rec_j.id, rec_i.id) if rec_j.id < rec_i.id else (rec_i.id, rec_j.id)
                    if pair_key in ignored_pairs:
                        summary.ignored_pairs_skipped += 1
                        continue
                    if not union(rec_j.id, rec_i.id):
                        summary.ignored_pairs_skipped += 1

            rec_by_id = {rec.id: rec for rec, _ in candidates if rec.id is not None}
            clusters: list[list[MediaRecord]] = []
            for root_members in comp_members.values():
                if len(root_members) >= 2:
                    clusters.append([rec_by_id[mid] for mid in root_members])

            if not clusters:
                return summary

            planned_groups: list[tuple[MediaRecord, list[tuple[MediaRecord, int]]]] = []
            for members in clusters:
                same_account_group = len({r.source_account for r in members}) == 1
                members.sort(
                    key=lambda r: (
                        r.edit_rank if (prefer_edits and same_account_group) else 0,
                        r.resolution,
                        r.file_size,
                        existing_child_counts.get(r.id or -1, 0),
                        -(r.id or 0),
                    ),
                    reverse=True,
                )
                winner = members[0]
                assert winner.id is not None
                winner_hash = hash_map[winner.id]
                losers_with_dist: list[tuple[MediaRecord, int]] = []
                for loser in members[1:]:
                    assert loser.id is not None
                    dist = (winner_hash ^ hash_map[loser.id]).bit_count()
                    losers_with_dist.append((loser, dist))
                losers_with_dist.sort(
                    key=lambda item: (item[1], -item[0].resolution, -item[0].file_size, item[0].id or 0)
                )
                planned_groups.append((winner, losers_with_dist))

            # Sort sample output: biggest bursts first, then closest distance
            planned_groups.sort(
                key=lambda item: (
                    -(1 + len(item[1])),
                    min((d for _, d in item[1]), default=999),
                    -(item[0].capture_epoch or 0),
                )
            )

            reserved_quarantine_paths: set[Path] = set()
            if not dry_run:
                config.dupes_review_dir.mkdir(parents=True, exist_ok=True)

            for winner, losers_with_dist in planned_groups:
                assert winner.id is not None
                group_size = 1 + len(losers_with_dist)
                summary.groups_found += 1
                summary.total_photos_in_groups += group_size
                if group_size > summary.largest_group_size:
                    summary.largest_group_size = group_size
                if group_size == 2:
                    summary.group_size_breakdown["2"] += 1
                elif group_size == 3:
                    summary.group_size_breakdown["3"] += 1
                else:
                    summary.group_size_breakdown["4+"] += 1

                winner_file = Path(winner.dest_path)
                sample_members: list[dict[str, Any]] = [
                    {
                        "id": winner.id,
                        "filename": winner.original_filename,
                        "source_account": winner.source_account,
                        "width": winner.width,
                        "height": winner.height,
                        "file_size": winner.file_size,
                        "distance": 0,
                        "is_winner": True,
                        "thumb_url": f"/api/media/thumb/{winner.id}",
                    }
                ]

                for loser, dist in losers_with_dist:
                    assert loser.id is not None
                    summary.distance_histogram[_distance_bucket(dist)] += 1
                    sample_members.append(
                        {
                            "id": loser.id,
                            "filename": loser.original_filename,
                            "source_account": loser.source_account,
                            "width": loser.width,
                            "height": loser.height,
                            "file_size": loser.file_size,
                            "distance": dist,
                            "is_winner": False,
                            "thumb_url": f"/api/media/thumb/{loser.id}",
                        }
                    )

                    if dry_run:
                        summary.photos_quarantined += 1
                        continue

                    loser_file = Path(loser.dest_path)
                    try:
                        if not loser_file.is_file() or not _is_within(loser_file, config.photos_dir):
                            continue

                        # Best-effort metadata rescue from loser into winner before moving
                        rescue_gps = loser.has_gps and not winner.has_gps
                        rescue_desc = loser.has_description and not winner.has_description
                        if (rescue_gps or rescue_desc) and winner_file.is_file():
                            try:
                                if tool is None:
                                    tool = ExifToolWrapper()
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
                                    db.update_metadata_after_rescue(
                                        winner.id,
                                        final_sha256=compute_sha256(winner_file),
                                        file_size=winner_file.stat().st_size,
                                        has_gps=winner.has_gps,
                                        has_description=winner.has_description,
                                    )
                                    _evict_thumb_cache(config.data_dir, winner.id)
                            except ExifToolError as exc:
                                logger.warning(
                                    "Metadata rescue warning during dupe scan (%s -> %s): %s",
                                    loser.original_filename,
                                    winner.original_filename,
                                    exc,
                                )

                        q_path = resolve_quarantine_path(
                            config.dupes_review_dir,
                            loser.source_account,
                            loser.export_batch_id,
                            loser.original_filename,
                            reserved_paths=reserved_quarantine_paths,
                        )
                        old_parent = loser_file.parent
                        atomic_move_file(loser_file, q_path)
                        cleanup_empty_dirs(old_parent, config.photos_dir)
                        db.mark_quarantined(
                            loser.id,
                            str(q_path),
                            duplicate_of_id=winner.id,
                            hamming_distance=dist,
                            match_reason="phash",
                        )
                        _evict_thumb_cache(config.data_dir, loser.id)
                        summary.photos_quarantined += 1
                    except Exception as exc:
                        logger.exception(
                            "Error quarantining duplicate %s (id=%s) during scan: %s",
                            loser.original_filename,
                            loser.id,
                            exc,
                        )
                        summary.errors += 1

                if len(summary.sample_groups) < MAX_SAMPLE_GROUPS:
                    summary.sample_groups.append(
                        {
                            "winner_id": winner.id,
                            "winner_filename": winner.original_filename,
                            "winner_account": winner.source_account,
                            "capture_date": winner.capture_date,
                            "size": group_size,
                            "min_distance": min((d for _, d in losers_with_dist), default=0),
                            "max_distance": max((d for _, d in losers_with_dist), default=0),
                            "members": sample_members,
                        }
                    )
    finally:
        if owns_tool and tool is not None:
            tool.close()

    prefix = "[DRY-RUN] " if dry_run else ""
    logger.info(
        "%sDUPE_SCAN_SUMMARY threshold=%d window_sec=%d scanned=%d groups=%d quarantined=%d "
        "ignored_skipped=%d largest_group=%d rescued=%d errors=%d",
        prefix,
        summary.threshold,
        summary.window_seconds,
        summary.scanned_active_photos,
        summary.groups_found,
        summary.photos_quarantined,
        summary.ignored_pairs_skipped,
        summary.largest_group_size,
        summary.metadata_rescued,
        summary.errors,
    )
    return summary
