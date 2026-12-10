"""Turn-taking on calls (Sarah never hears herself) and the first-visit questionnaire / health profile."""

import time
import unittest

from config import get_settings
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ai.brain import instructions, patient_context  # noqa: E402
from pillway.app import PillwayApp  # noqa: E402
from pillway.core import intake  # noqa: E402
from pillway.core.conversation_service import ConversationService  # noqa: E402
from pillway.core.patient_summary import intake_summary  # noqa: E402
from pillway.ui.patient import call_audio  # noqa: E402

GOOD_FORM = {"weight": "92", "weight_unit": "kg", "height": "165", "height_unit": "cm", "checks_bp": "yes",
             "systolic": "148", "diastolic": "94", "tobacco": "yes", "readiness": "thinking"}


class FakeListener:
    def __init__(self):
        self.muted = False
        self.active_engine = "whisper"

    def set_muted(self, value):
        self.muted = value


def call_app(**state):
    base = {"started": 0, "heard": [], "muted": False, "spoken": set(), "speaker_enabled": True}
    base.update(state)
    return SimpleNamespace(call_open=True, call_state=base, call_events=Queue(), call_listener=FakeListener(),
                           lang="en", _background_errors=[], _send_call_text=Mock(), _speak_new_replies=Mock(),
                           _update_call_widgets=Mock(), _tick_call=Mock(), after=Mock(return_value="job"),
                           _set_live_words=Mock(), _reveal_add=Mock(), _caption_span=Mock(return_value=None),
                           _watch_for_interrupt=Mock(), call_caption_lines=lambda: [])


class MicGateTests(unittest.TestCase):
    def test_the_mic_only_listens_on_the_patients_turn(self):
        self.assertEqual(call_audio.mic_should_listen({}), (True, "patient's turn"))
        self.assertFalse(call_audio.mic_should_listen({"muted": True})[0])
        self.assertFalse(call_audio.mic_should_listen({"sarah_speaking": True})[0])
        now = time.monotonic()
        self.assertFalse(call_audio.mic_should_listen({"deaf_until": now + 1}, now)[0])
        self.assertTrue(call_audio.mic_should_listen({"deaf_until": now - 0.1}, now)[0])

    def test_words_heard_while_sarah_talks_are_never_sent(self):
        app = call_app(sarah_speaking=True)
        app.call_events.put(("final", "how are you feeling today"))   # her own voice through the speakers
        PillwayApp._tick_call(app)
        app._send_call_text.assert_not_called()
        self.assertTrue(app.call_listener.muted)

    def test_words_heard_during_the_echo_tail_are_dropped_then_the_mic_reopens(self):
        app = call_app(deaf_until=time.monotonic() + 5)
        app.call_events.put(("final", "today"))
        PillwayApp._tick_call(app)
        app._send_call_text.assert_not_called()
        app.call_state["deaf_until"] = time.monotonic() - 0.01
        app.call_events.put(("final", "I feel fine"))
        PillwayApp._tick_call(app)
        app._send_call_text.assert_called_once_with("I feel fine")
        self.assertFalse(app.call_listener.muted)

    def test_the_mic_closes_before_sarah_starts_and_reopens_only_after_the_tail(self):
        app = call_app(heard=["half a sentence"])
        with patch("pillway.ui.patient.call_audio.speak") as speak:
            PillwayApp._speak_on_call(app, "Hello there.")
        self.assertTrue(app.call_listener.muted)                 # closed before any sound
        self.assertEqual(app.call_state["heard"], [])            # nothing half-heard leaks through
        speak.call_args.kwargs["on_done"]()
        self.assertFalse(app.call_state["sarah_speaking"])
        self.assertGreater(app.call_state["deaf_until"], time.monotonic())   # echo tail
        self.assertFalse(call_audio.apply_mic_gate(app))          # still closed during the tail

    def test_an_old_reply_finishing_cannot_reopen_the_mic_while_a_new_one_plays(self):
        app = call_app()
        with patch("pillway.ui.patient.call_audio.speak") as speak:
            PillwayApp._speak_on_call(app, "First reply.")
            first_done = speak.call_args.kwargs["on_done"]
            PillwayApp._speak_on_call(app, "Second reply.")
        first_done()   # the first one was stopped by the second: its callback is stale
        self.assertTrue(app.call_state["sarah_speaking"])
        self.assertFalse(call_audio.apply_mic_gate(app))
        self.assertTrue(app.call_listener.muted)

    def test_windows_recognizer_gets_a_longer_echo_tail(self):
        app = call_app()
        app.call_listener.active_engine = "windows"
        self.assertEqual(call_audio.echo_tail(app), call_audio.ECHO_TAIL_SECONDS_WINDOWS)


class IntakeValidationTests(unittest.TestCase):
    def test_a_complete_form_is_clean(self):
        clean, errors = intake.validate(GOOD_FORM)
        self.assertEqual(errors, {})
        self.assertEqual((clean["bp_systolic"], clean["bp_diastolic"]), (148, 94))
        self.assertEqual(clean["quit_readiness"], "thinking")

    def test_weight_and_height_are_optional_and_pounds_are_converted(self):
        clean, errors = intake.validate({**GOOD_FORM, "weight": "", "height": ""})
        self.assertEqual(errors, {})
        self.assertFalse(clean["shared_weight"])
        clean, _ = intake.validate({**GOOD_FORM, "weight": "200", "weight_unit": "lb"})
        self.assertAlmostEqual(clean["weight_kg"], 90.7, places=1)

    def test_the_yes_no_questions_are_required(self):
        _, errors = intake.validate({"checks_bp": None, "tobacco": "yes"})
        self.assertIn("checks_bp", errors)
        self.assertIn("readiness", errors)

    def test_impossible_blood_pressure_is_caught(self):
        _, errors = intake.validate({**GOOD_FORM, "systolic": "80", "diastolic": "120"})
        self.assertIn("bp", errors)
        _, errors = intake.validate({**GOOD_FORM, "systolic": "130", "diastolic": ""})
        self.assertIn("bp", errors)


