"""Parse forwarded links and the dates displayed by the UK parent portal."""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime
from email import policy
from email.parser import Parser
from html import unescape
from urllib.parse import parse_qs, unquote, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .recognition import star_observations, subject_metrics


class SparxError(Exception):
    """A safe, credential-free error message for the UI."""


class SparxIdentityError(SparxError):
    """A candidate link points to a different child or school."""


def portal_url_from_message(message: str) -> str:
    """Accept a direct URL, Postmark URL, HTML body, or forwarded MIME email.

    Decode the tracking wrapper locally. Never visit a mail tracking domain.
    Keep the actual token opaque and preserve its case.
    """
    if len(message) > 2_000_000:
        raise SparxError("The email is too large to import")
    parsed = Parser(policy=policy.default).parsestr(message)
    is_mime = bool(parsed.get("Content-Type") or parsed.get("MIME-Version"))
    # Encoded RFC822 source can contain a superficially valid URL with a
    # corrupted token (for example '=3D' and soft line breaks). Only inspect its
    # decoded MIME text parts; never accept a link from the raw encoded source.
    texts = [] if is_mime else [message]
    if is_mime:
        for part in parsed.walk():
            if part.get_content_type() in ("text/plain", "text/html"):
                try:
                    texts.append(part.get_content())
                except (LookupError, UnicodeError, ValueError):
                    continue
    for text in texts:
        for _ in range(3):
            text = unescape(text)
            # Only decode the encoded destination in a mail tracker. Decoding a
            # direct URL could change an opaque token containing encoded '&'.
            if "parent.sparx-learning.com%" in text:
                text = unquote(text)
            for candidate in re.findall(r"(?:https://)?parent\.sparx-learning\.com/[^\s<>\"']+", text):
                if not candidate.startswith("https://"):
                    candidate = "https://" + candidate
                try:
                    parts = urlsplit(candidate)
                    port = parts.port
                except ValueError:
                    continue
                query = parse_qs(parts.query)
                # Postmark appends /message-id/... after the encoded destination.
                # Its suffix follows a marketing parameter in the supplied link.
                values = {key: query.get(key, [""])[0] for key in ("notification", "school", "token")}
                if (
                    parts.hostname == "parent.sparx-learning.com"
                    and not parts.username
                    and not parts.password
                    and port in (None, 443)
                    and values["school"]
                    and values["token"]
                    and all(len(value) <= 4096 for value in values.values())
                ):
                    return urlunsplit(("https", "parent.sparx-learning.com", "/v1", urlencode(values), ""))
    raise SparxError("No valid Sparx parent link was found")


def school_from_url(url: str) -> str:
    return parse_qs(urlsplit(url).query)["school"][0]


def browser_function_url(url: str) -> str:
    """Convert a Browserless v1 HTTP/WS endpoint to its function endpoint."""
    try:
        parts = urlsplit(url.strip())
        parts.port
    except ValueError:
        raise SparxError("Enter a valid Browserless v1 address") from None
    if parts.scheme not in ("http", "https", "ws", "wss") or not parts.hostname:
        raise SparxError("Enter a valid Browserless v1 address")
    if parts.path.rstrip("/") not in ("", "/function"):
        raise SparxError("Use the Browserless v1 root address")
    scheme = "https" if parts.scheme in ("https", "wss") else "http"
    query = parse_qs(parts.query, keep_blank_values=True)
    query.setdefault("stealth", ["1"])
    query.setdefault("--disable-web-security", ["true"])
    return urlunsplit((scheme, parts.netloc, "/function", urlencode(query, doseq=True), ""))


