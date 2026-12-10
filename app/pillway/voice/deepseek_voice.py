"""Sarah's voice from DeepSeek's Text to Speech, STREAMED: she starts talking as soon as the first
audio arrives instead of waiting for the whole reply to be voiced.

Called by: voice/tts.py (first choice when `voice_engine = "deepseek"` and the language is English)
and the call screen (prepare(): start voicing a reply early, while the safety checks finish).

Why (measured on 2026-11-22): the free Microsoft voice we used took anywhere from 0.7 s to 12 s
to voice a reply, and Sarah could only start once ALL of it was ready. DeepSeek's paid voice sends
the first audio after about 1-1.7 s and keeps streaming faster than she speaks, so she can start
right away and never stalls.

How (from api-docs.deepseek.com, "Text to Speech"):
  * POST https://api.deepseek.com/v1/tools/tts with {"text", "voice_id", "format": "pcm"} and the same
    "Authorization: Bearer <key>" as the chat API. The audio is streamed in the response body:
    raw 16-bit mono PCM at 24 kHz.
  * Voices: "stella" (female, default) or "tide" (male). Languages include English, but NOT French,
    so French replies keep using the Microsoft voice.
  * If the response ends early, it failed. Price: $0.45 per 10,000 characters (about 200 replies).
Playback uses `sounddevice`, already installed for the microphone: nothing new to install.
"""

import array
import collections
import json
import re
import threading
import time
import urllib.request

from config import get_settings

TTS_URL = "https://api.deepseek.com/v1/tools/tts"
SAMPLE_RATE = 24000
BYTES_PER_SECOND = SAMPLE_RATE * 2
START_BUFFER = int(BYTES_PER_SECOND * 0.25)    # start playing once 0.25 s of audio has arrived
PIECE_PAUSE = 0.45                # seconds of quiet between paragraphs (a natural breath)
LANGUAGES = ("en",)                            # DeepSeek's voices don't speak French


def with_breaths(text):
    """The text as it's SENT to the voice: a blank line after each sentence. BUG FIX (she ran sentences
    together, "would you say? And just so I know", measured gaps as short as 0.05 s): DeepSeek's voice
    takes a real breath at a blank line (measured 0.44 to 0.47 s, every time). Commas are left alone:
    blank lines after commas made her skip comma pauses altogether. [call] voice_sentence_breaths."""
    if not getattr(get_settings().call, "voice_sentence_breaths", True):
        return text
    return re.sub(r"([.!?])\s+(?=\S)", "\\1\n\n", text)


def _log(message, **details):
    try:
        from .. import debug_log
        debug_log.log("voice", message, **details)
    except Exception:
        pass


def available(lang="en"):
    settings = get_settings()
    if settings.call.voice_engine != "deepseek" or lang not in LANGUAGES:
        return False
    if settings.ai.demo_mode or not settings.api_key or settings.api_key.startswith("AIza"):
        return False
    is_deepseek = settings.ai.provider == "deepseek" or "deepseek.com" in (settings.ai.base_url or "")
    if not is_deepseek:          # the key belongs to another AI service: DeepSeek's voice can't use it
        return False
    try:
        import sounddevice  # noqa: F401
    except (ImportError, OSError):
        return False
    return True


class VoiceStream:
    """Fetches one piece of speech in the background; the player reads while it is still arriving."""

    def __init__(self, text):
        self.text = text
        self.audio = bytearray()
        self.done = threading.Event()
        self.changed = threading.Condition()
        self.error = None
        self.started = time.monotonic()
        self.first_audio_after = None
        threading.Thread(target=self._fetch, daemon=True).start()

    def _fetch(self):
        from ..ai.deepseek import _ssl_context
        settings = get_settings()
        body = json.dumps({"text": with_breaths(self.text), "voice_id": settings.call.deepseek_voice or "stella",
                           "format": "pcm", "filter_markdown": True}).encode("utf-8")
        url = getattr(settings.call, "deepseek_voice_url", "") or TTS_URL
        request = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {settings.api_key}"})
        timeout = getattr(settings.call, "deepseek_voice_timeout_seconds", 15)
        try:
            from .. import net
            if net.enabled(url):            # a kept-open connection: no new handshake (~0.3 s) each time
                conn, response = net.open_post(url, body, dict(request.header_items()), timeout)
                try:
                    self._read(response)
                except BaseException:
                    conn.close()
                    raise
                net.release(conn, response)
            else:
                with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
                    self._read(response)
        except Exception as error:   # wrong key, no balance, busy, network...
            self.error = error
        finally:
            with self.changed:
                self.done.set()
                self.changed.notify_all()

    def _read(self, response):
        while True:
            piece = response.read1(9600) if hasattr(response, "read1") else response.read(9600)
            if not piece:
                break
            with self.changed:
                if self.first_audio_after is None:
                    self.first_audio_after = time.monotonic() - self.started
                self.audio.extend(piece)
                self.changed.notify_all()

    def wait_for(self, size, timeout):
        """Wait until `size` bytes have arrived (or the stream ended). True if there is enough."""
        end = time.monotonic() + timeout
        with self.changed:
            while len(self.audio) < size and not self.done.is_set():
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self.changed.wait(min(left, 0.05))
        return len(self.audio) >= size or self.done.is_set()


