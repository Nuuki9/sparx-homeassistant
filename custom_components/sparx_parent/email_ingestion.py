"""Read matching parent emails using an existing Home Assistant IMAP account."""

from __future__ import annotations

import asyncio
import hashlib
import re
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from urllib.parse import parse_qs, urlsplit

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_EMAIL_CHILD,
    CONF_EMAIL_ENABLED,
    CONF_EMAIL_ENTRY,
    CONF_PORTAL_URL,
    DOMAIN,
    SPARX_EMAIL_SENDER,
    TOKEN_LIFETIME_DAYS,
)
from .parsing import SparxError, portal_url_from_message

SUBJECT = re.compile(r"A weekly update on (?P<child>.+?)(?:['’]s|['’]) Sparx homework", re.IGNORECASE)
EMAIL_STATES = ["disabled", "waiting", "up_to_date", "imported", "retrying", "source_unavailable", "rejected"]


def subject_child(sender: str, subject: str) -> str | None:
    if not isinstance(sender, str) or not isinstance(subject, str):
        return None
    if parseaddr(sender)[1].casefold() != SPARX_EMAIL_SENDER:
        return None
    match = SUBJECT.fullmatch(subject.strip()) if len(subject) <= 300 else None
    return match["child"].strip() if match else None


def same_name(left: str, right: str) -> bool:
    return " ".join(left.split()).casefold() == " ".join(right.split()).casefold()


def search_filter(child: str, now: datetime) -> str:
    """Use IMAP substring searches; apply the exact subject pattern afterwards."""
    if not child.strip() or len(child) > 100 or any(char in child for char in "\r\n\x00"):
        raise ValueError("Invalid email child name")
    escaped = child.replace("\\", "\\\\").replace('"', '\\"')
    day = now - timedelta(days=TOKEN_LIFETIME_DAYS)
    month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[day.month - 1]
    since = f"{day.day:02d}-{month}-{day.year}"
    return (
        f'UNDELETED FROM "{SPARX_EMAIL_SENDER}" SUBJECT "A weekly update on " '
        f'SUBJECT "Sparx homework" SUBJECT "{escaped}" SINCE {since}'
    )


@dataclass(frozen=True)
class ParentEmail:
    fingerprint: str
    sent_at: datetime
    message: str


async def async_read_candidates(
    hass, source_id: str, child: str, seen: set[str], not_before: datetime | None = None
) -> list[ParentEmail]:
    """Use a separate read connection; never alter the source's search or flags."""
    from aioimaplib import AioImapException

    try:
        return await _async_read_candidates(hass, source_id, child, seen, not_before)
    except AioImapException:
        raise HomeAssistantError("Could not read parent emails") from None


async def _async_read_candidates(hass, source_id, child, seen, not_before):
    from homeassistant.components.imap.coordinator import ImapMessage, connect_to_server

    source = hass.config_entries.async_get_entry(source_id)
    now = dt_util.utcnow()
    eligible = []
    client = await connect_to_server(source.data)
    try:
        result = await client.uid_search(
            search_filter(child, now), charset=source.data.get("charset", "utf-8")
        )
        if result.result != "OK":
            raise HomeAssistantError("Email search failed")
        uids = [uid for line in result.lines for uid in line.decode().split() if uid.isdecimal()]
        for uid in sorted(set(uids), key=int, reverse=True)[:20]:
            result = await client.uid("FETCH", uid, "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)]")
            if result.result != "OK" or len(result.lines) < 2:
                raise HomeAssistantError("Email header fetch failed")
            raw_headers = bytes(result.lines[1])
            fingerprint = hashlib.sha256(raw_headers).hexdigest()
            if fingerprint in seen:
                continue
            headers = ImapMessage(raw_headers)
            name = subject_child(headers.sender, headers.subject)
            sent = headers.date
            if not name or not same_name(name, child) or sent is None or sent.tzinfo is None:
                continue
            sent = sent.astimezone(UTC)
            if not now - timedelta(days=TOKEN_LIFETIME_DAYS) < sent <= now + timedelta(minutes=5):
                continue
            if not_before is not None and sent < not_before:
                continue
            eligible.append((sent, uid, fingerprint))
        if not eligible:
            return []
        sent, uid, fingerprint = max(eligible, key=lambda item: (item[0], int(item[1])))
        result = await client.uid("FETCH", uid, "BODY.PEEK[]")
        if result.result != "OK" or len(result.lines) < 2:
            raise HomeAssistantError("Email content fetch failed")
        message = ImapMessage(bytes(result.lines[1]))
        # Recheck the full message, including its original date, rather
        # than relying only on the server's substring search or event data.
        full_name = subject_child(message.sender, message.subject)
        if not full_name or not same_name(full_name, child) or message.date != sent:
            return []
        return [ParentEmail(fingerprint, sent, message.email_message.as_string())]
    finally:
        # LOGOUT preserves mailbox contents. CLOSE would expunge messages that
        # another mail client had marked as deleted in the selected folder.
        try:
            with suppress(Exception):
                await client.logout()
        finally:
            client.protocol.transport.close()


