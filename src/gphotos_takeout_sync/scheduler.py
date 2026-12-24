"""Lightweight pure-Python 5-field cron scheduler with graceful shutdown."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import signal
import threading
from typing import Callable

from .config import AppConfig, ConfigError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CronSchedule:
    """Standard 5-field cron schedule: minute hour day-of-month month day-of-week."""

    minutes: frozenset[int]
    hours: frozenset[int]
    days_of_month: frozenset[int]
    months: frozenset[int]
    days_of_week: frozenset[int]  # 0=Sun..6=Sat (standard cron)
    dom_restricted: bool
    dow_restricted: bool

    def matches(self, dt: datetime) -> bool:
        if dt.minute not in self.minutes:
            return False
        if dt.hour not in self.hours:
            return False
        if dt.month not in self.months:
            return False
        # Python weekday(): Mon=0..Sun=6 -> cron dow: Sun=0, Mon=1..Sat=6
        cron_dow = (dt.weekday() + 1) % 7
        dom_ok = dt.day in self.days_of_month
        dow_ok = cron_dow in self.days_of_week
        if self.dom_restricted and self.dow_restricted:
            return dom_ok or dow_ok
        return dom_ok and dow_ok


def _parse_cron_field(field: str, min_val: int, max_val: int, *, allow_seven_as_zero: bool = False) -> tuple[frozenset[int], bool]:
    field = field.strip()
    if field == "*":
        return frozenset(range(min_val, max_val + 1)), False

    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            raise ConfigError(f"Empty token in cron field: {field!r}")
        if "/" in part:
            range_part, step_part = part.split("/", 1)
            try:
                step = int(step_part)
            except ValueError as exc:
                raise ConfigError(f"Invalid cron step: {part!r}") from exc
            if step <= 0:
                raise ConfigError(f"Cron step must be > 0: {part!r}")
        else:
            range_part = part
            step = 1

        if range_part == "*":
            start, end = min_val, max_val
        elif "-" in range_part:
            lo_s, hi_s = range_part.split("-", 1)
            try:
                start, end = int(lo_s), int(hi_s)
            except ValueError as exc:
                raise ConfigError(f"Invalid cron range: {part!r}") from exc
        else:
            try:
                val = int(range_part)
            except ValueError as exc:
                raise ConfigError(f"Invalid cron value: {part!r}") from exc
            start = end = val

        if allow_seven_as_zero:
            if start == 7:
                start = 0
            if end == 7:
                end = 0
                if start == 0:
                    values.add(0)
                    continue

        if start < min_val or end > max_val or start > end:
            raise ConfigError(
                f"Cron value out of bounds ({min_val}..{max_val}): {part!r}"
            )
        values.update(range(start, end + 1, step))

    if not values:
        raise ConfigError(f"Cron field produced empty set: {field!r}")
    return frozenset(values), True


def parse_cron(expr: str) -> CronSchedule:
    """Parse a 5-field cron expression."""
    parts = expr.strip().split()
    if len(parts) != 5:
        raise ConfigError(
            f"SCHEDULE_CRON must have 5 fields (minute hour dom month dow), got: {expr!r}"
        )
    minutes, _ = _parse_cron_field(parts[0], 0, 59)
    hours, _ = _parse_cron_field(parts[1], 0, 23)
    doms, dom_restricted = _parse_cron_field(parts[2], 1, 31)
    months, _ = _parse_cron_field(parts[3], 1, 12)
    dows, dow_restricted = _parse_cron_field(parts[4], 0, 6, allow_seven_as_zero=True)
    return CronSchedule(
        minutes=minutes,
        hours=hours,
        days_of_month=doms,
        months=months,
        days_of_week=dows,
        dom_restricted=dom_restricted,
        dow_restricted=dow_restricted,
    )


def next_cron_time(expr: str, after: datetime) -> datetime:
    """Find the next minute strictly after `after` matching `expr`."""
    schedule = parse_cron(expr)
    candidate = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    # Cap search at 4 years (covers leap day Feb 29)
    limit = candidate + timedelta(days=366 * 4)
    while candidate <= limit:
        if candidate.month not in schedule.months:
            # Jump to 1st of next month
            if candidate.month == 12:
                candidate = candidate.replace(year=candidate.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                candidate = candidate.replace(month=candidate.month + 1, day=1, hour=0, minute=0)
            continue
        if schedule.matches(candidate):
            return candidate
        candidate += timedelta(minutes=1)
    raise ConfigError(f"Cron expression {expr!r} never matches within 4 years")


def run_daemon_loop(config: AppConfig, run_once_fn: Callable[[], int]) -> int:
    """Run sync on the configured SCHEDULE_CRON until SIGTERM/SIGINT."""
    tz = config.get_zoneinfo()
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %d; shutting down scheduler cleanly", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    if not config.schedule_cron or config.schedule_cron.lower() == "once":
        logger.info("SCHEDULE_CRON is %r; executing a single run and exiting", config.schedule_cron)
        return run_once_fn()

    # Validate cron immediately on startup so misconfiguration fails fast
    parse_cron(config.schedule_cron)

    if config.run_on_startup:
        logger.info("RUN_ON_STARTUP=true; executing initial sync pass")
        run_once_fn()

    while not stop_event.is_set():
        now = datetime.now(tz)
        next_run = next_cron_time(config.schedule_cron, now)
        wait_seconds = max(0.0, (next_run - now).total_seconds())
        logger.info(
            "Next scheduled sync at %s (in %.0f seconds, cron=%r, TZ=%s)",
            next_run.isoformat(),
            wait_seconds,
            config.schedule_cron,
            config.tz,
        )
        if stop_event.wait(timeout=wait_seconds):
            break
        if stop_event.is_set():
            break
        logger.info("Starting scheduled sync run")
        try:
            run_once_fn()
        except Exception as exc:
            logger.exception("Scheduled sync run raised unexpected error: %s", exc)

    logger.info("Scheduler exited cleanly")
    return 0
