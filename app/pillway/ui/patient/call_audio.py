"""The Call screen's behavior: microphone input, waveform level, transcript and call lifecycle.

Called by: ui/patient/call.py buttons.
- Speech-to-text is OFFLINE (Vosk, see voice/speech_input.py), chosen in [call] of the config.
- The microphone listens hands-free while unmuted; the patient can mute it at any time.
- Every sentence goes through the SAME flow and two-layer flagging as the chat (channel "call").
- Sarah's replies can be spoken (voice/tts.py) and are shown as captions.
- On "end", the call is saved as a CALL session with its duration for the pharmacist's log.
- If speech input is disabled or no microphone is available, the screen offers a switch to chat.

Turn-taking (so Sarah never "hears" herself through the speakers and answers her own words):
the microphone is only open when ALL of these are true, checked every tick by _apply_mic_gate():
  * the patient hasn't pressed Mute,
  * Sarah isn't talking (from the moment her reply is handed to the voice until it ends), and
  * a short "echo tail" has passed since she stopped (speakers and rooms ring on for a moment,
    and some recognizers report a sentence a second late).
Anything the recognizer reports while the mic is closed is thrown away, never sent to Sarah.
With `debug_logs = true` every open/close and every heard sentence is printed in the terminal.
"""

import queue
import time

from config import get_settings

from ... import debug_log
from ...storage.paths import data_folder
from ...voice.speech_input import LocalSpeechInput, resolve_input_device
from ...voice.tts import speak, stop as stop_speaking


# If Sarah's reply isn't ready this many seconds after the patient stops talking, she says a short
# filler ("One moment, let me think.") instead of leaving silence. The fillers are voiced in advance
# when the call starts, so they play instantly.
FILLER_AFTER_SECONDS = 4.0   # only for unusually slow replies (normal ones take ~1.5 s)
FILLERS = {"en": ("One moment, let me think.", "Okay, give me a second.", "Let me look at that."),
           "fr": ("Un instant, je réfléchis.", "D'accord, une seconde.", "Je regarde ça.")}


def voice_works(name, lang):
    """Can this voice speak RIGHT NOW? Tested by voicing the first filler line (which also caches it)."""
    from ...voice import deepseek_voice, natural_voice
    line = FILLERS.get(lang, FILLERS["en"])[0]
    try:
        if name == "deepseek":
            stream = deepseek_voice.prepare(line)
            return stream is not None and stream.wait_for(deepseek_voice.START_BUFFER, timeout=6) \
                and not (stream.error and not stream.audio)
        if name == "microsoft":
            natural_voice.synthesize_fast(natural_voice.speech_text(line, lang), lang)
            return True
        return True     # the computer's own voices are always there once installed
    except Exception as error:
        debug_log.log("voice", f"{name} voice test failed", error=f"{type(error).__name__}: {error}")
        return False


def lock_voice(state, lang):
    """Choose Sarah's ONE voice for this call in the background (BUG FIX: the voice changed mid-call).

    The voice is tested once; the first that works is used for EVERY reply and filler of the call.
    The fillers are voiced in advance with that same voice, so they play instantly.
    """
    import threading
    from ...voice import deepseek_voice, natural_voice, tts

    def work():
        name = tts.choose_voice(lang, check=lambda candidate: voice_works(candidate, lang))
        if state.get("lang", lang) != lang:      # the patient switched language meanwhile: a new test runs
            return
        # A reply that came before the test ended locked a voice WITHOUT testing it. If the test
        # chose another one, the untested voice doesn't work: use the tested one (BUG FIX: a broken
        # voice stayed locked for the whole call, so every reply was captions only).
        if "voice" not in state or state.pop("voice_untested", False):
            if state.get("voice") and state["voice"] != name:
                debug_log.log("call", f"{state['voice']} voice failed its test: switching to {name or 'captions'}")
            state["voice"] = name
        debug_log.log("call", f"Sarah's voice for this call: {state['voice'] or 'none (captions only)'}")
        for line in FILLERS.get(lang, FILLERS["en"])[1:]:
            try:
                if state["voice"] == "deepseek":
                    deepseek_voice.prepare(line)
                elif state["voice"] == "microsoft":
                    natural_voice.synthesize_fast(natural_voice.speech_text(line, lang), lang)
            except Exception:
                pass
    state["lang"] = lang
    threading.Thread(target=work, daemon=True).start()


