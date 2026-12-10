"""Two things the owner hit on a call (Dec 10):

1. Sarah finished the check-in ("Take care of yourself"), Maria said "Okay.", and Sarah started a
   brand-new fibre session in the same call. A monthly topic belongs to a LATER conversation; right
   after the goodbye she only answers what they say, or says bye.
2. "Mind if I ask you a couple of quick things about fibre? ... What does a normal breakfast look
   like?" She asked permission and the first question in one breath. Now she asks, and WAITS. A no
   (or a change of subject) means she lets it go, and only offers again later if the conversation
   comes round to it, a few replies on ([check_ins] topic_reoffer_after_messages, topic_max_offers).
"""
import json
import unittest

from tests.test_natural_conversation import FakeSDK, natural_service, talk

from config import get_settings


def last_sent(sdk):
    return [c for c in sdk.calls if "How this conversation works" in c["system"]][-1]["contents"]


def sarah_said(record):
    return [m["text"] for m in record["messages"] if m["role"] == "sarah"][-1]


def finished_check_in(service, same_conversation):
    """The check-in is done. Same conversation = the goodbye was just said, in this very call."""
    def change(record):
        record["conversation"]["stage"] = "done"
        record["sessions"].append({"id": "ses-now", "kind": "CALL", "start": "2026-12-10T00:19:00", "end": None})
        record["conversation"]["session_id"] = "ses-now"
        record["conversation"]["done_session"] = "ses-now" if same_conversation else "ses-earlier"
    service.store.update("maria", change)


class AfterTheGoodbyeTests(unittest.TestCase):
    def test_okay_after_the_goodbye_starts_no_new_topic(self):
        sdk = FakeSDK([talk("Bye for now, Maria!")])
        service = natural_service(sdk)
        finished_check_in(service, same_conversation=True)
        record = service.handle_message("maria", "Okay.")
        sent = last_sent(sdk)
        self.assertNotIn("monthly follow-up", sent)
        self.assertNotIn("fibre_now", sent)
        self.assertIn("just said goodbye", sent)
        self.assertIsNone(record.get("follow_up", {}).get("current"))

    def test_a_later_conversation_does_get_the_monthly_topic(self):
        sdk = FakeSDK([talk("Hi Maria! Mind if I ask a couple of quick things about fibre today?",
                            asking="topic_permission")])
        service = natural_service(sdk)
        finished_check_in(service, same_conversation=False)
        service.handle_message("maria", "hi sarah")
        self.assertIn("monthly follow-up", last_sent(sdk))


