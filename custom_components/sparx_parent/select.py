"""Choose the saved IMAP connection from the device's Configuration section."""

from collections import Counter

from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from .const import CONF_EMAIL_ENABLED, CONF_EMAIL_ENTRY
from .entity import SparxEntity

NOT_CONFIGURED = "Not configured"


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([SparxImapConnectionSelect(entry.runtime_data)])


class SparxImapConnectionSelect(SparxEntity, SelectEntity):
    _attr_name = "IMAP connection"
    _attr_icon = "mdi:email-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator):
        super().__init__(coordinator, "email_imap_entry")

    @property
    def available(self):
        return True

    @property
    def connections(self):
        entries = self.hass.config_entries.async_entries("imap")
        labels = {entry.entry_id: f"{entry.title} ({entry.data.get('folder', 'INBOX')})" for entry in entries}
        counts = Counter(labels.values())
        connections = {
            f"{labels[entry.entry_id]} [{entry.entry_id}]"
            if counts[labels[entry.entry_id]] > 1
            else labels[entry.entry_id]: entry.entry_id
            for entry in entries
        }
        selected = self.coordinator.entry.options.get(CONF_EMAIL_ENTRY)
        if selected and selected not in connections.values():
            connections[f"Unavailable connection ({selected})"] = selected
        return connections

    @property
    def options(self):
        return [NOT_CONFIGURED, *sorted(self.connections)]

    @property
    def current_option(self):
        selected = self.coordinator.entry.options.get(CONF_EMAIL_ENTRY)
        return next(
            (label for label, entry_id in self.connections.items() if entry_id == selected), NOT_CONFIGURED
        )

    async def async_select_option(self, option):
        options = dict(self.coordinator.entry.options)
        if option == NOT_CONFIGURED:
            options.pop(CONF_EMAIL_ENTRY, None)
            options[CONF_EMAIL_ENABLED] = False
        else:
            source_id = self.connections.get(option)
            source = self.hass.config_entries.async_get_entry(source_id) if source_id else None
            if source is None or source.domain != "imap":
                raise HomeAssistantError("Choose an existing IMAP connection")
            options[CONF_EMAIL_ENTRY] = source_id
        self.hass.config_entries.async_update_entry(self.coordinator.entry, options=options)
        self.async_write_ha_state()