_streams = collections.OrderedDict()   # text -> VoiceStream (the last few, so early voicing is reused)
_lock = threading.Lock()


def _output_delay(out):
    """How long the sound card holds audio before it is heard (its buffer)."""
    try:
        return max(0.0, min(0.5, float(out.latency)))
    except Exception:
        return 0.1


def _report(on_progress, fraction, at):
    try:
        on_progress(fraction, at)
    except Exception:
        pass


def _piece_pause():
    try:
        return float(getattr(get_settings().call, "pause_between_topics_seconds", PIECE_PAUSE))
    except Exception:
        return PIECE_PAUSE


def prepare(text):
    """Start voicing `text` now (or return the stream already started for the same text)."""
    first = None
    for chunk in voice_pieces(text):
        stream = _get(chunk)
        first = first or stream
    return first


def voice_pieces(text):
    """The requests her reply is voiced in. BUG FIX (her accent changed mid-reply): every request is
    voiced afresh and can sound a little different (the same sentence voiced 5 times varied 8% in
    pitch), so the whole reply is ONE request ([call] deepseek_voice_one_piece). If its start was
    already voiced early (the AI's part, before the app added a line), that is reused, and only the
    rest is a second request."""
    from .natural_voice import chunks_for
    pieces = chunks_for(text, "en")
    if len(pieces) < 2 or not getattr(get_settings().call, "deepseek_voice_one_piece", True):
        return pieces
    whole = " ".join(pieces)
    with _lock:
        early = [key for key in _streams if len(key) < len(whole) and whole.startswith(key + " ")
                 and _streams[key].error is None]
    if early:
        start = max(early, key=len)
        return [start, whole[len(start) + 1:]]
    return [whole]


def _get(chunk):
    with _lock:
        stream = _streams.get(chunk)
        if stream is None or stream.error is not None:
            stream = _streams[chunk] = VoiceStream(chunk)
        _streams.move_to_end(chunk)
        while len(_streams) > 16:
            _streams.popitem(last=False)
        return stream


QUIET = 600          # a sample below this (out of 32768) is silence, not her voice


