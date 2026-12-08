"""Regression tests for the problems found in the full code audit (V2)."""

import tempfile
import unittest
from pathlib import Path

from tests.helpers import use_temp_settings

use_temp_settings()

from config import loader  # noqa: E402
from pillway.ai import parsers  # noqa: E402
from pillway.core import flag_policy, tasks  # noqa: E402
from pillway.core.conversation_service import ConversationService  # noqa: E402
from pillway.core.safety_rules import check_message  # noqa: E402

GOOD_FORM = {"weight": "92", "weight_unit": "kg", "height": "165", "height_unit": "cm", "checks_bp": "yes",
             "systolic": "148", "diastolic": "94", "tobacco": "yes", "readiness": "thinking"}


def open_flags(record):
    return [(f["topic"], f["tier"]) for f in record["flags"] if f["status"] == "open"]


class FlagPolicyTests(unittest.TestCase):
    def setUp(self):
        use_temp_settings()
        self.service = ConversationService()
        self.service.submit_intake("maria", GOOD_FORM)
        self.service.accept_consent("maria")
        self.service.start_check_in("maria")

    def test_urgent_words_are_flagged_at_once_not_asked_about_first(self):
        for text in ["There's pus on my heel", "my toe turned black", "I'm shaky and sweaty, I think my sugar is low",
                     "I keep throwing up and my breath smells fruity"]:
            with self.subTest(text=text):
                self.setUp()
                record = self.service.handle_message("maria", text)
                self.assertTrue([t for _, t in open_flags(record) if t == 1], open_flags(record))

    def test_everyday_phrases_do_not_trigger_911(self):
        for text in ["I do deep breathing to relax", "I feel a bit drowsy after lunch",
                     "I'm confused about which foods have carbs", "My head feels foggy in the morning"]:
            with self.subTest(text=text):
                self.assertNotEqual(flag_policy.classify(check_message(text), text), "emergency")

    def test_real_emergencies_still_trigger_911(self):
        for text in ["I have chest pain", "my face is drooping", "I can't breathe", "I passed out"]:
            with self.subTest(text=text):
                self.assertEqual(flag_policy.classify(check_message(text), text), "emergency")

    def test_a_bare_number_answer_counts_as_the_pain_score(self):
        for answer in ["9", "it's an 8", "about a seven", "since 2 days, an 8"]:
            with self.subTest(answer=answer):
                self.setUp()
                self.service.handle_message("maria", "my head hurts")
                record = self.service.handle_message("maria", answer)
                self.assertIn(("headache", 2), open_flags(record))

    def test_a_low_score_or_not_worse_is_mild(self):
        for answer in ["3", "about a 3, not worse", "since 9 am, about a 4", "pas grave"]:
            with self.subTest(answer=answer):
                self.assertFalse(flag_policy.serious_answer(answer) or flag_policy.stated_urgent(answer))

    def test_ten_out_of_ten_is_not_a_blood_pressure_reading(self):
        self.assertEqual(check_message("10/10").readings, [])
        self.service.handle_message("maria", "my head hurts")
        record = self.service.handle_message("maria", "10/10")
        self.assertEqual(open_flags(record), [("headache", 2)])
        self.assertNotIn("1 to 10", record["messages"][-1]["text"])

    def test_denying_a_symptom_does_not_start_a_follow_up(self):
        record = self.service.handle_message("maria", "No, no sores or numbness on my feet")
        self.assertFalse(record["conversation"].get("symptom_check"))
        self.assertEqual(open_flags(record), [])

    def test_a_pharmacist_watch_word_is_flagged_at_once(self):
        self.service.store.update("maria", lambda r: r.__setitem__("custom_flag_words", ["insomnia"]))
        record = self.service.handle_message("maria", "I've had insomnia lately")
        self.assertTrue(open_flags(record))

    def test_symptom_inside_a_medication_question_is_asked_about(self):
        record = self.service.handle_message("maria", "My vision is blurry since I started metformin, should I stop taking it?")
        self.assertIn("1 to 10", record["messages"][-1]["text"])
        self.assertTrue(record["conversation"]["symptom_check"]["asked"])
        record = self.service.handle_message("maria", "8")
        self.assertIn(("vision changes", 2), open_flags(record))

    def test_scripted_follow_up_asks_one_question_at_a_time(self):
        record = self.service.handle_message("maria", "my head hurts")
        last = record["messages"][-1]["text"]
        self.assertIn("1 to 10", last)
        self.assertEqual(last.count("?"), 2)          # "How bad is it ...? Is it getting better or worse?"
        record = self.service.handle_message("maria", "about a 2")
        self.assertIn("?", record["messages"][-1]["text"])      # the held-back check-in question comes now
        self.assertNotIn("about a 2", str(record["conversation"]["answers"]))


