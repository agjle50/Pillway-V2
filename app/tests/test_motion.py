import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ui.components.motion import MotionMixin, ease_out  # noqa: E402


class MotionTests(unittest.TestCase):
    def test_ease_out_starts_fast_and_lands_exactly(self):
        self.assertEqual(ease_out(0), 0)
        self.assertEqual(ease_out(1), 1)
        self.assertGreater(ease_out(0.5), 0.5)

    def test_with_animations_off_everything_jumps_to_the_end(self):
        app = SimpleNamespace(_anim_seconds=lambda base: 0.0, after=Mock())
        step, done = Mock(), Mock()
        MotionMixin.tween(app, 0.3, step, done)
        step.assert_called_once_with(1.0)
        done.assert_called_once()
        app.after.assert_not_called()                 # no timers left running

    def test_hover_lift_respects_its_setting(self):
        canvas = Mock()
        settings = SimpleNamespace(ui=SimpleNamespace(animations=True, hover_lift=False, animation_speed=1.0))
        with patch("pillway.ui.components.motion.get_settings", return_value=settings):
            MotionMixin.hover_lift(SimpleNamespace(S=lambda v: v), canvas, "btn")
        canvas.tag_bind.assert_not_called()

    def test_typing_dots_stop_cleanly(self):
        app = SimpleNamespace(_typing_dots=None)
        MotionMixin._typing_tick(app)                  # nothing to animate: no crash, no new timer
        self.assertIsNone(app._typing_job)
