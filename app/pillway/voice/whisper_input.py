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
END_SILENCE = 0.8                  # seconds of quiet that end a turn (settings: end_of_speech_seconds)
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

# SPEED: Whisper always "listens" to a 30-second sheet of audio, even for a 1-second "yes" (the rest is
# padding). Most of its time goes on that sheet. A shorter sheet (whisper_window_seconds) is ~3x faster
# with the same accuracy in our tests. Per-thread, so the live preview and the main model never clash.
_window = threading.local()
_window_hooked = []


def _hook_window():
    """Teach faster-whisper to pad to our sheet length instead of always 30 s. If a future version
    of faster-whisper changes inside, this quietly does nothing and Whisper works as before."""
    if _window_hooked:
        return True
    try:
        import faster_whisper.transcribe as ft
        original = ft.pad_or_trim

        def pad_or_trim(array, length=3000, *, axis=-1):
            frames = getattr(_window, "frames", None)
            return original(array, frames if (frames and length == 3000) else length, axis=axis)
        ft.pad_or_trim = pad_or_trim
        _window_hooked.append(True)
        return True
    except Exception:
        return False


def _window_frames(seconds_of_audio, call):
    """Sheet length in Whisper frames (100 per second): at least whisper_window_seconds, always at
    least the clip plus 1 s of quiet, never more than the full 30 s. None = the full 30 s."""
    window = float(getattr(call, "whisper_window_seconds", 10.0))
    if window <= 0 or window >= 30 or not _hook_window():
        return None
    need = max(window, seconds_of_audio + 1.0)
    return None if need >= 30 else int(need * 100)


def _repeats(text):
    """True when Whisper got stuck saying the same thing over ("not yet not yet", "so so so"):
    a short sheet sometimes does that, so we listen again with the full sheet."""
    import re
    words = re.sub(r"[^a-z0-9' ]", " ", (text or "").lower()).split()
    for n in range(2, 6):
        for i in range(len(words) - 2 * n + 1):
            if words[i:i + n] == words[i + n:i + 2 * n]:
                return True
    return any(words[i] == words[i + 1] == words[i + 2] for i in range(len(words) - 2))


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
        if size != model_name(lang) and size == preview_model_name(lang):
            # the live-words model shares the CPU with the real one: keep it small so the final
            # words (what Sarah answers to) are never slowed down by it
            threads = max(1, min(threads, int(getattr(call, "whisper_preview_cpu_threads", 2) or 2)))
        _models[size] = _load_on_best_device(WhisperModel, size, call, threads, folder)
        return _models[size]


def _cuda_available():
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def _warm_up(model):
    """One silent run right after loading: the first real answer is then as fast as the rest
    (the very first run is much slower). Returns how long one answer takes on this computer."""
    import numpy as np
    segments, _info = model.transcribe(np.zeros(RATE, dtype=np.float32), language="en", beam_size=1,
                                       without_timestamps=True, condition_on_previous_text=False)
    list(segments)
    # then time one answer the way the call really does it (the first run above is always slow)
    from config import get_settings
    began = time.monotonic()
    noise = (np.random.default_rng(0).standard_normal(2 * RATE) * 0.01).astype(np.float32)
    _decode(model, noise, "en", "", int(getattr(get_settings().call, "whisper_beam_size", 3)), 0.0)
    return time.monotonic() - began


