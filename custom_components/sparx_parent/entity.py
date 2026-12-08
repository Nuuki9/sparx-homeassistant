"""Common device and data-freshness properties."""

from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SparxCoordinator


class SparxEntity(CoordinatorEntity[SparxCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: SparxCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.unique_id)},
            name=f"Sparx {coordinator.entry.data['child']}",
            manufacturer="Sparx Learning",
            model="Parent portal",
        )

    @property
    def available(self) -> bool:
        return self.coordinator.is_fresh
