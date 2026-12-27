"""ExifTool wrapper for reading, writing, and rescuing standard media metadata."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Optional
from zoneinfo import ZoneInfo

from .extractor import is_video_file
from .takeout_matcher import GpsCoordinates

logger = logging.getLogger(__name__)

# Matches EXIF/XMP/QuickTime date strings with optional subseconds and TZ offset:
#   2024:06:15 14:30:00
#   2024:06:15 14:30:00-04:00
#   2024:06:15 14:30:00.123Z
EXIF_DATE_RE = re.compile(
    r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$"
)


class ExifToolError(RuntimeError):
    """Raised when exiftool fails to read or write metadata."""


@dataclass(frozen=True)
class ExistingMetadata:
    """Metadata already embedded inside a media file prior to merging."""

    capture_dt_utc: Optional[datetime] = None
    gps: Optional[GpsCoordinates] = None
    description: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None

    @property
    def has_gps(self) -> bool:
        return self.gps is not None

    @property
    def has_description(self) -> bool:
        return bool(self.description)


@dataclass(frozen=True)
class MetadataWriteResult:
    """Outcome of applying Takeout metadata to a media file."""

    metadata_written: bool
    gps_written: bool
    description_written: bool
    resolved_dt_utc: Optional[datetime]
    has_gps: bool
    has_description: bool


def _format_offset(dt_local: datetime) -> str:
    raw = dt_local.strftime("%z")  # e.g. -0400
    if len(raw) == 5:
        return f"{raw[:3]}:{raw[3:]}"
    return "+00:00"


def _parse_exif_datetime(
    raw_value: Any,
    *,
    offset_hint: Optional[str],
    default_tz: ZoneInfo,
    assume_utc_if_naive: bool = False,
) -> Optional[datetime]:
    if not raw_value or not isinstance(raw_value, str):
        return None
    val = raw_value.strip()
    if val.startswith("0000:00:00"):
        return None
    match = EXIF_DATE_RE.match(val)
    if not match:
        return None

    year, month, day, hour, minute, second = (int(match.group(i)) for i in range(1, 7))
    if year < 1900 or month < 1 or month > 12 or day < 1 or day > 31:
        return None

    tz_token = match.group(7) or (offset_hint.strip() if isinstance(offset_hint, str) and offset_hint.strip() else None)
    try:
        if tz_token:
            iso_tz = "+00:00" if tz_token == "Z" else tz_token
            if len(iso_tz) == 5 and (iso_tz[0] in "+-"):
                iso_tz = f"{iso_tz[:3]}:{iso_tz[3:]}"
            dt = datetime.fromisoformat(
                f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}{iso_tz}"
            )
            return dt.astimezone(timezone.utc)
        tz = timezone.utc if assume_utc_if_naive else default_tz
        dt = datetime(year, month, day, hour, minute, second, tzinfo=tz)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _first_present(tags: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        val = tags.get(key)
        if val is not None and val != "":
            return val
    return None


def _parse_gps_from_exif_dict(tags: dict[str, Any]) -> Optional[GpsCoordinates]:
    # 1. Numeric Composite / GPS / EXIF / XMP latitude & longitude (-G1 uses GPS: and XMP-exif:)
    lat_val = _first_present(
        tags,
        ("Composite:GPSLatitude", "GPS:GPSLatitude", "EXIF:GPSLatitude", "XMP-exif:GPSLatitude", "XMP:GPSLatitude"),
    )
    lon_val = _first_present(
        tags,
        ("Composite:GPSLongitude", "GPS:GPSLongitude", "EXIF:GPSLongitude", "XMP-exif:GPSLongitude", "XMP:GPSLongitude"),
    )

    if lat_val is not None and lon_val is not None:
        try:
            lat = float(lat_val)
            lon = float(lon_val)
            # Apply Ref sign if raw EXIF/GPS values were unsigned positive
            if tags.get("Composite:GPSLatitude") is None:
                lat_ref = str(_first_present(tags, ("GPS:GPSLatitudeRef", "EXIF:GPSLatitudeRef")) or "").upper()
                lon_ref = str(_first_present(tags, ("GPS:GPSLongitudeRef", "EXIF:GPSLongitudeRef")) or "").upper()
                if lat_ref.startswith("S") and lat > 0:
                    lat = -lat
                if lon_ref.startswith("W") and lon > 0:
                    lon = -lon
            if not (lat == 0.0 and lon == 0.0) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                alt = None
                alt_raw = _first_present(
                    tags,
                    ("Composite:GPSAltitude", "GPS:GPSAltitude", "EXIF:GPSAltitude"),
                )
                if alt_raw is not None:
                    try:
                        alt_f = float(alt_raw)
                        if alt_f != 0.0:
                            alt = alt_f
                    except (TypeError, ValueError):
                        pass
                return GpsCoordinates(latitude=lat, longitude=lon, altitude=alt)
        except (TypeError, ValueError):
            pass

    # 2. QuickTime / Keys GPSCoordinates string (e.g., "40.7128 -74.006 10" or "40.7128 -74.006")
    for key in ("Keys:GPSCoordinates", "UserData:GPSCoordinates", "QuickTime:GPSCoordinates", "Composite:GPSPosition"):
        raw = tags.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        parts = raw.replace(",", " ").split()
        if len(parts) >= 2:
            try:
                lat = float(parts[0])
                lon = float(parts[1])
                alt = float(parts[2]) if len(parts) >= 3 and float(parts[2]) != 0.0 else None
                if not (lat == 0.0 and lon == 0.0) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                    return GpsCoordinates(latitude=lat, longitude=lon, altitude=alt)
            except (TypeError, ValueError):
                continue

    return None


def _extract_int(tags: dict[str, Any], keys: tuple[str, ...]) -> Optional[int]:
    for key in keys:
        val = tags.get(key)
        if val is not None:
            try:
                parsed = int(val)
                if parsed > 0:
                    return parsed
            except (TypeError, ValueError):
                continue
    return None


class ExifToolWrapper:
    """Thin, defensive wrapper around the `exiftool` CLI."""

    def __init__(self, exiftool_bin: str = "exiftool") -> None:
        self.exiftool_bin = exiftool_bin

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        cmd = [self.exiftool_bin] + args
        try:
            return subprocess.run(cmd, capture_output=True, text=True, check=False)
        except FileNotFoundError as exc:
            raise ExifToolError(f"exiftool binary not found: {self.exiftool_bin}") from exc

    def read_metadata(self, file_path: Path, tz: ZoneInfo) -> ExistingMetadata:
        """Read existing capture date, GPS, description, and dimensions from a file."""
        proc = self._run(["-j", "-n", "-G1", "-a", "-s", str(file_path)])
        if proc.returncode != 0 or not proc.stdout.strip():
            logger.debug("exiftool read returned code %d for %s: %s", proc.returncode, file_path, proc.stderr)
            return ExistingMetadata()

        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return ExistingMetadata()
        if not payload or not isinstance(payload[0], dict):
            return ExistingMetadata()

        tags: dict[str, Any] = payload[0]
        is_video = is_video_file(file_path)

        capture_dt: Optional[datetime] = None
        if is_video:
            # Prefer timezone-aware Keys:CreationDate / XMP, then UTC QuickTime CreateDate
            for key, assume_utc in (
                ("Keys:CreationDate", False),
                ("XMP-exif:DateTimeOriginal", False),
                ("XMP-xmp:CreateDate", False),
                ("XMP:DateTimeOriginal", False),
                ("XMP:CreateDate", False),
                ("QuickTime:CreationDate", False),
                ("QuickTime:CreateDate", True),
                ("QuickTime:MediaCreateDate", True),
                ("QuickTime:TrackCreateDate", True),
                ("Matroska:DateTimeOriginal", True),
                ("RIFF:DateTimeOriginal", False),
            ):
                capture_dt = _parse_exif_datetime(
                    tags.get(key),
                    offset_hint=None,
                    default_tz=tz,
                    assume_utc_if_naive=assume_utc,
                )
                if capture_dt is not None:
                    break
        else:
            offset_orig = _first_present(
                tags,
                (
                    "ExifIFD:OffsetTimeOriginal",
                    "ExifIFD:OffsetTimeDigitized",
                    "ExifIFD:OffsetTime",
                    "EXIF:OffsetTimeOriginal",
                    "EXIF:OffsetTimeDigitized",
                    "EXIF:OffsetTime",
                ),
            )
            for key in (
                "ExifIFD:DateTimeOriginal",
                "EXIF:DateTimeOriginal",
                "XMP-exif:DateTimeOriginal",
                "XMP-photoshop:DateCreated",
                "XMP:DateTimeOriginal",
                "ExifIFD:CreateDate",
                "EXIF:CreateDate",
                "XMP-xmp:CreateDate",
                "XMP:CreateDate",
                "PNG:CreationTime",
            ):
                capture_dt = _parse_exif_datetime(
                    tags.get(key),
                    offset_hint=offset_orig if key.startswith(("ExifIFD:", "EXIF:")) else None,
                    default_tz=tz,
                    assume_utc_if_naive=False,
                )
                if capture_dt is not None:
                    break

        gps = _parse_gps_from_exif_dict(tags)

        description: Optional[str] = None
        for key in (
            "IFD0:ImageDescription",
            "EXIF:ImageDescription",
            "XMP-dc:Description",
            "XMP:Description",
            "IPTC:Caption-Abstract",
            "Keys:Description",
            "ItemList:Description",
            "QuickTime:Description",
            "UserData:Description",
        ):
            val = tags.get(key)
            if isinstance(val, str) and val.strip():
                description = val.strip()
                break

        width = _extract_int(
            tags,
            (
                "File:ImageWidth",
                "IFD0:ImageWidth",
                "ExifIFD:ExifImageWidth",
                "EXIF:ImageWidth",
                "EXIF:ExifImageWidth",
                "PNG:ImageWidth",
                "QuickTime:ImageWidth",
                "Track1:ImageWidth",
                "Composite:ImageWidth",
            ),
        )
        height = _extract_int(
            tags,
            (
                "File:ImageHeight",
                "IFD0:ImageHeight",
                "ExifIFD:ExifImageHeight",
                "EXIF:ImageHeight",
                "EXIF:ExifImageHeight",
                "PNG:ImageHeight",
                "QuickTime:ImageHeight",
                "Track1:ImageHeight",
                "Composite:ImageHeight",
            ),
        )

        return ExistingMetadata(
            capture_dt_utc=capture_dt,
            gps=gps,
            description=description,
            width=width,
            height=height,
        )

    def build_write_args(
        self,
        file_path: Path,
        *,
        taken_epoch_utc: Optional[int],
        gps: Optional[GpsCoordinates],
        description: Optional[str],
        tz: ZoneInfo,
    ) -> list[str]:
        """Construct exiftool tag arguments respecting image vs. QuickTime video conventions."""
        args: list[str] = []
        is_video = is_video_file(file_path)

        if taken_epoch_utc is not None:
            dt_utc = datetime.fromtimestamp(taken_epoch_utc, tz=timezone.utc)
            dt_local = dt_utc.astimezone(tz)
            utc_str = dt_utc.strftime("%Y:%m:%d %H:%M:%S")
            local_str = dt_local.strftime("%Y:%m:%d %H:%M:%S")
            offset_str = _format_offset(dt_local)
            local_iso = f"{local_str}{offset_str}"

            if is_video:
                # QuickTime atom timestamps MUST be UTC; Keys:CreationDate carries explicit local TZ offset
                args.extend(
                    [
                        f"-QuickTime:CreateDate={utc_str}",
                        f"-QuickTime:ModifyDate={utc_str}",
                        f"-QuickTime:TrackCreateDate={utc_str}",
                        f"-QuickTime:MediaCreateDate={utc_str}",
                        f"-Keys:CreationDate={local_iso}",
                        f"-XMP:CreateDate={local_iso}",
                        f"-XMP:DateTimeOriginal={local_iso}",
                    ]
                )
            else:
                # Standard EXIF DateTimeOriginal is local wall-clock time + OffsetTimeOriginal
                args.extend(
                    [
                        f"-EXIF:DateTimeOriginal={local_str}",
                        f"-EXIF:CreateDate={local_str}",
                        f"-EXIF:ModifyDate={local_str}",
                        f"-EXIF:OffsetTimeOriginal={offset_str}",
                        f"-EXIF:OffsetTimeDigitized={offset_str}",
                        f"-EXIF:OffsetTime={offset_str}",
                        f"-XMP:DateTimeOriginal={local_iso}",
                        f"-XMP:CreateDate={local_iso}",
                    ]
                )

        if gps is not None:
            if is_video:
                coord_str = (
                    f"{gps.latitude:.7f} {gps.longitude:.7f} {gps.altitude:.2f}"
                    if gps.altitude is not None
                    else f"{gps.latitude:.7f} {gps.longitude:.7f}"
                )
                args.extend(
                    [
                        f"-Keys:GPSCoordinates={coord_str}",
                        f"-UserData:GPSCoordinates={coord_str}",
                        f"-XMP:GPSLatitude={gps.latitude:.7f}",
                        f"-XMP:GPSLongitude={gps.longitude:.7f}",
                    ]
                )
            else:
                lat_ref = "N" if gps.latitude >= 0 else "S"
                lon_ref = "E" if gps.longitude >= 0 else "W"
                args.extend(
                    [
                        f"-EXIF:GPSLatitude={abs(gps.latitude):.7f}",
                        f"-EXIF:GPSLatitudeRef={lat_ref}",
                        f"-EXIF:GPSLongitude={abs(gps.longitude):.7f}",
                        f"-EXIF:GPSLongitudeRef={lon_ref}",
                        f"-XMP:GPSLatitude={gps.latitude:.7f}",
                        f"-XMP:GPSLongitude={gps.longitude:.7f}",
                    ]
                )
                if gps.altitude is not None:
                    alt_ref = 0 if gps.altitude >= 0 else 1
                    args.extend(
                        [
                            f"-EXIF:GPSAltitude={abs(gps.altitude):.2f}",
                            f"-EXIF:GPSAltitudeRef={alt_ref}",
                        ]
                    )

        if description:
            if is_video:
                args.extend(
                    [
                        f"-Keys:Description={description}",
                        f"-QuickTime:Description={description}",
                        f"-XMP:Description={description}",
                    ]
                )
            else:
                args.extend(
                    [
                        f"-EXIF:ImageDescription={description}",
                        f"-XMP:Description={description}",
                        f"-IPTC:Caption-Abstract={description}",
                    ]
                )

        return args

    def apply_metadata(
        self,
        file_path: Path,
        *,
        taken_epoch_utc: Optional[int],
        gps: Optional[GpsCoordinates],
        description: Optional[str],
        existing: ExistingMetadata,
        tz: ZoneInfo,
    ) -> MetadataWriteResult:
        """Write Takeout metadata into a media file without overwriting valid existing tags with empty values."""
        # Preserve existing embedded metadata whenever JSON lacks a value
        gps_to_write = gps  # Only non-None if JSON had valid non-zero coords
        desc_to_write = description  # Only non-None if JSON had non-empty description

        args = self.build_write_args(
            file_path,
            taken_epoch_utc=taken_epoch_utc,
            gps=gps_to_write,
            description=desc_to_write,
            tz=tz,
        )

        metadata_written = False
        gps_written = False
        desc_written = False

        if args:
            proc = self._run(["-m", "-overwrite_original"] + args + [str(file_path)])
            if proc.returncode != 0:
                stderr = (proc.stderr or "").strip()
                raise ExifToolError(
                    f"exiftool write failed for {file_path.name} (exit {proc.returncode}): {stderr}"
                )
            metadata_written = True
            gps_written = gps_to_write is not None
            desc_written = bool(desc_to_write)

        # Resolve final capture datetime: JSON timestamp takes precedence, else existing EXIF
        if taken_epoch_utc is not None:
            resolved_dt_utc: Optional[datetime] = datetime.fromtimestamp(
                taken_epoch_utc, tz=timezone.utc
            )
        else:
            resolved_dt_utc = existing.capture_dt_utc

        # Update filesystem mtime to resolved capture timestamp
        if resolved_dt_utc is not None:
            epoch = resolved_dt_utc.timestamp()
            os.utime(file_path, (epoch, epoch))

        return MetadataWriteResult(
            metadata_written=metadata_written,
            gps_written=gps_written,
            description_written=desc_written,
            resolved_dt_utc=resolved_dt_utc,
            has_gps=gps_written or existing.has_gps,
            has_description=desc_written or existing.has_description,
        )

    def rescue_metadata(
        self,
        loser_path: Path,
        winner_path: Path,
        *,
        rescue_gps: bool,
        rescue_description: bool,
        tz: ZoneInfo,
    ) -> tuple[bool, bool]:
        """Copy missing GPS and/or description from a losing duplicate into the winning file.

        Returns (gps_rescued, description_rescued).
        """
        if not rescue_gps and not rescue_description:
            return False, False

        loser_meta = self.read_metadata(loser_path, tz)
        gps_to_write = loser_meta.gps if rescue_gps and loser_meta.has_gps else None
        desc_to_write = (
            loser_meta.description
            if rescue_description and loser_meta.has_description
            else None
        )

        if gps_to_write is None and desc_to_write is None:
            return False, False

        args = self.build_write_args(
            winner_path,
            taken_epoch_utc=None,
            gps=gps_to_write,
            description=desc_to_write,
            tz=tz,
        )
        if not args:
            return False, False

        # Preserve winner's mtime across metadata rescue
        winner_stat = winner_path.stat()
        proc = self._run(["-m", "-overwrite_original"] + args + [str(winner_path)])
        if proc.returncode != 0:
            stderr = (proc.stderr or "").strip()
            raise ExifToolError(
                f"exiftool metadata rescue failed for {winner_path.name}: {stderr}"
            )
        os.utime(winner_path, (winner_stat.st_atime, winner_stat.st_mtime))
        return gps_to_write is not None, desc_to_write is not None
