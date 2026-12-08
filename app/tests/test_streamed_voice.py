"""Streamed replies: Sarah's voice gets ready on her first sentence while the AI is still writing.

The piece voiced early must be EXACTLY a piece of what she finally says (else it is voiced twice and
nothing is gained), and nothing may be said that didn't pass the checks.
"""

import json
import unittest
from types import SimpleNamespace

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ai.parsers import partial_reply  # noqa: E402
from pillway.core.deidentify import PLACEHOLDER, restore_name  # noqa: E402
from pillway.core.text_style import humanize  # noqa: E402
from pillway.voice import natural_voice  # noqa: E402

REPLIES = [
    "Hey hey. You up for finishing the check-in? It's quick, just a few minutes, and then you're done.",
    f"Oh nice, {PLACEHOLDER}! That sounds like a really good week — honestly. So, how's the food been lately?",
    "I'm doing well, thanks for asking! Yeah, I'm good. So, are you up for finishing our check-in today?",
    "No problem at all. We'll pick it up another time, you can just hang up whenever.",
    "Okay.",
    "Got it, thanks.",
    "That's 6–8 hours, which is great. Your target is 130/80 (or lower). How often do you check it at home?",
    f"Hmm... that's a lot of salt, {PLACEHOLDER}. Chips, deli meats, soup: they add up fast! Any of those for you?",
    "First thing.\n\nSecond paragraph here, a new topic entirely. And it goes on for a while longer too.",
    "Sure thing, I hear you on that one, it's a lot to juggle every day.\n\nAnyway — what's your goal for this month? "
    "Anything you'd like to work on?",
    "Sounds good to me, honestly I think that is a really solid plan. 😀 Let's keep going then!",
    "Right, so: walking 30 min a day? That's 210 min a week! Well done, seriously, that is a lot of walking.",
]
APP_ADDS = ["", "\n\nI've shared this with your pharmacist so they can follow up."]


def stream_of(reply):
    """The raw text the AI sends, as it grows (a few letters at a time, like real tokens)."""
    raw = json.dumps({"reply": reply, "heard_as": "", "answered": [], "asking": None, "small_talk": False})
    return [raw[:end] for end in range(1, len(raw) + 1, 3)] + [raw]


class SettledPiecesTests(unittest.TestCase):
    def setUp(self):
        self.settings = use_temp_settings()

    def test_every_piece_voiced_early_is_exactly_a_piece_she_says(self):
        profile = {"first_name": "Maria"}
        for reply in REPLIES:
            for added in APP_ADDS:
                final_text = humanize(restore_name(reply, profile) + added)    # what _add_sarah saves
                final = natural_voice.chunks_for(final_text, "en", split_first=True)
                for raw in stream_of(reply):
                    so_far = partial_reply(raw)
                    if not so_far:
                        continue
                    settled = natural_voice.settled_chunks(humanize(restore_name(so_far, profile)), "en")
                    with self.subTest(reply=reply[:30], added=bool(added), seen=len(so_far)):
                        self.assertEqual(settled, final[:len(settled)])

    def test_the_first_piece_is_ready_well_before_the_ai_finishes(self):
        long_ones = [r for r in REPLIES if len(r) > 80 and "\n" not in r]
        for reply in long_ones:
            chunks = stream_of(reply)
            first_at = next(n for n, raw in enumerate(chunks)
                            if natural_voice.settled_chunks(partial_reply(raw) or "", "en"))
            with self.subTest(reply=reply[:30]):
                self.assertLess(first_at / len(chunks), 0.8)    # long before the whole answer is in

    def test_short_replies_stay_one_piece(self):
        for reply in ("Okay.", "Got it, thanks.", "No problem at all. Talk soon!"):
            self.assertEqual(natural_voice.chunks_for(reply, "en", split_first=True), [reply])

    def test_switching_it_off_gives_one_piece_per_paragraph_again(self):
        self.settings.call.voice_first_sentence_early = False
        from pillway.voice import deepseek_voice
        self.assertEqual(deepseek_voice.prepare_settled(REPLIES[0]), 0)
        self.assertEqual(natural_voice.chunks_for(REPLIES[0]), [REPLIES[0]])

    def test_paragraph_breaks_get_the_longer_breath(self):
        pieces = natural_voice.pieces_for(REPLIES[9], "en", split_first=True)
        self.assertEqual([new for _piece, new in pieces], [True, True, False])