class NeverPresumeTests(unittest.TestCase):
    def setUp(self):
        use_temp_settings()
        self.service = ConversationService()

    def test_a_new_account_is_asked_the_questionnaire_first(self):
        record = self.service.store.load("maria")
        self.assertTrue(intake.needed_at_boot(record))
        record, errors = self.service.submit_intake("maria", GOOD_FORM)
        self.assertEqual(errors, {})
        self.assertFalse(intake.needed_at_boot(record))

    def test_demo_numbers_are_not_read_back_before_the_patient_gives_them(self):
        record = self.service.store.load("maria")   # the seed file has 142/90, 78 kg, non-smoker
        summary = intake_summary(record, "en")
        self.assertNotIn("142/90", summary)
        self.assertNotIn("smoke", summary)
        checklist = self.service._checklist(record)
        self.assertFalse(checklist["questionnaire_done"])
        self.assertEqual(checklist["already_in_questionnaire"], {})
        facts = self.service._facts(record)
        self.assertNotIn("last_blood_pressure", facts)                    # no demo numbers
        self.assertIn("UNKNOWN", facts["protein_target_grams_per_day"])   # and no made-up gram number

    def test_skipping_weight_removes_the_old_value_and_is_marked_private(self):
        record, _ = self.service.submit_intake("maria", {**GOOD_FORM, "weight": "", "height": ""})
        self.assertNotIn("weight_kg", record["profile"])
        self.assertTrue(record["health_profile"]["not_shared"])
        self.assertNotIn("weight_kg", self.service._checklist(record)["already_in_questionnaire"])

    def test_the_profile_lists_hunches_with_reasons_and_reaches_the_ai(self):
        record, _ = self.service.submit_intake("maria", GOOD_FORM)
        areas = {a["area"]: a["why"] for a in record["health_profile"]["areas_to_explore"]}
        self.assertIn("high blood pressure", areas)
        self.assertIn("148/94", areas["high blood pressure"])
        self.assertIn("smoking", areas)
        self.assertIn("weight, eating habits and activity", areas)
        sent = patient_context(record)["health_profile"]
        self.assertEqual(sent["areas_to_explore"], record["health_profile"]["areas_to_explore"])
        self.assertIn("148/94", intake_summary(record, "en"))

    def test_ai_suggestions_are_added_without_replacing_the_rules(self):
        record, _ = self.service.submit_intake("maria", GOOD_FORM)
        intake.merge_ai_suggestions(record, [{"area": "sleep", "why": "smokers often sleep poorly", "ask_about": "sleep"},
                                             {"area": "", "why": "empty is ignored"}])
        self.assertEqual([a["area"] for a in record["health_profile"]["ai_suggestions"]], ["sleep"])
        self.assertTrue(record["health_profile"]["areas_to_explore"])

    def test_memory_keeps_medical_details_only(self):
        self.assertIn("Do NOT keep small talk", instructions("memory"))


if __name__ == "__main__":
    unittest.main()


class CheckInAndCarePlanTests(unittest.TestCase):
    def setUp(self):
        use_temp_settings()
        self.service = ConversationService()
        self.service.submit_intake("maria", GOOD_FORM)
        self.service.accept_consent("maria")

    def test_sarah_opens_the_check_in_with_the_intake_and_asks_about_changes(self):
        from pillway.ui.patient.check_in_popup import check_in_needed
        self.assertTrue(check_in_needed(self.service.store.load("maria")))
        self.assertTrue(self.service.start_check_in("maria"))
        record = self.service.store.load("maria")
        first = record["messages"][-1]["text"]
        self.assertIn("Is now a good time?", first)    # she asks first, never straight into questions
        self.assertEqual(first.count("?"), 1)
        self.assertNotIn("148/94", first)
        self.assertEqual(record["conversation"]["stage"], "ready")
        self.assertFalse(self.service.start_check_in("maria"))   # never twice
        record = self.service.handle_message("maria", "sure, go ahead")
        reply = record["messages"][-1]["text"]
        self.assertIn("148/94", reply)                 # from her questionnaire
        self.assertIn("Has anything changed", reply)
        self.assertEqual(record["conversation"]["stage"], "changes")

    def test_not_now_means_no_pressure(self):
        self.service.start_check_in("maria")
        for said in ("not right now", "no", "maybe later, I'm busy"):
            record = self.service.handle_message("maria", said)
            self.assertEqual(record["conversation"]["stage"], "ready", said)
            self.assertNotIn("?", record["messages"][-1]["text"].split("\n\n")[-1].rstrip("?"), said)
            self.assertEqual(record["conversation"]["answers"], {})

    def test_intake_results_decide_which_questions_matter_most(self):
        record = self.service.store.load("maria")
        priority = intake.priority_questions(record)
        self.assertIn("blood_pressure", priority)
        self.assertIn("smoking", priority)
        self.assertEqual(self.service._checklist(record)["priority_from_intake"], priority)

    def test_the_ai_can_only_pick_recommendations_from_pillways_list(self):
        from pillway.core import care_plan
        record = self.service.store.load("maria")
        ai_plan = {"smart_goals": [{"en": "Walk 15 minutes after lunch, 5 days a week, for 4 weeks.", "fr": "Marchez."}],
                   "values": [{"id": "a1c_target", "value": "7.5", "reason": "newly diagnosed, start gently"},
                              {"id": "made_up_line", "value": "9", "reason": "x"}],
                   "recommendations": ["dietitian", "buy_supplements"], "barrier_plans": []}
        plan = care_plan.build_draft(record, ai_plan, "ai")
        ids = [l["id"] for s in plan["sections"] for l in s["lines"]]
        self.assertIn("rec_dietitian", ids)
        self.assertNotIn("rec_buy_supplements", ids)
        self.assertNotIn("made_up_line", ids)
        a1c = care_plan.find_line(plan, "a1c_target")
        self.assertEqual((a1c["value"], a1c["ai"], a1c["confirmed"]), ("7.5", True, False))
        self.assertIn("rec_quit_smoking", ids)          # she's thinking about quitting (rules)
        self.assertTrue(care_plan.find_line(plan, "goal_0")["ai"])


