"""Sparx Parent integration."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir

from .const import CONF_VALID_FROM, DOMAIN
from .coordinator import SparxCoordinator
from .parsing import SparxError

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.CALENDAR, Platform.BUTTON, Platform.SELECT]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    async def import_email(call: ServiceCall) -> None:
        entry = hass.config_entries.async_get_entry(call.data["entry_id"])
        if entry is None or entry.domain != DOMAIN or not hasattr(entry, "runtime_data"):
            raise ServiceValidationError("Select a loaded Sparx Parent integration")
        try:
            await entry.runtime_data.async_import_email(call.data["message"], call.data.get(CONF_VALID_FROM))
        except SparxError as err:
            raise ServiceValidationError(str(err)) from None

    hass.services.async_register(
        DOMAIN,
        "import_email",
        import_email,
        schema=vol.Schema(
            {
                vol.Required("entry_id"): cv.string,
                vol.Required("message"): cv.string,
                vol.Optional(CONF_VALID_FROM): cv.string,
            }
        ),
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
    coordinator.email.async_start()
    entry.async_on_unload(entry.add_update_listener(async_update_options))


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    entry.runtime_data.async_options_updated()


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.version == 1:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_VALID_FROM: entry.data.get(CONF_VALID_FROM)},
            version=2,
        )
    return entry.version == 2


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        raise HomeAssistantError("Could not unload the Sparx entities")


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    ir.async_delete_issue(hass, DOMAIN, f"stale_{entry.entry_id}")
    coordinator = SparxCoordinator(hass, entry)
    await coordinator.store.async_remove()
    await coordinator.email.store.async_remove()
