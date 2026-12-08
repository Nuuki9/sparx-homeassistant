"""Sparx Parent integration."""

from __future__ import annotations

from datetime import timedelta

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import CONF_INTERVAL, DEFAULT_INTERVAL, DOMAIN
from .coordinator import SparxCoordinator
from .parsing import SparxError

PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    async def import_email(call: ServiceCall) -> None:
        entry = hass.config_entries.async_get_entry(call.data["entry_id"])
        if entry is None or entry.domain != DOMAIN or not hasattr(entry, "runtime_data"):
            raise ServiceValidationError("Select a loaded Sparx Parent integration")
        try:
            await entry.runtime_data.async_import_email(call.data["message"])
        except SparxError as err:
            raise ServiceValidationError(str(err)) from None

    hass.services.async_register(
        DOMAIN,
        "import_email",
        import_email,
        schema=vol.Schema({vol.Required("entry_id"): cv.string, vol.Required("message"): cv.string}),
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    coordinator = SparxCoordinator(hass, entry)
    await coordinator.async_initialize()
    if coordinator.data is None:
        await coordinator.async_config_entry_first_refresh()
    else:
        await coordinator.async_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_update_options))


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    interval = timedelta(minutes=entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL))
    if entry.runtime_data.update_interval != interval:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        raise HomeAssistantError("Could not unload the Sparx entities")


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    coordinator = SparxCoordinator(hass, entry)
    await coordinator.store.async_remove()
