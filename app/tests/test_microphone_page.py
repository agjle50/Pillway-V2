"""Bug 20: the Microphone page.

1. It took ~0.45 s to draw: every redraw asked Windows to test every microphone again. The list
   is now kept for [call] device_list_cache_seconds.
2. With no microphone chosen, BOTH "System default" and "1: Microphone" were ticked (the default
   is device 1). Only the row the patient actually chose is ticked now.
"""
import sys
import types
import unittest
from unittest.mock import patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ui.patient.settings import microphone_row_ticked  # noqa: E402
from pillway.voice import speech_input  # noqa: E402


def fake_sounddevice(calls):
    module = types.SimpleNamespace(PortAudioError=Exception)
    module.query_devices = lambda: calls.append(1) or [{"name": "Mic A", "max_input_channels": 1},
                                                        {"name": "Speakers", "max_input_channels": 0}]
    module.check_input_settings = lambda **kw: None
    return module


class MicrophoneListTests(unittest.TestCase):
    def test_the_device_list_is_not_rescanned_on_every_redraw(self):
        settings = use_temp_settings()
        settings.call.device_list_cache_seconds = 10.0
        speech_input.forget_devices()
        calls = []
        with patch.dict(sys.modules, {"sounddevice": fake_sounddevice(calls)}):
            first = speech_input.input_devices()
            second = speech_input.input_devices()
        self.assertEqual(first, [(0, "Mic A")])
        self.assertEqual(second, first)
        self.assertEqual(len(calls), 1)

    def test_only_the_chosen_row_is_ticked(self):
        # nothing chosen: only "System default"
        self.assertTrue(microphone_row_ticked(None, None))
        self.assertFalse(microphone_row_ticked(None, 1))
        # device 1 chosen: only that row
        self.assertFalse(microphone_row_ticked(1, None))
        self.assertTrue(microphone_row_ticked(1, 1))


if __name__ == "__main__":
    unittest.main()
