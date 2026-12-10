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

import collections
import queue
import re
import time

from config import get_settings

from ... import debug_log
from ...storage.paths import data_folder
from ...voice.speech_input import LocalSpeechInput, resolve_input_device
from ...voice.whisper_input import last_sarah_line
from ...voice.tts import speak, stop as stop_speaking


# If Sarah's reply isn't ready this many seconds after the patient stops talking, she says a short
# filler ("One moment, let me think.") instead of leaving silence. The fillers are voiced in advance
# when the call starts, so they play instantly.
FILLER_AFTER_SECONDS = 4.0   # only for unusually slow replies (normal ones take ~1.5 s)
def call_tick_ms():
    """How often the call screen updates (ms): [call] screen_update_ms."""
    return int(getattr(get_settings().call, "screen_update_ms", 33))


def fillers(lang):
    """Sarah's "one moment" lines (data/keywords.json "call_fillers")."""
    from ...core.content import keywords
    lines = keywords("call_fillers")
    return tuple(lines.get(lang) or lines["en"])


def voice_works(name, lang):
    """Can this voice speak RIGHT NOW? Tested by voicing the first filler line (which also caches it)."""
    from ...voice import deepseek_voice, natural_voice
    line = fillers(lang)[0]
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


def _warm_ai_connections():
    """A call is starting: open the connections Sarah's first reply will use (her reply and the safety
    check run side by side), so that reply doesn't wait for them. [ai] keep_connections_open."""
    from ... import net
    try:
        ai = get_settings().ai
        if getattr(ai, "provider", "") not in ("deepseek", "openai_compatible") or getattr(ai, "demo_mode", False):
            return
        from ...ai.deepseek import BASE_URL, clean_base_url
        net.warm(clean_base_url(getattr(ai, "base_url", "") or BASE_URL), count=2)
    except Exception as error:      # never let a warm-up stop the call
        debug_log.log("call", "couldn't open the AI connections early", error=f"{type(error).__name__}: {error}")


def lock_voice(state, lang):
    """Choose Sarah's ONE voice for this call in the background (BUG FIX: the voice changed mid-call).

    The voice is tested once; the first that works is used for EVERY reply and filler of the call.
    The fillers are voiced in advance with that same voice, so they play instantly.
    """
    import threading
    from ...voice import deepseek_voice, natural_voice, tts

    def work():
        _warm_ai_connections()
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
        for line in fillers(lang)[1:]:
            try:
                if state["voice"] == "deepseek":
                    deepseek_voice.prepare(line)
                elif state["voice"] == "microsoft":
                    natural_voice.synthesize_fast(natural_voice.speech_text(line, lang), lang)
            except Exception:
                pass
    state["lang"] = lang
    threading.Thread(target=work, daemon=True).start()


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


def patient_mid_turn(app):
    """Is the patient still talking, or are their words still being written down? Then their turn
    isn't over: nothing is sent to Sarah yet, and she doesn't start talking over them."""
    listener = getattr(app, "call_listener", None)
    activity = getattr(listener, "activity", None) if listener is not None else None
    if not isinstance(activity, dict) or app.call_state.get("muted"):
        return False
    return bool(activity.get("speaking")) or activity.get("pending", 0) > 0


def turn_max_wait():
    """[call] turn_max_wait_seconds: the longest Sarah waits for the patient's turn to finish."""
    try:
        return float(get_settings().call.turn_max_wait_seconds)
    except (AttributeError, TypeError, ValueError):
        return 8.0


def _plain_words(text):
    return re.sub(r"[^\w' ]", " ", (text or "").lower().replace("-", " ")).split()


def only_filler(text):
    """True for "um", "mm-hmm", "uh, hmm": the patient thinking, not saying more
    (data/word_lists.json "call_fillers")."""
    from ...core.content import load
    fillers = {" ".join(_plain_words(w)) for w in load("word_lists").get("call_fillers", {}).get("words", [])}
    words = _plain_words(text)
    i = 0
    while i < len(words):
        two = " ".join(words[i:i + 2])
        if two in fillers:
            i += 2
        elif words[i] in fillers:
            i += 1
        else:
            return False
    return bool(words)