class FakeStreamingSDK:
    """Answers Sarah's conversation request bit by bit, like DeepSeek with stream on."""
    can_stream = True

    def __init__(self, reply, **talk):
        self.talk = {"reply": reply, "heard_as": "", "answered": [], "asking": None, "small_talk": False,
                     "finished": False, "possible_issues": [], "summary_updates": [], "medication_question": False,
                     **talk}
        self.models = SimpleNamespace(generate_content=self.generate_content)
        self.streamed = 0

    def generate_content(self, model, contents, config):
        system = config["system_instruction"]
        if "second safety check" in system:
            return SimpleNamespace(text=json.dumps({"is_concern": False, "tier": None, "reason": "", "ask_next": ""}))
        if "compact memory" in system:
            return SimpleNamespace(text=json.dumps({"memory": "x"}))
        # the AI only ever sees (and writes) "Patient A", never the patient's name
        raw = json.dumps(dict(self.talk, reply=self.talk["reply"].replace("Maria", PLACEHOLDER)))
        if config.get("on_partial"):
            for end in range(1, len(raw) + 1, 4):
                config["on_partial"](raw[:end])
                self.streamed += 1
        return SimpleNamespace(text=raw)


class StreamedCallTurnTests(unittest.TestCase):
    def service(self, sdk, stream=True):
        from pillway.ai.brain import Brain
        from pillway.core.conversation_service import ConversationService
        settings = use_temp_settings(demo_mode=False)
        settings.api_key = "sk-test-key-1234"
        settings.ai.conversation_style = "natural"
        settings.ai.stream_call_replies = stream
        brain = Brain()
        brain.client._sdk = sdk
        service = ConversationService(brain=brain)
        service.accept_consent("maria")
        service.handle_message("maria", "hi")
        service.store.update("maria", lambda r: r["conversation"].update(stage="changes"))
        self.calls = []
        service.prepare_voice = lambda text, lang, partial=False: self.calls.append((text, partial))
        return service

    def test_her_voice_gets_ready_while_the_ai_writes_then_on_the_whole_reply(self):
        reply = "Oh nice, Maria! That sounds like a really good week, honestly. So, how's the food been lately?"
        service = self.service(FakeStreamingSDK(reply))
        record = service.handle_message("maria", "the leafs won last night!", channel="call")
        said = record["messages"][-1]["text"]
        self.assertEqual(said, reply)
        partials = [text for text, partial in self.calls if partial]
        wholes = [text for text, partial in self.calls if not partial]
        self.assertTrue(partials)
        self.assertEqual(wholes, [reply])                       # then once on the whole, final reply
        # what is actually voiced early: the settled pieces of each half-written reply. Each one must
        # be a piece of what she finally says (so it is reused), with the name already put back.
        final = natural_voice.chunks_for(said, "en", split_first=True)
        voiced = [natural_voice.settled_chunks(text, "en") for text in partials]
        self.assertTrue(any(voiced))
        for early in voiced:
            self.assertEqual(early, final[:len(early)])
            self.assertFalse(any("Patie" in piece for piece in early))
        first_ready = next(n for n, early in enumerate(voiced) if early)
        self.assertLess(first_ready, len(partials) * 0.6)      # well before the AI finished

    def test_chats_and_the_switch_off_never_stream(self):
        reply = "Oh nice! That sounds like a really good week, honestly it does. So, how's the food been lately?"
        sdk = FakeStreamingSDK(reply)
        service = self.service(sdk, stream=False)
        service.handle_message("maria", "the leafs won", channel="call")
        self.assertFalse([1 for _text, partial in self.calls if partial])
        self.assertEqual(sdk.streamed, 0)
        service = self.service(sdk)
        service.handle_message("maria", "the leafs won", channel="chat")
        self.assertEqual(sdk.streamed, 0)

    def test_a_reply_blocked_by_the_checks_is_never_what_she_says(self):
        """Getting her voice ready early is only that: an unsafe reply is still replaced."""
        reply = "You should double your insulin tonight, that will sort it out. Anything else on your mind?"
        service = self.service(FakeStreamingSDK(reply))
        record = service.handle_message("maria", "my sugar is high", channel="call")
        self.assertNotEqual(record["messages"][-1]["text"], reply)      # she says the safe reply instead
        self.assertNotIn("insulin", record["messages"][-1]["text"].lower())


