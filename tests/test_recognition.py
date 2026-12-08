"""Achievements, visible stars and streak retention across homework windows."""

import unittest
from datetime import UTC, datetime, timedelta

import homeassistant  # noqa: F401

from custom_components.sparx_parent.parsing import enrich_record
from custom_components.sparx_parent.recognition import merge_star_history, star_streak, subject_metrics


class RecognitionTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 8, 12, tzinfo=UTC)

    def reader(self, labels, progress=100, due="10 Dec 2026", now=None):
        return enrich_record(
            {"product": "reader", "progress": progress, "summary_text": "due Thu 10th 8am"},
            {"text": f"Total SRP: 12,345\nDue date: {due}\nCompletion: 450 / 200 SRP", "labels": labels},
            None,
            now or self.now,
        )

    def test_totals_levels_and_missing_values(self):
        self.assertEqual(
            subject_metrics("maths", {"text": "Total XP: 12,345\nXP Level: 7"}),
            {"total_xp": 12345, "xp_level": 7},
        )
        self.assertEqual(
            subject_metrics("science", {"text": "XP Level:2\nTotal XP:2,100"}),
            {"total_xp": 2100, "xp_level": 2},
        )
        self.assertEqual(subject_metrics("maths", {"text": "Loading"}), {"total_xp": None, "xp_level": None})

    def test_gold_reader_is_separate_from_stars(self):
        gold = subject_metrics("reader", {"text": "Total SRP: 1,000\nGold Reader\nCurrent homework"})
        star = subject_metrics("reader", {"text": "Total SRP: 1,000\nYour child earned a star!"})
        self.assertTrue(gold["gold_reader"])
        self.assertFalse(star["gold_reader"])
        self.assertIsNone(subject_metrics("reader", {"text": "Loading"})["gold_reader"])

    def test_current_star_and_visible_history_seed_streak(self):
        record = self.reader(
            [
                "Completed and starred with 250 extra SRP",
                "26 November - Completed and starred with 200 extra SRP",
                "3 December - Completed and starred with 200 extra SRP",
            ]
        )
        snapshot = merge_star_history({"homework": [record]}, None)
        streak = star_streak(snapshot["reader_star_history"], self.now)
        self.assertEqual(streak["count"], 3)
        self.assertTrue(streak["at_least"])
        self.assertEqual(streak["since"], "2026-11-26")

    def test_completed_without_a_star_breaks_streak(self):
        record = self.reader(["Completed and starred with 250 extra SRP", "3 December - Completed"])
        snapshot = merge_star_history({"homework": [record]}, None)
        self.assertEqual(star_streak(snapshot["reader_star_history"], self.now)["count"], 1)
        self.assertFalse(star_streak(snapshot["reader_star_history"], self.now)["at_least"])

    def test_current_unstarred_homework_waits_until_exact_deadline(self):
        record = self.reader(["3 December - Completed and starred with 200 extra SRP"])
        history = merge_star_history({"homework": [record]}, None)["reader_star_history"]
        self.assertEqual(star_streak(history, self.now)["count"], 1)
        self.assertEqual(star_streak(history, self.now)["pending_due_date"], "2026-12-10")
        after = datetime(2026, 12, 10, 8, 1, tzinfo=UTC)
        self.assertEqual(star_streak(history, after)["count"], 0)

    def test_history_extends_beyond_five_without_counting_repeated_polls(self):
        due = datetime(2026, 10, 1, 8, tzinfo=UTC)
        snapshot = None
        for index in range(9):
            current = due + timedelta(weeks=index)
            labels = ["Completed and starred with 250 extra SRP"] + [
                f"{(current - timedelta(weeks=offset)).day} {(current - timedelta(weeks=offset)):%B} - Completed and starred with 200 extra SRP"
                for offset in range(1, min(index, 5) + 1)
            ]
            record = self.reader(labels, due=current.strftime("%d %b %Y"), now=current - timedelta(days=1))
            snapshot = merge_star_history({"homework": [record]}, snapshot)
            snapshot = merge_star_history({"homework": [record]}, snapshot)
        self.assertEqual(star_streak(snapshot["reader_star_history"], current)["count"], 9)

    def test_unobserved_gap_is_not_assumed_starred(self):
        older = self.reader(["Completed and starred with 250 extra SRP"], due="1 Oct 2026")
        snapshot = merge_star_history({"homework": [older]}, None)
        newer = self.reader(
            [
                "Completed and starred with 250 extra SRP",
                "3 December - Completed and starred with 200 extra SRP",
            ]
        )
        snapshot = merge_star_history({"homework": [newer]}, snapshot)
        self.assertEqual(star_streak(snapshot["reader_star_history"], self.now)["count"], 2)
        self.assertTrue(star_streak(snapshot["reader_star_history"], self.now)["at_least"])

    def test_unknown_history_stops_counting_without_becoming_a_failure(self):
        record = self.reader(
            [
                "Completed and starred with 250 extra SRP",
                "3 December - Unknown status",
                "26 November - Completed and starred with 200 extra SRP",
            ]
        )
        history = merge_star_history({"homework": [record]}, None)["reader_star_history"]
        self.assertEqual(star_streak(history, self.now)["count"], 1)
        self.assertTrue(star_streak(history, self.now)["at_least"])

    def test_history_resolves_year_boundary_and_ignores_loading_labels(self):
        record = self.reader(
            ["Loading", "31 December - Completed and starred with 200 extra SRP"],
            due="7 Jan 2027",
            now=datetime(2027, 1, 5, tzinfo=UTC),
        )
        self.assertIn("2026-12-31", record["stars"])
        self.assertNotIn("2027-12-31", record["stars"])

    def test_zero_target_retains_portal_progress_without_dividing_by_zero(self):
        record = enrich_record(
            {"product": "reader", "progress": 100, "summary_text": ""},
            {"text": "Total SRP: 12,345\nDue date: 10 Dec 2026\nCompletion: 100 / 0 SRP"},
            None,
            self.now,
        )
        self.assertEqual(record["progress"], 100)
