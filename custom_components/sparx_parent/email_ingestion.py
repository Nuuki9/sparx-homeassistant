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

from .connection import token_identity
from .const import (
    CONF_EMAIL_CHILD,
    CONF_EMAIL_ENABLED,
    CONF_EMAIL_ENTRY,
    CONF_PORTAL_URL,
    DOMAIN,
    SPARX_EMAIL_SENDER,
    TOKEN_LIFETIME_DAYS,
)
from .parsing import SparxError, SparxIdentityError, portal_url_from_message

SUBJECT = re.compile(r"A weekly update on (?P<child>.+?)(?:['’]s|['’]) Sparx homework", re.IGNORECASE)
EMAIL_STATES = [
    "disabled",
    "not_checked",
    "checking",
    "no_matching_email",
    "up_to_date",
    "imported",
    "retrying",
    "source_unavailable",
    "rejected",
]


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


@dataclass(frozen=True)
class EmailSearchResult:
    latest_date: datetime | None = None
    candidate: ParentEmail | None = None


class EmailAccessError(HomeAssistantError):
    def __init__(self, code="mail_unavailable"):
        super().__init__("Could not access parent emails")
        self.code = code


async def async_read_candidates(hass, source_id: str, child: str, seen: set[str]) -> EmailSearchResult:
    """Use a separate read connection; never alter the source's search or flags."""
    from aioimaplib import AioImapException
    from homeassistant.components.imap.errors import InvalidAuth

    try:
        return await _async_read_candidates(hass, source_id, child, seen)
    except InvalidAuth:
        raise EmailAccessError("mail_auth") from None
    except AioImapException:
        raise EmailAccessError() from None


