"""Bug 8: the weekly summary said "6 tasks done" (Dec 2026 test run).

The app never records a task as done: tasks are alarms the patient switches on or off. The number
was the count of alarms switched ON, so "6 tasks done" claimed work nobody did. The summary now
says what the number is.
"""

import unittest
from datetime import datetime

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.core import check_ins  # noqa: E402

NOW = datetime.fromisoformat("2026-12-09T18:00:00-05:00")


def record(on, off):
    tasks = [{"id": f"t{i}", "on": True} for i in range(on)] + [{"id": f"x{i}", "on": False} for i in range(off)]
    return {"messages": [{"role": "patient", "time": "2026-12-08T10:00:00-05:00", "text": "hi"}],
            "tasks": tasks, "profile": {"first_name": "Maria"}, "check_in_messages": {}, "check_ins": {}}


class WeeklySummaryTests(unittest.TestCase):
    def test_it_does_not_claim_tasks_were_done(self):
        for lang in ("en", "fr"):
            with self.subTest(lang=lang):
                text = check_ins.weekly_summary(record(6, 2), lang, now=NOW)
                self.assertNotIn("done", text)
                self.assertNotIn("faites", text)

    def test_it_counts_the_reminders_switched_on(self):
        self.assertIn("6 daily reminders on", check_ins.weekly_summary(record(6, 2), "en", now=NOW))
        self.assertIn("6 rappels quotidiens activés", check_ins.weekly_summary(record(6, 2), "fr", now=NOW))

    def test_one_reminder_reads_naturally(self):
        self.assertIn("1 daily reminder on", check_ins.weekly_summary(record(1, 0), "en", now=NOW))
        self.assertIn("1 rappel quotidien activé", check_ins.weekly_summary(record(1, 0), "fr", now=NOW))

    def test_one_check_in_is_not_check_ins(self):
        self.assertIn("1 check-in,", check_ins.weekly_summary(record(1, 0), "en", now=NOW))
        self.assertIn("1 suivi,", check_ins.weekly_summary(record(1, 0), "fr", now=NOW))


if __name__ == "__main__":
    unittest.main()
