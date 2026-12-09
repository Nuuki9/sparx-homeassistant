"""Validate replacement settings and determine the original link date."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import Parser
from email.utils import getaddresses, parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .api import SparxClient, read_browser_code
from .const import CONF_BROWSER_URL, CONF_EMAIL_TOKEN_HASH, CONF_PORTAL_URL, CONF_VALID_FROM
from .parsing import (
    SparxError,
    SparxIdentityError,
    browser_function_url,
    portal_url_from_message,
    school_from_url,
)


def email_valid_from(message: str) -> datetime | None:
    """Use the original Sparx Date header, never the forwarding parent's date."""
    parsed = Parser(policy=policy.default).parsestr(message)
    for part in reversed(list(parsed.walk())):
        date_value = part.get("Date")
        if _sparx_sender(str(part.get("From", ""))) and date_value:
            result = _email_date(str(date_value))
            if result is not None:
                return result
    for match in re.finditer(r"(?im)^\s*>?\s*From:\s*([^\n]+)", message):
        if not _sparx_sender(match[1]):
            continue
        block = "\n".join(message[match.end() :].splitlines()[:8])
        date_match = re.search(r"(?im)^\s*>?\s*Date:\s*(.+)$", block)
        if date_match and (result := _email_date(date_match[1])) is not None:
            return result
    return None


def _sparx_sender(value: str) -> bool:
    return any(
        domain == root or domain.endswith("." + root)
        for _, address in getaddresses([value])
        for domain in [address.rsplit("@", 1)[-1].casefold()]
        for root in ("sparx.co.uk", "sparx-learning.com")
    )


def _email_date(value: str) -> datetime | None:
    try:
        result = parsedate_to_datetime(value)
        return result.astimezone(UTC) if result.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def token_identity(portal: str) -> str | None:
    query = parse_qs(urlsplit(portal).query)
    if not query.get("token") or not query.get("school"):
        return None
    return hashlib.sha256(f"{query['school'][0]}\0{query['token'][0]}".encode()).hexdigest()


def known_email_date(data: dict) -> datetime | None:
    """Only trust email-derived dates bound to the currently saved token."""
    identity = token_identity(data.get(CONF_PORTAL_URL, ""))
    if not identity or data.get(CONF_EMAIL_TOKEN_HASH) != identity:
        return None
    value = data.get(CONF_VALID_FROM)
    parsed = dt_util.parse_datetime(value) if value else None
    return parsed if parsed is not None and parsed.tzinfo is not None else None


def connection_data(previous: dict, supplied: dict, time_zone: str, now: datetime) -> dict:
    if supplied.get(CONF_VALID_FROM) is not None:
        raise SparxError("Token dates must come from the original Sparx email")
    message = supplied.get(CONF_PORTAL_URL) or previous.get(CONF_PORTAL_URL, "")
    portal = portal_url_from_message(message)
    browser = supplied.get(CONF_BROWSER_URL, previous.get(CONF_BROWSER_URL, ""))
    browser_function_url(browser)
    if previous.get(CONF_PORTAL_URL) and school_from_url(portal) != school_from_url(
        previous[CONF_PORTAL_URL]
    ):
        raise SparxIdentityError("This link belongs to a different school")
    same_token = token_identity(previous.get(CONF_PORTAL_URL, "")) == token_identity(portal)
    old_date = known_email_date(previous) if same_token else None
    valid_from = email_valid_from(message) if supplied.get(CONF_PORTAL_URL) else None
    if valid_from is not None and valid_from > now + timedelta(minutes=5):
        raise SparxError("The original email date cannot be in the future")
    dates = [value for value in (valid_from, old_date) if value is not None]
    date_value = min(dates).isoformat() if dates else None
    return {
        **previous,
        CONF_BROWSER_URL: browser,
        CONF_PORTAL_URL: portal,
        CONF_VALID_FROM: date_value,
        CONF_EMAIL_TOKEN_HASH: token_identity(portal) if date_value else None,
    }


async def async_validate_connection(
    hass: HomeAssistant, previous: dict, supplied: dict, code: str | None = None
):
    data = connection_data(previous, supplied, hass.config.time_zone, dt_util.utcnow())
    if code is None:
        code = await hass.async_add_executor_job(read_browser_code)
    client = SparxClient(async_get_clientsession(hass), data[CONF_BROWSER_URL], code)
    snapshot = await client.snapshot(data[CONF_PORTAL_URL])
    if snapshot["child"].casefold().strip() in ("", "student", "your child", "loading"):
        raise SparxError("The child profile did not finish loading")
    if snapshot["child"].casefold() != previous["child"].casefold():
        raise SparxIdentityError("This link belongs to a different child")
    return data, client, snapshot
