"""The owner said no to the check-in on a call (Dec 10): "No, I don't want to."

The no wasn't recognised (only short phrases like "not now" were), so the check-in stayed on offer.
Back in the chat, "hey" got "I'm here whenever you're ready to do that check-in", "okayokay" was
taken as a yes, and "nono, do u guys serve pills here" was saved as "no changes" before she asked
the next question. Now a no is remembered: for the rest of that conversation she leaves the
questions alone (they can just ask for them), and only offers again in a conversation at least
[check_ins] check_in_ask_again_hours later.
"""
import unittest
from datetime import datetime, timedelta

from tests.test_natural_conversation import FakeSDK, natural_service, talk
from tests.test_topic_permission import last_sent, sarah_said

from config import get_settings


def convo(service):
    return service.store.load("maria")["conversation"]


class SayingNoTests(unittest.TestCase):
    def setUp(self):
        self.sdk = FakeSDK([])
        self.service = natural_service(self.sdk, ready=False)        # she just asked "is now a good time?"

    def say(self, patient, reply, **extra):
        self.sdk.conversation.append(talk(reply, **extra))
        return self.service.handle_message("maria", patient)

    def test_no_i_dont_want_to_is_a_no(self):
        self.say("No, I don't want to.", "No problem at all. Just tell me whenever you want to do it.")
        self.assertTrue(convo(self.service).get("check_in_declined"))

    def test_the_ai_can_report_the_no(self):
        self.say("ugh i dont wanna do the questions", "Totally fine, just say when.",
                 answered=[{"id": "ready", "value": "no"}])
        state = convo(self.service)
        self.assertTrue(state.get("check_in_declined"))
        self.assertEqual(state["stage"], "ready")                 # a no is not a yes

    def test_after_the_no_the_check_in_is_off_the_table(self):
        self.say("No, I don't want to.", "No problem, just tell me whenever you want to do it.")
        self.say("hey", "Hey! What's up?")
        sent = last_sent(self.sdk)
        self.assertIn("said no to the check-in", sent)
        self.assertNotIn("whether now is a good time", sent)    # the "ready" offer is gone
        self.assertIn('"remaining": []', sent)                        # no check-in question on offer

    def test_their_next_messages_are_not_saved_as_answers(self):
        self.say("No, I don't want to.", "No problem, just tell me whenever you want to do it.")
        self.say("okayokay", "Cool. Anything on your mind?")
        record = self.say("nono by the way do u guys serve pills here", "Yep, we're an online pharmacy.")
        self.assertEqual(record["conversation"]["answers"], {})
        self.assertEqual(record["conversation"]["stage"], "ready")
        self.assertEqual(record["summary_updates"], [])

    def test_they_can_still_ask_for_it(self):
        self.say("No, I don't want to.", "No problem, just tell me whenever you want to do it.")
        self.say("hey", "Hey! What's up?")
        self.assertIn("if THEY ask to do it", last_sent(self.sdk))          # the AI knows how to restart it
        record = self.say("actually let's do the questions now", "Sure! Anything new since your questionnaire?",
                          answered=[{"id": "ready", "value": "yes"}], asking="changes")
        self.assertEqual(record["conversation"]["stage"], "changes")
        self.assertFalse(record["conversation"].get("check_in_declined"))

    def test_stopping_half_way_is_a_no_too(self):
        self.service.store.update("maria", lambda r: r["conversation"].update(stage="questions"))
        record = self.say("can we stop, i don't want to do these anymore", "Of course, we can stop here.",
                          answered=[{"id": "ready", "value": "no"}])
        state = record["conversation"]
        self.assertTrue(state.get("check_in_declined"))
        self.assertEqual(state["stage"], "ready")
        self.assertEqual(state.get("ready_resume"), "questions")   # a later yes carries on where it stopped
        self.assertEqual(state["answers"], {})


