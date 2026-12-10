"""Text in the chat (and other scrolling lists) blinked: gone for a split second, then back.
Every redraw destroyed the scrolling area (a real window inside the app) and built a new one,
which Windows shows empty for a moment before its words are drawn; the chat also showed the top
of the conversation for a moment before jumping to the newest message. Now a scrolling area in the
same place is kept and only its contents are redrawn."""
import tkinter as tk
import unittest

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ui.components.scroll_area import ScrollAreaMixin  # noqa: E402


class Host(ScrollAreaMixin):
    def __init__(self, root):
        self.root = root
        self.c = tk.Canvas(root, width=400, height=400)
        self.c.pack()
        self.embedded_frames = []

    def S(self, value):
        return value

    def __getattr__(self, name):            # tk.Frame(self, ...) needs a real parent widget
        return getattr(self.root, name)


class NoBlinkTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.host = Host(self.root)
        self.host._tk = self.root.tk
        self.host._w = self.root._w
        self.host.children = self.root.children

    def tearDown(self):
        self.root.destroy()

    def redraw(self, box):
        host = self.host
        host.start_redraw_keeping_scrolls()
        canvas = host.make_scroll(*box)
        canvas.create_text(10, 10, text="Hello Maria")
        host.finish_scroll(canvas, 600, keep_bottom=True)
        host.drop_unused_scrolls()
        return canvas

    def test_the_same_scrolling_area_survives_a_redraw(self):
        first = self.redraw((10, 10, 300, 300))
        second = self.redraw((10, 10, 300, 300))
        self.assertIs(first, second)
        self.assertTrue(second.winfo_exists())
        self.assertEqual(len(second.find_all()), 1)                 # old words gone, new ones drawn
        self.assertEqual(len(self.host.c.find_withtag("scroll_window")), 1)

    def test_a_moved_area_is_rebuilt_and_the_old_one_removed(self):
        first = self.redraw((10, 10, 300, 300))
        second = self.redraw((20, 10, 300, 300))
        self.assertIsNot(first, second)
        self.assertFalse(first.winfo_exists())
        self.assertEqual(len(self.host.c.find_withtag("scroll_window")), 1)

    def test_other_drawings_are_cleared(self):
        self.redraw((10, 10, 300, 300))
        self.host.c.create_text(5, 5, text="old header")
        self.redraw((10, 10, 300, 300))
        self.assertEqual([self.host.c.type(i) for i in self.host.c.find_all()], ["window"])

    def test_the_newest_message_is_shown_straight_away(self):
        """No idle 'jump to the bottom' after the area is drawn at the top."""
        self.redraw((10, 10, 300, 300))
        canvas = self.redraw((10, 10, 300, 300))
        self.assertGreater(canvas.yview()[0], 0.0)


if __name__ == "__main__":
    unittest.main()
