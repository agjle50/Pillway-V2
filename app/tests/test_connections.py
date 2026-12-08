"""Kept-open connections and streamed replies, tested against a real little server on this computer
(no internet, no key, no cost)."""

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ai import connections  # noqa: E402
from pillway.ai.deepseek import DeepSeekClient, read_stream_lines  # noqa: E402

REPLY = {"reply": "Hey Maria! Good to hear from you. So, how's the food been going lately?", "asking": "diet"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"          # keep-alive, like a real API server
    server_version = "Fake"

    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        server.ports.append(self.client_address[1])        # which connection the request came on
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server.bodies.append(body)
        if self.path.endswith("/tts"):
            if server.mode == "error":
                self._send(402, b'{"error": {"message": "Insufficient Balance"}}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "audio/pcm")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for _ in range(5):
                self._chunk(b"\x01\x00" * 2400)          # 0.1 s of sound at a time
            self._chunk(b"")
            return
        if server.mode == "error":
            self._send(401, json.dumps({"error": {"message": "Authentication Fails"}}).encode())
            return
        content = json.dumps(REPLY)
        if body.get("stream") and server.mode != "no_stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            parts = [content[i:i + 7] for i in range(0, len(content), 7)]
            events = [": keep-alive", ""]
            for n, part in enumerate(parts):
                last = n == len(parts) - 1
                events.append("data: " + json.dumps({"choices": [{"delta": {"content": part},
                                                                  "finish_reason": "stop" if last else None}]}))
                events.append("")
            events += ["data: [DONE]", ""]
            for line in events:
                self._chunk((line + "\n").encode())
            self._chunk(b"")
        else:
            self._send(200, json.dumps({"choices": [{"message": {"content": content},
                                                     "finish_reason": "stop"}]}).encode())
        if server.mode == "drop_after":
            self.close_connection = True       # hang up silently, as a server does with idle connections

    def _chunk(self, data):
        self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def _send(self, code, data):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class LocalServerTests(unittest.TestCase):
    def setUp(self):
        self.settings = use_temp_settings(demo_mode=False)
        self.settings.ai.reuse_connections = True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.mode, self.server.ports, self.server.bodies = "normal", [], []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.no_proxy = patch("urllib.request.getproxies", return_value={})
        self.no_proxy.start()
        connections.close_all()

    def tearDown(self):
        self.no_proxy.stop()
        connections.close_all()
        self.server.shutdown()
        self.server.server_close()

    def client(self, **extra):
        return DeepSeekClient("sk-test", base_url=self.url, deepseek_thinking=False, reuse_connections=True, **extra)

    def ask(self, client, **config):
        return client.generate_content("deepseek-flash", "hi", {"system_instruction": "Answer in json.",
                                                                 "response_mime_type": "application/json",
                                                                 **config}).text

    def test_one_connection_is_reused_for_the_next_requests(self):
        client = self.client()
        for _ in range(3):
            self.assertEqual(json.loads(self.ask(client)), REPLY)
        self.assertEqual(len(self.server.ports), 3)
        self.assertEqual(len(set(self.server.ports)), 1)        # all three on ONE connection

    def test_a_connection_the_server_closed_is_retried_once_on_a_fresh_one(self):
        self.server.mode = "drop_after"
        client = self.client()
        self.assertEqual(json.loads(self.ask(client)), REPLY)
        time.sleep(0.1)                                         # the server has hung up by now
        logs = []
        with patch("pillway.debug_log.log", lambda *a, **k: logs.append(a[1])):
            self.assertEqual(json.loads(self.ask(client)), REPLY)  # no error for the patient
        self.assertEqual(len(set(self.server.ports)), 2)
        self.assertIn("kept connection had been closed: sent again on a new one", logs)   # the retry path

    def test_warm_opens_connections_ahead_of_time_and_they_get_used(self):
        connections.warm(self.url + "/v1/chat/completions", 2)
        for _ in range(50):
            if connections.idle_count(self.url + "/v1/chat/completions") == 2:
                break
            time.sleep(0.02)
        self.assertEqual(connections.idle_count(self.url + "/v1/chat/completions"), 2)
        self.ask(self.client())
        self.assertEqual(connections.idle_count(self.url + "/v1/chat/completions"), 2)   # taken, then given back

    def test_old_connections_are_not_reused(self):
        self.settings.ai.keep_connections_seconds = 5.0
        client = self.client()
        self.ask(client)
        with patch("pillway.ai.connections.time.monotonic", return_value=time.monotonic() + 60):
            self.ask(client)
        self.assertEqual(len(set(self.server.ports)), 2)

    def test_errors_still_come_in_plain_words(self):
        self.server.mode = "error"
        with self.assertRaises(RuntimeError) as caught:
            self.ask(self.client())
        self.assertIn("401 the API key was rejected", str(caught.exception))
        self.assertIn("Authentication Fails", str(caught.exception))

    def test_no_server_is_a_connection_error(self):
        client = DeepSeekClient("sk-test", base_url="http://127.0.0.1:9", deepseek_thinking=False,
                                reuse_connections=True)
        with self.assertRaises(ConnectionError):
            self.ask(client)

    def test_a_streamed_reply_arrives_bit_by_bit_and_whole(self):
        seen = []
        client = self.client(stream=True)
        text = self.ask(client, on_partial=seen.append)
        self.assertEqual(json.loads(text), REPLY)
        self.assertTrue(self.server.bodies[-1]["stream"])
        self.assertGreater(len(seen), 5)
        self.assertTrue(all(json.dumps(REPLY).startswith(s) for s in seen))   # each one = the reply so far
        self.assertEqual(seen[-1], json.dumps(REPLY))
        self.ask(client, on_partial=seen.append)
        self.assertEqual(len(set(self.server.ports)), 1)        # streamed replies keep the connection too

    def test_streaming_also_works_without_kept_connections(self):
        seen = []
        client = DeepSeekClient("sk-test", base_url=self.url, deepseek_thinking=False, stream=True)
        self.assertEqual(json.loads(self.ask(client, on_partial=seen.append)), REPLY)
        self.assertTrue(seen)

    def test_a_service_that_ignores_streaming_still_answers(self):
        self.server.mode = "no_stream"
        seen = []
        self.assertEqual(json.loads(self.ask(self.client(stream=True), on_partial=seen.append)), REPLY)
        self.assertEqual(len(self.server.bodies), 1)            # read as it came: no second request

    def test_no_streaming_unless_asked(self):
        self.ask(self.client(stream=True))
        self.assertFalse(self.server.bodies[-1]["stream"])
        self.ask(self.client(), on_partial=lambda text: None)  # this connector wasn't allowed to stream
        self.assertFalse(self.server.bodies[-1]["stream"])

    def test_sarahs_voice_streams_over_a_kept_connection(self):
        from pillway.voice import deepseek_voice
        self.settings.call.deepseek_voice_url = self.url + "/v1/tools/tts"
        self.settings.api_key = "sk-test"
        for text in ("Hey Maria.", "How's the food been?"):
            stream = deepseek_voice.VoiceStream(text)
            self.assertTrue(stream.done.wait(5))
            self.assertIsNone(stream.error)
            self.assertEqual(len(stream.audio), 5 * 4800)        # every bit of the sound arrived
        self.assertEqual(len(set(self.server.ports)), 1)        # both pieces on ONE connection

    def test_a_voice_error_is_kept_for_the_next_voice(self):
        from pillway.voice import deepseek_voice
        self.server.mode = "error"
        self.settings.call.deepseek_voice_url = self.url + "/v1/tools/tts"
        stream = deepseek_voice.VoiceStream("Hey Maria.")
        self.assertTrue(stream.done.wait(5))
        self.assertIn("402", str(stream.error))
        self.assertFalse(stream.audio)

    def test_a_proxy_means_the_old_way(self):
        with patch("urllib.request.getproxies", return_value={"https": "http://proxy:8080"}), \
                patch("urllib.request.proxy_bypass", return_value=False):
            self.assertFalse(connections.usable("https://api.deepseek.com/chat/completions"))
        self.settings.ai.reuse_connections = False
        self.assertFalse(connections.usable(self.url))


class StreamReaderTests(unittest.TestCase):
    def test_keep_alive_notes_and_blank_lines_are_skipped(self):
        lines = [b": keep-alive", b"", b'data: {"choices":[{"delta":{"content":"Hi"}}]}', b"",
                 b'data: {"choices":[{"delta":{"content":" there"},"finish_reason":"stop"}]}', b"data: [DONE]"]
        seen = []
        text, reason = read_stream_lines(lines, time.monotonic() + 5, seen.append)
        self.assertEqual((text, reason, seen), ("Hi there", "stop", ["Hi", "Hi there"]))

    def test_a_broken_callback_never_breaks_the_reply(self):
        def broken(_text):
            raise RuntimeError("voice not ready")
        text, _ = read_stream_lines([b'data: {"choices":[{"delta":{"content":"ok"}}]}'], time.monotonic() + 5,
                                    broken)
        self.assertEqual(text, "ok")

    def test_a_reply_that_takes_too_long_stops(self):
        with self.assertRaises(TimeoutError):
            read_stream_lines([b'data: {"choices":[{"delta":{"content":"ok"}}]}'], time.monotonic() - 1,
                              lambda t: None)

    def test_an_error_in_the_stream_is_reported(self):
        with self.assertRaises(RuntimeError):
            read_stream_lines([b'data: {"error":{"message":"overloaded"}}'], time.monotonic() + 5, lambda t: None)


if __name__ == "__main__":
    unittest.main()
