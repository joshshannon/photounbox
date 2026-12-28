"""Configuration loading and validation for PhotoUnbox."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Mapping, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConfigError(ValueError):
    """Raised when application configuration is invalid."""


class SyncCancelledError(RuntimeError):
    """Raised when an active sync run is cooperatively cancelled by the user."""


VALID_EDIT_POLICIES: frozenset[str] = frozenset({"prefer_skip", "prefer_quarantine", "keep_both"})


def _parse_edit_policy(value: Optional[str], default: str = "prefer_skip") -> str:
    if value is None or value.strip() == "":
        return default
    normalized = value.strip().lower()
    if normalized in VALID_EDIT_POLICIES:
        return normalized
    valid_str = ", ".join(sorted(VALID_EDIT_POLICIES))
    raise ConfigError(f"Invalid EDIT_POLICY value: {value!r} (must be one of: {valid_str})")


def _parse_bool(value: Optional[str], default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    raise ConfigError(f"Invalid boolean value: {value!r}")


def _parse_int(value: Optional[str], default: int, *, minimum: Optional[int] = None) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        parsed = int(value.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid integer value: {value!r}") from exc
    if minimum is not None and parsed < minimum:
        raise ConfigError(f"Value {parsed} must be >= {minimum}")
    return parsed


def _parse_optional_int(value: Optional[str]) -> Optional[int]:
    if value is None or value.strip() == "":
        return None
    try:
        parsed = int(value.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid integer value: {value!r}") from exc
    if parsed < 0:
        raise ConfigError(f"Value {parsed} must be >= 0")
    return parsed


def _parse_email_list(value: Optional[str]) -> tuple[str, ...]:
    if value is None or value.strip() == "":
        return ()
    seen: list[str] = []
    for raw in value.split(","):
        cleaned = raw.strip().lower()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


def validate_account_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise ConfigError("Account name must be a non-empty string")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ConfigError(f"Account name contains unsafe path characters: {cleaned!r}")
    return cleaned


@dataclass
class AppConfig:
    """Runtime configuration populated from environment variables and CLI overrides."""

    data_dir: Path = field(default_factory=lambda: Path("/data"))
    staging_dir: Path = field(default_factory=lambda: Path("/staging"))
    photos_dir: Path = field(default_factory=lambda: Path("/photos"))
    dupes_review_dir: Path = field(default_factory=lambda: Path("/dupes_review"))

    # Google Cloud OAuth 2.0 Web Application credentials
    google_client_id: str = ""
    google_client_secret: str = ""
    base_url: str = "http://localhost:8080"
    google_drive_scope: str = "https://www.googleapis.com/auth/drive"

    # Built-in Web UI bind settings & optional Google OIDC authentication
    web_host: str = "0.0.0.0"
    web_port: int = 8080
    auth_allowed_emails: tuple[str, ...] = ()
    auth_session_secret: str = ""
    auth_session_ttl_hours: int = 168

    # Schedule & pipeline behavior
    schedule_cron: str = "0 3 * * *"
    run_on_startup: bool = False
    dry_run: bool = False
    delete_from_drive: bool = False
    skip_trashed: bool = True
    purge_trashed_from_library: bool = False

    enable_phash_dedupe: bool = True
    phash_threshold: int = 4
    phash_window_hours: int = 24
    edit_policy: str = "prefer_skip"  # prefer_skip | prefer_quarantine | keep_both

    rename_pattern: str = "{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}"
    drive_settle_seconds: int = 300
    disk_space_multiplier: float = 2.5

    puid: Optional[int] = None
    pgid: Optional[int] = None
    tz: str = "UTC"
    log_level: str = "INFO"
    run_log_retention_days: int = 90

    @property
    def db_path(self) -> Path:
        return self.data_dir / "sync.db"

    @property
    def run_logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def oauth_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def oauth_redirect_uri(self) -> str:
        return f"{self.base_url.rstrip('/')}/oauth/callback"

    @property
    def auth_enabled(self) -> bool:
        return len(self.auth_allowed_emails) > 0

    def is_email_allowed(self, email: Optional[str]) -> bool:
        if not email:
            return False
        return email.strip().lower() in self.auth_allowed_emails

    def get_zoneinfo(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.tz)
        except ZoneInfoNotFoundError as exc:
            raise ConfigError(f"Unknown timezone TZ={self.tz!r}") from exc


def load_app_config(env: Optional[Mapping[str, str]] = None) -> AppConfig:
    """Build AppConfig from environment variables (defaults to os.environ)."""
    source = os.environ if env is None else env
    tz_name = source.get("TZ", "UTC").strip() or "UTC"
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"Invalid TZ value: {tz_name!r}") from exc

    disk_mult_raw = source.get("DISK_SPACE_MULTIPLIER", "2.5").strip()
    try:
        disk_mult = float(disk_mult_raw)
    except ValueError as exc:
        raise ConfigError(f"Invalid DISK_SPACE_MULTIPLIER: {disk_mult_raw!r}") from exc
    if disk_mult < 1.0:
        raise ConfigError("DISK_SPACE_MULTIPLIER must be >= 1.0")

    base_url = source.get("BASE_URL", "http://localhost:8080").strip().rstrip("/") or "http://localhost:8080"
    drive_scope = (
        source.get("GOOGLE_DRIVE_SCOPE", "https://www.googleapis.com/auth/drive").strip()
        or "https://www.googleapis.com/auth/drive"
    )
    google_client_id = source.get("GOOGLE_CLIENT_ID", "").strip()
    google_client_secret = source.get("GOOGLE_CLIENT_SECRET", "").strip()
    auth_allowed_emails = _parse_email_list(source.get("AUTH_ALLOWED_EMAILS"))
    if auth_allowed_emails and not (google_client_id and google_client_secret):
        raise ConfigError(
            "AUTH_ALLOWED_EMAILS requires GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to be configured."
        )

    return AppConfig(
        data_dir=Path(source.get("DATA_DIR", "/data")),
        staging_dir=Path(source.get("STAGING_DIR", "/staging")),
        photos_dir=Path(source.get("PHOTOS_DIR", "/photos")),
        dupes_review_dir=Path(source.get("DUPES_REVIEW_DIR", "/dupes_review")),
        google_client_id=google_client_id,
        google_client_secret=google_client_secret,
        base_url=base_url,
        google_drive_scope=drive_scope,
        web_host=source.get("WEB_HOST", "0.0.0.0").strip() or "0.0.0.0",
        web_port=_parse_int(source.get("WEB_PORT"), 8080, minimum=1),
        auth_allowed_emails=auth_allowed_emails,
        auth_session_secret=source.get("AUTH_SESSION_SECRET", "").strip(),
        auth_session_ttl_hours=_parse_int(source.get("AUTH_SESSION_TTL_HOURS"), 168, minimum=1),
        schedule_cron=source.get("SCHEDULE_CRON", "0 3 * * *").strip(),
        run_on_startup=_parse_bool(source.get("RUN_ON_STARTUP"), False),
        dry_run=_parse_bool(source.get("DRY_RUN"), False),
        delete_from_drive=_parse_bool(source.get("DELETE_FROM_DRIVE"), False),
        skip_trashed=_parse_bool(source.get("SKIP_TRASHED"), True),
        purge_trashed_from_library=_parse_bool(source.get("PURGE_TRASHED_FROM_LIBRARY"), False),
        enable_phash_dedupe=_parse_bool(source.get("ENABLE_PHASH_DEDUPE"), True),
        phash_threshold=_parse_int(source.get("PHASH_THRESHOLD"), 4, minimum=0),
        phash_window_hours=_parse_int(source.get("PHASH_WINDOW_HOURS"), 24, minimum=0),
        edit_policy=_parse_edit_policy(source.get("EDIT_POLICY"), "prefer_skip"),
        rename_pattern=source.get(
            "RENAME_PATTERN", "{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}"
        ).strip()
        or "{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}",
        drive_settle_seconds=_parse_int(source.get("DRIVE_SETTLE_SECONDS"), 300, minimum=0),
        disk_space_multiplier=disk_mult,
        puid=_parse_optional_int(source.get("PUID")),
        pgid=_parse_optional_int(source.get("PGID")),
        tz=tz_name,
        log_level=source.get("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        run_log_retention_days=_parse_int(source.get("RUN_LOG_RETENTION_DAYS"), 90, minimum=0),
    )
