"""Small, smooth animations used all over the app (settings: [ui] in settings.toml).

Called by: the chat (Sarah is responding, new messages), every button (hover lift) and every
scroll box (smooth scrolling). Everything runs on Tk's own clock (after(16) = about 60 frames a
second) and only MOVES or RECOLOURS items that are already drawn, so it stays cheap.

All of them switch off with [ui] animations = false, and get faster/slower with animation_speed.
If the screen is redrawn mid-animation, the old items are gone: the animation simply stops (each
step checks that its canvas and items still exist).
"""

import math
import time
import tkinter as tk

from config import get_settings

FRAME_MS = 16


def _frame():
    """[ui] animation_frame_ms in settings.toml."""
    try:
        return max(8, int(get_settings().ui.animation_frame_ms))
    except Exception:
        return FRAME_MS


def ease_out(p):
    """Fast at first, then settles gently (cubic)."""
    return 1 - (1 - p) ** 3


class MotionMixin:
    # ---- the basic tween ----------------------------------------------------------------------

    def tween(self, seconds, step, done=None, delay=0.0):
        """Call step(eased 0..1) every frame for `seconds` (scaled by animation_speed), then done().
        With animations off, jumps straight to the end."""
        duration = self._anim_seconds(seconds)
        if not duration:
            try:
                step(1.0)
            except tk.TclError:
                pass
            if done:
                done()
            return
        start = time.monotonic() + delay

        def tick():
            p = (time.monotonic() - start) / duration
            if p < 0:
                self.after(_frame(), tick)
                return
            p = min(1.0, p)
            try:
                step(ease_out(p))
            except tk.TclError:          # the screen was redrawn: these items are gone
                return
            if p < 1:
                self.after(_frame(), tick)
            elif done:
                done()
        tick()

    # ---- things appearing -------------------------------------------------------------------

    def rise_in(self, canvas, items, distance=14, seconds=0.32, delay=0.0, fade_from=None):
        """New items glide up into place; their text fades in from `fade_from` (the colour behind)."""
        items = [item for item in items if item]
        if not items or not self._anim_seconds(seconds):
            return
        distance = self.S(distance)
        texts = []
        if fade_from:
            for item in items:
                try:
                    if canvas.type(item) == "text":
                        texts.append((item, canvas.itemcget(item, "fill")))
                except tk.TclError:
                    pass
        for item in items:
            canvas.move(item, 0, distance)
        for item, colour in texts:
            canvas.itemconfigure(item, fill=fade_from)
        moved = [distance]

        def step(p):
            target = distance * (1 - p)
            for item in items:
                canvas.move(item, 0, target - moved[0])
            moved[0] = target
            for item, colour in texts:
                canvas.itemconfigure(item, fill=self._blend_color(fade_from, colour, min(1.0, p * 1.4)))
        self.tween(seconds, step, delay=delay)

    def slide_in(self, canvas, items, dx, seconds=0.3, fade_from=None):
        """Items glide in sideways from `dx` px away (negative = from the left), text fading in."""
        items = [item for item in items if item]
        if not items or not dx or not self._anim_seconds(seconds):
            return
        texts = []
        if fade_from:
            for item in items:
                try:
                    if canvas.type(item) == "text":
                        texts.append((item, canvas.itemcget(item, "fill")))
                except tk.TclError:
                    pass
        for item in items:
            canvas.move(item, dx, 0)
        for item, _colour in texts:
            canvas.itemconfigure(item, fill=fade_from)
        moved = [dx]

        def step(p):
            target = dx * (1 - p)
            for item in items:
                canvas.move(item, target - moved[0], 0)
            moved[0] = target
            for item, colour in texts:
                canvas.itemconfigure(item, fill=self._blend_color(fade_from, colour, min(1.0, p * 1.3)))
        self.tween(seconds, step)

    # ---- buttons: a little lift under the mouse ----------------------------------------------

    def hover_lift(self, canvas, tag):
        """The item(s) under `tag` rise a couple of pixels while the mouse is over them, smoothly."""
        ui = get_settings().ui
        if not (ui.animations and getattr(ui, "hover_lift", True)):
            return
        lift = self.S(getattr(ui, "hover_lift_pixels", 2))
        state = {"at": 0.0, "goal": 0.0, "job": None}

        def step():
            state["job"] = None
            gap = state["goal"] - state["at"]
            move = gap if abs(gap) < 0.3 else gap * min(1.0, 0.3 * ui.animation_speed)
            try:
                canvas.move(tag, 0, move)
            except tk.TclError:
                return
            state["at"] += move
            if state["at"] != state["goal"]:
                state["job"] = self.after(_frame(), step)

        def aim(goal):
            state["goal"] = goal
            if state["job"] is None:
                step()
        canvas.tag_bind(tag, "<Enter>", lambda _e: aim(-lift), add="+")
        canvas.tag_bind(tag, "<Leave>", lambda _e: aim(0.0), add="+")

    # ---- scrolling ---------------------------------------------------------------------------

    def smooth_scroll(self, canvas, pixels):
        """Glide a scroll box by `pixels` instead of jumping (several wheel clicks add up)."""
        region = canvas.cget("scrollregion").split()
        total = float(region[3]) if len(region) == 4 else 0.0
        view = max(1, canvas.winfo_height())
        if total <= view:
            return
        ui = get_settings().ui
        if not (ui.animations and getattr(ui, "smooth_scrolling", True)):
            canvas.yview_scroll(int(math.copysign(1, pixels)), "units")
            return
        glide = getattr(canvas, "_glide", None)
        now_top = canvas.yview()[0] * total
        if glide is None:
            glide = canvas._glide = {"goal": now_top, "job": None}
        glide["goal"] = max(0.0, min(total - view, glide["goal"] + pixels))

        def step():
            glide["job"] = None
            try:
                top = canvas.yview()[0] * total
            except tk.TclError:
                return
            gap = glide["goal"] - top
            if abs(gap) < 1:
                canvas.yview_moveto(glide["goal"] / total)
                canvas._glide = None
                return
            canvas.yview_moveto((top + gap * min(1.0, 0.28 * ui.animation_speed)) / total)
            try:
                stuck = abs(canvas.yview()[0] * total - top) < 0.5
            except tk.TclError:
                return
            if stuck:
                # BUG FIX ("a tiny gap at the top"): Tk snaps the view to its scroll step (20 px), so
                # a small last move was rounded back and the glide stuck ~20 px short. Land on the goal.
                canvas.yview_moveto(glide["goal"] / total)
                canvas._glide = None
                return
            glide["job"] = self.after(_frame(), step)
        if glide["job"] is None:
            step()

    def glide_to_bottom(self, canvas, from_bottom):
        """Start `from_bottom` pixels above the end of a scroll box and glide down to the end
        (the chat, when a new message arrives)."""
        region = canvas.cget("scrollregion").split()
        total = float(region[3]) if len(region) == 4 else 0.0
        view = max(1, canvas.winfo_height())
        end = max(0.0, total - view)
        start = max(0.0, end - from_bottom)
        if not total or start >= end or not self._anim_seconds(0.3):
            canvas.yview_moveto(1.0)
            return
        canvas.yview_moveto(start / total)
        self.tween(0.34, lambda p: canvas.yview_moveto((start + (end - start) * p) / total))

    # ---- "Sarah is responding" -----------------------------------------------------------------

    def start_typing_dots(self, canvas, dots, base_colour, bright_colour):
        """Three dots that bounce one after another, like someone typing on the other end.
        dots: [(item, cx, cy, r)]. Runs until the dots are no longer on screen."""
        self._typing_dots = (canvas, dots, base_colour, bright_colour)
        if getattr(self, "_typing_job", None) or not get_settings().ui.animations:
            return
        self._typing_started = time.monotonic()
        self._typing_tick()

    def _typing_tick(self):
        self._typing_job = None
        current = getattr(self, "_typing_dots", None)
        if not current:
            return
        canvas, dots, base, bright = current
        speed = get_settings().ui.animation_speed
        t = (time.monotonic() - self._typing_started) * speed
        height = self.S(5)
        try:
            for index, (item, cx, cy, r) in enumerate(dots):
                phase = (t * 1.4 - index * 0.15) % 1.0           # one hop every ~0.7 s, staggered
                lift = math.sin(phase / 0.55 * math.pi) if phase < 0.55 else 0.0
                y = cy - height * lift
                canvas.coords(item, cx - r, y - r, cx + r, y + r)
                canvas.itemconfigure(item, fill=self._blend_color(base, bright, lift))
        except tk.TclError:              # redrawn: the new dots (if any) were registered again
            self._typing_dots = None
            return
        self._typing_job = self.after(_frame() * 2, self._typing_tick)

    def stop_typing_dots(self):
        self._typing_dots = None