class VoiceCutOffTests(unittest.TestCase):
    def test_a_second_reply_waits_instead_of_cutting_the_first_off(self):
        first = {"role": "sarah", "id": "r1", "text": "First reply. It has two sentences."}
        second = {"role": "sarah", "id": "r2", "text": "Second reply."}
        app = call_app()
        lines = [first]
        app.call_caption_lines = lambda: lines
        app._speak_on_call = lambda text, ids=(): PillwayApp._speak_on_call(app, text, ids)
        with patch("pillway.ui.patient.call_audio.speak") as speak:
            PillwayApp._speak_new_replies(app)
            lines.append(second)
            PillwayApp._speak_new_replies(app)        # arrives while she's still talking
            self.assertEqual(speak.call_count, 1)    # the first one is NOT interrupted
            speak.call_args.kwargs["on_done"]()       # first one finished
            PillwayApp._speak_new_replies(app)
        self.assertEqual(speak.call_count, 2)
        self.assertEqual(speak.call_args.args[0], "Second reply.")

    def test_windows_player_waits_for_the_real_end_of_a_clip(self):
        from pillway.voice.natural_voice import finished_playing
        self.assertFalse(finished_playing("stopped", 0, 4000, 0.1))      # still loading: not finished
        self.assertTrue(finished_playing("stopped", 3950, 4000, 4.0))    # reached the end
        self.assertTrue(finished_playing("stopped", 0, 4000, 7.0))       # stuck: give up
        self.assertFalse(finished_playing("playing", 1000, 4000, 1.0))

    def test_if_the_rest_cant_be_voiced_the_same_voice_retries_only_the_rest(self):
        import threading
        from pillway.voice import natural_voice, tts
        said, done = [], threading.Event()

        def flaky_microsoft(text, lang, generation):
            said.append(text)
            if len(said) == 1:      # the first part plays, then the voice service hiccups
                raise natural_voice.Unfinished("the rest of the reply", "hiccup")
        computer = Mock()
        with patch.dict(tts.VOICES, {"microsoft": flaky_microsoft, "computer": computer}):
            tts.speak("First part. The rest of the reply", "en", voice="microsoft", on_done=done.set)
            done.wait(5)
        self.assertEqual(said, ["First part. The rest of the reply", "the rest of the reply"])
        computer.assert_not_called()        # never a different voice


class FillerTests(unittest.TestCase):
    def test_a_slow_reply_gets_a_short_filler_once_and_then_the_reply(self):
        app = call_app()
        app.patient_id = "maria"
        app.service = SimpleNamespace(busy={"maria"})
        app.call_caption_lines = lambda: lines
        lines = []
        app._speak_on_call = lambda text, ids=(): PillwayApp._speak_on_call(app, text, ids)
        app.call_state["waiting_since"] = time.monotonic() - 5      # 5 s and still no reply
        with patch("pillway.ui.patient.call_audio.speak") as speak:
            PillwayApp._maybe_say_filler(app)
            PillwayApp._maybe_say_filler(app)                       # never twice for one reply
            self.assertEqual(speak.call_count, 1)
            self.assertIn("moment", speak.call_args.args[0])
            lines.append({"role": "sarah", "id": "r1", "text": "Here's my answer."})
            PillwayApp._speak_new_replies(app)
            # BUG FIX (robot call, Dec 10): the reply cut "One moment, let me think." to "One moment, l-",
            # then its own voice took 4.6 s more: half a phrase and silence. The filler finishes first.
            self.assertEqual(speak.call_count, 1)
            app.call_state.update(sarah_speaking=False, speaking_filler=False)   # the filler is done
            PillwayApp._speak_new_replies(app)
        self.assertEqual(speak.call_count, 2)
        self.assertEqual(speak.call_args.args[0], "Here's my answer.")

    def test_the_old_takeover_can_be_switched_back_on(self):
        app = call_app()
        app.patient_id = "maria"
        app.service = SimpleNamespace(busy={"maria"})
        lines = []
        app.call_caption_lines = lambda: lines
        app._speak_on_call = lambda text, ids=(): PillwayApp._speak_on_call(app, text, ids)
        app.call_state["waiting_since"] = time.monotonic() - 5
        with patch.object(get_settings().call, "filler_finishes_before_reply", False, create=True),                 patch("pillway.ui.patient.call_audio.speak") as speak:
            PillwayApp._maybe_say_filler(app)
            lines.append({"role": "sarah", "id": "r1", "text": "Here's my answer."})
            PillwayApp._speak_new_replies(app)          # takes over from the filler at once
        self.assertEqual(speak.call_count, 2)

    def test_a_quick_reply_gets_no_filler(self):
        app = call_app()
        app.patient_id, app.service = "maria", SimpleNamespace(busy={"maria"})
        app.call_state["waiting_since"] = time.monotonic() - 1.9   # a normal reply time: no filler
        with patch("pillway.ui.patient.call_audio.speak") as speak:
            PillwayApp._maybe_say_filler(app)
        speak.assert_not_called()


class KeyLookupTests(unittest.TestCase):
    def test_the_key_saved_in_the_app_wins_and_wrong_company_keys_are_skipped(self):
        import tempfile
        from pathlib import Path
        from config import load_settings
        root = Path(tempfile.mkdtemp())
        (root / ".gitignore").write_text("pillway_config.local.toml\n")
        (root / "pillway_config.toml").write_text('[ai]\nprovider = "deepseek"\n')
        (root / "pillway_config.local.toml").write_text('[ai]\napi_key = " sk-fromtheapp1234 "\n')
        settings = load_settings(root, env={"DEEPSEEK_API_KEY": "sk-oldoldold9999"})
        self.assertEqual(settings.api_key, "sk-fromtheapp1234")        # spaces cleaned, app key wins
        self.assertTrue(any("NOT used" in w for w in settings.warnings))
        (root / "pillway_config.local.toml").write_text('[ai]\napi_key = "AIzaOLDGEMINIKEY"\n')
        settings = load_settings(root, env={"DEEPSEEK_API_KEY": "Bearer sk-rightkey5678"})
        self.assertEqual(settings.api_key, "sk-rightkey5678")          # the Gemini key is skipped