class ParserTests(unittest.TestCase):
    def test_null_optional_fields_do_not_throw_the_safety_check_away(self):
        data = parsers.parse('{"is_concern": false, "tier": null, "emergency": false, "topic": null, '
                             '"reason": "", "ask_next": null}', "flag")
        self.assertFalse(data["is_concern"])
        self.assertNotIn("ask_next", data)

    def test_one_quick_reply_string_is_not_split_into_letters(self):
        data = parsers.parse('{"translations": [{"id": "m1", "text": "Bonjour", "quick": "Oui"}]}', "translate")
        self.assertEqual(data["translations"][0]["quick"], ["Oui"])


class KeyFileTests(unittest.TestCase):
    def test_key_file_saved_with_a_bom_or_as_utf16_still_works(self):
        folder = Path(tempfile.mkdtemp())
        key = "sk-abcdef1234567890abcdef"
        (folder / "API_KEY.txt").write_bytes(("﻿# Paste your key below\n" + key + "\n").encode("utf-8"))
        self.assertEqual(loader.read_key_file(folder), key)
        (folder / "API_KEY.txt").write_text(key + "\n", encoding="utf-16")
        self.assertEqual(loader.read_key_file(folder), key)

    def test_openai_compatible_never_uses_the_deepseek_variable(self):
        values = {"ai": {"provider": "openai_compatible", "api_key_env_var": "DEEPSEEK_API_KEY", "api_key": ""}}
        env = {"DEEPSEEK_API_KEY": "sk-deepseek-secret-0000", "AI_API_KEY": "gsk_groq_key_1111"}
        found = loader.find_api_keys(Path(tempfile.mkdtemp()), values, env)
        self.assertEqual([k for k, _ in found], ["gsk_groq_key_1111"])


class TaskTests(unittest.TestCase):
    def test_goals_and_the_after_dinner_check_are_kept(self):
        self.assertEqual(tasks.topic_of("Walk 20 minutes after dinner to help lower your blood sugar"), "walk")
        self.assertIsNone(tasks.topic_of("Swap sugary drinks for water at lunch"))
        self.assertIsNone(tasks.topic_of("Sugar check 2 hours after dinner (3 days a week)"))
        self.assertEqual(tasks.topic_of("Check your blood sugar and write it down"), "sugar")

    def test_a_task_the_patient_turned_off_stays_off_after_a_new_plan(self):
        old = [{"label_en": "Check your feet", "source": "care_plan", "on": False}]
        new = [{"label_en": "Check your feet", "source": "care_plan", "on": True}]
        self.assertFalse(tasks.merge(old, new)[0]["on"])


if __name__ == "__main__":
    unittest.main()


class CallVoiceTests(unittest.TestCase):
    def _run_lock(self, state, tested):
        import time
        from unittest.mock import patch
        from pillway.ui.patient import call_audio
        with patch("pillway.voice.tts.choose_voice", return_value=tested), \
                patch("pillway.voice.natural_voice.synthesize_fast"), patch("pillway.voice.deepseek_voice.prepare"):
            call_audio.lock_voice(state, "en")
            for _ in range(100):
                if not state.get("voice_untested") and state.get("voice") == tested:
                    break
                time.sleep(0.01)

    def test_the_voice_test_replaces_a_voice_locked_before_it_finished(self):
        state = {"voice": "deepseek", "voice_untested": True}
        self._run_lock(state, "microsoft")
        self.assertEqual(state["voice"], "microsoft")

    def test_a_tested_voice_is_never_changed_by_a_late_test(self):
        state = {"voice": "deepseek"}          # already chosen by an earlier test: keep it
        self._run_lock(state, "microsoft")
        self.assertEqual(state["voice"], "deepseek")


