"""Selections shared by the five homework presentations."""

import unittest
from datetime import UTC, date, datetime

import homeassistant  # noqa: F401

from custom_components.sparx_parent.homework import assignment_summary, in_period, outstanding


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

    def test_week_is_monday_to_sunday_excluding_overdue(self):
        selected = outstanding(self.records, self.today)
        self.assertEqual(
            [r["id"] for r in in_period(selected, "this_week", self.today)],
            ["today", "tomorrow", "sunday"],
        )

    def test_look_ahead_is_inclusive_and_excludes_overdue(self):
        self.assertEqual([r["id"] for r in outstanding(self.records, self.today, 0)], ["today"])
        self.assertEqual([r["id"] for r in outstanding(self.records, self.today, 1)], ["today", "tomorrow"])

    def test_unfiltered_keeps_outstanding_with_unknown_due_date(self):
        self.assertIn("undated", [r["id"] for r in outstanding(self.records, self.today)])
        self.assertNotIn("complete", [r["id"] for r in outstanding(self.records, self.today)])

    def test_exact_deadline_excludes_work_due_earlier_today(self):
        records = [
            {
                "id": "earlier",
                "status": "outstanding",
                "due_date": "2026-12-08",
                "due_at": "2026-12-08T08:00:00+00:00",
            },
            {
                "id": "later",
                "status": "outstanding",
                "due_date": "2026-12-08",
                "due_at": "2026-12-08T20:00:00+00:00",
            },
        ]
        self.assertEqual(
            [r["id"] for r in outstanding(records, self.today, now=datetime(2026, 12, 8, 15, tzinfo=UTC))],
            ["later"],
        )

    def test_assignment_excludes_account_and_history_and_reports_overdue(self):
        record = {
            "id": "science-assignment",
            "product": "science",
            "status": "outstanding",
            "progress": 40,
            "due_date": "2026-12-07",
            "due_at": "2026-12-07T18:00:00+00:00",
            "details": {
                "text": "Account totals\nCurrent Homework\nDue: Monday\n40%\nPrevious Homework\nOld assignment"
            },
            "tasks": {"text": "Navigation\nDue: Monday\n40%\nTask 1: Scientific terms\nPrivacy policy"},
            "previous_completion": {"completed": 5, "total": 6},
        }
        result = assignment_summary(record, self.today, datetime(2026, 12, 8, tzinfo=UTC))
        self.assertEqual(set(result), {"subject", "due_date", "due_at", "progress", "assignment"})
        self.assertEqual(result["assignment"]["status"], "overdue")
        self.assertEqual(result["assignment"]["text"], "Due: Monday\n40%\nTask 1: Scientific terms")
        self.assertNotIn("Old assignment", str(result))
        self.assertEqual(record["status"], "outstanding")

    def test_subject_page_fallback_stops_at_previous_homework(self):
        record = {
            "id": "maths-assignment",
            "product": "maths",
            "status": "complete",
            "progress": 100,
            "details": {
                "text": "Account total\nCurrent Homework\nDue: Thursday\n100%\nPrevious Homework\nOld work"
            },
        }
        result = assignment_summary(record, self.today, datetime(2026, 12, 8, tzinfo=UTC))
        self.assertEqual(result["assignment"]["text"], "Current Homework\nDue: Thursday\n100%")

    def test_reader_exposes_assignment_points_without_book_history(self):
        record = {
            "product": "reader",
            "status": "complete",
            "progress": 100,
            "reading_points": {"earned": 450, "target": 200},
            "details": {"text": "Due date: Thursday\nCompletion: 450 / 200 SRP\nA book read last month"},
        }
        result = assignment_summary(record, self.today, datetime(2026, 12, 8, tzinfo=UTC))
        self.assertEqual(result["assignment"]["reading_points"], record["reading_points"])
        self.assertNotIn("A book", str(result))
