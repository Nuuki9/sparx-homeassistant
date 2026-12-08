"""Expose structured records and per-product progress in Home Assistant."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, PRODUCTS
from .coordinator import SparxCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities = [SparxHomeworkSensor(coordinator), SparxLastSyncSensor(coordinator)]
    for product in PRODUCTS:
        entities.extend(
            [
                SparxProductSensor(coordinator, product, "progress"),
                SparxProductSensor(coordinator, product, "due_at"),
            ]
        )
    async_add_entities(entities)


class SparxEntity(CoordinatorEntity[SparxCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: SparxCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.config_entry.unique_id)},
            name=f"Sparx {coordinator.entry.data['child']}",
            manufacturer="Sparx Learning",
            model="Parent portal",
        )


class SparxHomeworkSensor(SparxEntity):
    _attr_name = "Homework outstanding"
    _attr_icon = "mdi:book-open-page-variant"
    # The current data remains accessible to dashboards and automations. Large
    # page snapshots are kept out of recorder history and retained in our cache.
    _unrecorded_attributes = frozenset({"homework"})

    def __init__(self, coordinator: SparxCoordinator) -> None:
        super().__init__(coordinator, "homework")

    @property
    def native_value(self) -> int:
        return sum(record.get("status") == "outstanding" for record in self.coordinator.data["homework"])

    @property
    def extra_state_attributes(self) -> dict:
        return self.coordinator.data


class SparxLastSyncSensor(SparxEntity):
    _attr_name = "Last successful sync"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SparxCoordinator) -> None:
        super().__init__(coordinator, "last_sync")

    @property
    def available(self) -> bool:
        return self.coordinator.data is not None

    @property
    def native_value(self) -> datetime:
        return datetime.fromisoformat(self.coordinator.data["last_successful_sync"])


class SparxProductSensor(SparxEntity):
    def __init__(self, coordinator: SparxCoordinator, product: str, key: str) -> None:
        super().__init__(coordinator, f"{product}_{key}")
        self.product = product
        self.key = key
        self._attr_name = f"{PRODUCTS[product]} {'progress' if key == 'progress' else 'due'}"
        if key == "progress":
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_icon = "mdi:progress-check"
        else:
            self._attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def record(self) -> dict:
        return next(
            (record for record in self.coordinator.data["homework"] if record["product"] == self.product), {}
        )

    @property
    def available(self) -> bool:
        return super().available and bool(self.record)

    @property
    def native_value(self):
        value = self.record.get(self.key)
        return datetime.fromisoformat(value) if value and self.key == "due_at" else value
