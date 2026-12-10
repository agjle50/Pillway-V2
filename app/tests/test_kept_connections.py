"""Owner (Dec 10): "make Sarah respond even faster, she keeps saying 'Sarah is thinking'".
Measured on the owner's PC, one call turn after the patient's words are written down:
AI reply ~1.6 s + voice start ~1.7 s. Of that, ~0.3 s each was opening a brand-new secure connection
to DeepSeek (the voice: 0.33 s connect + 1.25 s for its first sound). DeepSeek keeps an idle connection
open for at least 60 s, longer than a call's pauses. So connections are now kept open and reused, and
opened as a call starts ([ai] keep_connections_open). No real network call is made here."""
import io
import json
import os
import unittest
import urllib.error
from unittest import mock

from tests.helpers import use_temp_settings

use_temp_settings()

from config import get_settings  # noqa: E402
from config.schema import SCHEMA  # noqa: E402
from pillway import net  # noqa: E402


class FakeResponse:
    def __init__(self, status=200, body=b"{}", will_close=False, pieces=None):
        self.status, self.reason, self.will_close = status, "OK" if status == 200 else "Bad", will_close
        self.headers = {}
        self._data = io.BytesIO(body if pieces is None else b"".join(pieces))
        self._pieces = list(pieces or [])

    def read(self, n=-1):
        return self._data.read(n)

    def read1(self, n=-1):
        if self._pieces:
            piece = self._pieces.pop(0)
            self._data.read(len(piece))
            return piece
        return self._data.read(n)

    def getheader(self, name, default=None):
        return default


class FakeConnection:
    made = []
    replies = []

    def __init__(self, host, timeout=None, context=None):
        self.host, self.sock, self.fail_next, self.sent = host, None, False, []
        FakeConnection.made.append(self)

    def connect(self):
        self.sock = mock.Mock()

    def request(self, method, path, body=None, headers=None):
        if self.sock is None:
            self.connect()
        if self.fail_next:
            self.fail_next = False
            raise ConnectionResetError("the server closed the idle connection")
        self.sent.append((method, path, body, headers))

    def getresponse(self):
        return FakeConnection.replies.pop(0) if FakeConnection.replies else FakeResponse(body=b'{"ok": true}')

    def close(self):
        self.sock = None


