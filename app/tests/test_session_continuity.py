import json
import unittest

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ai.brain import Brain, patient_context  # noqa: E402
from pillway.core.conversation_service import ConversationService  # noqa: E402
from pillway.storage.patient_store import PatientStore, now_iso  # noqa: E402


class SessionContinuityTests(unittest.TestCase):
    def setUp(self):
        use_temp_settings().check_ins.switch_continuity_minutes = 0   # each session = a new visit
        self.store = PatientStore()
        self.service = ConversationService(store=self.store, brain=Brain())
        self.service.accept_consent("maria")

    def _returning_session(self, language="en"):
        self.store.update("maria", lambda record: record.update(language=language))
        first_id = self.service.start_session("maria", "CHAT")

        def add_prior_message(record):
            record["messages"].append({
                "id": "prior-message",
                "role": "patient",
                "text": "Maria Rossi here, call (416) 555-0198 or maria.demo@example.com. "
                        "My foot has been sore for two weeks",
                "time": now_iso(),
                "session_id": first_id,
                "channel": "chat",
            })

        self.store.update("maria", add_prior_message)
        self.service.end_session("maria", first_id)
        return self.service.start_session("maria", "CHAT")

    def test_first_session_has_no_assumed_history(self):
        session_id = self.service.start_session("maria", "CHAT")
        record = self.store.load("maria")

        self.assertNotIn("previous_interaction", record["sessions"][-1])
        self.assertFalse(any(
            "welcome back" in message["text"].lower()
            for message in record["messages"]
            if message.get("session_id") == session_id
        ))

    def test_returning_session_offers_recap_or_a_new_concern(self):
        session_id = self._returning_session()
        record = self.store.load("maria")
        greeting = next(
            message["text"] for message in record["messages"]
            if message.get("session_id") == session_id
        )

        self.assertIn("quick recap", greeting)
        self.assertIn("something new", greeting)
        self.assertLessEqual(len(greeting.split()), 14)          # one short line
        self.assertEqual(record["conversation"]["stage"], "done")

    def test_recap_request_uses_previous_topic(self):
        self._returning_session()
        record = self.service.handle_message("maria", "Can you remind me what we talked about last time?")

        self.assertIn("foot has been sore", record["messages"][-1]["text"])
        self.assertIn("something new", record["messages"][-1]["text"])

    def test_returning_session_and_recap_are_localized_in_french(self):
        session_id = self._returning_session("fr")
        record = self.store.load("maria")
        greeting = next(
            message["text"] for message in record["messages"]
            if message.get("session_id") == session_id
        )
        self.assertIn("Bonjour", greeting)
        self.assertIn("nouveau sujet", greeting)

        record = self.service.handle_message("maria", "Peux-tu me rappeler ce dont on a parlé la dernière fois?")
        self.assertIn("La dernière fois", record["messages"][-1]["text"])
        self.assertIn("nouveau sujet", record["messages"][-1]["text"])

    def test_ai_context_separates_and_redacts_historical_messages(self):
        self._returning_session()
        record = self.store.load("maria")
        context = patient_context(record)
        previous = json.dumps(context["previous_interaction"])

        self.assertTrue(all(message["from"] == "assistant" for message in context["recent_messages"]))
        self.assertIn("foot has been sore", previous)
        for identifier in ("Maria", "Rossi", "(416) 555-0198", "maria.demo@example.com"):
            self.assertNotIn(identifier, previous)


if __name__ == "__main__":
    unittest.main()


