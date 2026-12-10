"""Expose structured records and per-product progress in Home Assistant."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import PRODUCTS
from .coordinator import SparxCoordinator
from .email_ingestion import EMAIL_STATES
from .entity import SparxEntity
from .homework import due_date, in_period
from .snapshot import SCHEMA_VERSION, book_projection, observed_overdue


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities = [
        SparxHomeworkSensor(coordinator),
        SparxDataStatusSensor(coordinator),
        SparxObservedOverdueSensor(coordinator),
        SparxLastSyncSensor(coordinator),
        SparxTokenDateSensor(coordinator),
        SparxTokenDaysSensor(coordinator),
        SparxEmailStatusSensor(coordinator),
        SparxLastEmailSensor(coordinator),
        SparxLatestEmailSensor(coordinator),
        SparxEmailAgeSensor(coordinator),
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
        if product != "reader":
            entities.extend(
                [
                    SparxRecognitionSensor(coordinator, product, "xp_level"),
                    SparxRecognitionSensor(coordinator, product, "total_xp"),
                ]
            )
    entities.extend(
        SparxRecognitionSensor(coordinator, "reader", key)
        for key in ("total_srp", "star_streak", "current_book", "current_book_progress")
    )
    async_add_entities(entities)


class SparxDataStatusSensor(SparxEntity, SensorEntity):
    _attr_name = "Homework data status"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "homework_data_status")

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        return self.coordinator.data_status

    @property
    def extra_state_attributes(self):
        c = self.coordinator
        return {
            "data_role": "homework_snapshot",
            "schema_version": SCHEMA_VERSION,
            "config_entry_id": c.entry.entry_id,
            "snapshot_revision": c.snapshot_revision,
            "last_full_success": c.last_sync.isoformat() if c.last_sync else None,
            "next_scheduled_sync": c.next_sync.isoformat(),
            **c.attempt,
        }


class SparxObservedOverdueSensor(SparxEntity, SensorEntity):
    _attr_name = "Observed overdue homework"
    _unrecorded_attributes = frozenset({"homework"})

    def __init__(self, coordinator):
        super().__init__(coordinator, "observed_overdue")

    @property
    def records(self):
        c = self.coordinator
        return observed_overdue(c.homework, c.today, dt_util.utcnow())

    @property
    def native_value(self):
        return len(self.records)

    @property
    def extra_state_attributes(self):
        return {
            "older_catch_up_coverage": "unknown",
            "homework": [self.coordinator.assignment(record) for record in self.records],
        }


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


class SparxEmailStatusSensor(SparxEntity, SensorEntity):
    _attr_name = "Email ingestion"
    _attr_translation_key = "email_ingestion"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = EMAIL_STATES
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "email_ingestion")

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        return self.coordinator.email.status

    @property
    def extra_state_attributes(self):
        state = self.coordinator.email.state
        return {
            "automatic_enabled": self.coordinator.email.enabled,
            "last_check_manual": state.get("last_check_manual", False),
            "last_checked": state.get("last_checked"),
            "last_email_date": state.get("last_email_date"),
            "error": state.get("error"),
        }


class SparxLastEmailSensor(SparxEntity, SensorEntity):
    _attr_name = "Last email imported"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "last_email_imported")

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        value = self.coordinator.email.state.get("last_imported")
        return datetime.fromisoformat(value) if value else None


class SparxLatestEmailSensor(SparxEntity, SensorEntity):
    _attr_name = "Latest Sparx email"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "latest_sparx_email")

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        return self.coordinator.email.latest_email


class SparxEmailAgeSensor(SparxEntity, SensorEntity):
    _attr_name = "Sparx email age"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator):
        super().__init__(coordinator, "sparx_email_age")

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        value = self.coordinator.email.email_age
        return round(value, 2) if value is not None else None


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
            self._attr_state_class = SensorStateClass.MEASUREMENT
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
        attributes = self.coordinator.assignment(self.record)
        if self.key == "progress" and self.product == "reader" and self.record:
            attributes.update(
                reported_percent=self.record.get("reported_percent"),
                display_basis=self.record.get("display_basis"),
                completion_basis=self.record.get("completion_basis"),
            )
        return attributes


class SparxRecognitionSensor(SparxEntity, SensorEntity):
    """A subject-specific account achievement or current reading metric."""

    _unrecorded_attributes = frozenset({"description"})

    def __init__(self, coordinator, product, key):
        super().__init__(coordinator, f"{product}_{key}")
        self.product = product
        self.key = key
        labels = {
            "xp_level": "XP Level",
            "total_xp": "Total XP",
            "total_srp": "Total SRP",
            "star_streak": "Star Streak",
            "current_book": "Current Book",
            "current_book_progress": "Current Book progress",
        }
        self._attr_name = f"{PRODUCTS[product]} - {labels[key]}"
        self._attr_icon = "mdi:star-circle" if key != "current_book" else "mdi:book-open-page-variant"
        if key in ("total_xp", "total_srp"):
            self._attr_native_unit_of_measurement = "XP" if key == "total_xp" else "SRP"
            self._attr_state_class = SensorStateClass.TOTAL
        elif key != "current_book":
            self._attr_state_class = SensorStateClass.MEASUREMENT
        if key == "current_book_progress":
            self._attr_native_unit_of_measurement = PERCENTAGE
        elif key == "star_streak":
            self._attr_native_unit_of_measurement = "assignments"

    @property
    def record(self):
        return next((r for r in self.coordinator.homework if r["product"] == self.product), {})

    @property
    def available(self):
        return super().available and bool(self.record)

    @property
    def native_value(self):
        if self.key == "star_streak":
            return self.coordinator.reader_star_streak["count"]
        if self.key.startswith("current_book"):
            book = book_projection(self.record.get("current_book")) or {}
            return book.get("title" if self.key == "current_book" else "progress_percent")
        return self.record.get(self.key)

    @property
    def extra_state_attributes(self):
        attributes = {"subject": PRODUCTS[self.product]}
        if self.key == "current_book":
            book = book_projection(self.record.get("current_book")) or {}
            attributes.update(
                author=book.get("author"),
                description=book.get("description"),
                progress_percent=book.get("progress_percent"),
            )
        elif self.key == "current_book_progress":
            attributes["book"] = (self.record.get("current_book") or {}).get("title")
        elif self.key == "star_streak":
            attributes.update(
                {key: value for key, value in self.coordinator.reader_star_streak.items() if key != "count"}
            )
        return attributes
