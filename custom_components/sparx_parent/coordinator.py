"""Coordinate polling and replacement of expiring parent links."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import SparxClient, read_browser_code
from .const import CONF_BROWSER_URL, CONF_INTERVAL, CONF_PORTAL_URL, DEFAULT_INTERVAL, DOMAIN
from .parsing import SparxError, portal_url_from_message, school_from_url

_LOGGER = logging.getLogger(__name__)


class SparxCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(minutes=entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL)),
        )
        self.entry = entry
        self.lock = asyncio.Lock()
        self.store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self.client: SparxClient | None = None

    async def async_initialize(self) -> None:
        code = await self.hass.async_add_executor_job(read_browser_code)
        self.client = SparxClient(async_get_clientsession(self.hass), self.entry.data[CONF_BROWSER_URL], code)
        cached = await self.store.async_load()
        if isinstance(cached, dict):
            self.data = cached

    async def _async_update_data(self) -> dict:
        async with self.lock:
            try:
                snapshot = await self.client.snapshot(self.entry.data[CONF_PORTAL_URL])
            except SparxError as err:
                raise UpdateFailed(str(err)) from None
            await self.store.async_save(snapshot)
            return snapshot

    async def async_import_email(self, message: str) -> None:
        """Validate the new link before replacing the current working one.

        Polls share this lock so an old in-flight poll cannot replace newer data.
        """
        candidate = portal_url_from_message(message)
        if school_from_url(candidate) != school_from_url(self.entry.data[CONF_PORTAL_URL]):
            raise SparxError("This email belongs to a different school")
        async with self.lock:
            snapshot = await self.client.snapshot(candidate)
            if snapshot["child"].casefold() != self.entry.data["child"].casefold():
                raise SparxError("This email belongs to a different child")
            # The config entry update is synchronous. It takes effect only after
            # every subject was fetched successfully with the candidate link.
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, CONF_PORTAL_URL: candidate}
            )
            self.async_set_updated_data(snapshot)
            await self.store.async_save(snapshot)
