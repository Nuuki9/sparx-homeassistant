"""Validated cache and versioned, credential-free homework projection."""

from datetime import date, datetime
from math import isfinite
from re import fullmatch, sub
from urllib.parse import unquote

from homeassistant.util import dt as dt_util

from .const import PRODUCTS
from .homework import assignment_summary, due_date, is_overdue

SCHEMA_VERSION = 1
CACHE_VERSION = 1


def valid_percent(value):
    return (
        value is None
        or (type(value) is int and value >= 0)
        or (type(value) is float and isfinite(value) and value >= 0)
    )


def _valid_date(value, parser):
    if value is None:
        return True
    try:
        parsed = parser(value)
        return not isinstance(parsed, datetime) or parsed.tzinfo is not None
    except (ValueError, TypeError):
        return False


def _valid_star_history(history):
    return isinstance(history, dict) and all(
        isinstance(day, str)
        and _valid_date(day, date.fromisoformat)
        and isinstance(value, dict)
        and value.get("starred") in (True, False, None)
        and isinstance(value.get("final"), bool)
        and _valid_date(value.get("due_at"), datetime.fromisoformat)
        and _valid_date(value.get("previous_due_date"), date.fromisoformat)
        for day, value in history.items()
    )


def valid_snapshot(data, child):
    if not isinstance(data, dict) or not isinstance(data.get("child"), str):
        return False
    if data["child"].strip().casefold() != child.strip().casefold():
        return False
    stamp = data.get("last_successful_sync")
    timestamp = dt_util.parse_datetime(stamp) if isinstance(stamp, str) else None
    if not timestamp or timestamp.tzinfo is None or timestamp > dt_util.utcnow():
        return False
    records = data.get("homework")
    return (
        isinstance(records, list)
        and bool(records)
        and _valid_star_history(data.get("reader_star_history", {}))
        and all(
            isinstance(record, dict)
            and isinstance(record.get("product"), str)
            and record["product"] in PRODUCTS
            and record.get("status") in ("complete", "outstanding", "unknown", "no_current_homework")
            and valid_percent(record.get("progress"))
            and valid_percent(record.get("reported_percent"))
            and _valid_date(record.get("due_date"), date.fromisoformat)
            and _valid_date(record.get("due_at"), datetime.fromisoformat)
            and _valid_star_history(record.get("stars", {}))
            and all(
                record.get(key) is None or isinstance(record[key], str)
                for key in ("due_date", "due_at", "assignment_id", "id")
            )
            and all(
                isinstance(record.get(key, {}), dict)
                for key in ("details", "tasks", "reading_points", "stars", "previous_completion")
            )
            and isinstance(record.get("details", {}).get("text", ""), str)
            and isinstance(record.get("tasks", {}).get("text", ""), str)
            and isinstance(record.get("details", {}).get("books", []), list)
            and (record.get("current_book") is None or isinstance(record["current_book"], dict))
            for record in records
        )
        and len({row["product"] for row in records}) == len(records)
    )


def observed_overdue(records, today, now):
    return [
        record for record in records if record["status"] == "outstanding" and is_overdue(record, today, now)
    ]


def safe_text(value, limit=2000):
    if not isinstance(value, str):
        return None
    # Never export links copied from portal text.
    value = sub(
        r"(?i)(?:https?://|www\.|parent\.sparx-learning\.com|track\.pstmrk\.it)\S+",
        "[link removed]",
        unquote(value),
    )
    return value[:limit]


def book_projection(book):
    if not isinstance(book, dict) or not book.get("title"):
        return None
    return {
        "title": safe_text(book.get("title"), 255),
        "author": safe_text(book.get("author"), 255),
        "description": safe_text(book.get("description")),
        "progress_percent": book.get("progress") if valid_percent(book.get("progress")) else None,
    }


def export_snapshot(coordinator):
    now = dt_util.utcnow()
    today = coordinator.today
    subjects = []
    records = coordinator.homework
    for subject, label in PRODUCTS.items():
        rows = [record for record in records if record["product"] == subject]
        assignments = []
        for record in rows:
            if record["status"] == "no_current_homework":
                continue
            summary = assignment_summary(record, today, now)
            status = summary["assignment"]["status"]
            native_id = record.get("assignment_id")
            if native_id and not fullmatch(r"[a-zA-Z0-9_-]{1,160}", native_id):
                native_id = None
            day = due_date(record)
            assignments.append(
                {
                    "assignment_id": native_id or (f"{subject}:{day}" if day else None),
                    "native_assignment_id": native_id,
                    "identity_basis": "provider" if native_id else "due_date" if day else "unknown",
                    "identity_confidence": "high" if native_id else "low" if day else "unknown",
                    "role": "current",
                    "status": ("due" if day else "unknown") if status == "outstanding" else status,
                    "completion": record.get("completion"),
                    "completion_basis": record.get("completion_basis"),
                    "due_date": record.get("due_date"),
                    "due_at": record.get("due_at"),
                    "due_timezone": "Europe/London",
                    "due_precision": "time" if record.get("due_at") else "date" if day else None,
                    "reported_percent": record.get("reported_percent"),
                    "display_percent": record.get("progress"),
                    "display_basis": record.get("display_basis"),
                    "reading_points": (
                        {key: record["reading_points"].get(key) for key in ("earned", "target")}
                        if record.get("reading_points")
                        else None
                    ),
                    "instructions": safe_text(summary["assignment"].get("text")),
                }
            )
        primary = rows[0] if rows else {}
        current = (
            "no_current_homework"
            if primary.get("status") == "no_current_homework"
            else "unknown"
            if not rows or primary.get("status") == "unknown"
            else "observed"
        )
        recognition = {
            key: primary.get(key)
            for key in (("total_srp", "gold_reader") if subject == "reader" else ("total_xp", "xp_level"))
        }
        if subject == "reader":
            recognition["star_streak"] = coordinator.reader_star_streak
            recognition["star_observations"] = {
                day: {"starred": value.get("starred"), "final": value["final"]}
                for day, value in sorted(primary.get("stars", {}).items())[-6:]
            }
        subjects.append(
            {
                "subject_id": subject,
                "subject_name": label,
                "data_status": coordinator.data_status if rows else "unknown",
                "coverage": {"current": current, "older_catch_up": "unknown"},
                "quality_warnings": [f"missing_{key}" for key, value in recognition.items() if value is None],
                "observed_overdue_count": len(observed_overdue(rows, today, now))
                if rows and current != "unknown"
                else None,
                "assignments": assignments,
                "recognition": recognition,
                "current_book": book_projection(primary.get("current_book")),
                "recent_books": [
                    item
                    for book in primary.get("details", {}).get("books", [])[:10]
                    if (item := book_projection(book))
                ]
                if subject == "reader"
                else [],
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "source": "sparx",
        "config_entry_id": coordinator.entry.entry_id,
        "child": coordinator.entry.data["child"],
        "snapshot_revision": coordinator.snapshot_revision,
        "observed_at": coordinator.last_sync.isoformat() if coordinator.last_sync else None,
        "data_status": coordinator.data_status,
        "subjects": subjects,
    }
