"""Per-product outstanding flags using the configured look-ahead."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.helpers.entity import EntityCategory

from .const import PRODUCTS
from .entity import SparxEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(
        [
            *[SparxOutstandingSensor(entry.runtime_data, product) for product in PRODUCTS],
            SparxGoldReaderSensor(entry.runtime_data),
            SparxAttentionSensor(entry.runtime_data),
        ]
    )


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


class SparxAttentionSensor(SparxEntity, BinarySensorEntity):
    _attr_name = "Attention required"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "attention_required")

    @property
    def available(self):
        return True

    @property
    def is_on(self):
        return bool(self.coordinator.health.report().reasons)

    @property
    def extra_state_attributes(self):
        report = self.coordinator.health.report()
        return {"severity": report.severity, "reasons": list(report.reasons)}


class SparxGoldReaderSensor(SparxEntity, BinarySensorEntity):
    _attr_name = "Reader - Gold Reader"
    _attr_icon = "mdi:medal"

    def __init__(self, coordinator):
        super().__init__(coordinator, "reader_gold_reader")

    @property
    def available(self):
        return super().available and any(
            record["product"] == "reader" for record in self.coordinator.homework
        )

    @property
    def is_on(self):
        return next(
            (r.get("gold_reader") for r in self.coordinator.homework if r["product"] == "reader"), None
        )

    @property
    def extra_state_attributes(self):
        return {"subject": "Reader"}
