"""Configuration loading and validation for gphotos-takeout-sync."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Mapping, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import yaml


class ConfigError(ValueError):
    """Raised when application or account configuration is invalid."""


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


@dataclass(frozen=True)
class AccountConfig:
    """Single Google account configuration pointing to an rclone OAuth 2.0 remote."""

    name: str
    remote: str
    path: str = "Takeout"
    enabled: bool = True

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ConfigError("Account 'name' must be a non-empty string")
        if "/" in self.name or "\\" in self.name or ".." in self.name:
            raise ConfigError(f"Account 'name' contains unsafe path characters: {self.name!r}")
        if not self.remote or not self.remote.strip():
            raise ConfigError(f"Account {self.name!r} must specify a non-empty 'remote'")


@dataclass
class AppConfig:
    """Runtime configuration populated from environment variables and CLI overrides."""

    config_dir: Path = field(default_factory=lambda: Path("/config"))
    data_dir: Path = field(default_factory=lambda: Path("/data"))
    staging_dir: Path = field(default_factory=lambda: Path("/staging"))
    photos_dir: Path = field(default_factory=lambda: Path("/photos"))
    dupes_review_dir: Path = field(default_factory=lambda: Path("/dupes_review"))

    schedule_cron: str = "0 3 * * *"
    run_on_startup: bool = False
    dry_run: bool = False
    delete_from_drive: bool = False

    enable_phash_dedupe: bool = True
    phash_threshold: int = 4
    phash_window_hours: int = 24

    rename_pattern: str = "{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}"
    drive_settle_seconds: int = 300
    disk_space_multiplier: float = 2.5

    puid: Optional[int] = None
    pgid: Optional[int] = None
    tz: str = "UTC"
    log_level: str = "INFO"

    @property
    def rclone_config_path(self) -> Path:
        return self.config_dir / "rclone.conf"

    @property
    def accounts_config_path(self) -> Path:
        return self.config_dir / "accounts.yaml"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "sync.db"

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

    return AppConfig(
        config_dir=Path(source.get("CONFIG_DIR", "/config")),
        data_dir=Path(source.get("DATA_DIR", "/data")),
        staging_dir=Path(source.get("STAGING_DIR", "/staging")),
        photos_dir=Path(source.get("PHOTOS_DIR", "/photos")),
        dupes_review_dir=Path(source.get("DUPES_REVIEW_DIR", "/dupes_review")),
        schedule_cron=source.get("SCHEDULE_CRON", "0 3 * * *").strip(),
        run_on_startup=_parse_bool(source.get("RUN_ON_STARTUP"), False),
        dry_run=_parse_bool(source.get("DRY_RUN"), False),
        delete_from_drive=_parse_bool(source.get("DELETE_FROM_DRIVE"), False),
        enable_phash_dedupe=_parse_bool(source.get("ENABLE_PHASH_DEDUPE"), True),
        phash_threshold=_parse_int(source.get("PHASH_THRESHOLD"), 4, minimum=0),
        phash_window_hours=_parse_int(source.get("PHASH_WINDOW_HOURS"), 24, minimum=0),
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
    )


def load_accounts(accounts_path: Path) -> list[AccountConfig]:
    """Load and validate multi-account definitions from accounts.yaml."""
    if not accounts_path.exists():
        return []

    try:
        raw = yaml.safe_load(accounts_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed to parse {accounts_path}: {exc}") from exc

    if raw is None:
        return []
    if not isinstance(raw, dict) or "accounts" not in raw:
        raise ConfigError(f"{accounts_path} must contain a top-level 'accounts' list")

    entries = raw["accounts"]
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise ConfigError(f"'accounts' in {accounts_path} must be a list")

    accounts: list[AccountConfig] = []
    seen_names: set[str] = set()
    for idx, item in enumerate(entries):
        if not isinstance(item, dict):
            raise ConfigError(f"Account entry #{idx + 1} in {accounts_path} must be a mapping")
        name = str(item.get("name", "")).strip()
        remote = str(item.get("remote", "")).strip()
        remote_path = str(item.get("path", "Takeout")).strip()
        enabled_val = item.get("enabled", True)
        if not isinstance(enabled_val, bool):
            enabled_val = _parse_bool(str(enabled_val), True)

        acc = AccountConfig(name=name, remote=remote, path=remote_path, enabled=enabled_val)
        if acc.name in seen_names:
            raise ConfigError(f"Duplicate account name in {accounts_path}: {acc.name!r}")
        seen_names.add(acc.name)
        accounts.append(acc)

    return accounts
