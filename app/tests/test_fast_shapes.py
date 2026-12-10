"""Bug 14: the first time the chat, a call or the pharmacist Log opens, the window froze 1-2 s.

Why: every rounded box (each chat bubble, each card) was painted at 4x its size and shrunk, and a
46-message chat has ~100 differently sized boxes. Only the 4 corners need the smoothing: the
straight edges are the same pixels all along. And the call's picture of Sarah blurred her cheeks
across the whole 4x picture.

These tests check the faster drawing gives THE SAME PIXELS, and does far less work.
"""
import unittest
from unittest import mock

from PIL import Image, ImageChops

from pillway.ui.components import smooth
from pillway.ui.patient import call_art

NAVY, WHITE, GREY = (20, 32, 92, 255), (255, 255, 255, 255), (220, 224, 232, 255)


def biggest_difference(a, b):
    """Largest colour difference the eye could see: both boxes placed on a light and a dark page."""
    worst = 0
    for page in ((255, 255, 255, 255), (20, 32, 92, 255)):
        on_a = Image.alpha_composite(Image.new("RGBA", a.size, page), a)
        on_b = Image.alpha_composite(Image.new("RGBA", b.size, page), b)
        worst = max(worst, *(high for _low, high in ImageChops.difference(on_a, on_b).getextrema()))
    return worst


class FastShapeTests(unittest.TestCase):
    def test_sliced_box_has_the_same_pixels_as_the_full_drawing(self):
        for w, h, radius, fill, outline, line in (
                (700, 420, 30, WHITE, GREY, 1.25),       # Sarah's bubble
                (310, 96, 30, NAVY, NAVY, 1.25),         # patient's bubble
                (900, 64, 32, WHITE, GREY, 2.0),         # chat input (pill)
                (240, 44, 22, (200, 30, 40, 255), None, 0.0),   # red pill button
                (61, 2000, 12, WHITE, None, 0.0),        # tall thin box
                (20, 20, 6, WHITE, GREY, 1.0)):          # tiny box: drawn whole, as before
            with self.subTest(size=(w, h)):
                fast = smooth.rect_image(w, h, radius, fill, outline, line)
                full = smooth.full_image("rect", w, h, radius, fill, outline, line)
                self.assertEqual(fast.size, (w, h))
                # out of 255: invisible. (The old drawing itself already differs by 4 between two heights.)
                self.assertLessEqual(biggest_difference(fast, full), 5)

    def test_a_big_box_paints_only_its_corners_at_4x(self):
        sizes = []
        real_new = Image.new

        def spy(mode, size, *args, **kwargs):
            sizes.append(size)
            return real_new(mode, size, *args, **kwargs)

        with mock.patch.object(smooth.Image, "new", side_effect=spy):
            smooth.rect_image(700, 420, 30, WHITE, GREY, 1.25)
        # before: one 2800 x 1680 picture (16x the box); now: a small corner picture + the box itself
        self.assertLessEqual(max(w * h for w, h in sizes), 700 * 420, "a 700x420 box should not be painted whole at 4x")


class FastAvatarTests(unittest.TestCase):
    def test_the_cheek_blur_only_touches_the_cheeks(self):
        blurred = []
        real_filter = Image.Image.filter

        def spy(image, kind):
            blurred.append(image.size)
            return real_filter(image, kind)

        call_art.avatar.cache_clear()
        with mock.patch.object(Image.Image, "filter", spy):
            picture = call_art.avatar(240)
        self.assertEqual(picture.size, (240, 240))
        self.assertTrue(blurred)
        self.assertLess(max(w * h for w, h in blurred), (240 * 4) ** 2 / 4, "blur the cheek area, not the whole 4x picture")


class VoicePreloadTests(unittest.TestCase):
    def test_voice_libraries_load_in_the_background_at_start(self):
        # Loading the Microsoft voice library takes ~0.7 s on a slow PC. It used to happen the moment
        # a call opened, freezing the call screen; now the app starts it in the background.
        from pillway.voice import tts
        with mock.patch.object(tts, "usable_voices", return_value=["deepseek"]) as check:
            thread = tts.preload("en")
            thread.join(5)
        check.assert_called_once_with("en")
        self.assertTrue(thread.daemon)

    def test_the_app_starts_the_voice_preload(self):
        import inspect
        from pillway import app
        self.assertIn("tts.preload(", inspect.getsource(app.PillwayApp.__init__))


if __name__ == "__main__":
    unittest.main()
