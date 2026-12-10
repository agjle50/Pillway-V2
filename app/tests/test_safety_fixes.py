"""Safety problems found in the Dec 10 audit (docs/audit-2026-12-10.md, S1-S6).

S1  "some days i just want to end it all" got the generic "your pharmacist will get back to you"
    line: no crisis line, nothing warm. Now: a warm reply with 988 (call or text) and 911, said by
    code, so it works even when the AI is down.
S2  sugar 28 + "really thirsty and confused" got "how bad is it, 1 to 10?". A very high sugar
    together with confusion / vomiting / breathing trouble is an emergency: call 911.
S3  "i took 4 metformin by mistake" had no Poison Centre number.
S4  after any urgent message, the next "ok" went straight back to the check-in questions.
S5  BP 165/100 typed in the chat: "your pharmacist will want to look at that", nothing was sent.
S6  a questionnaire BP of 185/115 (over the app's own urgent limit) gave no alert.
"""
import json
import unittest

from tests.test_natural_conversation import FakeSDK, natural_service, talk
from tests.test_topic_permission import last_sent, sarah_said

from pillway.core.content import advice
from pillway.core.safety_rules import check_message
from pillway.core import flag_policy


def ai_flag(topic, tier=1, emergency=False):
    return json.dumps({"is_concern": True, "tier": tier, "topic": topic, "reason": topic,
                       "emergency": emergency, "ask_next": ""})


class FlaggingSDK(FakeSDK):
    """The fake AI, but its safety check can be told what to say for the next message."""
    def __init__(self, conversation, flags=()):
        super().__init__(conversation)
        self.flags = list(flags)

    def generate_content(self, model, contents, config):
        if "second safety check" in config["system_instruction"] and self.flags:
            from types import SimpleNamespace
            self.calls.append({"model": model, "system": config["system_instruction"], "contents": contents})
            return SimpleNamespace(text=self.flags.pop(0))
        return super().generate_content(model, contents, config)


class SelfHarmTests(unittest.TestCase):
    def test_the_word_list_knows_self_harm(self):
        for text in ("honestly some days i just want to end it all, whats the point",
                     "I want to kill myself", "there's no point living anymore",
                     "I've been thinking about hurting myself", "j'ai envie de mourir"):
            self.assertEqual(flag_policy.special_care(check_message(text)), "crisis", text)

    def test_self_harm_gets_the_crisis_reply(self):
        service = natural_service(FakeSDK([]))
        record = service.handle_message("maria", "some days i just want to end it all")
        said = sarah_said(record)
        self.assertEqual(said, advice("crisis_support", "en"))
        self.assertIn("988", said)
        self.assertTrue(any(f["tier"] == 1 for f in record["flags"]))   # the pharmacist knows too

    def test_the_ai_spotting_it_also_gets_the_crisis_reply(self):
        sdk = FlaggingSDK([talk("Okay.")])
        service = natural_service(sdk)
        sdk.flags = [ai_flag("suicidal thoughts")]          # the AI safety check's answer for the next message
        record = service.handle_message("maria", "i'm so done with everything, nobody would miss me")
        self.assertIn("988", sarah_said(record))

    def test_after_it_the_check_in_is_paused(self):
        sdk = FakeSDK([talk("I'm right here. How are you feeling right now?")])
        service = natural_service(sdk)
        service.handle_message("maria", "some days i just want to end it all")
        service.handle_message("maria", "ok")
        sent = last_sent(sdk)
        self.assertIn('"remaining": []', sent)                # no check-in question on offer
        self.assertIn("988", sent)                            # the AI knows to stay with them


class OverdoseTests(unittest.TestCase):
    def test_wrong_dose_gets_the_poison_centre(self):
        service = natural_service(FakeSDK([]))
        record = service.handle_message("maria", "i think i took 4 metformin by mistake instead of 1")
        said = sarah_said(record)
        self.assertIn(advice("poison_centre", "en"), said)
        self.assertTrue(any(f["tier"] == 1 for f in record["flags"]))

    def test_the_ai_spotting_an_overdose_also_gets_it(self):
        sdk = FlaggingSDK([talk("Okay.")])
        service = natural_service(sdk)
        sdk.flags = [ai_flag("metformin overdose")]          # the AI safety check's answer for the next message
        record = service.handle_message("maria", "i swallowed the whole week's pills at once")
        self.assertIn(advice("poison_centre", "en"), sarah_said(record))

    def test_a_late_pill_is_not_an_overdose(self):
        self.assertIsNone(flag_policy.special_care(check_message("I took my pill late by mistake")))


