"""From a robot call (Dec 10): "Twenty minutes is a solid little walk. Do you notice anything different
after them, like feeling tired? \n\nNext, easy one. How many drinks do you usually have in a week?"
Two questions at once: the patient can only answer one. The first question stays (the patient comes
first), a later paragraph asking another one is dropped; that check-in question comes next turn.
[ai] one_question_per_reply."""
import unittest
from unittest.mock import patch

from config import get_settings
from tests.test_natural_conversation import FakeSDK, natural_service, talk

from pillway.core.conversation_service import one_question_only

TWO = ("Twenty minutes is a solid little walk, that's not nothing. Do you notice anything different after "
       "them, like feeling tired?\n\nNext, easy one. How many drinks do you usually have in a week, if any?")


class OneQuestionTests(unittest.TestCase):
    def test_a_second_question_paragraph_is_dropped(self):
        self.assertEqual(one_question_only(TWO), "Twenty minutes is a solid little walk, that's not nothing. Do you "
                         "notice anything different after them, like feeling tired?")

    def test_one_question_is_left_alone(self):
        one = "Good to hear.\n\nHow many drinks do you usually have in a week?"
        self.assertEqual(one_question_only(one), one)

    def test_two_questions_in_one_paragraph_are_left_alone(self):
        same = "Okay, 7.8. Was that before breakfast? Or after?"
        self.assertEqual(one_question_only(same), same)

    def test_no_question_is_left_alone(self):
        self.assertEqual(one_question_only("Okay.\n\nTake care!"), "Okay.\n\nTake care!")

    def test_in_a_real_turn_and_the_dropped_question_is_not_filed(self):
        sdk = FakeSDK([talk(TWO, asking="alcohol")])
        service = natural_service(sdk)
        record = service.handle_message("maria", "about 20 minutes")
        said = [m["text"] for m in record["messages"] if m["role"] == "sarah"][-1]
        self.assertNotIn("drinks", said)
        self.assertNotEqual(record["conversation"].get("last_asking"), "alcohol")

    def test_can_be_turned_off(self):
        with patch.object(get_settings().ai, "one_question_per_reply", False, create=True):
            self.assertEqual(one_question_only(TWO), TWO)


if __name__ == "__main__":
    unittest.main()
