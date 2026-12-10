"""Check up -> Call: a hands-free voice call with Sarah.

Called by: ui/patient/dashboard.py when self.call_open is True.
Layout (top to bottom, all centred, phone-call style): Sarah's illustrated avatar (her mouth
moves while she speaks); her name; the call timer; a small equalizer that moves with whoever is
talking; one status word ("Listening", "Speaking…"); the last two caption lines; and three round
buttons: Mute / Speaker / End. If no voice is heard for a while (or there's no microphone),
a small Pillway card appears top-right saying you may be muted or the mic isn't working.
Artwork: ui/patient/call_art.py. Microphone and session logic: ui/patient/call_audio.py.
"""

import math
import time

from config import get_settings

from ..theme import INK, WHITE
from . import call_art

CALL_BG = "#f0703a"         # plain-shapes fallback (no Pillow)
CALL_GREY = "#fff1e8"
CALL_RED = "#e5383b"
SILENCE_SECONDS = 8         # show "we can't hear you" after this long without a voice
EQ_BARS = 9             # the equalizer in the middle of the call screen
EQ_GAP = 9
EQ_WIDTH = 6
EQ_MIN = 6              # resting height (a dot)
EQ_MAX = 64



def caption_fade():
    """How long a new caption word fades in (seconds); 0 when animations are off."""
    ui = get_settings().ui
    if not ui.animations:
        return 0
    return float(getattr(get_settings().call, "caption_fade_seconds", 0.1)) / max(0.25, ui.animation_speed)


def current_paragraph(text, count):
    """(which paragraph, its words so far) for the first `count` words of `text`: the paragraph
    the last of those words is in. Paragraphs are separated by a blank line (or a line break)."""
    import re
    paragraphs = [p.split() for p in re.split(r"\n", text or "") if p.split()]
    if not paragraphs:
        return 0, []
    seen = 0
    for index, words in enumerate(paragraphs):
        if count <= seen + len(words) or index == len(paragraphs) - 1:
            return index, words[:max(0, count - seen)]
        seen += len(words)
    return 0, []