def due_fields(text: str, fallback: str, now: datetime) -> dict:
    """Use a full subject date when available and a time from the overview.

    The portal omits years for Maths and Science. Choose the closest matching
    calendar date, including around New Year. Retain source text for inspection.
    """
    zone = ZoneInfo("Europe/London")
    now = now.astimezone(zone)
    full = re.search(
        r"(?:Due(?: date)?\s*:\s*)(?:[A-Za-z]+\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)(?:\s+(\d{4}))?",
        text,
        re.IGNORECASE,
    )
    result = {"due_date": None, "due_at": None, "due_text": fallback}
    if full:
        day_text, month_text, year_text = full.groups()
    else:
        full = re.search(r"Due date:\s*([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})", text, re.IGNORECASE)
        if not full:
            return result
        month_text, day_text, year_text = full.groups()
    day = int(day_text)
    month_names = {name.lower(): index for index, name in enumerate(calendar.month_name) if name}
    month_names.update({name.lower(): index for index, name in enumerate(calendar.month_abbr) if name})
    month = month_names.get(month_text.lower())
    if month is None:
        return result
    years = [int(year_text)] if year_text else [now.year - 1, now.year, now.year + 1]
    candidates = []
    for year in years:
        try:
            candidates.append(date(year, month, day))
        except ValueError:
            continue
    if not candidates:
        return result
    due_date = min(candidates, key=lambda candidate: abs((candidate - now.date()).days))
    result["due_date"] = due_date.isoformat()
    clock_pattern = r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b"
    clock = re.search(clock_pattern, fallback, re.IGNORECASE) or re.search(
        clock_pattern, text[full.end() : full.end() + 20], re.IGNORECASE
    )
    if clock:
        hour, minute = int(clock[1]), int(clock[2] or "0")
        if 1 <= hour <= 12 and 0 <= minute < 60:
            hour = hour % 12 + (12 if clock[3].lower() == "pm" else 0)
            result["due_at"] = datetime(
                due_date.year, due_date.month, due_date.day, hour, minute, tzinfo=zone
            ).isoformat()
    return result


def previous_completion(text: str) -> dict:
    match = re.search(r"Previous [Hh]omework\s*:?\s*(\d+)\s*/\s*(\d+)", text)
    return {"completed": int(match[1]), "total": int(match[2])} if match else {}


def enrich_record(record: dict, detail: dict, tasks: dict | None, now: datetime) -> dict:
    """Keep all collected parent-page fields alongside common homework fields."""
    text = detail["text"]
    result = dict(record)
    reported = record["progress"]
    explicit = record.get("completion")  # Only a scoped provider observation may set this.
    empty = bool(re.search(r"\bno (?:current )?homework\b", record["summary_text"], re.I))
    if explicit in ("complete", "incomplete"):
        completion, basis = explicit, "provider_status"
    elif reported is not None:
        completion, basis = ("complete" if reported >= 100 else "incomplete"), "reported_percent"
    else:
        completion, basis = None, None
    status = {"complete": "complete", "incomplete": "outstanding"}.get(completion)
    status = status or ("no_current_homework" if empty else "unknown")
    result.update(due_fields("" if status == "no_current_homework" else text, record["summary_text"], now))
    result.update(
        source="sparx",
        status=status,
        completion=completion,
        completion_basis=basis,
        reported_percent=reported,
        display_basis="reported_percent" if reported is not None else None,
        assignment_id=detail.get("assignment_id"),
        previous_completion=previous_completion(record["summary_text"]),
        details={key: value for key, value in detail.items() if key != "assignment_url"},
        tasks=tasks or {},
    )
    result["id"] = "sparx:{}:{}".format(
        record["product"], detail.get("assignment_id") or result["due_date"] or "current"
    )
    points = re.search(r"Completion:\s*(\d[\d,]*)\s*/\s*(\d[\d,]*)\s*SRP", text)
    if points and status != "no_current_homework":
        earned, target = (int(value.replace(",", "")) for value in points.groups())
        result["reading_points"] = {"earned": earned, "target": target}
        if record["product"] == "reader" and reported is not None and reported >= 100 and target:
            ratio = round(earned / target * 100, 1)
            if ratio > reported:
                result.update(progress=ratio, display_basis="srp_ratio")
    result.update(subject_metrics(record["product"], detail))
    if record["product"] == "reader":
        result["stars"] = star_observations(result, now)
    return result
