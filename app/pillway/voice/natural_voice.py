"""Sarah's natural-sounding voice: a Microsoft neural voice via the free `edge-tts` package.

Called by: voice/tts.py (tried first; if anything fails, the computer's own voice is used).
Why: the voices built into Windows sound robotic. Neural voices have natural rhythm,
pitch movement and breathing pauses. Tuned (see [call] in settings.toml) to the
team's reference sample: upbeat, fairly quick, short phrases.

How it works (plain words):
1. speech_text() rewrites the reply the way a person would SAY it ("142/90" -> "142 over 90").
2. The text is split into sentences. Sentence 1 is voiced and starts playing while the
   next ones are prepared, so Sarah starts talking quickly.
3. Audio is played with the computer's own player (Windows MCI, `afplay` on Mac,
   `ffplay`/`mpg123` on Linux) and can be stopped at any moment.
Voiced sentences are cached on disk, so repeated lines are instant and work offline.
"""

import asyncio
import hashlib
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from config import get_settings

from ..storage.paths import data_folder


def available():
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        return False
    settings = get_settings().call
    return settings.natural_voice and settings.voice_engine != "computer"


# ---- 1. say it like a person ---------------------------------------------------------------

_UNITS = {
    "en": [(r"(\d)\s?mmol/L", r"\1 millimoles per litre"), (r"(\d)\s?mg\b", r"\1 milligrams"),
           (r"(\d)\s?kg\b", r"\1 kilograms"), (r"(\d)\s?g/kg\b", r"\1 grams per kilogram"),
           (r"(\d)\s?g\b", r"\1 grams"), (r"(\d{2,3})/(\d{2,3})", r"\1 over \2"),
           (r"\be\.g\.", "for example"), (r"\bi\.e\.", "that is"), (r"&", " and "), (r"\bvs\.?", "versus"),
           (r"\bDr\.", "Doctor"), (r"(\d)\s?%", r"\1 percent")],
    "fr": [(r"(\d)\s?mmol/L", r"\1 millimoles par litre"), (r"(\d)\s?mg\b", r"\1 milligrammes"),
           (r"(\d)\s?kg\b", r"\1 kilogrammes"), (r"(\d)\s?g/kg\b", r"\1 grammes par kilogramme"),
           (r"(\d)\s?g\b", r"\1 grammes"), (r"(\d{2,3})/(\d{2,3})", r"\1 sur \2"),
           (r"\bp\. ?ex\.", "par exemple"), (r"&", " et "), (r"(\d)\s?%", r"\1 pour cent")],
}


def speech_text(text, lang="en"):
    """Rewrite a written reply into what a person would actually say out loud."""
    text = re.sub(r":?\s*\n\s*[•▪►\-*]\s*", ". ", text)       # each bullet becomes its own sentence
    text = re.sub(r"[⚑•▪►✓✔→*#_`>]", " ", text)
    text = re.sub(r"(\d)\s?[–-]\s?(\d)", r"\1 to \2" if lang != "fr" else r"\1 à \2", text)
    text = re.sub(r"\(([^)]*)\)", r", \1,", text)          # brackets become a little pause
    text = re.sub(r"https?://\S+", "", text)
    for pattern, replacement in _UNITS.get(lang, _UNITS["en"]):
        text = re.sub(pattern, replacement, text)
    text = re.sub(r"\s*\n\s*\n\s*", ". ", text)               # paragraphs -> sentence breaks
    text = re.sub(r"\s*\n\s*", ", ", text)
    text = re.sub(r"\.{2,}|…", ".", text)
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    text = re.sub(r"([,.!?])\1+", r"\1", text)
    text = re.sub(r"\.,|,\.", ".", text)
    text = re.sub(r":\s*,|,\s*:", ":", text)
    text = re.sub(r"(^|[.!?]\s+)([a-zà-ÿ])", lambda m: m.group(1) + m.group(2).upper(), text)
    if lang == "en" and getattr(get_settings().call, "voice_pronunciation_fixes", True):
        text = _say_right(text)
    return re.sub(r"\s{2,}", " ", text).strip(" ,")


_NUMBER_WORDS = "zero one two three four five six seven eight nine ten".split()


