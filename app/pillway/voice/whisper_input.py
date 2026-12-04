"""Accurate on-device speech-to-text with Whisper (the `faster-whisper` package).

Called by: voice/speech_input.py, first choice when installed ("auto" or "whisper").
Why: the small Vosk model often mishears people. Whisper understands natural speech and
accents much better, still runs entirely on this computer (no audio leaves it), and is
primed with the words this app expects (medications, symptoms) so they come out right.

How it works (plain words):
1. The microphone streams audio in 0.1-second blocks; each block's loudness feeds the meter.
2. A simple voice detector notices when you START talking (louder than the room's
   background noise) and when you STOP (end_of_speech_seconds of quiet, 0.5 s by default).
3. SPEED: as soon as you go quiet for 0.2 s, Whisper starts writing down what you said
   in the background ("early guess"). If you stay quiet, the text is ready the moment the
   pause counts as the end, so Sarah gets it almost instantly. If you start talking again,
   the early guess is thrown away and the whole sentence is written down at the end.
4. The text comes back as a "final" event, exactly like the other engines, so the rest of
   the app is unchanged.
The models download once into the app's data folder (about 480 MB for "small", 140 MB for "base").
5. LIVE WORDS: while you talk, a smaller quick model (whisper_preview_model) shows the words so far;
   the final, accurate words come from the main model (whisper_model).
"""

import os
import queue
from collections import deque
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .speech_input import MIC_BLOCKED_HINT, audio_level

RATE = 16000
BLOCK = 1600                       # 0.1 s
END_SILENCE = 0.5                  # seconds of quiet that end a sentence (settings: end_of_speech_seconds)
EARLY_SILENCE = 0.2                # seconds of quiet before the "early guess" transcription starts
MAX_UTTERANCE = 20.0               # seconds; longer speech is cut and sent in pieces
PRE_ROLL = 3                       # blocks kept from just before speech started

# The hint words and the "ignore these" list live in data/keywords.json ("whisper_hints",
# "whisper_ignore") so they can be edited without touching code. BUG FIX kept there: the old hint
# ended with "yes, no." and "yeah yeah sure sure" came out as "no I'm not sure".


def hints(lang):
    """Rare words Whisper should know how to spell (names and units only)."""
    from ..core.content import keywords
    words = keywords("whisper_hints")
    return words.get(lang) or words["en"]


def _ignored():
    from ..core.content import keywords
    return {h.lower().strip(" .!") for h in keywords("whisper_ignore")["phrases"]}


def available():
    try:
        import faster_whisper  # noqa: F401
        import numpy  # noqa: F401
    except ImportError:
        return False
    return True


_models = {}   # model name -> loaded model (English ".en" and French multilingual can both be kept)
_model_lock = threading.Lock()


def model_name(lang="en"):
    """The Whisper model for this language. English calls use the English-only ".en" model when
    whisper_english_model is on: it hears English more accurately at the same speed."""
    from config import get_settings
    call = get_settings().call
    size = call.whisper_model
    if lang != "fr" and getattr(call, "whisper_english_model", True) and size in ("tiny", "base", "small", "medium"):
        return size + ".en"
    return size


def _quiet_download_warnings():
    """The model download prints scary-looking but harmless warnings on Windows ("symlinks not
    supported", "unauthenticated requests to the HF Hub"). They change nothing, so hide them."""
    import warnings
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_VERBOSITY", "error")
    warnings.filterwarnings("ignore", message=".*symlinks.*")
    warnings.filterwarnings("ignore", message=".*unauthenticated requests.*")
    try:
        from huggingface_hub.utils import logging as hf_logging
        hf_logging.set_verbosity_error()
    except Exception:
        pass


def preview_model_name(lang="en"):
    """The (smaller, quicker) model for the live words shown WHILE you talk. The final words always
    come from the main, more accurate model. Empty setting = use the main model for both."""
    from config import get_settings
    size = getattr(get_settings().call, "whisper_preview_model", "") or ""
    if not size:
        return model_name(lang)
    if lang != "fr" and getattr(get_settings().call, "whisper_english_model", True) and \
            size in ("tiny", "base", "small", "medium"):
        return size + ".en"
    return size


