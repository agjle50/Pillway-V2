"""Realistic chat pacing: after you send, Sarah reads first (no dots), then types, and her reply
appears after a believable time. Never slower than the AI itself, and urgent replies never wait."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ui.patient.chat import chat_pacing, start_pacing  # noqa: E402


def msg(id, role, text="", **extra):
    return {"id": id, "role": role, "text": text, **extra}


class ChatPacingTests(unittest.TestCase):
    def setUp(self):
        self.settings = use_temp_settings()
        ui = self.settings.ui
        ui.chat_read_seconds_min = ui.chat_read_seconds_max = 1.0
        ui.chat_typing_words_per_second, ui.chat_typing_min_seconds, ui.chat_typing_max_seconds = 10.0, 1.0, 3.0
        self.app = SimpleNamespace(patient_id="maria", service=SimpleNamespace(busy={"maria"}))
        self.record = {"messages": [msg("m1", "sarah", "Hi!"), msg("p1", "patient", "yo")]}
        with patch("pillway.ui.patient.chat.time.monotonic", return_value=100.0):
            start_pacing(self.app, {"messages": [msg("m1", "sarah", "Hi!")]})

    def at(self, now, record=None):
        return chat_pacing(self.app, record or self.record, now=now)

    def reply(self, words, **extra):
        return {"messages": self.record["messages"] + [msg("s2", "sarah", " ".join(["word"] * words), **extra)]}

    def test_she_reads_first_then_the_dots_show(self):
        shown, typing, wake = self.at(100.2)
        self.assertFalse(typing)                         # reading: no dots yet
        self.assertAlmostEqual(wake, 0.8)                # redraw when the dots should appear
        self.assertEqual([m["id"] for m in shown["messages"]], ["m1", "p1"])   # their own message shows at once
        self.assertTrue(self.at(101.1)[1])               # now "Sarah is responding"

    def test_a_fast_reply_waits_until_she_has_typed_it(self):
        self.app.service.busy.clear()                     # the AI answered after 0.5 s
        record = self.reply(20)                           # 20 words at 10/s = 2 s of typing
        shown, typing, _ = self.at(100.5, record)
        self.assertNotIn("s2", [m["id"] for m in shown["messages"]])
        self.assertFalse(typing)                         # still "reading"
        shown, typing, wake = self.at(102.0, record)
        self.assertTrue(typing)
        self.assertNotIn("s2", [m["id"] for m in shown["messages"]])
        self.assertAlmostEqual(wake, 1.0)                # dots at 101 + 2 s of typing = 103
        shown, typing, wake = self.at(103.0, record)
        self.assertIn("s2", [m["id"] for m in shown["messages"]])
        self.assertFalse(typing)
        self.assertIsNone(wake)

    def test_a_slow_ai_adds_no_extra_wait(self):
        record = self.reply(20)
        self.assertTrue(self.at(104.0)[1])               # still busy at 104: dots
        self.app.service.busy.clear()                     # the reply arrives at 104.5 (after 101 + 2 s)
        shown, typing, _ = self.at(104.5, record)
        self.assertIn("s2", [m["id"] for m in shown["messages"]])   # shown at once

    def test_typing_time_has_limits(self):
        self.app.service.busy.clear()
        self.at(101.0, self.reply(2))                      # 2 words: at least 1 s
        self.assertNotIn("s2", [m["id"] for m in self.at(101.9, self.reply(2))[0]["messages"]])
        self.assertIn("s2", [m["id"] for m in self.at(102.0, self.reply(2))[0]["messages"]])

    def test_an_urgent_reply_is_never_held_back(self):
        self.app.service.busy.clear()
        shown, typing, wake = self.at(100.3, self.reply(40, about_tier=1))
        self.assertIn("s2", [m["id"] for m in shown["messages"]])
        self.assertIsNone(wake)

    def test_an_error_never_leaves_the_dots_on(self):
        self.app.service.busy.clear()                     # the reply failed: nothing new came
        shown, typing, wake = self.at(101.5)
        self.assertFalse(typing)
        self.assertIsNone(wake)

    def test_switching_it_off_is_the_old_way(self):
        self.settings.ui.chat_realistic_pacing = False
        start_pacing(self.app, self.record)
        shown, typing, wake = chat_pacing(self.app, self.record, now=100.0)
        self.assertTrue(typing)                           # dots straight away while busy
        self.assertIsNone(wake)


if __name__ == "__main__":
    unittest.main()
