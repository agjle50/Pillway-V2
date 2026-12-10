"""Sarah went straight from one paragraph to the next ("...oats are an easy win." / "We've got a
couple more after this") with no breath. Since her whole reply became ONE voice request (so her
accent can't change mid-reply), the paragraph break was only an ordinary sentence gap: measured
about 0.22 s, the same as any full stop. The pause between paragraphs (pause_between_topics_seconds)
only ever played BETWEEN requests, so it was silently lost.

Now the app finds her own short gap at the paragraph break in the audio and adds the pause there."""
import array
import sys
import threading
import unittest
from unittest.mock import patch

from tests.helpers import use_temp_settings

use_temp_settings()

from config import get_settings  # noqa: E402
from pillway.voice import deepseek_voice  # noqa: E402
from pillway.voice.natural_voice import chunks_for, paragraph_starts  # noqa: E402

RATE = deepseek_voice.SAMPLE_RATE
LOUD, SILENT = b"\x10\x27", b"\x00\x00"


def sound(*parts):
    """('voice', 1.0), ('gap', 0.2), ... -> 16-bit audio bytes."""
    return b"".join((LOUD if kind == "voice" else SILENT) * int(RATE * seconds) for kind, seconds in parts)


AUDIO = {}       # what the fake voice service "says" for each request


class FakeStream:
    def __init__(self, text):
        self.text, self.error = text, None
        self.audio = bytearray(AUDIO.get("next", sound(("voice", 2.0))))
        self.done, self.changed = threading.Event(), threading.Condition()
        self.done.set()
        self.started, self.first_audio_after = 0.0, 0.0

    def wait_for(self, size, timeout):
        return True


written = bytearray()


