"""New: Cloudflare (Workers AI Whisper) as a speech-to-text choice: [call] speech_to_text_engine = "cloudflare".

The app keeps its own sentence finder, early guesses and noise filters; only "turn this audio into
words" is done by Cloudflare instead of this PC's CPU. The token and account ID live in API_KEY.txt.
No real network call is made here: the web request is replaced by a stand-in.
"""
import base64
import io
import json
import queue
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

from tests.helpers import use_temp_settings

use_temp_settings()

from config import loader  # noqa: E402
from config.schema import SCHEMA  # noqa: E402
from pillway.voice import cloudflare_speech, whisper_input  # noqa: E402
from pillway.voice.speech_input import LocalSpeechInput  # noqa: E402

FAKE_DEEPSEEK = "sk-" + "a" * 32          # made-up test values, not real keys
FAKE_TOKEN, FAKE_ACCOUNT = "cf-test-token-1234", "0123456789abcdef0123456789abcdef"


def key_file(text):
    root = Path(tempfile.mkdtemp(prefix="pillway-keys-"))
    (root / "API_KEY.txt").write_text(text, encoding="utf-8")
    return root


def answer(segments, wrapped=True):
    result = {"text": " ".join(s["text"] for s in segments), "segments": segments}
    return {"result": result, "success": True, "errors": []} if wrapped else result


class KeyFileTests(unittest.TestCase):
    def test_cloudflare_lines_are_read_and_never_taken_for_the_ai_key(self):
        root = key_file(f"# notes\nCLOUDFLARE_API_TOKEN={FAKE_TOKEN}\nCLOUDFLARE_ACCOUNT_ID = {FAKE_ACCOUNT}\n"
                        f"{FAKE_DEEPSEEK}\n")
        settings = loader.load_settings(root, env={})
        self.assertEqual(settings.api_key, FAKE_DEEPSEEK)
        self.assertEqual(settings.cloudflare_api_token, FAKE_TOKEN)
        self.assertEqual(settings.cloudflare_account_id, FAKE_ACCOUNT)
        self.assertNotIn(FAKE_TOKEN, repr(settings))

    def test_saving_a_new_ai_key_in_the_app_keeps_the_cloudflare_lines(self):
        root = key_file(f"old-key\nCLOUDFLARE_API_TOKEN={FAKE_TOKEN}\nCLOUDFLARE_ACCOUNT_ID={FAKE_ACCOUNT}\n")
        loader.write_key_file(root, FAKE_DEEPSEEK)
        settings = loader.load_settings(root, env={})
        self.assertEqual(settings.api_key, FAKE_DEEPSEEK)
        self.assertEqual(settings.cloudflare_api_token, FAKE_TOKEN)
        self.assertEqual(settings.cloudflare_account_id, FAKE_ACCOUNT)

    def test_environment_variables_work_too(self):
        settings = loader.load_settings(key_file(""), env={"CLOUDFLARE_API_TOKEN": FAKE_TOKEN,
                                                           "CLOUDFLARE_ACCOUNT_ID": FAKE_ACCOUNT})
        self.assertEqual((settings.cloudflare_api_token, settings.cloudflare_account_id), (FAKE_TOKEN, FAKE_ACCOUNT))

    def test_it_is_a_setting(self):
        self.assertIn("cloudflare", SCHEMA["call"]["speech_to_text_engine"][2])
        for key in ("cloudflare_model", "cloudflare_timeout_seconds", "cloudflare_live_preview",
                    "cloudflare_fallback_to_local"):
            self.assertIn(key, SCHEMA["call"])


