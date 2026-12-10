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
import io
import json
import urllib.error
import urllib.request
import wave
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


def _reason(reply):
    errors = (reply or {}).get("errors") or []
    return "; ".join(str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in errors) or "no reason given"


class CloudflareModel:
    """Looks like a faster-whisper model to whisper_input; the work is done by Cloudflare.

    post(url, headers, body, timeout) -> dict is the web request (tests pass a stand-in).
    fallback(lang) -> a local Whisper model, used for a sentence when Cloudflare can't do it (no internet,
    the free daily allowance used up...), so the call never goes deaf."""

    def __init__(self, settings=None, post=None, fallback=None):
        self.settings = settings or get_settings()
        self.post = post or _post
        self.fallback = fallback

    def transcribe(self, audio, language="en", beam_size=5, vad_filter=False, condition_on_previous_text=False,
                   initial_prompt=None, no_speech_threshold=0.6, **local_only):
        call = self.settings.call
        body = {"audio": base64.b64encode(wav_bytes(audio)).decode("ascii"), "task": "transcribe",
                "language": language, "beam_size": int(beam_size), "vad_filter": bool(vad_filter),
                "condition_on_previous_text": bool(condition_on_previous_text),
                "no_speech_threshold": float(no_speech_threshold)}
        if initial_prompt:
            body["initial_prompt"] = initial_prompt
        url = URL.format(account=self.settings.cloudflare_account_id, model=call.cloudflare_model)
        headers = {"Authorization": f"Bearer {self.settings.cloudflare_api_token}",
                   "Content-Type": "application/json"}
        try:
            reply = self.post(url, headers, json.dumps(body).encode("utf-8"), call.cloudflare_timeout_seconds)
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
