"""Sarah's last words ("Take care") were cut off on Windows (user's log #3).

DeepSeek's audio has NO silence after the last word, and a sound card can drop the last bit of
audio still in its buffer when the player closes. So a short silence is played after the last
piece: if anything gets dropped, it's the silence, never her words.
"""
import sys
import types
import unittest
from unittest import mock

from pillway.voice import deepseek_voice


class FakeOut:
    latency = 0.1
    played = []

    def __init__(self, **_):
        FakeOut.played = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def write(self, data):
        FakeOut.played.append(bytes(data))

    def abort(self):
        pass


class FakeStream:
    def __init__(self, audio):
        import threading
        self.audio = bytearray(audio)
        self.done = threading.Event()
        self.done.set()
        self.changed = threading.Condition()
        self.error = None
        self.started = 0.0
        self.first_audio_after = 0.1

    def wait_for(self, size, timeout):
        return True


def play(stop=lambda: False, pad=0.3):
    speech = b"\x10\x10" * 24000                     # 1 s of "speech" that runs to the very end
    fake = types.SimpleNamespace(RawOutputStream=FakeOut)
    settings = mock.MagicMock()
    settings.call.deepseek_voice_end_padding_seconds = pad
    settings.call.deepseek_voice_start_buffer_seconds = 0.25
    settings.call.deepseek_voice_first_audio_seconds = 8
    with mock.patch.dict(sys.modules, {"sounddevice": fake}), \
            mock.patch.object(deepseek_voice, "_get", lambda chunk: FakeStream(speech)), \
            mock.patch.object(deepseek_voice, "get_settings", lambda: settings):
        deepseek_voice.speak("Okay, that's it for today. Take care.", stop)
    return b"".join(FakeOut.played), speech


class VoiceTailTests(unittest.TestCase):
    def test_all_her_words_then_a_moment_of_silence(self):
        played, speech = play()
        self.assertTrue(played.startswith(speech))
        tail = played[len(speech):]
        self.assertGreaterEqual(len(tail), int(24000 * 0.3) * 2)
        self.assertEqual(tail.strip(b"\x00"), b"")

    def test_no_padding_when_switched_off(self):
        played, speech = play(pad=0.0)
        self.assertEqual(played, speech)

    def test_no_padding_after_she_was_interrupted(self):
        calls = [0]

        def stop():
            calls[0] += 1
            return calls[0] > 3
        played, _ = play(stop)
        self.assertNotIn(b"\x00\x00" * 2400, played)


if __name__ == "__main__":
    unittest.main()