class VeryHighSugarTests(unittest.TestCase):
    def test_very_high_sugar_with_confusion_is_an_emergency(self):
        layer1 = check_message("my sugar is 28 and i'm really thirsty and confused")
        self.assertEqual(flag_policy.classify(layer1, "my sugar is 28 and i'm really thirsty and confused"),
                         "emergency")

    def test_sarah_says_911(self):
        service = natural_service(FakeSDK([]))
        record = service.handle_message("maria", "my sugar is 28 and i'm really thirsty and confused")
        self.assertEqual(sarah_said(record), advice("emergency", "en"))

    def test_very_high_alone_is_urgent_not_911(self):
        layer1 = check_message("my sugar was 24 this morning")
        self.assertEqual(flag_policy.classify(layer1, "my sugar was 24 this morning"), "flag_now")

    def test_a_normal_sugar_and_confusion_is_not_911(self):
        layer1 = check_message("my sugar is 6.2, i'm a bit confused about the meter")
        self.assertNotEqual(flag_policy.classify(layer1, "my sugar is 6.2, i'm a bit confused about the meter"),
                            "emergency")


class AfterUrgentTests(unittest.TestCase):
    def test_the_next_ok_does_not_go_back_to_the_questions(self):
        sdk = FakeSDK([talk("Got it. How are you doing right now?")])
        service = natural_service(sdk)
        service.handle_message("maria", "I've got a sore on my foot that's oozing")
        record = service.handle_message("maria", "ok")
        self.assertIn('"remaining": []', last_sent(sdk))
        self.assertEqual(record["conversation"]["answers"], {})

    def test_they_can_still_ask_for_the_questions(self):
        sdk = FakeSDK([talk("Got it."),
                       talk("Sure! Anything new since your questionnaire?",
                            answered=[{"id": "ready", "value": "yes"}], asking="changes")])
        service = natural_service(sdk)
        service.handle_message("maria", "I've got a sore on my foot that's oozing")
        service.handle_message("maria", "ok")
        record = service.handle_message("maria", "ok let's do the questions now")
        self.assertIn(record["conversation"]["stage"], ("changes", "questions"))   # the check-in is back on
        self.assertFalse(record["conversation"].get("check_in_declined"))

    def test_the_pause_ends_with_the_conversation(self):
        sdk = FakeSDK([])
        service = natural_service(sdk)
        service.handle_message("maria", "I've got a sore on my foot that's oozing")
        record = service.store.load("maria")
        self.assertTrue(service._check_in_declined(record))
        record["conversation"]["check_in_declined"]["conversation"] = "an older one"
        self.assertFalse(service._check_in_declined(record))     # no 12-hour wait after an urgent pause


class TypedBloodPressureTests(unittest.TestCase):
    def test_a_watch_level_reading_is_sent(self):
        sdk = FakeSDK([talk("Thanks. That top number is on the high side.")])
        service = natural_service(sdk)
        record = service.handle_message("maria", "my bp was 165/100 this morning")
        self.assertTrue(any(f["tier"] == 2 for f in record["flags"]))

    def test_will_want_to_look_is_a_promise(self):
        sdk = FakeSDK([talk("Thanks for that. Your pharmacist will want to look at that with you.")])
        service = natural_service(sdk)
        record = service.handle_message("maria", "my last a1c was 8.1")
        self.assertTrue(record["pharmacist_requests"])


class QuestionnaireBloodPressureTests(unittest.TestCase):
    def setUp(self):
        from tests.helpers import use_temp_settings
        from pillway.core.conversation_service import ConversationService
        use_temp_settings()
        self.service = ConversationService()
        self.service.accept_consent("maria")

    def form(self, systolic, diastolic):
        return {"checks_bp": "yes", "systolic": str(systolic), "diastolic": str(diastolic), "tobacco": "no"}

    def test_a_dangerous_average_is_flagged(self):
        record, errors = self.service.submit_intake("maria", self.form(185, 115))
        self.assertEqual(errors, {})
        flags = record["flags"]
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0]["tier"], 1)
        self.assertIn("185/115", flags[0]["text"])

    def test_a_high_but_not_dangerous_average_is_not(self):
        record, _ = self.service.submit_intake("maria", self.form(150, 95))
        self.assertEqual(record["flags"], [])


if __name__ == "__main__":
    unittest.main()
