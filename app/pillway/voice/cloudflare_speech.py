"""Speech to text on Cloudflare (Workers AI Whisper), for [call] speech_to_text_engine = "cloudflare".

Called by: voice/speech_input.py, which runs the app's normal listener (voice/whisper_input.py: its
own sentence finder, early guesses and noise filters) with a CloudflareModel instead of a model on
this PC. CloudflareModel answers the same transcribe(...) call as a local faster-whisper model, so
nothing else changes. Only "turn this audio into words" happens on Cloudflare's computers.

Why: on a slow PC, Whisper uses most of the CPU. Cloudflare's free plan covers ~3.5 hours of
speech a day (10,000 "neurons"; whisper-large-v3-turbo uses ~47 a minute).

Setup: two lines in API_KEY.txt (never in settings.toml, never in chat):
    CLOUDFLARE_API_TOKEN=...      (a token with "Workers AI" permission)
    CLOUDFLARE_ACCOUNT_ID=...
"""

import base64
import http.client
import io
import json
import queue
import urllib.error
import urllib.parse
import urllib.request
import wave
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from types import SimpleNamespace

from config import get_settings

from .. import debug_log

URL = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
RATE = 16000


class CloudflareError(RuntimeError):
    """Cloudflare couldn't write down the words (no internet, wrong token, out of free allowance...)."""


def missing(settings=None):
    """"" when Cloudflare speech is set up, otherwise what is missing (plain words, no secrets)."""
    settings = settings or get_settings()
    lacking = [name for name, value in (("CLOUDFLARE_API_TOKEN", getattr(settings, "cloudflare_api_token", "")),
                                        ("CLOUDFLARE_ACCOUNT_ID", getattr(settings, "cloudflare_account_id", "")))
               if not value]
    return f"{' and '.join(lacking)} missing in API_KEY.txt" if lacking else ""


def wav_bytes(audio):
    """Whisper-style audio (16 kHz mono floats from -1 to 1) -> a small WAV file in memory."""
    import numpy as np
    samples = (np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0) * 32767).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(RATE)
        clip.writeframes(samples.tobytes())
    return out.getvalue()


def _post(url, headers, body, timeout):
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:   # Cloudflare explains a refusal in the body
        try:
            return json.loads(error.read().decode("utf-8"))
        except Exception:
            raise CloudflareError(f"Cloudflare answered HTTP {error.code}") from error


# ---- kept-open connections (speed) --------------------------------------------------------------
# BUG FIX (slow): every sentence opened a brand-new secure connection to Cloudflare, about 1.1 s of
# a 2.4 s request (measured on the owner's PC). Idle connections wait here and are reused; each
# request takes its own, so two at once never share one. [call] cloudflare_keep_connection.
HOST = "api.cloudflare.com"
_idle = queue.LifoQueue()


def drop_connections():
    """Close every idle kept-open connection (tests; a fresh start)."""
    while True:
        try:
            _idle.get_nowait().close()
        except queue.Empty:
            return


def _connection(host, timeout):
    while True:
        try:
            conn = _idle.get_nowait()
        except queue.Empty:
            return http.client.HTTPSConnection(host, timeout=timeout)
        if conn.host == host:
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
            return conn
        conn.close()


def warm_up(host=HOST, timeout=10.0):
    """Open a connection before the patient's first sentence, so that sentence doesn't pay for it."""
    try:
        conn = http.client.HTTPSConnection(host, timeout=timeout)
        conn.connect()
        _idle.put(conn)
    except Exception as error:     # offline now: the first sentence simply connects (or falls back)
        debug_log.log("speech", "Cloudflare warm-up failed", error=f"{type(error).__name__}: {error}")


def kept_post(url, headers, body, timeout):
    """Like _post, on a kept-open connection. A connection the server closed while idle is replaced
    once, silently (a slow timeout is NOT retried here: racing handles slowness)."""
    parts = urllib.parse.urlsplit(url)
    for attempt in (1, 2):
        conn = _connection(parts.netloc, timeout)
        reused = conn.sock is not None
        try:
            conn.request("POST", parts.path + (f"?{parts.query}" if parts.query else ""), body, headers)
            response = conn.getresponse()
            data = response.read()
        except TimeoutError:
            conn.close()
            raise
        except (http.client.HTTPException, OSError):
            conn.close()
            if attempt == 1 and reused:
                continue
            raise
        if response.will_close:
            conn.close()
        else:
            _idle.put(conn)
        try:
            return json.loads(data.decode("utf-8"))
        except ValueError as error:
            raise CloudflareError(f"Cloudflare answered HTTP {response.status}") from error


# ---- racing a slow request -------------------------------------------------------------------------
_racers = ThreadPoolExecutor(max_workers=8, thread_name_prefix="cloudflare")


def _good(future):
    if future.exception() is not None:
        return False
    reply = future.result()
    return isinstance(reply, dict) and reply.get("success") is not False


def raced(post, after, *args):
    """post(*args); if there's no answer after `after` seconds, the same request is sent again and the
    first good answer wins (Cloudflare's time swings from 0.9 to 3.6 s for the same sentence)."""
    if not after or after <= 0:
        return post(*args)
    first = _racers.submit(post, *args)
    done, _ = wait([first], timeout=after)
    if done:
        return first.result()
    debug_log.log("speech", "Cloudflare is slow: sent the sentence again, the first answer wins",
                  after=f"{after}s")
    waiting = [first, _racers.submit(post, *args)]
    last = None
    while waiting:
        done, _ = wait(waiting, return_when=FIRST_COMPLETED)
        for future in done:
            waiting.remove(future)
            if _good(future):
                return future.result()
            last = future
    return last.result()          # both failed: the last one's answer (or error) is reported


