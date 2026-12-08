"""Per-product outstanding flags using the configured look-ahead."""

from homeassistant.components.binary_sensor import BinarySensorEntity

from .const import PRODUCTS
from .entity import SparxEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SparxOutstandingSensor(entry.runtime_data, product) for product in PRODUCTS])


class SparxOutstandingSensor(SparxEntity, BinarySensorEntity):
    _attr_icon = "mdi:clipboard-alert-outline"
    _unrecorded_attributes = frozenset({"assignment"})

    def __init__(self, coordinator, product):
        super().__init__(coordinator, f"{product}_outstanding")
        self.product = product
        self._attr_name = f"{PRODUCTS[product]} homework outstanding"

    @property
    def records(self):
        return [
            record
            for record in self.coordinator.outstanding(use_look_ahead=True)
            if record["product"] == self.product
        ]

    @property
    def available(self) -> bool:
        return super().available and any(
            record["product"] == self.product for record in self.coordinator.homework
        )

    @property
    def is_on(self) -> bool:
        return bool(self.records)

    @property
    def extra_state_attributes(self):
        record = next(
            (record for record in self.coordinator.homework if record["product"] == self.product), {}
        )
        return self.coordinator.assignment(record)
