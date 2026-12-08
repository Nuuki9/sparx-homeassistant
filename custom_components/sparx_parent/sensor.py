"""Expose structured records and per-product progress in Home Assistant."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import PRODUCTS
from .coordinator import SparxCoordinator
from .entity import SparxEntity
from .homework import in_period


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities = [
        SparxHomeworkSensor(coordinator),
        SparxLastSyncSensor(coordinator),
        SparxTokenDateSensor(coordinator),
        SparxTokenDaysSensor(coordinator),
        SparxHomeworkSensor(coordinator, "today"),
        SparxHomeworkSensor(coordinator, "tomorrow"),
        SparxHomeworkSensor(coordinator, "this_week"),
    ]
    for product in PRODUCTS:
        entities.extend(
            [
                SparxProductSensor(coordinator, product, "progress"),
                SparxProductSensor(coordinator, product, "due_at"),
            ]
        )
    async_add_entities(entities)


class SparxHomeworkSensor(SparxEntity, SensorEntity):
    _attr_name = "Homework outstanding"
    _attr_icon = "mdi:book-open-page-variant"
    # The current data remains accessible to dashboards and automations. Large
    # page snapshots are kept out of recorder history and retained in our cache.
    _unrecorded_attributes = frozenset({"homework", "all_homework"})

    def __init__(self, coordinator: SparxCoordinator, period: str | None = None) -> None:
        super().__init__(coordinator, "homework" if period is None else f"homework_due_{period}")
        self.period = period
        if period:
            self._attr_name = f"Homework due {period.replace('_', ' ')}"

    @property
    def records(self) -> list[dict]:
        if self.period is None:
            return self.coordinator.outstanding(use_look_ahead=True)
        return in_period(self.coordinator.outstanding(), self.period, self.coordinator.today)

    @property
    def native_value(self) -> int:
        return len(self.records)

    @property
    def extra_state_attributes(self) -> dict:
        attributes = {
            "homework": self.records,
            "last_successful_sync": self.coordinator.data["last_successful_sync"],
        }
        if self.period is None:
            attributes["all_homework"] = self.coordinator.homework
        return attributes


class SparxLastSyncSensor(SparxEntity, SensorEntity):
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


class SparxTokenDateSensor(SparxEntity, SensorEntity):
    _attr_name = "Token valid from"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SparxCoordinator) -> None:
        super().__init__(coordinator, "token_valid_from")

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self):
        return self.coordinator.valid_from


class SparxTokenDaysSensor(SparxEntity, SensorEntity):
    _attr_name = "Token valid for"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SparxCoordinator) -> None:
        super().__init__(coordinator, "token_valid_for")

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self):
        return self.coordinator.valid_for


class SparxProductSensor(SparxEntity, SensorEntity):
    _unrecorded_attributes = frozenset({"homework", "details", "tasks", "summary_text"})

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
        return next((record for record in self.coordinator.homework if record["product"] == self.product), {})

    @property
    def outstanding_records(self) -> list[dict]:
        return [record for record in self.coordinator.outstanding() if record["product"] == self.product]

    @property
    def available(self) -> bool:
        return super().available and bool(self.record)

    @property
    def native_value(self):
        record = self.record if self.key == "progress" else next(iter(self.outstanding_records), {})
        value = record.get(self.key)
        return datetime.fromisoformat(value) if value and self.key == "due_at" else value

    @property
    def extra_state_attributes(self) -> dict:
        if self.key == "progress":
            return self.record
        records = self.outstanding_records
        return {**next(iter(records), {}), "homework": records}
