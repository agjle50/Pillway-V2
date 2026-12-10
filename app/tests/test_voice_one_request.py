"""Sarah's accent changed in the middle of a reply. Each paragraph was a separate request to
DeepSeek's voice, and every request is voiced afresh (measured: the same sentence voiced 5 times
varied 8% in pitch and 14% in brightness). Her whole reply is now ONE request, so it is one voice.
A reply voiced early (while the safety checks finish) is still reused when the app adds a line."""
import sys
import threading
import unittest
from unittest.mock import patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.voice import deepseek_voice  # noqa: E402

asked = []


class FakeStream:
    def __init__(self, text):
        asked.append(text)
        self.text, self.audio, self.error = text, bytearray(b"\x10\x27" * 4800), None
        self.done, self.changed = threading.Event(), threading.Condition()
        self.done.set()
        self.started, self.first_audio_after = 0.0, 0.0

    def wait_for(self, size, timeout):
        return True


class FakeOutput:
    latency = 0.0

    def __init__(self, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def write(self, data):
        pass

    def abort(self):
        pass


REPLY = "Work stress, yeah, that'll do it.\n\nSo on the fibre side, would you try oats at breakfast?"


class OneRequestTests(unittest.TestCase):
    def setUp(self):
        asked.clear()
        deepseek_voice._streams.clear()
        sound = type(sys)("sounddevice")
        sound.RawOutputStream = FakeOutput
        self.patches = [patch.object(deepseek_voice, "VoiceStream", FakeStream),
                        patch.dict(sys.modules, {"sounddevice": sound})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        deepseek_voice._streams.clear()

    def test_a_two_paragraph_reply_is_one_request(self):
        deepseek_voice.speak(REPLY, should_stop=lambda: False)
        self.assertEqual(len(asked), 1)
        self.assertIn("that'll do It. So on the fibre side", asked[0])

    def test_the_early_voicing_is_reused_when_the_app_adds_a_line(self):
        deepseek_voice.prepare(REPLY)                          # voiced while the safety checks run
        deepseek_voice.speak(REPLY + "\n\nI've shared this with your pharmacist.", should_stop=lambda: False)
        self.assertEqual(len(asked), 2)                        # the reply once, then only the added line
        self.assertEqual(asked[1], "I've shared this with your pharmacist.")


if __name__ == "__main__":
    unittest.main()


class EarlyVoicingMatchesTests(unittest.TestCase):
    def test_the_reply_is_voiced_early_exactly_as_she_will_say_it(self):
        """BUG FIX: the early voicing used the AI's raw text, but what she says has its dashes cleaned
        up (humanize), so a reply with a dash never matched and was voiced a second time."""
        from types import SimpleNamespace
        from pillway.core.conversation_service import ConversationService
        from pillway.core.text_style import humanize
        service = ConversationService()
        service.accept_consent("maria")
        reply = "Okay \u2014 that makes sense. How often does it happen?"
        prepared = []

        def no_flag(*args):
            raise RuntimeError("stop here")          # the test only needs what was voiced early
        service.brain = SimpleNamespace(converse=lambda *a, **k: ({"reply": reply}, "ok"), flag_check=no_flag)
        service.prepare_voice = lambda text, lang: prepared.append(text)
        with self.assertRaises(RuntimeError):
            service._natural_turn("maria", "I forget my pill", None, "m1", "call", None)
        self.assertEqual(prepared, [humanize(reply)])
        self.assertNotIn("\u2014", prepared[0])