def _say_right(text):
    """BUG FIX (log #3): DeepSeek's voice said "it" as "I.T." ("noted IT", "how bad is IT?") and
    sometimes read "1 to 10" in Chinese. Tested on the real voice with Whisper listening back: a
    capital "It" and number words were read right 40 times out of 40. (Captions keep the normal text.)"""
    text = re.sub(r"\bit\b", "It", text)
    return re.sub(r"(?<![\d.,])(10|\d) to (10|\d)(?![\d]|[.,]\d)",
                  lambda m: f"{_NUMBER_WORDS[int(m.group(1))]} to {_NUMBER_WORDS[int(m.group(2))]}", text)


# Replies up to this many characters are voiced in ONE piece: no gaps or pauses between parts.
# (Sarah's replies are a few sentences, so in practice every reply is one smooth piece.)
ONE_PIECE = 3000


def sentences(text):
    """Split into spoken chunks, as FEW as possible: every join can be heard as a small pause.

    A normal reply is one chunk. A long one becomes two: the first sentence (so she starts
    talking quickly) and everything else (prepared while the first is playing).
    """
    text = text.strip()
    if not text:
        return []
    if len(text) <= int(getattr(get_settings().call, "natural_voice_one_piece_chars", ONE_PIECE)):
        return [text]
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    first = parts[0]
    for part in parts[1:]:
        if len(first) >= 60:
            break
        first += " " + part
    rest = text[len(first):].strip()
    return [first, rest] if rest else [first]


# ---- 2. voice it ---------------------------------------------------------------------------

def _voice(lang):
    settings = get_settings().call
    return settings.natural_voice_fr if lang == "fr" else settings.natural_voice_en


def synthesize(text, lang):
    """Return the path of an MP3 of `text` (from the cache when possible)."""
    import edge_tts
    settings = get_settings().call
    voice, rate, pitch = _voice(lang), settings.natural_voice_rate, settings.natural_voice_pitch
    folder = data_folder() / "voice_cache"
    folder.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{voice}|{rate}|{pitch}|{text}".encode()).hexdigest()[:24]
    path = folder / f"{key}.mp3"
    if path.exists() and path.stat().st_size > 0:
        return path
    # a unique temporary name, so two attempts at the same text never write into one file
    partial = path.with_name(f"{key}.{threading.get_ident()}.{time.monotonic_ns()}.part")
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or None

    async def run():
        await edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, proxy=proxy).save(str(partial))
    try:
        asyncio.run(asyncio.wait_for(run(), timeout=getattr(settings, "natural_voice_timeout_seconds", 12)))
        if not partial.exists() or partial.stat().st_size == 0:
            raise RuntimeError("The natural voice returned no audio.")
        partial.replace(path)
    finally:
        if partial.exists():
            partial.unlink()
    return path


HEDGE_AFTER = 1.2    # seconds: if the voice service hasn't answered by then, ask it a second time


def synthesize_fast(text, lang):
    """synthesize(), but quick even when the voice service stalls (BUG FIX: some requests hang 4-5 s).

    Measured: a normal reply is voiced in about 0.7 s, but now and then a request stalls for
    several seconds. If the first try isn't done after HEDGE_AFTER seconds, a second try starts in
    parallel and whichever finishes first is used.
    """
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    started = time.monotonic()
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        tries = [pool.submit(synthesize, text, lang)]
        done, _ = wait(tries, timeout=getattr(get_settings().call, "natural_voice_retry_after_seconds", HEDGE_AFTER))
        if not done:
            tries.append(pool.submit(synthesize, text, lang))
        errors = []
        pending = set(tries)
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                if future.exception() is None:
                    _log("voice ready", seconds=round(time.monotonic() - started, 2), tries=len(tries),
                         chars=len(text))
                    return future.result()
                errors.append(future.exception())
        raise errors[-1]
    finally:
        pool.shutdown(wait=False)


def _log(message, **details):
    try:
        from .. import debug_log
        debug_log.log("voice", message, **details)
    except Exception:
        pass


def chunks_for(text, lang="en", split_first=False):
    """The pieces Sarah's reply is voiced in: one per PARAGRAPH (never mid-sentence).

    A reply is normally one paragraph = one smooth piece. Lines the app adds after the AI's reply
    ("I've shared this with your pharmacist...") are their own paragraph, so the AI's part can be
    voiced in advance (prewarm) while the safety checks finish, and still match exactly.
    split_first: each paragraph's first sentence(s) become their own piece (see first_and_rest).
    """
    return [chunk for chunk, _new_paragraph in pieces_for(text, lang, split_first)]