class CallMixin:
    # ---- artwork (cached PhotoImages) ------------------------------------------------------

    def _call_photo(self, key, make):
        cache = self.__dict__.setdefault("_call_photo_cache", {})
        if key not in cache:
            from PIL import ImageTk
            if len(cache) > 40:
                cache.clear()
            cache[key] = ImageTk.PhotoImage(make(), master=self)
        return cache[key]

    def _art_ok(self):
        import os
        return call_art.available() and not os.environ.get("PILLWAY_PLAIN_SHAPES")

    # ---- the screen ----------------------------------------------------------------------

    def draw_call_preview(self, x1, y1, x2, y2):
        w, h = round(x2 - x1), round(y2 - y1)
        art = self._art_ok()
        if art:
            self.c.create_image(round(x1), round(y1), anchor="nw",
                                image=self._call_photo(("bg", w, h), lambda: call_art.background(w, h)))
        else:
            self.rrect(x1, y1, x2, y2, self.S(8), fill=CALL_BG, outline=CALL_BG)
        if not self.record["consent"]["accepted"]:
            self.draw_consent(x1, y1, x2, y2)
            return
        if not self.call_state:
            self._begin_call()
        state = self.call_state
        cx = (x1 + x2) / 2

        # Sarah: avatar, name, and the call timer right under it (like a phone call)
        size = round(min(self.S(150), h * 0.22))
        avatar_y = y1 + self.S(56) + size / 2
        if art:
            closed = self._call_photo(("avatar", size, False), lambda: call_art.avatar(size, False))
            opened = self._call_photo(("avatar", size, True), lambda: call_art.avatar(size, True))
            state["avatar_images"] = (closed, opened)
            self.c.create_image(round(cx), round(avatar_y), image=closed, tags="call_avatar")
        else:
            r = size / 2
            self.circle(self.c, cx - r, avatar_y - r, cx + r, avatar_y + r, fill="#fff6ee")
            self.text(cx, avatar_y, "S", 40, INK, "bold", anchor="center")
        name = get_settings().branding.assistant_name
        name_y = avatar_y + size / 2 + self.S(32)
        self.text(cx, name_y, name, 30, WHITE, "bold", anchor="center")
        self.text(cx, name_y + self.S(32), self._call_clock(), 15, CALL_GREY, anchor="center", tag="call_timer")

        # the equalizer: one calm row of bars in the middle, with the status word under it
        eq_y = name_y + self.S(96)
        state["eq"] = (cx, eq_y)
        self.c.delete("call_eq")
        self._draw_call_wave()
        self.text(cx, eq_y + self.S(EQ_MAX / 2 + 22), self._call_status_line(), 14, CALL_GREY, anchor="center",
                  tag="call_status_line")

        # three round buttons at the bottom, no bar behind them
        controls_y = y2 - self.S(78)
        caption_top = eq_y + self.S(EQ_MAX / 2 + 52)
        self._draw_captions(cx, caption_top, min(self.S(620), w - self.S(120)), controls_y - self.S(52))
        self._draw_call_controls(cx, controls_y, x1, x2)
        state["notice_anchor"] = (cx - self.S(118), controls_y - self.S(44), x1)   # just above Mute

        self._draw_silence_popup(x2, y1)
        self._update_silence_popup()

    # ---- the equalizer -----------------------------------------------------------------------

    def _draw_call_wave(self):
        """A small centred equalizer. It follows YOUR voice while you talk and moves gently while
        Sarah talks; when nobody is talking it rests as a row of dots. Also drives Sarah's mouth."""
        state = self.call_state
        if "eq" not in state:  # the call screen hasn't been laid out yet
            return
        cx, cy = state["eq"]
        t = self.call_elapsed()
        if state.get("sarah_audio"):
            level = 0.45 + 0.25 * math.sin(t * 9.0) * math.sin(t * 3.7)   # Sarah's voice: soft, steady motion
        else:
            level = 0.0 if state.get("muted") else min(1.0, state.get("level", 0.0) * 1.6)
        smooth = state.get("level_smooth", 0.0)
        smooth = smooth + (level - smooth) * (0.5 if level > smooth else 0.2)  # quick to rise, slow to settle
        state["level_smooth"] = smooth
        gap, width = self.S(EQ_GAP), max(2, self.S(EQ_WIDTH))
        bars = int(getattr(get_settings().call, "equalizer_bars", EQ_BARS))
        middle = (bars - 1) / 2
        for index in range(bars):
            # taller in the middle, shorter at the edges, each bar wobbling a little on its own
            shape = 1.0 - (abs(index - middle) / (middle + 1)) ** 1.6
            wobble = 0.65 + 0.35 * math.sin(t * (5.0 + index * 0.9) + index * 1.7)
            height = self.S(EQ_MIN) + smooth * self.S(EQ_MAX - EQ_MIN) * shape * wobble
            x = cx + (index - middle) * (gap + width)
            coords = (x, cy - height / 2, x, cy + height / 2)
            tag = f"call_eq_{index}"
            if self.c.find_withtag(tag):
                self.c.coords(tag, *coords)
            else:
                self.c.create_line(*coords, fill=WHITE, width=width, capstyle="round", tags=("call_eq", tag))
        images = state.get("avatar_images")
        if images:
            # lip-sync: only while sound is actually playing, with a slightly irregular rhythm
            talking = state.get("sarah_audio") and (math.sin(t * 13.0) + 0.6 * math.sin(t * 7.3)) > 0.15
            self.c.itemconfigure("call_avatar", image=images[1 if talking else 0])
        self.c.itemconfigure("call_status_line", text=self._call_status_line())

    def _call_status_line(self):
        state = self.call_state or {}
        fr = self.lang == "fr"
        if state.get("sarah_audio"):
            return "Sarah parle…" if fr else "Speaking…"
        if state.get("muted"):
            return "Votre micro est coupé" if fr else "Your mic is muted"
        if self.patient_id in self.service.busy:
            return "Sarah réfléchit…" if fr else "Sarah is thinking…"
        return "Sarah vous écoute" if fr else "Listening"

    # ---- call notice ("We can't hear you"), a small pill just above the Mute button ----------------

    def _draw_silence_popup(self, right, top):
        """Called on every full redraw: the notice is (re)drawn by the next update."""
        self.call_state["notice_drawn"] = None

    def _call_notice_kind(self, now):
        state = self.call_state
        if state.get("level", 0) > 0.05 or state.get("sarah_speaking") or self.patient_id in self.service.busy:
            state["last_voice"] = now
        quiet_for = now - state.setdefault("last_voice", now)
        if state.get("mic_missing") or state.get("speech_disabled"):
            return "missing"
        listener = getattr(self, "call_listener", None)
        engine = getattr(listener, "active_engine", "") if listener else ""
        if engine in ("vosk", "windows") and now - state.get("started", now) < get_settings().ui.call_notice_seconds + 2:
            return "basic"          # Whisper isn't running: the much less accurate backup is listening
        if quiet_for > getattr(get_settings().call, "silence_notice_seconds", SILENCE_SECONDS):
            return "muted" if state.get("muted") else "silent"
        return None

    def _update_silence_popup(self):
        state = self.call_state
        now = time.monotonic()
        kind = self._call_notice_kind(now)
        if kind != state.get("notice_kind"):          # a new situation: show it (again) for a while
            state["notice_kind"], state["notice_dismissed"] = kind, False
            state["notice_until"] = now + get_settings().ui.call_notice_seconds
        visible = kind if kind and not state.get("notice_dismissed") and now < state["notice_until"] else None
        if visible == state.get("notice_drawn"):
            return
        state["notice_drawn"] = visible
        self.c.delete("call_popup")
        if visible and state.get("notice_anchor"):
            self._draw_call_notice(visible)

    def _dismiss_call_notice(self):
        self.call_state["notice_dismissed"] = True
        self.call_state["notice_drawn"] = None
        self.c.delete("call_popup")

    def _draw_call_notice(self, kind):
        fr = self.lang == "fr"
        text = {"missing": "Micro introuvable" if fr else "No microphone found",
                "muted": "Votre micro est coupé" if fr else "You're on mute",
                "silent": "On ne vous entend pas" if fr else "We can't hear you",
                "basic": "Reconnaissance vocale de base" if fr else "Basic speech recognition"}[kind]
        link = None if kind in ("muted", "basic") else self.t("call.switch_chat")
        mx, y, left = self.call_state["notice_anchor"]
        tag, height = "call_popup", self.S(40)
        label = self.c.create_text(0, -500, text=text, font=self.font(13, "bold"))
        width = self.c.bbox(label)[2] - self.c.bbox(label)[0]
        self.c.delete(label)
        link_w = 0
        if link:
            probe = self.c.create_text(0, -500, text=link, font=self.font(13, "bold"))
            link_w = self.c.bbox(probe)[2] - self.c.bbox(probe)[0] + self.S(18)
            self.c.delete(probe)
        total = self.S(16) + width + link_w + self.S(40)
        x1 = max(left + self.S(16), mx - total / 2)
        self.rrect(x1, y - height, x1 + total, y, height / 2, fill="#1d1d2b", outline="", tags=tag)
        self.text(x1 + self.S(16), y - height / 2, text, 13, WHITE, "bold", tag=tag)
        if link:
            lx = x1 + self.S(16) + width + self.S(18)
            self.text(lx, y - height / 2, link, 13, "#ffb199", "bold", tag=(tag, "call_popup_link"))
            self.clickable("call_popup_link", self.switch_call_to_chat)
        self.text(x1 + total - self.S(20), y - height / 2, "×", 16, "#b9bac6", "bold", anchor="center",
                  tag=(tag, "call_popup_x"))
        self.clickable("call_popup_x", self._dismiss_call_notice)
        self.c.tag_raise(tag)

    # ---- captions and controls ------------------------------------------------------------

    def _draw_captions(self, cx, top, width, bottom):
        """Remember where the captions go; they are redrawn by every tick (they're live)."""
        self.call_state["caption_box"] = (cx, top, width, bottom)
        self.call_state["caption_sig"] = None
        self._update_captions()

    # ---- live captions: words appear one by one, each with a small fade-up ------------------------

    def _caption_items(self):
        """The (at most) two newest things said: [(who, words, first_seen_times, tier)]."""
        from .chat import shown_text
        state = self.call_state
        lines = self.call_caption_lines()
        patients = sum(1 for m in lines if m["role"] == "patient")
        preview_words = len(state.get("partial", "").split())    # read before the preview is cleared
        if state.get("partial") and patients > state.get("partial_count", 0):
            state["partial"] = ""                 # the real message has arrived: the preview is done
        items = []
        reveal = state.get("reveal") or {}
        shown_words = int(reveal.get("words", 0))
        before = 0                                 # words of the replies being spoken, in order
        for message in lines:
            words = shown_text(message, self.lang).split()
            times = None
            if message["role"] == "sarah":
                count = len(words)
                if message["id"] in reveal.get("ids", ()):
                    count = max(0, min(len(words), shown_words - before))
                    before += len(words)
                # a new topic (a new paragraph) starts a fresh caption: only the paragraph she is
                # saying right now is on screen, not the end of the last topic above it
                part, words = current_paragraph(shown_text(message, self.lang), count)
                times = reveal.setdefault("times", {}).setdefault(f"{message['id']}#{part}", [])
            elif message["role"] == "patient" and lines and message is lines[-1]:
                # your own words also appear one by one (they used to pop up all at once)
                count = self._you_words_due(message["id"], len(words), preview_words)
                times = state["you_reveal"][message["id"]][2]
                words = words[:count]
            items.append(("you" if message["role"] == "patient" else "sarah", words, times, message.get("tier")))
        if state.get("partial"):
            items.append(("you", state["partial"].split(), state.setdefault("partial_times", []), None))
        return [item for item in items if item[1]][-2:]

    def _you_words_due(self, message_id, total, preview_words=0):
        """How many of the patient's just-written-down words to show by now: the words the live
        preview already showed straight away, the rest one by one at you_caption_words_per_second."""
        state = self.call_state
        shown = state.setdefault("you_reveal", {})
        if message_id not in shown:
            shown.clear()                            # only the newest answer is animated
            now = time.monotonic()
            already = min(total, preview_words)      # words already on screen don't fade in again
            shown[message_id] = (now, already, [now - 10.0] * already)
        since, already, _times = shown[message_id]
        speed = float(getattr(get_settings().call, "you_caption_words_per_second", 0.0))
        if speed <= 0:
            return total
        return min(total, already + 1 + int((time.monotonic() - since) * speed))

    def _update_captions(self):
        state = self.call_state
        box = state.get("caption_box")
        if not box:
            return
        now = time.monotonic()
        fade = caption_fade()
        items = self._caption_items()
        for _who, words, times, _tier in items:
            if times is not None:
                while len(times) < len(words):
                    times.append(now)              # when each word first appeared
        animating = any(times and now - times[-1] < fade for _w, _x, times, _t in items)
        signature = tuple((who, len(words), words[-1] if words else "") for who, words, _t, _x in items)
        if signature == state.get("caption_sig") and not animating and not state.get("caption_animating"):
            return
        state["caption_sig"], state["caption_animating"] = signature, animating
        self.c.delete("call_caption")
        cx, y, width, bottom = box
        for index, (who, words, times, tier) in enumerate(items):
            mine = who == "you"
            colour = "#fff3b0" if tier == 1 else WHITE
            size = 16 if mine else 19
            max_lines = 2 if mine else 3
            y = self._draw_caption_words(cx, y, width, words, times or [], colour, size, max_lines, now, fade,
                                         "bold" if tier else "normal")
            y += self.S(12)
            if y > bottom:
                break

    def _draw_caption_words(self, cx, top, width, words, times, colour, size, max_lines, now, fade, weight):
        """Centred, word-wrapped words; only the last `max_lines` lines (live subtitles scroll up).

        Each word is its own text item (so it can fade in on its own), which means WE place the
        gaps between words. Widths are read from the words as actually drawn (canvas bbox), not from
        a separate font measurer: on some Windows setups the two disagree and the spaces vanished
        ("Welcomeback,Maria"). The gap is never smaller than [call] caption_word_gap x the text size.
        """
        spec = self.font(size, weight)
        canvas = self.c
        gap_setting = getattr(get_settings().call, "caption_word_gap", 0.3)
        space = max(self.S(3), abs(spec[1]) * gap_setting)
        # 1) draw every word off to the side and read its real width and height
        drawn = []
        for index, word in enumerate(words):
            item = canvas.create_text(-10000, -10000, text=word, anchor="nw", font=spec, tags="call_caption")
            box = canvas.bbox(item) or (0, 0, 0, abs(spec[1]))
            drawn.append((index, item, box[2] - box[0], box[3] - box[1]))
        line_h = max([h for *_rest, h in drawn] or [abs(spec[1])]) + self.S(3)
        # 2) wrap into lines
        lines, current, current_w = [], [], 0
        for entry in drawn:
            w = entry[2]
            if current and current_w + space + w > width:
                lines.append((current, current_w))
                current, current_w = [], 0
            current_w += (space if current else 0) + w
            current.append(entry)
        if current:
            lines.append((current, current_w))
        for old, _w in lines[:-max_lines]:          # lines that scrolled away
            for _i, item, _w2, _h in old:
                canvas.delete(item)
        lines = lines[-max_lines:]
        # 3) put the visible words in place, fading each one in
        background = "#ec6234"                      # the call screen's orange behind the captions
        y = top
        for line, line_w in lines:
            x = cx - line_w / 2
            for index, item, w, _h in line:
                age = now - times[index] if index < len(times) and fade else fade
                p = 1.0 if not fade else min(1.0, max(0.0, age / fade))
                p = 1 - (1 - p) ** 3                    # ease out
                fill = colour if p >= 1 else self._blend_color(background, colour, p)
                canvas.coords(item, x, y + (1 - p) * self.S(6))
                canvas.itemconfigure(item, fill=fill)
                x += w + space
            y += line_h
        return y

    def _draw_call_controls(self, cx, cy, x1, x2):
        state = self.call_state
        spacing = self.S(118)
        muted = state.get("muted")
        speaker_on = state.get("speaker_enabled", False)
        self._draw_call_control("call_mute", cx - spacing, cy, "mic", solid=muted, action=self.toggle_call_mute,
                                crossed=muted)
        self.text(cx - spacing, cy + self.S(44), self.t("call.unmute") if muted else self.t("call.mute"), 13,
                  WHITE, anchor="center")
        self._draw_call_control("call_speaker", cx, cy, "speaker", solid=False, action=self.toggle_call_speaker,
                                crossed=not speaker_on)
        self.text(cx, cy + self.S(44), self.t("call.speaker") if speaker_on else self.t("call.speaker_off"), 13,
                  WHITE, anchor="center")
        self._draw_call_control("end_call_preview", cx + spacing, cy, "phone", solid=False, red=True,
                                action=self.close_call_preview)
        self.text(cx + spacing, cy + self.S(44), self.t("call.end").capitalize(), 13, WHITE, anchor="center")

    def _draw_call_control(self, tag, cx, cy, icon, solid=False, red=False, action=None, crossed=False):
        """A round call button: frosted glass, solid white (on), or red (End)."""
        size = round(self.S(60))
        icon_colour = "#e05a2c" if solid else WHITE
        if self._art_ok():
            fill, alpha, hover_alpha = ((230, 56, 59), 255, 255) if red else (
                ((255, 255, 255), 255, 235) if solid else ((255, 255, 255), 55, 95))
            normal = self._call_photo(("btn", size, fill, alpha), lambda: call_art.glass_circle(size, fill, alpha))
            hover = self._call_photo(("btn", size, fill, hover_alpha, "h"),
                                     lambda: call_art.glass_circle(size, fill, hover_alpha))
            self.c.create_image(round(cx), round(cy), image=normal, tags=(tag, f"{tag}::bg"))
            self.c.tag_bind(tag, "<Enter>", lambda _e: self.c.itemconfigure(f"{tag}::bg", image=hover), add="+")
            self.c.tag_bind(tag, "<Leave>", lambda _e: self.c.itemconfigure(f"{tag}::bg", image=normal), add="+")
            bg = "#e6383b" if red else ("#ffffff" if solid else "#f49166")
        else:
            r = size / 2
            bg = CALL_RED if red else (WHITE if solid else "#f59a6c")
            self.circle(self.c, cx - r, cy - r, cx + r, cy + r, fill=bg, tags=tag)
        self.draw_icon(icon, cx, cy, self.S(24), icon_colour, tag, bg=bg)
        if crossed:
            self.c.create_line(cx - self.S(13), cy + self.S(13), cx + self.S(13), cy - self.S(13),
                               fill=icon_colour, width=self.S(2.6), capstyle="round", tags=tag)
        self.clickable(tag, action)

    def _call_clock(self):
        seconds = int(self.call_elapsed())
        return f"{seconds // 60:02d}:{seconds % 60:02d}"

    def call_caption_lines(self):
        session = self.call_state.get("session_id")
        return [m for m in self.record["messages"] if m.get("session_id") == session and m.get("channel") == "call"
                and not m.get("unsaid")]

    def speech_recognition_disabled(self):
        settings = get_settings()
        return settings.call.speech_to_text_engine == "none"
