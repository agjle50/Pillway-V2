"""Bugs 5, 6 and 9 from the Dec 2026 Windows test run.

5. The pharmacist's flag card said "Sarah asked: Where on your foot is the sore? How long has it
   been there? Is it getting bigger...? How bad is it from 1 to 10?" but Sarah only asked the first.
6. patient.read_aloud = false did not hide the chat's "Read aloud" button; instead it started every
   voice call with the speaker off, so Sarah was silent on calls.
9. "my face looks droopy on one side and my arm feels weak" got 911 (thanks to the AI) but the
   pharmacist's flag said "tiredness or weakness", not "signs of stroke".
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from tests.helpers import use_temp_settings

use_temp_settings()

from config import get_settings  # noqa: E402
from pillway.app import PillwayApp  # noqa: E402
from pillway.core import flag_policy, flagging  # noqa: E402
from pillway.core.safety_rules import check_message  # noqa: E402
from pillway.ui.patient import call_audio  # noqa: E402

FOOT_ASK = ("Where on your foot is the sore? How long has it been there? Is it getting bigger, red, warm or "
            "leaking? How bad is it from 1 to 10?")


def record_with(sarah_reply):
    return {"id": "maria", "messages": [
        {"id": "m1", "role": "sarah", "text": "Have you had a look at your feet lately?"},
        {"id": "m2", "role": "patient", "text": "I have a sore on my foot that won't heal"},
        {"id": "m3", "role": "sarah", "text": sarah_reply},
    ]}


# ---- 5. the flag card shows what Sarah really asked ------------------------------------------------

class WhatSarahAskedTests(unittest.TestCase):
    def test_only_the_question_she_really_asked(self):
        record = record_with("Okay, thanks for telling me. I've sent it to your pharmacist.\n\n"
                             "Where on your foot is the sore?\n\nAnd if you start feeling really unwell, call 911.")
        self.assertEqual(flagging.what_sarah_asked(record, {"message_id": "m2"}), "Where on your foot is the sore?")

    def test_her_own_words_when_the_ai_wrote_the_reply(self):
        record = record_with("Oh no, that needs a look. How long has it been there? Is it red at all?")
        self.assertEqual(flagging.what_sarah_asked(record, {"message_id": "m2"}),
                         "How long has it been there? Is it red at all?")

    def test_nothing_when_she_asked_nothing_or_has_not_replied(self):
        self.assertEqual(flagging.what_sarah_asked(record_with("Please call 911 now."), {"message_id": "m2"}), "")
        record = record_with("x")
        record["messages"].pop()
        self.assertEqual(flagging.what_sarah_asked(record, {"message_id": "m2"}), "")

    def card_lines(self, record):
        app = mock.Mock()
        app.S = lambda value: value
        app.chip.return_value = 0
        app.btn.return_value = 0
        app.bottom_of.return_value = 0
        app.expanded_flags = set()
        flag = {"id": "flag-1", "message_id": "m2", "tier": 1, "source": "chat", "topic": "foot wound or sore",
                "time": "2026-12-09T15:20:00-05:00", "text": "I have a sore on my foot that won't heal",
                "ask_next": FOOT_ASK, "matched_words": [], "readings": [], "ai_reason": "x", "notes": [],
                "feedback": None, "details": []}
        PillwayApp._draw_flag_card(app, mock.Mock(), record, flag, 0, 900)
        return [call.args[3] for call in app.tx.call_args_list]

    def test_the_card_does_not_claim_questions_she_never_asked(self):
        lines = self.card_lines(record_with("Okay.\n\nWhere on your foot is the sore?\n\nCall 911 if unwell."))
        self.assertIn("Sarah asked: Where on your foot is the sore?", lines)
        self.assertFalse(any("How bad is it" in line for line in lines))

    def test_with_no_question_asked_the_list_is_shown_as_suggestions(self):
        lines = self.card_lines(record_with("Please call 911 now."))
        self.assertFalse(any(line.startswith("Sarah asked") for line in lines))
        self.assertIn(f"Questions to ask: {FOOT_ASK}", lines)


# ---- 6. read_aloud is about the chat button, not about muting calls --------------------------------

class ReadAloudSettingTests(unittest.TestCase):
    def bubble_buttons(self, read_aloud):
        use_temp_settings()
        get_settings().patient.read_aloud = read_aloud
        app = mock.Mock()
        app.S = lambda value: value
        app.t = lambda key: key
        app.lang = "en"
        app.btn.return_value = 100
        app.bottom_of.return_value = 50
        canvas = mock.Mock()
        canvas.bbox.return_value = (0, 0, 200, 20)
        message = {"id": "m1", "role": "sarah", "text": "How are your feet?", "time": "2026-12-09T15:20:00-05:00"}
        PillwayApp._draw_bubble(app, canvas, message, 0, 900, 600, 16)
        return [call.args[3] for call in app.btn.call_args_list]

    def test_the_button_shows_when_on(self):
        self.assertEqual(self.bubble_buttons(True), ["chat.read_aloud", "chat.copy"])

    def test_the_button_is_hidden_when_off(self):
        self.assertEqual(self.bubble_buttons(False), ["chat.copy"])

    def test_a_call_still_starts_with_sarahs_voice_on(self):
        use_temp_settings()
        get_settings().patient.read_aloud = False
        app = SimpleNamespace(
            lang="en", patient_id="maria", speech_recognition_disabled=lambda: True,
            service=mock.Mock(start_session=mock.Mock(return_value="ses-1")),
            store=mock.Mock(), _tick_call=mock.Mock())
        with mock.patch.object(call_audio, "microphone_status", return_value=(False, "No microphone.")), \
                mock.patch.object(call_audio, "lock_voice"):
            PillwayApp._begin_call(app)
        self.assertTrue(app.call_state["speaker_enabled"])


# ---- 9. stroke signs are labelled as stroke signs -----------------------------------------------------

class StrokeWordsTests(unittest.TestCase):
    def topics(self, text):
        return {m.topic for m in check_message(text).matches if not m.negated and m.tier in (1, 2)}

    def test_the_words_from_the_test_run_are_stroke_signs(self):
        text = "my husband says my face looks droopy on one side and my arm feels weak"
        self.assertIn("signs of stroke", self.topics(text))
        self.assertEqual(flag_policy.classify(check_message(text), text), "emergency")

    def test_other_ways_people_say_it(self):
        for text in ("my smile is lopsided all of a sudden", "one side of my mouth is drooping",
                     "my speech is slurred", "I'm slurring my words", "my arm feels weak and numb",
                     "mon visage est affaissé d'un côté", "j'ai la bouche de travers", "je parle difficilement"):
            with self.subTest(text=text):
                self.assertIn("signs of stroke", self.topics(text))

    def test_not_a_stroke(self):
        for text in ("my eyelid is a bit droopy when I'm tired", "my plants are drooping", "I feel weak and tired",
                     "my face is fine", "no slurred speech or anything"):
            with self.subTest(text=text):
                self.assertNotIn("signs of stroke", self.topics(text))

    def test_the_ais_more_serious_topic_names_the_flag(self):
        layer1 = check_message("I feel weak")                       # word list: tiredness (watch)
        layer2 = {"is_concern": True, "tier": 1, "topic": "signs of stroke", "reason": "face droop + weak arm",
                  "ask_next": ""}
        record = {"id": "maria", "flags": [], "messages": []}
        message = {"id": "m1", "text": "I feel weak", "time": "2026-12-09T15:20:00-05:00"}
        decision = flagging.decide(layer1, layer2, "ok")
        flag = flagging.apply_flag(record, message, decision, layer1, layer2)
        self.assertEqual(flag["topic"], "signs of stroke")

    def test_the_word_list_topic_wins_when_it_is_as_serious(self):
        layer1 = check_message("I have a sore on my foot that won't heal")
        layer2 = {"is_concern": True, "tier": 1, "topic": "diabetic foot ulcer", "reason": "x", "ask_next": ""}
        record = {"id": "maria", "flags": [], "messages": []}
        message = {"id": "m1", "text": "x", "time": "2026-12-09T15:20:00-05:00"}
        flag = flagging.apply_flag(record, message, flagging.decide(layer1, layer2, "ok"), layer1, layer2)
        self.assertEqual(flag["topic"], "foot wound or sore")


if __name__ == "__main__":
    unittest.main()
