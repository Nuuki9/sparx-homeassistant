"""Coordinate scheduled polling, link replacement and stale-data Repairs."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import SparxClient, read_browser_code
from .connection import async_validate_connection, connection_data, known_email_date
from .const import (
    CONF_BROWSER_URL,
    CONF_INTERVAL,
    CONF_LOOK_AHEAD,
    CONF_PORTAL_URL,
    CONF_VALID_FROM,
    DEFAULT_INTERVAL,
    DEFAULT_LOOK_AHEAD,
    DOMAIN,
    STALE_AFTER_HOURS,
)
from .email_ingestion import SparxEmailIngestion
from .health import SparxHealth
from .homework import assignment_summary, is_overdue, outstanding
from .parsing import SparxError, enrich_record
from .recognition import merge_star_history, star_streak
from .snapshot import CACHE_VERSION, valid_snapshot
from .timing import days_remaining, next_poll_at

_LOGGER = logging.getLogger(__name__)


class SparxCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass, _LOGGER, name=DOMAIN, config_entry=entry, update_interval=timedelta(minutes=30)
        )
        self.entry = entry
        self.lock = asyncio.Lock()
        self.store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self.client: SparxClient | None = None
        self.email = SparxEmailIngestion(self)
        self.health = SparxHealth(self)
        self.issue_id = f"stale_{entry.entry_id}"
        self.attempt = {"outcome": "not_attempted", "consecutive_failures": 0}
        self._set_next_interval()

    async def async_initialize(self) -> None:
        code = await self.hass.async_add_executor_job(read_browser_code)
        self.client = SparxClient(async_get_clientsession(self.hass), self.entry.data[CONF_BROWSER_URL], code)
        cached = await self.store.async_load()
        if valid_snapshot(cached, self.entry.data["child"]):
            if cached.get("cache_version") == CACHE_VERSION:
                self.data = cached
            elif "cache_version" not in cached:
                self.data = self._upgrade_cache(cached)
        await self.email.async_initialize()
        self._check_health()
        self.entry.async_on_unload(
            async_track_time_interval(
                self.hass,
                self._health_tick,
                timedelta(minutes=1),
                name="Sparx credential and freshness clock",
                cancel_on_shutdown=True,
            )
        )

    def _upgrade_cache(self, cached):
        """Recover provider progress from the old overview text, never from its SRP ratio."""
        observed_at = dt_util.parse_datetime(cached["last_successful_sync"])
        records = []
        try:
            for record in cached["homework"]:
                summary = record["summary_text"]
                match = re.search(r"Current homework:\s*(\d+(?:\.\d+)?)%", summary, re.I)
                reported = float(match[1]) if match else None
                updated = enrich_record(
                    {**record, "progress": reported}, record["details"], record.get("tasks"), observed_at
                )
                records.append(updated)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        return {**cached, "homework": records, "cache_version": CACHE_VERSION}

    @property
    def data_status(self):
        return "fresh" if self.is_fresh else "stale" if self.data else "unavailable"

    @property
    def snapshot_revision(self):
        if not self.last_sync:
            return None
        # Deadline transitions can change the projection between observations.
        now = dt_util.utcnow()
        overdue = sum(
            record["status"] == "outstanding" and is_overdue(record, self.today, now)
            for record in self.homework
        )
        return f"{self.last_sync.isoformat()}/{overdue}/{self.reader_star_streak['count']}"

    def _start_attempt(self):
        self.attempt.update(last_attempt=dt_util.utcnow().isoformat(), outcome="checking")

    def _finish_attempt(self, error=None):
        if error is None:
            self.attempt.update(outcome="success", consecutive_failures=0, failure_since=None, error=None)
        else:
            self.attempt.update(
                outcome="failed",
                consecutive_failures=self.attempt["consecutive_failures"] + 1,
                failure_since=self.attempt.get("failure_since") or self.attempt["last_attempt"],
                error={
                    "code": "collection_failed",
                    "stage": getattr(error, "stage", "snapshot"),
                    "subject_id": getattr(error, "subject", None),
                },
            )

    def _validated_snapshot(self, snapshot):
        if not valid_snapshot(snapshot, self.entry.data["child"]):
            raise SparxError("The Sparx snapshot was malformed or belonged to a different child")
        known = {row["product"] for row in self.homework}
        observed = {row["product"] for row in snapshot["homework"]}
        if known - observed:
            raise SparxError("A previously observed Sparx subject is missing")
        return merge_star_history({**snapshot, "cache_version": CACHE_VERSION}, self.data)

    @property
    def last_sync(self):
        return dt_util.parse_datetime(self.data["last_successful_sync"]) if self.data else None

    @property
    def is_fresh(self) -> bool:
        return self.last_sync is not None and dt_util.utcnow() - self.last_sync < timedelta(
            hours=STALE_AFTER_HOURS
        )

    @property
    def valid_from(self):
        return known_email_date(self.entry.data)

    @property
    def valid_for(self) -> float | None:
        return days_remaining(self.valid_from, dt_util.utcnow())

    @property
    def homework(self) -> list[dict]:
        return self.data["homework"] if self.data else []

    @property
    def today(self):
        from zoneinfo import ZoneInfo

        return dt_util.utcnow().astimezone(ZoneInfo(self.hass.config.time_zone)).date()

    def outstanding(self, *, use_look_ahead: bool = False) -> list[dict]:
        days = int(self.entry.options.get(CONF_LOOK_AHEAD, DEFAULT_LOOK_AHEAD)) if use_look_ahead else None
        return outstanding(self.homework, self.today, days, now=dt_util.utcnow())

    def assignment(self, record: dict) -> dict:
        return assignment_summary(record, self.today, dt_util.utcnow())

    @property
    def reader_star_streak(self) -> dict:
        return star_streak((self.data or {}).get("reader_star_history", {}), dt_util.utcnow())

    @callback
    def async_options_updated(self) -> None:
        self.email.async_options_updated()
        self._check_health()
        self._set_next_interval()
        if self._listeners:
            self._schedule_refresh()
        self.async_update_listeners()

    @callback
    def _set_next_interval(self) -> None:
        now = dt_util.utcnow()
        interval = int(self.entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL))
        self.next_sync = next_poll_at(now, self.hass.config.time_zone, interval)
        self.update_interval = max(self.next_sync - now, timedelta(seconds=1))

    @callback
    def _health_tick(self, now) -> None:
        self._check_health()
        self.email.async_schedule()
        self.async_update_listeners()

    @callback
    def _check_health(self, snapshot: dict | None = None) -> None:
        self.health.check(snapshot)

    async def _async_update_data(self) -> dict:
        async with self.lock:
            self._start_attempt()
            try:
                snapshot = self._validated_snapshot(
                    await self.client.snapshot(self.entry.data[CONF_PORTAL_URL])
                )
                await self.store.async_save(snapshot)
            except SparxError as err:
                self._finish_attempt(err)
                self._check_health()
                raise UpdateFailed(str(err)) from None
            else:
                self._finish_attempt()
                self._check_health(snapshot)
                return snapshot
            finally:
                self._set_next_interval()

    async def async_update_connection(self, supplied: dict, *, reject_older: bool = False) -> None:
        """Change settings only after the replacement can read the same child."""
        async with self.lock:
            candidate = connection_data(
                dict(self.entry.data), supplied, self.hass.config.time_zone, dt_util.utcnow()
            )
            issued = (
                dt_util.parse_datetime(candidate[CONF_VALID_FROM]) if candidate.get(CONF_VALID_FROM) else None
            )
            if reject_older and self.valid_from and issued and issued < self.valid_from:
                raise SparxError("An older email cannot replace the current link")
            credentials_unchanged = all(
                candidate[key] == self.entry.data[key] for key in (CONF_BROWSER_URL, CONF_PORTAL_URL)
            )
            if credentials_unchanged and not supplied.get(CONF_PORTAL_URL):
                # Polling and email preferences remain editable while
                # offline. They do not establish a new successful sync.
                self.hass.config_entries.async_update_entry(self.entry, data=candidate)
                self.async_update_listeners()
                return
            self._start_attempt()
            try:
                data, client, snapshot = await async_validate_connection(
                    self.hass, dict(self.entry.data), supplied, self.client.code
                )
                snapshot = self._validated_snapshot(snapshot)
                await self.store.async_save(snapshot)
            except SparxError as err:
                self._finish_attempt(err)
                self.async_update_listeners()
                raise
            self._finish_attempt()
            self.client = client
            self.hass.config_entries.async_update_entry(self.entry, data=data)
            self._set_next_interval()
            self.async_set_updated_data(snapshot)
            self._check_health(snapshot)

    async def async_import_email(self, message: str, *, reject_older: bool = False) -> None:
        supplied = {CONF_PORTAL_URL: message}
        await self.async_update_connection(supplied, reject_older=reject_older)
