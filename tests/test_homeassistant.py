"""Exercise the integration through HA's real config flow and sensor platform."""

import tempfile
import unittest
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

from homeassistant import loader
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigEntries
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry, device_registry, entity_registry, frame
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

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
        # Exercise the real calendar platform and services without opening an
        # HTTP listener in unit tests. HTTP transport is outside this integration.
        self.hass.http = Mock()
        self.hass.config.components.add("http")
        self.hass.config_entries = ConfigEntries(self.hass, {})
        await self.hass.config_entries.async_initialize()
        loader.async_setup(self.hass)
        frame.async_setup(self.hass)
        device_registry.async_setup(self.hass)
        await area_registry.async_load(self.hass)
        await device_registry.async_load(self.hass)
        await entity_registry.async_load(self.hass)
        self.read_should_fail = False
        self.read_calls = []

        async def read(client, url, mode):
            self.read_calls.append(mode)
            if self.read_should_fail or parse_qs(urlsplit(url).query).get("token") == ["invalid-token"]:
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
                "text": "Total SRP: 12,345\nGold Reader\nDue date: 10 Dec 2026\nCompletion: 450 / 200 SRP",
                "labels": ["Completed and starred with 250 extra SRP", "3 December - Completed"],
                "books": [],
                "current_book": {
                    "title": "Example Book",
                    "author": "Example Author",
                    "description": "An example summary.",
                    "progress": 35,
                },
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
            patch("custom_components.sparx_parent.connection.async_get_clientsession", return_value=object()),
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
        self.assertEqual(len(self.hass.states.async_all("calendar")), 1)
        return result["result"]

    async def test_setup_and_data_entities(self):
        entry = await self.configure()
        self.assertTrue(entry.runtime_data.last_update_success)
        states = {state.name: state for state in self.hass.states.async_all("sensor")}
        homework = next(state for name, state in states.items() if name.endswith("Homework outstanding"))
        self.assertEqual(homework.state, "0")
        self.assertEqual(homework.attributes["homework"], [])
        self.assertNotIn("all_homework", homework.attributes)
        reader = next(state for name, state in states.items() if name.endswith("Reader progress"))
        self.assertEqual(reader.attributes["assignment"]["reading_points"]["earned"], 450)
        due = next(state for name, state in states.items() if name.endswith("Reader due"))
        self.assertNotIn(due.state, ("unknown", "unavailable"))
        self.assertEqual(due.attributes["due_date"], "2026-12-10")
        self.assertNotIn("initial-token", str(homework.attributes))

    async def test_failed_poll_preserves_data_and_last_sync(self):
        entry = await self.configure()
        previous = deepcopy(entry.runtime_data.data)
        self.read_should_fail = True
        await entry.runtime_data.async_refresh()
        await self.hass.async_block_till_done()
        self.assertFalse(entry.runtime_data.last_update_success)
        self.assertEqual(entry.runtime_data.data, previous)
        states = {state.name: state for state in self.hass.states.async_all("sensor")}
        sync = next(state for name, state in states.items() if name.endswith("Last successful sync"))
        homework = next(state for name, state in states.items() if name.endswith("Homework outstanding"))
        self.assertNotEqual(sync.state, "unavailable")
        self.assertEqual(homework.state, "0")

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

    async def test_options_change_connection_and_link(self):
        entry = await self.configure()
        coordinator = entry.runtime_data
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        self.assertEqual(result["type"], "form")
        result = await self.hass.config_entries.options.async_configure(
            result["flow_id"],
            {"browser_url": "ws://replacement-browser:3000", "portal_url": self.link("replacement-token")},
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertEqual(entry.data["browser_url"], "ws://replacement-browser:3000")
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["replacement-token"])
        self.assertIs(entry.runtime_data, coordinator)
        self.assertIn("replacement-browser", coordinator.client.endpoint)

    async def test_offline_reload_retains_last_sync(self):
        entry = await self.configure()
        previous_sync = entry.runtime_data.data["last_successful_sync"]
        self.read_should_fail = True
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertFalse(entry.runtime_data.last_update_success)
        self.assertEqual(entry.runtime_data.data["last_successful_sync"], previous_sync)

    async def test_blank_link_in_options_keeps_existing_credentials(self):
        entry = await self.configure()
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.hass.config_entries.options.async_configure(
            result["flow_id"], {"browser_url": "http://other-browser:3000", "portal_url": ""}
        )
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["initial-token"])

    async def test_failed_settings_change_preserves_working_configuration(self):
        entry = await self.configure()
        previous = dict(entry.data)
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.hass.config_entries.options.async_configure(
            result["flow_id"],
            {"browser_url": "http://other-browser:3000", "portal_url": self.link("invalid-token")},
        )
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"], {"base": "cannot_connect"})
        self.assertEqual(dict(entry.data), previous)

    async def test_reconfigure_replaces_link(self):
        entry = await self.configure()
        result = await self.hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
        )
        result = await self.hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"browser_url": "http://browser:3000", "portal_url": self.link("replacement-token")},
        )
        self.assertEqual(result["type"], "abort")
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["replacement-token"])

    async def test_stale_clock_marks_homework_unavailable_and_creates_repair(self):
        entry = await self.configure()
        entry.runtime_data.data["last_successful_sync"] = (dt_util.utcnow() - timedelta(hours=25)).isoformat()
        entry.runtime_data._health_tick(dt_util.utcnow())
        await self.hass.async_block_till_done()
        states = {state.name: state for state in self.hass.states.async_all("sensor")}
        homework = next(state for name, state in states.items() if name.endswith("Homework outstanding"))
        sync = next(state for name, state in states.items() if name.endswith("Last successful sync"))
        self.assertEqual(homework.state, "unavailable")
        self.assertNotEqual(sync.state, "unavailable")
        for name, state in states.items():
            if "Token valid" not in name and not name.endswith("Last successful sync"):
                self.assertEqual(state.state, "unavailable")
        for domain in ("binary_sensor", "calendar"):
            self.assertTrue(all(state.state == "unavailable" for state in self.hass.states.async_all(domain)))
        for name, state in states.items():
            if "Token valid" in name:
                self.assertEqual(state.state, "unknown")
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, entry.runtime_data.issue_id)
        self.assertIsNotNone(issue)
        self.assertIn(
            "/config/integrations/integration/sparx_parent",
            issue.translation_placeholders["configuration_url"],
        )
        self.assertEqual(
            len([state for state in self.hass.states.async_all("button") if state.state != "unavailable"]), 1
        )
        await entry.runtime_data.async_refresh()
        self.assertIsNone(ir.async_get(self.hass).async_get_issue(DOMAIN, entry.runtime_data.issue_id))

    async def test_sync_now_button_fetches_data(self):
        entry = await self.configure()
        entry.runtime_data.data["last_successful_sync"] = (dt_util.utcnow() - timedelta(hours=25)).isoformat()
        entry.runtime_data._health_tick(dt_util.utcnow())
        await self.hass.async_block_till_done()
        calls = len(self.read_calls)
        button = self.hass.states.async_all("button")[0]
        await self.hass.services.async_call("button", "press", {"entity_id": button.entity_id}, blocking=True)
        await self.hass.async_block_till_done()
        self.assertGreater(len(self.read_calls), calls)
        self.assertTrue(entry.runtime_data.is_fresh)

    async def test_explicit_original_date_sets_diagnostics(self):
        entry = await self.configure()
        original_date = entry.runtime_data.today - timedelta(days=3)
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.hass.config_entries.options.async_configure(
            result["flow_id"],
            {"browser_url": "http://browser:3000", "token_valid_from": original_date.isoformat()},
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertEqual(entry.runtime_data.valid_from.date(), original_date)
        self.assertGreater(entry.runtime_data.valid_for, 17)
        self.assertLessEqual(entry.runtime_data.valid_for, 18)
        sensor = next(
            state for state in self.hass.states.async_all("sensor") if state.name.endswith("Token valid from")
        )
        self.assertEqual(sensor.state, original_date.isoformat())
        self.assertEqual(sensor.attributes["device_class"], "date")

    async def test_repair_opens_connection_form_and_does_not_clear_issue(self):
        from custom_components.sparx_parent.repairs import SparxConnectionRepairFlow

        entry = await self.configure()
        entry.runtime_data.data["last_successful_sync"] = (dt_util.utcnow() - timedelta(hours=25)).isoformat()
        entry.runtime_data._health_tick(dt_util.utcnow())
        flow = SparxConnectionRepairFlow()
        flow.hass = self.hass
        flow.data = {"entry_id": entry.entry_id}
        result = await flow.async_step_init()
        self.assertEqual(result["type"], "abort")
        self.assertIn("next_flow", result)
        self.assertIsNotNone(ir.async_get(self.hass).async_get_issue(DOMAIN, entry.runtime_data.issue_id))

    async def test_existing_version_one_entry_is_migrated(self):
        entry = await self.configure()
        unique_id = entry.unique_id
        self.hass.config_entries.async_update_entry(entry, version=1, options={"update_interval": 10})
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(entry.version, 2)
        self.assertEqual(entry.options["update_interval"], 10)
        self.assertIsNone(entry.data["token_valid_from"])
        self.assertEqual(entry.unique_id, unique_id)

    async def test_look_ahead_filters_only_total_and_binary_sensors(self):
        entry = await self.configure()
        self.hass.config_entries.async_update_entry(
            entry, options={"update_interval": 30, "look_ahead_days": 0}
        )
        today = entry.runtime_data.today
        records = []
        for product, offset in (("maths", 9), ("reader", 1), ("science", 0)):
            day = today + timedelta(days=offset)
            records.append(
                {
                    "id": product + "-example",
                    "product": product,
                    "status": "outstanding",
                    "progress": 40,
                    "due_date": day.isoformat(),
                    "due_at": day.isoformat() + "T23:59:59+00:00",
                    "details": {"text": "Synthetic task details"},
                }
            )
        entry.runtime_data.async_set_updated_data({**entry.runtime_data.data, "homework": records})
        await self.hass.async_block_till_done()
        states = {state.name: state for state in self.hass.states.async_all("sensor")}
        total = next(state for name, state in states.items() if name.endswith("Homework outstanding"))
        tomorrow = next(state for name, state in states.items() if name.endswith("Homework due tomorrow"))
        reader_due = next(state for name, state in states.items() if name.endswith("Reader due"))
        maths_due = next(state for name, state in states.items() if name.endswith("Maths due"))
        self.assertEqual(total.state, "1")
        self.assertEqual(len(total.attributes["homework"]), 1)
        self.assertNotIn("all_homework", total.attributes)
        self.assertEqual(tomorrow.state, "1")
        self.assertNotIn(reader_due.state, ("unknown", "unavailable"))
        self.assertNotIn(maths_due.state, ("unknown", "unavailable"))
        self.assertEqual(maths_due.attributes["assignment"]["id"], "maths-example")
        binary = {state.name: state for state in self.hass.states.async_all("binary_sensor")}
        reader_flag = next(
            state for name, state in binary.items() if name.endswith("Reader homework outstanding")
        )
        science_flag = next(
            state for name, state in binary.items() if name.endswith("Science homework outstanding")
        )
        self.assertEqual(reader_flag.state, "off")
        self.assertEqual(science_flag.state, "on")
        calendar = self.hass.states.async_all("calendar")[0]
        start = dt_util.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        response = await self.hass.services.async_call(
            "calendar",
            "get_events",
            {
                "entity_id": calendar.entity_id,
                "start_date_time": start.isoformat(),
                "end_date_time": (start + timedelta(days=15)).isoformat(),
            },
            blocking=True,
            return_response=True,
        )
        events = response[calendar.entity_id]["events"]
        self.assertEqual(len(events), 3)
        self.assertTrue(
            all(
                date.fromisoformat(event["end"]) - date.fromisoformat(event["start"]) == timedelta(days=1)
                for event in events
            )
        )
        self.assertEqual(
            {event["summary"] for event in events},
            {"Sparx Maths homework", "Sparx Reader homework", "Sparx Science homework"},
        )

    async def test_all_subject_entities_show_only_their_current_assignment(self):
        entry = await self.configure()
        today = entry.runtime_data.today
        records = [
            {
                "id": product + "-example",
                "product": product,
                "status": "complete" if product != "science" else "outstanding",
                "progress": 100 if product != "science" else 40,
                "due_date": today.isoformat(),
                "due_at": today.isoformat() + "T23:59:59+00:00",
                "details": {
                    "text": "Account details\nCurrent Homework\nDue: Tonight\nPrevious Homework\nOld tasks"
                },
                "tasks": {"text": f"Due: Tonight\nTask 1: {product} exercise"},
            }
            for product in ("maths", "reader", "science")
        ]
        entry.runtime_data.async_set_updated_data({**entry.runtime_data.data, "homework": records})
        await self.hass.async_block_till_done()
        states = self.hass.states.async_all("sensor") + self.hass.states.async_all("binary_sensor")
        for label in ("Maths", "Reader", "Science"):
            for suffix in ("progress", "due", "homework outstanding"):
                with self.subTest(subject=label, entity=suffix):
                    state = next(state for state in states if state.name.endswith(f"{label} {suffix}"))
                    self.assertNotIn(state.state, ("unknown", "unavailable"))
                    self.assertEqual(state.attributes["subject"], label)
                    self.assertEqual(state.attributes["assignment"]["id"], label.lower() + "-example")
                    self.assertNotIn("Account details", str(state.attributes))
                    self.assertNotIn("Old tasks", str(state.attributes))
        for state in states:
            if state.name.endswith(
                (
                    "Homework outstanding",
                    "Homework due today",
                    "Homework due tomorrow",
                    "Homework due this week",
                )
            ):
                self.assertNotIn("all_homework", state.attributes)
                self.assertNotIn("last_successful_sync", state.attributes)
                for assignment in state.attributes["homework"]:
                    self.assertEqual(assignment["subject"], "Science")
                    self.assertEqual(
                        set(assignment), {"subject", "due_date", "due_at", "progress", "assignment"}
                    )

    async def test_overdue_work_leaves_trackers_and_calendar_without_a_network_poll(self):
        entry = await self.configure()
        coordinator = entry.runtime_data
        now = dt_util.utcnow()
        deadline = now + timedelta(minutes=10)
        coordinator.async_set_updated_data(
            {
                **coordinator.data,
                "homework": [
                    {
                        "id": "maths-example",
                        "product": "maths",
                        "status": "outstanding",
                        "progress": 40,
                        "due_date": deadline.date().isoformat(),
                        "due_at": deadline.isoformat(),
                    }
                ],
            }
        )
        await self.hass.async_block_till_done()
        from custom_components.sparx_parent.calendar import SparxHomeworkCalendar

        calendar = SparxHomeworkCalendar(coordinator)
        self.assertEqual(len(calendar.events), 1)
        with patch(
            "custom_components.sparx_parent.coordinator.dt_util.utcnow",
            return_value=deadline + timedelta(seconds=1),
        ):
            coordinator._health_tick(deadline + timedelta(seconds=1))
            await self.hass.async_block_till_done()
            self.assertEqual(calendar.events, [])
            for state in self.hass.states.async_all("sensor"):
                if state.name.endswith(
                    (
                        "Homework outstanding",
                        "Homework due today",
                        "Homework due tomorrow",
                        "Homework due this week",
                    )
                ):
                    self.assertEqual(state.state, "0")
                    self.assertEqual(state.attributes["homework"], [])
            flag = self.hass.states.async_all("binary_sensor")[0]
            self.assertEqual(flag.state, "off")
            self.assertEqual(flag.attributes["assignment"]["status"], "overdue")
            due = next(
                state for state in self.hass.states.async_all("sensor") if state.name.endswith("Maths due")
            )
            self.assertNotIn(due.state, ("unknown", "unavailable"))
            self.assertEqual(due.attributes["due_at"], deadline.isoformat())
        self.assertEqual(coordinator.homework[0]["status"], "outstanding")

    async def test_completed_assignment_with_only_a_due_date(self):
        entry = await self.configure()
        entry.runtime_data.data["homework"][0]["due_at"] = None
        entry.runtime_data.async_update_listeners()
        await self.hass.async_block_till_done()
        due = next(
            state for state in self.hass.states.async_all("sensor") if state.name.endswith("Reader due")
        )
        self.assertEqual(due.state, "2026-12-10")
        self.assertEqual(due.attributes["device_class"], "date")

    async def test_preferences_remain_editable_while_offline_without_faking_a_sync(self):
        entry = await self.configure()
        old_sync = entry.runtime_data.data["last_successful_sync"]
        self.read_should_fail = True
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.hass.config_entries.options.async_configure(
            result["flow_id"],
            {"browser_url": "http://browser:3000", "update_interval": 45, "look_ahead_days": 2},
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertEqual(entry.options["look_ahead_days"], 2)
        self.assertEqual(entry.options["update_interval"], 45)
        self.assertEqual(entry.runtime_data.data["last_successful_sync"], old_sync)

    async def test_achievement_and_reading_entities(self):
        entry = await self.configure()
        records = entry.runtime_data.homework + [
            {"product": "maths", "xp_level": 7, "total_xp": 12345},
            {"product": "science", "xp_level": 2, "total_xp": 2100},
        ]
        entry.runtime_data.async_set_updated_data({**entry.runtime_data.data, "homework": records})
        await self.hass.async_block_till_done()
        sensors = self.hass.states.async_all("sensor")

        def sensor(suffix):
            return next(state for state in sensors if state.name.endswith(suffix))

        for suffix, expected in {
            "Maths - XP Level": "7",
            "Maths - Total XP": "12345",
            "Science - XP Level": "2",
            "Science - Total XP": "2100",
            "Reader - Total SRP": "12345",
            "Reader - Current Book": "Example Book",
            "Reader - Current Book progress": "35",
            "Reader - Star Streak": "1",
            "Reader progress": "225.0",
        }.items():
            with self.subTest(entity=suffix):
                self.assertEqual(sensor(suffix).state, expected)
        self.assertEqual(sensor("Reader - Current Book").attributes["author"], "Example Author")
        self.assertEqual(sensor("Reader - Current Book").attributes["description"], "An example summary.")
        self.assertEqual(sensor("Maths - Total XP").attributes["state_class"], "total_increasing")
        self.assertEqual(sensor("Reader progress").attributes["state_class"], "measurement")
        self.assertNotIn("assignment", sensor("Reader - Total SRP").attributes)
        gold = next(
            state
            for state in self.hass.states.async_all("binary_sensor")
            if state.name.endswith("Reader - Gold Reader")
        )
        self.assertEqual(gold.state, "on")

    async def test_star_history_survives_reload_and_link_replacement(self):
        entry = await self.configure()
        entry.runtime_data.data["reader_star_history"]["2026-10-01"] = {"starred": True, "final": True}
        await entry.runtime_data.store.async_save(entry.runtime_data.data)
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertIn("2026-10-01", entry.runtime_data.data["reader_star_history"])
        await entry.runtime_data.async_import_email(self.link("replacement-token"))
        self.assertIn("2026-10-01", entry.runtime_data.data["reader_star_history"])

    async def test_no_homework_still_collects_reader_achievements(self):
        entry = await self.configure()

        async def read(client, url, mode):
            if mode == "overview":
                return {
                    "child": "Example Student",
                    "records": [
                        {
                            "product": "reader",
                            "progress": None,
                            "summary_text": "No current homework",
                            "subject_url": "https://parent.sparx-learning.com/v1/reader?"
                            + urlsplit(url).query,
                        }
                    ],
                }
            return {"text": "Total SRP: 15,000\nGold Reader\nNo current homework", "labels": []}

        with patch.object(SparxClient, "_read", read):
            await entry.runtime_data.async_refresh()
        await self.hass.async_block_till_done()
        record = entry.runtime_data.homework[0]
        self.assertEqual(record["status"], "no_current_homework")
        self.assertEqual(record["total_srp"], 15000)
        self.assertIsNone(record["due_date"])
        self.assertIsNone(record["due_at"])
        total = next(
            state
            for state in self.hass.states.async_all("sensor")
            if state.name.endswith("Reader - Total SRP")
        )
        self.assertEqual(total.state, "15000")
        book = next(
            state
            for state in self.hass.states.async_all("sensor")
            if state.name.endswith("Reader - Current Book")
        )
        self.assertEqual(book.state, "unknown")


if __name__ == "__main__":
    unittest.main()
