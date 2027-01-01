"""Configuration loading and validation for PhotoUnbox."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Iterable, Mapping, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConfigError(ValueError):
    """Raised when application configuration is invalid."""


class SyncCancelledError(RuntimeError):
    """Raised when an active sync run is cooperatively cancelled by the user."""


VALID_EDIT_POLICIES: frozenset[str] = frozenset({"prefer_skip", "prefer_quarantine", "keep_both"})

DRIVE_SCOPE_READONLY = "https://www.googleapis.com/auth/drive.readonly"
DRIVE_SCOPE_FULL = "https://www.googleapis.com/auth/drive"


def default_google_drive_scope(*, delete_from_drive: bool) -> str:
    """Return the least-privilege default Google Drive OAuth scope for the configured delete policy."""
    return DRIVE_SCOPE_FULL if delete_from_drive else DRIVE_SCOPE_READONLY


def scope_allows_drive_delete(scopes: Optional[Iterable[str]]) -> bool:
    """Return True if the granted OAuth scopes allow deleting files from Google Drive."""
    if not scopes:
        return False
    normalized = {s.strip().rstrip("/") for s in scopes if isinstance(s, str) and s.strip()}
    return DRIVE_SCOPE_FULL in normalized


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


def _parse_email_list(value: Optional[str]) -> tuple[str, ...]:
    if value is None or value.strip() == "":
        return ()
    seen: list[str] = []
    for raw in value.split(","):
        cleaned = raw.strip().lower()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


def _parse_ntfy_url(value: Optional[str]) -> str:
    if value is None or value.strip() == "":
        return ""
    cleaned = value.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigError(
            "Invalid NTFY_URL: must start with http:// or https:// and include a host and topic "
            "(e.g. http://ntfy/photounbox)"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError(
            "Invalid NTFY_URL: embedded credentials (user:pass@host) are not allowed. "
            "Configure Ntfy authentication via the NTFY_TOKEN environment variable instead."
        )
    if parsed.query or parsed.fragment:
        raise ConfigError(
            "Invalid NTFY_URL: query parameters and URL fragments are not allowed. "
            "Provide only the server URL and topic (e.g. https://ntfy.example.com/photounbox) "
            "and configure authentication via NTFY_TOKEN."
        )
    if not parsed.path or parsed.path == "/":
        raise ConfigError(
            f"Invalid NTFY_URL {value!r}: must include a topic path (e.g. http://ntfy/photounbox)"
        )
    return cleaned


def _parse_bearer_token(value: Optional[str], *, env_name: str) -> str:
    if value is None or value.strip() == "":
        return ""
    cleaned = value.strip()
    if "\r" in cleaned or "\n" in cleaned or "\x00" in cleaned:
        raise ConfigError(
            f"Invalid {env_name}: must be a single-line token without control characters."
        )
    if cleaned.lower() == "bearer":
        raise ConfigError(f"Invalid {env_name}: token value cannot be empty.")
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    if not cleaned:
        raise ConfigError(f"Invalid {env_name}: token value cannot be empty.")
    return cleaned


def _parse_ntfy_token(value: Optional[str]) -> str:
    return _parse_bearer_token(value, env_name="NTFY_TOKEN")


def _parse_webhook_url(value: Optional[str]) -> str:
    if value is None or value.strip() == "":
        return ""
    cleaned = value.strip()
    if "\r" in cleaned or "\n" in cleaned or "\x00" in cleaned:
        raise ConfigError("Invalid WEBHOOK_URL: must not contain control characters.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigError(
            "Invalid WEBHOOK_URL: must start with http:// or https:// and include a valid host."
        )
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError(
            "Invalid WEBHOOK_URL: do not embed credentials (user:pass@) in WEBHOOK_URL; "
            "set WEBHOOK_TOKEN instead."
        )
    return cleaned


def _read_secret_env(source: Mapping[str, str], env_name: str) -> str:
    """Read a secret from `<ENV_NAME>` or `<ENV_NAME>_FILE` (Docker/Kubernetes secrets).

    Raises ConfigError if both are set or if the referenced secret file is unreadable or empty.
    """
    raw_val = (source.get(env_name) or "").strip()
    file_env = f"{env_name}_FILE"
    raw_file = (source.get(file_env) or "").strip()

    if raw_val and raw_file:
        raise ConfigError(
            f"Configuration conflict: set either {env_name} or {file_env}, not both."
        )
    if not raw_file:
        return raw_val

    secret_path = Path(raw_file)
    try:
        if not secret_path.is_file():
            raise ConfigError(f"Secret file {file_env}={raw_file!r} does not exist or is not a file.")
        content = secret_path.read_text(encoding="utf-8").strip()
    except ConfigError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(
            f"Could not read secret file {file_env}={raw_file!r}: {type(exc).__name__}"
        ) from exc

    if not content:
        raise ConfigError(f"Secret file {file_env}={raw_file!r} is empty.")
    return content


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
    backup_dir: Path = field(default_factory=lambda: Path("/backups"))

    # Google Cloud OAuth 2.0 Web Application credentials
    google_client_id: str = ""
    google_client_secret: str = ""
    token_encryption_key: str = ""
    base_url: str = "http://localhost:8080"
    google_drive_scope: str = DRIVE_SCOPE_READONLY

    # Built-in Web UI bind settings & optional Google OIDC authentication
    web_host: str = "0.0.0.0"
    web_port: int = 8080
    auth_allowed_emails: tuple[str, ...] = ()
    auth_session_secret: str = ""
    auth_session_ttl_hours: int = 168

    # Notifications (Ntfy & generic JSON webhook) & stale Takeout renewal alerts
    ntfy_url: str = ""
    ntfy_token: str = ""
    webhook_url: str = ""
    webhook_token: str = ""
    stale_export_alert_days: int = 40

    # Schedule & pipeline behavior
    schedule_cron: str = "0 3 * * *"
    backup_cron: str = "0 2 * * *"
    backup_retention_count: int = 7
    run_on_startup: bool = False
    dry_run: bool = False
    delete_from_drive: bool = False
    keep_staging_zips: bool = False
    skip_trashed: bool = True
    purge_trashed_from_library: bool = False

    enable_phash_dedupe: bool = True
    phash_threshold: int = 4
    phash_window_hours: int = 24
    edit_policy: str = "prefer_skip"  # prefer_skip | prefer_quarantine | keep_both
    write_favorites_metadata: bool = True
    write_people_metadata: bool = True

    rename_pattern: str = "{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}"
    drive_settle_seconds: int = 300
    disk_space_multiplier: float = 2.5
    download_workers: int = 3
    extract_workers: int = 2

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

    @property
    def ntfy_enabled(self) -> bool:
        return bool(self.ntfy_url)

    @property
    def webhook_enabled(self) -> bool:
        return bool(self.webhook_url)

    @property
    def notifications_enabled(self) -> bool:
        return bool(self.ntfy_url or self.webhook_url)

    def is_email_allowed(self, email: Optional[str]) -> bool:
        if not email:
            return False
        return email.strip().lower() in self.auth_allowed_emails

    def get_zoneinfo(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.tz)
        except ZoneInfoNotFoundError as exc:
            raise ConfigError(f"Unknown timezone TZ={self.tz!r}") from exc

    def to_public_config_sections(self) -> list[dict[str, object]]:
        """Return all runtime environment settings grouped by category with secrets masked."""
        defaults = AppConfig()

        def _bool_item(
            env: str,
            label: str,
            val: bool,
            default_val: bool,
            description: str,
        ) -> dict[str, object]:
            return {
                "env": env,
                "label": label,
                "value": "true" if val else "false",
                "default_value": "true" if default_val else "false",
                "is_custom": val != default_val,
                "value_type": "boolean",
                "bool_value": val,
                "description": description,
            }

        def _val_item(
            env: str,
            label: str,
            val: str,
            default_val: str,
            is_custom: bool,
            description: str,
            *,
            value_type: str = "code",
            bool_value: Optional[bool] = None,
        ) -> dict[str, object]:
            return {
                "env": env,
                "label": label,
                "value": val,
                "default_value": default_val,
                "is_custom": is_custom,
                "value_type": value_type,
                "bool_value": bool_value,
                "description": description,
            }

        def _secret_item(
            env: str,
            label: str,
            is_set: bool,
            default_label: str,
            description: str,
        ) -> dict[str, object]:
            return {
                "env": env,
                "label": label,
                "value": "Configured" if is_set else default_label,
                "default_value": default_label,
                "is_custom": is_set,
                "value_type": "secret",
                "bool_value": is_set,
                "description": description,
            }

        return [
            {
                "id": "schedule_sync",
                "title": "Schedule & Sync Behavior",
                "icon": "mdi-calendar-clock-outline",
                "items": [
                    _val_item(
                        "SCHEDULE_CRON",
                        "Sync Schedule",
                        self.schedule_cron,
                        defaults.schedule_cron,
                        self.schedule_cron != defaults.schedule_cron,
                        "Cron schedule for automatic background sync runs",
                    ),
                    _val_item(
                        "BACKUP_CRON",
                        "Database Backup Schedule",
                        self.backup_cron or "Disabled",
                        defaults.backup_cron,
                        self.backup_cron != defaults.backup_cron,
                        "Cron schedule for automated nightly SQLite backups (empty disables)",
                    ),
                    _val_item(
                        "BACKUP_RETENTION_COUNT",
                        "Database Backup Retention",
                        f"Keep last {self.backup_retention_count}"
                        if self.backup_retention_count > 0
                        else "Keep all (0)",
                        f"Keep last {defaults.backup_retention_count}",
                        self.backup_retention_count != defaults.backup_retention_count,
                        "Number of SQLite backups retained in BACKUP_DIR (0 disables pruning)",
                    ),
                    _val_item(
                        "TZ",
                        "Timezone",
                        self.tz,
                        defaults.tz,
                        self.tz != defaults.tz,
                        "Timezone used for cron scheduling and photo timestamps",
                    ),
                    _bool_item(
                        "RUN_ON_STARTUP",
                        "Run on Startup",
                        self.run_on_startup,
                        defaults.run_on_startup,
                        "Trigger an immediate sync run when the container starts",
                    ),
                    _bool_item(
                        "DRY_RUN",
                        "Dry-Run Mode",
                        self.dry_run,
                        defaults.dry_run,
                        "Simulate imports without modifying /photos, Drive, or sync.db",
                    ),
                    _bool_item(
                        "DELETE_FROM_DRIVE",
                        "Delete Processed Drive Exports",
                        self.delete_from_drive,
                        defaults.delete_from_drive,
                        "Delete completed Takeout zips from Google Drive after error-free import",
                    ),
                    _bool_item(
                        "KEEP_STAGING_ZIPS",
                        "Keep Staging Zip Archives",
                        self.keep_staging_zips,
                        defaults.keep_staging_zips,
                        "Retain downloaded/local Takeout .zip archives in /staging after completed runs to speed up re-runs and avoid re-downloading",
                    ),
                    _val_item(
                        "DRIVE_SETTLE_SECONDS",
                        "Drive Settle Window",
                        f"{self.drive_settle_seconds}s",
                        f"{defaults.drive_settle_seconds}s",
                        self.drive_settle_seconds != defaults.drive_settle_seconds,
                        "Wait time after last Drive modification before downloading a batch",
                    ),
                    _val_item(
                        "DOWNLOAD_WORKERS",
                        "Parallel Download Workers",
                        str(self.download_workers),
                        str(defaults.download_workers),
                        self.download_workers != defaults.download_workers,
                        "Concurrent Google Drive archive part downloads per batch (1 disables parallel downloads)",
                    ),
                    _val_item(
                        "EXTRACT_WORKERS",
                        "Parallel Extract Workers",
                        str(self.extract_workers),
                        str(defaults.extract_workers),
                        self.extract_workers != defaults.extract_workers,
                        "Concurrent zip extraction workers pipelined behind downloads (1 recommended for HDD, 2+ for SSD)",
                    ),
                ],
            },
            {
                "id": "dedupe_edits",
                "title": "Deduplication, Edits & Naming",
                "icon": "mdi-compare",
                "items": [
                    _bool_item(
                        "ENABLE_PHASH_DEDUPE",
                        "Perceptual Hash Deduplication",
                        self.enable_phash_dedupe,
                        defaults.enable_phash_dedupe,
                        "Detect visually similar duplicates using 64-bit perceptual hashing",
                    ),
                    _val_item(
                        "PHASH_THRESHOLD",
                        "Max pHash Distance",
                        str(self.phash_threshold),
                        str(defaults.phash_threshold),
                        self.phash_threshold != defaults.phash_threshold,
                        "Maximum perceptual hash bit difference (0–64) treated as a duplicate",
                    ),
                    _val_item(
                        "PHASH_WINDOW_HOURS",
                        "pHash Time Window",
                        f"±{self.phash_window_hours}h",
                        f"±{defaults.phash_window_hours}h",
                        self.phash_window_hours != defaults.phash_window_hours,
                        "Capture-time window for comparing perceptual hashes",
                    ),
                    _val_item(
                        "EDIT_POLICY",
                        "Google Photos Edit Policy",
                        self.edit_policy,
                        defaults.edit_policy,
                        self.edit_policy != defaults.edit_policy,
                        "How edited variants and superseded originals are handled",
                    ),
                    _bool_item(
                        "SKIP_TRASHED",
                        "Skip Trashed Media",
                        self.skip_trashed,
                        defaults.skip_trashed,
                        "Skip Google Photos items marked trashed in Takeout metadata",
                    ),
                    _bool_item(
                        "PURGE_TRASHED_FROM_LIBRARY",
                        "Purge Trashed from Library",
                        self.purge_trashed_from_library,
                        defaults.purge_trashed_from_library,
                        "Remove previously imported copies if later marked trashed in Takeout",
                    ),
                    _val_item(
                        "RENAME_PATTERN",
                        "Filename Pattern",
                        self.rename_pattern,
                        defaults.rename_pattern,
                        self.rename_pattern != defaults.rename_pattern,
                        "Template used when organizing imported media into /photos/YYYY/MM/",
                    ),
                    _bool_item(
                        "WRITE_FAVORITES_METADATA",
                        "Embed Favorites Rating",
                        self.write_favorites_metadata,
                        defaults.write_favorites_metadata,
                        "Write Google Photos favorited items as standard XMP:Rating=5",
                    ),
                    _bool_item(
                        "WRITE_PEOPLE_METADATA",
                        "Embed People / Face Tags",
                        self.write_people_metadata,
                        defaults.write_people_metadata,
                        "Write Google Photos people names into XMP-iptcExt:PersonInImage, XMP-dc:Subject, and IPTC:Keywords",
                    ),
                ],
            },
            {
                "id": "oauth_auth",
                "title": "Google OAuth & Access Control",
                "icon": "mdi-shield-lock-outline",
                "items": [
                    _val_item(
                        "BASE_URL",
                        "Public Base URL",
                        self.base_url,
                        defaults.base_url,
                        self.base_url != defaults.base_url,
                        "External URL used to construct OAuth and OIDC callback URLs",
                    ),
                    _val_item(
                        "GOOGLE_DRIVE_SCOPE",
                        "Google Drive OAuth Scope",
                        self.google_drive_scope,
                        default_google_drive_scope(delete_from_drive=self.delete_from_drive),
                        self.google_drive_scope
                        != default_google_drive_scope(delete_from_drive=self.delete_from_drive),
                        "OAuth scope requested when connecting Google accounts (auto-selects drive.readonly when DELETE_FROM_DRIVE=false, or drive when DELETE_FROM_DRIVE=true)",
                    ),
                    _val_item(
                        "GOOGLE_CLIENT_ID",
                        "Google Client ID",
                        self.google_client_id or "Not set",
                        "Not set",
                        bool(self.google_client_id),
                        "Google Cloud OAuth 2.0 Web Application Client ID",
                    ),
                    _secret_item(
                        "GOOGLE_CLIENT_SECRET",
                        "Google Client Secret",
                        bool(self.google_client_secret),
                        "Not set",
                        "OAuth 2.0 Client Secret (never exposed via API)",
                    ),
                    _secret_item(
                        "TOKEN_ENCRYPTION_KEY",
                        "Token Encryption Key",
                        bool(self.token_encryption_key),
                        "Not set",
                        "Required base64-encoded 32-byte (256-bit) AES-256-GCM key used to encrypt Google OAuth refresh tokens at rest in sync.db (never exposed via API)",
                    ),
                    _val_item(
                        "AUTH_ALLOWED_EMAILS",
                        "Web UI Allowed Emails",
                        ", ".join(self.auth_allowed_emails)
                        if self.auth_allowed_emails
                        else "Disabled (open access)",
                        "Disabled (open access)",
                        len(self.auth_allowed_emails) > 0,
                        "Comma-separated Google emails permitted to sign in to the Web UI",
                        value_type="text",
                    ),
                    _secret_item(
                        "AUTH_SESSION_SECRET",
                        "Session Signing Secret",
                        bool(self.auth_session_secret),
                        "Auto-generated",
                        "HMAC key for Web UI login cookies (never exposed via API)",
                    ),
                    _val_item(
                        "AUTH_SESSION_TTL_HOURS",
                        "Session Lifetime",
                        f"{self.auth_session_ttl_hours}h",
                        f"{defaults.auth_session_ttl_hours}h",
                        self.auth_session_ttl_hours != defaults.auth_session_ttl_hours,
                        "How long signed-in Web UI sessions remain valid",
                    ),
                ],
            },
            {
                "id": "storage_runtime",
                "title": "Storage, Runtime & Logging",
                "icon": "mdi-server-outline",
                "items": [
                    _val_item(
                        "PHOTOS_DIR",
                        "Photos Library Path",
                        str(self.photos_dir),
                        str(defaults.photos_dir),
                        self.photos_dir != defaults.photos_dir,
                        "Destination directory for deduplicated chronological media",
                    ),
                    _val_item(
                        "DUPES_REVIEW_DIR",
                        "Dupes Quarantine Path",
                        str(self.dupes_review_dir),
                        str(defaults.dupes_review_dir),
                        self.dupes_review_dir != defaults.dupes_review_dir,
                        "Quarantine directory for lower-resolution visual duplicates",
                    ),
                    _val_item(
                        "DATA_DIR",
                        "App Data Path",
                        str(self.data_dir),
                        str(defaults.data_dir),
                        self.data_dir != defaults.data_dir,
                        "Directory storing SQLite state (sync.db) and per-run logs",
                    ),
                    _val_item(
                        "STAGING_DIR",
                        "Staging Path",
                        str(self.staging_dir),
                        str(defaults.staging_dir),
                        self.staging_dir != defaults.staging_dir,
                        "Temporary workspace for downloaded zips and extraction",
                    ),
                    _val_item(
                        "BACKUP_DIR",
                        "Database Backup Path",
                        str(self.backup_dir),
                        str(defaults.backup_dir),
                        self.backup_dir != defaults.backup_dir,
                        "Directory storing automated nightly SQLite database backups",
                    ),
                    _val_item(
                        "DISK_SPACE_MULTIPLIER",
                        "Disk Space Safety Multiplier",
                        f"{self.disk_space_multiplier:g}×",
                        f"{defaults.disk_space_multiplier:g}×",
                        self.disk_space_multiplier != defaults.disk_space_multiplier,
                        "Required free staging space multiplier before extracting zips",
                    ),
                    _val_item(
                        "WEB_HOST",
                        "Web Server Bind Host",
                        self.web_host,
                        defaults.web_host,
                        self.web_host != defaults.web_host,
                        "Network interface bound by the FastAPI Web UI server",
                    ),
                    _val_item(
                        "WEB_PORT",
                        "Web Server Port",
                        str(self.web_port),
                        str(defaults.web_port),
                        self.web_port != defaults.web_port,
                        "TCP port listened on inside the container",
                    ),
                    _val_item(
                        "LOG_LEVEL",
                        "Log Level",
                        self.log_level,
                        defaults.log_level,
                        self.log_level != defaults.log_level,
                        "Minimum severity emitted to container stdout and run logs",
                    ),
                    _val_item(
                        "RUN_LOG_RETENTION_DAYS",
                        "Run Log Retention",
                        f"{self.run_log_retention_days} days"
                        if self.run_log_retention_days > 0
                        else "0 (disabled)",
                        f"{defaults.run_log_retention_days} days",
                        self.run_log_retention_days != defaults.run_log_retention_days,
                        "Days to retain per-run log files in /data/logs/ (0 disables pruning)",
                    ),
                ],
            },
            {
                "id": "notifications",
                "title": "Notifications",
                "icon": "mdi-bell-outline",
                "items": [
                    _val_item(
                        "NTFY_URL",
                        "Ntfy Topic URL",
                        self.ntfy_url if self.ntfy_url else "Disabled",
                        "Disabled",
                        bool(self.ntfy_url),
                        "Combined Ntfy server URL and topic (e.g. http://ntfy/photounbox) for sync, auth, backup, renewal, and restart alerts",
                        value_type="code" if self.ntfy_url else "text",
                    ),
                    _secret_item(
                        "NTFY_TOKEN",
                        "Ntfy Access Token",
                        bool(self.ntfy_token),
                        "Not set",
                        "Optional Bearer access token (tk_...) for authenticated Ntfy servers (never exposed via API)",
                    ),
                    _secret_item(
                        "WEBHOOK_URL",
                        "Generic Webhook URL",
                        bool(self.webhook_url),
                        "Not set",
                        "Optional HTTP(S) webhook endpoint receiving JSON alert payloads (Discord, Slack, Gotify, Apprise, Home Assistant; masked in UI)",
                    ),
                    _secret_item(
                        "WEBHOOK_TOKEN",
                        "Webhook Bearer Token",
                        bool(self.webhook_token),
                        "Not set",
                        "Optional Authorization: Bearer token sent with WEBHOOK_URL requests (never exposed via API)",
                    ),
                    _val_item(
                        "STALE_EXPORT_ALERT_DAYS",
                        "Stale Takeout Alert Threshold",
                        f"{self.stale_export_alert_days} days"
                        if self.stale_export_alert_days > 0
                        else "Disabled (0)",
                        f"{defaults.stale_export_alert_days} days",
                        self.stale_export_alert_days != defaults.stale_export_alert_days,
                        "Flag an enabled account and send a renewal reminder after this many days without a new Takeout export (0 disables)",
                    ),
                ],
            },
        ]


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
    delete_from_drive = _parse_bool(source.get("DELETE_FROM_DRIVE"), False)
    raw_drive_scope = source.get("GOOGLE_DRIVE_SCOPE", "").strip()
    if raw_drive_scope:
        if delete_from_drive and raw_drive_scope.rstrip("/") == DRIVE_SCOPE_READONLY:
            raise ConfigError(
                "DELETE_FROM_DRIVE=true is incompatible with "
                f"GOOGLE_DRIVE_SCOPE={DRIVE_SCOPE_READONLY}. "
                "Unset GOOGLE_DRIVE_SCOPE (to auto-select full drive scope) or set DELETE_FROM_DRIVE=false."
            )
        drive_scope = raw_drive_scope
    else:
        drive_scope = default_google_drive_scope(delete_from_drive=delete_from_drive)
    google_client_id = source.get("GOOGLE_CLIENT_ID", "").strip()
    google_client_secret = _read_secret_env(source, "GOOGLE_CLIENT_SECRET")
    from .token_crypto import validate_token_encryption_key

    token_encryption_key = validate_token_encryption_key(
        _read_secret_env(source, "TOKEN_ENCRYPTION_KEY")
    )
    auth_session_secret = _read_secret_env(source, "AUTH_SESSION_SECRET")
    ntfy_token = _parse_ntfy_token(_read_secret_env(source, "NTFY_TOKEN"))
    webhook_url = _parse_webhook_url(_read_secret_env(source, "WEBHOOK_URL"))
    webhook_token = _parse_bearer_token(
        _read_secret_env(source, "WEBHOOK_TOKEN"),
        env_name="WEBHOOK_TOKEN",
    )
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
        backup_dir=Path(source.get("BACKUP_DIR", "/backups")),
        google_client_id=google_client_id,
        google_client_secret=google_client_secret,
        token_encryption_key=token_encryption_key,
        base_url=base_url,
        google_drive_scope=drive_scope,
        web_host=source.get("WEB_HOST", "0.0.0.0").strip() or "0.0.0.0",
        web_port=_parse_int(source.get("WEB_PORT"), 8080, minimum=1),
        auth_allowed_emails=auth_allowed_emails,
        auth_session_secret=auth_session_secret,
        auth_session_ttl_hours=_parse_int(source.get("AUTH_SESSION_TTL_HOURS"), 168, minimum=1),
        ntfy_url=_parse_ntfy_url(source.get("NTFY_URL")),
        ntfy_token=ntfy_token,
        webhook_url=webhook_url,
        webhook_token=webhook_token,
        stale_export_alert_days=_parse_int(
            source.get("STALE_EXPORT_ALERT_DAYS"), 40, minimum=0
        ),
        schedule_cron=source.get("SCHEDULE_CRON", "0 3 * * *").strip(),
        backup_cron=source.get("BACKUP_CRON", "0 2 * * *").strip(),
        backup_retention_count=_parse_int(
            source.get("BACKUP_RETENTION_COUNT"), 7, minimum=0
        ),
        run_on_startup=_parse_bool(source.get("RUN_ON_STARTUP"), False),
        dry_run=_parse_bool(source.get("DRY_RUN"), False),
        delete_from_drive=delete_from_drive,
        keep_staging_zips=_parse_bool(source.get("KEEP_STAGING_ZIPS"), False),
        skip_trashed=_parse_bool(source.get("SKIP_TRASHED"), True),
        purge_trashed_from_library=_parse_bool(source.get("PURGE_TRASHED_FROM_LIBRARY"), False),
        enable_phash_dedupe=_parse_bool(source.get("ENABLE_PHASH_DEDUPE"), True),
        phash_threshold=_parse_int(source.get("PHASH_THRESHOLD"), 4, minimum=0),
        phash_window_hours=_parse_int(source.get("PHASH_WINDOW_HOURS"), 24, minimum=0),
        edit_policy=_parse_edit_policy(source.get("EDIT_POLICY"), "prefer_skip"),
        write_favorites_metadata=_parse_bool(source.get("WRITE_FAVORITES_METADATA"), True),
        write_people_metadata=_parse_bool(source.get("WRITE_PEOPLE_METADATA"), True),
        rename_pattern=source.get(
            "RENAME_PATTERN", "{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}"
        ).strip()
        or "{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}",
        drive_settle_seconds=_parse_int(source.get("DRIVE_SETTLE_SECONDS"), 300, minimum=0),
        disk_space_multiplier=disk_mult,
        download_workers=_parse_int(source.get("DOWNLOAD_WORKERS"), 3, minimum=1),
        extract_workers=_parse_int(source.get("EXTRACT_WORKERS"), 2, minimum=1),
        tz=tz_name,
        log_level=source.get("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        run_log_retention_days=_parse_int(source.get("RUN_LOG_RETENTION_DAYS"), 90, minimum=0),
    )