def pieces_for(text, lang="en", split_first=False):
    """chunks_for, plus whether each piece starts a new paragraph (a longer breath before it)."""
    pieces = []
    for paragraph in re.split(r"\n\s*\n", text or ""):
        spoken = speech_text(paragraph, lang)
        if not spoken:
            continue
        if pieces and len(pieces[-1][0]) < 25:          # a tiny paragraph joins the next one
            pieces[-1] = (f"{pieces[-1][0]} {spoken}", pieces[-1][1])
        else:
            parts = first_and_rest(spoken) if split_first else sentences(spoken)
            pieces.extend((part, n == 0) for n, part in enumerate(parts))
    return pieces


def first_and_rest(spoken):
    """SPEED: [first sentence(s), the rest], so the voice can start on the first piece while the AI
    is still writing the rest. The first piece ends at the first sentence end at or after
    voice_first_piece_chars letters; a short rest (or no sentence end yet) stays in one piece.

    It never depends on text AFTER the cut, so the first piece found in a half-written reply is
    exactly the first piece of the finished one (what lets it be voiced early)."""
    call = get_settings().call
    least = int(getattr(call, "voice_first_piece_chars", 30))
    least_rest = int(getattr(call, "voice_rest_piece_chars", 20))
    for end in re.finditer(r"[.!?](?=\s)", spoken):
        if end.end() >= least:
            first, rest = spoken[:end.end()].strip(), spoken[end.end():].strip()
            return [first, rest] if len(rest) >= least_rest else [spoken.strip()]
    return [spoken.strip()]


def settled_chunks(text, lang="en", split_first=True):
    """The pieces of a reply that is still being written that can't change any more: all but the
    last (the last may still grow, or be joined with what comes next)."""
    return chunks_for(text, lang, split_first)[:-1]


def prewarm(text, lang="en"):
    """Start voicing `text` in the background now, so speaking it later starts instantly."""
    def work():
        for chunk in chunks_for(text, lang)[:1]:     # the first piece decides how soon she starts
            try:
                synthesize_fast(chunk, lang)
            except Exception as error:
                _log("prewarm failed (will voice it when speaking)", error=f"{type(error).__name__}")
    threading.Thread(target=work, daemon=True).start()


# ---- 3. play it (stoppable) ----------------------------------------------------------------

_counter = [0]


def finished_playing(mode, position_ms, length_ms, elapsed_s):
    """Has the clip really finished? (BUG FIX for "she stops after a sentence".)

    Windows' player can say "stopped" for a moment while a clip is still loading. The old code
    believed it after 0.05 s and skipped the clip. Now a clip only counts as finished when its
    position reached the end, or it has been silent well past its length.
    """
    if mode == "playing":
        return False
    if length_ms and position_ms >= length_ms - 150:
        return True
    return elapsed_s * 1000 > (length_ms or 0) + 2000      # stuck: give up 2 s after it should have ended


def _play_windows(path, should_stop, on_playing=None, on_position=None):
    import ctypes
    winmm = ctypes.windll.winmm
    buffer = ctypes.create_unicode_buffer(64)
    _counter[0] += 1
    alias = f"pillway{_counter[0]}"

    def mci(command):
        error = winmm.mciSendStringW(command, buffer, 64, 0)
        if error:
            raise RuntimeError(f"Windows audio error {error}")
        return buffer.value

    def number(command):
        try:
            return int(mci(command) or 0)
        except (RuntimeError, ValueError):
            return 0
    mci(f'open "{path}" type mpegvideo alias {alias}')
    try:
        mci(f"set {alias} time format milliseconds")
        length = number(f"status {alias} length")
        mci(f"play {alias}")
        started = time.monotonic()
        if on_playing:
            on_playing(True)              # sound is starting now: her mouth may move
        time.sleep(0.05)
        while not should_stop():
            mode = mci(f"status {alias} mode")
            position = number(f"status {alias} position")
            if on_position and length:
                # Windows tells us where it is; never ahead of the clock (BUG FIX: a wrong length or
                # position from Windows made the whole caption pop up at once)
                elapsed = (time.monotonic() - started) * 1000
                on_position(min(1.0, position / length, elapsed / length))
            if finished_playing(mode, position, length, time.monotonic() - started):
                break
            if mode != "playing" and time.monotonic() - started < 1.0:
                try:
                    mci(f"play {alias}")  # it hadn't really started yet: nudge it
                except RuntimeError:
                    pass
            time.sleep(0.04)
    finally:
        if on_playing:
            on_playing(False)
        try:
            mci(f"close {alias}")
        except RuntimeError:
            pass


