"""Allow a refresh even when the saved homework is stale."""

from homeassistant.components.button import ButtonEntity

from .const import CONF_EMAIL_ENTRY
from .entity import SparxEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SparxSyncButton(entry.runtime_data), SparxEmailCheckButton(entry.runtime_data)])


class SparxSyncButton(SparxEntity, ButtonEntity):
    _attr_name = "Sync now"
    _attr_icon = "mdi:sync"

    def __init__(self, coordinator):
        super().__init__(coordinator, "sync_now")

    @property
    def available(self) -> bool:
        return True

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()


class SparxEmailCheckButton(SparxEntity, ButtonEntity):
    _attr_name = "Check emails now"
    _attr_icon = "mdi:email-sync-outline"

    def __init__(self, coordinator):
        super().__init__(coordinator, "check_emails_now")

    @property
    def available(self):
        return bool(self.coordinator.entry.options.get(CONF_EMAIL_ENTRY))

    async def async_press(self):
        await self.coordinator.email.async_check(manual=True)