def prepare_fillers(lang):
    """Kept for older callers: fillers are now voiced by lock_voice() with the call's own voice."""


# Seconds the mic stays closed after Sarah stops talking. Windows' recognizer reports sentences
# late (after it decides you stopped talking), so it needs a longer tail than Whisper/Vosk.
ECHO_TAIL_SECONDS = 0.8
ECHO_TAIL_SECONDS_WINDOWS = 1.6


def mic_should_listen(state, now=None):
    """(open?, reason). The one rule for whether the patient's microphone is listening."""
    now = time.monotonic() if now is None else now
    if state.get("muted"):
        return False, "patient pressed mute"
    if state.get("sarah_speaking"):
        return False, "Sarah is talking"
    if now < state.get("deaf_until", 0.0):
        return False, "echo tail after Sarah spoke"
    return True, "patient's turn"


def echo_tail(app):
    """Seconds the mic stays closed after Sarah speaks: [call] echo_tail_seconds (doubled for Windows' recognizer)."""
    listener = getattr(app, "call_listener", None)
    engine = getattr(listener, "active_engine", "") if listener else ""
    try:
        base = float(get_settings().call.echo_tail_seconds)
    except (AttributeError, TypeError, ValueError):
        base = ECHO_TAIL_SECONDS
    return base * 2 if engine == "windows" else base


def apply_mic_gate(app):
    """Open or close the call microphone to match mic_should_listen(); logs every change."""
    state = app.call_state
    is_open, reason = mic_should_listen(state)
    listener = getattr(app, "call_listener", None)
    if listener is not None and hasattr(listener, "set_muted"):
        listener.set_muted(not is_open)
    if state.get("mic_open") != is_open:
        state["mic_open"] = is_open
        if not is_open:
            state["level"] = 0.0
        debug_log.log("call", f"mic {'ON ' if is_open else 'OFF'}", reason=reason)
    return is_open


def microphone_status():
    try:
        resolve_input_device(get_settings().call.microphone_device)
    except (RuntimeError, ValueError, OSError) as error:
        return False, str(error)
    return True, ""


