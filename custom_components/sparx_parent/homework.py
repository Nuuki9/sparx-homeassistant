"""Shared homework selection for sensors and calendar events."""

import re
from datetime import date, datetime, timedelta

from .const import PRODUCTS


def due_date(record: dict) -> date | None:
    value = record.get("due_date")
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def is_overdue(record: dict, today: date, now: datetime | None = None) -> bool:
    """Use the exact deadline where known, otherwise the end of the due date."""
    try:
        deadline = datetime.fromisoformat(record["due_at"]) if record.get("due_at") else None
    except ValueError:
        deadline = None
    if deadline is not None and deadline.tzinfo is not None and now is not None:
        return deadline < now
    day = due_date(record)
    return day is not None and day < today


def outstanding(
    records: list[dict], today: date, look_ahead: int | None = None, *, now: datetime | None = None
) -> list[dict]:
    selected = [
        record
        for record in records
        if record.get("status") == "outstanding" and not is_overdue(record, today, now)
    ]
    if look_ahead is not None:
        limit = today + timedelta(days=look_ahead)
        selected = [record for record in selected if (day := due_date(record)) is not None and day <= limit]
    return sorted(selected, key=lambda record: (record.get("due_date") or "9999", record.get("id", "")))


def assignment_summary(record: dict, today: date, now: datetime) -> dict:
    """Expose just this assignment, keeping account and history data in the cache."""
    if not record:
        return {}
    status = record.get("status")
    if status == "outstanding" and is_overdue(record, today, now):
        status = "overdue"
    assignment = {"id": record.get("assignment_id") or record.get("id"), "status": status}
    if record.get("reading_points"):
        assignment["reading_points"] = record["reading_points"]
    text = _assignment_text(record)
    if text:
        assignment["text"] = text
    return {
        "subject": PRODUCTS[record["product"]],
        "due_date": record.get("due_date"),
        "due_at": record.get("due_at"),
        "progress": record.get("progress"),
        "assignment": assignment,
    }


def _assignment_text(record: dict) -> str:
    """Select the current work section, never the full account/subject page."""
    if record["product"] == "reader":
        # The Reader page also lists books and account-wide reading activity.
        # Its assignment-specific details are the structured reading points.
        return ""
    tasks = record.get("tasks", {}).get("text", "")
    text = tasks or record.get("details", {}).get("text", "")
    start = re.search(r"\bCurrent Homework\b|\bDue(?: date)?\s*:", text, re.IGNORECASE)
    if start is None:
        return ""
    text = text[start.start() :]
    end = re.search(
        r"^\s*(?:(?:Previous Homework|Reading history|Recently read|Books read|Your books|"
        r"Reading activity|Homework history|Privacy policy|Terms of (?:use|service)|"
        r"Cookie policy|Copyright)\b|©)",
        text,
        re.IGNORECASE | re.MULTILINE,
    )
    return text[: end.start()].strip() if end else text.strip()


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
