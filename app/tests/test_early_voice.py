"""Owner (Dec 10): "make Sarah respond even faster". On a call the AI writes her spoken words first
("reply"), then ~0.4 s of notes the patient never hears (readings, possible symptoms...). Her voice
used to wait for all of it. Now the AI's answer is streamed, and her voice starts being made the moment
her words are complete ([ai] stream_call_replies). It is still only PLAYED after the safety checks
pass, exactly as before. No real network call is made here."""
import json
import unittest
from types import SimpleNamespace

from tests.helpers import use_temp_settings
from tests.test_kept_connections import Base, FakeConnection, FakeResponse
from tests.test_natural_conversation import FakeSDK, natural_service, talk

use_temp_settings()

from config.schema import SCHEMA  # noqa: E402
from pillway.ai import deepseek  # noqa: E402
from pillway.core.text_style import humanize  # noqa: E402


class FinishedReplyTests(unittest.TestCase):
    def test_only_a_finished_reply_counts(self):
        self.assertIsNone(deepseek.reply_so_far('{"reply": "Okay, 7.8 this mor'))
        self.assertIsNone(deepseek.reply_so_far('{"heard_as": "x"'))
        self.assertEqual(deepseek.reply_so_far('{"reply": "Okay, 7.8.", "heard'), "Okay, 7.8.")

    def test_quotes_and_new_lines_inside_her_words(self):
        partial = '{"reply": "He said \\"hi\\".\\n\\nAnything else?", "heard_as": ""'
        self.assertEqual(deepseek.reply_so_far(partial), 'He said "hi".\n\nAnything else?')
        self.assertIsNone(deepseek.reply_so_far('{"reply": "He said \\"hi'))

    def test_it_is_a_setting(self):
        self.assertIn("stream_call_replies", SCHEMA["ai"])


def sse(*pieces, finish="stop"):
    lines = [b"data: " + json.dumps({"choices": [{"delta": {"content": p}, "finish_reason": None}]}).encode()
             + b"\n\n" for p in pieces]
    lines.append(b"data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}).encode() + b"\n\n")
    lines.append(b"data: [DONE]\n\n")
    return lines


class StreamedLineResponse(FakeResponse):
    def __init__(self, lines, read_log):
        super().__init__(pieces=lines)
        self._lines, self.read_log = list(lines), read_log

    def readline(self, *_):
        if not self._lines:
            return b""
        self.read_log.append("line")
        return self._lines.pop(0)

    def __iter__(self):
        while True:
            line = self.readline()
            if not line:
                return
            yield line


class StreamingClientTests(Base):
    def test_her_words_are_handed_over_before_the_rest_of_the_answer(self):
        self.settings.ai.keep_connections_open = True
        whole = talk("Okay, 7.8 this morning.", summary_updates=[{"type": "reading", "value": "7.8"}])
        cut = whole.index('"heard_as"')
        log = []
        FakeConnection.replies = [StreamedLineResponse(sse(whole[:10], whole[10:cut + 3], whole[cut + 3:]), log)]
        client = deepseek.DeepSeekClient("sk-test")
        heard = []
        text = client.generate_content("deepseek-flash", "hi", {
            "system_instruction": "Answer in json.", "response_mime_type": "application/json",
            "on_reply": lambda words: heard.append((words, len(log)))}).text
        self.assertEqual(text, whole)                                # the whole answer, as before
        self.assertEqual(heard[0][0], "Okay, 7.8 this morning.")
        self.assertLess(heard[0][1], len(log))                       # before the rest had arrived
        self.assertEqual(len(heard), 1)
        sent = json.loads(FakeConnection.made[0].sent[0][2])
        self.assertTrue(sent["stream"])

    def test_without_a_listener_nothing_is_streamed(self):
        self.settings.ai.keep_connections_open = True
        FakeConnection.replies = [FakeResponse(body=json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode())]
        deepseek.DeepSeekClient("sk-test").generate_content("m", "hi", {"system_instruction": "json"})
        self.assertFalse(json.loads(FakeConnection.made[0].sent[0][2])["stream"])

    def test_a_cut_off_streamed_answer_is_still_an_error(self):
        self.settings.ai.keep_connections_open = True
        FakeConnection.replies = [StreamedLineResponse(sse('{"reply": "Ok', finish="length"), [])]
        with self.assertRaises(ValueError):
            deepseek.DeepSeekClient("sk-test").generate_content("m", "hi", {
                "system_instruction": "json", "response_mime_type": "application/json", "on_reply": print})


class StreamingSDK(FakeSDK):
    streams_reply = True

    def __init__(self, conversation, events):
        super().__init__(conversation)
        self.events = events

    def generate_content(self, model, contents, config):
        answer = super().generate_content(model, contents, config)
        if "How this conversation works" in config["system_instruction"] and config.get("on_reply"):
            config["on_reply"](json.loads(answer.text)["reply"])
            self.events.append("ai finished")
        return SimpleNamespace(text=answer.text)


class CallTests(unittest.TestCase):
    REPLY = "Okay - 7.8 this morning, got it. Anything else on your mind?"

    def run_call(self, stream=True):
        events = []
        service = natural_service(StreamingSDK([talk(self.REPLY), talk(self.REPLY)], events))
        service.brain.client.settings.ai.stream_call_replies = stream
        service.prepare_voice = lambda text, lang: events.append(("voice", text))
        service.handle_message("maria", "My sugar was 7.8 this morning.", channel="call")
        return events

    def test_her_voice_starts_before_the_ai_has_finished(self):
        events = self.run_call()
        self.assertEqual(events[0], ("voice", humanize(self.REPLY)))     # as she will say it
        self.assertLess(events.index(("voice", humanize(self.REPLY))), events.index("ai finished"))

    def test_off_by_setting(self):
        events = self.run_call(stream=False)
        self.assertNotIn("ai finished", events)                    # no listener was given to the AI
        self.assertIn(("voice", humanize(self.REPLY)), events)     # the old, later early-voicing still works


if __name__ == "__main__":
    unittest.main()