class ResumeCheckInTests(unittest.TestCase):
    """Hanging up in the middle of the check-in and calling back continues the 12 questions."""

    def setUp(self):
        use_temp_settings().check_ins.switch_continuity_minutes = 0   # each session = a new visit
        self.store = PatientStore()
        self.service = ConversationService(store=self.store, brain=Brain())
        self.service.accept_consent("maria")

    def _half_done(self):
        from pillway.core.conversation_flow import question_list

        def mid_check_in(record):
            record["conversation"]["stage"] = "questions"
            first = question_list(record)[0]["id"]
            record["conversation"]["answers"] = {first: {"value": "fine", "text": "fine", "time": now_iso()}}
        self.store.update("maria", mid_check_in)

    def test_a_call_back_mid_check_in_asks_the_next_question(self):
        from pillway.core.conversation_flow import question_list
        self._half_done()
        first_id = self.service.start_session("maria", "CHAT")
        self.store.update("maria", lambda r: r["messages"].append(
            {"id": "p1", "role": "patient", "text": "my sugar is fine", "time": now_iso(),
             "session_id": first_id, "channel": "chat"}))
        self.service.end_session("maria", first_id)
        call_id = self.service.start_session("maria", "CALL")
        record = self.store.load("maria")
        said = [m for m in record["messages"] if m.get("session_id") == call_id]
        self.assertEqual(record["conversation"]["stage"], "ready")          # NOT "done"
        self.assertIn("Want to finish our check-in?", said[-1]["text"])     # she asks first
        self.assertNotIn("?", said[-1]["text"].split("check-in?")[1])        # ...and nothing else yet
        record = self.service.handle_message("maria", "sure", "call")
        said = [m for m in record["messages"] if m.get("session_id") == call_id]
        self.assertEqual(record["conversation"]["stage"], "questions")
        self.assertIsNone(record.get("care_plan"))
        second = question_list(record)[1]
        self.assertEqual(said[-1]["channel"], "call")
        self.assertIn(second.get("en"), said[-1]["text"])                  # carries on where it stopped
        self.assertEqual(record["conversation"]["last_asking"], second["id"])
        self.assertNotIn("quick recap", said[-1]["text"])

    def test_reopening_the_chat_does_not_pile_up_welcome_backs(self):
        svc, store = self.service, self.store
        first = svc.start_session("maria", "CHAT")
        store.update("maria", lambda r: r["messages"].append(
            {"id": "p1", "role": "patient", "text": "my foot hurts a bit", "time": now_iso(),
             "session_id": first, "channel": "chat"}))
        svc.end_session("maria", first)
        for _ in range(3):                         # open and close the chat three times, saying nothing
            session = svc.start_session("maria", "CHAT")
            svc.end_session("maria", session)
        welcomes = [m for m in store.load("maria")["messages"] if m.get("kind") == "welcome_back"]
        self.assertEqual(len(welcomes), 1)
        store.update("maria", lambda r: r["messages"].append(
            {"id": "p2", "role": "patient", "text": "ok", "time": now_iso(), "session_id": session, "channel": "chat"}))
        svc.start_session("maria", "CHAT")         # they talked since: a new welcome is fine
        welcomes = [m for m in store.load("maria")["messages"] if m.get("kind") == "welcome_back"]
        self.assertEqual(len(welcomes), 2)


