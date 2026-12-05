"""Speech-to-text accuracy guards: Sarah's question as context, the double-check of Whisper's stock
phrases ("yes yes" came out as "Thank you very much."), and short answers not thrown away."""

import types
import unittest
import unittest.mock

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


class BestDeviceTests(unittest.TestCase):
    def test_a_graphics_card_that_fails_falls_back_to_the_cpu(self):
        made = []

        class FakeModel:
            def __init__(self, size, device, compute_type, cpu_threads, download_root):
                made.append((device, compute_type))
                self.device = device

            def transcribe(self, audio, **_kw):
                if self.device == "cuda":
                    raise RuntimeError("Library cublas64_12.dll is not found")
                return iter([]), None

        call = types.SimpleNamespace(whisper_device="auto", whisper_compute_type="int8")
        with unittest.mock.patch.object(wi, "_cuda_available", return_value=True):
            model = wi._load_on_best_device(FakeModel, "small.en", call, 4, "/tmp")
        self.assertEqual(model.device, "cpu")
        self.assertEqual(made, [("cuda", "int8_float16"), ("cpu", "int8")])


class ShortWindowTests(unittest.TestCase):
    """Speed: Whisper looks at a short sheet of audio, and falls back to the full 30 s when it stutters."""

    def test_repeats_caught(self):
        from pillway.voice import whisper_input as wi
        self.assertTrue(wi._repeats("Not yet. Not yet."))
        self.assertTrue(wi._repeats("I think so. I think so. I think so."))
        self.assertTrue(wi._repeats("so so so"))
        self.assertFalse(wi._repeats("No, no I'm fine."))
        self.assertFalse(wi._repeats("My feet are numb and my sugar was seven."))

    def test_window_length(self):
        from types import SimpleNamespace
        from pillway.voice import whisper_input as wi
        call = SimpleNamespace(whisper_window_seconds=10.0)
        with unittest.mock.patch.object(wi, "_hook_window", return_value=True):
            self.assertEqual(wi._window_frames(2.0, call), 1000)      # short answer -> 10 s sheet
            self.assertEqual(wi._window_frames(14.0, call), 1500)     # long answer -> clip + 1 s
            self.assertIsNone(wi._window_frames(29.5, call))          # nearly 30 s -> full sheet
            self.assertIsNone(wi._window_frames(2.0, SimpleNamespace(whisper_window_seconds=0)))

    def test_repeats_are_cut_out(self):
        from pillway.voice import whisper_input as wi
        self.assertEqual(wi._collapse_repeats("Not yet. Not yet."), "Not yet.")
        self.assertEqual(wi._collapse_repeats("I think so. I think so. I think so."), "I think so.")
        self.assertEqual(wi._collapse_repeats("so so so tired"), "so so tired")
        self.assertEqual(wi._collapse_repeats("Yeah, yeah."), "Yeah, yeah.")       # real speech stays
        self.assertEqual(wi._collapse_repeats("My feet are numb."), "My feet are numb.")

    def test_stutter_is_cut_without_listening_again(self):
        from pillway.voice import whisper_input as wi
        calls = []

        def once(model, audio, lang, prompt, beam, temperature, call):
            calls.append(1)
            return "Not yet. Not yet.", -0.2
        with unittest.mock.patch.object(wi, "_decode_once", side_effect=once), \
                unittest.mock.patch.object(wi, "_hook_window", return_value=True):
            text, _ = wi._decode(None, [0.0] * 16000, "en", "", 1, 0.0)
        self.assertEqual((text, len(calls)), ("Not yet.", 1))       # no slow second listen

    def test_stutter_falls_back_to_full_window(self):
        from pillway.voice import whisper_input as wi
        seen = []

        def once(model, audio, lang, prompt, beam, temperature, call):
            seen.append(getattr(wi._window, "frames", None))
            return ("Not yet. Not yet." if seen[-1] else "Not really."), -0.2
        from types import SimpleNamespace
        settings = SimpleNamespace(call=SimpleNamespace(whisper_window_seconds=10.0, whisper_repeats_full_recheck=True,
                                                        whisper_no_speech_threshold=0.6))
        with unittest.mock.patch.object(wi, "_decode_once", side_effect=once), \
                unittest.mock.patch.object(wi, "_hook_window", return_value=True), \
                unittest.mock.patch("config.get_settings", return_value=settings):
            text, _ = wi._decode(None, [0.0] * 16000, "en", "", 1, 0.0)
        self.assertEqual(text, "Not really.")
        self.assertEqual(seen, [1000, None])
