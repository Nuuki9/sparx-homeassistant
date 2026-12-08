"""Shared homework selection for sensors and calendar events."""

from datetime import date, timedelta


def due_date(record: dict) -> date | None:
    value = record.get("due_date")
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def outstanding(records: list[dict], today: date, look_ahead: int | None = None) -> list[dict]:
    selected = [record for record in records if record.get("status") == "outstanding"]
    if look_ahead is not None:
        limit = today + timedelta(days=look_ahead)
        selected = [record for record in selected if (day := due_date(record)) is not None and day <= limit]
    return sorted(selected, key=lambda record: (record.get("due_date") or "9999", record.get("id", "")))


def in_period(records: list[dict], period: str, today: date) -> list[dict]:
    if period == "today":
        start = end = today
    elif period == "tomorrow":
        start = end = today + timedelta(days=1)
    elif period == "this_week":
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=6)
    else:
        raise ValueError("Unknown homework period")
    return [record for record in records if (day := due_date(record)) is not None and start <= day <= end]
