"""Expose structured records and per-product progress in Home Assistant."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import PRODUCTS
from .coordinator import SparxCoordinator
from .entity import SparxEntity
from .homework import due_date, in_period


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
    # Assignment details are available live, without duplicating them in history.
    _unrecorded_attributes = frozenset({"homework"})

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
        return {"homework": [self.coordinator.assignment(record) for record in self.records]}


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
    _attr_device_class = SensorDeviceClass.DATE
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SparxCoordinator) -> None:
        super().__init__(coordinator, "token_valid_from")

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self):
        value = self.coordinator.valid_from
        return value.astimezone(ZoneInfo(self.hass.config.time_zone)).date() if value else None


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
    _unrecorded_attributes = frozenset({"assignment"})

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
    def available(self) -> bool:
        return super().available and bool(self.record)

    @property
    def device_class(self):
        if self.key == "due_at" and not self.record.get("due_at") and due_date(self.record):
            return SensorDeviceClass.DATE
        return super().device_class

    @property
    def native_value(self):
        value = self.record.get(self.key)
        if self.key == "due_at":
            return datetime.fromisoformat(value) if value else due_date(self.record)
        return value

    @property
    def extra_state_attributes(self) -> dict:
        return self.coordinator.assignment(self.record)