def is_echo(heard, said_lines, ratio=None):
    """True when the words heard are Sarah's own voice coming back through the speakers: at least
    [call] echo_match_ratio of them are in what she just said."""
    words = _plain_words(heard)
    if not words:
        return True
    if ratio is None:
        try:
            ratio = float(get_settings().call.echo_match_ratio)
        except (AttributeError, TypeError, ValueError):
            ratio = 0.5
    said = set(_plain_words(" ".join(said_lines)))
    return sum(1 for w in words if w in said) / len(words) >= ratio


def her_recent_lines(self):
    """What Sarah said lately on this call (her replies and her filler lines), for the echo check."""
    lines = [m["text"] for m in self.call_caption_lines() if m["role"] == "sarah"][-3:]
    return lines + list(self.call_state.get("said_lately") or [])


def unsent_words(state, events):
    """The patient's words not sent to Sarah yet: those heard, plus finished ones still in the queue."""
    words = list(state.get("heard") or [])
    while events is not None:
        try:
            event, value = events.get_nowait()
        except queue.Empty:
            break
        if event == "final" and value:
            words.append(value)
    return words


def send_words_after_hang_up(service, patient_id, state, events, listener, wait=True):
    """BUG FIX (audit B5): hanging up while the patient's words were still being written down lost
    them: never saved, never answered. They're sent anyway (her answer appears in the chat), after
    waiting up to [call] hang_up_grace_seconds for words still being written down."""
    if state.get("muted"):
        return
    words = unsent_words(state, events)
    try:
        grace = float(get_settings().call.hang_up_grace_seconds) if wait else 0.0
    except (AttributeError, TypeError, ValueError):
        grace = 4.0
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:            # words still being written down
        activity = getattr(listener, "activity", None) if listener is not None else None
        if not (isinstance(activity, dict) and (activity.get("speaking") or activity.get("pending", 0) > 0)):
            break
        time.sleep(0.1)
        words += unsent_words({}, events)
    words += unsent_words({}, events)
    if not " ".join(words).strip():
        return
    deadline = time.monotonic() + (30.0 if wait else 0.0)
    while patient_id in service.busy and time.monotonic() < deadline:
        time.sleep(0.1)                           # her answer to their last words first, never two at once
    text = " ".join(w.strip() for w in words if w and w.strip())
    if not text or only_filler(text):
        return
    debug_log.log("call", "words heard as the call ended: sent anyway", text=debug_log.snippet(text))
    service.handle_message(patient_id, text, "call")


def unsaid_reply_ids(self):
    """Sarah's replies on this call that she hasn't started saying yet."""
    state = self.call_state
    queued = [item[0] for item in state.get("voice_queue", []) if isinstance(item, tuple)]
    spoken = state.setdefault("spoken", set())
    return queued + [m["id"] for m in self.call_caption_lines()
                     if m["role"] == "sarah" and m["id"] not in spoken and not m.get("unsaid")]


def drop_unsaid_reply(self):
    """Before sending more words: forget Sarah's reply to the patient's last words if she hasn't
    started saying it (it's out of date now). Returns True when the new words must wait a moment,
    because that reply is still being written by the AI (it is dropped the moment it lands)."""
    state = self.call_state
    if not getattr(get_settings().call, "drop_unsaid_replies", True):
        return False
    if state.get("reply_in_flight"):
        if time.monotonic() - state["reply_in_flight"] < turn_max_wait():
            return True                                   # wait for it, then drop it
        return False
    store = getattr(self, "store", None)
    if store is not None:
        self.record = store.load(self.patient_id)
    spoken = state.setdefault("spoken", set())
    unsaid = unsaid_reply_ids(self)
    if not unsaid:
        return False
    debug_log.log("call", "dropped Sarah's unsaid reply (the patient said more first)", replies=len(unsaid))
    state["voice_queue"] = [item for item in state.get("voice_queue", []) if not isinstance(item, tuple)]
    spoken.update(unsaid)
    state.pop("reply_held_since", None)
    reveal = state.get("reveal")
    if reveal:
        reveal["ids"] = [i for i in reveal.get("ids", []) if i not in unsaid]
    wanted = set(unsaid)

    def mark(record):
        for message in record["messages"]:
            if message["id"] in wanted:
                message["unsaid"] = True        # hidden from the captions and from the AI's memory
    if store is not None:
        self.record = store.update(self.patient_id, mark) or store.load(self.patient_id)
    else:
        mark(self.record)
    return False