def load_model(model_root, events=None, lang="en", size=None):
    """Load Whisper ONCE and keep it (BUG FIX: it was reloaded every time the mic opened)."""
    size = size or model_name(lang)
    _quiet_download_warnings()
    with _model_lock:
        if size in _models:
            return _models[size]
        from faster_whisper import WhisperModel
        folder = model_root / "whisper"
        folder.mkdir(parents=True, exist_ok=True)
        if events is not None:
            downloaded = any(folder.glob(f"*{size}*"))
            events.put(("status", "Getting speech recognition ready…" if downloaded else
                        f"Downloading the speech model (one time only, '{size}'). This can take a few minutes…"))
        from config import get_settings
        call = get_settings().call
        threads = int(getattr(call, "whisper_cpu_threads", 0) or 0) or max(1, min(8, os.cpu_count() or 4))
        _models[size] = WhisperModel(size, device=getattr(call, "whisper_device", "cpu"),
                                     compute_type=getattr(call, "whisper_compute_type", "int8"),
                                     cpu_threads=threads, download_root=str(folder))
        return _models[size]


def preload(model_root, lang="en"):
    """Get the model ready in the background when the app starts, so the mic works instantly later.
    The other language's model loads right after, so switching EN/FR during a call is instant too."""
    def work():
        try:
            load_model(model_root, lang=lang)
            if preview_model_name(lang) != model_name(lang):
                load_model(model_root, lang=lang, size=preview_model_name(lang))
            if model_name("fr") != model_name("en"):
                load_model(model_root, lang="en" if lang == "fr" else "fr")
        except Exception as error:
            print(f"[speech] Whisper preload failed: {type(error).__name__}: {error}")
    threading.Thread(target=work, daemon=True).start()


def prompt_for(lang, extra_words=()):
    """The words Whisper should expect: the app's list, the settings list and this patient's medicines."""
    from config import get_settings
    words = [w for w in list(getattr(get_settings().call, "whisper_extra_words", []) or []) + list(extra_words or [])
             if isinstance(w, str) and w.strip()]
    base = hints(lang)
    seen = set()
    words = [w.strip() for w in words if not (w.strip().lower() in seen or seen.add(w.strip().lower()))]
    return base + (" " + ", ".join(words) + "." if words else "")


def transcribe(model, raw, lang, prompt=None, beam=None):
    """Raw 16-bit audio -> cleaned text (or "" if it was noise). beam=1 for quick live previews."""
    import numpy as np
    from config import get_settings
    beam = beam or getattr(get_settings().call, "whisper_beam_size", 3)
    threshold = getattr(get_settings().call, "whisper_no_speech_threshold", 0.6)
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    segments, _info = model.transcribe(
        audio, language="fr" if lang == "fr" else "en", beam_size=beam,
        vad_filter=bool(getattr(get_settings().call, "whisper_vad_filter", False)),
        condition_on_previous_text=False, initial_prompt=prompt or hints(lang),
        no_speech_threshold=threshold, temperature=float(getattr(get_settings().call, "whisper_temperature", 0.0)),
        without_timestamps=True)
    parts = [seg.text.strip() for seg in segments if getattr(seg, "no_speech_prob", 0) < threshold]
    text = " ".join(part for part in parts if part).strip()
    if text.lower().strip(" .!") in _ignored():
        return ""
    return "" if _only_hint_words(text, prompt or hints(lang)) else text


def _only_hint_words(text, hint):
    """In silence Whisper sometimes just reads its hint list back ("Metformin, Ramipril, insulin").
    Nobody answers like that, so that is noise, not the patient."""
    import re
    words = re.findall(r"[\w']+", text.lower())
    hint_words = set(re.findall(r"[\w']+", (hint or "").lower()))
    return len(words) >= 3 and all(word in hint_words for word in words)


