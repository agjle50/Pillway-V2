"""Cloudflare speech was slow (owner's call, Dec 10: 5.1 s and 8.0 s from the end of a sentence to its
words). Measured on this PC: one request takes 1 to 3.6 s, and a fresh secure connection for every
request adds about 1.1 s (median 2.4 s -> 1.3 s with a kept-open one). Three fixes, each a setting:
- connections are kept open and reused ([call] cloudflare_keep_connection);
- a request with no answer after [call] cloudflare_race_after_seconds is sent again, first answer wins;
- requests run side by side ([call] cloudflare_parallel_requests): the final words never wait behind an
  early guess that turned out out-of-date (that was the 8 s turn).
No real network call is made here."""
import http.client
import json
import math
import threading
import time
import unittest
from unittest import mock

import numpy as np

from tests.helpers import use_temp_settings

use_temp_settings()

from config.schema import SCHEMA  # noqa: E402
from pillway.voice import cloudflare_speech, whisper_input  # noqa: E402

GOOD = {"success": True, "result": {"text": " hi", "segments": [{"text": " hi"}]}}


class RaceTests(unittest.TestCase):
    def setUp(self):
        self.settings = use_temp_settings()
        self.settings.cloudflare_api_token, self.settings.cloudflare_account_id = "cf-test", "acct"
        self.settings.call.cloudflare_race_after_seconds = 0.2
        self.settings.call.cloudflare_model = "@cf/openai/whisper-large-v3-turbo"   # Whisper-shaped answers
        self.calls = []

    def model(self, post):
        return cloudflare_speech.CloudflareModel(self.settings, post=post)

    def test_a_slow_request_is_raced_by_a_second_one(self):
        def post(url, headers, body, timeout):
            self.calls.append(time.monotonic())
            if len(self.calls) == 1:
                time.sleep(1.5)                       # the stalled one
            return GOOD
        started = time.monotonic()
        segments, _ = self.model(post).transcribe(np.zeros(800, dtype=np.float32))
        self.assertEqual([s.text for s in segments], [" hi"])
        self.assertEqual(len(self.calls), 2)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_a_quick_answer_is_not_sent_twice(self):
        def post(url, headers, body, timeout):
            self.calls.append(1)
            return GOOD
        self.model(post).transcribe(np.zeros(800, dtype=np.float32))
        time.sleep(0.3)
        self.assertEqual(len(self.calls), 1)

    def test_a_failed_first_try_still_lets_the_second_win(self):
        def post(url, headers, body, timeout):
            self.calls.append(1)
            if len(self.calls) == 1:
                time.sleep(0.4)
                raise OSError("connection reset")
            return GOOD
        segments, _ = self.model(post).transcribe(np.zeros(800, dtype=np.float32))
        self.assertEqual([s.text for s in segments], [" hi"])

    def test_racing_can_be_switched_off(self):
        self.settings.call.cloudflare_race_after_seconds = 0

        def post(url, headers, body, timeout):
            self.calls.append(1)
            time.sleep(0.4)
            return GOOD
        self.model(post).transcribe(np.zeros(800, dtype=np.float32))
        self.assertEqual(len(self.calls), 1)


class FakeConnection:
    made = []

    def __init__(self, host, timeout=None, **kw):
        self.host, self.sock, self.fail_next = host, None, False
        FakeConnection.made.append(self)

    def connect(self):
        self.sock = mock.Mock()

    def request(self, method, path, body, headers):
        if self.sock is None:
            self.connect()
        if self.fail_next:
            self.fail_next = False
            raise http.client.RemoteDisconnected("idle connection closed by the server")
        self.path = path

    def getresponse(self):
        response = mock.Mock(status=200, will_close=False)
        response.read.return_value = json.dumps(GOOD).encode()
        return response

    def close(self):
        self.sock = None


class KeptConnectionTests(unittest.TestCase):
    def setUp(self):
        FakeConnection.made = []
        cloudflare_speech.drop_connections()
        patcher = mock.patch.object(cloudflare_speech.http.client, "HTTPSConnection", FakeConnection)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(cloudflare_speech.drop_connections)
        self.url = "https://api.cloudflare.com/client/v4/accounts/a/ai/run/@cf/openai/whisper"

    def test_the_connection_is_reused(self):
        for _ in range(3):
            self.assertEqual(cloudflare_speech.kept_post(self.url, {}, b"{}", 5), GOOD)
        self.assertEqual(len(FakeConnection.made), 1)
        self.assertEqual(FakeConnection.made[0].path, "/client/v4/accounts/a/ai/run/@cf/openai/whisper")

    def test_a_connection_the_server_closed_is_replaced_without_an_error(self):
        cloudflare_speech.kept_post(self.url, {}, b"{}", 5)
        FakeConnection.made[0].fail_next = True
        self.assertEqual(cloudflare_speech.kept_post(self.url, {}, b"{}", 5), GOOD)
        self.assertEqual(len(FakeConnection.made), 2)

    def test_two_requests_at_once_get_their_own_connections(self):
        gate = threading.Barrier(2)
        real = FakeConnection.request

        def slow(conn, *a):
            real(conn, *a)
            gate.wait(timeout=2)
        with mock.patch.object(FakeConnection, "request", slow):
            threads = [threading.Thread(target=cloudflare_speech.kept_post, args=(self.url, {}, b"{}", 5))
                       for _ in range(2)]
            [t.start() for t in threads]
            [t.join(3) for t in threads]
        self.assertEqual(len(FakeConnection.made), 2)

    def test_warm_up_opens_a_connection_before_the_first_sentence(self):
        cloudflare_speech.warm_up()
        self.assertEqual(len(FakeConnection.made), 1)
        self.assertIsNotNone(FakeConnection.made[0].sock)
        cloudflare_speech.kept_post(self.url, {}, b"{}", 5)
        self.assertEqual(len(FakeConnection.made), 1)          # the first sentence used it

    def test_the_model_uses_kept_connections_unless_switched_off(self):
        settings = use_temp_settings()
        self.assertIs(cloudflare_speech.CloudflareModel(settings).post, cloudflare_speech.kept_post)
        settings.call.cloudflare_keep_connection = False
        self.assertIsNot(cloudflare_speech.CloudflareModel(settings).post, cloudflare_speech.kept_post)


