"""Google Takeout JSON sidecar matching and metadata parsing."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
from typing import Any, Optional

from .extractor import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS

logger = logging.getLogger(__name__)

# Matches trailing duplicate counter like IMG_1234(1)
COUNTER_RE = re.compile(r"^(.*?)(\(\d+\))$")
# Matches -edited or -edited(1) (case-insensitive)
EDITED_RE = re.compile(r"^(.*?)-edited(\(\d+\))?$", re.IGNORECASE)
# Google Takeout truncates sidecar base names around 46 characters before `.json`
GOOGLE_TRUNCATE_LIMIT = 46
# Folder names Google Photos Takeout uses for items currently in Trash / Bin
TRASH_FOLDER_NAMES: frozenset[str] = frozenset({"trash", "bin"})


@dataclass(frozen=True)
class GpsCoordinates:
    latitude: float
    longitude: float
    altitude: Optional[float] = None


@dataclass(frozen=True)
class TakeoutMetadata:
    """Normalized metadata parsed from a Google Takeout sidecar JSON."""

    json_path: Optional[Path]
    title: Optional[str] = None
    taken_timestamp: Optional[int] = None  # UTC Unix seconds
    gps: Optional[GpsCoordinates] = None
    description: Optional[str] = None
    trashed: bool = False

    @property
    def has_valid_gps(self) -> bool:
        return self.gps is not None

    @property
    def has_description(self) -> bool:
        return bool(self.description)


def is_trashed_takeout_path(media_path: Path, extract_root: Path) -> bool:
    """Return True if media_path lives inside a Google Photos Takeout Trash/Bin directory."""
    try:
        rel_parts = media_path.resolve().relative_to(extract_root.resolve()).parts[:-1]
    except ValueError:
        rel_parts = media_path.parts[:-1]
    return any(part.strip().lower() in TRASH_FOLDER_NAMES for part in rel_parts)


def detect_edited(filename: str) -> tuple[bool, str]:
    """Return (is_edited, unedited_stem) for a media filename.

    Examples:
        IMG_1234-edited.jpg    -> (True, "IMG_1234")
        IMG_1234-edited(1).jpg -> (True, "IMG_1234(1)")
        IMG_1234.jpg           -> (False, "IMG_1234")
    """
    stem = Path(filename).stem
    match = EDITED_RE.match(stem)
    if match:
        base = match.group(1)
        counter = match.group(2) or ""
        return True, f"{base}{counter}"
    return False, stem


def split_duplicate_counter(stem: str) -> tuple[str, Optional[str]]:
    """Split trailing Google duplicate counter `(N)` from a stem."""
    match = COUNTER_RE.match(stem)
    if match and match.group(1):
        return match.group(1), match.group(2)
    return stem, None


def _is_valid_coords(lat: Any, lon: Any) -> bool:
    if lat is None or lon is None:
        return False
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return False
    if lat_f == 0.0 and lon_f == 0.0:
        return False
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
        return False
    return True


def _parse_geo_block(block: Any) -> Optional[GpsCoordinates]:
    if not isinstance(block, dict):
        return None
    lat = block.get("latitude")
    lon = block.get("longitude")
    if not _is_valid_coords(lat, lon):
        return None
    alt_raw = block.get("altitude")
    alt: Optional[float] = None
    if alt_raw is not None:
        try:
            alt_f = float(alt_raw)
            if alt_f != 0.0:
                alt = alt_f
        except (TypeError, ValueError):
            alt = None
    return GpsCoordinates(latitude=float(lat), longitude=float(lon), altitude=alt)


def _parse_timestamp(block: Any) -> Optional[int]:
    if not isinstance(block, dict):
        return None
    raw = block.get("timestamp")
    if raw is None:
        return None
    try:
        ts = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return ts if ts > 0 else None


def parse_takeout_json(json_path: Path) -> TakeoutMetadata:
    """Parse a Google Takeout sidecar JSON into normalized TakeoutMetadata."""
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to parse JSON sidecar %s: %s", json_path, exc)
        return TakeoutMetadata(json_path=json_path)

    if not isinstance(data, dict):
        return TakeoutMetadata(json_path=json_path)

    taken_ts = _parse_timestamp(data.get("photoTakenTime"))
    if taken_ts is None:
        taken_ts = _parse_timestamp(data.get("creationTime"))

    gps = _parse_geo_block(data.get("geoData"))
    if gps is None:
        gps = _parse_geo_block(data.get("geoDataExif"))

    desc_raw = data.get("description")
    description = desc_raw.strip() if isinstance(desc_raw, str) and desc_raw.strip() else None

    title_raw = data.get("title")
    title = title_raw.strip() if isinstance(title_raw, str) and title_raw.strip() else None

    trashed_raw = data.get("trashed")
    if isinstance(trashed_raw, bool):
        trashed = trashed_raw
    elif isinstance(trashed_raw, str):
        trashed = trashed_raw.strip().lower() in {"true", "1", "yes"}
    else:
        trashed = bool(trashed_raw)

    return TakeoutMetadata(
        json_path=json_path,
        title=title,
        taken_timestamp=taken_ts,
        gps=gps,
        description=description,
        trashed=trashed,
    )


class DirectoryJsonIndex:
    """Caches JSON sidecar lookups per directory for fast batch matching."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.by_lower_name: dict[str, Path] = {}
        self.by_lower_title: dict[str, list[Path]] = {}
        self._titles_loaded = False

        if directory.exists():
            for entry in directory.iterdir():
                if not entry.is_file():
                    continue
                lower = entry.name.lower()
                # Match standard `.json` as well as quirky `.json(1)` counters
                if lower.endswith(".json") or re.search(r"\.json\(\d+\)$", lower):
                    self.by_lower_name[lower] = entry

    def get(self, candidate_name: str) -> Optional[Path]:
        return self.by_lower_name.get(candidate_name.lower())

    def _ensure_titles_loaded(self) -> None:
        if self._titles_loaded:
            return
        self._titles_loaded = True
        for json_path in sorted(self.by_lower_name.values()):
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            title = data.get("title")
            if isinstance(title, str) and title.strip():
                self.by_lower_title.setdefault(title.strip().lower(), []).append(json_path)

    def find_by_title(self, expected_filename: str, counter: Optional[str] = None) -> Optional[Path]:
        """Fallback lookup by JSON `title` field (handles arbitrary truncation lengths)."""
        self._ensure_titles_loaded()
        matches = self.by_lower_title.get(expected_filename.lower(), [])
        if not matches:
            return None
        if counter:
            # Prefer a JSON whose filename carries the same (N) counter
            for path in matches:
                if counter in path.name:
                    return path
        else:
            # Prefer a JSON without an unrelated (N) counter
            for path in matches:
                if not re.search(r"\(\d+\)(?:\.json)?$", path.name, re.IGNORECASE):
                    return path
        return matches[0]

    def find_by_title_stem(self, expected_stem: str, counter: Optional[str] = None) -> Optional[Path]:
        """Match a JSON whose `title` has the same stem (e.g. IMG_1234.HEIC for IMG_1234-edited.jpg)."""
        self._ensure_titles_loaded()
        target_lower = expected_stem.lower()
        candidates: list[Path] = []
        for title_lower, paths in self.by_lower_title.items():
            if Path(title_lower).stem == target_lower:
                candidates.extend(paths)
        if not candidates:
            return None
        if counter:
            for path in candidates:
                if counter in path.name:
                    return path
        return candidates[0]


