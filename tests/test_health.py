"""Delivery warnings and token risk must remain independent."""

import unittest
from datetime import UTC, datetime, timedelta

import homeassistant  # noqa: F401

from custom_components.sparx_parent.health import evaluate_health


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 9, 12, tzinfo=UTC)
        self.args = dict(
            now=self.now,
            last_sync=self.now,
            baseline=self.now,
            valid_from=self.now - timedelta(days=2),
            email_enabled=True,
            state={
                "latest_matching_date": self.now.isoformat(),
                "last_successful_check": self.now.isoformat(),
            },
        )

    def report(self, **updates):
        return evaluate_health(**(self.args | updates))

    def test_healthy(self):
        result = self.report()
        self.assertEqual(result.severity, "ok")
        self.assertFalse(result.reasons)
        self.assertFalse(result.repair)

    def test_setup_empty_mailbox_is_notice_not_a_blocking_repair(self):
        result = self.report(
            valid_from=None,
            state={"last_successful_check": self.now.isoformat(), "enabled_since": self.now.isoformat()},
        )
        self.assertEqual(result.reasons, ("email_setup",))
        self.assertEqual(result.severity, "notice")
        self.assertFalse(result.repair)

    def test_failed_search_is_not_reported_as_no_email(self):
        result = self.report(
            state={"failure_code": "mail_unavailable", "failure_since": self.now.isoformat()}
        )
        self.assertNotIn("email_setup", result.reasons)
        self.assertFalse(result.repair)

    def test_late_email_can_be_a_holiday_and_can_be_disabled(self):
        state = {**self.args["state"], "latest_matching_date": (self.now - timedelta(days=9)).isoformat()}
        result = self.report(state=state)
        self.assertIn("email_late", result.reasons)
        self.assertEqual(result.severity, "notice")
        self.assertFalse(result.repair)
        self.assertNotIn("email_late", self.report(state=state, late_days=0).reasons)

    def test_new_email_cannot_hide_an_old_active_token(self):
        result = self.report(valid_from=self.now - timedelta(days=16))
        self.assertIn("token_warning", result.reasons)
        self.assertNotIn("email_late", result.reasons)
        self.assertEqual(result.severity, "warning")
        self.assertFalse(result.repair)

    def test_urgent_and_estimated_expiry(self):
        urgent = self.report(valid_from=self.now - timedelta(days=20))
        expired = self.report(valid_from=self.now - timedelta(days=21))
        self.assertIn("token_urgent", urgent.reasons)
        self.assertIn("token_expired", expired.reasons)
        self.assertTrue(urgent.repair)
        self.assertTrue(expired.repair)

    def test_unknown_expiry_is_not_expired(self):
        result = self.report(valid_from=None)
        self.assertEqual(result.severity, "unknown")
        self.assertFalse(result.reasons)
        self.assertFalse(result.repair)

    def test_persistent_mail_failure_has_a_grace_period(self):
        for hours, repair in ((23, False), (24, True)):
            result = self.report(
                state={
                    "failure_code": "mail_unavailable",
                    "failure_since": (self.now - timedelta(hours=hours)).isoformat(),
                }
            )
            self.assertEqual(result.repair, repair)

    def test_authentication_and_wrong_identity_require_action(self):
        for code in ("mail_auth", "identity_mismatch", "email_invalid"):
            result = self.report(state={"failure_code": code, "failure_since": self.now.isoformat()})
            self.assertIn(code, result.reasons)
            self.assertTrue(result.repair)

    def test_persistent_link_validation_failure_has_a_grace_period(self):
        result = self.report(
            state={
                "failure_code": "link_validation",
                "failure_since": (self.now - timedelta(hours=25)).isoformat(),
            }
        )
        self.assertIn("link_validation", result.reasons)
        self.assertTrue(result.repair)

    def test_web_failure_remains_separate_from_email_health(self):
        result = self.report(last_sync=self.now - timedelta(hours=25))
        self.assertEqual(result.reasons, ("data_stale",))
        self.assertTrue(result.repair)

    def test_email_alerts_are_suppressed_when_ingestion_is_disabled(self):
        result = self.report(
            email_enabled=False,
            state={
                "failure_code": "mail_auth",
                "latest_matching_date": (self.now - timedelta(days=19)).isoformat(),
            },
        )
        self.assertFalse(result.reasons)
        self.assertFalse(result.repair)

    def test_never_received_email_still_escalates_without_inventing_expiry(self):
        result = self.report(
            valid_from=None,
            state={
                "last_successful_check": self.now.isoformat(),
                "enabled_since": (self.now - timedelta(days=16)).isoformat(),
            },
        )
        self.assertIn("email_unverified", result.reasons)
        self.assertTrue(result.repair)
        self.assertNotIn("token_expired", result.reasons)