def _reason(reply):
    errors = (reply or {}).get("errors") or []
    return "; ".join(str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in errors) or "no reason given"


def key_terms(initial_prompt, most=20):
    """The rare names at the front of Whisper's prompt ("Metformin, Ramipril, insulin, mmol, A1C.
    Lisinopril." then Sarah's question): Deepgram is told to listen out for them."""
    import re
    terms = []
    for item in re.split(r"[,.]\s*", initial_prompt or ""):
        item = item.strip()
        if not item:
            continue
        if " " in item or not re.fullmatch(r"[\w-]+", item):
            break                                   # Sarah's question starts here
        terms.append(item)
    return terms[:most]


def _deepgram_request(model_name, audio, language, initial_prompt):
    """Deepgram Nova-3 on Cloudflare: the WAV itself, options in the address (measured: 0.3 s a
    sentence on the owner's PC). No "numerals": it turned "138 over 88" into "1 38 over 88"."""
    options = [("punctuate", "true"), ("smart_format", "true"), ("language", language or "en")]
    options += [("keyterm", term) for term in key_terms(initial_prompt)]
    return f"?{urllib.parse.urlencode(options)}", {"Content-Type": "audio/wav"}, wav_bytes(audio)


def _deepgram_answer(result):
    """Deepgram's answer -> segments that read like Whisper's (so the app's filters still work)."""
    import math
    try:
        best = result["results"]["channels"][0]["alternatives"][0]
    except (KeyError, IndexError, TypeError):
        return []
    text = (best.get("transcript") or "").strip()
    if not text:
        return []
    sure = math.log(max(1e-6, min(1.0, float(best.get("confidence", 1.0)))))
    return [SimpleNamespace(text=" " + text, avg_logprob=sure, no_speech_prob=0.0)]


class CloudflareModel:
    """Looks like a faster-whisper model to whisper_input; the work is done by Cloudflare.

    post(url, headers, body, timeout) -> dict is the web request (tests pass a stand-in).
    fallback(lang) -> a local Whisper model, used for a sentence when Cloudflare can't do it (no internet,
    the free daily allowance used up...), so the call never goes deaf."""

    def __init__(self, settings=None, post=None, fallback=None):
        self.settings = settings or get_settings()
        keep = getattr(self.settings.call, "cloudflare_keep_connection", True)
        self.post = post or (kept_post if keep else _post)
        self.fallback = fallback

    @property
    def parallel_requests(self):
        """How many sentences/guesses may be on their way to Cloudflare at once (it's the network
        that waits, not this PC's CPU)."""
        return max(1, int(getattr(self.settings.call, "cloudflare_parallel_requests", 3)))

    def transcribe(self, audio, language="en", beam_size=5, vad_filter=False, condition_on_previous_text=False,
                   initial_prompt=None, no_speech_threshold=0.6, **local_only):
        call = self.settings.call
        deepgram = "deepgram" in call.cloudflare_model
        body = {"audio": base64.b64encode(wav_bytes(audio)).decode("ascii"), "task": "transcribe",
                "language": language, "beam_size": int(beam_size), "vad_filter": bool(vad_filter),
                "condition_on_previous_text": bool(condition_on_previous_text),
                "no_speech_threshold": float(no_speech_threshold)}
        if initial_prompt:
            body["initial_prompt"] = initial_prompt
        url = URL.format(account=self.settings.cloudflare_account_id, model=call.cloudflare_model)
        headers = {"Authorization": f"Bearer {self.settings.cloudflare_api_token}",
                   "Content-Type": "application/json"}
        data = json.dumps(body).encode("utf-8")
        if deepgram:
            query, extra, data = _deepgram_request(call.cloudflare_model, audio, language, initial_prompt)
            url, headers = url + query, {**headers, **extra}
        try:
            reply = raced(self.post, float(getattr(call, "cloudflare_race_after_seconds", 1.2) or 0),
                          url, headers, data, call.cloudflare_timeout_seconds)
            if not isinstance(reply, dict) or reply.get("success") is False:
                raise CloudflareError(f"Cloudflare refused: {_reason(reply)}")
        except Exception as error:
            problem = error if isinstance(error, CloudflareError) else \
                CloudflareError(f"Cloudflare couldn't be reached ({type(error).__name__}: {error})")
            if self.fallback is not None:
                debug_log.log("speech", "Cloudflare didn't work: this PC's Whisper writes this sentence",
                              error=debug_log.snippet(problem))
                local = self.fallback("fr" if language == "fr" else "en")
                return local.transcribe(audio, language=language, beam_size=beam_size, vad_filter=vad_filter,
                                        condition_on_previous_text=condition_on_previous_text,
                                        initial_prompt=initial_prompt, no_speech_threshold=no_speech_threshold,
                                        **local_only)
            raise problem from error
        result = reply.get("result", reply) if "result" in reply else reply
        result = result or {}
        if deepgram:
            return _deepgram_answer(result), SimpleNamespace(language=language)
        segments = result.get("segments") or ([{"text": result["text"]}] if result.get("text") else [])
        found = [SimpleNamespace(text=s.get("text", ""), avg_logprob=float(s.get("avg_logprob", 0.0)),
                                 no_speech_prob=float(s.get("no_speech_prob", 0.0))) for s in segments]
        info = SimpleNamespace(language=(result.get("transcription_info") or {}).get("language", language))
        return found, info


def make_model(settings=None):
    """The model the call listener uses, with this PC's Whisper as the backup when allowed."""
    settings = settings or get_settings()
    fallback = None
    if settings.call.cloudflare_fallback_to_local:
        from . import whisper_input
        if whisper_input.available():
            from ..storage.paths import data_folder

            def fallback(lang):
                return whisper_input.load_model(data_folder() / "models", lang=lang)
    return CloudflareModel(settings, fallback=fallback)
