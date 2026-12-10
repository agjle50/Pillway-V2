"""Bug 18 + polish: the health questionnaire.

Bug: pressing Enter in the weight or height box (question 2 of 4) SAVED the whole questionnaire
instead of going to the next question. The patient was then thrown onto question 3 with a red
"Please check the answer marked in red" for a question they had never seen.

Polish: moving between questions now slides the new question in (forwards from the right, back
from the left) and the progress bar grows smoothly from where it was ([ui] intake_slide_seconds).
"""
import unittest
from unittest.mock import MagicMock

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ui.patient.intake import IntakeMixin  # noqa: E402


class Form(IntakeMixin):
    def __init__(self, step):
        self.intake_step = step
        self.intake_next = MagicMock()
        self.submit_intake = MagicMock()


class EnterKeyTests(unittest.TestCase):
    def test_enter_on_an_early_question_goes_to_the_next_question(self):
        form = Form(step=1)
        form.intake_enter()
        form.intake_next.assert_called_once()
        form.submit_intake.assert_not_called()

    def test_enter_on_the_last_question_saves(self):
        form = Form(step=len(IntakeMixin.STEPS) - 1)
        form.intake_enter()
        form.submit_intake.assert_called_once()

    def test_the_input_boxes_use_the_enter_rule(self):
        source = open(__import__("pillway.ui.patient.intake", fromlist=["x"]).__file__, encoding="utf-8").read()
        self.assertNotIn('bind("<Return>", lambda _e: self.submit_intake())', source)


class SlideTests(unittest.TestCase):
    def test_next_and_back_remember_which_way_to_slide(self):
        from pillway.ui.patient import intake as intake_screen
        form = IntakeMixin.__new__(IntakeMixin)
        form.intake_step, form.intake_errors = 1, {}
        form.render = MagicMock()
        form.intake_back()
        self.assertEqual(form.intake_motion["direction"], -1)
        self.assertAlmostEqual(form.intake_motion["from_fraction"], 2 / len(IntakeMixin.STEPS))
        self.assertTrue(hasattr(intake_screen, "slide_seconds"))

    def test_slide_time_is_a_setting(self):
        settings = use_temp_settings()
        self.assertGreater(settings.ui.intake_slide_seconds, 0)


if __name__ == "__main__":
    unittest.main()
