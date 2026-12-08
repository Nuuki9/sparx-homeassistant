"""Exercise the integration through HA's real config flow and sensor platform."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from homeassistant import loader
from homeassistant.config_entries import SOURCE_USER, ConfigEntries
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry, device_registry, entity_registry, frame

from custom_components.sparx_parent.api import SparxClient
from custom_components.sparx_parent.const import DOMAIN
from custom_components.sparx_parent.parsing import SparxError


class HomeAssistantTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="sparx-ha-test-")
        root = Path(__file__).resolve().parents[1]
        Path(self.temp.name, "custom_components").symlink_to(
            root / "custom_components", target_is_directory=True
        )
        self.hass = HomeAssistant(self.temp.name)
        self.hass.config_entries = ConfigEntries(self.hass, {})
        await self.hass.config_entries.async_initialize()
        loader.async_setup(self.hass)
        frame.async_setup(self.hass)
        device_registry.async_setup(self.hass)
        await area_registry.async_load(self.hass)
        await device_registry.async_load(self.hass)
        await entity_registry.async_load(self.hass)
        self.fail = False
        self.read_calls = []

        async def read(client, url, mode):
            self.read_calls.append(mode)
            if self.fail or parse_qs(urlsplit(url).query).get("token") == ["invalid-token"]:
                raise SparxError("Synthetic failed read")
            query = urlsplit(url).query
            if mode == "overview":
                return {
                    "child": "Example Student",
                    "records": [
                        {
                            "product": "reader",
                            "progress": 100,
                            "summary_text": "Current homework: 100% due Thu 10th 8am\nPrevious homework: 5/5 completed",
                            "subject_url": "https://parent.sparx-learning.com/v1/reader?" + query,
                        }
                    ],
                }
            return {
                "text": "Due date: 10 Dec 2026\nCompletion: 450 / 200 SRP",
                "labels": [],
                "books": [],
                "assignment_id": None,
                "assignment_url": None,
            }

        self.reader = patch.object(SparxClient, "_read", read)
        self.reader.start()
        self.sessions = [
            patch(
                "custom_components.sparx_parent.config_flow.async_get_clientsession", return_value=object()
            ),
            patch(
                "custom_components.sparx_parent.coordinator.async_get_clientsession", return_value=object()
            ),
        ]
        for session in self.sessions:
            session.start()

    async def asyncTearDown(self):
        await self.hass.async_stop(force=True)
        self.reader.stop()
        for session in self.sessions:
            session.stop()
        self.temp.cleanup()

    def link(self, token="initial-token"):
        return "https://parent.sparx-learning.com/v1?" + urlencode(
            {"school": "example-school", "notification": "example-notification", "token": token}
        )

    async def configure(self):
        result = await self.hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        self.assertEqual(result["type"], "form")
        result = await self.hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "browser_url": "http://browser:3000",
                "portal_url": self.link(),
            },
        )
        self.assertEqual(result["type"], "create_entry", result)
        await self.hass.async_block_till_done()
        return result["result"]

    async def test_setup_and_data_entities(self):
        entry = await self.configure()
        self.assertTrue(entry.runtime_data.last_update_success)
        states = {state.name: state for state in self.hass.states.async_all("sensor")}
        homework = next(state for name, state in states.items() if name.endswith("Homework outstanding"))
        self.assertEqual(homework.state, "0")
        self.assertEqual(homework.attributes["homework"][0]["reading_points"]["earned"], 450)
        self.assertNotIn("initial-token", str(homework.attributes))

    async def test_failed_poll_preserves_data_and_last_sync(self):
        entry = await self.configure()
        previous = deepcopy(entry.runtime_data.data)
        self.fail = True
        await entry.runtime_data.async_refresh()
        await self.hass.async_block_till_done()
        self.assertFalse(entry.runtime_data.last_update_success)
        self.assertEqual(entry.runtime_data.data, previous)
        states = {state.name: state for state in self.hass.states.async_all("sensor")}
        sync = next(state for name, state in states.items() if name.endswith("Last successful sync"))
        homework = next(state for name, state in states.items() if name.endswith("Homework outstanding"))
        self.assertNotEqual(sync.state, "unavailable")
        self.assertEqual(homework.state, "unavailable")

    async def test_failed_import_keeps_working_link(self):
        entry = await self.configure()
        with self.assertRaises(ServiceValidationError):
            await self.hass.services.async_call(
                DOMAIN,
                "import_email",
                {"entry_id": entry.entry_id, "message": self.link("invalid-token")},
                blocking=True,
            )
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["initial-token"])

    async def test_successful_import_without_reload(self):
        entry = await self.configure()
        original_coordinator = entry.runtime_data
        await self.hass.services.async_call(
            DOMAIN,
            "import_email",
            {"entry_id": entry.entry_id, "message": self.link("replacement-token")},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["replacement-token"])
        self.assertIs(entry.runtime_data, original_coordinator)

    async def test_options_reload_poll_interval(self):
        entry = await self.configure()
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        self.assertEqual(result["type"], "form")
        result = await self.hass.config_entries.options.async_configure(
            result["flow_id"], {"update_interval": 45}
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertEqual(entry.runtime_data.update_interval.total_seconds(), 45 * 60)

    async def test_offline_reload_retains_last_sync(self):
        entry = await self.configure()
        previous_sync = entry.runtime_data.data["last_successful_sync"]
        self.fail = True
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertFalse(entry.runtime_data.last_update_success)
        self.assertEqual(entry.runtime_data.data["last_successful_sync"], previous_sync)


if __name__ == "__main__":
    unittest.main()
