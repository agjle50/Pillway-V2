"""Bug 10: a low blood sugar got "check your sugar", never "take fast sugar now" (Dec 2026 run).

"my sugar was 2.8 this morning and I felt shaky" was flagged urgent, but Sarah only asked "Can you
check your blood sugar right now? What is the number?" (the patient had just said it). A low needs
treating straight away: the usual "rule of 15" (Diabetes Canada) is 15 g of fast sugar, then
check again in 15 minutes.
"""

import unittest

from tests.helpers import use_temp_settings

use_temp_settings()

from config import get_settings  # noqa: E402
from pillway.core import flagging, reply_builder  # noqa: E402
from pillway.core.content import advice  # noqa: E402
from pillway.core.safety_rules import check_message  # noqa: E402

MARIA = {"language": "en", "profile": {"first_name": "Maria"}}


def urgent_reply(text, lang="en"):
    layer1 = check_message(text)
    decision = flagging.decide(layer1, None, "ok")
    return reply_builder.build_tier1(dict(MARIA, language=lang), decision)[0]


class LowSugarFirstAidTests(unittest.TestCase):
    def tearDown(self):
        use_temp_settings()

    def test_a_low_reading_gets_fast_sugar_advice_and_no_what_is_the_number(self):
        reply = urgent_reply("my sugar was 2.8 this morning and I felt shaky")
        self.assertIn(advice("low_sugar_first_aid", "en"), reply)
        self.assertNotIn("What is the number", reply)
        self.assertIn("911", reply)                         # still there for if it gets worse

    def test_low_sugar_words_without_a_number_get_the_advice_and_the_question(self):
        reply = urgent_reply("I'm all shaky and sweaty, I think my sugar is low")
        self.assertIn(advice("low_sugar_first_aid", "en"), reply)
        self.assertIn("Can you check your blood sugar right now?", reply)

    def test_in_french_too(self):
        self.assertIn(advice("low_sugar_first_aid", "fr"), urgent_reply("ma glycémie était à 2,8 ce matin", "fr"))

    def test_not_for_a_high_sugar_or_other_urgent_things(self):
        for text in ("my sugar was 25 this morning", "I have a sore on my foot that won't heal",
                     "my blood pressure was 190/125"):
            with self.subTest(text=text):
                self.assertNotIn("15 g", urgent_reply(text))

    def test_it_can_be_switched_off(self):
        get_settings().safety.low_sugar_first_aid = False
        self.assertNotIn(advice("low_sugar_first_aid", "en"), urgent_reply("my sugar was 2.8 and I felt shaky"))

    def test_the_real_chat_says_it(self):
        from pillway.core.conversation_service import ConversationService
        use_temp_settings(demo_mode=True)
        service = ConversationService()
        service.accept_consent("maria")
        service.handle_message("maria", "hi")
        record = service.handle_message("maria", "my sugar was 2.8 this morning and I felt shaky")
        last = [m for m in record["messages"] if m["role"] == "sarah"][-1]["text"]
        self.assertIn("15 g", last)


if __name__ == "__main__":
    unittest.main()