class FastVoiceTests(unittest.TestCase):
    def test_the_ai_reply_is_voiced_early_and_still_matches_after_lines_are_added(self):
        from pillway.voice import natural_voice
        ai_reply = "Thanks, I've noted 142/90 at 8 am. How many minutes did you walk last week?"
        final = ai_reply + "\n\nI've shared this with your pharmacist so they can keep an eye on it."
        self.assertEqual(natural_voice.chunks_for(final)[0], natural_voice.chunks_for(ai_reply)[0])
        self.assertEqual(len(natural_voice.chunks_for(ai_reply)), 1)      # one smooth piece

    def test_a_stalled_voice_request_is_raced_by_a_second_one(self):
        from pillway.voice import natural_voice
        calls = []

        def fake(text, lang):
            calls.append(time.monotonic())
            if len(calls) == 1:
                time.sleep(3)                      # the first request stalls
                return "slow.mp3"
            return "fast.mp3"
        with patch.object(natural_voice, "HEDGE_AFTER", 0.2), patch.object(natural_voice, "synthesize", fake):
            started = time.monotonic()
            result = natural_voice.synthesize_fast("Hello", "en")
        self.assertEqual(result, "fast.mp3")
        self.assertLess(time.monotonic() - started, 1.5)

    def test_the_call_picks_up_a_saved_reply_on_the_next_tick(self):
        app = call_app()
        app.patient_id = "maria"
        app.store = SimpleNamespace(load=Mock(return_value={"messages": ["new"]}))
        app.record = {"messages": []}
        app.call_state["reply_ready"] = True
        PillwayApp._tick_call(app)
        self.assertEqual(app.record, {"messages": ["new"]})


class ConditionTailoringTests(unittest.TestCase):
    """Pillway's program: diabetes and high blood pressure. Questions and plan fit the patient."""

    def setUp(self):
        use_temp_settings()
        self.service = ConversationService()

    def _blank_patient(self, conditions):
        def change(record):
            record["profile"]["conditions"] = []
            record["medications"] = []
        self.service.store.update("maria", change)
        record, errors = self.service.submit_intake("maria", {**GOOD_FORM, "conditions": conditions})
        self.assertEqual(errors, {})
        return record

    def test_high_blood_pressure_only_skips_the_diabetes_questions(self):
        from pillway.core.conversation_flow import question_list
        record = self._blank_patient(["hypertension"])
        ids = [q["id"] for q in question_list(record)]
        self.assertIn("salt", ids)
        self.assertIn("blood_pressure", ids)
        for diabetes_only in ("blood_sugar", "feet", "eyes"):
            self.assertNotIn(diabetes_only, ids)

    def test_diabetes_gets_feet_and_eyes_and_unknown_gets_everything(self):
        from pillway.core.conversation_flow import question_list
        record = self._blank_patient(["type2"])
        ids = [q["id"] for q in question_list(record)]
        self.assertTrue({"feet", "eyes", "blood_sugar"} <= set(ids))
        self.assertNotIn("salt", ids)
        record = self._blank_patient(["unsure"])
        ids = [q["id"] for q in question_list(record)]
        self.assertTrue({"feet", "salt"} <= set(ids))

    def test_the_conditions_question_is_required_on_the_screen(self):
        _, errors = intake.validate({**GOOD_FORM, "conditions": []})
        self.assertIn("conditions", errors)

    def test_gestational_diabetes_a1c_is_left_for_the_pharmacist_even_if_the_ai_suggests_one(self):
        from pillway.core import care_plan
        record = self._blank_patient(["gestational"])
        plan = care_plan.build_draft(record, {"values": [{"id": "a1c_target", "value": "7.0", "reason": "x"}]}, "ai")
        a1c = care_plan.find_line(plan, "a1c_target")
        self.assertEqual(a1c["value"], "")
        self.assertIn(a1c, care_plan.blanks_to_fill(plan))


class AlwaysDraftedTests(unittest.TestCase):
    def test_leaving_after_the_key_questions_still_drafts_the_plan_for_the_pharmacist(self):
        use_temp_settings()
        service = ConversationService()
        service.submit_intake("maria", GOOD_FORM)
        service.accept_consent("maria")
        session = service.start_session("maria", "CHAT")
        service.start_check_in("maria")

        def answered(record):   # the patient answered their main concerns and goal, then closed the chat
            record["conversation"]["stage"] = "questions"
            for qid, value in (("concerns", "what to eat"), ("goal", "walk more")):
                record["conversation"]["answers"][qid] = {"value": value, "text": value, "time": "now"}
        service.store.update("maria", answered)
        self.assertTrue(service.check_in_ready_for_plan(service.store.load("maria")))
        service.end_session("maria", session)
        for _ in range(50):
            if service.store.load("maria").get("care_plan"):
                break
            time.sleep(0.05)
        record = service.store.load("maria")
        self.assertEqual(record["care_plan"]["status"], "draft")      # waiting on the pharmacist dashboard
        self.assertEqual(record["conversation"]["stage"], "done")

    def test_leaving_before_the_key_questions_drafts_nothing(self):
        use_temp_settings()
        service = ConversationService()
        service.submit_intake("maria", GOOD_FORM)
        service.accept_consent("maria")
        service.start_check_in("maria")
        self.assertFalse(service.check_in_ready_for_plan(service.store.load("maria")))


class VoiceLockTests(unittest.TestCase):
    """Priority 1: Sarah's voice must never change accent or gender during a call."""

    def test_ten_calls_with_a_failing_voice_never_switch_to_another_voice(self):
        import threading
        from pillway.voice import tts
        used = []

        def make(name, fail_every=0):
            calls = {"n": 0}

            def engine(text, lang, generation):
                calls["n"] += 1
                used.append(name)
                if fail_every and calls["n"] % fail_every == 0:
                    raise RuntimeError("slow voice service")
            return engine
        voices = {"deepseek": make("deepseek", fail_every=3), "microsoft": make("microsoft"),
                  "computer": make("computer"), "pyttsx3": make("pyttsx3")}
        with patch.dict(tts.VOICES, voices):
            for _call in range(10):                       # 10 calls x 6 replies, the voice fails now and then
                for reply in range(6):
                    done = threading.Event()
                    tts.speak(f"Reply {reply}.", "en", voice="deepseek", on_done=done.set)
                    done.wait(5)
        self.assertEqual(set(used), {"deepseek"})          # not once Microsoft's or the computer's voice

    def test_the_call_locks_one_voice_and_uses_it_for_every_reply(self):
        app = call_app()
        app.call_caption_lines = lambda: []
        with patch("pillway.voice.tts.usable_voices", return_value=["microsoft", "computer"]), \
                patch("pillway.ui.patient.call_audio.speak") as speak:
            PillwayApp._speak_on_call(app, "Hello.")
            speak.call_args.kwargs["on_done"]()
            PillwayApp._speak_on_call(app, "Second reply.")
        self.assertEqual([c.kwargs["voice"] for c in speak.call_args_list], ["microsoft", "microsoft"])

    def test_choose_voice_skips_a_voice_that_does_not_work_right_now(self):
        from pillway.voice import tts
        with patch("pillway.voice.tts.usable_voices", return_value=["deepseek", "microsoft"]):
            self.assertEqual(tts.choose_voice("en", check=lambda name: name == "microsoft"), "microsoft")


