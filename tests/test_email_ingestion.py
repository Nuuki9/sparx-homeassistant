"""Read-only IMAP filtering, exact child routing and original email provenance."""

import hashlib
import unittest
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

import homeassistant  # noqa: F401
from homeassistant.exceptions import HomeAssistantError

from custom_components.sparx_parent.email_ingestion import (
    async_read_candidates,
    same_name,
    search_filter,
    subject_child,
)
from custom_components.sparx_parent.parsing import portal_url_from_message

SENDER = "parentupdates@sparx.co.uk"
LINK = "https://parent.sparx-learning.com/v1?school=example-school&token=example-token"


def email(child="Example Student", sender=SENDER, sent=None, link=LINK):
    message = EmailMessage()
    message["From"] = f"Example School <{sender}>"
    message["Subject"] = f"A weekly update on {child}'s Sparx homework"
    message["Date"] = sent or datetime(2026, 12, 8, 8, tzinfo=UTC)
    message["Message-ID"] = f"<{child.replace(' ', '-')}-{str(sent)}@example.test>"
    message.set_content("A weekly homework summary.\n" + link, cte="quoted-printable")
    return message


class EmailFilterTests(unittest.TestCase):
    def test_exact_sender_and_variable_child(self):
        for child in ("Example Student", "Anne-Marie", "D'Arcy"):
            with self.subTest(child=child):
                self.assertEqual(
                    subject_child(f"Any school <{SENDER}>", f"A weekly update on {child}'s Sparx homework"),
                    child,
                )
        self.assertIsNone(
            subject_child(
                "parentupdates@sparx.co.uk.example.test", "A weekly update on Example's Sparx homework"
            )
        )
        self.assertIsNone(subject_child(SENDER, "A weekly update on Example's different homework"))
        self.assertIsNone(subject_child(SENDER, "Re: A weekly update on Example's Sparx homework"))
        self.assertIsNone(subject_child(SENDER, None))

    def test_apostrophes_and_whitespace(self):
        self.assertEqual(subject_child(SENDER, "A weekly update on James’ Sparx homework"), "James")
        self.assertEqual(subject_child(SENDER, "A weekly update on Example’s Sparx homework"), "Example")
        self.assertTrue(same_name(" Example  Student ", "example student"))
        self.assertFalse(same_name("Example", "Example Student"))

    def test_search_includes_read_mail_and_escapes_quoted_names(self):
        query = search_filter('A "Quoted" Name', datetime(2026, 12, 9, tzinfo=UTC))
        self.assertNotIn("UNSEEN", query)
        self.assertIn("UNDELETED", query)
        self.assertIn('FROM "parentupdates@sparx.co.uk"', query)
        self.assertIn('SUBJECT "A \\"Quoted\\" Name"', query)
        self.assertIn("SINCE 18-Nov-2026", query)
        with self.assertRaises(ValueError):
            search_filter("Name\r\nInjected", datetime(2026, 12, 9, tzinfo=UTC))


class EmailTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = datetime(2026, 12, 9, 12, tzinfo=UTC)
        self.messages = {}
        self.client = SimpleNamespace(
            uid_search=AsyncMock(),
            uid=AsyncMock(side_effect=self.fetch),
            logout=AsyncMock(),
            close=AsyncMock(),
            store=AsyncMock(),
            expunge=AsyncMock(),
            protocol=SimpleNamespace(transport=Mock()),
        )
        self.source = SimpleNamespace(data={"charset": "utf-8", "search": "UNSEEN", "folder": "INBOX"})
        self.hass = SimpleNamespace(config_entries=SimpleNamespace(async_get_entry=lambda _: self.source))
        self.clock = patch(
            "custom_components.sparx_parent.email_ingestion.dt_util.utcnow", return_value=self.now
        )
        self.clock.start()
        self.connection = patch(
            "homeassistant.components.imap.coordinator.connect_to_server",
            new=AsyncMock(return_value=self.client),
        )
        self.connection.start()

    async def read_candidates(self, *args):
        result = await async_read_candidates(*args)
        return [result.candidate] if result.candidate else []

    async def asyncTearDown(self):
        self.clock.stop()
        self.connection.stop()

    def set_messages(self, messages):
        self.messages = messages
        self.client.uid_search.return_value = SimpleNamespace(
            result="OK", lines=[" ".join(messages).encode()]
        )

    async def fetch(self, command, uid, fields):
        message = self.messages[uid]
        raw = message.as_bytes()
        if "HEADER.FIELDS" in fields:
            raw = raw.split(b"\n\n")[0] + b"\n\n"
        return SimpleNamespace(result="OK", lines=[b"message data", raw])

    async def test_filters_headers_before_reading_body_and_preserves_mailbox(self):
        self.set_messages(
            {"101": email(), "102": email(child="Other Student"), "103": email(sender="other@example.test")}
        )
        candidates = await self.read_candidates(self.hass, "source", "Example Student", set())
        self.assertEqual(len(candidates), 1)
        self.assertEqual(
            parse_qs(urlsplit(portal_url_from_message(candidates[0].message)).query)["token"],
            ["example-token"],
        )
        self.assertEqual(candidates[0].sent_at, datetime(2026, 12, 8, 8, tzinfo=UTC))
        body_calls = [
            call.args[1] for call in self.client.uid.await_args_list if call.args[2] == "BODY.PEEK[]"
        ]
        self.assertEqual(body_calls, ["101"])
        self.assertEqual(self.source.data["search"], "UNSEEN")
        self.client.logout.assert_awaited_once()
        self.client.close.assert_not_called()
        self.client.store.assert_not_called()
        self.client.expunge.assert_not_called()
        self.client.protocol.transport.close.assert_called_once()

    async def test_duplicates_do_not_fetch_the_body_again(self):
        message = email()
        self.set_messages({"101": message})
        raw_headers = message.as_bytes().split(b"\n\n")[0] + b"\n\n"
        seen = {hashlib.sha256(raw_headers).hexdigest()}
        self.assertEqual(await self.read_candidates(self.hass, "source", "Example Student", seen), [])
        self.assertEqual(self.client.uid.await_count, 1)

    async def test_seen_email_still_reports_its_original_date_for_health_checks(self):
        message = email()
        self.set_messages({"101": message})
        headers = message.as_bytes().split(b"\n\n")[0] + b"\n\n"
        result = await async_read_candidates(
            self.hass, "source", "Example Student", {hashlib.sha256(headers).hexdigest()}
        )
        self.assertIsNone(result.candidate)
        self.assertEqual(result.latest_date, datetime(2026, 12, 8, 8, tzinfo=UTC))

    async def test_only_newest_original_date_is_fetched_regardless_of_arrival_order(self):
        self.set_messages(
            {"101": email(sent=self.now - timedelta(days=1)), "103": email(sent=self.now - timedelta(days=5))}
        )
        candidates = await self.read_candidates(self.hass, "source", "Example Student", set())
        self.assertEqual(
            [candidate.sent_at for candidate in candidates],
            [self.now - timedelta(days=1)],
        )
        self.assertEqual(
            [call.args[1] for call in self.client.uid.await_args_list if call.args[2] == "BODY.PEEK[]"],
            ["101"],
        )

    async def test_old_future_and_unknown_dates_are_not_imported(self):
        unknown = email()
        del unknown["Date"]
        self.set_messages(
            {
                "101": email(sent=self.now - timedelta(days=22)),
                "102": email(sent=self.now + timedelta(days=1)),
                "103": unknown,
            }
        )
        self.assertEqual(await self.read_candidates(self.hass, "source", "Example Student", set()), [])
        self.assertFalse(any(call.args[2] == "BODY.PEEK[]" for call in self.client.uid.await_args_list))

    async def test_search_failure_still_logs_out_without_closing_the_mailbox(self):
        self.client.uid_search.return_value = SimpleNamespace(result="NO", lines=[b"Search failed"])
        with self.assertRaises(HomeAssistantError):
            await self.read_candidates(self.hass, "source", "Example Student", set())
        self.client.logout.assert_awaited_once()
        self.client.close.assert_not_called()
        self.client.protocol.transport.close.assert_called_once()

    async def test_newest_email_is_selected_independently_for_each_child(self):
        self.set_messages(
            {
                "101": email(),
                "102": email(
                    child="Other Student",
                    sent=self.now - timedelta(hours=1),
                    link=LINK.replace("example-token", "other-token"),
                ),
            }
        )
        first = await self.read_candidates(self.hass, "source", "Example Student", set())
        second = await self.read_candidates(self.hass, "source", "Other Student", {first[0].fingerprint})
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertNotEqual(first[0].fingerprint, second[0].fingerprint)
        self.assertEqual(
            parse_qs(urlsplit(portal_url_from_message(second[0].message)).query)["token"], ["other-token"]
        )

    async def test_exact_twenty_one_day_expiry_is_excluded(self):
        self.set_messages(
            {
                "101": email(sent=self.now - timedelta(days=21)),
                "102": email(sent=self.now - timedelta(days=21) + timedelta(seconds=1)),
            }
        )
        candidates = await self.read_candidates(self.hass, "source", "Example Student", set())
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].sent_at, self.now - timedelta(days=21) + timedelta(seconds=1))