class ChatCallSwitchTests(unittest.TestCase):
    """Switching between chat and call mid-conversation is ONE conversation: Sarah carries on."""

    def setUp(self):
        from tests.helpers import use_temp_settings
        from pillway.core.conversation_service import ConversationService
        use_temp_settings()
        self.service = ConversationService()
        self.service.accept_consent("maria", True)

    def chat_until_protein_question(self):
        chat = self.service.start_session("maria", "CHAT")
        self.service.start_check_in("maria", "chat")
        for text in ("sure", "no changes", "i eat pretty well"):
            self.service.handle_message("maria", text, "chat")
        self.service.end_session("maria", chat)

    def said_in(self, session_id):
        record = self.service.store.load("maria")
        return [m["text"] for m in record["messages"] if m.get("session_id") == session_id]

    def test_chat_to_call_repeats_the_question_and_carries_on(self):
        self.chat_until_protein_question()
        call = self.service.start_session("maria", "CALL")
        said = self.said_in(call)
        self.assertEqual(len(said), 1)
        self.assertIn("Carrying on from the chat", said[0])
        self.assertIn("limit protein", said[0])                 # the question she was waiting on
        self.assertNotIn("good to hear from you again", said[0])
        record = self.service.handle_message("maria", "no, never", "call")
        self.assertIn("protein_limit", record["conversation"]["answers"])   # answered the right question

    def test_call_to_chat_says_one_short_line(self):
        self.chat_until_protein_question()
        call = self.service.start_session("maria", "CALL")
        self.service.end_session("maria", call)
        chat = self.service.start_session("maria", "CHAT")
        said = self.said_in(chat)
        self.assertEqual(len(said), 1)
        self.assertNotIn("?", said[0])                            # the question is right above it

    def test_the_call_hello_repeats_only_her_question_not_her_chat_greeting(self):
        """From a real call: after "yo" in the chat, the call opened with "Hey, it's me! Okay, so where
        were we... Hey! Still here. Let's just do one easy..." (two hellos and a "where were we")."""
        chat = self.service.start_session("maria", "CHAT")
        self.service.start_check_in("maria", "chat")
        self.service.handle_message("maria", "yo", "chat")
        question = ("Hey! Still here. Let's just do one easy one: what's the last blood sugar number you "
                    "remember, and roughly when?")

        def sarah_asks(record):
            record["messages"][-1]["text"] = question
        self.service.store.update("maria", sarah_asks)
        self.service.end_session("maria", chat)
        call = self.service.start_session("maria", "CALL")
        said = self.said_in(call)
        self.assertEqual(said, ["Hi, it's Sarah! Carrying on from the chat.\n\nLet's just do one easy one: what's "
                                "the last blood sugar number you remember, and roughly when?"])

    def test_reopening_the_chat_again_and_again_adds_nothing(self):
        """BUG FIX: every time the chat was opened again, Sarah said "Picking up right here in the chat,
        no rush." again: going chat -> chat counted as a switch (and her own line kept it going)."""
        self.chat_until_protein_question()
        call = self.service.start_session("maria", "CALL")
        self.service.end_session("maria", call)
        for _ in range(4):
            chat = self.service.start_session("maria", "CHAT")
            self.service.end_session("maria", chat)
        record = self.service.store.load("maria")
        picking_up = [m for m in record["messages"] if m.get("kind") == "switch" and m["channel"] == "chat"]
        self.assertEqual(len(picking_up), 1)                     # once, after the call only
        self.assertEqual(record["messages"][-1]["id"], picking_up[0]["id"])
        # ...and nothing else piled up after it

    def test_reopening_the_chat_without_a_call_adds_nothing(self):
        self.chat_until_protein_question()
        count = len(self.service.store.load("maria")["messages"])
        for _ in range(3):
            chat = self.service.start_session("maria", "CHAT")
            self.service.end_session("maria", chat)
        record = self.service.store.load("maria")
        self.assertEqual(len(record["messages"]), count)
        self.assertFalse([m for m in record["messages"] if m.get("kind") == "switch"])

    def test_the_ai_sees_the_whole_conversation_and_knows_about_the_switch(self):
        from pillway.ai.brain import patient_context
        self.chat_until_protein_question()
        self.service.start_session("maria", "CALL")
        context = patient_context(self.service.store.load("maria"))
        texts = " ".join(m["text"] for m in context["recent_messages"])
        self.assertIn("i eat pretty well", texts)                 # said in the chat
        self.assertIn("SAME conversation", context["switched"])

    def test_switching_before_saying_anything_is_not_silent(self):
        chat = self.service.start_session("maria", "CHAT")
        self.service.start_check_in("maria", "chat")
        self.service.end_session("maria", chat)
        call = self.service.start_session("maria", "CALL")
        said = self.said_in(call)
        self.assertEqual(len(said), 1)
        self.assertIn("Is now a good time?", said[0])
        self.assertNotIn("Carrying on", said[0])

    def test_coming_back_much_later_is_a_new_visit(self):
        from datetime import datetime, timedelta
        self.chat_until_protein_question()
        old = (datetime.fromisoformat(self.service.store.load("maria")["sessions"][-1]["end"])
               - timedelta(hours=3)).isoformat()

        def age(record):
            record["sessions"][-1]["end"] = old
            for message in record["messages"]:
                message["time"] = old
        self.service.store.update("maria", age)
        call = self.service.start_session("maria", "CALL")
        self.assertIn("Want to finish our check-in?", self.said_in(call)[-1])
