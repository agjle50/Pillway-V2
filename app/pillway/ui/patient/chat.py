"""The chat page with Sarah: message bubbles, red/amber flags, quick replies, read-aloud, input box.

Called by: ui/patient/dashboard.py when the chat is open (Check up -> Chat).
Concerning messages turn red (urgent) or amber (watch) WITH an icon and words, never colour alone.
Every Sarah message has "Read aloud" and "Copy". "Sarah is typing…" shows while she replies.
"""

import random
import time
import tkinter as tk

from config import get_settings

from ...storage.chat_history import format_chat_time, local_date_label
from ..theme import (AMBER, AMBER_SOFT, BORDER, CHAT_BG, INK, NAV_ICON, NAVY, RED, RED_SOFT, RED_TEXT, TEXT_DARK,
                     TEXT_MUTED, TEXT_SUBTLE, WHITE)

# Flag labels under a patient's message: (label background, label colour, icon, words). Never colour alone.
FLAG_LABELS = {1: (RED_SOFT, RED_TEXT, "flag", "chat.shared_urgent"), 2: (AMBER_SOFT, AMBER, "alert", "chat.shared_watch")}
def shown_text(message, lang):
    """A message in the patient's current language (its translation when there is one)."""
    if message.get("role") == "sarah" and message.get("lang", "en") != lang and message.get(f"text_{lang}"):
        return message[f"text_{lang}"]
    return message["text"]


def shown_quick(message, lang):
    if message.get("lang", "en") != lang and message.get(f"quick_{lang}"):
        return message[f"quick_{lang}"]
    return message.get("quick", [])


def start_pacing(app, record):
    """The patient just sent a message: Sarah first READS it (no dots yet), then TYPES.
    (She used to show "Sarah is responding" the instant you pressed send, which felt robotic.)"""
    ui = get_settings().ui
    if not getattr(ui, "chat_realistic_pacing", True):
        app._chat_pace = None
        return
    low = float(getattr(ui, "chat_read_seconds_min", 0.6))
    high = max(low, float(getattr(ui, "chat_read_seconds_max", 1.3)))
    now = time.monotonic()
    app._chat_pace = {"patient": app.patient_id, "typing_at": now + random.uniform(low, high), "reveal_at": None,
                      "known": {m["id"] for m in record["messages"]}}


def chat_pacing(app, record, now=None):
    """What the chat shows right now: (record with Sarah's new reply held back while she is still
    "typing" it, whether the typing dots show, seconds until the next change or None).

    Her reply appears once she has "typed" for as long as a reply that long takes (chat_typing_*),
    counted from when the dots appeared. A slow AI adds nothing: the wait overlaps with it.
    An URGENT reply (911, the pharmacist alerted) is never held back."""
    busy = app.patient_id in app.service.busy
    pace = getattr(app, "_chat_pace", None)
    if not pace or pace["patient"] != app.patient_id:
        return record, busy, None
    now = time.monotonic() if now is None else now
    new = [m for m in record["messages"] if m["id"] not in pace["known"] and m["role"] == "sarah"]
    urgent = any(m.get("about_tier") == 1 or m.get("tier") == 1 for m in new)
    if (not busy and not new) or urgent:
        app._chat_pace = None                  # nothing came (an error) or it's urgent: no waiting
        return record, busy, None
    if new and not busy and pace["reveal_at"] is None:
        ui = get_settings().ui
        words = sum(len(m["text"].split()) for m in new)
        typing = words / max(0.1, float(getattr(ui, "chat_typing_words_per_second", 12.0)))
        typing = min(float(getattr(ui, "chat_typing_max_seconds", 2.5)),
                     max(float(getattr(ui, "chat_typing_min_seconds", 1.2)), typing))
        pace["reveal_at"] = max(now, pace["typing_at"] + typing)
    if pace["reveal_at"] is not None and now >= pace["reveal_at"]:
        app._chat_pace = None
        return record, False, None
    hidden = {m["id"] for m in new}
    shown = dict(record, messages=[m for m in record["messages"] if m["id"] not in hidden]) if hidden else record
    typing_now = now >= pace["typing_at"]
    check = float(getattr(get_settings().ui, "chat_reply_check_seconds", 0.1))   # is her reply back yet?
    wake = pace["typing_at"] if not typing_now else (pace["reveal_at"] or now + check)
    return shown, typing_now, max(0.03, wake - now)


