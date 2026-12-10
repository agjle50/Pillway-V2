"""Scrollable areas and small drawing helpers that work on ANY canvas (not just the main one).

Called by: pharmacist screens (flags, care plan editor, log...), patient care plan, tasks.
Why: long lists need scrolling, so they are drawn on a canvas inside a scrollable frame.
Helpers: make_scroll(), finish_scroll(), rr() rounded box, tx() text, btn() button, chip(), draw_toast().
Buttons are at least 44 px tall at normal size (easy to tap) and show a hand cursor.
"""

import tkinter as tk

from .slim_scrollbar import SlimScrollbar

from ..theme import (BORDER, INK, NAVY, PAGE_BG, RED, RED_DARK, RED_TEXT, SHADOW, TEXT_DARK, TEXT_MUTED, WHITE)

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
    # BUG FIX (text blinking): every redraw destroyed each scrolling area (a real window inside the
    # app) and built a new one, which Windows shows empty for a split second before its words are
    # drawn. Now an area in the same place is KEPT across a redraw and only its contents are redrawn.

    def start_redraw_keeping_scrolls(self):
        """Clear the main canvas for a redraw, but keep the scrolling areas for make_scroll() to reuse."""
        self._spare_scrolls = list(getattr(self, "_spare_scrolls", [])) + list(self.embedded_frames)
        self.embedded_frames = []
        keep = set(self.c.find_withtag("scroll_window"))
        gone = [item for item in self.c.find_all() if item not in keep]
        if gone:
            self.c.delete(*gone)

    def drop_unused_scrolls(self):
        """After a redraw: remove the kept scrolling areas this screen didn't use."""
        for frame in getattr(self, "_spare_scrolls", []):
            window = getattr(frame, "_window_item", None)
            if window:
                self.c.delete(window)
            if frame.winfo_exists():
                frame.destroy()
        self._spare_scrolls = []

    def _reuse_scroll(self, x1, y1, x2, y2, bg):
        key = (round(x1), round(y1), round(x2), round(y2), bg)
        for frame in getattr(self, "_spare_scrolls", []):
            if getattr(frame, "_scroll_key", None) == key and frame.winfo_exists():
                self._spare_scrolls.remove(frame)
                canvas = frame._scroll_canvas
                canvas.delete("all")
                canvas._kept = True                      # it has been on screen: its size is known
                canvas.yview_moveto(0)                   # as a new area would start
                self.c.coords(frame._window_item, x1, y1)   # (the page may have scrolled it)
                self.c.itemconfigure(frame._window_item, state="normal", tags=("scroll_window",))
                self.embedded_frames.append(frame)
                return canvas
        return None

    def make_scroll(self, x1, y1, x2, y2, bg=PAGE_BG):
        """Create a scrollable canvas in the box. Draw on the returned canvas, then call finish_scroll()."""
        reused = self._reuse_scroll(x1, y1, x2, y2, bg)
        if reused is not None:
            return reused
        frame = tk.Frame(self, bg=bg, bd=0, highlightthickness=0)
        canvas = tk.Canvas(frame, bg=bg, bd=0, highlightthickness=0, yscrollincrement=max(1, int(self.S(20))))
        bar_w = max(8, int(self.S(12)))
        bar = SlimScrollbar(frame, command=canvas.yview, width=bar_w, bg=bg)
        canvas.configure(yscrollcommand=bar.set, width=max(1, int(x2 - x1) - bar_w), height=max(1, int(y2 - y1)))
        bar.pack(side="right", fill="y")            # packed first, so it always gets its width
        canvas.pack(side="left", fill="both", expand=True)
        canvas._bar = bar
        canvas._box = (x1, y1, x2, y2)

        step_px = max(1, int(self.S(20))) * 3        # one wheel click glides about 60 px

        def wheel(event):
            step = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
            self._wheel(canvas, step * step_px)
            return "break"
        canvas.bind("<MouseWheel>", wheel)
        bar.bind("<MouseWheel>", wheel)
        canvas.bind("<Button-4>", lambda _e: self._wheel(canvas, -step_px))
        canvas.bind("<Button-5>", lambda _e: self._wheel(canvas, step_px))
        frame._window_item = self.c.create_window(x1, y1, window=frame, anchor="nw", width=max(1, int(x2 - x1)),
                                                  height=max(1, int(y2 - y1)), tags=("scroll_window",))
        frame._scroll_key = (round(x1), round(y1), round(x2), round(y2), bg)
        frame._scroll_canvas = canvas
        self.embedded_frames.append(frame)
        return canvas

    def _wheel(self, canvas, pixels):
        smooth_scroll = getattr(self, "smooth_scroll", None)
        if smooth_scroll:
            smooth_scroll(canvas, pixels)
        else:
            canvas.yview_scroll(1 if pixels > 0 else -1, "units")

    def finish_scroll(self, canvas, content_height, keep_bottom=False):
        x1, y1, x2, y2 = canvas._box
        height = max(content_height, y2 - y1)
        canvas.configure(scrollregion=(0, 0, int(x2 - x1), int(height)))
        if keep_bottom:
            if getattr(canvas, "_kept", False):
                canvas.yview_moveto(1.0)       # a kept area: straight to the newest, no jump on screen
            else:                              # a brand-new one only knows its size once shown
                self.after_idle(lambda: canvas.winfo_exists() and canvas.yview_moveto(1.0))

    # ---- drawing on any canvas ------------------------------------------------------------

    def rr(self, canvas, x1, y1, x2, y2, r, **kw):
        return self.round_box(canvas, x1, y1, x2, y2, r, **kw)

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
        lift = getattr(self, "hover_lift", None)
        if lift:
            lift(canvas, tag)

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
        close = self.S(26)                       # room on the right for the X
        item = self.c.create_text(cx - close / 2, y, text=self.tr(self.toast), fill=WHITE, font=self.font(13, "bold"),
                                  tags="toast")
        box = self.c.bbox(item)
        pad = self.S(16)
        self.rrect(box[0] - pad, box[1] - self.S(8), box[2] + pad + close, box[3] + self.S(8), self.S(14),
                   fill=INK, outline=SHADOW, tags="toast")
        xx = box[2] + pad / 2 + close / 2
        self.c.create_text(xx, y, text="×", fill="#b9bac6", font=self.font(16, "bold"), tags=("toast", "toast_x"))
        self.clickable("toast_x", self.dismiss_toast)
        self.c.tag_raise("toast")
        self.c.tag_raise(item)  # the words go above their dark box
        self.c.tag_raise("toast_x")

    def toast_ms(self):
        from config import get_settings
        return int(get_settings().ui.toast_seconds * 1000)

    def dismiss_toast(self):
        """The X on a pop-up: close it now (no page redraw, so nothing jumps)."""
        self._toast_token += 1
        self.toast = ""
        self.c.delete("toast")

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
        self.after(self.toast_ms(), clear)

    def section_title(self, canvas, x, y, title, subtitle=""):
        self.tx(canvas, x, y, title, 20, INK, "bold")
        if subtitle:
            self.tx(canvas, x, y + self.S(32), subtitle, 12, TEXT_MUTED)
        return y + self.S(64 if subtitle else 40)
