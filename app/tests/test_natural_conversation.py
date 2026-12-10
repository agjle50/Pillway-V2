"""Natural conversation mode: the AI writes Sarah's whole reply, with code-side safety kept.

Uses a fake Gemini SDK (no internet, no key, no cost).
"""

import json
import time
import unittest
from types import SimpleNamespace

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ai.brain import Brain  # noqa: E402
from pillway.core.conversation_service import ConversationService  # noqa: E402

NO_FLAG = json.dumps({"is_concern": False, "tier": None, "reason": "", "ask_next": ""})


def talk(reply, **extra):
    data = {"reply": reply, "heard_as": "", "answered": [], "asking": None, "small_talk": False,
            "finished": False, "possible_issues": [], "summary_updates": [], "medication_question": False}
    data.update(extra)
    return json.dumps(data)


class FakeSDK:
    def __init__(self, conversation, memory="Patient A: likes hockey."):
        self.calls, self.conversation, self.memory = [], list(conversation), memory
        self.models = SimpleNamespace(generate_content=self.generate_content)

    def generate_content(self, model, contents, config):
        request = {"model": model, "system": config["system_instruction"], "contents": contents}
        self.calls.append(request)
        system = request["system"]
        if "second safety check" in system:
            text = NO_FLAG
        elif "compact memory" in system:
            text = json.dumps({"memory": self.memory})
        elif "How this conversation works" in system:
            text = self.conversation.pop(0)
        else:  # scripted fallback paragraph
            text = json.dumps({"advice": "Thanks for telling me that, Patient A.", "possible_issues": [],
                               "summary_updates": []})
        return SimpleNamespace(text=text)


def natural_service(sdk, ready=True):
    settings = use_temp_settings(demo_mode=False)
    settings.api_key = "AIza-test-key-1234"
    settings.ai.conversation_style = "natural"
    brain = Brain()
    brain.client._sdk = sdk
    service = ConversationService(brain=brain)
    service.accept_consent("maria")
    service.handle_message("maria", "hi")          # scripted greeting + "is now a good time?"
    if ready:          # they said yes to the check-in (the "ready" step itself is tested on its own)
        service.store.update("maria", lambda r: r["conversation"].update(stage="changes"))
    return service


class NaturalConversationTests(unittest.TestCase):
    def test_small_talk_gets_a_real_reply_and_no_canned_question(self):
        sdk = FakeSDK([talk("Oh nice, a Leafs fan! Did you watch the whole game, Patient A?", small_talk=True)])
        service = natural_service(sdk)
        record = service.handle_message("maria", "the leafs won last night!")
        last = record["messages"][-1]
        self.assertEqual(last["source"], "ai")
        self.assertEqual(last["text"], "Oh nice, a Leafs fan! Did you watch the whole game, Maria?")
        self.assertEqual(record["conversation"]["stage"], "changes")   # nothing skipped

    def test_answers_are_recorded_and_the_next_question_is_the_ais_own_words(self):
        sdk = FakeSDK([
            talk("Good to hear nothing's changed. So, how do you feel about what you eat day to day?",
                 answered=[{"id": "changes", "value": "no"}], asking="diet"),
            talk("That's a solid routine. Has a doctor ever asked you to cut back on protein?",
                 answered=[{"id": "diet", "value": "pretty well"}], asking="protein_limit"),
        ])
        service = natural_service(sdk)
        record = service.handle_message("maria", "nope nothing new")
        self.assertEqual(record["conversation"]["stage"], "questions")
        record = service.handle_message("maria", "I eat pretty well honestly")
        self.assertIn("diet", record["conversation"]["answers"])
        self.assertEqual(record["conversation"]["question_index"], 1)          # protein_limit next
        last = record["messages"][-1]
        self.assertTrue(last["text"].startswith("That's a solid routine."))
        self.assertTrue(last["quick"])                                         # chips for the question asked

    def test_a_corrected_transcript_still_triggers_the_urgent_safety_flag(self):
        sdk = FakeSDK([talk("Thanks for telling me.",
                            heard_as="the sore on my heel won't heal and my toes are numb")])
        service = natural_service(sdk)
        record = service.handle_message("maria", "the soar on my heal wont heel and my tows are num", channel="call")
        self.assertTrue(any(flag["tier"] == 1 for flag in record["flags"]))
        self.assertEqual(record["messages"][-1]["about_tier"], 1)               # urgent reply from code

    def test_unsafe_reply_falls_back_to_the_scripted_path(self):
        sdk = FakeSDK([talk("You should stop taking your metformin for a few days.")])
        service = natural_service(sdk)
        record = service.handle_message("maria", "I feel dizzy sometimes")
        self.assertNotIn("stop taking", record["messages"][-1]["text"])

    def test_memory_is_updated_in_the_background(self):
        sdk = FakeSDK([talk("Ha, love that.", small_talk=True)], memory="Patient A: big hockey fan.")
        service = natural_service(sdk)
        service.handle_message("maria", "the leafs won!")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not service.store.load("maria").get("memory"):
            time.sleep(0.05)
        self.assertEqual(service.store.load("maria")["memory"]["text"], "Patient A: big hockey fan.")
        prompt = next(c for c in sdk.calls if "compact memory" in c["system"])
        self.assertNotIn("Rossi", json.dumps(prompt))                          # de-identified

    def test_memory_is_sent_before_the_reply(self):
        sdk = FakeSDK([talk("Hi again!"), talk("Sure thing.")], memory="Patient A: granddaughter Lily, 6.")
        service = natural_service(sdk)
        service.handle_message("maria", "hello")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not service.store.load("maria").get("memory"):
            time.sleep(0.05)
        service.handle_message("maria", "ok")
        convo_calls = [c for c in sdk.calls if "How this conversation works" in c["system"]]
        self.assertIn("granddaughter Lily", convo_calls[-1]["contents"])