def _candidate_sidecar_names(filename: str) -> list[str]:
    """Generate ordered candidate JSON filenames for a media filename."""
    path_obj = Path(filename)
    stem = path_obj.stem
    ext = path_obj.suffix
    candidates: list[str] = []

    def _add(name: str) -> None:
        if name not in candidates:
            candidates.append(name)

    base_stem, counter = split_duplicate_counter(stem)

    # 1. Counter-flipped patterns first when media has `(N)` (e.g., IMG_1234(1).jpg)
    if counter:
        uncounted = f"{base_stem}{ext}"
        sup_full = f"{uncounted}.supplemental-metadata"
        _add(f"{uncounted}.supplemental-metadata{counter}.json")
        _add(f"{uncounted}{counter}.json")
        _add(f"{uncounted}.json{counter}")
        # Truncated supplemental-metadata with counter before `.json`
        for limit in (GOOGLE_TRUNCATE_LIMIT, GOOGLE_TRUNCATE_LIMIT - 1, GOOGLE_TRUNCATE_LIMIT + 1):
            trunc_with_counter = max(1, limit - len(counter))
            if len(sup_full) > trunc_with_counter:
                _add(f"{sup_full[:trunc_with_counter]}{counter}.json")
            if len(sup_full) > limit:
                _add(f"{sup_full[:limit]}{counter}.json")
            if len(uncounted) > trunc_with_counter:
                _add(f"{uncounted[:trunc_with_counter]}{counter}.json")
            if len(uncounted) > limit:
                _add(f"{uncounted[:limit]}{counter}.json")

        # Also handle truncated supplemental-metadata progressively shorter (Google cuts `.supplemental-metadata`
        # cleanly at 46 chars including `.jpg.supplemental-metad` etc.)
        for cut in range(len(sup_full) - 1, len(uncounted), -1):
            if cut <= GOOGLE_TRUNCATE_LIMIT + 2:
                _add(f"{sup_full[:cut]}{counter}.json")

    # 2. Direct patterns for the filename as-is
    sup_direct = f"{filename}.supplemental-metadata"
    _add(f"{sup_direct}.json")
    _add(f"{filename}.json")

    # Truncated supplemental-metadata and truncated filename at ~46 chars
    for limit in (GOOGLE_TRUNCATE_LIMIT, GOOGLE_TRUNCATE_LIMIT - 1, GOOGLE_TRUNCATE_LIMIT + 1):
        if len(sup_direct) > limit:
            _add(f"{sup_direct[:limit]}.json")
        if len(filename) > limit:
            _add(f"{filename[:limit]}.json")

    # Catch any supplemental-metadata truncation length (e.g., `.supplemental-metad.json`, `.suppl.json`, `.s.json`)
    for cut in range(len(sup_direct) - 1, len(filename), -1):
        if cut <= GOOGLE_TRUNCATE_LIMIT + 2:
            _add(f"{sup_direct[:cut]}.json")

    # 3. Stem-only fallbacks (when Google dropped the extension in JSON name)
    _add(f"{stem}.supplemental-metadata.json")
    _add(f"{stem}.json")
    if counter:
        _add(f"{base_stem}.supplemental-metadata{counter}.json")
        _add(f"{base_stem}{counter}.json")

    return candidates


