"""Validate replacement settings and determine the original link date."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import Parser
from email.utils import getaddresses, parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .api import SparxClient, read_browser_code
from .const import CONF_BROWSER_URL, CONF_PORTAL_URL, CONF_VALID_FROM
from .parsing import SparxError, browser_function_url, portal_url_from_message, school_from_url


def email_valid_from(message: str) -> datetime | None:
    """Use the original Sparx Date header, never the forwarding parent's date."""
    parsed = Parser(policy=policy.default).parsestr(message)
    for part in reversed(list(parsed.walk())):
        senders = getaddresses([str(part.get("From", ""))])
        date_value = part.get("Date")
        if any("sparx" in address.rsplit("@", 1)[-1].lower() for _, address in senders) and date_value:
            result = _email_date(str(date_value))
            if result is not None:
                return result
    for match in re.finditer(r"(?im)^\s*>?\s*From:\s*[^\n]*@[^\s>]*sparx[^\n]*", message):
        block = "\n".join(message[match.end() :].splitlines()[:8])
        date_match = re.search(r"(?im)^\s*>?\s*Date:\s*(.+)$", block)
        if date_match and (result := _email_date(date_match[1])) is not None:
            return result
    return None


def _email_date(value: str) -> datetime | None:
    try:
        result = parsedate_to_datetime(value)
        return result.astimezone(UTC) if result.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def connection_data(previous: dict, supplied: dict, time_zone: str, now: datetime) -> dict:
    message = supplied.get(CONF_PORTAL_URL) or previous.get(CONF_PORTAL_URL, "")
    portal = portal_url_from_message(message)
    browser = supplied.get(CONF_BROWSER_URL, previous.get(CONF_BROWSER_URL, ""))
    browser_function_url(browser)
    if previous.get(CONF_PORTAL_URL) and school_from_url(portal) != school_from_url(
        previous[CONF_PORTAL_URL]
    ):
        raise SparxError("This link belongs to a different school")
    old_token = parse_qs(urlsplit(previous.get(CONF_PORTAL_URL, "")).query).get("token")
    new_token = parse_qs(urlsplit(portal).query).get("token")
    valid_from = None
    if supplied.get(CONF_VALID_FROM):
        valid_from = dt_util.parse_datetime(supplied[CONF_VALID_FROM])
        if valid_from is None:
            raise SparxError("Enter a valid original email date and time")
        if valid_from.tzinfo is None:
            valid_from = valid_from.replace(tzinfo=ZoneInfo(time_zone))
        valid_from = valid_from.astimezone(UTC)
    elif supplied.get(CONF_PORTAL_URL):
        valid_from = email_valid_from(message)
    if valid_from is not None and valid_from > now + timedelta(minutes=5):
        raise SparxError("The original email date cannot be in the future")
    if valid_from is not None:
        date_value = valid_from.isoformat()
    elif new_token == old_token:
        date_value = previous.get(CONF_VALID_FROM)
    else:
        date_value = None
    return {**previous, CONF_BROWSER_URL: browser, CONF_PORTAL_URL: portal, CONF_VALID_FROM: date_value}


async def async_validate_connection(
    hass: HomeAssistant, previous: dict, supplied: dict, code: str | None = None
):
    data = connection_data(previous, supplied, hass.config.time_zone, dt_util.utcnow())
    if code is None:
        code = await hass.async_add_executor_job(read_browser_code)
    client = SparxClient(async_get_clientsession(hass), data[CONF_BROWSER_URL], code)
    snapshot = await client.snapshot(data[CONF_PORTAL_URL])
    if snapshot["child"].casefold() != previous["child"].casefold():
        raise SparxError("This link belongs to a different child")
    return data, client, snapshot
