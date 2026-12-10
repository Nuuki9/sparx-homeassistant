"""Subject achievements and reading information from the parent pages."""

import calendar
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo


def subject_metrics(product: str, detail: dict) -> dict:
    text = detail.get("text", "")
    fields = (
        {"total_srp": "Total SRP"}
        if product == "reader"
        else {"total_xp": "Total XP", "xp_level": "XP Level"}
    )
    result = {}
    for key, label in fields.items():
        match = re.search(rf"\b{label}\s*:\s*(\d[\d,]*)", text, re.IGNORECASE)
        result[key] = int(match[1].replace(",", "")) if match else None
    if product == "reader":
        # Read the actual status banner, not a homework star or guide link.
        result["gold_reader"] = (
            bool(re.search(r"^\s*Gold Reader\s*$", text, re.MULTILINE))
            if result["total_srp"] is not None
            else None
        )
        result["current_book"] = detail.get("current_book")
    return result


def star_observations(record: dict, now: datetime) -> dict:
    """Date-keyed star results, distinguishing unfinished current homework."""
    detail = record.get("details", {})
    if record["product"] != "reader":
        return {}
    current = date.fromisoformat(record["due_date"]) if record.get("due_date") else None
    reference = current or now.astimezone(ZoneInfo("Europe/London")).date()
    months = {name.lower(): index for index, name in enumerate(calendar.month_name) if name}
    months.update({name.lower(): index for index, name in enumerate(calendar.month_abbr) if name})
    observations = {}
    for label in detail.get("labels", []):
        match = re.match(r"^(\d{1,2})\s+([A-Za-z]+)(?:\s+(\d{4}))?\s*[-–—]\s*(.+)$", label)
        if not match or (month := months.get(match[2].lower())) is None:
            continue
        status = _star_status(match[4])
        years = [int(match[3])] if match[3] else [reference.year, reference.year - 1]
        dates = []
        for year in years:
            try:
                candidate = date(year, month, int(match[1]))
                if candidate < reference:
                    dates.append(candidate)
            except ValueError:
                continue
        if dates:
            observations[max(dates).isoformat()] = {"starred": status, "final": True}
    if current and record.get("status") != "no_current_homework":
        labels = [label for label in detail.get("labels", []) if not re.match(r"^\d{1,2}\s", label)]
        starred = any(_star_status(label) is True for label in labels)
        section = re.split(r"Previous homework", detail.get("text", ""), flags=re.IGNORECASE)[0]
        starred = starred or bool(
            re.search(
                r"has completed this homework and gone above and beyond to earn a star",
                section,
                re.IGNORECASE,
            )
        )
        deadline = datetime.fromisoformat(record["due_at"]) if record.get("due_at") else None
        final = deadline < now if deadline else current < now.astimezone(ZoneInfo("Europe/London")).date()
        observations[current.isoformat()] = {
            "starred": starred,
            "final": final,
            "due_at": record.get("due_at"),
        }
    dates = sorted(observations)
    for before, after in zip(dates, dates[1:]):
        observations[after]["previous_due_date"] = before
    return observations


def _star_status(text: str) -> bool | None:
    if re.search(r"\b(?:not starred|no star|not earned a star)\b", text, re.IGNORECASE):
        return False
    if re.search(r"\b(?:starred|earned a star)\b", text, re.IGNORECASE):
        return True
    if re.search(r"\b(?:completed|complete|incomplete|not started)\b", text, re.IGNORECASE):
        return False
    return None


def merge_star_history(snapshot: dict, previous: dict | None) -> dict:
    """Retain dated results beyond the portal's five-assignment history window."""
    history = dict((previous or {}).get("reader_star_history", {}))
    for record in snapshot.get("homework", []):
        if record["product"] == "reader":
            for day, result in record.get("stars", {}).items():
                if result["starred"] is None and day in history:
                    result = {**result, "starred": history[day]["starred"]}
                history[day] = {**history.get(day, {}), **result}
    return {**snapshot, "reader_star_history": history}


def star_streak(history: dict, now: datetime) -> dict:
    count = 0
    pending = None
    oldest = None
    broken = False
    today = now.astimezone(ZoneInfo("Europe/London")).date().isoformat()
    day = max(history, default=None)
    while day is not None:
        result = history[day]
        if result["starred"] is None:
            break
        if not result["starred"]:
            # A current assignment still has time to earn its star. It does not
            # break a streak until its deadline passes (or it becomes historical).
            deadline = datetime.fromisoformat(result["due_at"]) if result.get("due_at") else None
            expired = deadline < now if deadline else day < today
            if not result["final"] and not expired:
                pending = day
            else:
                broken = True
                break
        else:
            count += 1
            oldest = day
        before = result.get("previous_due_date")
        day = before if before in history and before < day else None
    return {
        "count": count if count or broken else None,
        "since": oldest,
        "pending_due_date": pending,
        "at_least": bool(count and not broken),
    }