def _load_on_best_device(WhisperModel, size, call, threads, folder):
    """The graphics card when there is one that works ([call] whisper_device = "auto"), else the CPU.
    A card without its drivers only fails at the first transcription, so the warm-up run is part of
    the test: if it fails, the CPU is used instead, never a broken call."""
    from .. import debug_log
    device = getattr(call, "whisper_device", "auto")
    compute = getattr(call, "whisper_compute_type", "int8")
    tries = []
    if device in ("auto", "cuda") and (device == "cuda" or _cuda_available()):
        tries.append(("cuda", "int8_float16" if compute == "int8" else compute))
    if device != "cuda":
        tries.append(("cpu", compute if compute != "float16" else "int8"))
    error = None
    for where, kind in tries:
        try:
            model = WhisperModel(size, device=where, compute_type=kind, cpu_threads=threads,
                                 download_root=str(folder))
            took = _warm_up(model)
            debug_log.log("speech", f"Whisper '{size}' ready on {where}", one_answer_takes=f"{took:.2f}s",
                          threads=threads if where == "cpu" else "-")
            return model
        except Exception as problem:        # e.g. graphics-card drivers missing: try the CPU
            error = problem
            debug_log.log("speech", f"Whisper on {where} failed", error=f"{type(problem).__name__}: {problem}")
    raise error


def preload(model_root, lang="en"):
    """Get the model ready in the background when the app starts, so the mic works instantly later.
    The other language's model loads right after, so switching EN/FR during a call is instant too."""
    def work():
        from config import get_settings
        try:
            load_model(model_root, lang=lang)
            if preview_model_name(lang) != model_name(lang):
                load_model(model_root, lang=lang, size=preview_model_name(lang))
            # the other language's model only if asked: loading it steals the CPU (and memory) from
            # the call while you talk (it made the first answer of a call ~2 s slower)
            if model_name("fr") != model_name("en") and getattr(get_settings().call,
                                                                 "whisper_preload_other_language", False):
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


def _suspicious():
    """Stock phrases Whisper INVENTS from short or unclear sound ("Thank you very much." when the
    patient said "yes yes"). They are double-checked, never trusted blindly. data/keywords.json."""
    from ..core.content import keywords
    try:
        return {h.lower().strip(" .!?,") for h in keywords("whisper_suspicious")["phrases"]}
    except (KeyError, TypeError):
        return set()


def last_sarah_line(record):
    """The last thing Sarah said to this patient (her question), for Whisper's context."""
    for message in reversed((record or {}).get("messages", []) or []):
        if message.get("role") == "sarah" and message.get("text"):
            return message["text"]
    return ""


def _tail(context):
    """The end of Sarah's last line, as much as [call] whisper_question_chars allows."""
    from config import get_settings
    chars = int(getattr(get_settings().call, "whisper_question_chars", 220))
    return " ".join((context or "").split())[-chars:] if chars > 0 else ""


def with_context(prompt, context, lang="en"):
    """The hint words + what Sarah just asked. Whisper reads this as "the conversation so far", so a
    short "yes yes" after "Did you take your Metformin?" is heard as an answer, not a stock phrase."""
    context = _tail(context)                               # Whisper only reads ~200 words back
    return (prompt or hints(lang)) + (" " + context if context else "")


def _decode(model, audio, lang, prompt, beam, temperature):
    from config import get_settings
    call = get_settings().call
    frames = _window_frames(len(audio) / RATE, call)
    if frames:
        _window.frames = frames
        try:
            text, sure = _decode_once(model, audio, lang, prompt, beam, temperature, call)
        finally:
            _window.frames = None
        if not _repeats(text):
            return text, sure
        if not getattr(call, "whisper_repeats_full_recheck", False):
            return _collapse_repeats(text), sure     # instant: just cut the repeat out
    return _decode_once(model, audio, lang, prompt, beam, temperature, call)


def _collapse_repeats(text):
    """ "Not yet. Not yet." -> "Not yet."  (a phrase said twice in a row is kept once; a single word
    said 3+ times in a row is kept once). Punctuation and capitals of the first copy are kept."""
    import re
    tokens = text.split()
    plain = [re.sub(r"[^a-z0-9']", "", t.lower()) for t in tokens]
    changed = True
    while changed:
        changed = False
        for n in range(5, 1, -1):
            for i in range(len(plain) - 2 * n + 1):
                if plain[i:i + n] == plain[i + n:i + 2 * n]:
                    del tokens[i + n:i + 2 * n], plain[i + n:i + 2 * n]
                    changed = True
                    break
            if changed:
                break
        if not changed:
            for i in range(len(plain) - 2):
                if plain[i] == plain[i + 1] == plain[i + 2]:
                    del tokens[i + 1], plain[i + 1]
                    changed = True
                    break
    return " ".join(tokens)