class Segmenter:
    """Finds the start and end of each spoken sentence from block loudness (no extra libraries)."""

    def __init__(self, end_silence=None, early_silence=None, sensitivity=1.0, min_speech=0.3, max_utterance=None):
        self.end_silence = end_silence or END_SILENCE
        self.early_silence = early_silence or EARLY_SILENCE
        self.sensitivity = sensitivity or 1.0     # higher = quieter voices count as speech
        self.min_blocks = max(1, round(min_speech * RATE / BLOCK))
        self.max_utterance = max_utterance or MAX_UTTERANCE
        try:
            from config import get_settings
            lead = getattr(get_settings().call, "speech_lead_in_seconds", PRE_ROLL * BLOCK / RATE)
        except Exception:
            lead = PRE_ROLL * BLOCK / RATE
        self.pre_roll = max(1, round(lead * RATE / BLOCK))   # audio kept from just before speech started
        self.pause = 0          # counts pauses; an early guess is only valid for the pause it was made in
        self.early_ready = False
        self.noise = 0.01
        self.speaking = False
        self.quiet_blocks = 0
        self.loud_blocks = 0
        self.buffer = []
        self.history = []

    def feed(self, raw, level):
        """Feed one block. Returns the finished sentence's audio (bytes) or None."""
        threshold = max(0.035, self.noise * 2.8) / self.sensitivity
        if not self.speaking:
            self.history = (self.history + [raw])[-self.pre_roll:]
            if level > threshold:
                self.speaking, self.quiet_blocks, self.loud_blocks = True, 0, 1
                self.buffer = list(self.history)
            else:
                self.noise = self.noise * 0.95 + level * 0.05   # learn the room's background noise
            return None
        self.buffer.append(raw)
        if level >= threshold:
            self.loud_blocks += 1
        if level < threshold * 0.8:
            self.quiet_blocks += 1
        else:
            if self.quiet_blocks:
                self.pause += 1   # talking again: any early guess from that pause is out of date
            self.quiet_blocks = 0
        quiet = self.quiet_blocks * BLOCK / RATE
        if self.loud_blocks >= self.min_blocks and abs(quiet - self.early_silence) < BLOCK / RATE / 2:
            self.early_ready = True
        too_long = len(self.buffer) * BLOCK / RATE >= self.max_utterance
        if quiet >= self.end_silence - 1e-9 or too_long:
            audio, self.buffer, self.history = b"".join(self.buffer), [], []
            spoken = self.loud_blocks
            self.speaking, self.quiet_blocks, self.loud_blocks = False, 0, 0
            return audio if spoken >= self.min_blocks else None   # ignore clicks and coughs
        return None

    def early_audio(self):
        """The sentence so far, once per pause, when the patient has just gone quiet (else None)."""
        if not self.early_ready:
            return None
        self.early_ready = False
        return b"".join(self.buffer)

    def flush(self):
        """Stop pressed mid-sentence: hand over what was said so far (BUG FIX: it was thrown away)."""
        audio, spoken, was_speaking = b"".join(self.buffer), self.loud_blocks, self.speaking
        self.reset()
        return audio if was_speaking and spoken >= 2 and audio else None

    def reset(self):
        self.early_ready = False
        self.pause += 1
        self.speaking, self.quiet_blocks, self.loud_blocks, self.buffer, self.history = False, 0, 0, [], []


