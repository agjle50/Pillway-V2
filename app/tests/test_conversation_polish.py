"""Conversation problems found in the Dec 10 audit (docs/audit-2026-12-10.md, C1-C5)."""
import unittest

from tests.test_natural_conversation import FakeSDK, natural_service, talk
from tests.test_topic_permission import last_sent

from pillway.core.conversation_service import ConversationService


class SwitchLanguageTests(unittest.TestCase):
    """C5: "Can I continue in French?" got "I can only keep going in English here"."""

    def test_asking_for_french_switches_to_french(self):
        sdk = FakeSDK([talk("Bien sûr! On continue en français.")])
        service = natural_service(sdk)
        record = service.handle_message("maria", "Can I continue in French?")
        self.assertEqual(record["language"], "fr")
        self.assertIn("Canadian FRENCH", last_sent(sdk))      # this very reply is in French

    def test_and_back_to_english(self):
        sdk = FakeSDK([talk("Bien sûr!"), talk("Sure, English it is.")])
        service = natural_service(sdk)
        service.handle_message("maria", "on peut parler en français?")
        record = service.handle_message("maria", "actually can we switch back to English")
        self.assertEqual(record["language"], "en")

    def test_a_word_in_french_is_not_a_switch(self):
        for text in ("what's metformin in French?", "my neighbour is French", "I took French in school"):
            self.assertIsNone(ConversationService.asked_for_language(text), text)

    def test_the_wordings(self):
        for text in ("Can I continue in French?", "could we do this in french please", "switch to French",
                     "parlons français", "en français s'il vous plaît", "je préfère parler français"):
            self.assertEqual(ConversationService.asked_for_language(text), "fr", text)
        for text in ("can we speak English", "in English please", "switch back to english"):
            self.assertEqual(ConversationService.asked_for_language(text), "en", text)


class EverydayTirednessTests(unittest.TestCase):
    """C3: "by the time I get home from my shift I'm exhausted" got "how bad, 1 to 10?" on a call."""

    def setUp(self):
        from tests.helpers import use_temp_settings
        use_temp_settings()

    def test_tired_with_an_everyday_reason_is_not_a_symptom(self):
        from pillway.core.safety_rules import check_message
        for text in ("I work long shifts and by the time I get home I'm exhausted",
                     "I'm drained after work most days", "exhausted, the kids were up all night"):
            self.assertNotIn(check_message(text).tier, (1, 2), text)

    def test_unusual_tiredness_still_is(self):
        from pillway.core.safety_rules import check_message
        for text in ("I've been exhausted for weeks", "I feel weak and dizzy", "no energy at all lately"):
            self.assertEqual(check_message(text).tier, 2, text)


class RepeatedQuestionTests(unittest.TestCase):
    """C1: "Anything else on your mind?" on every reply (4 times in a row on a call). C2: the same
    question twice in a row ("any beans, lentils, oats?")."""

    def said(self, *replies):
        sdk = FakeSDK([talk(r) for r in replies])
        service = natural_service(sdk)
        service.store.update("maria", lambda r: r["conversation"].update(stage="done"))
        record = None
        for patient in ("no thanks", "I eat a lot of pasta", "not really", "sure thing")[:len(replies)]:
            record = service.handle_message("maria", patient)
        return [m["text"] for m in record["messages"] if m["role"] == "sarah"][-len(replies):]

    def test_anything_else_is_asked_once(self):
        texts = self.said("No problem at all. Anything else on your mind?",
                          "Alright. Anything else on your mind today?",
                          "Okay then! Anything else I can help with?")
        self.assertIn("Anything else on your mind?", texts[0])
        self.assertEqual(texts[1], "Alright.")
        self.assertEqual(texts[2], "Okay then!")

    def test_the_same_question_twice_in_a_row_is_dropped(self):
        texts = self.said("Fibre helps a lot. Do you eat beans, lentils or oats?",
                          "Totally. Do you eat any beans, lentils or oats?")
        self.assertEqual(texts[1], "Totally.")

    def test_a_reply_that_is_only_the_question_stays(self):
        texts = self.said("Anything else on your mind?", "Anything else on your mind?")
        self.assertEqual(texts[1], "Anything else on your mind?")   # never an empty reply

    def test_after_sorry_what_she_may_ask_again(self):
        sdk = FakeSDK([talk("Fibre helps. Do you eat beans, lentils or oats?"),
                       talk("No worries! Do you eat beans, lentils or oats?")])
        service = natural_service(sdk)
        service.handle_message("maria", "I eat a lot of pasta")
        record = service.handle_message("maria", "sorry, what?")
        self.assertEqual(record["messages"][-1]["text"], "No worries! Do you eat beans, lentils or oats?")

    def test_a_new_question_stays(self):
        texts = self.said("Do you eat beans, lentils or oats?", "Nice. How about walks after dinner?")
        self.assertEqual(texts[1], "Nice. How about walks after dinner?")


class PharmacistOnceTests(unittest.TestCase):
    """S7: the pharmacist line was said twice in one reply."""

    def test_the_pharmacist_line_is_said_once(self):
        from tests.helpers import use_temp_settings
        from pillway.core import reply_builder
        use_temp_settings()
        record = {"language": "en", "profile": {"first_name": "Maria"}}
        plan = {"stage_before": "questions", "updates": [], "next_question": None,
                "side_effects": [{"symptom": "nausea", "medication": "Metformin"}]}
        reply, _, _ = reply_builder.build(record, plan, {"advice": "", "medication_question": True})
        self.assertEqual(reply.lower().count("pharmacist"), 1, reply)


class LanguageBackTests(unittest.TestCase):
    """Live check: "actually english is easier sorry" got "je continue en français"."""

    def test_easier_in_a_language_switches(self):
        from pillway.core.conversation_service import ConversationService
        ask = ConversationService.asked_for_language
        self.assertEqual(ask("actually english is easier sorry"), "en")
        self.assertEqual(ask("English would be better"), "en")
        self.assertEqual(ask("l'anglais, c'est plus facile"), "en")
        self.assertEqual(ask("le français c'est plus simple pour moi"), "fr")
        self.assertIsNone(ask("my english teacher said hi"))


if __name__ == "__main__":
    unittest.main()
