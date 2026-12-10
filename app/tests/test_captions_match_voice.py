"""Sarah's live subtitles ran ahead of her voice. DeepSeek's audio starts with ~0.2 s of silence
(measured: 0.15-0.26 s on 15 real replies), but the progress was counted from the first byte, so
her first word showed before she said it; and each 0.1 s piece of sound was reported at its START,
so words inside it showed up to 0.1 s early. Now progress counts only the voiced part, and every
report is timed at the moment that sound has actually been heard."""
import array
import sys
import threading
import unittest
from unittest.mock import patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.voice import deepseek_voice  # noqa: E402

RATE = deepseek_voice.SAMPLE_RATE
LEAD, VOICE, TRAIL = 0.25, 1.0, 0.2


def recording():
    tone = array.array("h", [8000 if (i // 20) % 2 else -8000 for i in range(int(RATE * VOICE))])
    silence = lambda seconds: array.array("h", [0] * int(RATE * seconds))   # noqa: E731
    return silence(LEAD).tobytes() + tone.tobytes() + silence(TRAIL).tobytes()


class FakeStream:
    def __init__(self, text):
        self.text, self.audio, self.error = text, bytearray(recording()), None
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


class CaptionsMatchVoiceTests(unittest.TestCase):
    def play(self):
        reports = []
        sound = type(sys)("sounddevice")
        sound.RawOutputStream = FakeOutput
        with patch.object(deepseek_voice, "_get", FakeStream), patch.dict(sys.modules, {"sounddevice": sound}), \
                patch("time.monotonic", side_effect=iter([100.0] * 10_000)):
            deepseek_voice.speak("Hello there, how are you today?", should_stop=lambda: False,
                                 on_progress=lambda fraction, at: reports.append((fraction, at - 100.0)))
        return reports

    def test_no_word_shows_before_her_voice_starts(self):
        for fraction, at in self.play():
            if at <= LEAD:
                self.assertEqual(fraction, 0.0, f"words shown at {at:.2f}s, her voice starts at {LEAD}s")

    def test_words_never_run_ahead_of_the_voice(self):
        for fraction, at in self.play():
            voiced = max(0.0, min(VOICE, at - LEAD)) / VOICE      # share of her words really heard by `at`
            self.assertLessEqual(fraction, voiced + 1e-6, f"at {at:.2f}s: {fraction:.2f} shown, {voiced:.2f} said")

    def test_all_words_are_shown_by_the_time_she_finishes(self):
        reports = self.play()
        self.assertEqual(reports[-1][0], 1.0)
        self.assertLessEqual(min(at for fraction, at in reports if fraction == 1.0), LEAD + VOICE + 0.11)


if __name__ == "__main__":
    unittest.main()
