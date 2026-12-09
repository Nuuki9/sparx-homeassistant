"""Set up Sparx Parent through the UI."""

from __future__ import annotations

import hashlib

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.data_entry_flow import SectionConfig, section
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .api import SparxClient, read_browser_code
from .connection import async_validate_connection, connection_data
from .const import (
    CONF_BROWSER_URL,
    CONF_EMAIL_CHILD,
    CONF_EMAIL_ENABLED,
    CONF_EMAIL_ENTRY,
    CONF_EMAIL_LATE_DAYS,
    CONF_INTERVAL,
    CONF_LOOK_AHEAD,
    CONF_PORTAL_URL,
    CONF_TOKEN_WARNING_DAYS,
    DEFAULT_EMAIL_LATE_DAYS,
    DEFAULT_INTERVAL,
    DEFAULT_LOOK_AHEAD,
    DEFAULT_TOKEN_WARNING_DAYS,
    DOMAIN,
)
from .parsing import SparxError, school_from_url

_DEFAULT_BROWSER = "http://playwright:3000/?stealth=1&--disable-web-security=true"


class EmailSettingsError(SparxError):
    """The selected email source or child name is invalid."""


class SparxConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 3

    async def async_step_user(self, user_input: dict | None = None):
        errors = {}
        if user_input is not None:
            try:
                settings = connection_data({}, user_input, self.hass.config.time_zone, dt_util.utcnow())
                portal = settings[CONF_PORTAL_URL]
                code = await self.hass.async_add_executor_job(read_browser_code)
                client = SparxClient(async_get_clientsession(self.hass), user_input[CONF_BROWSER_URL], code)
                overview = await client.overview(portal)
            except SparxError:
                errors["base"] = "cannot_connect"
            else:
                child = overview["child"]
                identity = hashlib.sha256(
                    f"{school_from_url(portal)}:{child.casefold()}".encode()
                ).hexdigest()
                await self.async_set_unique_id(identity)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Sparx {child}",
                    data={**settings, "child": child},
                    options=poll_options(None, user_input),
                )
        return self.async_show_form(
            step_id="user",
            data_schema=connection_schema(None),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input: dict | None = None):
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            user_input = form_values(user_input)
            try:
                await async_apply_connection(self.hass, entry, user_input)
                self.hass.config_entries.async_update_entry(entry, options=poll_options(entry, user_input))
            except EmailSettingsError:
                errors["base"] = "invalid_email"
            except SparxError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_abort(reason="reconfigure_successful")
        return self.async_show_form(
            step_id="reconfigure", data_schema=connection_schema(entry), errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return SparxOptionsFlow()


class SparxOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input: dict | None = None):
        errors = {}
        if user_input is not None:
            user_input = form_values(user_input)
            try:
                await async_apply_connection(self.hass, self.config_entry, user_input)
            except EmailSettingsError:
                errors["base"] = "invalid_email"
            except SparxError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(title="", data=poll_options(self.config_entry, user_input))
        return self.async_show_form(
            step_id="init",
            data_schema=connection_schema(self.config_entry),
            errors=errors,
        )


