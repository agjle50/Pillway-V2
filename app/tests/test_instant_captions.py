"""Live captions on a call: as close to instant as possible.

Before: the call screen updated about 13 times a second (every 75 ms, a fixed number in the code),
each new word took 0.22 s to fade in, and the patient's own words, once written down, were
replayed one by one at 9 words a second (a 12-word answer took over a second to finish appearing,
although the patient had just said it). Now all three are settings with snappy defaults.
"""
import time
import unittest
from unittest.mock import patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ui.patient import call as call_module  # noqa: E402
from pillway.ui.patient import call_audio  # noqa: E402
from pillway.ui.patient.call import CallMixin  # noqa: E402


class Screen(CallMixin):
    def __init__(self):
        self.call_state = {}


class InstantCaptionTests(unittest.TestCase):
    def test_settings_have_snappy_defaults(self):
        call = use_temp_settings().call
        self.assertLessEqual(call.screen_update_ms, 40, "captions should update at least 25 times a second")
        self.assertLessEqual(call.caption_fade_seconds, 0.12)
        self.assertEqual(call.you_caption_words_per_second, 0.0, "the patient's own words appear at once")

    def test_patient_words_appear_all_at_once(self):
        use_temp_settings()
        screen = Screen()
        self.assertEqual(screen._you_words_due("m1", 12, preview_words=0), 12)

    def test_fade_time_comes_from_the_setting(self):
        settings = use_temp_settings()
        settings.ui.animations, settings.ui.animation_speed = True, 1.0
        settings.call.caption_fade_seconds = 0.1
        self.assertAlmostEqual(call_module.caption_fade(), 0.1)
        settings.ui.animations = False
        self.assertEqual(call_module.caption_fade(), 0)

    def test_call_loop_uses_the_setting_not_a_fixed_75_ms(self):
        settings = use_temp_settings()
        settings.call.screen_update_ms = 33
        self.assertEqual(call_audio.call_tick_ms(), 33)
        source = open(call_audio.__file__, encoding="utf-8").read()
        self.assertNotIn("after(75,", source)


if __name__ == "__main__":
    unittest.main()
