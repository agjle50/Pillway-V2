"""Speech-to-text accuracy guards: Sarah's question as context, the double-check of Whisper's stock
phrases ("yes yes" came out as "Thank you very much."), and short answers not thrown away."""

import sys
import types
import unittest

try:
    import numpy  # noqa: F401
    HAVE_NUMPY = True
except ImportError:
    HAVE_NUMPY = False

from pillway.voice import whisper_input as wi


def seg(text, no_speech=0.1, logprob=-0.3):
    return types.SimpleNamespace(text=text, no_speech_prob=no_speech, avg_logprob=logprob)


class FakeModel:
    """Answers by rule; records every prompt it was given."""

    def __init__(self, rule):
        self.rule, self.prompts = rule, []

    def transcribe(self, audio, initial_prompt=None, **_kw):
        self.prompts.append(initial_prompt or "")
        return iter(self.rule(initial_prompt or "", len(self.prompts))), None


AUDIO = b"\x00\x01" * 16000


@unittest.skipUnless(HAVE_NUMPY, "numpy not installed")
class SttAccuracyTests(unittest.TestCase):
    def test_sarahs_question_is_given_to_whisper(self):
        model = FakeModel(lambda prompt, n: [seg(" Yes, yes.")])
        text = wi.transcribe(model, AUDIO, "en", context="Did you take your Metformin this morning?")
        self.assertEqual(text, "Yes, yes.")
        self.assertIn("Did you take your Metformin this morning?", model.prompts[0])

    def test_stock_phrase_is_replaced_by_the_second_listen(self):
        model = FakeModel(lambda prompt, n: [seg(" Thank you very much.")] if n == 1 else [seg(" Yes, yes.")])
        self.assertEqual(wi.transcribe(model, AUDIO, "en", context="Did you check today?"), "Yes, yes.")
        self.assertEqual(len(model.prompts), 2)

    def test_stock_phrase_kept_only_when_both_listens_agree(self):
        model = FakeModel(lambda prompt, n: [seg(" Thank you very much.")])
        self.assertEqual(wi.transcribe(model, AUDIO, "en", context="Anything else?"), "Thank you very much.")

    def test_two_different_stock_phrases_count_as_noise(self):
        model = FakeModel(lambda prompt, n: [seg(" Thank you very much.")] if n == 1 else [seg(" Okay.")])
        self.assertEqual(wi.transcribe(model, AUDIO, "en"), "")

    def test_short_yes_with_high_no_speech_score_is_kept(self):
        # BUG FIX: "yes" was dropped because Whisper's no-speech score alone was high
        model = FakeModel(lambda prompt, n: [seg(" Yes.", no_speech=0.8, logprob=-0.2)])
        self.assertEqual(wi.transcribe(model, AUDIO, "en"), "Yes.")

    def test_real_silence_is_still_dropped(self):
        model = FakeModel(lambda prompt, n: [seg(" you", no_speech=0.9, logprob=-1.5)])
        self.assertEqual(wi.transcribe(model, AUDIO, "en"), "")

    def test_live_preview_never_double_checks(self):
        model = FakeModel(lambda prompt, n: [seg(" Thank you very much.")])
        wi.transcribe(model, AUDIO, "en", beam=1)
        self.assertEqual(len(model.prompts), 1)

    def test_last_sarah_line(self):
        record = {"messages": [{"role": "sarah", "text": "Hi"}, {"role": "patient", "text": "yo"},
                               {"role": "sarah", "text": "Did you check your sugar?"}, {"role": "patient", "text": "x"}]}
        self.assertEqual(wi.last_sarah_line(record), "Did you check your sugar?")
        self.assertEqual(wi.last_sarah_line(None), "")


class SpeechDetectorTests(unittest.TestCase):
    """The part that decides "someone is talking" before Whisper ever runs."""

    BLOCK = b"\x00\x00" * 1600

    def feed(self, seg, levels):
        out = []
        for level in levels:
            audio = seg.feed(self.BLOCK, level)
            if audio is not None:
                out.append(audio)
        return out

    def test_fan_running_from_the_start_is_not_speech(self):
        # BUG FIX: a room louder than the old fixed floor counted as talking, and the mic stayed
        # "listening" for 20 s, then sent 20 s of fan noise to Whisper ("Thank you very much.")
        seg = wi.Segmenter(0.5)
        self.assertEqual(self.feed(seg, [0.05] * 250), [])
        self.assertFalse(seg.speaking)

    def test_short_quiet_yes_in_a_noisy_room_is_heard(self):
        # BUG FIX: a quick "yes" only ~2.5x louder than the room, for 0.2 s, was ignored as a click
        seg = wi.Segmenter(0.5)
        heard = self.feed(seg, [0.046] * 30 + [0.12, 0.11] + [0.046] * 10)
        self.assertEqual(len(heard), 1)

    def test_a_single_click_is_still_ignored(self):
        seg = wi.Segmenter(0.5)
        self.assertEqual(self.feed(seg, [0.02] * 30 + [0.3] + [0.02] * 10), [])


if __name__ == "__main__":
    unittest.main()