class JudgeFeedbackTests(unittest.TestCase):
    """Fixes from the judges' and team's feedback (V2)."""

    def setUp(self):
        use_temp_settings()
        self.service = ConversationService()
        self.service.submit_intake("maria", GOOD_FORM)
        self.service.accept_consent("maria")
        self.service.start_check_in("maria")

    def test_my_head_hurts_is_not_flagged_at_once_sarah_asks_first(self):
        record = self.service.handle_message("maria", "my head hurts")
        self.assertEqual([f for f in record["flags"] if f["status"] == "open"], [])
        self.assertTrue(record["conversation"].get("symptom_check"))
        self.assertIn("1 to 10", record["messages"][-1]["text"])

    def test_a_serious_answer_to_the_follow_up_is_flagged(self):
        self.service.handle_message("maria", "my head hurts")
        record = self.service.handle_message("maria", "it's 8/10 and getting worse since yesterday")
        self.assertTrue([f for f in record["flags"] if f["status"] == "open"])

    def test_a_mild_answer_is_only_noted(self):
        self.service.handle_message("maria", "my head hurts")
        record = self.service.handle_message("maria", "about a 3, it's a bit better now")
        self.assertEqual([f for f in record["flags"] if f["status"] == "open"], [])
        self.assertTrue(any("headache" in u["text"].lower() or "symptom" in u["text"].lower()
                            for u in record["summary_updates"]))

    def test_saying_it_is_urgent_flags_at_once(self):
        record = self.service.handle_message("maria", "my head hurts really bad, it's the worst ever")
        self.assertTrue([f for f in record["flags"] if f["status"] == "open"])

    def test_an_emergency_gets_911_and_the_pharmacist_sees_it(self):
        record = self.service.handle_message("maria", "I have chest pain")
        self.assertIn("911", record["messages"][-1]["text"])
        self.assertEqual([(f["topic"], f["tier"]) for f in record["flags"]], [("chest pain", 1)])
        self.assertIn("911", record["flags"][0]["ai_reason"])
        self.assertTrue(record["emergency_log"])

    def test_a_foot_sore_still_reaches_the_pharmacist_at_once(self):
        record = self.service.handle_message("maria", "I have a sore on my foot that won't heal")
        self.assertTrue([f for f in record["flags"] if f["tier"] == 1])     # Pillway's brief

    def test_answering_no_to_everything_gets_no_care_plan(self):
        def all_no(record):
            record["conversation"]["stage"] = "wrap_up"
            for qid in ("diet", "feet", "blood_sugar", "activity", "barriers", "concerns", "goal"):
                record["conversation"]["answers"][qid] = {"value": "no", "text": "no", "time": "now"}
        self.service.store.update("maria", all_no)
        record = self.service.make_care_plan("maria")
        self.assertIsNone(record["care_plan"])
        self.assertIn("pharmacist to give you a call", record["messages"][-1]["text"])
        self.assertTrue(any("almost everything" in r["reason"] for r in record["pharmacist_requests"]))


class TaskTests(unittest.TestCase):
    def _plan_for(self, answers, ai_plan=None):
        from pillway.core import care_plan, tasks
        use_temp_settings()
        service = ConversationService()
        record, _ = service.submit_intake("maria", {**GOOD_FORM, "conditions": ["type2", "hypertension"]})
        for qid, text in answers.items():
            record["conversation"]["answers"][qid] = {"value": text, "text": text, "time": "now"}
        record["care_plan"] = care_plan.build_draft(record, ai_plan or {}, "ai")
        return tasks.generate(record)

    def test_tasks_follow_what_was_said_not_a_fixed_schedule(self):
        early = self._plan_for({"blood_pressure": "142/90 at 6 am", "blood_sugar": "6.8 at 6:30 am"})
        late = self._plan_for({"blood_pressure": "135/85 at 9 pm", "blood_sugar": "7.2 before breakfast"})
        times = lambda ts, word: next(f"{t['time']} {t['ampm']}" for t in ts if word in t["label_en"])
        self.assertEqual(times(early, "blood pressure"), "6:00 AM")
        self.assertEqual(times(late, "blood pressure"), "9:00 PM")
        self.assertEqual(times(early, "blood sugar"), "6:30 AM")
        self.assertNotEqual([(t["time"], t["ampm"]) for t in early], [(t["time"], t["ampm"]) for t in late])

    def test_goals_become_tasks_at_the_time_they_name(self):
        ts = self._plan_for({}, {"smart_goals": [{"en": "Walk 15 minutes after lunch, 5 days a week, for 4 weeks.",
                                                  "fr": "Marchez."}]})
        walk = next(t for t in ts if t["label_en"].startswith("Walk 15 minutes"))
        self.assertEqual((walk["time"], walk["ampm"]), ("1:00", "PM"))

    def test_ai_tasks_are_used_but_never_medication(self):
        ts = self._plan_for({}, {"tasks": [{"time": "7:15 AM", "label_en": "Stretch for 5 minutes", "label_fr": "Étirez-vous"},
                                           {"time": "8:00 AM", "label_en": "Take your metformin", "label_fr": "x"},
                                           {"time": "whenever", "label_en": "Drink water", "label_fr": "x"}]})
        labels = [t["label_en"] for t in ts]
        self.assertIn("Stretch for 5 minutes", labels)
        self.assertFalse(any("metformin" in l.lower() for l in labels))
        self.assertNotIn("Drink water", labels)                        # no valid time


