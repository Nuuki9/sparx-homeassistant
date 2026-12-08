"""Boundary cases for polling slots and expiring parent links."""

import unittest
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import homeassistant  # noqa: F401

from custom_components.sparx_parent.connection import connection_data, email_valid_from
from custom_components.sparx_parent.parsing import SparxError
from custom_components.sparx_parent.timing import days_remaining, next_poll_at

LINK = "https://parent.sparx-learning.com/reader?school=example-school&token=example-token"


class TimingAndCredentialTests(unittest.TestCase):
    def test_polling_boundaries(self):
        cases = {
            "2026-12-08T14:00:00+00:00": "2026-12-08T15:00:00+00:00",
            "2026-12-08T14:59:59+00:00": "2026-12-08T15:00:00+00:00",
            "2026-12-08T15:00:00+00:00": "2026-12-08T15:30:00+00:00",
            "2026-12-08T19:30:00+00:00": "2026-12-08T20:00:00+00:00",
            "2026-12-08T20:00:00+00:00": "2026-12-08T22:00:00+00:00",
            "2026-12-08T23:50:00+00:00": "2026-12-09T00:00:00+00:00",
        }
        for before, after in cases.items():
            with self.subTest(before=before):
                self.assertEqual(
                    next_poll_at(datetime.fromisoformat(before), "Europe/London").isoformat(), after
                )

    def test_schedule_uses_configured_timezone_and_dst(self):
        self.assertEqual(
            next_poll_at(datetime(2026, 7, 8, 14, tzinfo=UTC), "Europe/London"),
            datetime(2026, 7, 8, 14, 30, tzinfo=UTC),
        )
        self.assertEqual(
            next_poll_at(datetime(2026, 3, 29, 0, tzinfo=UTC), "Europe/London"),
            datetime(2026, 3, 29, 1, tzinfo=UTC),
        )

    def test_custom_daytime_interval_preserves_quiet_period_and_boundaries(self):
        self.assertEqual(
            next_poll_at(datetime(2026, 12, 8, 15, tzinfo=UTC), "Europe/London", 45),
            datetime(2026, 12, 8, 15, 45, tzinfo=UTC),
        )
        self.assertEqual(
            next_poll_at(datetime(2026, 12, 8, 20, tzinfo=UTC), "Europe/London", 45),
            datetime(2026, 12, 8, 22, tzinfo=UTC),
        )

    def test_unknown_date_and_expired_countdown(self):
        now = datetime(2026, 12, 8, tzinfo=UTC)
        self.assertIsNone(days_remaining(None, now))
        self.assertEqual(days_remaining(now - timedelta(days=3, hours=12), now), 17.5)
        self.assertEqual(days_remaining(now - timedelta(days=22), now), 0)

    def test_original_email_date(self):
        email = EmailMessage()
        email["From"] = "Sparx Learning <homework@sparx-learning.com>"
        email["Date"] = "Mon, 07 Dec 2026 08:30:00 +0000"
        email.set_content(LINK)
        self.assertEqual(email_valid_from(email.as_string()), datetime(2026, 12, 7, 8, 30, tzinfo=UTC))

    def test_forwarding_date_is_not_original_date(self):
        email = EmailMessage()
        email["From"] = "Parent <parent@example.com>"
        email["Date"] = "Tue, 08 Dec 2026 19:30:00 +0000"
        email.set_content(LINK)
        self.assertIsNone(email_valid_from(email.as_string()))

    def test_inline_forward_original_date(self):
        message = f"From: Parent <parent@example.com>\nDate: Tue, 08 Dec 2026 19:30:00 +0000\n\nForwarded message\nFrom: Sparx Learning <homework@sparx-learning.com>\nDate: Mon, 07 Dec 2026 08:30:00 +0000\n\n{LINK}"
        self.assertEqual(email_valid_from(message), datetime(2026, 12, 7, 8, 30, tzinfo=UTC))

    def test_manual_replacement_resets_unknown_validity(self):
        now = datetime(2026, 12, 8, tzinfo=UTC)
        previous = {
            "browser_url": "http://browser:3000",
            "portal_url": LINK,
            "token_valid_from": "2026-12-01T00:00:00+00:00",
        }
        kept = connection_data(previous, {"browser_url": "http://replacement:3000"}, "Europe/London", now)
        self.assertEqual(kept["token_valid_from"], previous["token_valid_from"])
        changed = connection_data(
            previous, {"portal_url": LINK.replace("example-token", "new-token")}, "Europe/London", now
        )
        self.assertIsNone(changed["token_valid_from"])

    def test_future_validity_date_is_rejected(self):
        previous = {"browser_url": "http://browser:3000", "portal_url": LINK}
        with self.assertRaises(SparxError):
            connection_data(
                previous,
                {"token_valid_from": "2030-01-01T00:00:00+00:00"},
                "Europe/London",
                datetime(2026, 12, 8, tzinfo=UTC),
            )

    def test_naive_date_uses_home_assistant_timezone(self):
        previous = {"browser_url": "http://browser:3000", "portal_url": LINK}
        data = connection_data(
            previous,
            {"token_valid_from": "2026-07-01T09:00:00"},
            "Europe/London",
            datetime(2026, 7, 2, tzinfo=UTC),
        )
        self.assertEqual(data["token_valid_from"], "2026-07-01T08:00:00+00:00")

    def test_date_only_input_uses_local_midnight_including_dst(self):
        previous = {"browser_url": "http://browser:3000", "portal_url": LINK}
        data = connection_data(
            previous,
            {"token_valid_from": "2026-07-01"},
            "Europe/London",
            datetime(2026, 7, 2, tzinfo=UTC),
        )
        self.assertEqual(data["token_valid_from"], "2026-06-30T23:00:00+00:00")

    def test_existing_timestamp_keeps_email_time_precision(self):
        previous = {
            "browser_url": "http://browser:3000",
            "portal_url": LINK,
            "token_valid_from": "2026-12-07T08:30:00+00:00",
        }
        data = connection_data(previous, {}, "Europe/London", datetime(2026, 12, 8, tzinfo=UTC))
        self.assertEqual(data["token_valid_from"], previous["token_valid_from"])