MP3_BYTES_PER_SECOND = 6000   # the natural voice's mp3s are 48 kbit/s: file size -> length in seconds


def _play_process(path, should_stop, on_playing=None, on_position=None):
    if sys.platform == "darwin" and shutil.which("afplay"):
        args = ["afplay", str(path)]
    elif shutil.which("ffplay"):
        args = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)]
    elif shutil.which("mpg123"):
        args = ["mpg123", "-q", str(path)]
    else:
        raise RuntimeError("No audio player found for the natural voice.")
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    if on_playing:
        on_playing(True)
    started = time.monotonic()
    try:
        length = max(0.3, path.stat().st_size / MP3_BYTES_PER_SECOND)
    except OSError:
        length = 0
    try:
        while process.poll() is None:
            if should_stop():
                process.kill()
                break
            if on_position and length:   # no player tells us its position here: use the clock
                on_position(min(1.0, (time.monotonic() - started) / length))
            time.sleep(0.04)
    finally:
        if on_playing:
            on_playing(False)


def play(path, should_stop, on_playing=None, on_position=None):
    """Play one clip. on_position(0..1) reports how far through the clip the sound is."""
    (_play_windows if sys.platform == "win32" else _play_process)(Path(path), should_stop, on_playing,
                                                                   on_position)


class Unfinished(RuntimeError):
    """The first part was spoken but a later part couldn't be voiced: `remaining` is what's left."""

    def __init__(self, remaining, reason):
        super().__init__(reason)
        self.remaining = remaining


def _synthesize_with_retry(chunk, lang):
    try:
        return synthesize_fast(chunk, lang)
    except Exception:
        time.sleep(0.3)
        return synthesize_fast(chunk, lang)      # one more go: the voice service sometimes hiccups


def speak(text, lang, should_stop, on_playing=None, on_progress=None):
    """Voice and play `text`, sentence by sentence. Raises if the natural voice can't be used.

    If a LATER part can't be voiced, raises Unfinished(remaining text) so tts.py can read the
    rest with the computer's own voice (BUG FIX: it used to stop quietly after the first sentence).
    """
    chunks = chunks_for(text, lang)
    if not chunks:
        return
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=max(1, min(4, len(chunks) - 1)))
    later = [pool.submit(_synthesize_with_retry, chunk, lang) for chunk in chunks[1:]]   # all at once
    pool.shutdown(wait=False)
    first = synthesize_fast(chunks[0], lang)       # fail fast (no internet -> fallback voice)
    ready = queue.Queue()
    ready.put(first)

    def collect_rest():
        for index, future in enumerate(later, start=1):
            if should_stop():
                break
            try:
                ready.put(future.result())
            except Exception as error:  # hand over what's left so it is still read out
                ready.put(Unfinished(" ".join(chunks[index:]), f"{type(error).__name__}: {error}"))
                return
        ready.put(None)
    if later:
        threading.Thread(target=collect_rest, daemon=True).start()
    else:
        ready.put(None)
    played = False
    letters = [max(1, len(chunk)) for chunk in chunks]
    clip = [0]

    def position(fraction):
        if on_progress:
            index = clip[0]
            done = sum(letters[:index]) + letters[min(index, len(letters) - 1)] * fraction
            try:
                on_progress(min(1.0, done / sum(letters)), time.monotonic())
            except Exception:
                pass
    while not should_stop():
        item = ready.get()
        if item is None:
            return
        if isinstance(item, Unfinished):
            print(f"[natural voice] couldn't voice the rest ({item}); reading it with the computer's voice")
            raise item
        if played:   # a short breath between paragraphs (same as the DeepSeek voice; French uses this one)
            from .deepseek_voice import _piece_pause
            end = time.monotonic() + _piece_pause()
            while time.monotonic() < end and not should_stop():
                time.sleep(0.03)
        play(item, should_stop, on_playing, position)
        played = True
        clip[0] += 1
