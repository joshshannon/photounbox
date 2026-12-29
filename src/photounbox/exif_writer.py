"""ExifTool wrapper for reading, writing, and rescuing standard media metadata."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import selectors
import subprocess
import threading
import time
from typing import Any, Optional, Sequence
import weakref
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
    rating: Optional[int] = None
    people: tuple[str, ...] = ()
    width: Optional[int] = None
    height: Optional[int] = None

    @property
    def has_gps(self) -> bool:
        return self.gps is not None

    @property
    def has_description(self) -> bool:
        return bool(self.description)

    @property
    def is_favorited(self) -> bool:
        return self.rating is not None and self.rating >= 5

    @property
    def has_people(self) -> bool:
        return len(self.people) > 0


@dataclass(frozen=True)
class MetadataWriteResult:
    """Outcome of applying Takeout metadata to a media file."""

    metadata_written: bool
    gps_written: bool
    description_written: bool
    resolved_dt_utc: Optional[datetime]
    has_gps: bool
    has_description: bool
    favorite_written: bool = False
    people_written: bool = False


@dataclass(frozen=True)
class MetadataEnrichResult:
    """Outcome of non-destructively backfilling missing tags into an existing library file."""

    updated: bool
    favorite_written: bool = False
    people_written: bool = False
    people_added: tuple[str, ...] = ()
    gps_written: bool = False
    description_written: bool = False
    has_gps: bool = False
    has_description: bool = False


@dataclass(frozen=True)
class DetailedMediaMetadata:
    """Rich embedded EXIF/XMP/IPTC/QuickTime metadata for Lightbox inspection."""

    exif_available: bool = False
    capture_dt_utc: Optional[datetime] = None
    capture_date_raw: Optional[str] = None
    timezone_offset: Optional[str] = None
    gps: Optional[GpsCoordinates] = None
    description: Optional[str] = None
    rating: Optional[int] = None
    people: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    width: Optional[int] = None
    height: Optional[int] = None
    file_type: Optional[str] = None
    mime_type: Optional[str] = None
    orientation: Optional[int] = None
    color_space: Optional[str] = None
    camera_make: Optional[str] = None
    camera_model: Optional[str] = None
    lens_model: Optional[str] = None
    software: Optional[str] = None
    focal_length_mm: Optional[float] = None
    focal_length_35mm: Optional[int] = None
    aperture: Optional[float] = None
    exposure_time: Optional[float] = None
    shutter_speed: Optional[str] = None
    iso: Optional[int] = None
    exposure_bias: Optional[float] = None
    flash: Optional[str] = None
    white_balance: Optional[str] = None
    duration_seconds: Optional[float] = None
    frame_rate: Optional[float] = None
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    bitrate_bps: Optional[int] = None

    @property
    def is_favorited(self) -> bool:
        return self.rating is not None and self.rating >= 5

    def to_dict(self) -> dict[str, Any]:
        gps_dict: Optional[dict[str, Any]] = None
        if self.gps is not None:
            lat_str = f"{self.gps.latitude:.7f}".rstrip("0").rstrip(".")
            lon_str = f"{self.gps.longitude:.7f}".rstrip("0").rstrip(".")
            gps_dict = {
                "latitude": round(self.gps.latitude, 7),
                "longitude": round(self.gps.longitude, 7),
                "altitude": round(self.gps.altitude, 2) if self.gps.altitude is not None else None,
                "maps_url": f"https://www.google.com/maps?q={lat_str},{lon_str}",
            }
        megapixels: Optional[float] = None
        if self.width and self.height:
            megapixels = round((self.width * self.height) / 1_000_000.0, 2)
        return {
            "exif_available": self.exif_available,
            "capture_date_utc": self.capture_dt_utc.isoformat() if self.capture_dt_utc else None,
            "capture_date_raw": self.capture_date_raw,
            "timezone_offset": self.timezone_offset,
            "gps": gps_dict,
            "description": self.description,
            "rating": self.rating,
            "favorited": self.is_favorited,
            "people": list(self.people),
            "keywords": list(self.keywords),
            "width": self.width,
            "height": self.height,
            "megapixels": megapixels,
            "file_type": self.file_type,
            "mime_type": self.mime_type,
            "orientation": self.orientation,
            "color_space": self.color_space,
            "camera_make": self.camera_make,
            "camera_model": self.camera_model,
            "lens_model": self.lens_model,
            "software": self.software,
            "focal_length_mm": self.focal_length_mm,
            "focal_length_35mm": self.focal_length_35mm,
            "aperture": self.aperture,
            "exposure_time": self.exposure_time,
            "shutter_speed": self.shutter_speed,
            "iso": self.iso,
            "exposure_bias": self.exposure_bias,
            "flash": self.flash,
            "white_balance": self.white_balance,
            "duration_seconds": self.duration_seconds,
            "frame_rate": self.frame_rate,
            "video_codec": self.video_codec,
            "audio_codec": self.audio_codec,
            "bitrate_bps": self.bitrate_bps,
        }


def _dedupe_names(names: Sequence[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    seen_lower: set[str] = set()
    for raw in names:
        if not isinstance(raw, str):
            continue
        val = raw.strip()
        if not val:
            continue
        key = val.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            cleaned.append(val)
    return tuple(cleaned)


def _extract_string_list(tags: dict[str, Any], keys: tuple[str, ...]) -> tuple[str, ...]:
    raw_items: list[str] = []
    for key in keys:
        val = tags.get(key)
        if isinstance(val, str):
            raw_items.append(val)
        elif isinstance(val, list):
            for entry in val:
                if isinstance(entry, str):
                    raw_items.append(entry)
    return _dedupe_names(raw_items)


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
                parsed = int(float(val))
                if parsed > 0:
                    return parsed
            except (TypeError, ValueError):
                continue
    return None


def _extract_float(
    tags: dict[str, Any],
    keys: tuple[str, ...],
    *,
    allow_zero: bool = False,
    allow_negative: bool = False,
) -> Optional[float]:
    for key in keys:
        val = tags.get(key)
        if val is not None and val != "":
            try:
                parsed = float(val)
                if parsed < 0 and not allow_negative:
                    continue
                if parsed == 0 and not allow_zero:
                    continue
                return parsed
            except (TypeError, ValueError):
                continue
    return None


def _extract_str(tags: dict[str, Any], keys: tuple[str, ...]) -> Optional[str]:
    for key in keys:
        val = tags.get(key)
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned:
                return cleaned
        elif isinstance(val, (int, float)) and not isinstance(val, bool):
            return str(val)
    return None


def _format_shutter_speed(seconds: Optional[float]) -> Optional[str]:
    if seconds is None or seconds <= 0:
        return None
    if seconds >= 0.5:
        formatted = f"{seconds:.1f}".rstrip("0").rstrip(".")
        return f"{formatted} s"
    denom = max(1, round(1.0 / seconds))
    return f"1/{denom} s"


def _format_color_space(tags: dict[str, Any]) -> Optional[str]:
    profile = _extract_str(
        tags,
        ("ICC_Profile:ProfileDescription", "XMP-exif:ColorSpace"),
    )
    if profile:
        return profile
    raw = _first_present(tags, ("ExifIFD:ColorSpace", "EXIF:ColorSpace"))
    if raw is not None:
        try:
            code = int(raw)
            if code == 1:
                return "sRGB"
            if code == 2:
                return "Adobe RGB"
            if code == 65535:
                return "Uncalibrated"
        except (TypeError, ValueError):
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    qt_profile = _extract_str(tags, ("QuickTime:ColorProfiles",))
    if qt_profile and qt_profile.lower() not in {"nclx", "prof", "ricc"}:
        return qt_profile
    return None


def _format_flash(raw: Any) -> Optional[str]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return None
        try:
            code = int(cleaned)
        except ValueError:
            return cleaned
    else:
        try:
            code = int(raw)
        except (TypeError, ValueError):
            return None
    if code & 0x20:
        return "No flash function"
    return "Fired" if (code & 0x01) else "Off"


def _format_white_balance(raw: Any) -> Optional[str]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return None
        try:
            code = int(cleaned)
        except ValueError:
            return cleaned
    else:
        try:
            code = int(raw)
        except (TypeError, ValueError):
            return None
    if code == 0:
        return "Auto"
    if code == 1:
        return "Manual"
    return None


def _args_safe_for_stay_open(args: list[str]) -> bool:
    """Return False if any arg cannot be passed unambiguously as a single `-@ -` line."""
    for arg in args:
        if not arg or "\n" in arg or "\r" in arg or "\x00" in arg:
            return False
        if arg.startswith("#"):
            return False
    return True


def _terminate_process(proc: Optional[subprocess.Popen[bytes]], *, graceful: bool = True) -> None:
    """Shut down and reap a persistent exiftool process cleanly."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            if graceful and proc.stdin is not None:
                try:
                    proc.stdin.write(b"-stay_open\nFalse\n")
                    proc.stdin.flush()
                except OSError:
                    pass
                try:
                    proc.stdin.close()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    pass

            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass

            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def _shutdown_proc_ref(
    proc_ref: list[Optional[subprocess.Popen[bytes]]],
    *,
    graceful: bool = True,
) -> None:
    proc = proc_ref[0]
    proc_ref[0] = None
    _terminate_process(proc, graceful=graceful)