class HumanTextTests(unittest.TestCase):
    def test_no_em_or_en_dashes_reach_the_patient(self):
        from pillway.core.text_style import humanize
        self.assertEqual(humanize("Okay — that's a good number to know."), "Okay, that's a good number to know.")
        self.assertEqual(humanize("Aim for 6–8 hours"), "Aim for 6-8 hours")
        self.assertEqual(humanize("It's fine—really."), "It's fine, really.")
        self.assertEqual(humanize("Got it —."), "Got it.")
        self.assertNotIn("—", humanize("A — B — C"))

    def test_every_message_sarah_adds_is_cleaned(self):
        use_temp_settings()
        service = ConversationService()
        record = service.store.update("maria", lambda r: service._add_sarah(r, "Okay — and your sugar?", quick=["Yes — fine"]))
        self.assertEqual(record["messages"][-1]["text"], "Okay, and your sugar?")
        self.assertEqual(record["messages"][-1]["quick"], ["Yes, fine"])


class NoMadeUpNumbersTests(unittest.TestCase):
    def test_without_a_weight_sarah_is_told_not_to_give_grams_of_protein(self):
        use_temp_settings()
        service = ConversationService()
        record, _ = service.submit_intake("maria", {**GOOD_FORM, "weight": "", "height": ""})
        facts = service._facts(record)
        self.assertIn("Never give a number of grams", facts["protein_target_grams_per_day"])
        self.assertIn("not written yet", facts["care_plan"])
        record, _ = service.submit_intake("maria", GOOD_FORM)            # 92 kg
        self.assertTrue(service._facts(record)["protein_target_grams_per_day"].startswith("74 to 92"))


class InterruptTests(unittest.TestCase):
    """Talking over Sarah stops her at once; her own echo through the speakers does not."""

    def make(self):
        state = {"sarah_speaking": True, "sarah_audio": True, "speak_token": 1, "voice_queue": ["more"],
                 "reveal": {"ids": ["m1"], "words": 3.0, "times": {}}}
        record = {"messages": [{"id": "m1", "role": "sarah", "text": "Okay so how are your feet doing lately?"}]}
        store = SimpleNamespace(update=lambda _pid, change: change(record))
        app = SimpleNamespace(call_state=state, call_listener=FakeListener(), lang="en", patient_id="maria",
                              store=store, record=record, call_caption_lines=lambda: record["messages"])
        app.interrupt_sarah = lambda: PillwayApp.interrupt_sarah(app)
        return app

    def feed(self, app, levels, start=100.0, step=0.1):
        from pillway.ui.patient import call_audio
        for i, level in enumerate(levels):
            with patch.object(call_audio.time, "monotonic", return_value=start + i * step), \
                    patch.object(call_audio, "stop_speaking") as stop:
                PillwayApp._watch_for_interrupt(app, level)
                if stop.called:
                    return True
        return False

    def test_her_own_echo_does_not_stop_her(self):
        app = self.make()
        self.assertFalse(self.feed(app, [0.15] * 30))          # steady echo of her voice
        self.assertTrue(app.call_state["sarah_speaking"])

    def test_patient_talking_over_her_stops_her_instantly(self):
        app = self.make()
        stopped = self.feed(app, [0.15] * 6 + [0.6] * 5)
        self.assertTrue(stopped)
        state = app.call_state
        self.assertFalse(state["sarah_speaking"])
        self.assertEqual(state["voice_queue"], [])
        self.assertTrue(state["reveal"]["frozen"])            # captions keep only what she said
        self.assertTrue(app.call_listener.take_preroll)       # their first words are kept
        message = app.record["messages"][0]                    # the AI learns she was cut off, and where
        self.assertTrue(message["cut_off"])
        self.assertEqual(message["said_before_cut"], "Okay so how")

    def test_a_cough_does_not_stop_her(self):
        app = self.make()
        self.assertFalse(self.feed(app, [0.15] * 6 + [0.6] * 2 + [0.1] * 10))


class LiveWordsTests(unittest.TestCase):
    def test_unchanged_words_keep_their_fade_timing(self):
        app = SimpleNamespace(call_state={"partial": "I had", "partial_times": [1.0, 2.0]},
                              call_caption_lines=lambda: [])
        PillwayApp._set_live_words(app, "I had lentils")
        self.assertEqual(app.call_state["partial_times"], [1.0, 2.0])
        PillwayApp._set_live_words(app, "I ate lentils")
        self.assertEqual(app.call_state["partial_times"], [1.0])