def run(listener, model=None):
    """Listen until listener.stop_event is set; post events to listener.events."""
    import sounddevice

    events, stop, muted = listener.events, listener.stop_event, listener.muted_event
    events.put(("state", "preparing"))
    if model is None:
        model = load_model(listener.model_root, events, lang=getattr(listener, "language", "en"))
    lang = getattr(listener, "language", "en")
    prompt = prompt_for(lang, getattr(listener, "extra_words", ()))
    try:   # the quick model for live words; if it can't load, the main one does both jobs
        quick_model = model if preview_model_name(lang) == model_name(lang) else \
            load_model(listener.model_root, lang=lang, size=preview_model_name(lang))
    except Exception:
        quick_model = model
    blocks = queue.Queue(maxsize=200)
    sentences = queue.Queue()
    from config import get_settings
    call = get_settings().call
    segmenter = Segmenter(getattr(call, "end_of_speech_seconds", END_SILENCE),
                          getattr(call, "early_guess_seconds", EARLY_SILENCE),
                          getattr(call, "speech_detection_sensitivity", 1.0),
                          getattr(call, "min_speech_seconds", 0.3),
                          getattr(call, "max_sentence_seconds", MAX_UTTERANCE))
    # one Whisper job at a time (they share the CPU); early guesses and full sentences queue here
    whisper = ThreadPoolExecutor(max_workers=1)
    # live previews get their own lane, so the real (final) transcription never waits behind one
    previews = ThreadPoolExecutor(max_workers=1)
    early = {"pause": None, "job": None}
    # live preview: the words so far, re-read every few tenths of a second while the patient talks
    live = {"on": getattr(call, "live_transcript", True), "job": None, "blocks": 0,
            "every": max(1, round(getattr(call, "live_transcript_every_seconds", 0.6) * RATE / BLOCK)),
            "sentence": 0}
    # while Sarah talks the mic is "muted" for transcription, but we still watch the loudness (so the
    # patient can interrupt her) and keep the last moment of audio, so their first words aren't lost
    preroll = deque(maxlen=max(1, round(getattr(call, "interrupt_keep_seconds", 0.8) * RATE / BLOCK)))
    was_muted = {"value": False}
    silent = {"blocks": 0, "warned": False}

    def on_audio(indata, _frames, _time, _status):
        if not stop.is_set():
            try:
                blocks.put_nowait(bytes(indata))
            except queue.Full:
                pass

    capture_done = threading.Event()

    def worker():
        # keeps going after Stop until every captured sentence has been transcribed
        while not (capture_done.is_set() and sentences.empty()):
            try:
                audio, job = sentences.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                began = time.monotonic()
                if job is None:
                    job = whisper.submit(transcribe, model, audio, lang, prompt)
                text = job.result()
                from .. import debug_log
                debug_log.log("speech", "transcribed", wait_after_pause=round(time.monotonic() - began, 2),
                              early_guess=job is not None and job is early.get("used"),
                              audio_seconds=round(len(audio) / 2 / RATE, 1))
            except Exception as error:
                events.put(("error", f"Speech recognition failed: {type(error).__name__}: {error}"))
                stop.set()
                capture_done.set()
                return
            if text:
                events.put(("final", text))
            else:
                from .. import debug_log
                debug_log.log("speech", "Whisper heard only noise (ignored)")
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    with sounddevice.RawInputStream(samplerate=RATE, blocksize=BLOCK, device=listener.device, dtype="int16",
                                    channels=1, callback=on_audio):
        events.put(("state", "listening"))
        while not stop.is_set():
            try:
                raw = blocks.get(timeout=0.1)
            except queue.Empty:
                continue
            if muted.is_set():
                segmenter.reset()
                if getattr(listener, "watch_while_muted", False):
                    preroll.append(raw)
                    events.put(("echo_level", audio_level(raw)))
                was_muted["value"] = True
                continue
            if was_muted["value"]:
                was_muted["value"] = False
                if getattr(listener, "take_preroll", False):   # the patient cut Sarah off: keep their start
                    listener.take_preroll = False
                    for old in preroll:
                        segmenter.feed(old, audio_level(old))
                preroll.clear()
            level = audio_level(raw)
            events.put(("level", level))
            silent["blocks"] = silent["blocks"] + 1 if not any(raw) else 0
            if silent["blocks"] == 40 and not silent["warned"]:
                silent["warned"] = True
                events.put(("status", MIC_BLOCKED_HINT))
            if listener.transcribe:
                pause_before = segmenter.pause
                finished = segmenter.feed(raw, level)
                guess = segmenter.early_audio()
                if guess:   # just went quiet: start writing it down now, in case this is the end
                    early.update(pause=segmenter.pause, job=whisper.submit(transcribe, model, guess, lang, prompt))
                if finished:
                    # the early guess counts only if they did not talk again since it was made
                    job = early["job"] if early["pause"] == pause_before else None
                    early["used"] = job
                    early.update(pause=None, job=None)
                    sentences.put((finished, job))
                    live["sentence"] += 1
                    live["blocks"] = 0
                elif live["on"] and segmenter.speaking:
                    live["blocks"] += 1
                    busy = live["job"] is not None and not live["job"].done()
                    guessing = early["job"] is not None and not early["job"].done()
                    if live["blocks"] >= live["every"] and not busy and not guessing:
                        live["blocks"] = 0
                        number = live["sentence"]

                        def preview(audio=b"".join(segmenter.buffer), number=number):
                            text = transcribe(quick_model, audio, lang, prompt,
                                              beam=getattr(call, "whisper_preview_beam_size", 1))
                            if text and number == live["sentence"]:   # still the same sentence
                                events.put(("partial", text))
                        live["job"] = previews.submit(preview)
        while listener.transcribe and not muted.is_set() and not blocks.empty():  # audio still in the pipe
            raw = blocks.get_nowait()
            finished = segmenter.feed(raw, audio_level(raw))
            if finished:
                sentences.put((finished, None))
        if listener.transcribe and not muted.is_set():
            last = segmenter.flush()
            if last:
                sentences.put((last, None))
    capture_done.set()
    if sentences.qsize() or thread.is_alive():
        events.put(("status", "Finishing…"))
    deadline = time.monotonic() + 30   # wait for the last words before saying "stopped"
    while thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    events.put(("state", "stopped"))
