"""Set up Sparx Parent through the UI."""

from __future__ import annotations

import hashlib

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SparxClient, read_browser_code
from .const import CONF_BROWSER_URL, CONF_INTERVAL, CONF_PORTAL_URL, DEFAULT_INTERVAL, DOMAIN
from .parsing import SparxError, browser_function_url, portal_url_from_message, school_from_url

_DEFAULT_BROWSER = "http://playwright:3000/?stealth=1&--disable-web-security=true"


class SparxConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict | None = None):
        errors = {}
        if user_input is not None:
            try:
                portal = portal_url_from_message(user_input[CONF_PORTAL_URL])
                browser_function_url(user_input[CONF_BROWSER_URL])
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
                    data={
                        CONF_BROWSER_URL: user_input[CONF_BROWSER_URL],
                        CONF_PORTAL_URL: portal,
                        "child": child,
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_BROWSER_URL, default=_DEFAULT_BROWSER): str,
                    vol.Required(CONF_PORTAL_URL): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    ),
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return SparxOptionsFlow()


class SparxOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input: dict | None = None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_INTERVAL, default=self.config_entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL)
                    ): vol.All(vol.Coerce(int), vol.Range(min=5, max=360)),
                }
            ),
        )
