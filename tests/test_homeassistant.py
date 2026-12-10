"""Exercise the integration through HA's real config flow and sensor platform."""

import hashlib
import tempfile
import unittest
from copy import deepcopy
from datetime import date, timedelta
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

from homeassistant import loader
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigEntries, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry, device_registry, entity_registry, frame
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.sparx_parent.api import SparxClient
from custom_components.sparx_parent.connection import token_identity
from custom_components.sparx_parent.const import DOMAIN
from custom_components.sparx_parent.email_ingestion import EmailSearchResult, ParentEmail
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
        self.portal_child = "Example Student"

        async def read(client, url, mode):
            self.read_calls.append(mode)
            if self.read_should_fail or parse_qs(urlsplit(url).query).get("token") == ["invalid-token"]:
                raise SparxError("Synthetic failed read")
            query = urlsplit(url).query
            if mode == "overview":
                return {
                    "child": self.portal_child,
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

    async def configure_options(self, flow_id, supplied):
        email_keys = {
            "email_enabled",
            "email_imap_entry",
            "email_child",
            "email_late_days",
            "token_warning_days",
        }
        grouped = {
            "email": {key: value for key, value in supplied.items() if key in email_keys},
            "web": {key: value for key, value in supplied.items() if key not in email_keys},
        }
        return await self.hass.config_entries.options.async_configure(flow_id, grouped)

    async def snapshot_for(self, entry):
        return await self.hass.services.async_call(
            DOMAIN,
            "get_snapshot",
            {"config_entry_id": entry.entry_id},
            blocking=True,
            return_response=True,
        )

    async def test_snapshot_is_child_scoped_and_matches_status_and_progress(self):
        first = await self.configure()
        self.portal_child = "Another Example"
        flow = await self.hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await self.hass.config_entries.flow.async_configure(
            flow["flow_id"], {"browser_url": "http://browser:3000", "portal_url": self.link("other-token")}
        )
        await self.hass.async_block_till_done()
        second = result["result"]
        first_status = next(
            state
            for state in self.hass.states.async_all("sensor")
            if state.attributes.get("config_entry_id") == first.entry_id
        )
        registry = entity_registry.async_get(self.hass)
        registry.async_update_entity(first_status.entity_id, new_entity_id="sensor.renamed_sparx_status")
        read_count = len(self.read_calls)
        snapshot = await self.snapshot_for(first)
        other = await self.snapshot_for(second)
        self.assertEqual(len(self.read_calls), read_count)
        self.assertEqual(snapshot["child"], "Example Student")
        self.assertEqual(other["child"], "Another Example")
        self.assertNotIn("initial-token", str(snapshot))
        reader = next(s for s in snapshot["subjects"] if s["subject_id"] == "reader")
        self.assertEqual(reader["coverage"]["older_catch_up"], "unknown")
        self.assertEqual(reader["observed_overdue_count"], 0)
        self.assertEqual(reader["assignments"][0]["reported_percent"], 100)
        self.assertEqual(reader["assignments"][0]["display_percent"], 225)
        self.assertEqual(reader["assignments"][0]["status"], "complete")
        self.assertEqual(reader["assignments"][0]["identity_basis"], "due_date")
        self.assertEqual(reader["current_book"]["progress_percent"], 35)
        status = self.hass.states.get("sensor.renamed_sparx_status")
        self.assertEqual(status.attributes["snapshot_revision"], snapshot["snapshot_revision"])

    async def test_failed_and_malformed_refresh_keep_last_good_snapshot(self):
        from custom_components.sparx_parent.diagnostics import async_get_config_entry_diagnostics

        entry = await self.configure()
        coordinator = entry.runtime_data
        initial = await self.snapshot_for(entry)
        with patch.object(coordinator.client, "snapshot", AsyncMock(return_value={"homework": []})):
            await coordinator.async_refresh()
        self.portal_child = "Mismatched Child"
        await coordinator.async_refresh()
        after = await self.snapshot_for(entry)
        self.assertEqual(after, initial)
        self.assertEqual(coordinator.attempt["consecutive_failures"], 2)
        self.assertEqual(coordinator.attempt["outcome"], "failed")
        diagnostic = await async_get_config_entry_diagnostics(self.hass, entry)
        for value in ("initial-token", "Example Student", "Example Book", "browser:3000"):
            self.assertNotIn(value, str(diagnostic))
        self.assertEqual(diagnostic["last_full_success"], initial["observed_at"])
        self.portal_child = "Example Student"
        await coordinator.async_refresh()
        updated = await self.snapshot_for(entry)
        self.assertEqual(updated["data_status"], "fresh")
        self.assertNotEqual(updated["snapshot_revision"], initial["snapshot_revision"])
        self.assertEqual(coordinator.attempt["consecutive_failures"], 0)

    async def test_legacy_cache_uses_the_original_observation_after_failed_startup_refresh(self):
        entry = await self.configure()
        coordinator = entry.runtime_data
        old = deepcopy(coordinator.data)
        old.pop("cache_version")
        row = old["homework"][0]
        row.update(progress=99.7, status="outstanding")
        row["details"]["text"] = "Total SRP: 12,345\nDue date: 10 Dec 2026\nCompletion: 299 / 300 SRP"
        await coordinator.store.async_save(old)
        self.read_should_fail = True
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        snapshot = await self.snapshot_for(entry)
        reader = next(s for s in snapshot["subjects"] if s["subject_id"] == "reader")
        assignment = reader["assignments"][0]
        self.assertEqual(snapshot["observed_at"], old["last_successful_sync"])
        self.assertEqual(assignment["status"], "complete")
        self.assertEqual(assignment["display_percent"], 100)
        self.assertEqual(entry.runtime_data.attempt["outcome"], "failed")

    async def test_srp_sensor_accepts_a_downward_correction(self):
        entry = await self.configure()
        coordinator = entry.runtime_data
        sensor = next(s for s in self.hass.states.async_all("sensor") if s.name.endswith("Total SRP"))
        self.assertEqual(sensor.state, "12345")
        coordinator.homework[0]["total_srp"] = 9000
        coordinator.async_update_listeners()
        corrected = self.hass.states.get(sensor.entity_id)
        self.assertEqual(corrected.state, "9000")
        self.assertEqual(corrected.attributes["state_class"], "total")
        self.assertNotIn("last_reset", corrected.attributes)
        reader = next(s for s in (await self.snapshot_for(entry))["subjects"] if s["subject_id"] == "reader")
        self.assertEqual(reader["recognition"]["total_srp"], 9000)

    async def test_snapshot_marks_observed_overdue_and_preserves_stale_timestamp(self):
        entry = await self.configure()
        coordinator = entry.runtime_data
        row = coordinator.homework[0]
        row.update(status="outstanding", completion="incomplete", due_date="2020-01-01", due_at=None)
        coordinator.data["last_successful_sync"] = (dt_util.utcnow() - timedelta(hours=25)).isoformat()
        coordinator._health_tick(dt_util.utcnow())
        snapshot = await self.snapshot_for(entry)
        reader = next(s for s in snapshot["subjects"] if s["subject_id"] == "reader")
        self.assertEqual(snapshot["data_status"], "stale")
        self.assertEqual(snapshot["observed_at"], coordinator.data["last_successful_sync"])
        self.assertEqual(reader["observed_overdue_count"], 1)
        self.assertEqual(reader["assignments"][0]["status"], "overdue")
        self.assertEqual(reader["coverage"]["older_catch_up"], "unknown")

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
        result = await self.configure_options(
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
        result = await self.configure_options(
            result["flow_id"], {"browser_url": "http://other-browser:3000", "portal_url": ""}
        )
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["initial-token"])

    async def test_failed_settings_change_preserves_working_configuration(self):
        entry = await self.configure()
        previous = dict(entry.data)
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.configure_options(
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
            {
                "email": {},
                "web": {"browser_url": "http://browser:3000", "portal_url": self.link("replacement-token")},
            },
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
            if "Token valid" not in name and not name.endswith(
                (
                    "Last successful sync",
                    "Email ingestion",
                    "Last email imported",
                    "Latest Sparx email",
                    "Sparx email age",
                    "Homework data status",
                )
            ):
                self.assertEqual(state.state, "unavailable")
        self.assertTrue(
            any(
                name.endswith("Email ingestion") and state.state == "disabled"
                for name, state in states.items()
            )
        )
        self.assertTrue(
            any(
                name.endswith("Last email imported") and state.state == "unknown"
                for name, state in states.items()
            )
        )
        for domain in ("binary_sensor", "calendar"):
            self.assertTrue(
                all(
                    state.state == "unavailable"
                    for state in self.hass.states.async_all(domain)
                    if not state.name.endswith("Attention required")
                )
            )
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

    async def test_original_email_date_sets_diagnostics(self):
        entry = await self.configure()
        original_date = dt_util.utcnow().replace(microsecond=0) - timedelta(days=3)
        message = self.parent_email(sent=original_date)
        await entry.runtime_data.async_import_email(message.message)
        await self.hass.async_block_till_done()
        self.assertEqual(entry.runtime_data.valid_from, original_date)
        self.assertAlmostEqual(entry.runtime_data.valid_for, 18, places=1)
        sensor = next(
            state for state in self.hass.states.async_all("sensor") if state.name.endswith("Token valid from")
        )
        self.assertEqual(sensor.state, original_date.date().isoformat())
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

    async def test_auth_repair_opens_source_reauth_and_handles_aborted_flow(self):
        from custom_components.sparx_parent.repairs import SparxConnectionRepairFlow

        entry = await self.configure()
        original_get = self.hass.config_entries.async_get_entry
        original_known = self.hass.config_entries.async_get_known_entry
        source = SimpleNamespace(domain="imap", entry_id="example-imap", data={"server": "example.com"})
        for reauth_result in ({"flow_id": "example-reauth", "type": "form"}, {"type": "abort"}):
            with self.subTest(reauth_result=reauth_result):
                flow = SparxConnectionRepairFlow()
                flow.hass = self.hass
                flow.data = {"entry_id": entry.entry_id, "imap_entry_id": source.entry_id, "reauth": True}
                with (
                    patch.object(
                        self.hass.config_entries,
                        "async_get_entry",
                        side_effect=lambda identity: (
                            source if identity == source.entry_id else original_get(identity)
                        ),
                    ),
                    patch.object(
                        self.hass.config_entries.flow, "async_init", AsyncMock(return_value=reauth_result)
                    ) as start,
                    patch.object(
                        self.hass.config_entries.flow,
                        "async_get",
                        return_value={"context": {"entry_id": source.entry_id}},
                    ),
                    patch.object(
                        self.hass.config_entries,
                        "async_get_known_entry",
                        side_effect=lambda identity: (
                            source if identity == source.entry_id else original_known(identity)
                        ),
                    ),
                    patch.object(
                        self.hass.config_entries.options,
                        "async_init",
                        wraps=self.hass.config_entries.options.async_init,
                    ) as options,
                ):
                    result = await flow.async_step_init()
                start.assert_awaited_once_with(
                    "imap", context={"source": "reauth", "entry_id": source.entry_id}, data=source.data
                )
                self.assertEqual(result["type"], "abort")
                self.assertIn("next_flow", result)
                if "flow_id" in reauth_result:
                    options.assert_not_awaited()
                else:
                    options.assert_awaited_once_with(entry.entry_id)

    async def test_existing_version_one_entry_is_migrated(self):
        entry = await self.configure()
        unique_id = entry.unique_id
        self.hass.config_entries.async_update_entry(entry, version=1, options={"update_interval": 10})
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(entry.version, 3)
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
        result = await self.configure_options(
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
        self.assertEqual(sensor("Reader - Current Book").attributes["progress_percent"], 35)
        self.assertEqual(sensor("Reader - Current Book").attributes["description"], "An example summary.")
        self.assertEqual(sensor("Maths - Total XP").attributes["state_class"], "total")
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

    def parent_email(self, token="email-token", sent=None):
        sent = sent or dt_util.utcnow().replace(microsecond=0) - timedelta(hours=1)
        message = EmailMessage()
        message["From"] = "Example School <parentupdates@sparx.co.uk>"
        message["Subject"] = "A weekly update on Example Student's Sparx homework"
        message["Date"] = sent
        message["Message-ID"] = f"<{token}@example.test>"
        message.set_content("A weekly homework summary:\n" + self.link(token), cte="quoted-printable")
        return ParentEmail(hashlib.sha256(message.as_bytes()).hexdigest(), sent, message.as_string())

    def email_result(self, candidates):
        newest = max(candidates, key=lambda candidate: candidate.sent_at) if candidates else None
        return EmailSearchResult(newest.sent_at, newest) if newest else EmailSearchResult()

    async def enable_email(self, entry, candidates):
        self.imap_source = SimpleNamespace(
            domain="imap",
            state=ConfigEntryState.LOADED,
            entry_id="example-imap-source",
            title="Gmail",
            data={"folder": "INBOX"},
        )
        get_entry = self.hass.config_entries.async_get_entry
        lookup = patch.object(
            self.hass.config_entries,
            "async_get_entry",
            side_effect=lambda entry_id: (
                self.imap_source if entry_id == self.imap_source.entry_id else get_entry(entry_id)
            ),
        )
        lookup.start()
        self.addCleanup(lookup.stop)
        reader = AsyncMock(return_value=self.email_result(candidates))
        transport = patch("custom_components.sparx_parent.email_ingestion.async_read_candidates", new=reader)
        transport.start()
        self.addCleanup(transport.stop)
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.configure_options(
            result["flow_id"],
            {
                "browser_url": "http://browser:3000",
                "email_enabled": True,
                "email_imap_entry": self.imap_source.entry_id,
                "email_child": "Example Student",
            },
        )
        self.assertEqual(result["type"], "create_entry", result)
        await self.hass.async_block_till_done(wait_background_tasks=True)
        return reader

    async def test_email_import_sets_original_date_and_updates_diagnostics(self):
        entry = await self.configure()
        candidate = self.parent_email()
        await self.enable_email(entry, [candidate])
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["email-token"])
        self.assertEqual(entry.runtime_data.valid_from, candidate.sent_at)
        self.assertEqual(entry.runtime_data.email.status, "imported")
        self.assertEqual(entry.runtime_data.email.state["last_email_fingerprint"], candidate.fingerprint)
        self.assertNotIn("processed", entry.runtime_data.email.state)
        states = self.hass.states.async_all("sensor")
        status = next(state for state in states if state.name.endswith("Email ingestion"))
        imported = next(state for state in states if state.name.endswith("Last email imported"))
        self.assertEqual(status.state, "imported")
        self.assertNotIn(imported.state, ("unknown", "unavailable"))
        self.assertNotIn("email-token", str(status.attributes))
        self.assertNotIn("email-token", str(entry.runtime_data.email.state))

    async def test_duplicate_and_older_emails_do_not_replace_the_link(self):
        entry = await self.configure()
        newer = self.parent_email()
        reader = await self.enable_email(entry, [newer])
        last_sync = entry.runtime_data.last_sync
        imported = entry.runtime_data.email.state["last_imported"]
        calls = len(self.read_calls)
        reader.return_value = self.email_result(
            [newer, self.parent_email("older-token", newer.sent_at - timedelta(days=1))]
        )
        await entry.runtime_data.email.async_check()
        self.assertEqual(entry.runtime_data.email.state["last_imported"], imported)
        self.assertEqual(entry.runtime_data.last_sync, last_sync)
        self.assertEqual(len(self.read_calls), calls)
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["email-token"])

    async def test_failed_email_link_retries_without_replacing_working_credentials(self):
        entry = await self.configure()
        original = dict(entry.data)
        reader = await self.enable_email(entry, [self.parent_email("invalid-token")])
        self.assertEqual(entry.runtime_data.email.status, "retrying")
        self.assertEqual(dict(entry.data), original)
        self.assertIsNone(entry.runtime_data.email.state.get("last_email_fingerprint"))
        self.assertNotIn("invalid-token", str(entry.runtime_data.email.state))
        reader.return_value = self.email_result([self.parent_email("valid-retry-token")])
        with patch(
            "custom_components.sparx_parent.email_ingestion.dt_util.utcnow",
            return_value=dt_util.utcnow() + timedelta(hours=3, minutes=1),
        ):
            entry.runtime_data.email.async_schedule()
            await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(entry.runtime_data.email.status, "imported")
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["valid-retry-token"])

    async def test_email_for_different_portal_child_is_rejected(self):
        entry = await self.configure()
        original = dict(entry.data)
        self.portal_child = "Other Student"
        await self.enable_email(entry, [self.parent_email()])
        self.assertEqual(dict(entry.data), original)
        self.assertEqual(entry.runtime_data.email.status, "rejected")

    async def test_email_network_failure_and_source_outage_preserve_working_link(self):
        entry = await self.configure()
        reader = await self.enable_email(entry, [])
        original = dict(entry.data)
        reader.side_effect = HomeAssistantError("Synthetic mail server error")
        await entry.runtime_data.email.async_check()
        self.assertEqual(entry.runtime_data.email.status, "retrying")
        self.assertEqual(dict(entry.data), original)
        self.imap_source.state = ConfigEntryState.NOT_LOADED
        await entry.runtime_data.email.async_check()
        self.assertEqual(entry.runtime_data.email.status, "source_unavailable")

    async def test_email_progress_survives_restart(self):
        entry = await self.configure()
        candidate = self.parent_email()
        reader = await self.enable_email(entry, [candidate])
        imported = entry.runtime_data.email.state["last_imported"]
        reader.reset_mock()
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(candidate.fingerprint, entry.runtime_data.email.state["last_email_fingerprint"])
        self.assertEqual(entry.runtime_data.email.state["last_imported"], imported)
        reader.assert_not_awaited()

    async def test_email_settings_require_an_existing_imap_source(self):
        entry = await self.configure()
        previous = dict(entry.options)
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.configure_options(
            result["flow_id"],
            {
                "browser_url": "http://browser:3000",
                "email_enabled": True,
            },
        )
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"], {"base": "invalid_email"})
        self.assertEqual(dict(entry.options), previous)

    async def test_email_events_trigger_a_check_only_for_the_selected_child_and_source(self):
        entry = await self.configure()
        reader = await self.enable_email(entry, [])
        reader.reset_mock()
        for source, sender, name in (
            ("other-source", "parentupdates@sparx.co.uk", "Example Student"),
            ("example-imap-source", "other@example.test", "Example Student"),
            ("example-imap-source", "parentupdates@sparx.co.uk", "Other Student"),
        ):
            self.hass.bus.async_fire(
                "imap_content",
                {
                    "entry_id": source,
                    "sender": sender,
                    "subject": f"A weekly update on {name}'s Sparx homework",
                },
            )
        await self.hass.async_block_till_done(wait_background_tasks=True)
        reader.assert_not_awaited()
        self.hass.bus.async_fire(
            "imap_content",
            {
                "entry_id": "example-imap-source",
                "sender": "parentupdates@sparx.co.uk",
                "subject": "A weekly update on Example Student's Sparx homework",
            },
        )
        await self.hass.async_block_till_done(wait_background_tasks=True)
        reader.assert_awaited_once()

    async def test_disabling_email_stops_event_and_periodic_checks(self):
        entry = await self.configure()
        reader = await self.enable_email(entry, [])
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.configure_options(
            result["flow_id"],
            {
                "browser_url": "http://browser:3000",
                "email_enabled": False,
            },
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done(wait_background_tasks=True)
        reader.reset_mock()
        entry.runtime_data.email.async_schedule()
        self.hass.bus.async_fire(
            "imap_content",
            {
                "entry_id": "example-imap-source",
                "sender": "parentupdates@sparx.co.uk",
                "subject": "A weekly update on Example Student's Sparx homework",
            },
        )
        await self.hass.async_block_till_done(wait_background_tasks=True)
        reader.assert_not_awaited()
        self.assertEqual(entry.runtime_data.email.status, "disabled")

    async def test_email_check_frequency_changes_with_token_health(self):
        entry = await self.configure()
        await self.enable_email(entry, [])
        now = dt_util.utcnow()
        coordinator = entry.runtime_data
        engine = coordinator.email
        self.hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                "token_valid_from": (now - timedelta(days=2)).isoformat(),
                "email_token_hash": token_identity(entry.data["portal_url"]),
            },
        )
        self.assertEqual(engine.check_interval, timedelta(hours=24))
        engine.state["last_checked"] = (now - timedelta(hours=23)).isoformat()
        self.assertFalse(engine.check_due)
        engine.state["last_checked"] = (now - timedelta(hours=24, seconds=1)).isoformat()
        self.assertTrue(engine.check_due)
        self.hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                "token_valid_from": (now - timedelta(days=20, hours=1)).isoformat(),
                "email_token_hash": token_identity(entry.data["portal_url"]),
            },
        )
        self.assertEqual(engine.check_interval, timedelta(hours=3))
        engine.state["last_checked"] = (now - timedelta(hours=2)).isoformat()
        self.assertFalse(engine.check_due)
        engine.state["last_checked"] = (now - timedelta(hours=3, seconds=1)).isoformat()
        self.assertTrue(engine.check_due)
        self.hass.config_entries.async_update_entry(entry, data={**entry.data, "token_valid_from": None})
        self.assertEqual(engine.check_interval, timedelta(hours=3))
        self.hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                "token_valid_from": (now - timedelta(days=2)).isoformat(),
                "email_token_hash": token_identity(entry.data["portal_url"]),
            },
        )
        coordinator.last_update_success = False
        self.assertEqual(engine.check_interval, timedelta(hours=3))

    async def test_resent_email_with_same_token_does_not_extend_validity(self):
        entry = await self.configure()
        original = self.parent_email()
        reader = await self.enable_email(entry, [original])
        calls = len(self.read_calls)
        sent = original.sent_at + timedelta(minutes=30)
        resent = self.parent_email(sent=sent)
        reader.return_value = self.email_result([resent])
        await entry.runtime_data.email.async_check()
        self.assertEqual(entry.runtime_data.valid_from, original.sent_at)
        self.assertEqual(len(self.read_calls), calls)
        self.assertEqual(entry.runtime_data.email.state["last_email_fingerprint"], resent.fingerprint)
        self.assertEqual(entry.runtime_data.email.state["last_email_date"], original.sent_at.isoformat())
        self.assertNotIn("processed", entry.runtime_data.email.state)

    async def test_unbound_legacy_checkpoint_is_reset_to_reread_original_email(self):
        entry = await self.configure()
        engine = entry.runtime_data.email
        await engine.store.async_save(
            {
                "processed": ["older-fingerprint", "latest-fingerprint"],
                "last_email_date": dt_util.utcnow().isoformat(),
            }
        )
        await engine.async_initialize()
        self.assertNotIn("last_email_fingerprint", engine.state)
        self.assertNotIn("processed", engine.state)

    async def test_configuration_groups_email_before_web_without_a_manual_date(self):
        entry = await self.configure()
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        schema = result["data_schema"].schema
        self.assertEqual([key.schema for key in schema], ["email", "web"])
        sections = {key.schema: value for key, value in schema.items()}
        email_keys = {key.schema for key in sections["email"].schema.schema}
        web_keys = {key.schema for key in sections["web"].schema.schema}
        self.assertEqual(
            email_keys,
            {"email_enabled", "email_imap_entry", "email_child", "email_late_days", "token_warning_days"},
        )
        self.assertNotIn("token_valid_from", web_keys)
        self.assertFalse(sections["email"].options["collapsed"])
        self.assertFalse(sections["web"].options["collapsed"])
        self.assertEqual(self.hass.states.async_all("select"), [])

    async def test_legacy_manual_date_and_selector_are_cleared_then_email_date_is_learned(self):
        entry = await self.configure()
        now = dt_util.utcnow().replace(microsecond=0)
        self.hass.config_entries.async_update_entry(
            entry, version=2, data={**entry.data, "token_valid_from": now.isoformat()}
        )
        registry = entity_registry.async_get(self.hass)
        old = registry.async_get_or_create(
            "select", DOMAIN, f"{entry.entry_id}_email_imap_entry", config_entry=entry
        )
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(entry.version, 3)
        self.assertIsNone(entry.data["token_valid_from"])
        self.assertIsNone(entry.runtime_data.valid_from)
        self.assertIsNone(registry.async_get(old.entity_id))
        original = self.parent_email(sent=now - timedelta(days=1))
        await self.enable_email(entry, [original])
        self.assertEqual(entry.runtime_data.valid_from, original.sent_at)
        self.assertEqual(entry.runtime_data.email.status, "imported")

    async def test_email_settings_trigger_checks_but_web_preferences_do_not(self):
        entry = await self.configure()
        reader = await self.enable_email(entry, [])
        reader.reset_mock()
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.configure_options(
            result["flow_id"],
            {"browser_url": "http://browser:3000", "update_interval": 45, "look_ahead_days": 3},
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done(wait_background_tasks=True)
        reader.assert_not_awaited()
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        result = await self.configure_options(
            result["flow_id"], {"browser_url": "http://browser:3000", "email_child": "Other Student"}
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done(wait_background_tasks=True)
        reader.assert_awaited_once()

    async def test_changing_imap_connection_triggers_an_immediate_check(self):
        entry = await self.configure()
        reader = await self.enable_email(entry, [])
        reader.reset_mock()
        get_entry = self.hass.config_entries.async_get_entry
        second = SimpleNamespace(domain="imap", state=ConfigEntryState.LOADED, entry_id="second-source")
        with patch.object(
            self.hass.config_entries,
            "async_get_entry",
            side_effect=lambda entry_id: second if entry_id == second.entry_id else get_entry(entry_id),
        ):
            result = await self.hass.config_entries.options.async_init(entry.entry_id)
            result = await self.configure_options(
                result["flow_id"], {"browser_url": "http://browser:3000", "email_imap_entry": second.entry_id}
            )
            self.assertEqual(result["type"], "create_entry")
            await self.hass.async_block_till_done(wait_background_tasks=True)
            reader.assert_awaited_once()
            self.assertEqual(reader.await_args.args[1], second.entry_id)

    async def test_check_emails_button_can_import_with_automatic_ingestion_disabled(self):
        entry = await self.configure()
        reader = await self.enable_email(entry, [])
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        await self.configure_options(
            result["flow_id"], {"browser_url": "http://browser:3000", "email_enabled": False}
        )
        await self.hass.async_block_till_done(wait_background_tasks=True)
        reader.reset_mock()
        reader.return_value = self.email_result([self.parent_email()])
        button = next(
            state for state in self.hass.states.async_all("button") if state.name.endswith("Check emails now")
        )
        self.assertNotEqual(button.state, "unavailable")
        await self.hass.services.async_call("button", "press", {"entity_id": button.entity_id}, blocking=True)
        await self.hass.async_block_till_done(wait_background_tasks=True)
        reader.assert_awaited_once()
        self.assertFalse(entry.options["email_enabled"])
        self.assertEqual(entry.runtime_data.email.status, "imported")
        self.assertTrue(entry.runtime_data.email.state["last_check_manual"])
        self.assertEqual(parse_qs(urlsplit(entry.data["portal_url"]).query)["token"], ["email-token"])

    async def test_email_status_shows_checking_then_no_matching_email(self):
        import asyncio

        entry = await self.configure()
        reader = await self.enable_email(entry, [])
        self.assertEqual(entry.runtime_data.email.status, "no_matching_email")
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed_read(*args):
            started.set()
            await release.wait()
            return EmailSearchResult()

        reader.side_effect = delayed_read
        task = asyncio.create_task(entry.runtime_data.email.async_check(manual=True))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            status = next(
                state
                for state in self.hass.states.async_all("sensor")
                if state.name.endswith("Email ingestion")
            )
            self.assertEqual(status.state, "checking")
            self.assertIsNotNone(status.attributes["last_checked"])
        finally:
            release.set()
            await task
        self.assertEqual(entry.runtime_data.email.status, "no_matching_email")

    async def test_advisory_is_not_repeated_and_clears_on_success(self):
        from homeassistant.components import persistent_notification
        from homeassistant.components.persistent_notification.helpers import (
            _async_get_or_create_notifications,
        )

        entry = await self.configure()
        with patch(
            "custom_components.sparx_parent.health.persistent_notification.async_create",
            wraps=persistent_notification.async_create,
        ) as create:
            reader = await self.enable_email(entry, [])
            self.assertEqual(create.call_count, 1)
            entry.runtime_data._check_health()
            entry.runtime_data._health_tick(dt_util.utcnow())
            self.assertEqual(create.call_count, 1)
            notification_id = f"sparx_parent_health_{entry.entry_id}"
            self.assertIn(notification_id, _async_get_or_create_notifications(self.hass))
            reader.return_value = self.email_result([self.parent_email()])
            await entry.runtime_data.email.async_check()
            self.assertNotIn(notification_id, _async_get_or_create_notifications(self.hass))
            attention = next(
                state
                for state in self.hass.states.async_all("binary_sensor")
                if state.name.endswith("Attention required")
            )
            self.assertEqual(attention.state, "off")

    async def test_email_date_persists_beyond_search_window(self):
        entry = await self.configure()
        original = self.parent_email()
        reader = await self.enable_email(entry, [original])
        reader.return_value = EmailSearchResult()
        later = dt_util.utcnow() + timedelta(days=22)
        with patch("custom_components.sparx_parent.email_ingestion.dt_util.utcnow", return_value=later):
            await entry.runtime_data.email.async_check()
            self.assertEqual(entry.runtime_data.email.latest_email, original.sent_at)
            self.assertGreater(entry.runtime_data.email.email_age, 21)
            self.assertIn("token_expired", entry.runtime_data.health.report().reasons)

    async def test_repeated_validation_failures_preserve_failure_start_time(self):
        entry = await self.configure()
        await self.enable_email(entry, [self.parent_email("invalid-token")])
        since = entry.runtime_data.email.state["failure_since"]
        later = dt_util.utcnow() + timedelta(hours=25)
        with patch("custom_components.sparx_parent.email_ingestion.dt_util.utcnow", return_value=later):
            await entry.runtime_data.email.async_check()
            self.assertEqual(entry.runtime_data.email.state["failure_since"], since)
            self.assertIn("link_validation", entry.runtime_data.health.report().reasons)
            self.assertIsNotNone(ir.async_get(self.hass).async_get_issue(DOMAIN, entry.runtime_data.issue_id))

    async def test_new_unusable_email_updates_delivery_age_but_not_token_age(self):
        entry = await self.configure()
        old = self.parent_email(sent=dt_util.utcnow().replace(microsecond=0) - timedelta(days=16))
        reader = await self.enable_email(entry, [old])
        newer = self.parent_email("invalid-token")
        reader.return_value = self.email_result([newer])
        await entry.runtime_data.email.async_check()
        self.assertEqual(entry.runtime_data.email.latest_email, newer.sent_at)
        self.assertEqual(entry.runtime_data.valid_from, old.sent_at)
        self.assertIn("token_warning", entry.runtime_data.health.report().reasons)
        self.assertEqual(entry.runtime_data.email.state["failure_code"], "link_validation")


if __name__ == "__main__":
    unittest.main()