class ChatMixin:
    def draw_chat_page(self, x1, y1, x2, y2):
        record, self._chat_typing_shown, wake = chat_pacing(self, self.record)
        job = getattr(self, "_chat_pace_job", None)
        if job:
            self.after_cancel(job)
            self._chat_pace_job = None
        if wake is None and self._chat_typing_shown:      # no pacing: still watch for her reply
            wake = float(getattr(get_settings().ui, "chat_reply_check_seconds", 0.1))
        if wake is not None:          # redraw when the dots should appear / her reply should show
            self._chat_pace_job = self.after(int(wake * 1000), self._chat_pace_tick)
        self.c.create_rectangle(x1 + 1, y1 + 1, x2 - 1, y2 - 1, fill=CHAT_BG, outline="")
        header_y = y1 + self.S(42)
        self.c.create_rectangle(x1 + self.S(10), header_y - self.S(22), x1 + self.S(52), header_y + self.S(22),
                                fill=CHAT_BG, outline=CHAT_BG, tags="chat_back")
        self.draw_icon("back", x1 + self.S(30), header_y, self.S(24), INK, "chat_back")
        self.clickable("chat_back", self.close_chat)
        self.text(x1 + self.S(62), header_y, self.t("chat.title"), 20, INK, "bold")
        if not record["consent"]["accepted"]:
            self.draw_consent(x1, header_y + self.S(40), x2, y2)
            return
        self._draw_progress(record, x2, header_y)
        date_y = header_y + self.S(46)
        self._chat_toast_x, self._chat_toast_y = (x1 + x2) / 2, header_y + self.S(23)  # where toasts show
        self.text((x1 + x2) / 2, date_y, local_date_label(lang=self.lang), 10, TEXT_MUTED, "bold", anchor="center")

        input_h = self.S(64)
        input_y = y2 - self.S(22) - input_h
        quick = self._quick_replies(record)
        quick_layout = self._layout_quick_replies(quick, x1 + self.S(28), x2 - self.S(28))
        quick_h = (quick_layout[-1][2] + self.S(60)) if quick_layout else 0
        area = self.make_scroll(x1 + self.S(8), date_y + self.S(16), x2 - self.S(8), input_y - quick_h - self.S(8), CHAT_BG)
        self.chat_message_canvas = area
        height = self._draw_messages(area, record, x2 - x1 - self.S(16))
        fresh = getattr(self, "_chat_fresh_height", 0)
        self.finish_scroll(area, height, keep_bottom=not fresh)
        if fresh:   # new message(s): the view glides down to them instead of jumping
            self.after_idle(lambda: area.winfo_exists() and self.glide_to_bottom(area, fresh))
        if quick_layout:
            self._draw_quick_replies(quick_layout, input_y - quick_h)
        self._draw_input(x1, x2, input_y, input_h)

    def _chat_pace_tick(self):
        """BUG FIX: the dots stayed up to 0.7 s after her reply was ready (nothing looked until the next
        live-sync check). Now a tiny check runs often, and the chat is redrawn only when it matters."""
        self._chat_pace_job = None
        if not getattr(self, "chat_open", False):
            return
        if self.patient_id in self.service.busy and getattr(self, "_chat_typing_shown", False):
            check = float(getattr(get_settings().ui, "chat_reply_check_seconds", 0.1))
            self._chat_pace_job = self.after(round(check * 1000), self._chat_pace_tick)
            return                    # dots already up, reply not back: nothing to redraw
        self.render()

    # ---- pieces -----------------------------------------------------------------------

    def _draw_progress(self, record, x2, y):
        last = next((m for m in reversed(record["messages"]) if m["role"] == "sarah"), None)
        progress = (last or {}).get("progress", "")
        right = x2 - self.S(24)
        if progress:
            item = self.text(right, y, progress, 13, TEXT_MUTED, "bold", anchor="e")
            right = self.c.bbox(item)[0] - self.S(18)
        convo = record["conversation"]
        if convo["stage"] in ("questions", "wrap_up") and (convo["question_index"] > 0 or convo["stage"] == "wrap_up"):
            item = self.text(right, y, "‹ " + self.t("chat.back"), 14, RED_TEXT, "bold", anchor="e", tag="chat_go_back")
            self.clickable("chat_go_back", self.go_back_one_question)

    def _draw_messages(self, canvas, record, width):
        size = 17 * get_settings().patient.text_size
        bubble_w = min(width * 0.74, self.S(680))  # keeps lines short enough to read comfortably
        y = self.S(16)
        messages = record["messages"]
        if not messages:
            self.tx(canvas, width / 2, self.S(48), self.t("chat.empty"), 17, TEXT_MUTED, anchor="n")
        previous = None
        # Messages that weren't on screen last time slide up and fade in (not the whole history when
        # the chat opens: those are already "seen").
        seen = getattr(self, "_chat_seen", None)
        if seen is None or seen[0] != self.patient_id:
            seen = self._chat_seen = (self.patient_id, {m["id"] for m in messages})
        animate = get_settings().ui.animations and getattr(get_settings().ui, "chat_message_animation", True)
        fresh_from = None
        for message in messages:
            same_sender = previous is not None and previous["role"] == message["role"]
            new = message["id"] not in seen[1]
            last_item = max(canvas.find_all() or (0,))
            top = y
            y = self._draw_bubble(canvas, message, y, width, bubble_w, size, show_avatar=not same_sender)
            if new:
                seen[1].add(message["id"])
                fresh_from = top if fresh_from is None else fresh_from
                if animate:
                    items = [item for item in canvas.find_all() if item > last_item]
                    self.rise_in(canvas, items, fade_from=NAVY if message["role"] == "patient" else WHITE)
            y += self.S(10 if same_sender else 20)
            previous = message
        typing_top = y
        if getattr(self, "_chat_typing_shown", self.patient_id in self.service.busy):
            y = self._draw_typing(canvas, y)
            if not getattr(self, "_typing_was_shown", False):
                fresh_from = typing_top if fresh_from is None else fresh_from
            self._typing_was_shown = True
        else:
            self._typing_was_shown = False
            self.stop_typing_dots()
        self._chat_fresh_height = (y - fresh_from) if fresh_from is not None else 0
        return y + self.S(10)

    def _draw_typing(self, canvas, y):
        """'Sarah is responding' with three dots that hop one after another (like texting)."""
        name = get_settings().branding.assistant_name
        last_item = max(canvas.find_all() or (0,))
        self._draw_avatar(canvas, self.S(30), y + self.S(24))
        label = self.tx(canvas, self.S(80), y + self.S(24), self.t("chat.typing").replace("{assistant}", name),
                        15, TEXT_MUTED, anchor="w")
        right = canvas.bbox(label)[2] if canvas.bbox(label) else self.S(240)
        r, gap = self.S(4.5), self.S(14)
        dots = []
        for index in range(3):
            cx, cy = right + self.S(16) + index * gap, y + self.S(26)
            dots.append((canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=TEXT_SUBTLE, outline=""), cx, cy, r))
        box = self.rr(canvas, self.S(58), y, right + self.S(16) + 2 * gap + self.S(22), y + self.S(48), self.S(24),
                      fill=WHITE, outline=BORDER)
        canvas.tag_lower(box)
        if not getattr(self, "_typing_was_shown", False):      # the bubble pops in once, then just hops
            dot_items = {dot[0] for dot in dots}       # the dots are placed by their own animation
            self.rise_in(canvas, [item for item in canvas.find_all() if item > last_item and item not in dot_items],
                         distance=10, seconds=0.24, fade_from=WHITE)
        self.start_typing_dots(canvas, dots, TEXT_SUBTLE, RED)
        return y + self.S(64)

    def _draw_avatar(self, canvas, cx, cy):
        r = self.S(18)
        canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=RED, outline="")
        name = get_settings().branding.assistant_name
        self.tx(canvas, cx, cy, name[:1].upper(), 15, WHITE, "bold", anchor="center")

    def _draw_bubble(self, canvas, message, y, width, bubble_w, size, show_avatar=True):
        """Patient messages: solid navy on the right. Sarah's: white cards on the left with her initial."""
        mine = message["role"] == "patient"
        pad = self.S(18)
        text = shown_text(message, getattr(self, "lang", "en")).strip()
        # Fit the bubble to its words (short replies get short bubbles), within the max width.
        probe = canvas.create_text(0, -2000, text=text, font=self.font(size), width=bubble_w - 2 * pad, anchor="nw")
        box = canvas.bbox(probe)
        canvas.delete(probe)
        natural = (box[2] - box[0]) + 2 * pad if box else bubble_w
        flagged = mine and message.get("tier") in FLAG_LABELS
        smallest = self.S(380) if flagged else self.S(150) if mine else self.S(300)  # room for the flag label/buttons
        bubble_w = min(bubble_w, max(natural, smallest))
        if mine:
            x1 = width - bubble_w - self.S(12)
            fill, ink, meta, outline = NAVY, WHITE, NAV_ICON, NAVY
        else:
            x1 = self.S(58)
            fill, ink, meta, outline = WHITE, TEXT_DARK, TEXT_SUBTLE, BORDER
            if show_avatar:
                self._draw_avatar(canvas, self.S(30), y + self.S(22))
        inner_w = bubble_w - 2 * pad
        top = y + pad
        if not mine and show_avatar:
            self.tx(canvas, x1 + pad, top, get_settings().branding.assistant_name, 14, INK, "bold")
        self.tx(canvas, x1 + bubble_w - pad, top, format_chat_time(message["time"], lang=self.lang), 12, meta, anchor="ne")
        if not mine and show_avatar:
            top += self.S(26)
        else:
            top += self.S(22)
        body = self.tx(canvas, x1 + pad, top, text, size, ink, width=inner_w)
        bottom = self.bottom_of(canvas, body) + self.S(14)
        tier = message.get("tier") if mine else None
        if tier in FLAG_LABELS:
            soft, strong, icon, key = FLAG_LABELS[tier]
            label = self.tx(canvas, x1 + pad + self.S(34), bottom + self.S(17), self.t(key), 14, strong, "bold",
                            anchor="w")
            lx2 = canvas.bbox(label)[2] + self.S(14)
            pill = self.rr(canvas, x1 + pad, bottom, lx2, bottom + self.S(34), self.S(17), fill=soft, outline="")
            canvas.tag_lower(pill)
            self.draw_icon_on(canvas, icon, x1 + pad + self.S(18), bottom + self.S(17), self.S(18), strong)
            bottom += self.S(46)
        if not mine:
            right = x1 + pad - self.S(10)
            if get_settings().patient.read_aloud:     # [patient] read_aloud: show this button or not
                right = self.btn(canvas, x1 + pad, bottom, self.t("chat.read_aloud"),
                                 lambda text=text: self.read_aloud(text), "white", size=14, height=self.S(40))
            self.btn(canvas, right + self.S(10), bottom, self.t("chat.copy"),
                     lambda text=text: self.copy_chat_message(text), "white", size=14, height=self.S(40))
            bottom += self.S(52)
            if message.get("source") == "offline":
                item = self.tx(canvas, x1 + pad, bottom, self.t("chat.offline"), 13, TEXT_MUTED, width=inner_w)
                bottom = self.bottom_of(canvas, item) + self.S(10)
        rect = self.rr(canvas, x1, y, x1 + bubble_w, bottom + self.S(4), self.S(24), fill=fill, outline=outline,
                       width=max(1, self.S(1)))
        canvas.tag_lower(rect)
        return bottom + self.S(4)

    def draw_icon_on(self, canvas, kind, cx, cy, size, color):
        """Draw one of our vector icons on another canvas (temporarily swap the target)."""
        main = self.c
        self.c = canvas
        try:
            self.draw_icon(kind, cx, cy, size, color, None)
        finally:
            self.c = main

    def _quick_replies(self, record):
        if not get_settings().patient.quick_replies or self.patient_id in self.service.busy:
            return []
        last = record["messages"][-1] if record["messages"] else None
        return shown_quick(last, getattr(self, "lang", "en")) if last and last["role"] == "sarah" else []

    def _layout_quick_replies(self, options, x1, x2):
        """Place the reply chips in rows (wrapping instead of dropping the ones that don't fit)."""
        placed, x, row, gap = [], x1, 0, self.S(10)
        for index, option in enumerate(options):
            probe = self.c.create_text(0, -500, text=option, font=self.font(15, "bold"))
            width = self.c.bbox(probe)[2] - self.c.bbox(probe)[0] + self.S(40)
            self.c.delete(probe)
            if x + width > x2 and x > x1:
                x, row = x1, row + 1
            placed.append((index, option, row * self.S(58), x, min(width, x2 - x1)))
            x += width + gap
        return placed

    def _draw_quick_replies(self, layout, y):
        for index, option, dy, x, width in layout:
            tag = f"quick::{index}"
            top = y + dy + self.S(4)
            self.rrect(x, top, x + width, top + self.S(48), self.S(8), fill=WHITE, outline=NAVY,
                       width=self.S(1.6), tags=tag)
            self.text(x + width / 2, top + self.S(24), option, 15, NAVY, "bold", anchor="center", tag=tag)
            self.clickable(tag, lambda text=option: self.send_quick_reply(text))

    def _draw_input(self, x1, x2, input_y, input_h):
        left, right = x1 + self.S(28), x2 - self.S(28)
        # Google-style search-bar message box: tinted pill, navy outline while typing
        self.rrect(left, input_y, right, input_y + input_h, self.S(8), fill=WHITE, outline=BORDER,
                   width=self.S(2), tags="chat_input_box")
        entry = tk.Entry(self, relief="flat", bd=0, font=self.font(17), fg=TEXT_DARK, insertbackground=INK,
                         highlightthickness=0, bg=WHITE)
        entry.insert(0, self.chat_draft or self.chat_placeholder)
        if not self.chat_draft:
            entry.configure(fg=TEXT_MUTED)
        entry.bind("<FocusIn>", lambda e: (self.recolor("chat_input_box", outline=NAVY),
                                           self.chat_focus_in(e)))
        entry.bind("<FocusOut>", lambda e: (self.recolor("chat_input_box", outline=BORDER),
                                            self.chat_focus_out(e)))
        entry.bind("<Return>", self.send_chat_message)
        self.chat_entry = entry
        self.c.create_window(left + self.S(28), input_y + input_h / 2, width=max(20, right - left - self.S(160)),
                             height=self.S(36), window=entry, anchor="w")
        mid = input_y + input_h / 2
        r = self.S(23)
        mic_x, send_x = right - self.S(88), right - self.S(34)
        if get_settings().patient.voice_input:
            self._chat_mic_pos = (mic_x, mid, r)
            self._draw_chat_mic()
            self.clickable("chat_mic", self.voice_typing)
        busy = self.patient_id in self.service.busy
        send_bg = TEXT_SUBTLE if busy else RED
        self.c.create_oval(send_x - r, mid - r, send_x + r, mid + r, fill=send_bg, outline="", tags="chat_send")
        self.draw_icon("send", send_x, mid, self.S(20), WHITE, "chat_send", bg=send_bg)
        self.clickable("chat_send", self.send_chat_message)
        status = (
            getattr(self, "voice_typing_status", "")
            or ("" if busy else self.t("chat.saved") if self.record["messages"] else "")
        )
        self.text(left + self.S(24), input_y + input_h + self.S(13), status, 13, TEXT_MUTED,
                  tag="chat_voice_status")