class FakeOutput:
    latency = 0.0

    def __init__(self, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def write(self, data):
        written.extend(data)

    def abort(self):
        pass


def longest_silence_inside(audio):
    """The longest stretch of silence BETWEEN her first and last word, in seconds."""
    samples = array.array("h", bytes(audio))
    voiced = [i for i, s in enumerate(samples) if s]
    best = run = 0
    for s in samples[voiced[0]:voiced[-1]]:
        run = run + 1 if s == 0 else 0
        best = max(best, run)
    return best / RATE


# two paragraphs of about the same spoken length, so the break is about halfway
REPLY = ("Oh nice, oats at breakfast is a really easy win for fibre.\n\n"
         "We've got a couple more questions after this, then you're done.")


class ParagraphPauseTests(unittest.TestCase):
    def setUp(self):
        written.clear()
        AUDIO.clear()
        deepseek_voice._streams.clear()
        fake = type(sys)("sounddevice")
        fake.RawOutputStream = FakeOutput
        self.patches = [patch.object(deepseek_voice, "VoiceStream", FakeStream),
                        patch.dict(sys.modules, {"sounddevice": fake}),
                        patch.object(get_settings().call, "pause_between_topics_seconds", 0.45)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        deepseek_voice._streams.clear()

    def test_paragraph_starts_are_found_in_what_she_says(self):
        whole = " ".join(chunks_for(REPLY))
        starts = paragraph_starts(REPLY)
        self.assertEqual(len(starts), 1)
        self.assertTrue(whole[starts[0]:].startswith("We've got"))
        self.assertEqual(paragraph_starts("Just one paragraph here, nothing else."), [])

    def test_she_takes_a_breath_between_paragraphs(self):
        # her own gap at the break is short (0.2 s), like the real voice
        AUDIO["next"] = sound(("voice", 2.0), ("gap", 0.2), ("voice", 2.1))
        deepseek_voice.speak(REPLY, should_stop=lambda: False)
        self.assertGreaterEqual(longest_silence_inside(written), 0.2 + 0.45 - 0.02)

    def test_a_short_comma_gap_near_the_break_is_not_mistaken_for_it(self):
        # a 0.05 s comma pause sits exactly at the halfway guess; the real break is a bit later
        AUDIO["next"] = sound(("voice", 2.0), ("gap", 0.05), ("voice", 0.3), ("gap", 0.2), ("voice", 1.8))
        deepseek_voice.speak(REPLY, should_stop=lambda: False)
        samples = array.array("h", bytes(written))
        voice_start = next(i for i, s in enumerate(samples) if s)
        comma = samples[voice_start + int(RATE * 2.0): voice_start + int(RATE * 2.05) + int(RATE * 0.1)]
        self.assertLess(sum(1 for s in comma if s == 0) / RATE, 0.1)     # the comma gap was not stretched
        self.assertGreaterEqual(longest_silence_inside(written), 0.6)

    def test_no_extra_pause_in_a_one_paragraph_reply(self):
        AUDIO["next"] = sound(("voice", 2.0), ("gap", 0.2), ("voice", 2.0))
        deepseek_voice.speak("Oats at breakfast are an easy win. Do you want to try them?", should_stop=lambda: False)
        self.assertLess(longest_silence_inside(written), 0.25)

    def test_no_pause_when_set_to_zero(self):
        AUDIO["next"] = sound(("voice", 2.0), ("gap", 0.2), ("voice", 2.1))
        with patch.object(get_settings().call, "pause_between_topics_seconds", 0.0):
            deepseek_voice.speak(REPLY, should_stop=lambda: False)
        self.assertLess(longest_silence_inside(written), 0.25)

    def test_no_pause_when_no_gap_is_near_the_break(self):
        # never cut into the middle of a word: no quiet spot near the break means no added pause
        AUDIO["next"] = sound(("voice", 4.2))
        deepseek_voice.speak(REPLY, should_stop=lambda: False)
        self.assertLess(longest_silence_inside(written) if any(written) else 0, 0.05)


class FindGapTests(unittest.TestCase):
    def test_the_gap_nearest_the_guess_is_chosen(self):
        audio = sound(("voice", 1.0), ("gap", 0.3), ("voice", 1.0), ("gap", 0.2), ("voice", 1.0))
        spot = deepseek_voice.find_pause_spot(audio, guess=int(2.3 * RATE) * 2)
        self.assertAlmostEqual(spot / 2 / RATE, 2.4, delta=0.02)        # the middle of the 2nd gap

    def test_nothing_quiet_enough_nearby(self):
        audio = sound(("voice", 1.0), ("gap", 0.3), ("voice", 3.0))
        self.assertIsNone(deepseek_voice.find_pause_spot(audio, guess=int(3.5 * RATE) * 2))


if __name__ == "__main__":
    unittest.main()


class SentenceBreathTests(unittest.TestCase):
    """She ran sentences together ("...would you say? And just so I know..."): measured gaps of only
    0.05 s. DeepSeek's voice takes a real breath (measured 0.44 to 0.47 s, every time) when a blank line
    follows the full stop, so that's what it's sent. Commas are left alone: blank lines after commas
    made her skip comma pauses altogether (measured)."""

    def test_a_blank_line_after_each_sentence(self):
        sent = deepseek_voice.with_breaths("Oh nice, oats are easy. So, how are you? Great! Take care.")
        self.assertEqual(sent, "Oh nice, oats are easy.\n\nSo, how are you?\n\nGreat!\n\nTake care.")

    def test_numbers_are_not_split(self):
        self.assertEqual(deepseek_voice.with_breaths("Your sugar was 7.5 today."), "Your sugar was 7.5 today.")

    def test_can_be_turned_off(self):
        with patch.object(get_settings().call, "voice_sentence_breaths", False, create=True):
            self.assertEqual(deepseek_voice.with_breaths("One. Two."), "One. Two.")

    def test_the_voice_service_gets_the_breaths(self):
        sent = []

        class Answer:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read1(self, size):
                return b""

        def fake_open(request, timeout=None, context=None):
            import json
            sent.append(json.loads(request.data)["text"])
            return Answer()
        with patch("urllib.request.urlopen", fake_open):
            stream = deepseek_voice.VoiceStream("One. Two.")
            stream.done.wait(5)
        self.assertEqual(sent, ["One.\n\nTwo."])