def _lookup_filename(index: DirectoryJsonIndex, filename: str) -> Optional[Path]:
    for cand in _candidate_sidecar_names(filename):
        found = index.get(cand)
        if found is not None:
            return found

    stem = Path(filename).stem
    ext = Path(filename).suffix
    base_stem, counter = split_duplicate_counter(stem)

    # Fallback: match by JSON internal `title` field
    if counter:
        found = index.find_by_title(f"{base_stem}{ext}", counter=counter)
        if found is not None:
            return found
    found = index.find_by_title(filename, counter=counter)
    if found is not None:
        return found

    return None


def find_sidecar_json(
    media_path: Path,
    *,
    dir_index: Optional[DirectoryJsonIndex] = None,
) -> Optional[Path]:
    """Locate the Google Takeout JSON sidecar for a media file."""
    index = dir_index or DirectoryJsonIndex(media_path.parent)

    # 1. Direct lookup for this exact file
    found = _lookup_filename(index, media_path.name)
    if found is not None:
        return found

    # 2. If `-edited` variant lacks its own JSON, fall back to original unedited file's JSON
    is_edited, unedited_stem = detect_edited(media_path.name)
    if is_edited:
        ext = media_path.suffix
        found = _lookup_filename(index, f"{unedited_stem}{ext}")
        if found is not None:
            return found

        # Sometimes edited file is exported as .jpg while original was .HEIC/.PNG/etc.
        base_unedited, counter = split_duplicate_counter(unedited_stem)
        alt_exts = (".heic", ".jpg", ".jpeg", ".png", ".webp", ".mp4", ".mov")
        for alt_ext in alt_exts:
            if alt_ext == ext.lower():
                continue
            found = _lookup_filename(index, f"{unedited_stem}{alt_ext}")
            if found is not None:
                return found

        found = index.find_by_title_stem(base_unedited, counter=counter)
        if found is not None:
            return found

        # Also try dropping counter on unedited stem if e.g. IMG_1234-edited(1).jpg -> IMG_1234.jpg
        if counter:
            found = _lookup_filename(index, f"{base_unedited}{ext}")
            if found is not None:
                return found

    # 3. Live Photo companion video fallback: e.g. IMG_1234.MOV -> IMG_1234.HEIC's JSON
    if media_path.suffix.lower() in VIDEO_EXTENSIONS:
        for still_ext in (".heic", ".heif", ".jpg", ".jpeg", ".png"):
            found = _lookup_filename(index, f"{media_path.stem}{still_ext}")
            if found is not None:
                return found

    # 4. Still image cross-extension fallback (e.g. .HEIC converted to .JPG in Takeout)
    if media_path.suffix.lower() in IMAGE_EXTENSIONS:
        base_stem, counter = split_duplicate_counter(media_path.stem)
        found = index.find_by_title_stem(base_stem, counter=counter)
        if found is not None:
            return found

    return None
