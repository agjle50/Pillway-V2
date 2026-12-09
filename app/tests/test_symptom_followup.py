"""The canned "how bad is it, 1 to 10?" must never pop up out of nowhere (user's log #3).

Maria mentioned her foot; three minutes and several topics later the app glued "Oh, sorry to hear
that. How bad is it, like from 1 to 10?" onto a reply about something else.
"""
import unittest

from pillway.core.conversation_service import symptom_followup

ASK = "How bad is it"


class SymptomFollowupTests(unittest.TestCase):
    def test_never_glued_onto_a_reply_that_asks_something_else(self):
        check = {}
        for _ in range(5):        # turn after turn of Sarah asking her own questions
            reply = symptom_followup(check, "Okay. When did you last eat?", "en", max_turns=2)
            self.assertNotIn(ASK, reply)
        self.assertTrue(check.get("asked"))       # given up quietly: never asked later

    def test_added_right_away_when_her_reply_asks_nothing(self):
        check = {}
        reply = symptom_followup(check, "Okay, thanks for telling me.", "en", max_turns=2)
        self.assertIn(ASK, reply)
        self.assertTrue(check["asked"])

    def test_not_added_late_after_the_conversation_moved_on(self):
        check = {}
        symptom_followup(check, "Got it. How do you eat?", "en", max_turns=2)
        symptom_followup(check, "Okay. Do you have a monitor?", "en", max_turns=2)
        reply = symptom_followup(check, "Alright, no worries.", "en", max_turns=2)
        self.assertNotIn(ASK, reply)              # 3rd turn: too late, it would come out of nowhere

    def test_sarah_asking_it_herself_counts(self):
        check = {}
        reply = symptom_followup(check, "How bad is it, from 1 to 10?", "en", max_turns=2)
        self.assertEqual(reply.count(ASK), 1)
        self.assertTrue(check["asked"])


if __name__ == "__main__":
    unittest.main()