def _decode_once(model, audio, lang, prompt, beam, temperature, call):
    threshold = getattr(call, "whisper_no_speech_threshold", 0.6)
    segments, _info = model.transcribe(
        audio, language="fr" if lang == "fr" else "en", beam_size=beam,
        vad_filter=bool(getattr(call, "whisper_vad_filter", False)),
        condition_on_previous_text=False, initial_prompt=prompt,
        no_speech_threshold=threshold, temperature=temperature, without_timestamps=True)
    kept, sure = [], []
    for seg in segments:
        # silence only when Whisper thinks "no speech" AND is unsure of the words (BUG FIX: a short
        # "yes" often gets a high no-speech score on its own, and was thrown away)
        silent = getattr(seg, "no_speech_prob", 0) >= threshold and \
            getattr(seg, "avg_logprob", 0) < float(getattr(call, "whisper_silence_unsure_below", -0.7))
        if seg.text.strip() and not silent:
            kept.append(seg.text.strip())
            sure.append(getattr(seg, "avg_logprob", 0.0))
    return " ".join(kept).strip(), (min(sure) if sure else -9.0)


def first_listen(model, raw, lang, prompt=None, beam=None, context=""):
    """Whisper's first listen. Cheap to throw away: an early guess that turns out out-of-date never
    pays for the double-check (that only runs, in finish(), on words that are actually used)."""
    import numpy as np
    from config import get_settings
    call = get_settings().call
    beam = beam or getattr(call, "whisper_beam_size", 3)
    temperature = float(getattr(call, "whisper_temperature", 0.0))
    if not getattr(call, "whisper_use_question", True):
        context = ""
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    hint = prompt or hints(lang)
    text, sure = _decode(model, audio, lang, with_context(hint, context, lang), beam, temperature)
    stock = _clean(text) in _suspicious()
    unsure = sure < float(getattr(call, "whisper_unsure_below", -0.8))
    check = bool(text and (stock or unsure) and getattr(call, "whisper_double_check", True) and beam > 1)
    return {"text": text, "sure": sure, "stock": stock, "check": check, "audio": audio, "beam": beam,
            "hint": hint, "context": context}


def finish(first, model, lang, check_model=None):
    """The first listen -> the final words: a second listen when it was unsure or heard one of
    Whisper's stock phrases (a stock phrase is only kept if the second listen hears it too), then
    the noise filters. check_model = a bigger, more accurate model for that second listen."""
    from config import get_settings
    call = get_settings().call
    text, sure, context = first["text"], first["sure"], first["context"]
    if first["check"]:
        again, sure_again = _decode(check_model or model, first["audio"], lang, _tail(context) or None,
                                    max(first["beam"], int(getattr(call, "whisper_double_check_beam", 5))), 0.0)
        from .. import debug_log
        debug_log.log("speech", "double-checked", first=debug_log.snippet(text), second=debug_log.snippet(again),
                      why="stock phrase" if first["stock"] else "unsure")
        if first["stock"]:
            if _clean(again) != _clean(text):      # the second listen disagrees with the stock phrase
                text = "" if (not again or _clean(again) in _suspicious()) else again
        elif again and (check_model is not None or sure_again > sure):
            text = again                           # unsure: the accurate model (or the surer listen) wins
    if _clean(text) in _ignored():
        return ""
    return "" if _only_hint_words(text, first["hint"]) else text


def _clean(text):
    return (text or "").lower().strip(" .!?,")


