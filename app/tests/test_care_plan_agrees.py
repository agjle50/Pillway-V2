"""Bug 12: the care plan disagreed with itself (Dec 2026 run).

Goal: "Check blood sugar ... 3 days a week". Task: "Sugar check ... (3 days a week)". Target:
"Check your blood sugar: before breakfast and 2 hours after your biggest meal, 2 days". Two
causes: the AI wrote 2 for the target and 3 for the goal, and the target was cut at 60
characters ("2 days a week" lost "a week").
"""

import unittest

from tests.helpers import use_temp_settings

use_temp_settings(demo_mode=True)

from config import get_settings  # noqa: E402
from pillway.core import care_plan  # noqa: E402
from pillway.core.conversation_service import ConversationService  # noqa: E402

GOAL = {"en": "Check blood sugar before breakfast and 2 hours after your biggest meal, 3 days a week, for the next month.",
        "fr": "Vérifiez votre glycémie avant le déjeuner et 2 heures après votre plus gros repas, 3 jours par semaine."}
VALUE = "before breakfast and 2 hours after your biggest meal, 2 days a week"


def target(ai_plan, max_chars=None):
    use_temp_settings(demo_mode=True)
    if max_chars:
        get_settings().pharmacist.care_plan_value_max_chars = max_chars
    record = ConversationService().store.load("maria")
    plan = care_plan.build_draft(record, ai_plan, "ai")
    return care_plan.find_line(plan, "sugar_checks")


class CarePlanAgreesTests(unittest.TestCase):
    def tearDown(self):
        use_temp_settings(demo_mode=True)

    def test_the_target_uses_the_goals_days_a_week(self):
        line = target({"smart_goals": [GOAL], "values": [
            {"id": "sugar_checks", "value": VALUE, "reason": "Start with 2 days a week to make the new habit easier."}]})
        self.assertIn("3 days a week", line["value"])
        self.assertNotIn("2 days", line["value"])
        self.assertNotIn("2 days", line["reason"])

    def test_a_long_value_is_not_cut_mid_phrase(self):
        line = target({"smart_goals": [], "values": [{"id": "sugar_checks", "value": VALUE, "reason": "x"}]})
        self.assertEqual(line["value"], VALUE)

    def test_too_long_is_cut_at_a_word_with_the_limit_from_settings(self):
        line = target({"smart_goals": [], "values": [{"id": "sugar_checks", "value": VALUE, "reason": "x"}]}, max_chars=40)
        self.assertLessEqual(len(line["value"]), 40)
        self.assertTrue(VALUE.startswith(line["value"].rstrip("…").rstrip()))
        self.assertIn(VALUE.split()[len(line["value"].rstrip("…").split()) - 1], line["value"])   # whole words only

    def test_an_every_day_goal_wins_too(self):
        goal = {"en": "Check your blood sugar every morning before breakfast, every day for 4 weeks.", "fr": "x"}
        line = target({"smart_goals": [goal], "values": [{"id": "sugar_checks", "value": "before breakfast, 2 days a week",
                                                          "reason": "y"}]})
        self.assertNotIn("2 days a week", line["value"])
        self.assertIn("every day", line["value"])

    def test_no_sugar_goal_leaves_the_value_alone(self):
        goal = {"en": "Walk 15 minutes after dinner, 5 days a week, for the next 4 weeks.", "fr": "x"}
        line = target({"smart_goals": [goal], "values": [{"id": "sugar_checks", "value": "before breakfast, 2 days a week",
                                                          "reason": "y"}]})
        self.assertEqual(line["value"], "before breakfast, 2 days a week")


if __name__ == "__main__":
    unittest.main()