class LaterConversationTests(unittest.TestCase):
    def setUp(self):
        from pillway.core.conversation_service import ConversationService
        from pillway.ai.brain import Brain
        from pillway.storage.patient_store import PatientStore
        from tests.helpers import use_temp_settings
        use_temp_settings().check_ins.switch_continuity_minutes = 0      # each session = a new visit
        self.store = PatientStore()
        self.service = ConversationService(store=self.store, brain=Brain())
        self.service.accept_consent("maria")
        first = self.service.start_session("maria", "CHAT")
        self.service.handle_message("maria", "hi")
        self.service.handle_message("maria", "No, I don't want to.")
        self.service.end_session("maria", first)

    def declined_hours_ago(self, hours):
        when = (datetime.now().astimezone() - timedelta(hours=hours)).isoformat(timespec="seconds")
        self.store.update("maria", lambda r: r["conversation"]["check_in_declined"].update(time=when))

    def test_coming_back_soon_she_does_not_ask_again(self):
        self.assertTrue(convo(self.service).get("check_in_declined"))
        self.service.start_session("maria", "CALL")
        said = sarah_said(self.store.load("maria"))
        self.assertNotIn("check-in", said.lower())
        self.assertTrue(convo(self.service).get("check_in_declined"))

    def test_much_later_she_offers_once_more(self):
        hours = get_settings().check_ins.check_in_ask_again_hours
        self.declined_hours_ago(hours + 1)
        self.service.start_session("maria", "CALL")
        self.assertIn("check-in", sarah_said(self.store.load("maria")).lower())
        self.assertFalse(convo(self.service).get("check_in_declined"))


class SettingTests(unittest.TestCase):
    def test_the_wait_is_a_setting(self):
        from tests.helpers import use_temp_settings
        self.assertGreater(use_temp_settings().check_ins.check_in_ask_again_hours, 0)


if __name__ == "__main__":
    unittest.main()


class AskedSomethingElseTests(unittest.TestCase):
    """Owner, Dec 10: "asking other questions makes Sarah go to the questionnaire". She asked "is now a
    good time for the check-in?", the patient asked about ibuprofen, food, walking, refills, and every
    answer ended with "still happy to do that quick check-in". The AI now reports ready "later" when
    they bring up something else (no word list in code): she helps with it and leaves the check-in
    alone for the rest of that conversation (they can still ask for it)."""

    def setUp(self):
        self.sdk = FakeSDK([])
        self.service = natural_service(self.sdk, ready=False)        # she just asked "is now a good time?"

    def say(self, patient, reply, **extra):
        self.sdk.conversation.append(talk(reply, **extra))
        return self.service.handle_message("maria", patient)

    def test_the_ai_is_told_a_new_subject_means_later(self):
        self.say("Can I take ibuprofen with my metformin?", "Good one for your pharmacist.")
        self.assertIn("report ready with the value later", last_sent(self.sdk))

    def test_later_stops_the_offer_for_this_conversation(self):
        self.say("Can I take ibuprofen with my metformin?", "Good one for your pharmacist.",
                 answered=[{"id": "ready", "value": "later"}])
        self.assertEqual(convo(self.service)["check_in_declined"].get("reason"), "later")
        self.say("Is it okay to walk after dinner?", "Yes, it helps your sugar.")
        sent = last_sent(self.sdk)
        self.assertNotIn("whether now is a good time", sent)
        self.assertIn('"remaining": []', sent)

    def test_later_is_not_a_no_for_the_next_conversation(self):
        self.say("Can I take ibuprofen?", "Good one for your pharmacist.", answered=[{"id": "ready", "value": "later"}])
        self.service.store.update("maria", lambda r: r["conversation"]["check_in_declined"].update(conversation="an-older-one"))
        self.assertFalse(self.service._check_in_declined(self.service.store.load("maria")))

    def test_the_offer_is_made_once_even_if_the_ai_reports_nothing(self):
        self.say("What foods are good for blood pressure?", "Less salt, more veggies.")
        self.assertEqual(convo(self.service)["check_in_declined"].get("reason"), "later")

    def test_a_hello_keeps_the_offer(self):
        self.say("hey", "Hey Maria!", small_talk=True)
        self.assertFalse(convo(self.service).get("check_in_declined"))

    def test_the_offer_sentence_is_not_handed_to_the_ai_again(self):
        self.say("hey", "Hey Maria!", small_talk=True)
        self.assertNotIn('"example_question": "Hope your day', last_sent(self.sdk))