class CallAudioMixin:
    def _begin_call(self):
        meter_available, microphone_message = microphone_status()
        transcribe = not self.speech_recognition_disabled()
        self.call_state = {"started": time.monotonic(), "level": 0.0, "muted": False,
                           "heard": [], "spoken": set(),
                           "speaker_enabled": get_settings().patient.read_aloud,
                           "speech_disabled": not transcribe,
                           "meter_available": meter_available, "mic_missing": not meter_available,
                           "status": (
                               ("Getting the microphone ready…" if self.lang == "en"
                                else "Préparation du microphone…")
                               if meter_available else
                               (f"{microphone_message} Switch to chat to continue."
                                if self.lang == "en" else
                                f"{microphone_message} Passez au clavardage pour continuer.")
                           )}
        pending_ends = getattr(self, "_pending_session_ends", {})
        for pending_patient, pending_session in list(pending_ends):
            if pending_patient == self.patient_id:
                pending_ends.pop((pending_patient, pending_session), None)
        self.call_state["session_id"] = self.service.start_session(self.patient_id, "CALL")
        self.record = self.store.load(self.patient_id)
        debug_log.log("call", "call started", patient=self.patient_id, session=self.call_state["session_id"],
                      mic="ok" if meter_available else f"missing: {microphone_message}",
                      transcribe=transcribe, speaker=self.call_state["speaker_enabled"])
        if meter_available:
            self._start_listener(transcribe=transcribe)
        lock_voice(self.call_state, self.lang)
        connect = getattr(self, "_connect_prewarm", None)
        if connect:
            connect()
        self._tick_call()

    def call_elapsed(self):
        return time.monotonic() - self.call_state.get("started", time.monotonic())

    def _start_listener(self, transcribe=True):
        self.call_events = queue.Queue()
        self.call_listener = LocalSpeechInput(data_folder() / "models", self.call_events,
                                              device=resolve_input_device(get_settings().call.microphone_device),
                                              transcribe=transcribe)
        self.call_listener.language = self.lang
        self.call_listener.extra_words = [m.get("name", "") for m in (getattr(self, "record", None) or {}).get("medications", [])]
        self.call_listener.start()
        self.call_state["mic_open"] = True   # a new listener starts unmuted
        debug_log.log("call", "listener started", engine=get_settings().call.speech_to_text_engine,
                      device=self.call_listener.device, language=self.lang)

    def _tick_call(self):
        """Runs every 75 ms during a call: reads mic events, moves the meter, speaks new replies."""
        self._call_poll_job = None
        if not self.call_open or not self.call_state:
            return
        state = self.call_state
        redraw = False
        mic_open = apply_mic_gate(self)
        while self.call_events is not None:
            try:
                event, value = self.call_events.get_nowait()
            except queue.Empty:
                break
            if event in ("level", "partial", "final") and not mic_open:
                # captured while Sarah was talking (or muted): her own voice, never the patient's turn
                if event == "final" and value:
                    debug_log.log("call", "heard (DROPPED)", why=mic_should_listen(state)[1],
                                  text=debug_log.snippet(value))
                continue
            if event == "level":
                sensitivity = get_settings().call.voice_meter_sensitivity
                state["level"] = 0.0 if state["muted"] else min(1.0, value * sensitivity)
            elif event == "state" and value == "listening":
                state["status"] = (
                    ("Listening. Speak naturally; mute the microphone whenever you like."
                     if self.lang == "en" else
                     "Écoute active. Parlez normalement; vous pouvez couper le micro à tout moment.")
                    if not self.speech_recognition_disabled() else
                    ("Speech recognition is disabled. Switch to chat to continue."
                     if self.lang == "en" else
                     "La reconnaissance vocale est désactivée. Passez au clavardage pour continuer.")
                )
            elif event == "status":
                state["status"] = value
                debug_log.log("speech", "status", text=debug_log.snippet(value))
            elif event == "state":
                debug_log.log("speech", f"recognizer {value}")
            elif event == "final" and value and not state["muted"]:
                debug_log.log("call", "heard (used)", text=debug_log.snippet(value))
                state["heard"].append(value)
            elif event == "error":
                debug_log.log("speech", "ERROR", text=debug_log.snippet(value))
                error = str(value)
                if len(error) > 110:
                    error = error[:107].rstrip() + "..."
                state.update(
                    mic_missing=True, meter_available=False, level=0.0,
                    error=True,
                    status=(f"Microphone unavailable: {error}" if self.lang == "en"
                            else f"Microphone indisponible : {error}"),
                )
                redraw = True
        if state["heard"]:
            self._send_call_text(" ".join(state["heard"]))
            state["heard"] = []
        if state.pop("reply_ready", False) and getattr(self, "store", None) is not None:
            # BUG FIX: the call used to notice a new reply only at the next screen redraw (up to 0.7 s)
            self.record = self.store.load(self.patient_id)
        filler = getattr(self, "_maybe_say_filler", None)
        if filler:
            filler()
        self._speak_new_replies()
        if redraw:
            self.render()
        else:
            self._update_call_widgets()
        self._call_poll_job = self.after(75, self._tick_call)

    def _update_call_widgets(self):
        """Animate your voice meter, Sarah's mouth, the 'can't hear you' card and the timer."""
        self._draw_call_wave()
        self._update_silence_popup()
        self.c.itemconfigure("call_timer", text=self._call_clock())

    def _connect_prewarm(self):
        """Let the conversation service start voicing Sarah's reply the moment the AI has written it,
        while the safety checks finish (so she starts talking right when the reply is shown)."""
        service = getattr(self, "service", None)
        if service is None:
            return
        state = self.call_state

        def prepare(text, lang):
            if state.get("speaker_enabled") and self.call_open:
                from ...voice import deepseek_voice, natural_voice
                voice = state.get("voice")               # only ever the call's locked voice
                if voice == "deepseek":
                    debug_log.log("voice", "voicing the reply early with DeepSeek (while safety checks finish)")
                    deepseek_voice.prepare(text)
                elif voice == "microsoft":
                    debug_log.log("voice", "voicing the reply early (while safety checks finish)")
                    natural_voice.prewarm(text, lang)
        service.prepare_voice = prepare

    def _maybe_say_filler(self):
        """The reply is taking a moment: say "One moment, let me think." instead of leaving silence."""
        state = self.call_state
        since = state.get("waiting_since")
        if (not since or state.get("filler_said") or not state.get("speaker_enabled")
                or state.get("sarah_speaking") or time.monotonic() - since < getattr(
                    get_settings().call, "filler_after_seconds", FILLER_AFTER_SECONDS)):
            return
        if self.patient_id not in self.service.busy:
            return
        state["filler_said"] = True
        lines = FILLERS.get(self.lang, FILLERS["en"])
        line = lines[state.setdefault("filler_count", 0) % len(lines)]
        state["filler_count"] += 1
        debug_log.log("call", "reply not ready yet: filler", after=f"{time.monotonic() - since:.1f}s",
                      text=debug_log.snippet(line))
        self._speak_on_call(line)
        state["speaking_filler"] = True

    def _speak_new_replies(self):
        """Say every new reply, in order, never cutting one off (BUG FIX: starting a second reply used
        to stop the first after its first sentence). Replies that arrive while Sarah is talking wait
        in a queue and are said when she finishes; several at once are said as one piece."""
        new = []
        for message in self.call_caption_lines():
            if message["role"] == "sarah" and message["id"] not in self.call_state["spoken"]:
                self.call_state["spoken"].add(message["id"])
                debug_log.log("call", "Sarah replied", source=message.get("source"),
                              speaker="on" if self.call_state.get("speaker_enabled") else "off",
                              text=debug_log.snippet(message["text"]))
                new.append(message["text"])
        if new and self.call_state.get("waiting_since"):
            debug_log.log("call", "reply ready", after=f"{time.monotonic() - self.call_state['waiting_since']:.1f}s")
            self.call_state["waiting_since"] = None
        queue = self.call_state.setdefault("voice_queue", [])
        if new and self.call_state.get("speaker_enabled"):
            queue.extend(new)
        # the real reply never waits behind "one moment": it simply takes over from the filler
        if queue and (not self.call_state.get("sarah_speaking") or self.call_state.get("speaking_filler")):
            text = "\n\n".join(queue)
            queue.clear()
            self._speak_on_call(text)

    def _speak_on_call(self, text):
        """Speak Sarah's reply with the microphone CLOSED, so she never hears (and answers) herself.

        Each reply gets a numbered token. BUG FIX: when a second reply started, stopping the
        first one ran the first one's "done" callback, which switched the mic back on while the
        second reply was still playing through the speakers. Now a callback only counts if it
        belongs to the reply that is currently speaking.
        """
        state = self.call_state
        token = state.get("speak_token", 0) + 1
        state["speak_token"] = token
        # "speaking" = a reply is on its way or playing (mic closed, silence card waits);
        # "audio" = sound is ACTUALLY coming out (only then does her mouth move).
        state["sarah_speaking"] = True
        state["speaking_filler"] = False
        if state.get("heard"):
            debug_log.log("call", "heard (DROPPED)", why="Sarah started talking",
                          text=debug_log.snippet(" ".join(state["heard"])))
            state["heard"] = []
        apply_mic_gate(self)          # close the mic NOW, before any sound comes out
        tail = echo_tail(self)
        lang = self.lang
        started = time.monotonic()
        debug_log.log("voice", "speaking", reply=token, words=len(text.split()))

        def playing(value):
            if value:
                state["voice_failures"] = 0
            if state.get("speak_token") == token:
                state["sarah_audio"] = value
                debug_log.log("voice", "sound " + ("playing" if value else "paused"), reply=token)

        def done():
            if state.get("speak_token") != token:
                debug_log.log("voice", "old reply finished (ignored)", reply=token)
                return
            state["sarah_audio"] = False
            state["deaf_until"] = time.monotonic() + tail
            state["sarah_speaking"] = False
            # the tick reopens the mic once the echo tail has passed (unless the patient muted)
            debug_log.log("voice", "finished", reply=token, seconds=round(time.monotonic() - started, 1),
                          mic_back_in=f"{tail}s")

        def failed(message):
            debug_log.log("voice", "ERROR: this reply is shown as captions only",
                          text=debug_log.snippet(message))
            self._background_errors.append("Sarah's voice is slow right now: her reply is on screen.")
            # Two replies in a row with no sound: this voice is broken, not slow. Switch ONCE to the
            # next working voice, so the rest of the call isn't silent.
            state["voice_failures"] = state.get("voice_failures", 0) + 1
            if state["voice_failures"] >= 2 and not state.get("voice_switched"):
                from ...voice import tts
                others = [v for v in tts.usable_voices(lang) if v != state.get("voice")]
                if others:
                    debug_log.log("call", f"{state.get('voice')} voice keeps failing: using {others[0]} from now on")
                    state["voice"], state["voice_switched"], state["voice_failures"] = others[0], True, 0

        if "voice" not in state:      # the background test hasn't finished: lock the best usable voice now
            from ...voice import tts
            usable = tts.usable_voices(self.lang)
            state["voice"] = usable[0] if usable else ""
            state["voice_untested"] = True     # the test may still replace it (see lock_voice)
            debug_log.log("call", f"Sarah's voice for this call: {state['voice'] or 'none'} (locked before the test ended)")
        if not state["voice"]:
            done()
            return
        speak(text, lang, on_done=done, on_playing=playing, on_error=failed, voice=state["voice"])

    def _send_call_text(self, text):
        debug_log.log("call", "sent to Sarah", text=debug_log.snippet(text))
        state = self.call_state
        state["waiting_since"] = time.monotonic()
        state["filler_said"] = False
        patient_id = self.patient_id
        self.service.busy.add(patient_id)

        def reply_saved():   # called from the worker thread the moment the reply is stored
            state["reply_ready"] = True
        self.run_in_background(lambda: self.service.handle_message(patient_id, text, "call",
                                                                   on_update=reply_saved))

    def toggle_call_mute(self):
        self.call_state["muted"] = not self.call_state.get("muted")
        self.call_state["level"] = 0.0
        debug_log.log("call", "patient pressed " + ("Mute" if self.call_state["muted"] else "Unmute"))
        apply_mic_gate(self)
        if self.call_state["muted"] and getattr(self, "call_events", None):
            queued = []
            while True:
                try:
                    event = self.call_events.get_nowait()
                except queue.Empty:
                    break
                if event[0] not in ("final", "partial", "level"):
                    queued.append(event)
            for event in queued:
                self.call_events.put(event)
        self.render()

    def toggle_call_speaker(self):
        self.call_state["speaker_enabled"] = not self.call_state.get("speaker_enabled", False)
        self.call_state["voice_queue"] = []
        debug_log.log("call", "speaker " + ("on" if self.call_state["speaker_enabled"] else "off"))
        if not self.call_state["speaker_enabled"]:
            stop_speaking()
        self.render()

    def switch_call_to_chat(self):
        self.close_call_preview()
        self.open_profile_chat()

    def close_call_preview(self):
        state = getattr(self, "call_state", None) or {}
        self._stop_call_input()
        if state.get("started"):
            debug_log.log("call", "call ended", seconds=int(time.monotonic() - state["started"]))
        if state.get("session_id") and hasattr(self, "service"):
            self.end_session_when_idle(
                self.patient_id, state["session_id"],
                int(time.monotonic() - state["started"]),
            )
        self.call_state = {}
        self.call_open = False
        self.render()

    def _stop_call_input(self):
        if getattr(self, "call_listener", None):
            stop_speaking()
            self.call_listener.stop()
        if getattr(self, "_call_poll_job", None):
            self.after_cancel(self._call_poll_job)
        self._call_poll_job = None
        self.call_listener = None
        self.call_events = None