class SparxEmailIngestion:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.hass = coordinator.hass
        self.entry = coordinator.entry
        self.store = Store(self.hass, 1, f"{DOMAIN}.email.{self.entry.entry_id}")
        self.state = {}
        self._lock = asyncio.Lock()
        self._task = None
        self._generation = 0
        self._settings = tuple(
            self.entry.options.get(key) for key in (CONF_EMAIL_ENABLED, CONF_EMAIL_ENTRY, CONF_EMAIL_CHILD)
        )

    @property
    def enabled(self):
        return bool(self.entry.options.get(CONF_EMAIL_ENABLED, False))

    @property
    def child(self):
        return self.entry.options.get(CONF_EMAIL_CHILD) or self.entry.data["child"]

    @property
    def status(self):
        return self.state.get("status", "waiting") if self.enabled else "disabled"

    @property
    def newest_accepted_date(self):
        dates = [
            value
            for value in (
                self.coordinator.valid_from,
                dt_util.parse_datetime(self.state.get("last_email_date", "")),
            )
            if value is not None
        ]
        return max(dates, default=None)

    @property
    def check_interval(self):
        remaining = self.coordinator.valid_for
        healthy = self.coordinator.is_fresh and self.coordinator.last_update_success
        return timedelta(hours=24 if healthy and remaining is not None and remaining > 1 else 3)

    @property
    def check_due(self):
        checked = dt_util.parse_datetime(self.state.get("last_checked", ""))
        return checked is None or dt_util.utcnow() - checked >= self.check_interval

    async def async_initialize(self):
        self.state = await self.store.async_load() or {}
        # Upgrade the earlier processed-message history to one checkpoint.
        processed = self.state.pop("processed", [])
        if processed and not self.state.get("last_email_fingerprint"):
            self.state["last_email_fingerprint"] = processed[-1]

    @callback
    def async_start(self):
        self.entry.async_on_unload(self.hass.bus.async_listen("imap_content", self._email_event))
        self.entry.async_on_unload(self._cancel)
        self.async_schedule()

    @callback
    def _cancel(self):
        if self._task and not self._task.done():
            self._task.cancel()

    @callback
    def async_options_updated(self):
        settings = tuple(
            self.entry.options.get(key) for key in (CONF_EMAIL_ENABLED, CONF_EMAIL_ENTRY, CONF_EMAIL_CHILD)
        )
        if settings == self._settings:
            return
        self._settings = settings
        self._generation += 1
        self._cancel()
        self._task = None
        self.async_schedule(force=True)

    @callback
    def _email_event(self, event):
        data = event.data
        if data.get("entry_id") != self.entry.options.get(CONF_EMAIL_ENTRY):
            return
        if data.get("initial") is False:
            return
        name = subject_child(data.get("sender", ""), data.get("subject", ""))
        if name and same_name(name, self.child):
            self.async_schedule(force=True)

    @callback
    def async_schedule(self, *, force=False):
        if self.enabled and (force or self.check_due) and (self._task is None or self._task.done()):
            self._task = self.hass.async_create_background_task(self.async_check(), "Sparx email ingestion")

    async def _save(self):
        await self.store.async_save(self.state)
        self.coordinator.async_update_listeners()

    async def async_check(self):
        if not self.enabled or self._lock.locked():
            return
        async with self._lock:
            generation = self._generation
            source_id = self.entry.options.get(CONF_EMAIL_ENTRY)
            source = self.hass.config_entries.async_get_entry(source_id) if source_id else None
            self.state["last_checked"] = dt_util.utcnow().isoformat()
            if source is None or source.domain != "imap" or source.state is not ConfigEntryState.LOADED:
                self.state.update(
                    status="source_unavailable", error="The selected IMAP connection is unavailable"
                )
                await self._save()
                return
            fingerprint = self.state.get("last_email_fingerprint")
            seen = {fingerprint} if fingerprint else set()
            try:
                candidates = await async_read_candidates(
                    self.hass, source_id, self.child, seen, self.newest_accepted_date
                )
            except (HomeAssistantError, OSError, TimeoutError, ValueError):
                self.state.update(
                    status="retrying", error="Could not read parent emails; will retry automatically"
                )
                await self._save()
                return
            if generation != self._generation or not self.enabled:
                return
            self.state.update(
                status="up_to_date" if self.state.get("last_email_fingerprint") else "waiting", error=None
            )
            for candidate in candidates:
                if candidate.fingerprint in seen:
                    continue
                baseline = self.newest_accepted_date
                if baseline is not None and candidate.sent_at < baseline:
                    continue
                try:
                    portal = portal_url_from_message(candidate.message)
                except SparxError:
                    self.state.update(
                        status="rejected", error="A matching email did not contain a recognised parent link"
                    )
                    break
                current = parse_qs(urlsplit(self.entry.data[CONF_PORTAL_URL]).query)
                replacement = parse_qs(urlsplit(portal).query)
                if self.coordinator.valid_from is not None and all(
                    current.get(key) == replacement.get(key) for key in ("school", "token")
                ):
                    # A resent copy can have a new Message-ID/date but the same
                    # access token. It must not extend that token's lifetime.
                    self.state.update(status="up_to_date", last_email_fingerprint=candidate.fingerprint)
                    break
                try:
                    await self.coordinator.async_import_email(candidate.message, reject_older=True)
                except SparxError:
                    self.state.update(
                        status="retrying",
                        error="The latest email link could not be validated; the saved link is unchanged",
                    )
                    break
                self.state.update(
                    status="imported",
                    error=None,
                    last_imported=dt_util.utcnow().isoformat(),
                    last_email_date=candidate.sent_at.isoformat(),
                    last_email_fingerprint=candidate.fingerprint,
                )
                # Only the newest acceptable email should replace this child's
                # token. Never roll back through the other matching messages.
                break
            await self._save()