class CloudflareModelTests(unittest.TestCase):
    def setUp(self):
        self.settings = use_temp_settings()
        self.settings.cloudflare_api_token, self.settings.cloudflare_account_id = FAKE_TOKEN, FAKE_ACCOUNT
        self.settings.call.cloudflare_model = "@cf/openai/whisper-large-v3-turbo"   # Whisper's JSON request
        self.sent = []

    def model(self, reply, fallback=None):
        def post(url, headers, body, timeout):
            self.sent.append({"url": url, "headers": headers, "body": json.loads(body), "timeout": timeout})
            if isinstance(reply, Exception):
                raise reply
            return reply
        return cloudflare_speech.CloudflareModel(post=post, fallback=fallback)

    def test_the_request_cloudflare_gets(self):
        audio = np.zeros(16000, dtype=np.float32)         # 1 s of quiet
        model = self.model(answer([{"text": " I feel okay.", "avg_logprob": -0.2, "no_speech_prob": 0.01}]))
        model.transcribe(audio, language="fr", beam_size=3, initial_prompt="Metformin, Ramipril")
        sent = self.sent[0]
        self.assertEqual(sent["url"], "https://api.cloudflare.com/client/v4/accounts/"
                                      f"{FAKE_ACCOUNT}/ai/run/{self.settings.call.cloudflare_model}")
        self.assertEqual(sent["headers"]["Authorization"], f"Bearer {FAKE_TOKEN}")
        body = sent["body"]
        self.assertEqual((body["language"], body["beam_size"], body["initial_prompt"]), ("fr", 3, "Metformin, Ramipril"))
        with wave.open(io.BytesIO(base64.b64decode(body["audio"]))) as clip:   # a real WAV: 16 kHz, mono, 16-bit
            self.assertEqual((clip.getframerate(), clip.getnchannels(), clip.getsampwidth(), clip.getnframes()),
                             (16000, 1, 2, 16000))
        self.assertEqual(sent["timeout"], self.settings.call.cloudflare_timeout_seconds)

    def test_its_answer_reads_like_a_local_whisper_answer(self):
        for wrapped in (True, False):
            model = self.model(answer([{"text": " I feel okay.", "avg_logprob": -0.2, "no_speech_prob": 0.01},
                                       {"text": " Thanks.", "avg_logprob": -0.4, "no_speech_prob": 0.02}], wrapped))
            segments, _info = model.transcribe(np.zeros(800, dtype=np.float32), language="en")
            segments = list(segments)
            self.assertEqual([s.text for s in segments], [" I feel okay.", " Thanks."])
            self.assertEqual([s.avg_logprob for s in segments], [-0.2, -0.4])

    def test_the_apps_noise_filters_still_work_on_it(self):
        raw = (np.zeros(8000, dtype=np.int16)).tobytes()
        sure = self.model(answer([{"text": " My sugar was 7.2 this morning.", "avg_logprob": -0.1, "no_speech_prob": 0.0}]))
        self.assertEqual(whisper_input.transcribe(sure, raw, "en"), "My sugar was 7.2 this morning.")
        noise = self.model(answer([{"text": " Thank you.", "avg_logprob": -1.5, "no_speech_prob": 0.95}]))
        self.assertEqual(whisper_input.transcribe(noise, raw, "en", beam=1), "")

    def test_offline_it_uses_this_pcs_whisper_for_that_sentence(self):
        local = mock.Mock()
        local.transcribe.return_value = ([mock.Mock(text=" yes", avg_logprob=-0.1, no_speech_prob=0.0)], None)
        model = self.model(OSError("no internet"), fallback=lambda lang: local)
        segments, _ = model.transcribe(np.zeros(800, dtype=np.float32), language="en")
        self.assertEqual([s.text for s in segments], [" yes"])
        local.transcribe.assert_called_once()

    def test_offline_without_a_backup_it_says_so(self):
        with self.assertRaises(cloudflare_speech.CloudflareError):
            self.model(OSError("no internet")).transcribe(np.zeros(800, dtype=np.float32), language="en")

    def test_a_refusal_from_cloudflare_is_reported(self):
        refusal = {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}], "result": None}
        with self.assertRaises(cloudflare_speech.CloudflareError) as caught:
            self.model(refusal).transcribe(np.zeros(800, dtype=np.float32), language="en")
        self.assertIn("Authentication error", str(caught.exception))
        self.assertNotIn(FAKE_TOKEN, str(caught.exception))