class ExifToolWrapper:
    """Defensive wrapper around `exiftool` using persistent `-stay_open` mode by default."""

    def __init__(
        self,
        exiftool_bin: str = "exiftool",
        *,
        stay_open: bool = True,
        command_timeout: float = 120.0,
    ) -> None:
        self.exiftool_bin = exiftool_bin
        self.stay_open = stay_open
        self.command_timeout = command_timeout
        self._lock = threading.RLock()
        self._proc_ref: list[Optional[subprocess.Popen[bytes]]] = [None]
        self._seq = 0
        self._finalizer = weakref.finalize(self, _shutdown_proc_ref, self._proc_ref)

    @property
    def worker_pid(self) -> Optional[int]:
        """PID of the currently running persistent exiftool worker, or None if not running."""
        with self._lock:
            proc = self._proc_ref[0]
            if proc is not None and proc.poll() is None:
                return proc.pid
            return None

    @property
    def is_running(self) -> bool:
        """Return True if a persistent exiftool worker process is currently alive."""
        return self.worker_pid is not None

    def close(self) -> None:
        """Gracefully stop the persistent exiftool worker if running."""
        with self._lock:
            proc = self._proc_ref[0]
            if proc is not None:
                logger.debug("Stopping persistent exiftool -stay_open worker (pid=%s)", proc.pid)
            _shutdown_proc_ref(self._proc_ref, graceful=True)

    def __enter__(self) -> "ExifToolWrapper":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _start_process_locked(self) -> subprocess.Popen[bytes]:
        proc = self._proc_ref[0]
        if proc is not None and proc.poll() is None:
            return proc
        if proc is not None:
            _shutdown_proc_ref(self._proc_ref, graceful=False)
        try:
            proc = subprocess.Popen(
                [self.exiftool_bin, "-stay_open", "True", "-@", "-"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except FileNotFoundError as exc:
            raise ExifToolError(f"exiftool binary not found: {self.exiftool_bin}") from exc
        self._proc_ref[0] = proc
        logger.debug("Started persistent exiftool -stay_open worker (pid=%d)", proc.pid)
        return proc

    def _run_oneshot(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        cmd = [self.exiftool_bin] + args
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=self.command_timeout,
            )
        except FileNotFoundError as exc:
            raise ExifToolError(f"exiftool binary not found: {self.exiftool_bin}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ExifToolError(
                f"exiftool timed out after {self.command_timeout:g}s"
            ) from exc

    def _run_stay_open(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        cmd = [self.exiftool_bin] + args
        with self._lock:
            for attempt in range(2):
                proc = self._start_process_locked()
                assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

                self._seq += 1
                seq = self._seq
                stdout_sentinel = f"{{ready{seq}}}\n".encode("ascii")
                stdout_sentinel_crlf = f"{{ready{seq}}}\r\n".encode("ascii")
                status_re = re.compile(
                    rf"(?:^|\r?\n)__photounbox_status_{seq}=(\d+)\r?\n$".encode("ascii")
                )

                payload = (
                    "\n".join(
                        [
                            *args,
                            "-echo4",
                            f"__photounbox_status_{seq}=${{status}}",
                            f"-execute{seq}",
                        ]
                    )
                    + "\n"
                ).encode("utf-8")

                try:
                    in_fd = proc.stdin.fileno()
                    view = memoryview(payload)
                    while view:
                        written = os.write(in_fd, view)
                        view = view[written:]
                except OSError:
                    logger.warning("Persistent exiftool pipe closed before write; restarting worker")
                    _shutdown_proc_ref(self._proc_ref, graceful=False)
                    if attempt == 0:
                        continue
                    raise ExifToolError("Failed to communicate with persistent exiftool worker")

                out_fd = proc.stdout.fileno()
                err_fd = proc.stderr.fileno()
                out_chunks = bytearray()
                err_chunks = bytearray()
                stdout_done = False
                stderr_done = False
                eof_hit = False
                returncode = 1
                deadline = time.monotonic() + self.command_timeout

                with selectors.DefaultSelector() as sel:
                    sel.register(out_fd, selectors.EVENT_READ, data="stdout")
                    sel.register(err_fd, selectors.EVENT_READ, data="stderr")

                    while not (stdout_done and stderr_done):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            logger.warning(
                                "Persistent exiftool worker timed out after %gs; terminating",
                                self.command_timeout,
                            )
                            _shutdown_proc_ref(self._proc_ref, graceful=False)
                            raise ExifToolError(
                                f"exiftool timed out after {self.command_timeout:g}s"
                            )
                        events = sel.select(timeout=min(remaining, 1.0))
                        for key, _mask in events:
                            chunk = os.read(key.fd, 65536)
                            if not chunk:
                                sel.unregister(key.fd)
                                eof_hit = True
                                if key.data == "stdout":
                                    stdout_done = True
                                else:
                                    stderr_done = True
                                continue

                            if key.data == "stdout":
                                out_chunks.extend(chunk)
                                if out_chunks.endswith(stdout_sentinel):
                                    del out_chunks[-len(stdout_sentinel) :]
                                    sel.unregister(key.fd)
                                    stdout_done = True
                                elif out_chunks.endswith(stdout_sentinel_crlf):
                                    del out_chunks[-len(stdout_sentinel_crlf) :]
                                    sel.unregister(key.fd)
                                    stdout_done = True
                            else:
                                err_chunks.extend(chunk)
                                match = status_re.search(err_chunks)
                                if match is not None:
                                    returncode = int(match.group(1))
                                    cut_at = match.start()
                                    if cut_at > 0:
                                        if err_chunks[cut_at : cut_at + 2] == b"\r\n":
                                            cut_at += 2
                                        elif err_chunks[cut_at : cut_at + 1] in (b"\n", b"\r"):
                                            cut_at += 1
                                    del err_chunks[cut_at:]
                                    sel.unregister(key.fd)
                                    stderr_done = True

                if eof_hit:
                    exit_code = proc.poll()
                    logger.warning(
                        "Persistent exiftool worker exited unexpectedly (code=%s); will restart on next command",
                        exit_code,
                    )
                    _shutdown_proc_ref(self._proc_ref, graceful=False)
                    stderr_text = err_chunks.decode("utf-8", errors="replace")
                    if not stderr_text.strip():
                        stderr_text = f"exiftool worker exited unexpectedly (code={exit_code})"
                    return subprocess.CompletedProcess(
                        cmd,
                        returncode=exit_code if exit_code not in (None, 0) else 1,
                        stdout=out_chunks.decode("utf-8", errors="replace"),
                        stderr=stderr_text,
                    )

                return subprocess.CompletedProcess(
                    cmd,
                    returncode=returncode,
                    stdout=out_chunks.decode("utf-8", errors="replace"),
                    stderr=err_chunks.decode("utf-8", errors="replace"),
                )

            raise ExifToolError("Failed to execute exiftool command")

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        if not self.stay_open or not _args_safe_for_stay_open(args):
            return self._run_oneshot(args)
        return self._run_stay_open(args)

    def _read_raw_tags(self, file_path: Path) -> Optional[dict[str, Any]]:
        """Invoke exiftool and return the raw -G1 numeric tag dictionary, or None on error."""
        proc = self._run(["-j", "-n", "-G1", "-a", "-s", str(file_path)])
        if proc.returncode != 0 or not proc.stdout.strip():
            logger.debug("exiftool read returned code %d for %s: %s", proc.returncode, file_path, proc.stderr)
            return None

        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return None
        if not payload or not isinstance(payload[0], dict):
            return None
        return payload[0]

    def _parse_core_tags(
        self,
        tags: dict[str, Any],
        *,
        is_video: bool,
        tz: ZoneInfo,
    ) -> tuple[ExistingMetadata, Optional[str], Optional[str]]:
        """Parse core metadata fields plus raw capture date string and timezone offset."""
        capture_dt: Optional[datetime] = None
        capture_raw: Optional[str] = None
        tz_offset: Optional[str] = None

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
                raw_val = tags.get(key)
                capture_dt = _parse_exif_datetime(
                    raw_val,
                    offset_hint=None,
                    default_tz=tz,
                    assume_utc_if_naive=assume_utc,
                )
                if capture_dt is not None:
                    if isinstance(raw_val, str) and raw_val.strip():
                        capture_raw = raw_val.strip()
                        match = EXIF_DATE_RE.match(capture_raw)
                        if match and match.group(7):
                            tz_offset = "+00:00" if match.group(7) == "Z" else match.group(7)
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
                raw_val = tags.get(key)
                hint = offset_orig if key.startswith(("ExifIFD:", "EXIF:")) else None
                capture_dt = _parse_exif_datetime(
                    raw_val,
                    offset_hint=hint,
                    default_tz=tz,
                    assume_utc_if_naive=False,
                )
                if capture_dt is not None:
                    if isinstance(raw_val, str) and raw_val.strip():
                        capture_raw = raw_val.strip()
                        match = EXIF_DATE_RE.match(capture_raw)
                        if match and match.group(7):
                            tz_offset = "+00:00" if match.group(7) == "Z" else match.group(7)
                        elif isinstance(hint, str) and hint.strip():
                            tz_offset = hint.strip()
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

        rating: Optional[int] = None
        for key in ("XMP-xmp:Rating", "XMP:Rating", "IFD0:Rating"):
            val = tags.get(key)
            if val is not None and val != "":
                try:
                    rating = int(float(val))
                    break
                except (TypeError, ValueError):
                    continue

        people = _extract_string_list(
            tags,
            ("XMP-iptcExt:PersonInImage", "XMP:PersonInImage"),
        )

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

        existing = ExistingMetadata(
            capture_dt_utc=capture_dt,
            gps=gps,
            description=description,
            rating=rating,
            people=people,
            width=width,
            height=height,
        )
        return existing, capture_raw, tz_offset

    def read_metadata(self, file_path: Path, tz: ZoneInfo) -> ExistingMetadata:
        """Read existing capture date, GPS, description, and dimensions from a file."""
        tags = self._read_raw_tags(file_path)
        if tags is None:
            return ExistingMetadata()
        existing, _raw, _offset = self._parse_core_tags(
            tags,
            is_video=is_video_file(file_path),
            tz=tz,
        )
        return existing

    def read_detailed_metadata(self, file_path: Path, tz: ZoneInfo) -> DetailedMediaMetadata:
        """Read rich embedded EXIF/XMP/IPTC/QuickTime metadata for lightbox display."""
        tags = self._read_raw_tags(file_path)
        if tags is None:
            return DetailedMediaMetadata(exif_available=False)

        is_video = is_video_file(file_path)
        core, capture_raw, tz_offset = self._parse_core_tags(tags, is_video=is_video, tz=tz)

        keywords = _extract_string_list(
            tags,
            ("XMP-dc:Subject", "XMP:Subject", "IPTC:Keywords"),
        )

        camera_make = _extract_str(
            tags,
            ("IFD0:Make", "EXIF:Make", "Keys:Make", "QuickTime:Make", "UserData:Make"),
        )
        camera_model = _extract_str(
            tags,
            ("IFD0:Model", "EXIF:Model", "Keys:Model", "QuickTime:Model", "UserData:Model"),
        )
        lens_model = _extract_str(
            tags,
            (
                "ExifIFD:LensModel",
                "EXIF:LensModel",
                "XMP-exifEX:LensModel",
                "Composite:LensID",
                "ExifIFD:LensInfo",
            ),
        )
        software = _extract_str(
            tags,
            (
                "IFD0:Software",
                "EXIF:Software",
                "Keys:Software",
                "QuickTime:Software",
                "XMP-xmp:CreatorTool",
            ),
        )

        focal_length_mm = _extract_float(
            tags,
            ("ExifIFD:FocalLength", "EXIF:FocalLength", "Composite:FocalLength"),
        )
        if focal_length_mm is not None:
            focal_length_mm = round(focal_length_mm, 2)

        focal_length_35mm = _extract_int(
            tags,
            (
                "ExifIFD:FocalLengthIn35mmFormat",
                "EXIF:FocalLengthIn35mmFormat",
                "Composite:FocalLength35efl",
            ),
        )

        aperture = _extract_float(
            tags,
            ("ExifIFD:FNumber", "EXIF:FNumber", "Composite:Aperture"),
        )
        if aperture is not None:
            aperture = round(aperture, 2)

        exposure_time = _extract_float(
            tags,
            ("ExifIFD:ExposureTime", "EXIF:ExposureTime", "Composite:ShutterSpeed"),
        )
        shutter_speed = _format_shutter_speed(exposure_time)

        iso = _extract_int(
            tags,
            ("ExifIFD:ISO", "EXIF:ISO", "ExifIFD:RecommendedExposureIndex"),
        )

        exposure_bias = _extract_float(
            tags,
            ("ExifIFD:ExposureCompensation", "EXIF:ExposureCompensation"),
            allow_zero=True,
            allow_negative=True,
        )
        if exposure_bias is not None:
            exposure_bias = round(exposure_bias, 2)

        flash = _format_flash(_first_present(tags, ("ExifIFD:Flash", "EXIF:Flash")))
        white_balance = _format_white_balance(
            _first_present(tags, ("ExifIFD:WhiteBalance", "EXIF:WhiteBalance"))
        )

        duration_seconds: Optional[float] = None
        frame_rate: Optional[float] = None
        video_codec: Optional[str] = None
        audio_codec: Optional[str] = None
        bitrate_bps: Optional[int] = None
        if is_video:
            duration_seconds = _extract_float(
                tags,
                (
                    "QuickTime:Duration",
                    "Track1:TrackDuration",
                    "Composite:Duration",
                    "Matroska:Duration",
                    "RIFF:Duration",
                ),
            )
            if duration_seconds is not None:
                duration_seconds = round(duration_seconds, 2)
            frame_rate = _extract_float(
                tags,
                (
                    "Track1:VideoFrameRate",
                    "QuickTime:VideoFrameRate",
                    "Matroska:VideoFrameRate",
                    "RIFF:VideoFrameRate",
                ),
            )
            if frame_rate is not None:
                frame_rate = round(frame_rate, 2)
            video_codec = _extract_str(
                tags,
                (
                    "Track1:CompressorName",
                    "Track1:CompressorID",
                    "Matroska:VideoCodecID",
                    "RIFF:VideoCodec",
                ),
            )
            audio_codec = _extract_str(
                tags,
                (
                    "Track2:AudioFormat",
                    "Track1:AudioFormat",
                    "QuickTime:AudioFormat",
                    "Matroska:AudioCodecID",
                ),
            )
            bitrate_bps = _extract_int(tags, ("Composite:AvgBitrate", "QuickTime:AvgBitrate"))

        return DetailedMediaMetadata(
            exif_available=True,
            capture_dt_utc=core.capture_dt_utc,
            capture_date_raw=capture_raw,
            timezone_offset=tz_offset,
            gps=core.gps,
            description=core.description,
            rating=core.rating,
            people=core.people,
            keywords=keywords,
            width=core.width,
            height=core.height,
            file_type=_extract_str(tags, ("File:FileType", "File:FileTypeExtension")),
            mime_type=_extract_str(tags, ("File:MIMEType",)),
            orientation=_extract_int(tags, ("IFD0:Orientation", "EXIF:Orientation")),
            color_space=_format_color_space(tags),
            camera_make=camera_make,
            camera_model=camera_model,
            lens_model=lens_model,
            software=software,
            focal_length_mm=focal_length_mm,
            focal_length_35mm=focal_length_35mm,
            aperture=aperture,
            exposure_time=exposure_time,
            shutter_speed=shutter_speed,
            iso=iso,
            exposure_bias=exposure_bias,
            flash=flash,
            white_balance=white_balance,
            duration_seconds=duration_seconds,
            frame_rate=frame_rate,
            video_codec=video_codec,
            audio_codec=audio_codec,
            bitrate_bps=bitrate_bps,
        )

    def build_write_args(
        self,
        file_path: Path,
        *,
        taken_epoch_utc: Optional[int],
        gps: Optional[GpsCoordinates],
        description: Optional[str],
        tz: ZoneInfo,
        favorited: bool = False,
        people: Sequence[str] = (),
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

        if favorited:
            args.append("-XMP:Rating=5")

        clean_people = _dedupe_names(people)
        for person in clean_people:
            # Remove-then-add makes list writes 100% idempotent without clobbering existing tags
            args.extend(
                [
                    f"-XMP-iptcExt:PersonInImage-={person}",
                    f"-XMP-iptcExt:PersonInImage+={person}",
                    f"-XMP-dc:Subject-={person}",
                    f"-XMP-dc:Subject+={person}",
                ]
            )
            if not is_video:
                args.extend(
                    [
                        f"-IPTC:Keywords-={person}",
                        f"-IPTC:Keywords+={person}",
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
        favorited: bool = False,
        people: Sequence[str] = (),
    ) -> MetadataWriteResult:
        """Write Takeout metadata into a media file without overwriting valid existing tags with empty values."""
        # Preserve existing embedded metadata whenever JSON lacks a value
        gps_to_write = gps  # Only non-None if JSON had valid non-zero coords
        desc_to_write = description  # Only non-None if JSON had non-empty description
        fav_to_write = bool(favorited)
        people_to_write = _dedupe_names(people)

        args = self.build_write_args(
            file_path,
            taken_epoch_utc=taken_epoch_utc,
            gps=gps_to_write,
            description=desc_to_write,
            tz=tz,
            favorited=fav_to_write,
            people=people_to_write,
        )

        metadata_written = False
        gps_written = False
        desc_written = False
        fav_written = False
        people_written = False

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
            fav_written = fav_to_write
            people_written = len(people_to_write) > 0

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
            favorite_written=fav_written,
            people_written=people_written,
        )

    def enrich_existing_file(
        self,
        file_path: Path,
        *,
        tz: ZoneInfo,
        favorited: bool = False,
        people: Sequence[str] = (),
        gps: Optional[GpsCoordinates] = None,
        description: Optional[str] = None,
        dry_run: bool = False,
    ) -> MetadataEnrichResult:
        """Non-destructively embed only missing Favorite, People, GPS, or description tags.

        Preserves existing tags and filesystem mtime/atime. Skips exiftool write when
        all requested tags are already embedded.
        """
        existing = self.read_metadata(file_path, tz)
        write_fav = bool(favorited and not existing.is_favorited)
        existing_people_lower = {p.lower() for p in existing.people}
        write_people = tuple(
            p for p in _dedupe_names(people) if p.lower() not in existing_people_lower
        )
        write_gps = gps if (gps is not None and not existing.has_gps) else None
        write_desc = description if (description and not existing.has_description) else None

        if not (write_fav or write_people or write_gps is not None or write_desc):
            return MetadataEnrichResult(
                updated=False,
                has_gps=existing.has_gps,
                has_description=existing.has_description,
            )

        if dry_run:
            return MetadataEnrichResult(
                updated=True,
                favorite_written=write_fav,
                people_written=len(write_people) > 0,
                people_added=write_people,
                gps_written=write_gps is not None,
                description_written=bool(write_desc),
                has_gps=existing.has_gps or (write_gps is not None),
                has_description=existing.has_description or bool(write_desc),
            )

        args = self.build_write_args(
            file_path,
            taken_epoch_utc=None,
            gps=write_gps,
            description=write_desc,
            tz=tz,
            favorited=write_fav,
            people=write_people,
        )
        file_stat = file_path.stat()
        proc = self._run(["-m", "-overwrite_original"] + args + [str(file_path)])
        if proc.returncode != 0:
            stderr = (proc.stderr or "").strip()
            raise ExifToolError(
                f"exiftool metadata backfill failed for {file_path.name} (exit {proc.returncode}): {stderr}"
            )
        os.utime(file_path, (file_stat.st_atime, file_stat.st_mtime))
        return MetadataEnrichResult(
            updated=True,
            favorite_written=write_fav,
            people_written=len(write_people) > 0,
            people_added=write_people,
            gps_written=write_gps is not None,
            description_written=bool(write_desc),
            has_gps=existing.has_gps or (write_gps is not None),
            has_description=existing.has_description or bool(write_desc),
        )

    def rescue_metadata(
        self,
        loser_path: Path,
        winner_path: Path,
        *,
        rescue_gps: bool,
        rescue_description: bool,
        tz: ZoneInfo,
        rescue_favorite: bool = True,
        rescue_people: bool = True,
    ) -> tuple[bool, bool]:
        """Copy missing GPS, description, favorite rating, and people tags from a loser to winner.

        Returns (gps_rescued, description_rescued).
        """
        if not (rescue_gps or rescue_description or rescue_favorite or rescue_people):
            return False, False

        loser_meta = self.read_metadata(loser_path, tz)
        gps_to_write = loser_meta.gps if rescue_gps and loser_meta.has_gps else None
        desc_to_write = (
            loser_meta.description
            if rescue_description and loser_meta.has_description
            else None
        )
        fav_to_write = bool(rescue_favorite and loser_meta.is_favorited)
        people_to_write = loser_meta.people if rescue_people and loser_meta.has_people else ()

        if (
            gps_to_write is None
            and desc_to_write is None
            and not fav_to_write
            and not people_to_write
        ):
            return False, False

        # Avoid touching winner if favorite/people are already present and no GPS/desc is needed
        if fav_to_write or people_to_write:
            winner_meta = self.read_metadata(winner_path, tz)
            if winner_meta.is_favorited:
                fav_to_write = False
            if people_to_write:
                winner_people_lower = {p.lower() for p in winner_meta.people}
                people_to_write = tuple(
                    p for p in people_to_write if p.lower() not in winner_people_lower
                )

        if (
            gps_to_write is None
            and desc_to_write is None
            and not fav_to_write
            and not people_to_write
        ):
            return False, False

        args = self.build_write_args(
            winner_path,
            taken_epoch_utc=None,
            gps=gps_to_write,
            description=desc_to_write,
            tz=tz,
            favorited=fav_to_write,
            people=people_to_write,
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
