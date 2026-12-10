"""Bug 21: switching from chat to a call, Sarah repeated an unrelated sentence from her last chat
reply. In the chat she had answered "are you a real person?" and then asked about the eye exam; the
call opened with "Carrying on from the chat. A pharmacist handles the medical side, and they'll go
over everything with you. Anyway, back to that eye check, when was ...?" (out of context on the call).

The sentence before her question is kept only when it really sets the question up (it is about the
same thing), never when the question moves on ("Anyway, back to ...").
"""
import unittest

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.core.conversation_service import asking_part  # noqa: E402


class CarryOnTests(unittest.TestCase):
    def test_an_unrelated_sentence_before_the_question_is_dropped(self):
        reply = ("Nope, I'm an automated assistant, not a person. A pharmacist handles the medical side, "
                 "and they'll go over everything with you. Anyway, back to that eye check, when was the "
                 "last time you had the full exam with the drops?")
        self.assertEqual(asking_part(reply), "Anyway, back to that eye check, when was the last time you "
                                             "had the full exam with the drops?")

    def test_a_real_lead_in_is_kept(self):
        reply = ("Good to know. Before I give you any protein advice, one quick thing to check first. "
                 "Has a doctor ever told you to limit protein?")
        self.assertEqual(asking_part(reply), "Before I give you any protein advice, one quick thing to check "
                                             "first. Has a doctor ever told you to limit protein?")


if __name__ == "__main__":
    unittest.main()