class AskFirstTests(unittest.TestCase):
    def setUp(self):
        self.sdk = FakeSDK([])
        self.service = natural_service(self.sdk)
        finished_check_in(self.service, same_conversation=False)

    def say(self, patient, reply, **extra):
        self.sdk.conversation.append(talk(reply, **extra))
        return self.service.handle_message("maria", patient)

    def test_before_a_yes_she_only_asks_permission(self):
        self.say("hi sarah", "Hey Maria!")
        sent = last_sent(self.sdk)
        self.assertIn("topic_permission", sent)
        self.assertNotIn("fibre_now", sent)            # the topic's questions aren't even offered yet

    def test_permission_and_a_topic_question_in_one_breath_is_cut_to_the_permission(self):
        record = self.say("hi sarah", "Alright, mind if I ask you a couple of quick things about fibre? It's good "
                          "for keeping your blood sugar steady.\n\nWhat does a normal breakfast look like for you?",
                          asking="topic_permission")
        said = sarah_said(record)
        self.assertIn("about fibre?", said)
        self.assertIn("blood sugar steady.", said)
        self.assertNotIn("breakfast", said)
        self.assertEqual(record["follow_up"]["permission"]["status"], "asked")

    def test_yes_opens_the_topic(self):
        self.say("hi sarah", "Mind if I ask a couple of quick things about fibre?", asking="topic_permission")
        record = self.say("sure", "Great. What does a usual breakfast look like?", asking="fibre_now",
                          answered=[{"id": "topic_permission", "value": "yes"}])
        self.assertEqual(record["follow_up"]["permission"]["status"], "yes")
        self.assertIn("fibre_now", last_sent(self.sdk))

    def test_no_means_she_lets_it_go(self):
        self.say("hi sarah", "Mind if I ask a couple of quick things about fibre?", asking="topic_permission")
        record = self.say("not today", "No problem at all. How's your week been?")
        self.assertEqual(record["follow_up"]["permission"]["status"], "no")
        record = self.say("busy, work stuff", "Sounds like a lot.")
        sent = last_sent(self.sdk)
        self.assertNotIn("fibre_now", sent)
        self.assertNotIn('"id": "topic_permission"', sent)       # not offered again straight away
        self.assertIn("said not now", sent)

    def test_changing_the_subject_counts_as_not_now(self):
        self.say("hi sarah", "Mind if I ask a couple of quick things about fibre?", asking="topic_permission")
        record = self.say("my knee has been sore", "Oh no, sorry about your knee. Since when?")
        self.assertEqual(record["follow_up"]["permission"]["status"], "no")

    def test_she_may_offer_again_later_but_not_forever(self):
        call = get_settings().check_ins
        after, most = call.topic_reoffer_after_messages, call.topic_max_offers
        self.say("hi sarah", "Mind if I ask a couple of quick things about fibre?", asking="topic_permission")
        self.say("no thanks", "No worries.")
        for n in range(after // 2 + 1):
            self.say(f"chat {n}", "Ha, fair enough.")
        self.assertIn('"id": "topic_permission"', last_sent(self.sdk))      # she MAY offer again now
        for _ in range(most - 1):
            self.say("hmm", "Would you be up for a few fibre questions now?", asking="topic_permission")
            self.say("nah", "All good.")
            for n in range(after // 2 + 1):
                self.say(f"more {n}", "Ha.")
        self.assertNotIn('"id": "topic_permission"', last_sent(self.sdk))   # offered enough: let it go


class CarePlanMentionTests(unittest.TestCase):
    def test_the_goodbye_always_says_where_the_plan_will_be(self):
        sdk = FakeSDK([])
        service = natural_service(sdk)

        def all_answered(record):
            from pillway.core.conversation_flow import question_list
            for q in question_list(record):
                record["conversation"]["answers"][q["id"]] = {"value": "x", "text": "x", "time": "t"}
            record["conversation"].update(stage="wrap_up", wrap_up_asked=True)
        service.store.update("maria", all_answered)
        service.make_care_plan = lambda *a, **k: None        # the plan itself is tested elsewhere
        sdk.conversation.append(talk("Okay, that's everything. Take care, Maria!", finished=True))
        record = service.handle_message("maria", "no that's all")
        said = sarah_said(record)
        self.assertIn("Care plan", said)
        self.assertTrue(said.index("Care plan") > said.index("Take care"))  # its own paragraph, after hers

    def test_not_added_twice(self):
        sdk = FakeSDK([])
        service = natural_service(sdk)

        def all_answered(record):
            from pillway.core.conversation_flow import question_list
            for q in question_list(record):
                record["conversation"]["answers"][q["id"]] = {"value": "x", "text": "x", "time": "t"}
            record["conversation"].update(stage="wrap_up", wrap_up_asked=True)
        service.store.update("maria", all_answered)
        service.make_care_plan = lambda *a, **k: None
        sdk.conversation.append(talk("All done! A draft of your care plan will be in your Care plan tab soon, "
                                     "with tasks in Tasks. Take care!", finished=True))
        record = service.handle_message("maria", "no that's all")
        self.assertEqual(sarah_said(record).count("Care plan"), 1)


class RightMomentTests(unittest.TestCase):
    """From a robot call (Dec 10): Maria said "not today, I'm a bit tired" and Sarah asked "mind if I
    ask a couple of quick things about fibre?" right then. After Maria's no she said "Before we get into
    fibre, how's that tiredness?": the AI still had the whole topic in front of it."""
    def setUp(self):
        self.sdk = FakeSDK([])
        self.service = natural_service(self.sdk)
        finished_check_in(self.service, same_conversation=False)

    def say(self, patient, reply, **extra):
        self.sdk.conversation.append(talk(reply, **extra))
        return self.service.handle_message("maria", patient)

    def test_tired_or_not_today_is_not_the_moment(self):
        record = self.say("not today, I'm a bit tired", "Aw, rest up.")
        sent = last_sent(self.sdk)
        self.assertNotIn('"id": "topic_permission"', sent)
        self.assertEqual(record["follow_up"]["permission"]["status"], "no")
        self.assertEqual(record["follow_up"]["permission"]["offers"], 0)

    def test_after_a_no_the_topic_is_out_of_sight(self):
        self.say("hi sarah", "Mind if I ask a couple of quick things about fibre?", asking="topic_permission")
        self.say("not now", "No problem.")
        self.say("work has been busy", "Sounds like a lot.")
        sent = last_sent(self.sdk)
        self.assertNotIn("monthly follow-up", sent)
        self.assertNotIn('"topic": {', sent)
        self.assertIn("said not now", sent)

    def test_a_cheerful_hello_is_a_fine_moment(self):
        self.say("hi sarah, I'm doing great", "Hey Maria!")
        self.assertIn('"id": "topic_permission"', last_sent(self.sdk))


class AfterANoSheStaysTests(unittest.TestCase):
    """Owner's call (Dec 10): "No, I don't want to." -> "That's totally fine, no pressure. I'll let you go
    then. Take care of yourself" -> "Bye for now." Like she wanted them gone. After a no she says it's no
    problem and asks what else she can help with; she only says bye when THEY are done."""
    def setUp(self):
        self.sdk = FakeSDK([])
        self.service = natural_service(self.sdk)
        finished_check_in(self.service, same_conversation=False)

    def say(self, patient, reply, **extra):
        self.sdk.conversation.append(talk(reply, **extra))
        return self.service.handle_message("maria", patient)

    def test_the_answer_to_her_question_already_says_what_to_do_after_a_no(self):
        self.say("hi sarah", "Mind if I ask a couple of quick things about fibre?", asking="topic_permission")
        self.say("no, I don't want to", "No problem at all! Anything else I can help you with today?")
        sent = last_sent(self.sdk)
        self.assertIn("if_they_say_no", sent)
        self.assertIn("anything else you can help with", sent)
        from pillway.core.content import advice
        self.assertIn(json.dumps(advice("after_topic_no", "en"))[1:-1], sent)   # her example line (data/)

    def test_later_turns_still_say_dont_wrap_up_because_of_the_no(self):
        self.say("hi sarah", "Mind if I ask a couple of quick things about fibre?", asking="topic_permission")
        self.say("no thanks", "No problem! Anything else I can help with?")
        self.say("hmm not really", "Okay! I'm here if anything comes up.")
        self.assertIn("only when they say they're done", last_sent(self.sdk))

    def test_a_tired_hello_gets_the_same_care(self):
        self.say("not today, I'm a bit tired", "Aw, rest up. Anything I can help with?")
        self.assertIn("anything else you can help with", last_sent(self.sdk))

    def test_the_line_has_french(self):
        from pillway.core.content import advice
        self.assertNotEqual(advice("after_topic_no", "fr"), advice("after_topic_no", "en"))


if __name__ == "__main__":
    unittest.main()