class Base(unittest.TestCase):
    def setUp(self):
        self.settings = use_temp_settings()
        self.settings.ai.keep_connections_open = True
        FakeConnection.made, FakeConnection.replies = [], []
        net.drop_all()
        for patcher in (mock.patch.object(net.http.client, "HTTPSConnection", FakeConnection),
                        mock.patch.dict(os.environ, {}, clear=False)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
            os.environ.pop(name, None)
        self.addCleanup(net.drop_all)


class PoolTests(Base):
    URL = "https://api.deepseek.com/chat/completions"

    def test_one_connection_is_reused(self):
        for _ in range(3):
            self.assertEqual(net.post_json(self.URL, b"{}", {}, 10), {"ok": True})
        self.assertEqual(len(FakeConnection.made), 1)
        self.assertEqual(FakeConnection.made[0].sent[0][1], "/chat/completions")

    def test_a_connection_the_server_dropped_is_replaced_silently(self):
        net.post_json(self.URL, b"{}", {}, 10)
        FakeConnection.made[0].fail_next = True
        self.assertEqual(net.post_json(self.URL, b"{}", {}, 10), {"ok": True})
        self.assertEqual(len(FakeConnection.made), 2)

    def test_errors_look_exactly_like_before(self):
        FakeConnection.replies = [FakeResponse(401, json.dumps({"error": {"message": "bad key"}}).encode())]
        with self.assertRaises(urllib.error.HTTPError) as caught:
            net.post_json(self.URL, b"{}", {}, 10)
        self.assertEqual(caught.exception.code, 401)
        self.assertIn(b"bad key", caught.exception.read())

    def test_a_connection_the_server_will_close_is_not_kept(self):
        FakeConnection.replies = [FakeResponse(body=b"{}", will_close=True)]
        net.post_json(self.URL, b"{}", {}, 10)
        net.post_json(self.URL, b"{}", {}, 10)
        self.assertEqual(len(FakeConnection.made), 2)

    def test_warm_up_opens_connections_before_they_are_needed(self):
        net.warm("https://api.deepseek.com", count=2)
        self.assertEqual(len(FakeConnection.made), 2)
        self.assertTrue(all(c.sock is not None for c in FakeConnection.made))
        net.post_json(self.URL, b"{}", {}, 10)
        self.assertEqual(len(FakeConnection.made), 2)          # used a warm one

    def test_off_by_setting_or_behind_a_proxy(self):
        self.assertTrue(net.enabled(self.URL))
        self.settings.ai.keep_connections_open = False
        self.assertFalse(net.enabled(self.URL))
        self.settings.ai.keep_connections_open = True
        os.environ["HTTPS_PROXY"] = "http://proxy.example:8080"      # only urllib knows proxies
        self.assertFalse(net.enabled(self.URL))
        os.environ.pop("HTTPS_PROXY")
        self.assertFalse(net.enabled("http://localhost:11434/v1/chat/completions"))   # local AI: plain http

    def test_it_is_a_setting(self):
        self.assertIn("keep_connections_open", SCHEMA["ai"])


class AIClientTests(Base):
    def test_the_ai_uses_the_kept_connection_and_keeps_its_error_messages(self):
        from pillway.ai.deepseek import DeepSeekClient
        client = DeepSeekClient("sk-test")
        FakeConnection.replies = [FakeResponse(body=json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode()),
                                  FakeResponse(402, json.dumps({"error": {"message": "no money"}}).encode())]
        client.post({"x": 1}, 10)
        with self.assertRaises(RuntimeError) as caught:
            client.post({"x": 1}, 10)
        self.assertIn("402", str(caught.exception))
        self.assertIn("no money", str(caught.exception))
        self.assertEqual(len(FakeConnection.made), 1)


class VoiceTests(Base):
    def test_sarahs_voice_streams_on_a_kept_connection(self):
        from pillway.voice import deepseek_voice
        self.settings.api_key = "sk-test"
        FakeConnection.replies = [FakeResponse(pieces=[b"\x01\x00" * 100, b"\x02\x00" * 100]),
                                  FakeResponse(pieces=[b"\x03\x00" * 50])]
        first = deepseek_voice.VoiceStream("Hello there.")
        first.done.wait(5)
        second = deepseek_voice.VoiceStream("Okay.")
        second.done.wait(5)
        self.assertIsNone(first.error)
        self.assertEqual(bytes(first.audio), b"\x01\x00" * 100 + b"\x02\x00" * 100)
        self.assertEqual(bytes(second.audio), b"\x03\x00" * 50)
        self.assertEqual(len(FakeConnection.made), 1)
        self.assertEqual(FakeConnection.made[0].sent[0][1], "/v1/tools/tts")



class CallStartTests(Base):
    def test_a_call_opens_the_ai_connections_while_sarah_says_hello(self):
        from pillway.ui.patient import call_audio
        self.settings.ai.provider, self.settings.ai.demo_mode = "deepseek", False
        with mock.patch.object(call_audio, "voice_works", return_value=True), \
                mock.patch("pillway.voice.tts.choose_voice", return_value="deepseek"), \
                mock.patch.object(net, "warm") as warm, \
                mock.patch("threading.Thread") as thread:
            call_audio.lock_voice({}, "en")
            thread.call_args.kwargs["target"]()          # run the background step here
        warm.assert_called_once()
        self.assertIn("api.deepseek.com", warm.call_args.args[0])
        self.assertEqual(warm.call_args.kwargs["count"], 2)    # the reply and the safety check, side by side


if __name__ == "__main__":
    unittest.main()
