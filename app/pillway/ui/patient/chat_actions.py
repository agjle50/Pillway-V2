"""What happens when the patient opens the chat, types, taps a quick reply, or sends.

Called by: ui/patient/chat.py buttons and key bindings.
The message is handed to core/conversation_service.py in a BACKGROUND thread, so the
window never freezes; "Sarah is typing…" shows until the reply is saved.
"""

import math
import queue
import time
import tkinter as tk

from config import get_settings

from ... import debug_log
from ...storage.paths import data_folder
from ...voice.speech_input import LocalSpeechInput, resolve_input_device
from ...voice.whisper_input import last_sarah_line
from ...voice.tts import speak
from ..theme import NAVY, RED, TEXT_DARK, TEXT_MUTED, WHITE


def voice_typing_may_listen(app):
    """Voice typing hears the patient only while nothing is being read aloud (plus an echo tail)."""
    return (not getattr(app, "_read_aloud_busy", False)
            and time.monotonic() >= getattr(app, "_read_aloud_deaf_until", 0.0))



def explain_send_failure(app, patient_id, message, sent_before):
    """Sarah's turn failed (runs in the background thread). Tell the truth: if the patient's message
    really is saved, say so; if not, say it didn't go through and put it back in the message box.
    BUG FIX: the toast always said "Your message is saved", even when it was lost."""
    name = get_settings().branding.assistant_name
    try:
        mine = [m for m in app.store.load(patient_id)["messages"] if m["role"] == "patient"]
    except Exception:
        mine = []
    if any(m.get("text") == message for m in mine[sent_before:]):
        return app.t("chat.reply_failed").replace("{assistant}", name)
    app._unsent_chat.append(message)
    return app.t("chat.send_failed").replace("{assistant}", name)