class CaptionSyncTests(unittest.TestCase):
    """Sarah's caption words follow where her voice REALLY is, not a guessed speaking speed."""

    def make(self):
        lines = [{"id": "m1", "role": "sarah", "text": "Hi there Maria."},
                 {"id": "m2", "role": "sarah", "text": "How is your sugar today?"}]
        app = call_app(spoken=set(), speaker_enabled=True, voice="deepseek")
        app.lang = "en"
        app.call_caption_lines = lambda: lines
        for name in ("_reveal_add", "_shown_word_count", "_caption_span", "_speak_on_call", "_advance_reveal"):
            setattr(app, name, getattr(PillwayApp, name).__get__(app))
        return app

    def test_words_appear_as_they_are_heard_and_queued_replies_wait(self):
        app = self.make()
        with patch("pillway.ui.patient.call_audio.speak") as speak, \
                patch("pillway.ui.patient.call_audio.get_settings", return_value=SimpleNamespace(
                    call=SimpleNamespace(live_captions=True, caption_words_per_second=2.7))):
            app._reveal_add("m1")
            PillwayApp._speak_on_call(app, "Hi there Maria.", ["m1"])
            app._reveal_add("m2")                     # arrives while she is still talking: waits
            progress, done = speak.call_args.kwargs["on_progress"], speak.call_args.kwargs["on_done"]
            reveal = app.call_state["reveal"]
            now = time.monotonic()
            progress(0.4, now + 60)                   # not heard yet (still in the sound card)
            app._advance_reveal()
            self.assertLess(reveal["words"], 1)
            progress(0.4, now - 0.01)                  # "Hi there" has been heard
            app.call_state["speech_span"]["heard"].popleft()   # (drop the far-future test entry)
            app.call_state["reveal_tick"] = time.monotonic() - 1.0     # a second has passed
            app._advance_reveal()
            self.assertEqual(int(reveal["words"]), 2)
            done()
            self.assertEqual(int(reveal["words"]), 3)  # all of m1, none of m2 (not said yet)


    def test_a_whole_sentence_never_pops_up_at_once(self):
        """BUG FIX: a sound card that swallowed the audio at once made the voice say "all heard"."""
        app = self.make()
        with patch("pillway.ui.patient.call_audio.speak") as speak, \
                patch("pillway.ui.patient.call_audio.get_settings", return_value=SimpleNamespace(
                    call=SimpleNamespace(live_captions=True, caption_words_per_second=2.7,
                                         caption_max_words_per_second=5.0))):
            app._reveal_add("m1")
            PillwayApp._speak_on_call(app, "Hi there Maria.", ["m1"])
            reveal = app.call_state["reveal"]
            speak.call_args.kwargs["on_progress"](1.0, time.monotonic() - 0.01)   # "all heard" at once
            app.call_state["reveal_tick"] = time.monotonic() - 0.2
            app._advance_reveal()
            self.assertEqual(int(reveal["words"]), 1)            # one word, not the whole sentence
            app.call_state["reveal_tick"] = time.monotonic() - 0.4
            app._advance_reveal()
            self.assertEqual(int(reveal["words"]), 3)            # then the rest, at talking speed


    def test_words_wait_for_a_slow_voice_instead_of_running_ahead(self):
        """BUG FIX: if her voice took over 2 s to start (DeepSeek often takes 1-2 s, sometimes more),
        the captions gave up on it and ran at reading pace, BEFORE she said anything. They now wait
        as long as the voice itself does ([call] deepseek_voice_first_audio_seconds)."""
        app = self.make()
        with patch("pillway.ui.patient.call_audio.speak"), \
                patch("pillway.ui.patient.call_audio.get_settings", return_value=SimpleNamespace(
                    call=SimpleNamespace(live_captions=True, caption_words_per_second=2.7,
                                         deepseek_voice_first_audio_seconds=8))):
            app._reveal_add("m1")
            PillwayApp._speak_on_call(app, "Hi there Maria.", ["m1"])
            reveal = app.call_state["reveal"]
            app._advance_reveal()
            reveal["since"] = time.monotonic() - 3.0               # 3 s and still no sound
            app.call_state["reveal_tick"] = time.monotonic() - 0.5
            app._advance_reveal()
            self.assertEqual(reveal["words"], 0)                    # nothing shown before she speaks
            reveal["since"] = time.monotonic() - 9.0               # the voice gave up: read along
            app.call_state["reveal_tick"] = time.monotonic() - 0.5
            app._advance_reveal()
            self.assertGreater(reveal["words"], 0)


class YourWordsOneByOneTests(unittest.TestCase):
    """The patient's own answer appears word by word too (it used to pop up whole)."""

    def make(self, partial=""):
        app = SimpleNamespace(call_state={"partial": partial, "partial_count": 0}, lang="en")
        app.call_caption_lines = lambda: [{"id": "p1", "role": "patient", "text": "my feet are numb today"}]
        for name in ("_caption_items", "_you_words_due"):
            setattr(app, name, getattr(PillwayApp, name).__get__(app))
        return app

    def settings(self, speed=9.0):
        return patch("pillway.ui.patient.call.get_settings", return_value=SimpleNamespace(
            call=SimpleNamespace(you_caption_words_per_second=speed)))

    def words(self, app):
        return app._caption_items()[-1][1]

    def test_words_appear_one_by_one(self):
        app = self.make()
        with self.settings():
            self.assertEqual(self.words(app), ["my"])
            since, already, times = app.call_state["you_reveal"]["p1"]
            app.call_state["you_reveal"]["p1"] = (since - 0.25, already, times)
            self.assertEqual(len(self.words(app)), 3)
            app.call_state["you_reveal"]["p1"] = (since - 5, already, times)
            self.assertEqual(len(self.words(app)), 5)

    def test_words_the_preview_already_showed_stay_put(self):
        app = self.make(partial="my feet are")
        with self.settings():
            self.assertEqual(self.words(app), ["my", "feet", "are", "numb"])
            self.assertEqual(len(app.call_state["you_reveal"]["p1"][2]), 3)   # no second fade-in

    def test_zero_shows_everything_at_once(self):
        app = self.make()
        with self.settings(speed=0):
            self.assertEqual(len(self.words(app)), 5)


class DropUnsaidReplyTests(unittest.TestCase):
    """BUG FIX (from a real call log): "No." was sent, then "Not at all." - Sarah then said TWO replies
    back to back, the first already out of date. A reply she hasn't started saying is now dropped."""

    def lines(self):
        return [{"id": "p1", "role": "patient", "text": "No."},
                {"id": "r1", "role": "sarah", "text": "Alright, no lows so far."}]

    def test_a_queued_reply_is_dropped_and_the_new_words_are_sent(self):
        lines = self.lines()
        app = call_app(heard=["Not at all."], voice_queue=[("r1", "Alright, no lows so far.")],
                       spoken={"r1"}, reply_held_since=time.monotonic(), reveal={"ids": ["r1"], "words": 0})
        app.record = {"messages": lines}
        app.call_caption_lines = lambda: [m for m in lines if not m.get("unsaid")]
        PillwayApp._tick_call(app)
        app._send_call_text.assert_called_once_with("Not at all.")
        self.assertEqual(app.call_state["voice_queue"], [])           # never said
        self.assertTrue(lines[1]["unsaid"])                            # hidden from captions and the AI
        self.assertEqual(app.call_state["reveal"]["ids"], [])

    def test_new_words_wait_while_the_old_reply_is_still_being_written(self):
        app = call_app(heard=["Not at all."], reply_in_flight=time.monotonic())
        PillwayApp._tick_call(app)
        app._send_call_text.assert_not_called()
        app.call_state["reply_in_flight"] = None
        PillwayApp._tick_call(app)
        app._send_call_text.assert_called_once_with("Not at all.")

    def test_a_reply_she_is_already_saying_is_kept(self):
        lines = self.lines()
        app = call_app(heard=["Not at all."], spoken={"r1"}, voice_queue=[])
        app.record = {"messages": lines}
        app.call_caption_lines = lambda: lines
        PillwayApp._tick_call(app)
        self.assertNotIn("unsaid", lines[1])
        app._send_call_text.assert_called_once()

    def test_the_ai_never_sees_an_unsaid_reply(self):
        use_temp_settings()
        record = ConversationService().store.load("maria")
        session = record["conversation"].get("session_id") or "ses-test"
        record["conversation"]["session_id"] = session
        record["messages"] = [
            {"id": "p1", "role": "patient", "text": "No.", "session_id": session},
            {"id": "r1", "role": "sarah", "text": "Old reply", "session_id": session, "unsaid": True},
            {"id": "p2", "role": "patient", "text": "Not at all.", "session_id": session}]
        sent = [m["text"] for m in patient_context(record)["recent_messages"]]
        self.assertEqual(sent, ["No.", "Not at all."])