def connection_schema(entry):
    fields = {
        vol.Required(
            CONF_BROWSER_URL, default=entry.data[CONF_BROWSER_URL] if entry else _DEFAULT_BROWSER
        ): str,
        (vol.Optional(CONF_PORTAL_URL) if entry else vol.Required(CONF_PORTAL_URL)): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        ),
        vol.Required(
            CONF_INTERVAL,
            default=(entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL) if entry else DEFAULT_INTERVAL),
        ): vol.All(vol.Coerce(int), vol.Range(min=5, max=360)),
        vol.Required(
            CONF_LOOK_AHEAD,
            default=(entry.options.get(CONF_LOOK_AHEAD, DEFAULT_LOOK_AHEAD) if entry else DEFAULT_LOOK_AHEAD),
        ): vol.All(vol.Coerce(int), vol.Range(min=0, max=365)),
    }
    if entry:
        email_fields = {
            vol.Optional(CONF_EMAIL_ENABLED, default=entry.options.get(CONF_EMAIL_ENABLED, False)): bool,
            vol.Optional(
                CONF_EMAIL_ENTRY,
                **(
                    {"default": entry.options[CONF_EMAIL_ENTRY]}
                    if entry.options.get(CONF_EMAIL_ENTRY)
                    else {}
                ),
            ): selector.ConfigEntrySelector(selector.ConfigEntrySelectorConfig(integration="imap")),
            vol.Optional(
                CONF_EMAIL_CHILD, default=entry.options.get(CONF_EMAIL_CHILD) or entry.data["child"]
            ): str,
            vol.Required(
                CONF_EMAIL_LATE_DAYS, default=entry.options.get(CONF_EMAIL_LATE_DAYS, DEFAULT_EMAIL_LATE_DAYS)
            ): vol.All(vol.Coerce(int), vol.Range(min=0, max=365)),
            vol.Required(
                CONF_TOKEN_WARNING_DAYS,
                default=entry.options.get(CONF_TOKEN_WARNING_DAYS, DEFAULT_TOKEN_WARNING_DAYS),
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
        }
        return vol.Schema(
            {
                vol.Required("email", default={}): section(
                    vol.Schema(email_fields), SectionConfig(collapsed=False)
                ),
                vol.Required("web", default={}): section(vol.Schema(fields), SectionConfig(collapsed=False)),
            }
        )
    return vol.Schema(fields)


def form_values(supplied):
    """Keep stored options flat while presenting clearly separated UI sections."""
    values = {key: value for key, value in supplied.items() if key not in ("email", "web")}
    values.update(supplied.get("email", {}))
    values.update(supplied.get("web", {}))
    return values


def poll_options(entry, supplied):
    previous = entry.options if entry else {}
    options = {
        CONF_INTERVAL: int(supplied.get(CONF_INTERVAL, previous.get(CONF_INTERVAL, DEFAULT_INTERVAL))),
        CONF_LOOK_AHEAD: int(
            supplied.get(CONF_LOOK_AHEAD, previous.get(CONF_LOOK_AHEAD, DEFAULT_LOOK_AHEAD))
        ),
    }
    for key in (CONF_EMAIL_ENABLED, CONF_EMAIL_ENTRY, CONF_EMAIL_CHILD):
        if key in supplied or key in previous:
            options[key] = supplied.get(key, previous.get(key))
    for key, default in (
        (CONF_EMAIL_LATE_DAYS, DEFAULT_EMAIL_LATE_DAYS),
        (CONF_TOKEN_WARNING_DAYS, DEFAULT_TOKEN_WARNING_DAYS),
    ):
        options[key] = int(supplied.get(key, previous.get(key, default)))
    if options.get(CONF_EMAIL_CHILD):
        options[CONF_EMAIL_CHILD] = options[CONF_EMAIL_CHILD].strip()
    return options


async def async_apply_connection(hass, entry, supplied):
    options = poll_options(entry, supplied)
    if options.get(CONF_EMAIL_ENABLED):
        source = hass.config_entries.async_get_entry(options.get(CONF_EMAIL_ENTRY, ""))
        child = options.get(CONF_EMAIL_CHILD) or entry.data["child"]
        if (
            source is None
            or source.domain != "imap"
            or not child.strip()
            or len(child) > 100
            or any(char in child for char in "\r\n\x00")
        ):
            raise EmailSettingsError("Choose an IMAP connection and a valid child name")
    if entry.state is ConfigEntryState.LOADED and hasattr(entry, "runtime_data"):
        await entry.runtime_data.async_update_connection(supplied)
    else:
        data, _, _ = await async_validate_connection(hass, dict(entry.data), supplied)
        hass.config_entries.async_update_entry(entry, data=data)
        await hass.config_entries.async_reload(entry.entry_id)
