"""Allow a refresh even when the saved homework is stale."""

from homeassistant.components.button import ButtonEntity

from .entity import SparxEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SparxSyncButton(entry.runtime_data)])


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
