"""Coordinate scheduled polling, link replacement and stale-data Repairs."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import SparxClient, read_browser_code
from .connection import async_validate_connection, connection_data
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
from .homework import assignment_summary, outstanding
from .parsing import SparxError
from .recognition import merge_star_history, star_streak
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
        self.issue_id = f"stale_{entry.entry_id}"
        self._set_next_interval()

    async def async_initialize(self) -> None:
        code = await self.hass.async_add_executor_job(read_browser_code)
        self.client = SparxClient(async_get_clientsession(self.hass), self.entry.data[CONF_BROWSER_URL], code)
        cached = await self.store.async_load()
        if isinstance(cached, dict):
            self.data = cached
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
        value = self.entry.data.get(CONF_VALID_FROM)
        return dt_util.parse_datetime(value) if value else None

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
        self._set_next_interval()
        if self._listeners:
            self._schedule_refresh()
        self.async_update_listeners()

    @callback
    def _set_next_interval(self) -> None:
        now = dt_util.utcnow()
        interval = int(self.entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL))
        self.update_interval = max(
            next_poll_at(now, self.hass.config.time_zone, interval) - now, timedelta(seconds=1)
        )

    @callback
    def _health_tick(self, now) -> None:
        self._check_health()
        self.email.async_schedule()
        self.async_update_listeners()

    @callback
    def _check_health(self, snapshot: dict | None = None) -> None:
        data = snapshot if snapshot is not None else self.data
        last_sync = dt_util.parse_datetime(data["last_successful_sync"]) if data else None
        baseline = last_sync or self.entry.created_at
        if dt_util.utcnow() - baseline < timedelta(hours=STALE_AFTER_HOURS):
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return
        last_sync_text = dt_util.as_local(last_sync).strftime("%Y-%m-%d %H:%M %Z") if last_sync else "Never"
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self.issue_id,
            config_entry_id=self.entry.entry_id,
            is_fixable=True,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="stale_data",
            data={"entry_id": self.entry.entry_id},
            translation_placeholders={
                "name": self.entry.data["child"],
                "last_sync": last_sync_text,
                "configuration_url": f"/config/integrations/integration/{DOMAIN}",
            },
        )

    async def _async_update_data(self) -> dict:
        async with self.lock:
            try:
                snapshot = await self.client.snapshot(self.entry.data[CONF_PORTAL_URL])
            except SparxError as err:
                self._check_health()
                raise UpdateFailed(str(err)) from None
            else:
                snapshot = merge_star_history(snapshot, self.data)
                await self.store.async_save(snapshot)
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
                # Polling preferences and date corrections remain editable while
                # offline. They do not establish a new successful sync.
                self.hass.config_entries.async_update_entry(self.entry, data=candidate)
                self.async_update_listeners()
                return
            data, client, snapshot = await async_validate_connection(
                self.hass, dict(self.entry.data), supplied, self.client.code
            )
            self.client = client
            self.hass.config_entries.async_update_entry(self.entry, data=data)
            self._set_next_interval()
            snapshot = merge_star_history(snapshot, self.data)
            self.async_set_updated_data(snapshot)
            self._check_health(snapshot)
            await self.store.async_save(snapshot)

    async def async_import_email(
        self, message: str, valid_from: str | None = None, *, reject_older: bool = False
    ) -> None:
        supplied = {CONF_PORTAL_URL: message}
        if valid_from:
            supplied[CONF_VALID_FROM] = valid_from
        await self.async_update_connection(supplied, reject_older=reject_older)