async def _async_read_candidates(hass, source_id, child, seen):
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
            headers = ImapMessage(raw_headers)
            name = subject_child(headers.sender, headers.subject)
            sent = headers.date
            if not name or not same_name(name, child) or sent is None or sent.tzinfo is None:
                continue
            sent = sent.astimezone(UTC)
            if not now - timedelta(days=TOKEN_LIFETIME_DAYS) < sent <= now + timedelta(minutes=5):
                continue
            eligible.append((sent, uid, fingerprint))
        if not eligible:
            return EmailSearchResult()
        sent, uid, fingerprint = max(eligible, key=lambda item: (item[0], int(item[1])))
        if fingerprint in seen:
            return EmailSearchResult(latest_date=sent)
        result = await client.uid("FETCH", uid, "BODY.PEEK[]")
        if result.result != "OK" or len(result.lines) < 2:
            raise HomeAssistantError("Email content fetch failed")
        message = ImapMessage(bytes(result.lines[1]))
        # Recheck the full message, including its original date, rather
        # than relying only on the server's substring search or event data.
        full_name = subject_child(message.sender, message.subject)
        if not full_name or not same_name(full_name, child) or message.date != sent:
            return EmailSearchResult(latest_date=sent)
        return EmailSearchResult(sent, ParentEmail(fingerprint, sent, message.email_message.as_string()))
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
        if not self.enabled and not self.state.get("last_check_manual"):
            return "disabled"
        return self.state.get("status", "not_checked")

    @property
    def checkpoint_current(self):
        return self.coordinator.valid_from is not None and self.state.get(
            "last_token_hash"
        ) == token_identity(self.entry.data[CONF_PORTAL_URL])

    @property
    def newest_accepted_date(self):
        dates = [
            value
            for value in (
                self.coordinator.valid_from,
                dt_util.parse_datetime(self.state.get("last_email_date", ""))
                if self.checkpoint_current
                else None,
            )
            if value is not None
        ]
        return max(dates, default=None)

    @property
    def check_interval(self):
        remaining = self.coordinator.valid_for
        healthy = self.coordinator.is_fresh and self.coordinator.last_update_success
        return timedelta(
            hours=24
            if healthy and remaining is not None and remaining > 1 and not self.state.get("failure_code")
            else 3
        )

    @property
    def latest_email(self):
        return dt_util.parse_datetime(self.state.get("latest_matching_date", ""))

    @property
    def email_age(self):
        return (
            max(0, (dt_util.utcnow() - self.latest_email).total_seconds() / 86400)
            if self.latest_email
            else None
        )

    @property
    def check_due(self):
        checked = dt_util.parse_datetime(self.state.get("last_checked", ""))
        return checked is None or dt_util.utcnow() - checked >= self.check_interval

    async def async_initialize(self):
        self.state = await self.store.async_load() or {}
        if self.enabled and not self.state.get("enabled_since"):
            self.state["enabled_since"] = dt_util.utcnow().isoformat()
        # Upgrade the earlier processed-message history to one checkpoint.
        processed = self.state.pop("processed", [])
        if processed and not self.state.get("last_email_fingerprint"):
            self.state["last_email_fingerprint"] = processed[-1]
        if self.state.get("status") in ("waiting", "checking"):
            self.state["status"] = "no_matching_email" if self.state.get("last_checked") else "not_checked"
        if self.state.get("last_email_fingerprint") and not self.checkpoint_current:
            self.state.pop("last_email_fingerprint", None)
            self.state.pop("last_checked", None)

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
        if self.enabled:
            self.state["enabled_since"] = dt_util.utcnow().isoformat()
        self.state["source_verified_once"] = False
        self.state.pop("last_successful_check", None)
        self._generation += 1
        self.state.update(status="not_checked", last_check_manual=False)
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
        self.coordinator._check_health()
        await self.store.async_save(self.state)
        self.coordinator.async_update_listeners()

    def _failure(self, code, status, message):
        if self.state.get("failure_code") != code:
            self.state["failure_since"] = dt_util.utcnow().isoformat()
        self.state.update(failure_code=code, status=status, error=message)

    def _success(self):
        self.state.update(failure_code=None, failure_since=None, error=None)

    async def async_check(self, *, manual=False):
        if not self.enabled and not manual:
            return
        async with self._lock:
            if not self.enabled and not manual:
                return
            generation = self._generation
            source_id = self.entry.options.get(CONF_EMAIL_ENTRY)
            source = self.hass.config_entries.async_get_entry(source_id) if source_id else None
            self.state.update(
                last_checked=dt_util.utcnow().isoformat(),
                last_check_manual=manual,
                status="checking",
                error=None,
            )
            await self._save()
            if source is None or source.domain != "imap" or source.state is not ConfigEntryState.LOADED:
                self._failure(
                    "mail_unavailable", "source_unavailable", "The selected IMAP connection is unavailable"
                )
                await self._save()
                return
            fingerprint = self.state.get("last_email_fingerprint") if self.checkpoint_current else None
            seen = {fingerprint} if fingerprint else set()
            try:
                result = await async_read_candidates(self.hass, source_id, self.child, seen)
            except (HomeAssistantError, OSError, TimeoutError, ValueError) as error:
                code = error.code if isinstance(error, EmailAccessError) else "mail_unavailable"
                self._failure(
                    code,
                    "retrying",
                    "Could not read parent emails; check the IMAP connection. Will retry automatically",
                )
                await self._save()
                return
            self.state["last_successful_check"] = dt_util.utcnow().isoformat()
            if result.latest_date:
                self.state["source_verified_once"] = True
            if result.latest_date and (self.latest_email is None or result.latest_date > self.latest_email):
                self.state["latest_matching_date"] = result.latest_date.isoformat()
            if generation != self._generation or (not self.enabled and not manual):
                return
            self.state.update(
                status="up_to_date"
                if result.latest_date and self.checkpoint_current
                else "no_matching_email",
                error=None,
            )
            failed = False
            for candidate in [result.candidate] if result.candidate else []:
                if candidate.fingerprint in seen:
                    continue
                baseline = self.newest_accepted_date
                if baseline is not None and candidate.sent_at < baseline:
                    continue
                try:
                    portal = portal_url_from_message(candidate.message)
                except SparxError:
                    failed = True
                    self._failure(
                        "email_invalid",
                        "rejected",
                        "A matching email did not contain a recognised parent link",
                    )
                    break
                current = parse_qs(urlsplit(self.entry.data[CONF_PORTAL_URL]).query)
                replacement = parse_qs(urlsplit(portal).query)
                if self.coordinator.valid_from is not None and all(
                    current.get(key) == replacement.get(key) for key in ("school", "token")
                ):
                    # A resent copy can have a new Message-ID/date but the same
                    # access token. It must not extend that token's lifetime.
                    self.state.update(
                        status="up_to_date",
                        last_email_fingerprint=candidate.fingerprint,
                        last_token_hash=token_identity(portal),
                        last_email_date=self.coordinator.valid_from.isoformat(),
                    )
                    break
                try:
                    await self.coordinator.async_import_email(candidate.message, reject_older=True)
                except SparxIdentityError:
                    failed = True
                    self._failure(
                        "identity_mismatch",
                        "rejected",
                        "The email link belongs to a different child or school; the saved link is unchanged",
                    )
                    break
                except SparxError:
                    failed = True
                    self._failure(
                        "link_validation",
                        "retrying",
                        "The latest email link could not be validated; the saved link is unchanged",
                    )
                    break
                self.state.update(
                    status="imported",
                    error=None,
                    last_imported=dt_util.utcnow().isoformat(),
                    last_email_date=candidate.sent_at.isoformat(),
                    last_email_fingerprint=candidate.fingerprint,
                    last_token_hash=token_identity(portal),
                )
                # Only the newest acceptable email should replace this child's
                # token. Never roll back through the other matching messages.
                break
            if not failed:
                self._success()
            await self._save()