class ChatActionsMixin:
    @property
    def chat_placeholder(self):
        return self.t("chat.placeholder")

    def open_profile_chat(self):
        if self.role != "patient":
            raise RuntimeError("Only the patient side has the chat.")
        gate = getattr(self, "intake_gate", None)
        if gate and gate():      # a brand-new patient answers the questionnaire first
            return
        self._cancel_checkup_animation()
        self._chat_seen = None          # the history already there doesn't animate in
        self.call_open = False
        self.chat_open = True
        self.dropdown = None
        record = self.store.load(self.patient_id)
        session_id = record["conversation"].get("session_id")
        active_session = next(
            (session for session in record["sessions"] if session.get("id") == session_id),
            None,
        )
        if self.patient_id in self.service.busy:
            if active_session and not active_session.get("end"):
                self._pending_session_ends.pop((self.patient_id, session_id), None)
            else:
                self.chat_open = False
                self.status = "Sarah is finishing a reply. Please try opening chat again shortly."
                self.render()
                return
        else:
            for pending_patient, pending_session in list(self._pending_session_ends):
                if pending_patient == self.patient_id:
                    self._pending_session_ends.pop((pending_patient, pending_session), None)
            self.service.start_session(self.patient_id, "CHAT")
            start = getattr(self.service, "start_check_in", None)
            if start:
                start(self.patient_id, "chat")   # Sarah speaks first (only before the check-in started)
        self.chat_focus_requested = True
        self.render()

    def close_chat(self):
        if self.call_open:
            self.close_call_preview()
            return
        self._end_chat_session()
        self.chat_open = False
        self.call_open = False
        self.chat_draft = ""
        self.render()

    def _end_chat_session(self):
        if not self.chat_open:
            return
        session_id = self.store.load(self.patient_id)["conversation"].get("session_id")
        if session_id:
            self.end_session_when_idle(self.patient_id, session_id)

    def chat_focus_in(self, _event=None):
        if self.chat_entry and self.chat_entry.get() == self.chat_placeholder:
            self.chat_entry.delete(0, tk.END)
            self.chat_entry.configure(fg=TEXT_DARK)

    def chat_focus_out(self, _event=None):
        if self.chat_entry and not self.chat_entry.get():
            self.chat_entry.insert(0, self.chat_placeholder)
            self.chat_entry.configure(fg=TEXT_MUTED)

    def send_chat_message(self, _event=None, text=None):
        if self.role != "patient":
            raise RuntimeError("Only the patient can send chat messages.")
        # BUG FIX (audit B1): a quick reply or voice typing could send "   ", which left "Sarah is
        # responding" on forever. Every message is trimmed, wherever it comes from.
        message = (text if text is not None else (self.chat_entry.get() if self.chat_entry else "")).strip()
        if not message or message == self.chat_placeholder:
            return
        if self.patient_id in self.service.busy:
            if text is not None:
                # BUG FIX (audit B12): a quick reply pressed while Sarah was busy vanished. It goes in
                # the message box instead, to send in a moment.
                from ...core.content import advice
                self._unsent_chat.append(message)
                self.flash(advice("wait_for_sarah", self.lang))
            return
        limit = int(getattr(get_settings().patient, "max_message_chars", 2000))
        if len(message) > limit:
            # BUG FIX (audit B13): a 2,000-word paste went straight to the AI. It's cut, kindly.
            from ...core.content import advice
            message = message[:limit].rstrip()
            self.flash(advice("message_cut", self.lang, chars=limit))
        if self.chat_entry:
            self.chat_entry.delete(0, tk.END)
        self.chat_draft = ""
        self.chat_focus_requested = True
        self.service.busy.add(self.patient_id)
        from .chat import start_pacing
        record = self.store.load(self.patient_id)
        start_pacing(self, record)   # she reads it first, then the dots show
        debug_log.log("chat", "sent to Sarah", text=debug_log.snippet(message))
        patient_id = self.patient_id
        sent_before = sum(1 for m in record["messages"] if m["role"] == "patient")
        self.run_in_background(lambda: self.service.handle_message(patient_id, message, "chat"),
                               lambda _error: explain_send_failure(self, patient_id, message, sent_before))
        self.render()

    def restore_unsent_chat(self):
        """A message that never reached Sarah goes back in the message box, so the patient just
        presses send again (it used to vanish while the toast said it was saved)."""
        unsent = []
        while self._unsent_chat:
            unsent.append(self._unsent_chat.pop(0))
        text = " ".join(unsent).strip()
        if not text:
            return
        entry = self.chat_entry
        if entry is not None and entry.winfo_exists():
            current = entry.get()
            current = "" if current == self.chat_placeholder else current
            text = f"{text} {current}".strip()
            entry.delete(0, tk.END)
            entry.insert(0, text)
            entry.configure(fg=TEXT_DARK)
        else:
            draft = "" if self.chat_draft == self.chat_placeholder else (self.chat_draft or "")
            text = f"{text} {draft}".strip()
        self.chat_draft = text

    def send_quick_reply(self, text):
        self.send_chat_message(text=text)

    def go_back_one_question(self):
        self.service.back_one_question(self.patient_id)
        self.render()

    def read_aloud(self, text):
        """Read a message aloud. If voice typing is on, its mic is closed meanwhile (and for a
        short echo tail after), so Sarah's voice is never typed into the patient's message."""
        from .call_audio import ECHO_TAIL_SECONDS
        self.flash_light(self.t("chat.read_aloud") + "…")
        token = getattr(self, "_read_aloud_token", 0) + 1
        self._read_aloud_token = token
        self._read_aloud_busy = True
        if self.voice_listener:
            self.voice_listener.set_muted(True)
            debug_log.log("chat", "voice typing mic OFF (read-aloud playing)")
        debug_log.log("voice", "read aloud", words=len(text.split()))

        def done():
            if getattr(self, "_read_aloud_token", 0) != token:
                return
            self._read_aloud_busy = False
            self._read_aloud_deaf_until = time.monotonic() + ECHO_TAIL_SECONDS

        # one voice for read-aloud too (per language), so it never changes between messages
        voices = self.__dict__.setdefault("_read_aloud_voices", {})
        if self.lang not in voices:
            from ...voice import tts
            usable = tts.usable_voices(self.lang)
            voices[self.lang] = usable[0] if usable else None
        lang, voice = self.lang, voices[self.lang]

        def failed(message):   # this voice doesn't work here: use the next one from now on (no retry loop)
            from ...voice import tts
            others = [v for v in tts.usable_voices(lang) if v != voice]
            if voices.get(lang) == voice and others:
                voices[lang] = others[0]
            self._background_errors.append(message)
        speak(text, lang, voice=voice, on_done=done, on_error=failed)

    def voice_typing(self):
        if self.voice_listener:
            if self.voice_typing_active:
                self.voice_typing_active = False
                self.voice_listener.stop()
                self.voice_typing_status = self.t("chat.voice_finishing")
                self.c.itemconfigure("chat_voice_status", text=self.voice_typing_status)
                self.chat_focus_requested = True
                self.render()
                self._start_chat_mic_animation()     # the bars turn back into the mic
            return

        try:
            input_device = resolve_input_device(get_settings().call.microphone_device)
        except (RuntimeError, ValueError, OSError) as error:
            self.voice_typing_status = self.t("chat.voice_error").format(error=str(error))
            self.c.itemconfigure("chat_voice_status", text=self.voice_typing_status)
            return
        self.voice_events = queue.Queue()
        self.voice_listener = LocalSpeechInput(
            data_folder() / "models",
            self.voice_events,
            device=input_device,
            transcribe=True,
        )
        self.voice_listener.language = self.lang
        self.voice_listener.extra_words = [m.get("name", "") for m in (getattr(self, "record", None) or {}).get("medications", [])]
        self.voice_listener.context = last_sarah_line(getattr(self, "record", None))
        if not voice_typing_may_listen(self):
            self.voice_listener.set_muted(True)
        self.voice_typing_active = True
        self.voice_typing_had_text = False
        self.voice_typing_error = False
        self.voice_typing_status = self.t("chat.voice_preparing")
        self.chat_focus_requested = True
        self.render()
        self._voice_base = None
        self.voice_listener.start()
        self._voice_typing_job = self.after(50, self._poll_voice_typing)
        self._start_chat_mic_animation()

    def _poll_voice_typing(self):
        self._voice_typing_job = None
        listener = self.voice_listener
        events = self.voice_events
        if not listener or not events:
            return

        should_render = False
        may_listen = voice_typing_may_listen(self)
        muted_event = getattr(listener, "muted_event", None)
        if muted_event is not None and muted_event.is_set() == may_listen:
            listener.set_muted(not may_listen)
            debug_log.log("chat", f"voice typing mic {'ON' if may_listen else 'OFF'}")
        while True:
            try:
                event, value = events.get_nowait()
            except queue.Empty:
                break
            if event in ("final", "partial", "level") and not may_listen:
                if event == "final" and value:
                    debug_log.log("chat", "voice typing heard (DROPPED: read-aloud)", text=debug_log.snippet(value))
                continue
            if event == "level":
                old = getattr(self, "_voice_level", 0.0)
                level = min(1.0, value * 2.2)
                self._voice_level = old + (level - old) * (0.6 if level > old else 0.25)
            elif event == "partial" and value:
                self._show_voice_preview(value)
            elif event == "final" and value:
                debug_log.log("chat", "voice typing heard", text=debug_log.snippet(value))
                self._show_voice_preview(value, final=True)
                self.voice_typing_had_text = True
            elif event == "state" and value == "listening":
                self.voice_typing_status = self.t("chat.voice_listening")
            elif event == "status":
                self.voice_typing_status = value
            elif event == "error":
                error = str(value)
                if len(error) > 100:
                    error = error[:97].rstrip() + "..."
                self.voice_typing_status = self.t("chat.voice_error").format(error=error)
                self.voice_typing_active = False
                self.voice_typing_error = True
                listener.stop()
                should_render = True

        if not listener.is_alive() and events.empty():
            self.voice_listener = None
            self.voice_events = None
            self.voice_typing_active = False
            if not self.voice_typing_error:
                status_key = "chat.voice_added" if self.voice_typing_had_text else "chat.voice_stopped"
                self.voice_typing_status = self.t(status_key)
            self.voice_typing_error = False
            should_render = True

        if should_render:
            self.chat_focus_requested = True
            self.render()
        else:
            self.c.itemconfigure("chat_voice_status", text=self.voice_typing_status)
        if self.voice_listener:
            self._voice_typing_job = self.after(50, self._poll_voice_typing)

    # ---- the mic button turns into a live equalizer while you dictate ---------------------------

    def _draw_chat_mic(self):
        """Mic icon (m = 0) smoothly becoming 5 bouncing bars (m = 1) inside a red circle."""
        pos = getattr(self, "_chat_mic_pos", None)
        if not pos:
            return
        x, y, r = pos
        m = getattr(self, "_chat_mic_morph", 0.0)
        self.c.delete("chat_mic_art")
        fill = self._blend_color(WHITE, RED, m) if 0 < m < 1 else (RED if m >= 1 else WHITE)
        tags = "chat_mic_art"            # (one tag name: the icon helper takes a single tag)
        self.c.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline="", tags=tags)
        if m < 0.5:                                    # the mic shrinks away...
            size = self.S(20) * (1 - m * 2)
            if size > 2:
                self.draw_icon("mic", x, y, size, NAVY if m < 0.25 else WHITE, tags, bg=fill)
        else:                                          # ...and the bars grow in
            grow = (m - 0.5) * 2
            level = getattr(self, "_voice_level", 0.0)
            t = time.monotonic()
            for i in range(5):
                shape = (0.55, 0.8, 1.0, 0.8, 0.55)[i]
                wobble = 0.6 + 0.4 * math.sin(t * (6 + i) + i * 1.3)
                h = self.S(4) + grow * self.S(18) * shape * max(0.15, level * wobble)
                bx = x + (i - 2) * self.S(6)
                self.c.create_line(bx, y - h / 2, bx, y + h / 2, fill=WHITE, width=max(2, self.S(3.2)),
                                   capstyle="round", tags=tags)
        self.c.addtag_withtag("chat_mic", "chat_mic_art")       # clicking any part toggles dictation
        self.c.tag_raise("chat_mic_art")

    def _animate_chat_mic(self):
        """Runs ~30 times a second while dictating, and until the morph has finished going back."""
        self._chat_mic_job = None
        if not getattr(self, "chat_open", False) or not self.c.find_withtag("chat_mic"):
            self._chat_mic_morph = 0.0
            return
        target = 1.0 if getattr(self, "voice_typing_active", False) else 0.0
        step = 0.033 / max(0.05, 0.25 / max(0.25, get_settings().ui.animation_speed))
        if not get_settings().ui.animations:
            step = 1.0
        m = getattr(self, "_chat_mic_morph", 0.0)
        m = min(target, m + step) if target > m else max(target, m - step)
        self._chat_mic_morph = m
        self._draw_chat_mic()
        if m != target or target:
            self._chat_mic_job = self.after(33, self._animate_chat_mic)

    def _start_chat_mic_animation(self):
        if not getattr(self, "_chat_mic_job", None):
            self._chat_mic_job = self.after(33, self._animate_chat_mic)

    # ---- live words in the message box ---------------------------------------------------------

    def _show_voice_preview(self, text, final=False):
        """Show what you're saying in the box while you talk; the final version replaces the preview."""
        entry = getattr(self, "chat_entry", None)
        if not entry or not entry.winfo_exists():
            if final:
                self._insert_voice_text(text)
            return
        if getattr(self, "_voice_base", None) is None:
            current = entry.get()
            self._voice_base = "" if current == self.chat_placeholder else current
        base = self._voice_base
        joined = (base.rstrip() + " " + text).strip() if base.strip() else text
        entry.delete(0, tk.END)
        entry.configure(fg=TEXT_DARK)
        entry.insert(0, joined)
        entry.icursor(tk.END)
        entry.xview_moveto(1.0)
        self.chat_draft = joined
        if final:
            self._voice_base = None

    def _insert_voice_text(self, text):
        entry = self.chat_entry
        if entry and entry.winfo_exists():
            if entry.get() == self.chat_placeholder:
                entry.delete(0, tk.END)
                entry.configure(fg=TEXT_DARK)
            current = entry.get()
            index = entry.index(tk.INSERT)
            before, after = current[:index], current[index:]
            inserted = ("" if not before or before[-1].isspace() else " ") + text
            if after and not after[0].isspace():
                inserted += " "
            entry.insert(index, inserted)
            entry.icursor(index + len(inserted))
            entry.focus_set()
            self.chat_draft = entry.get()
            return
        draft = "" if self.chat_draft == self.chat_placeholder else self.chat_draft
        self.chat_draft = f"{draft.rstrip()} {text}".strip()

    def _stop_voice_typing(self):
        listener = self.voice_listener
        if listener:
            listener.stop()
        if self._voice_typing_job:
            self.after_cancel(self._voice_typing_job)
        self._voice_typing_job = None
        self.voice_listener = None
        self.voice_events = None
        self.voice_typing_active = False
        self.voice_typing_status = ""
        self.voice_typing_had_text = False
        self.voice_typing_error = False

    def copy_chat_message(self, message):
        self.clipboard_clear()
        self.clipboard_append(message)
        self.flash_light("Copied" if self.lang == "en" else "Copié")