def _quiet_edges(edges, index, audio, done):
    """(silent bytes before her first word, silent bytes after her last word) of one piece, found
    once and remembered in `edges`. Before her voice has started, all of it so far is the lead."""
    lead, trail = edges.get(index, (None, None))
    if lead is None:
        samples = array.array("h", bytes(audio[:len(audio) // 2 * 2]))
        first = next((i for i, sample in enumerate(samples) if abs(sample) > QUIET), None)
        if first is None:
            return len(audio), 0
        lead = first * 2
    if trail is None and done:
        samples = array.array("h", bytes(audio[:len(audio) // 2 * 2]))
        last = next((i for i in range(len(samples) - 1, -1, -1) if abs(samples[i]) > QUIET), len(samples) - 1)
        trail = (len(samples) - 1 - last) * 2
    edges[index] = (lead, trail)
    return lead, trail or 0


def find_pause_spot(audio, guess):
    """BUG FIX (no breath between paragraphs): her whole reply is one recording, and at a paragraph
    break she only leaves her normal ~0.2 s sentence gap. This finds that gap so a pause can be added
    there: the quiet stretch (at least [call] paragraph_gap_min_seconds, so a comma's 0.05 s is
    skipped) whose middle is nearest `guess` (a byte position), within paragraph_gap_search_seconds.
    Returns the byte position of its middle, or None (then no pause: never cut into a word)."""
    call = get_settings().call
    search = int(SAMPLE_RATE * float(getattr(call, "paragraph_gap_search_seconds", 1.0)))
    shortest = int(SAMPLE_RATE * float(getattr(call, "paragraph_gap_min_seconds", 0.1)))
    samples = array.array("h", bytes(audio[:len(audio) // 2 * 2]))
    centre, step = guess // 2, SAMPLE_RATE // 100                  # looked at 10 ms at a time
    low = max(0, centre - search - shortest)
    high = min(len(samples), centre + search + shortest)
    best, run_start = None, None
    for i in range(low, high + step, step):
        block = samples[i:i + step]
        quiet = len(block) == step and max(block) < QUIET and min(block) > -QUIET
        if quiet and run_start is None:
            run_start = i
        elif not quiet and run_start is not None:
            middle = run_start + (i - run_start) // 2
            if i - run_start >= shortest and abs(middle - centre) <= search and \
                    (best is None or abs(middle - centre) < abs(best - centre)):
                best = middle
            run_start = None
    return None if best is None else best * 2


def _breaks_in(text, chunks):
    """For each voiced piece: where a new paragraph starts inside it (0..1 of its letters)."""
    from .natural_voice import chunks_for, paragraph_starts
    if " ".join(chunks) != " ".join(chunks_for(text, "en")):
        return [[] for _ in chunks]
    starts, result, at = paragraph_starts(text, "en"), [], 0
    for chunk in chunks:                     # a break exactly between two pieces already gets a pause
        result.append([(s - at) / max(1, len(chunk)) for s in starts if at < s < at + len(chunk)])
        at += len(chunk) + 1
    return result


END_PADDING = 0.3    # seconds of silence after her last word (see speak())
BYTES_PER_CHAR = BYTES_PER_SECOND / 14.5   # about how much audio one written letter becomes (a guess
                                           # used only while a piece is still arriving)


def speak(text, should_stop, on_playing=None, on_progress=None):
    """Play `text` as it streams in. Raises (so tts.py tries the next voice) if no audio came at all.

    on_progress(fraction, at): how far through `text` (0..1, by letters) the voice will be at the
    moment `at` (time.monotonic()). Lets the captions show each word exactly as it is heard."""
    import sounddevice
    chunks = voice_pieces(text)
    if not chunks:
        return
    streams = [_get(chunk) for chunk in chunks]          # all pieces start fetching at once
    first = streams[0]
    call = get_settings().call
    start_buffer = int(BYTES_PER_SECOND * getattr(call, "deepseek_voice_start_buffer_seconds", 0.25)) // 2 * 2
    wait = getattr(call, "deepseek_voice_first_audio_seconds", 8)
    if not first.wait_for(start_buffer, timeout=wait) or (first.error and not first.audio):
        raise RuntimeError(f"DeepSeek voice unavailable: {first.error or f'no audio in {wait} s'}")
    # BUG FIX (audit B6): a line voiced ahead of time ("One moment, let me think.") was logged as
    # "after_request=99 s" (timed from when it was made). Ready-made audio is logged as ready.
    since = time.monotonic() - first.started
    if since > wait + 1:
        _log("DeepSeek voice starts", audio="made earlier, ready", made_ago=f"{since:.0f}s")
    else:
        _log("DeepSeek voice starts", after_request=f"{since:.2f}s", first_audio=f"{first.first_audio_after or 0:.2f}s")
    played_any = False
    unfinished = None
    letters = [max(1, len(chunk)) for chunk in chunks]
    edges = {}                                           # piece index -> its quiet start / end (bytes)
    caption_lag = float(getattr(call, "caption_delay_seconds", 0.0))
    with sounddevice.RawOutputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16") as out:
        delay = _output_delay(out)      # sound written now is HEARD this much later
        # BUG FIX: when the sound card swallowed a big piece of audio at once, every word looked
        # "already heard" and the captions popped up whole. Now we keep our own clock of the audio
        # handed over (it can't run faster than the audio itself), so each word is timed exactly.
        clock = [0.0]

        def heard_at(seconds):
            start = max(clock[0], time.monotonic())
            clock[0] = start + seconds
            return start + delay
        def breathe():
            # a short breath, so a new paragraph doesn't crash straight into the last one
            silence = int(SAMPLE_RATE * _piece_pause())
            heard_at(silence / SAMPLE_RATE)
            while silence > 0 and not should_stop():    # in small steps, so a stop is instant
                step = min(silence, SAMPLE_RATE // 20)
                out.write(b"\x00\x00" * step)
                silence -= step

        breaks = _breaks_in(text, chunks) if _piece_pause() > 0 else [[] for _ in chunks]
        search = int(BYTES_PER_SECOND * float(getattr(call, "paragraph_gap_search_seconds", 1.0)))
        for index, stream in enumerate(streams):          # one output stream
            position = 0
            pending, cut = list(breaks[index]), None    # paragraph breaks inside this piece
            if index and played_any and not should_stop():
                breathe()                                # between pieces (paragraphs or sentences)
            while not should_stop():
                wait_until = None
                with stream.changed:
                    available_bytes = len(stream.audio) - position
                    finished = stream.done.is_set()
                    if pending and cut is None:
                        # where the next paragraph break is, by its share of the letters. Only once the
                        # whole recording is here: guessing its length from the letters was measured
                        # 1.5 s off, which put the pause after the wrong comma.
                        if finished:
                            lead, trail = _quiet_edges(edges, index, stream.audio, True)
                            whole = len(stream.audio)
                            guess = int(lead + pending[0] * (whole - lead - trail)) // 2 * 2
                            spot = find_pause_spot(stream.audio, guess)
                            pending.pop(0)
                            cut = spot if spot is not None and spot > position else None
                        elif position > letters[index] * BYTES_PER_CHAR * pending[0] - search:
                            pending.pop(0)         # she's nearly there and it's still arriving: no
                            wait_until = True      # guessing, so no pause this time (rare)
                if wait_until:
                    _log("Paragraph pause skipped: the recording was still arriving")
                if cut is not None and position >= cut:
                    breathe()                            # her paragraph break, inside one recording
                    cut = None
                    continue
                if available_bytes > 0:
                    size = min(available_bytes, 4800) // 2 * 2  # 0.1 s at a time; whole samples only
                    if cut is not None:
                        size = min(size, cut - position)
                    if size == 0:
                        if finished:      # BUG FIX: a stray half-sample at the end looped forever
                            break
                        stream.wait_for(position + 2, 0.05)
                        continue
                    if not played_any and on_playing:
                        on_playing(True)
                    played_any = True
                    at = heard_at(size / BYTES_PER_SECOND)       # when this piece starts being heard
                    out.write(bytes(stream.audio[position:position + size]))
                    position += size
                    if on_progress:
                        with stream.changed:
                            done_fetching = stream.done.is_set()
                            whole = len(stream.audio) if done_fetching else \
                                max(len(stream.audio), letters[index] * BYTES_PER_CHAR)
                            lead, trail = _quiet_edges(edges, index, stream.audio, done_fetching)
                        # BUG FIX (captions ran ahead of her voice): only the VOICED part counts (her
                        # audio starts with ~0.2 s of silence), and the progress is timed at the END
                        # of this piece of sound, when all of it has been heard.
                        voiced = max(0.0, min(1.0, (position - lead) / max(1, whole - lead - trail)))
                        done_letters = sum(letters[:index]) + letters[index] * voiced
                        _report(on_progress, done_letters / sum(letters),
                                at + size / BYTES_PER_SECOND + caption_lag)
                elif finished:
                    break
                else:
                    stream.wait_for(position + 4800, 0.05)
            if should_stop():
                out.abort()
                break
            if stream.error:
                _log("DeepSeek voice stopped early", error=f"{type(stream.error).__name__}: {stream.error}")
                # never drop the rest: hand the pieces not yet spoken to the next voice
                rest = chunks[index if position == 0 else index + 1:]
                if rest:
                    from .natural_voice import Unfinished
                    unfinished = Unfinished(" ".join(rest), str(stream.error))
                break
        # BUG FIX ("she didn't say 'Take care'"): DeepSeek's audio ends right on the last word, and a
        # sound card (Windows especially) can drop what's still in its buffer when the player closes.
        # A moment of silence at the end means that if anything is dropped, it's the silence.
        pad = int(SAMPLE_RATE * float(getattr(call, "deepseek_voice_end_padding_seconds", END_PADDING)))
        if played_any and not unfinished and not should_stop():
            while pad > 0 and not should_stop():        # small steps, so a stop is still instant
                step = min(pad, SAMPLE_RATE // 20)
                out.write(b"\x00\x00" * step)
                pad -= step
    if on_playing:
        on_playing(False)
    if unfinished:
        raise unfinished