class CheckInAccuracyTests(unittest.TestCase):
    """The 12 questions: the patient is told up front, and "okay"/"wait what?" never counts as an answer."""

    def test_non_answers(self):
        from pillway.core.answer_parsing import is_non_answer
        for text in ("Okay.", "wait, what?", "Hmm okay", "What do you mean?", "sorry?"):
            self.assertTrue(is_non_answer(text), text)
        for text in ("No.", "Yeah, yeah.", "140 over 90", "Okay, I walk every day", "Sorry, I haven't checked"):
            self.assertFalse(is_non_answer(text), text)
        self.assertFalse(is_non_answer("How much protein should I eat?", question_back=False))

    def test_okay_is_not_saved_as_an_answer_offline(self):
        from tests.test_patient_flow import fresh_service
        service = fresh_service()
        for text in ["hi", "sure", "no changes"]:
            record = service.handle_message("maria", text)
        asked = record["conversation"]["question_index"]
        record = service.handle_message("maria", "Okay.")
        self.assertEqual(record["conversation"]["question_index"], asked)       # same question again
        self.assertEqual(record["conversation"]["answers"], {})

    def test_the_patient_is_told_how_many_questions(self):
        from tests.test_patient_flow import fresh_service
        from pillway.core.conversation_flow import question_list
        service = fresh_service()
        service.accept_consent("maria", True)
        service.start_check_in("maria")
        record = service.store.load("maria")
        first = [m["text"] for m in record["messages"] if m["role"] == "sarah"][0]
        self.assertIn(f"{len(question_list(record))} short questions", first)
        self.assertIn("Is now a good time?", first)

    def test_the_ai_knows_where_it_is(self):
        from tests.test_patient_flow import fresh_service
        service = fresh_service()
        service.accept_consent("maria", True)
        service.start_check_in("maria")
        progress = service._checklist(service.store.load("maria"))["progress"]
        self.assertEqual(progress["answered"], 0)
        self.assertGreater(progress["total"], 5)

    def test_a_cut_off_reply_reaches_the_ai_as_heard(self):
        from pillway.ai.brain import _as_heard
        text = _as_heard({"text": "Okay so how are your feet?", "cut_off": True, "said_before_cut": "Okay so"})
        self.assertTrue(text.startswith("Okay so ..."))
        self.assertIn("did NOT hear the rest", text)


class CaptionParagraphTests(unittest.TestCase):
    def test_a_new_topic_is_a_new_caption(self):
        from pillway.ui.patient.call import current_paragraph
        text = "Good to hear that.\n\nNow your feet, any sores?"
        self.assertEqual(current_paragraph(text, 4), (0, ["Good", "to", "hear", "that."]))
        self.assertEqual(current_paragraph(text, 5), (1, ["Now"]))       # first word of the new topic
        self.assertEqual(current_paragraph(text, 99)[0], 1)

    def test_dash_never_glues_two_topics(self):
        from pillway.core.text_style import humanize
        self.assertIn("\n\n", humanize("Glad to hear it —\n\nNow, your feet — any sores?"))


class OneTurnOneMessageTests(unittest.TestCase):
    """BUG FIX: "Okay... I've been feeling well" sent "Okay." on its own; the rest arrived while Sarah
    answered and was used as the patient's NEXT answer (every turn one step behind)."""

    def test_a_turn_is_sent_only_when_the_patient_stopped_and_every_word_is_written_down(self):
        app = call_app()
        app.call_listener.activity = {"speaking": True, "pending": 0}
        app.call_events.put(("final", "Okay."))
        PillwayApp._tick_call(app)
        app._send_call_text.assert_not_called()             # still talking
        app.call_listener.activity.update(speaking=False, pending=1)
        app.call_events.put(("final", "I've been feeling well."))
        PillwayApp._tick_call(app)
        app._send_call_text.assert_not_called()             # their last words are still being written down
        app.call_listener.activity["pending"] = 0
        PillwayApp._tick_call(app)
        app._send_call_text.assert_called_once_with("Okay. I've been feeling well.")

    def test_a_stuck_turn_is_still_sent_after_the_longest_wait(self):
        app = call_app(heard=["My fibre is down."], heard_since=time.monotonic() - 60)
        app.call_listener.activity = {"speaking": False, "pending": 3}
        PillwayApp._tick_call(app)
        app._send_call_text.assert_called_once_with("My fibre is down.")

    def test_sarah_waits_until_the_patient_has_finished(self):
        app = call_app(voice_queue=[("r1", "Thanks, Maria.")])
        app.call_caption_lines = lambda: []
        app._speak_on_call = Mock()
        app.call_listener.activity = {"speaking": True, "pending": 0}
        PillwayApp._speak_new_replies(app)
        app._speak_on_call.assert_not_called()
        app.call_listener.activity["speaking"] = False
        PillwayApp._speak_new_replies(app)
        app._speak_on_call.assert_called_once()

    def test_their_voice_shows_on_screen_the_moment_it_is_detected(self):
        app = call_app()
        app.call_events.put(("speech", True))
        PillwayApp._tick_call(app)
        app._set_live_words.assert_called_with("…")

    def test_muting_never_replays_what_was_said_while_muted(self):
        app = call_app()
        app.call_listener.keep_after, app.call_listener.take_preroll = 12.0, True
        app.render = Mock()
        PillwayApp.toggle_call_mute(app)
        self.assertIsNone(app.call_listener.keep_after)
        self.assertFalse(app.call_listener.take_preroll)
