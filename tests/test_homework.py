"""Selections shared by the five homework presentations."""

import unittest
from datetime import date

import homeassistant  # noqa: F401

from custom_components.sparx_parent.homework import in_period, outstanding


class HomeworkSelectionTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 8)
        self.records = [
            {"id": "overdue", "status": "outstanding", "due_date": "2026-12-07"},
            {"id": "today", "status": "outstanding", "due_date": "2026-12-08"},
            {"id": "tomorrow", "status": "outstanding", "due_date": "2026-12-09"},
            {"id": "sunday", "status": "outstanding", "due_date": "2026-12-13"},
            {"id": "next-monday", "status": "outstanding", "due_date": "2026-12-14"},
            {"id": "complete", "status": "complete", "due_date": "2026-12-09"},
            {"id": "undated", "status": "outstanding", "due_date": None},
        ]

    def test_today_and_tomorrow(self):
        selected = outstanding(self.records, self.today)
        self.assertEqual([r["id"] for r in in_period(selected, "today", self.today)], ["today"])
        self.assertEqual([r["id"] for r in in_period(selected, "tomorrow", self.today)], ["tomorrow"])

    def test_week_is_monday_to_sunday_including_overdue_within_week(self):
        selected = outstanding(self.records, self.today)
        self.assertEqual(
            [r["id"] for r in in_period(selected, "this_week", self.today)],
            ["overdue", "today", "tomorrow", "sunday"],
        )

    def test_look_ahead_is_inclusive_and_keeps_overdue(self):
        self.assertEqual([r["id"] for r in outstanding(self.records, self.today, 0)], ["overdue", "today"])
        self.assertEqual(
            [r["id"] for r in outstanding(self.records, self.today, 1)], ["overdue", "today", "tomorrow"]
        )

    def test_unfiltered_keeps_outstanding_with_unknown_due_date(self):
        self.assertIn("undated", [r["id"] for r in outstanding(self.records, self.today)])
        self.assertNotIn("complete", [r["id"] for r in outstanding(self.records, self.today)])