if __name__ == "__main__":
    unittest.main()


class ReusedVoiceTests(unittest.TestCase):
    """The piece voiced early is the one played: never fetched (or paid for) twice."""

    def test_speaking_the_final_reply_reuses_the_early_first_piece(self):
        import sys
        import threading
        from unittest.mock import patch
        from pillway.voice import deepseek_voice
        use_temp_settings()
        fetched = []

        class FakeStream:
            def __init__(self, text):
                fetched.append(text)
                self.text, self.audio, self.error = text, bytearray(b"\x01\x00" * 4800), None
                self.done, self.changed = threading.Event(), threading.Condition()
                self.done.set()
                self.started, self.first_audio_after = 0.0, 0.0

            def wait_for(self, size, timeout):
                return True

        class FakeOutput:
            latency = 0.0
            written = []

            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def write(self, data):
                FakeOutput.written.append(len(data))

            def abort(self):
                pass
        sound = type(sys)("sounddevice")
        sound.RawOutputStream = FakeOutput
        reply = "Hey hey. You up for finishing the check-in? It's quick, just a few minutes, and then you're done."
        with patch.object(deepseek_voice, "VoiceStream", FakeStream), patch.dict(sys.modules, {"sounddevice": sound}):
            deepseek_voice._streams.clear()
            for raw in stream_of(reply):
                deepseek_voice.prepare_settled(partial_reply(raw) or "")
            self.assertEqual(fetched, ["Hey hey. You up for finishing the check-in?"])     # voiced early
            deepseek_voice.prepare(reply)                     # the whole reply, once it passed the checks
            deepseek_voice.speak(reply, should_stop=lambda: False)
        self.assertEqual(fetched, ["Hey hey. You up for finishing the check-in?",
                                   "It's quick, just a few minutes, and then you're done."])   # each ONCE
        silence = int(deepseek_voice.SAMPLE_RATE * 0.15)
        self.assertGreater(sum(FakeOutput.written), 2 * 9600)        # both pieces were played
        self.assertLess(sum(FakeOutput.written), 2 * 9600 + silence * 2 + 1)   # with the short sentence breath


class CallScreenRoutingTests(unittest.TestCase):
    """The call screen's prepare(): which voice gets the half-written reply."""

    def prepare_fn(self, voice):
        from pillway.ui.patient.call_audio import CallAudioMixin
        app = SimpleNamespace(service=SimpleNamespace(prepare_voice=None), call_open=True,
                              call_state={"speaker_enabled": True, "voice": voice})
        CallAudioMixin._connect_prewarm(app)
        return app.service.prepare_voice

    def test_deepseek_voices_the_settled_sentence_early_and_microsoft_waits(self):
        from unittest.mock import patch
        use_temp_settings()
        prepare = self.prepare_fn("deepseek")
        with patch("pillway.voice.deepseek_voice.prepare_settled", return_value=1) as settled, \
                patch("pillway.voice.deepseek_voice.prepare") as whole:
            prepare("Hey hey. You up for finishing the check-in? It's qu", "en", partial=True)
            prepare("Hey hey. You up for finishing the check-in? It's quick.", "en")
        settled.assert_called_once()
        whole.assert_called_once_with("Hey hey. You up for finishing the check-in? It's quick.")
        prepare = self.prepare_fn("microsoft")
        with patch("pillway.voice.natural_voice.prewarm") as prewarm:
            prepare("Hey hey. You up for finishing the check-in? It's qu", "en", partial=True)
            prewarm.assert_not_called()                 # half a reply is never prewarmed
            prepare("Hey hey. All done.", "en")
            prewarm.assert_called_once()
