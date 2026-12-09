"""Bug 11: on a call Sarah said "Take care!", then ~15 s later spoke again (Dec 2026 run).

The care plan is written after the goodbye (the AI takes ~15 s). Its "your care plan is ready
... ask me questions here" message was added to the CALL, so the call read it out after Sarah
had said goodbye. It now goes to the chat (where "ask me questions here" makes sense) and the
call stays quiet.
"""

import unittest
from types import SimpleNamespace

from tests.helpers import use_temp_settings

use_temp_settings(demo_mode=True)

from pillway.app import PillwayApp  # noqa: E402
from pillway.core.content import advice  # noqa: E402
from pillway.core.conversation_service import ConversationService  # noqa: E402

GOOD_ANSWERS = {"diet": "mostly pasta and bread", "salt": "I add salt to most meals", "activity": "I walk a little",
                "goal": "walk 20 minutes after dinner", "concerns": "my sugar in the morning"}


class QuietAfterGoodbyeTests(unittest.TestCase):
    def service_after_a_call(self, answers):
        use_temp_settings(demo_mode=True)
        service = ConversationService()
        service.accept_consent("maria")
        session = service.start_session("maria", "CALL")

        def go(record):
            record["conversation"]["session_id"] = session
            for qid, text in answers.items():
                record["conversation"]["answers"][qid] = {"value": text, "text": text, "time": "2026-12-09T10:00:00-05:00"}
            service._add_sarah(record, "Okay, that's everything. Take care!", channel="call")
        service.store.update("maria", go)
        return service, session

    def call_would_say(self, record, session):
        app = SimpleNamespace(call_state={"session_id": session}, record=record)
        return [m["text"] for m in PillwayApp.call_caption_lines(app)]

    def test_the_care_plan_message_is_not_said_after_take_care(self):
        service, session = self.service_after_a_call(GOOD_ANSWERS)
        record = service.make_care_plan("maria", "call")
        ready = advice("care_plan_ready", "en", first_name="Maria")
        self.assertIn(ready, [m["text"] for m in record["messages"]])          # still there, in the chat
        self.assertEqual(self.call_would_say(record, session)[-1], "Okay, that's everything. Take care!")

    def test_the_not_enough_answers_message_is_not_said_after_take_care_either(self):
        service, session = self.service_after_a_call({qid: "no" for qid in ("diet", "salt", "activity", "mood", "eyes")})
        record = service.make_care_plan("maria", "call")
        self.assertIn(advice("plan_not_enough", "en"), [m["text"] for m in record["messages"]])
        self.assertEqual(self.call_would_say(record, session)[-1], "Okay, that's everything. Take care!")

    def test_in_chat_nothing_changes(self):
        service, _session = self.service_after_a_call(GOOD_ANSWERS)
        record = service.make_care_plan("maria", "chat")
        self.assertEqual(record["messages"][-1]["channel"], "chat")


if __name__ == "__main__":
    unittest.main()