class WorkflowTests(unittest.TestCase):
    def test_questionnaire_answers_and_session_type_reach_the_ai(self):
        sdk = FakeSDK([talk("Hi!")])
        service = natural_service(sdk)
        service.handle_message("maria", "hello")
        sent = next(c for c in sdk.calls if "How this conversation works" in c["system"])["contents"]
        self.assertIn("already_in_questionnaire", sent)
        self.assertIn("weight_kg", sent)
        self.assertIn("first consultation", sent)

    def test_off_topic_turns_are_counted_and_reset(self):
        sdk = FakeSDK([talk("Ha!", small_talk=True), talk("Sure!", small_talk=True),
                       talk("Back to you: how are meals going?", asking="diet")])
        service = natural_service(sdk)
        service.handle_message("maria", "the leafs won")
        record = service.handle_message("maria", "and the raptors too")
        self.assertEqual(record["conversation"]["off_topic_turns"], 2)
        record = service.handle_message("maria", "ok ok")
        self.assertEqual(record["conversation"]["off_topic_turns"], 0)

    def test_monthly_follow_up_covers_one_topic_and_logs_it_for_the_pharmacist(self):
        sdk = FakeSDK([
            # she asks first and waits (see test_topic_permission.py)
            talk("Hi! Mind if I ask a couple of quick things about fibre this month?", asking="topic_permission"),
            talk("Great. What's a usual breakfast for you?", asking="fibre_now",
                 answered=[{"id": "topic_permission", "value": "yes"}]),
            talk("Oats are great. Do you eat beans or lentils most weeks?",
                 answered=[{"id": "fibre_now", "value": "toast and coffee"}], asking="fibre_foods"),
            talk("Love that plan. Talk soon!", answered=[{"id": "fibre_foods", "value": "rarely"},
                                                          {"id": "fibre_step", "value": "oats 3 mornings a week"}],
                 finished=True),
        ])
        service = natural_service(sdk)
        service.store.update("maria", lambda r: r["conversation"].update(stage="done"))
        service.handle_message("maria", "hi sarah")
        sent = [c for c in sdk.calls if "How this conversation works" in c["system"]][-1]["contents"]
        self.assertIn("monthly follow-up", sent)
        self.assertIn("Fibre", sent)
        service.handle_message("maria", "sure")
        service.handle_message("maria", "toast and coffee usually")
        record = service.handle_message("maria", "not really, but I could try oats")
        self.assertEqual(record["follow_up"]["done"][0]["id"], "fibre")
        self.assertTrue(any("Follow-up (Fibre)" in u["text"] for u in record["summary_updates"]))
        self.assertIsNone(record["follow_up"]["current"])


if __name__ == "__main__":
    unittest.main()


