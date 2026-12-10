"""Regression cases for forwarded credentials and changing homework dates."""

import unittest
from datetime import UTC, datetime
from email.message import EmailMessage
from urllib.parse import parse_qs, quote, urlsplit

import homeassistant  # noqa: F401  # Initialize HA's voluptuous compatibility layer first.

from custom_components.sparx_parent.parsing import (
    SparxError,
    browser_function_url,
    due_fields,
    enrich_record,
    portal_url_from_message,
)

DIRECT = "https://parent.sparx-learning.com/reader?notification=example-notification&school=example-school&token=example-secret&utm_source=email"


class ParsingTests(unittest.TestCase):
    def test_tracking_wrapper_and_html_entities(self):
        wrapped = (
            "https://track.pstmrk.it/3s/"
            + quote(DIRECT.removeprefix("https://"), safe="")
            + "/tracking-suffix"
        )
        result = portal_url_from_message(f'<a href="{wrapped}">View progress</a>')
        self.assertEqual(urlsplit(result).path, "/v1")
        self.assertEqual(parse_qs(urlsplit(result).query)["token"], ["example-secret"])
        self.assertNotIn("utm_", result)

    def test_direct_token_remains_opaque(self):
        result = portal_url_from_message(DIRECT.replace("example-secret", "opaque%26secret%3Dvalue"))
        self.assertEqual(parse_qs(urlsplit(result).query)["token"], ["opaque&secret=value"])

    def test_forwarded_mime_quoted_printable(self):
        email = EmailMessage()
        email["Subject"] = "Forwarded parent email"
        email.set_content(DIRECT, cte="quoted-printable")
        result = portal_url_from_message(email.as_string())
        self.assertEqual(parse_qs(urlsplit(result).query)["token"], ["example-secret"])

    def test_invalid_message_is_safe(self):
        with self.assertRaisesRegex(SparxError, "No valid Sparx"):
            portal_url_from_message("https://unrelated.example/?token=private")

    def test_browser_preserves_connection_options(self):
        result = browser_function_url("ws://browser:3000/?token=browser-secret&stealth=1")
        self.assertEqual(urlsplit(result).path, "/function")
        self.assertEqual(parse_qs(urlsplit(result).query)["token"], ["browser-secret"])

    def test_deadline_at_new_year(self):
        result = due_fields("Due: Thu 31st December 6pm", "", datetime(2027, 1, 2, tzinfo=UTC))
        self.assertEqual(result["due_at"], "2026-12-31T18:00:00+00:00")

    def test_reader_combines_date_and_overview_time_with_dst(self):
        result = due_fields("Due date:\n10 Jul 2026", "due Fri 10th 8am", datetime(2026, 7, 8, tzinfo=UTC))
        self.assertEqual(result["due_at"], "2026-07-10T08:00:00+01:00")

    def test_missing_time_does_not_invent_midnight(self):
        result = due_fields("Due date: 10 Dec 2026", "", datetime(2026, 12, 8, tzinfo=UTC))
        self.assertEqual(result["due_date"], "2026-12-10")
        self.assertIsNone(result["due_at"])

    def test_browser_us_date_format(self):
        result = due_fields("Due date:\nDec 10, 2026", "due Thu 10th 8am", datetime(2026, 12, 8, tzinfo=UTC))
        self.assertEqual(result["due_at"], "2026-12-10T08:00:00+00:00")

    def test_last_login_time_is_not_used_as_deadline(self):
        result = due_fields(
            "Last login: 9am\nDue: Wed 9th December 6pm", "due Wed 9th 6pm", datetime(2026, 12, 8, tzinfo=UTC)
        )
        self.assertEqual(result["due_at"], "2026-12-09T18:00:00+00:00")

    def test_reader_points_exceed_target_without_changing_status(self):
        record = {
            "product": "reader",
            "progress": 100.0,
            "summary_text": "Current homework: 100% due Thu 10th 8am\nPrevious homework: 5/5 completed",
        }
        detail = {"text": "Due date: 10 Dec 2026\nCompletion: 450 / 200 SRP"}
        result = enrich_record(record, detail, None, datetime(2026, 12, 8, tzinfo=UTC))
        self.assertEqual(result["reading_points"], {"earned": 450, "target": 200})
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["progress"], 225)
        self.assertEqual(result["previous_completion"], {"completed": 5, "total": 5})

    def test_reader_display_never_drives_completion(self):
        cases = (
            (99, 637, 300, 99, "outstanding", "reported_percent"),
            (100, 299, 300, 100, "complete", "reported_percent"),
            (100, 637, 300, 212.3, "complete", "srp_ratio"),
            (100, 637, 0, 100, "complete", "reported_percent"),
            (220, 637, 300, 220, "complete", "reported_percent"),
            (None, 637, 300, None, "unknown", None),
        )
        for reported, earned, target, displayed, status, basis in cases:
            with self.subTest(reported=reported, earned=earned, target=target):
                record = enrich_record(
                    {"product": "reader", "progress": reported, "summary_text": "Current homework"},
                    {"text": f"Due date: 10 Dec 2026\nCompletion: {earned} / {target} SRP"},
                    None,
                    datetime(2026, 12, 8, tzinfo=UTC),
                )
                self.assertEqual(record["reported_percent"], reported)
                self.assertEqual(record["progress"], displayed)
                self.assertEqual(record["status"], status)
                self.assertEqual(record["display_basis"], basis)

    def test_explicit_completion_overrides_percentage(self):
        record = enrich_record(
            {"product": "reader", "progress": 100, "summary_text": "", "completion": "incomplete"},
            {"text": "Due date: 10 Dec 2026"},
            None,
            datetime(2026, 12, 8, tzinfo=UTC),
        )
        self.assertEqual(record["status"], "outstanding")
        self.assertEqual(record["completion_basis"], "provider_status")


if __name__ == "__main__":
    unittest.main()
