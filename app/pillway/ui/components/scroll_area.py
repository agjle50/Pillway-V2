"""Scrollable areas and small drawing helpers that work on ANY canvas (not just the main one).

Called by: pharmacist screens (flags, care plan editor, log...), patient care plan, tasks.
Why: long lists need scrolling, so they are drawn on a canvas inside a scrollable frame.
Helpers: make_scroll(), finish_scroll(), rr() rounded box, tx() text, btn() button, chip(), draw_toast().
Buttons are at least 44 px tall at normal size (easy to tap) and show a hand cursor.
"""

import tkinter as tk

from .slim_scrollbar import SlimScrollbar

from ..theme import (BORDER, FOCUS, INK, NAVY, PAGE_BG, RED, RED_DARK, RED_TEXT, SHADOW, SURFACE_HIGH, TEXT_DARK,
                     TEXT_MUTED, WHITE)

BUTTON_STYLES = {
    "primary": (RED, WHITE, RED),
    "outline": (WHITE, RED_TEXT, BORDER),
    "ghost": (WHITE, NAVY, BORDER),               # quiet white button with a thin outline
    "white": (WHITE, NAVY, WHITE),                  # for use on tinted surfaces
    "dark": (INK, WHITE, INK),
    "danger": (WHITE, RED_DARK, RED_DARK),
    "green": ("#1e7a46", WHITE, "#1e7a46"),
}


def safe_tag(tag):
    """Canvas tag names must not contain spaces.

    BUG FIX: real Tk splits a tag like "btn::Read aloud" into two tags ("btn::Read" and
    "aloud"), so a click binding on the full name never fires: "Read aloud", "Resolve",
    "Add note"... silently did nothing on Windows. Every space becomes "_".
    """
    return "_".join(str(tag).split())


