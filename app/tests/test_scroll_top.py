"""Scrolling the chat up stopped a little short of the top (user's log #3).

Tk snaps a scroll box to its scroll step (20 px). The smooth glide moved ~28% of the way each
frame; near the top that's under half a step, Tk rounded it back, and the glide got stuck ~20 px
below the top for good. This fake canvas snaps exactly like Tk does.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ui.components.motion import MotionMixin  # noqa: E402

STEP, TOTAL, VIEW = 20, 2000.0, 400


class SnappingCanvas:
    """Like a Tk canvas with yscrollincrement=20: the top snaps to the nearest 20 px."""
    def __init__(self, top):
        self.top = top

    def cget(self, _):
        return f"0 0 500 {int(TOTAL)}"

    def winfo_height(self):
        return VIEW

    def yview(self):
        return (self.top / TOTAL, (self.top + VIEW) / TOTAL)

    def yview_moveto(self, fraction):
        y = max(0.0, min(TOTAL - VIEW, fraction * TOTAL))
        self.top = int((y + STEP / 2) // STEP * STEP)

    def yview_scroll(self, *_):
        pass


def glide(start, pixels):
    canvas = SnappingCanvas(start)
    jobs = []
    app = SimpleNamespace(after=lambda _ms, fn: jobs.append(fn) or len(jobs))
    settings = SimpleNamespace(ui=SimpleNamespace(animations=True, smooth_scrolling=True, animation_speed=1.0))
    with patch("pillway.ui.components.motion.get_settings", return_value=settings):
        MotionMixin.smooth_scroll(app, canvas, pixels)
        for _ in range(200):                 # run the animation frames
            if not jobs:
                break
            jobs.pop(0)()
    return canvas, jobs


class ScrollTopTests(unittest.TestCase):
    def test_wheel_up_reaches_the_very_top(self):
        canvas, jobs = glide(120, -300)
        self.assertEqual(canvas.top, 0)
        self.assertEqual(jobs, [])           # and the animation stops (no endless timer)

    def test_wheel_down_reaches_the_very_bottom(self):
        canvas, jobs = glide(TOTAL - VIEW - 120, 300)
        self.assertEqual(canvas.top, TOTAL - VIEW)
        self.assertEqual(jobs, [])


if __name__ == "__main__":
    unittest.main()