def transcribe(model, raw, lang, prompt=None, beam=None, context="", check_model=None):
    """Raw 16-bit audio -> cleaned text (or "" if it was noise). beam=1 for quick live previews.
    context = what Sarah just said (her question). Settings: [call] whisper_* in settings.toml."""
    return finish(first_listen(model, raw, lang, prompt, beam, context), model, lang, check_model)


def _only_hint_words(text, hint):
    """In silence Whisper sometimes just reads its hint list back ("Metformin, Ramipril, insulin").
    Nobody answers like that, so that is noise, not the patient."""
    import re
    words = re.findall(r"[\w']+", text.lower())
    hint_words = set(re.findall(r"[\w']+", (hint or "").lower()))
    return len(words) >= 3 and all(word in hint_words for word in words)


class Segmenter:
    """Finds the start and end of each spoken sentence from block loudness (no extra libraries)."""

    def __init__(self, end_silence=None, early_silence=None, sensitivity=1.0, min_speech=0.2, max_utterance=None):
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
        try:
            from config import get_settings
            call = get_settings().call
            self.noise_ratio = float(getattr(call, "speech_noise_ratio", 2.0))
            self.min_level = float(getattr(call, "speech_min_level", 0.015))
            window = float(getattr(call, "noise_window_seconds", 6.0))
            self.percentile = int(getattr(call, "noise_percentile", 10))
            self.quiet_ratio = float(getattr(call, "speech_end_quiet_ratio", 0.8))
            ignore = float(getattr(call, "early_guess_ignore_sound_seconds", 0.15))
        except Exception:
            self.noise_ratio, self.min_level, window, self.percentile, self.quiet_ratio = 2.0, 0.015, 6.0, 10, 0.8
            ignore = 0.15
        # a faint sound this short after the words (a breath, a click) doesn't make the early guess
        # out of date (0 = any sound does, as before)
        self.max_bump = max(0, round(ignore * RATE / BLOCK))
        self.bump = 0           # blocks of faint sound (not quiet, not speech) since they went quiet
        # the room's own loudness = the quietest moments of the last few seconds (always kept up to
        # date, even while someone talks, so a noisy room can never leave it "listening" forever)
        self.levels = deque(maxlen=max(10, round(window * RATE / BLOCK)))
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
        # speech = clearly louder than the room's own noise. BUG FIX: it had to be 2.8x the noise and
        # above a fixed 0.035, so a short "yes" on a quiet or noisy laptop mic was never heard at all.
        # Whisper's own silence filter throws away anything that wasn't really speech.
        self.levels.append(level)
        ordered = sorted(self.levels)
        self.noise = ordered[len(ordered) * self.percentile // 100]   # the room's background
        threshold = max(self.min_level, self.noise * self.noise_ratio) / self.sensitivity
        if not self.speaking:
            self.history = (self.history + [raw])[-self.pre_roll:]
            if level > threshold and len(self.levels) > 1:
                self.speaking, self.quiet_blocks, self.loud_blocks, self.bump = True, 0, 1, 0
                self.buffer = list(self.history)
            return None
        self.buffer.append(raw)
        if level >= threshold:
            self.loud_blocks += 1
        if level < threshold * self.quiet_ratio:
            self.quiet_blocks += 1
        else:
            if level >= threshold:
                if self.quiet_blocks or self.bump:
                    self.pause += 1   # talking again: any early guess from that pause is out of date
                self.bump = 0
            elif self.quiet_blocks or self.bump:
                # BUG FIX ("No." took 2.6 s): a breath or click after the words used to make the early
                # guess out of date, so Whisper started over, behind the old run. A faint sound only
                # does if it lasts longer than a moment (it could be soft words).
                self.bump += 1
                if self.bump == self.max_bump + 1:
                    self.pause += 1
            self.quiet_blocks = 0
        quiet = self.quiet_blocks * BLOCK / RATE
        if self.loud_blocks >= self.min_blocks and abs(quiet - self.early_silence) < BLOCK / RATE / 2:
            self.early_ready = True
        too_long = len(self.buffer) * BLOCK / RATE >= self.max_utterance
        if quiet >= self.end_silence - 1e-9 or too_long:
            audio, self.buffer, self.history = b"".join(self.buffer), [], []
            spoken = self.loud_blocks
            self.speaking, self.quiet_blocks, self.loud_blocks, self.bump = False, 0, 0, 0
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
        self.bump = 0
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
                          getattr(call, "min_speech_seconds", 0.2),
                          getattr(call, "max_sentence_seconds", MAX_UTTERANCE))
    # one Whisper job at a time (they share the CPU); early guesses and full sentences queue here
    whisper = ThreadPoolExecutor(max_workers=1)
    # what the call screen needs to know to treat everything said in one turn as ONE message:
    # "speaking" = the patient is talking right now; "pending" = their words still being written down.
    # BUG FIX: a pause mid-sentence ("Okay... I've been feeling well") used to send "Okay." on its own;
    # the rest arrived while Sarah was answering and was used as the patient's NEXT answer.
    activity = {"speaking": False, "pending": 0}
    listener.activity = activity
    counts = threading.Lock()
    running = {"jobs": 0}

    def submit(audio, work=None):
        """Queue one Whisper run (a first listen, or `work`); counted, so live previews never compete
        with it for the CPU."""
        with counts:
            running["jobs"] += 1
        job = whisper.submit(work) if work else whisper.submit(
            first_listen, model, audio, lang, prompt, context=getattr(listener, "context", ""))

        def finished_job(_job):
            with counts:
                running["jobs"] -= 1
        job.add_done_callback(finished_job)
        return job

    def queue_sentence(audio, job):
        with counts:
            activity["pending"] += 1
        sentences.put((audio, job))
    # live previews get their own lane, so the real (final) transcription never waits behind one
    previews = ThreadPoolExecutor(max_workers=1)
    early = {"pause": None, "job": None}
    # live preview: the words so far, re-read every few tenths of a second while the patient talks
    live = {"on": getattr(call, "live_transcript", True), "job": None, "blocks": 0,
            "every": max(1, round(getattr(call, "live_transcript_every_seconds", 0.6) * RATE / BLOCK)),
            "sentence": 0}
    # while Sarah talks the mic is "muted" for transcription, but we still watch the loudness (so the
    # patient can interrupt her) and keep the last moment of audio, so their first words aren't lost
    preroll = deque(maxlen=max(1, round(getattr(call, "interrupt_keep_seconds", 1.5) * RATE / BLOCK)))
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
                if job is None or job.cancelled():
                    job = submit(audio)
                first = job.result()
                text = submit(None, lambda: finish(first, model, lang)).result() if first["check"] else \
                    finish(first, model, lang)
                from .. import debug_log
                debug_log.log("speech", "transcribed", wait_after_pause=round(time.monotonic() - began, 2),
                              early_guess=job is not None and job is early.get("used"),
                              audio_seconds=round(len(audio) / 2 / RATE, 1))
            except Exception as error:
                with counts:
                    activity["pending"] = 0
                events.put(("error", f"Speech recognition failed: {type(error).__name__}: {error}"))
                stop.set()
                capture_done.set()
                return
            if text:
                events.put(("final", text))
            else:
                from .. import debug_log
                debug_log.log("speech", "Whisper heard only noise (ignored)")
            with counts:          # AFTER the final is queued, so the screen never sees "nothing pending"
                activity["pending"] = max(0, activity["pending"] - 1)   # with the words still unseen
            events.put(("pending", activity["pending"]))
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
                if activity["speaking"]:
                    activity["speaking"] = False
                    events.put(("speech", False))
                preroll.append((time.monotonic(), raw))      # kept, so the patient's first words survive
                if getattr(listener, "watch_while_muted", False):
                    events.put(("echo_level", audio_level(raw)))
                was_muted["value"] = True
                continue
            if was_muted["value"]:
                was_muted["value"] = False
                keep_after = getattr(listener, "keep_after", None)
                if getattr(listener, "take_preroll", False) and keep_after is None:
                    keep_after = 0.0                           # the patient cut Sarah off: keep their start
                listener.take_preroll, listener.keep_after = False, None
                if keep_after is not None:
                    # BUG FIX: an answer that started right after Sarah stopped (inside the echo pause)
                    # lost its first words. Only audio from after her echo has died away is replayed.
                    for at, old in preroll:
                        if at >= keep_after:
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
                talking = segmenter.speaking or finished is not None
                if finished:
                    with counts:   # counted BEFORE "stopped talking" shows, so Sarah never slips in between
                        activity["pending"] += 1
                if segmenter.speaking != activity["speaking"]:
                    activity["speaking"] = segmenter.speaking
                    events.put(("speech", segmenter.speaking))   # the screen shows "…" at once
                guess = segmenter.early_audio()
                if guess:   # just went quiet: start writing it down now, in case this is the end
                    early["want"] = segmenter.pause
                if early.get("want") is not None:
                    old = early.get("job")
                    if old is not None and early.get("pause") == early["want"]:
                        early["want"] = None                 # this pause already has its guess (still valid)
                        old = None
                    elif old is not None and early.get("pause") != early["want"] and old.cancel():
                        old = None                           # an older guess still waiting: drop it
                    if early["want"] != segmenter.pause or not segmenter.speaking:
                        early["want"] = None                 # they talked again (or it ended): too late
                    elif old is None or old.done():
                        # never queue a guess behind one still running (it would only delay the
                        # final); try again on the next block, still inside the same pause
                        early.update(pause=segmenter.pause, job=submit(b"".join(segmenter.buffer)), want=None)
                if finished:
                    # the early guess counts only if they did not talk again since it was made
                    job = early["job"] if early["pause"] == pause_before else None
                    if early["job"] is not None and job is None:
                        early["job"].cancel()                 # out of date: don't let it hold the CPU
                    if job is None:
                        from .. import debug_log
                        debug_log.log("speech", "early guess not used", why="they spoke again after it"
                                      if early["job"] is not None else "Whisper was still busy (or no pause)")
                    early["used"] = job
                    early.update(pause=None, job=None)
                    sentences.put((finished, job))           # (already counted as pending above)
                    live["sentence"] += 1
                    live["blocks"] = 0
                elif live["on"] and talking and not segmenter.quiet_blocks:
                    # (only while they are actually talking, and never while a real transcription
                    # runs: the CPU goes to the words Sarah answers to, not to the live preview)
                    live["blocks"] += 1
                    busy = live["job"] is not None and not live["job"].done()
                    guessing = running["jobs"] > 0 or activity["pending"] > 0
                    if live["blocks"] >= live["every"] and not busy and not guessing:
                        live["blocks"] = 0
                        number = live["sentence"]

                        def preview(audio=b"".join(segmenter.buffer), number=number):
                            text = transcribe(quick_model, audio, lang, prompt,
                                              beam=getattr(call, "whisper_preview_beam_size", 1),
                                              context=getattr(listener, "context", ""))
                            if text and number == live["sentence"]:   # still the same sentence
                                events.put(("partial", text))
                        live["job"] = previews.submit(preview)
        while listener.transcribe and not muted.is_set() and not blocks.empty():  # audio still in the pipe
            raw = blocks.get_nowait()
            finished = segmenter.feed(raw, audio_level(raw))
            if finished:
                queue_sentence(finished, None)
        if listener.transcribe and not muted.is_set():
            last = segmenter.flush()
            if last:
                queue_sentence(last, None)
        activity["speaking"] = False
    capture_done.set()
    if sentences.qsize() or thread.is_alive():
        events.put(("status", "Finishing…"))
    deadline = time.monotonic() + 30   # wait for the last words before saying "stopped"
    while thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    events.put(("state", "stopped"))