def note_cut_off(app, reveal):
    """Sarah was cut off: remember how far she got, so the AI knows the patient did NOT hear the
    rest (a real person knows they were interrupted, and doesn't carry on as if it was all said)."""
    from .chat import shown_text
    shown, before, cut = int(reveal.get("words", 0)), 0, {}
    lines = {m["id"]: m for m in app.call_caption_lines()}
    for message_id in reveal.get("ids", ()):
        message = lines.get(message_id)
        if not message:
            continue
        words = shown_text(message, app.lang).split()
        said = max(0, min(len(words), shown - before))
        before += len(words)
        if said < len(words):
            cut[message_id] = " ".join(words[:said])
    store = getattr(app, "store", None)
    if not cut or store is None:
        return

    def mark(record):
        for message in record["messages"]:
            if message["id"] in cut:
                message["cut_off"] = True
                message["said_before_cut"] = cut[message["id"]]
    store.update(app.patient_id, mark)
    debug_log.log("call", "Sarah was cut off", said=debug_log.snippet(" | ".join(cut.values())))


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
                           # BUG FIX: this used [patient] read_aloud (the chat's "Read aloud" button), so
                           # turning that off made every call silent. A call starts with Sarah's voice on;
                           # the patient can still tap Speaker off.
                           "speaker_enabled": True,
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
        # a patient who hasn't started the check-in yet: Sarah opens it on the call, as she does in chat
        start = getattr(self.service, "start_check_in", None)
        if start and getattr(get_settings().call, "call_starts_check_in", True):
            start(self.patient_id, "call")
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
        self.call_listener.watch_while_muted = get_settings().call.interrupt_enabled
        self.call_listener.context = last_sarah_line(getattr(self, "record", None))
        self.call_listener.start()
        self.call_state["mic_open"] = True   # a new listener starts unmuted
        debug_log.log("call", "listener started", engine=get_settings().call.speech_to_text_engine,
                      device=self.call_listener.device, language=self.lang)

    def _tick_call(self):
        """Runs every 75 ms during a call: reads mic events, moves the meter, speaks new replies."""
        self._call_poll_job = None
        if not self.call_open or not self.call_state:
            return
        try:
            state = self.call_state
            redraw = False
            mic_open = apply_mic_gate(self)
            while self.call_events is not None:
                try:
                    event, value = self.call_events.get_nowait()
                except queue.Empty:
                    break
                if event == "echo_level":
                    self._watch_for_interrupt(value)
                    continue
                if event in ("level", "partial", "final") and not mic_open:
                    # captured while Sarah was talking (or muted). BUG FIX (audit B4): "sorry wait, I
                    # meant 8.7", said softly over her, was lost. Unless muted, the words are kept and
                    # checked against what she said (echo) once she has finished.
                    if event == "final" and value:
                        why = mic_should_listen(state)[1]
                        keep = why == "Sarah is talking" and getattr(
                            get_settings().call, "keep_words_said_over_sarah", True)
                        if keep:
                            state.setdefault("said_over_sarah", []).append(value)
                        debug_log.log("call", "heard (kept until she finishes)" if keep else "heard (DROPPED)",
                                      why=why, text=debug_log.snippet(value))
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
                elif event == "speech" and not state["muted"]:
                    if value:   # their voice was just detected: show it at once, before any words are ready
                        state["last_voice"] = time.monotonic()
                        if not state.get("partial") or state.get("partial") == "…":
                            self._set_live_words(" ".join(state["heard"] + ["…"]))
                elif event == "partial" and value and not state["muted"]:
                    self._set_live_words(" ".join(state["heard"] + [value]))
                elif event == "final" and value and not state["muted"]:
                    debug_log.log("call", "heard (used)", text=debug_log.snippet(value))
                    state["heard"].append(value)
                    self._set_live_words(" ".join(state["heard"]))   # stays until the message is saved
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
            if mic_open and state.get("said_over_sarah"):
                said = her_recent_lines(self)
                kept = []
                for words in state.pop("said_over_sarah"):
                    if is_echo(words, said):
                        debug_log.log("call", "heard (DROPPED)", why="her own voice (echo)",
                                      text=debug_log.snippet(words))
                    else:
                        debug_log.log("call", "heard while she talked: the patient's turn", text=debug_log.snippet(words))
                        kept.append(words)
                if kept:
                    state["heard"] = kept + state["heard"]      # said first, so it comes first
                    state.setdefault("heard_since", time.monotonic())
            if state["heard"]:
                now = time.monotonic()
                since = state.setdefault("heard_since", now)
                if not patient_mid_turn(self) or now - since > turn_max_wait():
                    # BUG FIX: "No." ... "Not at all." gave TWO replies, spoken one after the other (the
                    # first one already out of date). Now a reply Sarah hasn't started saying yet is
                    # dropped, and the AI answers everything the patient said, together.
                    text = " ".join(state["heard"])
                    if only_filler(text) and (state.get("reply_in_flight") or unsaid_reply_ids(self)):
                        # BUG FIX (audit B3): "um" threw away her ready answer ("One moment, let me
                        # think." and start over). A filler is the patient thinking: her answer stays.
                        debug_log.log("call", "heard only a filler: her answer stays", text=debug_log.snippet(text))
                        state["heard"] = []
                        state.pop("heard_since", None)
                    elif not drop_unsaid_reply(self):
                        self._send_call_text(text)
                        state["heard"] = []
                        state.pop("heard_since", None)
            if state.get("reply_ready") and getattr(self, "store", None) is not None:
                # BUG FIX: the call used to notice a new reply only at the next screen redraw (up to 0.7 s)
                self.record = self.store.load(self.patient_id)
                state.pop("reply_ready", None)      # only once it really loaded (else: next tick)
            filler = getattr(self, "_maybe_say_filler", None)
            if filler:
                filler()
            self._speak_new_replies()
            if redraw:
                self.render()
            else:
                self._update_call_widgets()
        except Exception as error:   # BUG FIX: one failed step (e.g. Windows briefly locking the
            # patient file) used to stop this loop for good: no voice, no mic, no timer for the rest
            # of the call. Now the step is skipped and the call carries on.
            note = f"{type(error).__name__}: {error}"
            if note != getattr(self, "_last_call_step_error", None):   # once, not 13 times a second
                self._last_call_step_error = note
                debug_log.log("call", "call step failed, carrying on", error=note)
        finally:
            if self.call_open and self.call_state and getattr(self, "_call_poll_job", None) is None:
                self._call_poll_job = self.after(call_tick_ms(), self._tick_call)

    def _update_call_widgets(self):
        """Animate the equalizer, Sarah's mouth, the live captions, the call notice and the timer."""
        self._advance_reveal()
        self._update_captions()
        self._draw_call_wave()
        self._update_silence_popup()
        self.c.itemconfigure("call_timer", text=self._call_clock())

    # ---- interrupting Sarah ----------------------------------------------------------------------

    def _watch_for_interrupt(self, level):
        """Called with the mic loudness while Sarah talks. If the patient talks over her for a moment,
        she stops at once. Her own voice coming back through the speakers is learned first (a slowly
        fading peak), so only a voice clearly louder than that counts."""
        state = self.call_state
        settings = get_settings().call
        if not settings.interrupt_enabled or state.get("muted") or not state.get("sarah_speaking"):
            return
        now = time.monotonic()
        threshold = max(0.10, state.get("echo_peak", 0.0) * 1.6) / settings.interrupt_sensitivity
        if state.get("sarah_audio"):
            started = state.setdefault("audio_started", now)
            if now - started < 0.5:                 # still learning how loud her echo is
                state["echo_peak"] = max(state.get("echo_peak", 0.0), level)
                return
            if level < threshold:                   # keep following her echo, never the patient's voice
                state["echo_peak"] = max(state.get("echo_peak", 0.0) * 0.995, level)
        if level >= threshold:
            since = state.setdefault("talking_over_since", now)
            if now - since >= settings.interrupt_after_seconds:
                self.interrupt_sarah()
        elif level < threshold * 0.7:
            state.pop("talking_over_since", None)

    def interrupt_sarah(self):
        state = self.call_state
        debug_log.log("call", "patient interrupted Sarah: stopping her now")
        started = state.get("talking_over_since")
        state["speak_token"] = state.get("speak_token", 0) + 1     # her callbacks no longer count
        stop_speaking()
        state.update(sarah_speaking=False, sarah_audio=False, speaking_filler=False, deaf_until=0.0,
                     voice_queue=[])
        for key in ("talking_over_since", "audio_started", "echo_peak"):
            state.pop(key, None)
        reveal = state.get("reveal")
        if reveal:
            reveal["frozen"] = True                 # the captions keep only what she actually said
            note_cut_off(self, reveal)
        listener = getattr(self, "call_listener", None)
        if listener is not None:
            listener.take_preroll = True            # keep the words they said while cutting in
            # ...from just before their voice rose above hers (not her own words before that)
            listener.keep_after = (started - 0.3) if started else None
        apply_mic_gate(self)

    # ---- live words -----------------------------------------------------------------------------

    def _set_live_words(self, text):
        state = self.call_state
        old = state.get("partial", "").split()
        new = text.split()
        times = state.get("partial_times", [])
        same = 0                                    # words that didn't change keep their old timing
        while same < min(len(old), len(new)) and old[same].lower() == new[same].lower():
            same += 1
        state["partial"], state["partial_times"] = text, times[:same]
        state["partial_count"] = sum(1 for m in self.call_caption_lines() if m["role"] == "patient")

    def _reveal_add(self, message_id):
        state = self.call_state
        reveal = state.get("reveal")
        if (not reveal or reveal.get("frozen") or reveal.get("words", 0) >= 10 ** 6
                or (reveal.get("words", 0) >= self._shown_word_count(reveal.get("ids", ()))
                    and not state.get("sarah_speaking"))):
            reveal = state["reveal"] = {"ids": [], "words": 0.0, "times": {}}   # a fresh set of captions
        reveal["ids"].append(message_id)
        if not get_settings().call.live_captions:
            reveal["words"] = 10 ** 6

    def _shown_word_count(self, ids):
        """How many words the captions show for these replies (the same count _caption_items uses)."""
        from .chat import shown_text
        wanted = set(ids)
        return sum(len(shown_text(m, self.lang).split()) for m in self.call_caption_lines() if m["id"] in wanted)

    def _caption_span(self, ids, text):
        """Which caption words a piece of speech covers: words start..start+count of the current
        captions, plus where each spoken word starts in `text` (0..1), to match the voice's progress."""
        reveal = self.call_state.get("reveal") or {}
        order = list(reveal.get("ids", ()))
        if not ids or ids[0] not in order:
            return None
        letters = max(1, len(text))
        starts = [match.start() / letters for match in re.finditer(r"\S+", text)]
        return {"start": self._shown_word_count(order[:order.index(ids[0])]),
                "count": self._shown_word_count(ids), "starts": starts,
                "heard": collections.deque(), "fraction": None}

    def _advance_reveal(self):
        """Sarah's words appear exactly as she says them: the voice reports how far through the text
        it is (and WHEN that sound is heard), and the captions follow it. If a voice can't report
        that, the words appear at her usual speaking speed while sound is playing."""
        state = self.call_state
        now = time.monotonic()
        dt, state["reveal_tick"] = now - state.get("reveal_tick", now), now
        reveal = state.get("reveal")
        if not reveal or reveal.get("frozen"):
            return
        span = state.get("speech_span")
        if (span and span.get("token") == state.get("speak_token")
                and getattr(get_settings().call, "captions_follow_voice", True)):
            heard = span["heard"]
            while heard and heard[0][1] <= now:          # progress whose sound has reached the ear
                span["fraction"] = max(span["fraction"] or 0.0, heard.popleft()[0])
            if span["fraction"] is not None:
                said = sum(1 for start in span["starts"] if start < span["fraction"] + 1e-6)
                target = span["start"] + said * span["count"] / max(1, len(span["starts"]))
                # BUG FIX: some sound cards take a big piece of audio at once, so the voice said
                # "already heard" for words still to come and the whole sentence popped up. Words
                # now never appear faster than a person can talk (caption_max_words_per_second).
                fastest = float(getattr(get_settings().call, "caption_max_words_per_second", 5.0))
                reveal["words"] = max(reveal["words"], min(target, reveal["words"] + fastest * dt))
                return
        if state.get("reply_held_since"):
            return            # she is waiting for the patient to finish: her words wait too
        speed = get_settings().call.caption_words_per_second
        reveal.setdefault("since", now)
        if state.get("sarah_audio"):
            reveal["played"] = True
            reveal["words"] += speed * dt
        # BUG FIX (captions before her voice): this gave up on the voice after 2 s, but DeepSeek's
        # voice often takes 1-2 s to start, so the words ran ahead of her. Wait as long as the voice
        # itself waits; if it gives up, the captions read along on their own.
        elif (not state.get("speaker_enabled") or not state.get("voice")
              or (not reveal.get("played")
                  and now - reveal["since"] > float(getattr(get_settings().call,
                                                            "deepseek_voice_first_audio_seconds", 8)) + 0.5)):
            reveal["words"] += speed * 1.5 * dt      # no sound (or it's very late): reading pace
        if not state.get("sarah_audio"):
            state.pop("audio_started", None)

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
        if self.patient_id not in self.service.busy or patient_mid_turn(self):
            return
        state["filler_said"] = True
        lines = fillers(self.lang)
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
                new.append((message["id"], message["text"]))
                self._reveal_add(message["id"])
        if new and self.call_state.get("waiting_since"):
            debug_log.log("call", "reply ready", after=f"{time.monotonic() - self.call_state['waiting_since']:.1f}s")
            self.call_state["turn_reply_at"] = time.monotonic()
            self.call_state["waiting_since"] = None
        queue = self.call_state.setdefault("voice_queue", [])
        if new and self.call_state.get("speaker_enabled"):
            queue.extend(new)
        # the patient is still talking (or their words are still being written down): wait for them,
        # so nothing they say is lost or answered out of order (never longer than turn_max_wait_seconds)
        if queue and patient_mid_turn(self):
            held = self.call_state.setdefault("reply_held_since", time.monotonic())
            if time.monotonic() - held < turn_max_wait():
                return
        self.call_state.pop("reply_held_since", None)
        # BUG FIX: the reply cut "One moment, let me think." to "One moment, l-" and its own voice then
        # took seconds more (it's fetched early anyway). The short filler now finishes first;
        # [call] filler_finishes_before_reply = false brings back the instant takeover.
        takeover = self.call_state.get("speaking_filler") and             not getattr(get_settings().call, "filler_finishes_before_reply", True)
        if queue and (not self.call_state.get("sarah_speaking") or takeover):
            ids = [item[0] for item in queue if isinstance(item, tuple)]
            text = "\n\n".join(item[1] if isinstance(item, tuple) else item for item in queue)
            queue.clear()
            self._speak_on_call(text, ids)

    def _speak_on_call(self, text, ids=()):
        """Speak Sarah's reply with the microphone CLOSED, so she never hears (and answers) herself.

        Each reply gets a numbered token. BUG FIX: when a second reply started, stopping the
        first one ran the first one's "done" callback, which switched the mic back on while the
        second reply was still playing through the speakers. Now a callback only counts if it
        belongs to the reply that is currently speaking.
        """
        state = self.call_state
        token = state.get("speak_token", 0) + 1
        state["speak_token"] = token
        listener = getattr(self, "call_listener", None)
        if listener is not None:
            listener.context = text      # Whisper hears the patient's answer as an answer to THIS
        # "speaking" = a reply is on its way or playing (mic closed, silence card waits);
        # "audio" = sound is ACTUALLY coming out (only then does her mouth move).
        state["sarah_speaking"] = True
        state["speaking_filler"] = False
        said_lately = state.setdefault("said_lately", collections.deque(maxlen=4))
        said_lately.append(text)            # what she says, fillers too: her echo is checked against it
        if state.get("heard"):
            # BUG FIX (audit B4): these are the patient's words; they were thrown away. They wait
            # until she has finished, then they're the patient's turn.
            keep = getattr(get_settings().call, "keep_words_said_over_sarah", True)
            debug_log.log("call", "heard (kept until she finishes)" if keep else "heard (DROPPED)",
                          why="Sarah started talking", text=debug_log.snippet(" ".join(state["heard"])))
            if keep:
                state.setdefault("said_over_sarah", []).extend(state["heard"])
            state["heard"] = []
        apply_mic_gate(self)          # close the mic NOW, before any sound comes out
        tail = echo_tail(self)
        lang = self.lang
        started = time.monotonic()
        debug_log.log("voice", "speaking", reply=token, words=len(text.split()))
        span = self._caption_span(list(ids), text) if ids else None
        if span:
            span["token"] = token
        state["speech_span"] = span

        def progress(fraction, at):     # from the voice's thread: just note it, the tick applies it
            if span is not None and state.get("speak_token") == token:
                span["heard"].append((fraction, at))

        def playing(value):
            if value:
                state["voice_failures"] = 0
            if state.get("speak_token") == token:
                state["sarah_audio"] = value
                sent = state.pop("turn_sent", None)
                if value and sent and not state.get("speaking_filler"):
                    now = time.monotonic()
                    reply_at = state.pop("turn_reply_at", now)
                    # where the wait went, after the patient's words were written down (Whisper's own
                    # time is the "transcribed ... wait_after_pause" line just before)
                    debug_log.log("call", "turn timing", words_to_voice=f"{now - sent:.1f}s",
                                  ai_reply=f"{reply_at - sent:.1f}s", voice_start=f"{now - reply_at:.1f}s")
                debug_log.log("voice", "sound " + ("playing" if value else "paused"), reply=token)

        def done():
            if state.get("speak_token") != token:
                debug_log.log("voice", "old reply finished (ignored)", reply=token)
                return
            state["sarah_audio"] = False
            state["deaf_until"] = time.monotonic() + tail
            listener = getattr(self, "call_listener", None)
            if listener is not None and not state.get("muted"):
                # an answer that starts inside the echo pause keeps its first words (from the moment
                # her echo has died away)
                listener.keep_after = time.monotonic() + float(getattr(get_settings().call,
                                                                       "echo_settle_seconds", 0.25))
            state["sarah_speaking"] = False
            reveal = state.get("reveal")
            if reveal and not reveal.get("frozen"):
                if span:   # finished: show every word she just said (NOT replies still waiting their turn)
                    reveal["words"] = max(reveal["words"], span["start"] + span["count"])
                elif not state.get("voice_queue"):
                    reveal["words"] = 10 ** 6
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
        speak(text, lang, on_done=done, on_playing=playing, on_error=failed, voice=state["voice"],
              on_progress=progress)

    def _send_call_text(self, text):
        debug_log.log("call", "sent to Sarah", text=debug_log.snippet(text))
        state = self.call_state
        state["waiting_since"] = time.monotonic()
        state["turn_sent"] = state["waiting_since"]
        state["filler_said"] = False
        patient_id = self.patient_id
        self.service.busy.add(patient_id)

        def reply_saved():   # called from the worker thread the moment the reply is stored
            state["reply_ready"] = True
        state["reply_in_flight"] = time.monotonic()

        def work():
            try:
                self.service.handle_message(patient_id, text, "call", on_update=reply_saved)
            finally:
                state["reply_in_flight"] = None
                state["reply_ready"] = True
        self.run_in_background(work)

    def toggle_call_mute(self):
        self.call_state["muted"] = not self.call_state.get("muted")
        self.call_state["level"] = 0.0
        debug_log.log("call", "patient pressed " + ("Mute" if self.call_state["muted"] else "Unmute"))
        listener = getattr(self, "call_listener", None)
        if self.call_state["muted"] and listener is not None:
            listener.keep_after, listener.take_preroll = None, False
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
        events, listener = getattr(self, "call_events", None), getattr(self, "call_listener", None)
        said = her_recent_lines(self) if state else []
        over = [w for w in state.get("said_over_sarah") or [] if not is_echo(w, said)]
        leftover = {"heard": list(state.get("heard") or []) + over, "muted": state.get("muted")}
        self._stop_call_input()          # sound and mic stop at once; the screen then glides away
        if hasattr(self, "service") and (leftover["heard"] or listener is not None):
            service, patient_id = self.service, self.patient_id
            self.run_in_background(lambda: send_words_after_hang_up(service, patient_id, leftover, events, listener))
        animate = getattr(self, "animate_page_exit", None)
        if animate and state and not state.get("closing"):
            state["closing"] = True
            animate(lambda: self._finish_close_call(state))
            return
        self._finish_close_call(state)

    def _finish_close_call(self, state):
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