class ScrollAreaMixin:
    def make_scroll(self, x1, y1, x2, y2, bg=PAGE_BG):
        """Create a scrollable canvas in the box. Draw on the returned canvas, then call finish_scroll()."""
        frame = tk.Frame(self, bg=bg, bd=0, highlightthickness=0)
        canvas = tk.Canvas(frame, bg=bg, bd=0, highlightthickness=0, yscrollincrement=max(1, int(self.S(20))))
        bar_w = max(8, int(self.S(12)))
        bar = SlimScrollbar(frame, command=canvas.yview, width=bar_w, bg=bg)
        canvas.configure(yscrollcommand=bar.set, width=max(1, int(x2 - x1) - bar_w), height=max(1, int(y2 - y1)))
        bar.pack(side="right", fill="y")            # packed first, so it always gets its width
        canvas.pack(side="left", fill="both", expand=True)
        canvas._bar = bar
        canvas._box = (x1, y1, x2, y2)

        def wheel(event):
            step = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
            canvas.yview_scroll(step, "units")
            return "break"
        canvas.bind("<MouseWheel>", wheel)
        bar.bind("<MouseWheel>", wheel)
        canvas.bind("<Button-4>", lambda _e: canvas.yview_scroll(-1, "units"))
        canvas.bind("<Button-5>", lambda _e: canvas.yview_scroll(1, "units"))
        self.c.create_window(x1, y1, window=frame, anchor="nw", width=max(1, int(x2 - x1)), height=max(1, int(y2 - y1)))
        self.embedded_frames.append(frame)
        return canvas

    def finish_scroll(self, canvas, content_height, keep_bottom=False):
        x1, y1, x2, y2 = canvas._box
        height = max(content_height, y2 - y1)
        canvas.configure(scrollregion=(0, 0, int(x2 - x1), int(height)))
        if keep_bottom:
            self.after_idle(lambda: canvas.winfo_exists() and canvas.yview_moveto(1.0))

    # ---- drawing on any canvas ------------------------------------------------------------

    def rr(self, canvas, x1, y1, x2, y2, r, **kw):
        return self.round_box(canvas, x1, y1, x2, y2, r, **kw)

    def _unused_old_rr(self, canvas, x1, y1, x2, y2, r, **kw):
        r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return canvas.create_polygon(pts, smooth=True, **kw)

    def tx(self, canvas, x, y, text, size, color=TEXT_DARK, weight="normal", anchor="nw", width=None, tag=None):
        options = {"text": self.tr(text), "fill": color, "anchor": anchor, "font": self.font(size, weight)}
        if width:
            options["width"] = max(1, width)
        if tag:
            options["tags"] = tag
        return canvas.create_text(x, y, **options)

    def bottom_of(self, canvas, item):
        box = canvas.bbox(item)
        return box[3] if box else 0

    def btn(self, canvas, x1, y1, label, func, kind="ghost", tag=None, size=12, min_w=0, height=None):
        """Draw a button starting at (x1, y1). Returns its right edge x."""
        fill, ink, outline = BUTTON_STYLES[kind]
        label = self.tr(label)
        tag = safe_tag(tag or f"btn::{id(func)}::{label}::{x1:.0f}::{y1:.0f}")
        height = height or self.S(38)
        probe = canvas.create_text(0, -1000, text=label, font=self.font(size, "bold"))
        box = canvas.bbox(probe)
        canvas.delete(probe)
        width = max(min_w, (box[2] - box[0]) + self.S(28) if box else self.S(100))
        self.rr(canvas, x1, y1, x1 + width, y1 + height, height / 2, fill=fill, outline=outline,
                width=max(1, self.S(1.3)), tags=tag)
        canvas.create_text(x1 + width / 2, y1 + height / 2, text=label, fill=ink, font=self.font(size, "bold"), tags=tag)
        self.bind_click(canvas, tag, func)
        return x1 + width

    def bind_click(self, canvas, tag, func):
        canvas.tag_bind(tag, "<Button-1>", lambda _e: self._invoke_clickable(func))
        canvas.tag_bind(tag, "<Enter>", lambda _e: canvas.configure(cursor="hand2"))
        canvas.tag_bind(tag, "<Leave>", lambda _e: canvas.configure(cursor=""))

    def chip(self, canvas, x, y, label, fg=TEXT_DARK, bg="#eef1f6", size=10):
        """A small rounded label. Returns its right edge x."""
        probe = canvas.create_text(0, -1000, text=label, font=self.font(size, "bold"))
        box = canvas.bbox(probe)
        canvas.delete(probe)
        width = (box[2] - box[0]) + self.S(16) if box else self.S(60)
        self.rr(canvas, x, y, x + width, y + self.S(22), self.S(11), fill=bg, outline="")
        canvas.create_text(x + width / 2, y + self.S(11), text=label, fill=fg, font=self.font(size, "bold"))
        return x + width

    def draw_toast(self):
        """Short confirmation at the bottom centre ("Saved", "Flag resolved").

        BUG FIX: in the chat the bottom centre is covered by the text box (Tk always draws
        real widgets on top of canvas drawings), so the message looked cut off underneath it.
        In the chat it is drawn in the strip under the chat title instead.
        """
        cx, y = (self.sw + self.w) / 2, self.h - self.S(46)
        chat_y = self._chat_toast_y
        if self.chat_open and chat_y is not None:
            cx, y = self._chat_toast_x, chat_y
        item = self.c.create_text(cx, y, text=self.tr(self.toast), fill=WHITE, font=self.font(13, "bold"), tags="toast")
        box = self.c.bbox(item)
        pad = self.S(16)
        self.rrect(box[0] - pad, box[1] - self.S(8), box[2] + pad, box[3] + self.S(8), self.S(14),
                   fill=INK, outline=SHADOW, tags="toast")
        self.c.tag_raise("toast")
        self.c.tag_raise(item)  # the words go above their dark box

    def flash_light(self, message):
        """Show a toast WITHOUT redrawing the page (so the chat doesn't jump back to the bottom)."""
        self.c.delete("toast")
        self.toast = message
        self.draw_toast()
        self._toast_token += 1
        token = self._toast_token

        def clear():
            if token == self._toast_token:
                self.toast = ""
                self.c.delete("toast")
        self.after(1800, clear)

    def focus_ring(self, canvas, x1, y1, x2, y2):
        return self.rr(canvas, x1 - 3, y1 - 3, x2 + 3, y2 + 3, self.S(10), fill="", outline=FOCUS, width=2)

    def section_title(self, canvas, x, y, title, subtitle=""):
        self.tx(canvas, x, y, title, 20, INK, "bold")
        if subtitle:
            self.tx(canvas, x, y + self.S(32), subtitle, 12, TEXT_MUTED)
        return y + self.S(64 if subtitle else 40)
