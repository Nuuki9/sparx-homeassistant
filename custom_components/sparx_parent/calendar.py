"""All-day due dates for every outstanding homework, without look-ahead filtering."""

from datetime import timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .const import PRODUCTS
from .entity import SparxEntity
from .homework import due_date
from .snapshot import safe_text


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SparxHomeworkCalendar(entry.runtime_data)])


class SparxHomeworkCalendar(SparxEntity, CalendarEntity):
    _attr_name = "Outstanding homework"
    _attr_icon = "mdi:calendar-check"

    def __init__(self, coordinator):
        super().__init__(coordinator, "homework_calendar")

    @property
    def events(self) -> list[CalendarEvent]:
        events = []
        for record in self.coordinator.outstanding():
            day = due_date(record)
            if day is None:
                continue
            product = PRODUCTS[record["product"]]
            details = self.coordinator.assignment(record)["assignment"]
            instructions = safe_text(details.get("text")) or ""
            description = f"Progress {record['progress']}%\nDeadline {record.get('due_at') or day}"
            if points := details.get("reading_points"):
                description += f"\nReading points: {points['earned']} / {points['target']} SRP"
            if instructions:
                description += f"\n\n{instructions}"
            events.append(
                CalendarEvent(
                    start=day,
                    end=day + timedelta(days=1),
                    summary=f"Sparx {product} homework",
                    description=description,
                    uid=f"{self.coordinator.entry.entry_id}_{record['id']}",
                )
            )
        return events

    @property
    def event(self) -> CalendarEvent | None:
        return next((event for event in self.events if event.end_datetime_local > dt_util.now()), None)

    async def async_get_events(self, hass, start_date, end_date) -> list[CalendarEvent]:
        if not self.available:
            raise HomeAssistantError("Sparx homework data is more than 24 hours old")
        return [
            event
            for event in self.events
            if event.start_datetime_local < end_date and event.end_datetime_local > start_date
        ]