class SideBySideTests(unittest.TestCase):
    def test_cloudflare_requests_run_side_by_side_local_whisper_one_at_a_time(self):
        settings = use_temp_settings()
        self.assertEqual(whisper_input.whisper_workers(cloudflare_speech.CloudflareModel(settings)),
                         settings.call.cloudflare_parallel_requests)
        self.assertEqual(whisper_input.whisper_workers(mock.Mock(spec=["transcribe"])), 1)


class DeepgramTests(unittest.TestCase):
    """Measured on the owner's PC with Sarah's voice saying patient lines: Cloudflare's Deepgram Nova-3
    wrote each one in 0.25-0.36 s (whisper-large-v3-turbo: 1.4-3.2 s), with the same words. It's the
    choice for [call] cloudflare_model = "@cf/deepgram/nova-3"."""
    def setUp(self):
        self.settings = use_temp_settings()
        self.settings.cloudflare_api_token, self.settings.cloudflare_account_id = "cf-test", "acct"
        self.settings.call.cloudflare_model = "@cf/deepgram/nova-3"
        self.sent = []

    def model(self, transcript, confidence=0.93):
        def post(url, headers, body, timeout):
            self.sent.append({"url": url, "headers": headers, "body": body})
            return {"success": True, "result": {"results": {"channels": [{"alternatives": [
                {"transcript": transcript, "confidence": confidence}]}]}}}
        return cloudflare_speech.CloudflareModel(self.settings, post=post)

    def test_the_request_is_raw_audio_with_punctuation_and_the_medicine_names(self):
        self.model("Yeah.").transcribe(np.zeros(16000, dtype=np.float32), language="en",
                                      initial_prompt="Metformin, Ramipril. Sarah asked: how are you?")
        sent = self.sent[0]
        import urllib.parse
        url = urllib.parse.urlsplit(sent["url"])
        self.assertTrue(url.path.endswith("/ai/run/@cf/deepgram/nova-3"))
        query = urllib.parse.parse_qs(url.query)
        self.assertEqual(query["punctuate"], ["true"])
        self.assertEqual(query["smart_format"], ["true"])
        self.assertEqual(query["language"], ["en"])
        self.assertNotIn("numerals", query)          # "138 over 88" came back as "1 38 over 88" with it
        self.assertIn("Metformin", query["keyterm"])
        self.assertEqual(sent["headers"]["Content-Type"], "audio/wav")
        self.assertEqual(sent["body"][:4], b"RIFF")                     # the WAV itself, not JSON

    def test_its_answer_reads_like_a_whisper_answer(self):
        segments, _ = self.model("My sugar was 7.8 this morning.", 0.9).transcribe(np.zeros(800, dtype=np.float32))
        self.assertEqual([s.text for s in segments], [" My sugar was 7.8 this morning."])
        self.assertAlmostEqual(segments[0].avg_logprob, math.log(0.9))
        self.assertEqual(segments[0].no_speech_prob, 0.0)

    def test_silence_is_no_words(self):
        segments, _ = self.model("").transcribe(np.zeros(800, dtype=np.float32))
        self.assertEqual(list(segments), [])

    def test_the_apps_filters_still_work(self):
        raw = np.zeros(8000, dtype=np.int16).tobytes()
        self.assertEqual(whisper_input.transcribe(self.model("I take Ramipril."), raw, "en"), "I take Ramipril.")

    def test_kept_connections_keep_the_options(self):
        FakeConnection.made = []
        cloudflare_speech.drop_connections()
        with mock.patch.object(cloudflare_speech.http.client, "HTTPSConnection", FakeConnection):
            cloudflare_speech.kept_post("https://api.cloudflare.com/x/run/@cf/deepgram/nova-3?punctuate=true",
                                        {}, b"RIFF", 5)
        cloudflare_speech.drop_connections()
        self.assertEqual(FakeConnection.made[0].path, "/x/run/@cf/deepgram/nova-3?punctuate=true")


class SettingsTests(unittest.TestCase):
    def test_they_are_settings(self):
        for name in ("cloudflare_keep_connection", "cloudflare_race_after_seconds", "cloudflare_parallel_requests"):
            self.assertIn(name, SCHEMA["call"])


if __name__ == "__main__":
    unittest.main()