class GuidanceFirstTests(unittest.TestCase):
    def test_medication_questions_get_general_info_then_always_reach_the_pharmacist(self):
        import json
        reply = {"reply": "Metformin is usually taken with meals, and many people find that easier on the stomach. "
                          "What time of day suits you best depends on your plan.",
                 "heard_as": "", "answered": [], "asking": None, "small_talk": False, "finished": False,
                 "possible_issues": [], "summary_updates": [], "medication_question": False}
        service = natural_service(FakeSDK([json.dumps(reply)]))
        record = service.handle_message("maria", "Can I take my metformin at night instead?")
        last = record["messages"][-1]["text"]
        self.assertIn("usually taken with meals", last)                    # general guidance first
        self.assertIn("great question for your pharmacist", last)         # then the hand-off
        self.assertTrue(any("Medication question" in r["reason"] for r in record["pharmacist_requests"]))

    def test_a_promise_to_tell_the_pharmacist_is_always_kept(self):
        import json
        reply = {"reply": "That can be common at first. I've let your pharmacist know so they can check.",
                 "heard_as": "", "answered": [], "asking": None, "small_talk": False, "finished": False,
                 "possible_issues": [], "summary_updates": [], "medication_question": False}
        service = natural_service(FakeSDK([json.dumps(reply)]))
        record = service.handle_message("maria", "I've been a bit tired after lunch")
        self.assertTrue(record["pharmacist_requests"])


class NonAnswerSafetyNetTests(unittest.TestCase):
    """From a real call: Sarah asked a question, the patient said "Okay." and the AI didn't report an
    answer. The safety net used to save "Okay." as the answer, so the question was never asked again."""

    def ask_diet_then(self, said, **ai):
        sdk = FakeSDK([
            talk("Nothing new, got it. How do you feel about what you eat day to day?",
                 answered=[{"id": "changes", "value": "no"}], asking="diet"),
            talk("Sure. So, food: how's it been going?", **ai),
        ])
        service = natural_service(sdk)
        service.handle_message("maria", "nope nothing new")
        return service.handle_message("maria", said)

    def test_okay_is_not_an_answer(self):
        record = self.ask_diet_then("Okay.")
        self.assertNotIn("diet", record["conversation"]["answers"])

    def test_a_question_back_is_not_an_answer(self):
        record = self.ask_diet_then("Wait, do you mean like snacks too?")
        self.assertNotIn("diet", record["conversation"]["answers"])

    def test_the_ai_asking_again_keeps_it_open(self):
        record = self.ask_diet_then("the leafs won", asking="diet")
        self.assertNotIn("diet", record["conversation"]["answers"])

    def test_a_real_short_answer_still_counts(self):
        record = self.ask_diet_then("pretty good honestly")
        self.assertEqual(record["conversation"]["answers"]["diet"]["text"], "pretty good honestly")


    def test_a_hello_while_sarah_asks_to_resume_is_not_an_answer(self):
        """From a real call: the check-in was paused at the protein question, Sarah asked "want to
        finish our check-in?" and the patient said "Hey." The safety net saved "Hey." as the
        protein answer. While she is only asking if now is a good time, nothing is an answer."""
        sdk = FakeSDK([talk("Hey hey. You up for finishing the check-in? It's only a few minutes.")])
        service = natural_service(sdk)
        service.store.update("maria", lambda r: r["conversation"].update(
            stage="ready", last_asking="protein_limit", ready_resume="questions"))
        record = service.handle_message("maria", "Hey.")
        self.assertNotIn("protein_limit", record["conversation"]["answers"])
        self.assertEqual(record["conversation"]["stage"], "ready")


class ReadyFirstTests(unittest.TestCase):
    """Sarah asks if now is a good time before the check-in, and only a yes starts it."""

    def test_yes_starts_the_check_in(self):
        sdk = FakeSDK([talk("Glad you're feeling good! Okay, easy one first: anything new since we last talked?",
                            answered=[{"id": "ready", "value": "yes"}], asking="changes")])
        service = natural_service(sdk, ready=False)
        self.assertEqual(service.store.load("maria")["conversation"]["stage"], "ready")
        record = service.handle_message("maria", "I'm good thanks, sure go ahead")
        self.assertEqual(record["conversation"]["stage"], "changes")

    def test_not_now_keeps_it_waiting(self):
        sdk = FakeSDK([talk("No worries at all, we'll do it another time. Take care!")])
        service = natural_service(sdk, ready=False)
        record = service.handle_message("maria", "not right now, I'm busy")
        self.assertEqual(record["conversation"]["stage"], "ready")
        self.assertEqual(record["conversation"]["answers"], {})

    def test_the_ai_is_told_to_ask_first(self):
        sdk = FakeSDK([talk("Sure thing.", answered=[{"id": "ready", "value": "yes"}])])
        service = natural_service(sdk, ready=False)
        service.handle_message("maria", "sure")
        sent = json.dumps(sdk.calls[-1]["contents"])
        self.assertIn('\\"ready\\"', sent)
