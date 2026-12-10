"""`python Pillway.py --check-voice`: tests read-aloud and the microphone, and says what's wrong.

Plain-language output for the team. Run it on the laptop you'll present from.
Steps: 1) read-aloud speaks a sentence, 2) list microphones, 3) listen 4 s and show the
loudness, 4) check the offline speech model, 5) check Windows' built-in recognizer.
"""

import queue
import sys
import time


def _ok(message):
    print(f"  OK    {message}")


def _bad(message, fix=""):
    print(f"  PROBLEM  {message}")
    if fix:
        print(f"           Fix: {fix}")


def voice_engine_line():
    """Which voice Sarah really speaks with ([call] voice_engine)."""
    from config import get_settings
    choice = get_settings().call.voice_engine
    return {"deepseek": "Sarah's voice: the DeepSeek voice (needs internet and the DeepSeek key; "
                        "falls back to the Microsoft voice)",
            "microsoft": "Sarah's voice: the Microsoft neural voice (needs internet; falls back to the "
                         "computer's voice)"}.get(choice, "Sarah's voice: the computer's own built-in voice")


def hearing_engine():
    """(ok, line): what will write down the patient's words, as [call] speech_to_text_engine says."""
    from config import get_settings
    from . import cloudflare_speech, whisper_input
    settings = get_settings()
    if settings.call.speech_to_text_engine == "cloudflare":
        missing = cloudflare_speech.missing(settings)
        if missing:
            return False, f"Understanding you: Cloudflare is chosen but {missing}"
        return True, (f"Understanding you: Cloudflare '{settings.call.cloudflare_model}' (online, free "
                      "allowance; this computer's Whisper takes over if it fails)")
    if whisper_input.available():
        return True, f"Understanding you: Whisper '{settings.call.whisper_model}' model on this computer"
    return False, "Understanding you: the small Vosk model (makes more mistakes)"


def check_voice():
    from config import get_settings
    from ..storage.paths import data_folder
    from . import speech_input, tts, windows_speech

    settings = get_settings().call
    print(f"\nPillway voice check  (computer: {sys.platform}, speech engine: {settings.speech_to_text_engine})\n")

    print("1. Read aloud")
    command = tts.system_command("Hello, this is the Pillway read aloud test.", "en")
    result = {}
    print(f"  ...   {voice_engine_line()}")
    if not command:
        print("  ...   no built-in voice command found (the backup voice uses pyttsx3)")
    tts.speak("Hello, this is the Pillway read aloud test.", "en",
              on_error=lambda message: result.setdefault("error", message),
              on_done=lambda: result.setdefault("done", True))
    deadline = time.monotonic() + 25
    while "done" not in result and time.monotonic() < deadline:
        time.sleep(0.1)
    if "error" in result:
        _bad(result["error"], "On Windows, make sure Windows PowerShell isn't blocked by your school/work admin.")
    elif "done" in result:
        _ok("finished speaking. Did you HEAR it? If not, check the volume and the output device.")
    else:
        _bad("speech didn't finish within 25 seconds")

    print("\n2. Microphones")
    try:
        devices = speech_input.input_devices()
        if devices:
            for index, name in devices:
                _ok(f"[{index}] {name}")
        else:
            _bad("no microphone found", "plug one in or check Settings > Sound > Input")
        device = speech_input.resolve_input_device(settings.microphone_device)
        _ok(f"the app will use microphone [{device}]")
    except Exception as error:
        device = None
        _bad(str(error), "python -m pip install -r requirements.txt (inside your venv)")

    print("\n3. Listening for 4 seconds: say something now...")
    if device is not None:
        events = queue.Queue()
        listener = speech_input.LocalSpeechInput(data_folder() / "models", events, device=device, transcribe=False)
        listener.start()
        time.sleep(4)
        listener.stop()
        listener.thread.join(timeout=3)
        levels, errors = [], []
        while not events.empty():
            kind, value = events.get()
            if kind == "level":
                levels.append(value)
            elif kind == "error":
                errors.append(value)
        if errors:
            _bad(errors[0])
        elif not levels:
            _bad("no sound arrived from the microphone")
        elif max(levels) == 0:
            _bad("the microphone sent pure silence", speech_input.MIC_BLOCKED_HINT)
        elif max(levels) < 0.03:
            _bad(f"very quiet (peak {max(levels):.2f})", "speak closer, or raise the input volume in Sound settings")
        else:
            _ok(f"heard you (peak loudness {max(levels):.2f})")

    print("\n4. Offline speech model (Vosk)")
    try:
        import vosk  # noqa: F401
        model = data_folder() / "models" / speech_input.vosk_model_name()
        if model.exists():
            _ok(f"installed at {model}")
        else:
            print("  ...   not downloaded yet: it downloads (~40 MB) the first time you use the mic.")
            print("        Do that tonight on home Wi-Fi so it works at the venue without internet.")
    except Exception as error:
        _bad(f"Vosk isn't installed ({error})", "python -m pip install -r requirements.txt")

    print("\n5. Which engines Sarah will actually use")
    from . import natural_voice
    if settings.voice_engine == "computer" or natural_voice.available():
        _ok(voice_engine_line())
    else:
        _bad("Sarah's voice: the computer's built-in voice (sounds robotic)",
             "python -m pip install edge-tts   (and check natural_voice = true in settings.toml)")
    ok, line = hearing_engine()
    if ok:
        _ok(line)
    else:
        _bad(line, "add the Cloudflare lines to API_KEY.txt" if "Cloudflare" in line
             else "python -m pip install faster-whisper")
    from config import get_settings as _gs
    ai = _gs().ai
    if ai.demo_mode or not _gs().api_key:
        _bad("Sarah's brain: DEMO MODE (scripted replies, no real conversation)",
             "add your API key to API_KEY.txt and set demo_mode = false")
    else:
        _ok(f"Sarah's brain: live AI, '{ai.conversation_style}' conversation")

    print("\n6. Windows built-in speech recognition (backup)")
    if windows_speech.available():
        _ok("available as a backup if the offline model can't be used")
    else:
        print("  ...   not on Windows, skipped")
    print("\n7. Cloudflare speech to text (speech_to_text_engine = \"cloudflare\")")
    check_cloudflare(_gs())
    print("\nDone. Send a screenshot of this to your developer if anything says PROBLEM.\n")


def check_cloudflare(settings, post=None):
    """Sends 1 second of silence to Cloudflare to prove the token and account work. Never prints them."""
    from . import cloudflare_speech
    if settings.call.speech_to_text_engine != "cloudflare":
        print("  ...   not chosen, skipped")
        return False
    why = cloudflare_speech.missing(settings)
    if why:
        _bad(f"not set up: {why}", "add CLOUDFLARE_API_TOKEN=... and CLOUDFLARE_ACCOUNT_ID=... lines to API_KEY.txt")
        return False
    import numpy as np
    try:
        cloudflare_speech.CloudflareModel(settings, post=post).transcribe(np.zeros(16000, dtype=np.float32))
    except Exception as error:
        _bad(str(error), "check the token has the 'Workers AI' permission, and the account ID is right")
        return False
    _ok(f"Cloudflare answered: Sarah will hear you with '{settings.call.cloudflare_model}'")
    return True
