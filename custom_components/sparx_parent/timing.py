"""Polling slots and credential validity calculations."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .const import DEFAULT_INTERVAL, TOKEN_LIFETIME_DAYS


def next_poll_at(now: datetime, time_zone: str, daytime_interval: int = DEFAULT_INTERVAL) -> datetime:
    """Return the next wall-clock slot, accounting for window changes and DST."""
    zone = ZoneInfo(time_zone)
    local = now.astimezone(zone)
    slots = (*range(0, 15 * 60, 120), *range(15 * 60, 20 * 60, daytime_interval), 20 * 60, 22 * 60)
    for offset in (0, 1):
        day = local.date() + timedelta(days=offset)
        for minute in slots:
            candidate = datetime.combine(day, time(minute // 60, minute % 60), zone).astimezone(UTC)
            if candidate > now:
                return candidate
    raise ValueError("No future polling slot")


def days_remaining(valid_from: datetime | None, now: datetime) -> float | None:
    if valid_from is None:
        return None
    expiry = valid_from.astimezone(UTC) + timedelta(days=TOKEN_LIFETIME_DAYS)
    return round(max(0, (expiry - now).total_seconds() / 86400), 2)