class EngineChoiceTests(unittest.TestCase):
    def listener(self):
        listener = LocalSpeechInput(Path(tempfile.mkdtemp()), queue.Queue())
        return listener

    def test_cloudflare_engine_runs_the_apps_listener_with_the_cloud_model(self):
        settings = use_temp_settings()
        settings.call.speech_to_text_engine = "cloudflare"
        settings.cloudflare_api_token, settings.cloudflare_account_id = FAKE_TOKEN, FAKE_ACCOUNT
        listener = self.listener()
        with mock.patch.object(whisper_input, "run") as run:
            listener._run()
        model = run.call_args.kwargs["model"]
        self.assertIsInstance(model, cloudflare_speech.CloudflareModel)
        self.assertIs(run.call_args.kwargs["quick_model"], model)
        self.assertEqual(run.call_args.kwargs["live"], settings.call.cloudflare_live_preview)
        self.assertEqual(listener.active_engine, "cloudflare")

    def test_not_set_up_falls_back_to_this_pc_and_says_why(self):
        settings = use_temp_settings()
        settings.call.speech_to_text_engine = "cloudflare"
        settings.cloudflare_api_token, settings.cloudflare_account_id = "", ""
        listener = self.listener()
        with mock.patch.object(whisper_input, "available", return_value=True), \
                mock.patch.object(whisper_input, "run") as run:
            listener._run()
        self.assertNotIsInstance(run.call_args.kwargs.get("model"), cloudflare_speech.CloudflareModel)
        statuses = [e[1] for e in list(listener.events.queue) if e[0] == "status"]
        self.assertTrue(any("Cloudflare" in s for s in statuses), statuses)


class VoiceCheckTests(unittest.TestCase):
    def test_the_voice_check_proves_the_token_works(self):
        from pillway.voice.check_voice import check_cloudflare
        settings = use_temp_settings()
        settings.call.speech_to_text_engine = "cloudflare"
        settings.cloudflare_api_token, settings.cloudflare_account_id = FAKE_TOKEN, FAKE_ACCOUNT
        with mock.patch("builtins.print") as shown:
            self.assertTrue(check_cloudflare(settings, post=lambda *a: answer([])))
            refused = {"success": False, "errors": [{"message": "Authentication error"}]}
            self.assertFalse(check_cloudflare(settings, post=lambda *a: refused))
        printed = " ".join(str(c.args) for c in shown.call_args_list)
        self.assertIn("Authentication error", printed)
        self.assertNotIn(FAKE_TOKEN, printed)

    def test_the_status_lines_have_french(self):
        from pillway.ui.i18n import to_french
        for line in ("Cloudflare speech isn't set up yet: using this computer's speech recognition.",
                     "Cloudflare speech isn't working: using this computer's speech recognition."):
            self.assertNotEqual(to_french(line), line)


if __name__ == "__main__":
    unittest.main()


class VoiceCheckReportsTheRealEnginesTests(unittest.TestCase):
    """Bug 19: with Cloudflare turned on, `--check-voice` still said Sarah understands you with
    "Whisper 'small' model", and its read-aloud test said "uses the computer's own voice" while it
    really spoke with the DeepSeek voice."""

    def test_cloudflare_is_named_as_the_engine_that_hears_you(self):
        from pillway.voice import check_voice
        settings = use_temp_settings()
        settings.call.speech_to_text_engine = "cloudflare"
        settings.cloudflare_api_token, settings.cloudflare_account_id = "t" * 40, "a" * 32
        ok, line = check_voice.hearing_engine()
        self.assertTrue(ok)
        self.assertIn("Cloudflare", line)
        self.assertNotIn("'small'", line)

    def test_cloudflare_without_its_keys_is_a_problem(self):
        from pillway.voice import check_voice
        settings = use_temp_settings()
        settings.call.speech_to_text_engine = "cloudflare"
        ok, line = check_voice.hearing_engine()
        self.assertFalse(ok)

    def test_the_voice_line_names_the_chosen_voice(self):
        from pillway.voice import check_voice
        settings = use_temp_settings()
        settings.call.voice_engine = "deepseek"
        self.assertIn("DeepSeek", check_voice.voice_engine_line())
        settings.call.voice_engine = "computer"
        self.assertIn("computer", check_voice.voice_engine_line())