class OpenAIModelTests(unittest.TestCase):
    def _client(self, sent, fail_first=None):
        from pillway.ai.deepseek import DeepSeekClient
        client = DeepSeekClient("key", base_url="https://api.openai.com/v1", deepseek_thinking=False)

        def post(body, timeout):
            sent.append(body)
            if fail_first and len(sent) == 1:
                raise RuntimeError(fail_first)
            return {"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}]}
        client.post = post
        return client

    def test_newer_openai_models_get_max_completion_tokens_and_no_temperature(self):
        sent = []
        self._client(sent).generate_content("gpt-5-mini", "hi", {"max_output_tokens": 500, "temperature": 0.7})
        self.assertEqual(sent[0].get("max_completion_tokens"), 500)
        self.assertNotIn("max_tokens", sent[0])
        self.assertNotIn("temperature", sent[0])

    def test_older_models_keep_temperature_but_retry_if_the_service_refuses_it(self):
        sent = []
        self._client(sent).generate_content("gpt-4o-mini", "hi", {"max_output_tokens": 500, "temperature": 0.7})
        self.assertEqual((sent[0]["max_tokens"], sent[0]["temperature"]), (500, 0.7))
        sent = []
        self._client(sent, "400 the request was not in the right format: Unsupported parameter: 'max_tokens'") \
            .generate_content("some-new-model", "hi", {"max_output_tokens": 500, "temperature": 0.7})
        self.assertEqual(len(sent), 2)
        self.assertIn("max_completion_tokens", sent[1])


class SweepFixTests(unittest.TestCase):
    """Second-pass review: problems found in the first round of fixes."""

    def setUp(self):
        use_temp_settings().check_ins.switch_continuity_minutes = 0   # each session = a new visit
        self.service = ConversationService()
        self.service.submit_intake("maria", GOOD_FORM)
        self.service.accept_consent("maria")
        self.service.start_check_in("maria")
        self.service.handle_message("maria", "sure")
        self.service.handle_message("maria", "no changes")

    def test_answer_plus_medication_question_does_not_leave_the_question_held(self):
        self.service.handle_message("maria", "I've had a headache")
        record = self.service.handle_message("maria", "about a 2. Can I take ibuprofen with my metformin?")
        self.assertNotIn("symptom_resume", record["conversation"])
        before = dict(record["conversation"]["answers"])
        record = self.service.handle_message("maria", "No, never")
        self.assertNotEqual(record["conversation"]["answers"], before)     # the answer was recorded

    def test_an_urgent_answer_is_not_saved_as_the_unseen_question(self):
        self.service.handle_message("maria", "I've had a headache")
        record = self.service.handle_message("maria", "the headache is really bad, an 8")
        self.assertNotIn("the headache is really bad, an 8", str(record["conversation"]["answers"]))
        self.assertIn(("headache", 2), open_flags(record))

    def test_a_new_symptom_in_the_answer_gets_its_own_follow_up(self):
        self.service.handle_message("maria", "I've had a headache")
        record = self.service.handle_message("maria", "about a 3, and I'm dizzy too")
        self.assertTrue(record["conversation"]["symptom_check"]["asked"])
        self.assertIn("1 to 10", record["messages"][-1]["text"])

    def test_a_new_session_forgets_an_old_unanswered_follow_up(self):
        first = self.service.start_session("maria")
        self.service.handle_message("maria", "I've had a headache")
        self.service.end_session("maria", first, 60)
        self.service.start_session("maria")
        record = self.service.store.load("maria")
        self.assertNotIn("symptom_check", record["conversation"])

    def test_negated_verbs_and_stray_numbers(self):
        for text in ["I haven't slept for days", "It hasn't stopped since yesterday", "Ça ne passe pas depuis des jours"]:
            self.assertTrue(flag_policy.serious_answer(text) or flag_policy.stated_urgent(text), text)
        for text in ["It's a 2, I'm 7 months pregnant", "maybe a 2, my sugar was 8.2", "a 3, it started at 10"]:
            self.assertFalse(flag_policy.serious_answer(text), text)

    def test_plain_confused_is_asked_about_not_ignored_and_not_911(self):
        text = "my wife says I seem confused"
        self.assertEqual(flag_policy.classify(check_message(text), text), "follow_up")


class OneVoiceTests(unittest.TestCase):
    """Sarah sounds like ONE person: no canned lines glued onto her own reply."""

    def test_the_urgent_reply_is_short_and_asks_one_question(self):
        from pillway.core import reply_builder
        record = {"language": "en", "profile": {}}
        decision = {"ask_next": "Where on your foot is the sore? How long has it been there? How bad is it?"}
        issues = [{"issue": "a foot ulcer", "reason": "the patient reports a foot symptom"}]
        reply, statements = reply_builder.build_tier1(record, decision, issues)
        self.assertEqual(reply.count("?"), 1, reply)
        self.assertIn("Where on your foot is the sore?", reply)
        self.assertNotIn("the patient", reply)              # the pharmacist's note is not read out
        self.assertEqual(reply.lower().count("pharmacist"), 1, reply)
        self.assertIn("911", reply)
        self.assertEqual(statements[0]["issue"], "a foot ulcer")   # still saved for the pharmacist

    def test_no_canned_how_bad_question_after_sarahs_own_question(self):
        import re
        source = Path(__file__).resolve().parents[1] / "pillway" / "core" / "conversation_service.py"
        text = source.read_text(encoding="utf-8")
        self.assertRegex(text, re.compile(r'elif "\?" in reply and check\.get\("ai_turns", 0\) < 2'))


class EarlyGuessTests(unittest.TestCase):
    """Calls: Whisper starts writing down the words during the pause, so Sarah gets them sooner."""

    def run_levels(self, levels):
        from pillway.voice.whisper_input import Segmenter
        block, segmenter, events = b"\x01\x00" * 1600, Segmenter(0.5), []
        for index, level in enumerate(levels):
            pause_before = segmenter.pause
            finished = segmenter.feed(block, level)
            if segmenter.early_audio():
                events.append(("early", index, segmenter.pause))
            if finished:
                events.append(("final", index, pause_before))
        return events

    def test_the_early_guess_starts_before_the_end_of_speech(self):
        events = self.run_levels([0.001] * 5 + [0.2] * 10 + [0.001] * 8)
        self.assertEqual([e[0] for e in events], ["early", "final"])
        self.assertLess(events[0][1], events[1][1])
        self.assertEqual(events[0][2], events[1][2])        # same pause: the guess is used

    def test_talking_again_makes_the_old_guess_stale(self):
        events = self.run_levels([0.001] * 5 + [0.2] * 10 + [0.001] * 3 + [0.2] * 5 + [0.001] * 8)
        early = [e for e in events if e[0] == "early"]
        final = [e for e in events if e[0] == "final"]
        self.assertEqual(len(early), 2)
        self.assertNotEqual(early[0][2], final[0][2])       # first guess is thrown away
        self.assertEqual(early[1][2], final[0][2])          # the newest one is used


class RelatedFlagTests(unittest.TestCase):
    """A new urgent finding about the same thing updates the open alert instead of a second alarm."""

    def record(self, topic):
        from datetime import datetime
        return {"flags": [{"id": "f1", "status": "open", "tier": 1, "topic": topic,
                           "time": datetime.now().astimezone().isoformat()}]}

    def test_same_body_part_is_the_same_alert(self):
        from pillway.core import flagging
        self.assertIsNotNone(flagging.related_open_flag(self.record("foot sore"), "foot problem"))
        self.assertIsNotNone(flagging.related_open_flag(self.record("sore on the feet"), "diabetic foot ulcer"))

    def test_different_problems_stay_separate(self):
        from pillway.core import flagging
        self.assertIsNone(flagging.related_open_flag(self.record("blood sugar very high"), "blood pressure very high"))
        self.assertIsNone(flagging.related_open_flag(self.record("foot sore"), "mouth sore"))
        self.assertIsNone(flagging.related_open_flag(self.record("foot sore"), "concern noted by AI"))


class SpeechSettingsTests(unittest.TestCase):
    """The speech and style settings in settings.toml really reach Whisper and Sarah."""

    def test_english_gets_the_english_model_and_french_the_bilingual_one(self):
        from pillway.voice import whisper_input
        self.assertTrue(whisper_input.model_name("en").endswith(".en"))
        self.assertFalse(whisper_input.model_name("fr").endswith(".en"))

    def test_the_patients_medicines_help_whisper_spell_them(self):
        from pillway.voice import whisper_input
        self.assertIn("Metformin", whisper_input.prompt_for("en", ["Metformin"]))
        self.assertIn("Metformine", whisper_input.prompt_for("fr", ["Metformin"]))

    def test_sarahs_tone_and_length_settings_are_in_her_instructions(self):
        from pillway.ai.brain import conversation_system_prompt
        call = conversation_system_prompt("en", "call")
        self.assertIn("very casual and human", call)
        self.assertIn("at most 3 short sentences", call)
        self.assertIn("Quebec French", conversation_system_prompt("fr", "chat"))


class AskingLabelTests(unittest.TestCase):
    """A check-in label that doesn't match Sarah's real question is ignored (no wrong buttons)."""

    def test_wrong_label_is_caught_and_right_ones_pass(self):
        from pillway.core.conversation_service import asks_about
        self.assertFalse(asks_about("Nice. Do you ever add anything with resistance, like light weights?", "alcohol"))
        self.assertTrue(asks_about("Do you ever add anything with resistance, like light weights?", "activity"))
        self.assertTrue(asks_about("And how many drinks would you say you have in a week?", "alcohol"))
        self.assertTrue(asks_about("Et côté alcool, combien de verres par semaine?", "alcohol"))
        # the topic word sits in the first of two questions in the same paragraph
        self.assertTrue(asks_about("Sleeping okay is good. Have you checked your blood sugar lately? If you have, what was the last number you saw?", "blood_sugar"))


class HeardAsTests(unittest.TestCase):
    def test_short_answer_is_never_expanded(self):
        from pillway.core.conversation_service import plausible_correction
        self.assertEqual(plausible_correction("no", "No, I haven't eaten any lentils"), "no")
        self.assertEqual(plausible_correction("I'm not really yammering", "I'm not really eating much"),
                         "I'm not really eating much")
        self.assertEqual(plausible_correction("yes", ""), "yes")

    def test_correction_never_flips_yes_and_no(self):
        from pillway.core.conversation_service import plausible_correction
        self.assertEqual(plausible_correction("yeah yeah sure sure", "no I'm not sure"), "yeah yeah sure sure")
        self.assertEqual(plausible_correction("no I haven't", "yes I have"), "no I haven't")
        self.assertEqual(plausible_correction("I took my met for men", "I took my Metformin"),
                         "I took my Metformin")


class WhisperHintTests(unittest.TestCase):
    def test_hint_has_no_everyday_words(self):
        from pillway.voice.whisper_input import hints
        for hint in (hints("en"), hints("fr")):
            words = hint.lower().replace(",", " ").replace(".", " ").split()
            for word in ("yes", "no", "oui", "non"):
                self.assertNotIn(word, words)

    def test_hint_read_back_in_silence_is_noise(self):
        from pillway.voice.whisper_input import _only_hint_words
        hint = "Metformin, Ramipril, insulin, mmol, A1C."
        self.assertTrue(_only_hint_words("Metformin, Ramipril, insulin.", hint))
        self.assertFalse(_only_hint_words("I take Metformin", hint))
        self.assertFalse(_only_hint_words("Metformin", hint))


class KeywordsFileTests(unittest.TestCase):
    """data/keywords.json is edited by hand: every entry must load and every pattern must work."""

    def test_every_entry_loads_and_every_pattern_compiles(self):
        import re
        from pillway.core.content import keywords, load
        from pillway.core.conversation_flow import question_list
        data = load("keywords")
        for name, entry in data.items():
            if name == "_about":
                continue
            values = keywords(name)
            if "regex" in values:
                re.compile(values["regex"])
        for pattern in keywords("question_words").values():
            re.compile(pattern)
        from pillway.storage.patient_store import PatientStore
        record = PatientStore().load("maria")
        missing = [q["id"] for q in question_list(record) if q["id"] not in keywords("question_words")]
        self.assertEqual(missing, [])
        self.assertTrue(keywords("call_fillers")["en"] and keywords("call_fillers")["fr"])


class EverySettingIsInTheFileTests(unittest.TestCase):
    """Every setting the app knows (config/schema.py) is written out in settings.toml, so the team can
    see and change all of them. Fails if someone adds a setting in code but not in the file."""

    def test_schema_and_settings_file_match(self):
        import tomllib
        from config.schema import SCHEMA
        from pathlib import Path
        data = tomllib.loads((Path(__file__).resolve().parents[2] / "settings.toml").read_text(encoding="utf-8"))
        legacy = {("ai", "api_key")}     # the old place for the key: it must NOT be in the shared file
        missing = [f"[{section}] {key}" for section, keys in SCHEMA.items() for key in keys
                   if (section, key) not in legacy and key not in data.get(section, {})]
        self.assertEqual(missing, [], "add these to settings.toml (with a comment)")


class EarlyGuessBumpTests(unittest.TestCase):
    """From a real call: "No." took 2.6 s to write down instead of ~1 s. A tiny sound after it (a
    breath, a click) made the early guess "out of date", so Whisper had to start over, AND the new
    run waited behind the old one. A sound too quiet to be speech no longer throws the guess away."""

    QUIET, BUMP, SPEECH = 0.001, 0.013, 0.2     # 0.013: above "quiet" (0.012), below "speech" (0.015)

    def run_levels(self, levels):
        from pillway.voice.whisper_input import Segmenter
        block, segmenter, events = b"\x01\x00" * 1600, Segmenter(0.8), []
        for index, level in enumerate(levels):
            pause_before = segmenter.pause
            finished = segmenter.feed(block, level)
            if segmenter.early_audio():
                events.append(("early", segmenter.pause))
            if finished:
                events.append(("final", pause_before))
        return events

    def test_a_breath_after_the_words_keeps_the_early_guess(self):
        events = self.run_levels([self.QUIET] * 5 + [self.SPEECH] * 8 + [self.QUIET] * 3 + [self.BUMP]
                                 + [self.QUIET] * 9)
        early = [pause for kind, pause in events if kind == "early"]
        final = [pause for kind, pause in events if kind == "final"]
        self.assertEqual(len(final), 1)
        self.assertEqual(early[0], final[0])            # the first guess still counts

    def test_real_words_after_the_guess_still_make_it_out_of_date(self):
        events = self.run_levels([self.QUIET] * 5 + [self.SPEECH] * 8 + [self.QUIET] * 3 + [self.SPEECH] * 3
                                 + [self.QUIET] * 9)
        early = [pause for kind, pause in events if kind == "early"]
        final = [pause for kind, pause in events if kind == "final"]
        self.assertNotEqual(early[0], final[0])
        self.assertEqual(early[-1], final[0])

    def test_a_long_murmur_after_the_guess_makes_it_out_of_date(self):
        """More than a moment of sound (it could be soft words): write it all down again, to be safe."""
        events = self.run_levels([self.QUIET] * 5 + [self.SPEECH] * 8 + [self.QUIET] * 3 + [self.BUMP] * 4
                                 + [self.QUIET] * 9)
        early = [pause for kind, pause in events if kind == "early"]
        final = [pause for kind, pause in events if kind == "final"]
        self.assertNotEqual(early[0], final[0])

    def test_the_whole_listener_runs_whisper_once_on_a_slow_computer(self):
        """The real case end to end: Whisper takes 1 s per run (a slow CPU). The breath must not cost
        a second run, and the words must come from the early guess."""
        import queue
        import sys
        import threading
        import time
        from types import SimpleNamespace
        from unittest.mock import patch
        from pillway.voice import whisper_input
        settings = use_temp_settings()
        settings.call.live_transcript = False          # only the real transcriptions are counted
        runs = []

        def raw(value):
            return int(value).to_bytes(2, "little", signed=True) * whisper_input.BLOCK

        quiet, bump, loud = raw(1), raw(78), raw(12288)   # levels ~0.0002, 0.013, 1.0

        class Stream:
            def __init__(self, callback=None, **_):
                self.callback = callback

            def __enter__(self):
                def feed():
                    for block in [quiet] * 5 + [loud] * 8 + [quiet] * 3 + [bump] + [quiet] * 12:
                        self.callback(block, 0, None, None)
                        time.sleep(0.1)                 # real time: one block = 0.1 s
                    time.sleep(1.5)
                    listener.stop_event.set()
                threading.Thread(target=feed, daemon=True).start()
                return self

            def __exit__(self, *a):
                return False

        class Model:
            def transcribe(self, audio, **_):
                runs.append(len(audio))
                time.sleep(1.0)
                return [SimpleNamespace(text=" No.", no_speech_prob=0.05, avg_logprob=-0.2)], None

        listener = SimpleNamespace(events=queue.Queue(), stop_event=threading.Event(), muted_event=threading.Event(),
                                   transcribe=True, device=None, language="en")
        logs = []
        with patch.dict(sys.modules, {"sounddevice": SimpleNamespace(RawInputStream=Stream)}), \
                patch("pillway.debug_log.log", lambda *a, **k: logs.append((a[1], k))):
            whisper_input.run(listener, model=Model())
        finals = []
        while not listener.events.empty():
            kind, value = listener.events.get()
            if kind == "final":
                finals.append(value)
        self.assertEqual(finals, ["No."])
        self.assertEqual(len(runs), 1)                  # ONE Whisper run: the early guess was used
        timing = [k for message, k in logs if message == "transcribed"]
        self.assertTrue(timing[0]["early_guess"])


class NewsInTheReadyAnswerTests(unittest.TestCase):
    """From the stage rehearsal: Sarah asked "is now a good time?" and Maria answered with news ("I've
    been feeling dizzy and my doctor started me on a new pill"). Offline, Sarah said "Perfect, let's
    ease into it." and the dizziness and the new pill were lost. News in that answer IS the answer to
    "anything new?": it is kept and the check-in moves on."""

    def setUp(self):
        use_temp_settings()
        self.service = ConversationService()
        self.service.submit_intake("maria", GOOD_FORM)
        self.service.accept_consent("maria")
        self.service.start_check_in("maria")

    def test_news_is_kept_and_the_questions_start(self):
        self.assertEqual(self.service.store.load("maria")["conversation"]["stage"], "ready")
        record = self.service.handle_message("maria", "I've been feeling dizzy and my doctor started me on a new pill")
        updates = " ".join(u["text"].lower() for u in record["summary_updates"])
        self.assertIn("dizziness", updates)
        self.assertIn("medication", updates)
        self.assertEqual(record["conversation"]["stage"], "questions")

    def test_a_plain_yes_still_asks_what_is_new(self):
        record = self.service.handle_message("maria", "sure go ahead")
        self.assertEqual(record["conversation"]["stage"], "changes")

    def test_not_now_still_waits(self):
        record = self.service.handle_message("maria", "not right now, sorry")
        self.assertEqual(record["conversation"]["stage"], "ready")
