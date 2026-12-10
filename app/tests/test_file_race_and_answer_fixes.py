"""Bugs found by driving the real app on Windows (Dec 2026 test run).

1. Windows file race: saving in the background while the screen re-reads the same file failed with
   "Access is denied". The message was lost, yet the toast said "Your message is saved".
2. One failed read inside the call loop stopped the call for good (no voice, no mic, no timer).
3. "Can I take Advil with my ramipril?" got "How bad is it, from 1 to 10?" glued on.
4. The AI reported a question as answered ("not answered yet, talked about sleep instead") while
   asking it again; the app saved it, and every later answer landed one question off.
"""

import json
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.helpers import use_temp_settings

use_temp_settings()

from config import get_settings  # noqa: E402
from pillway.app import PillwayApp  # noqa: E402
from pillway.core.content import advice  # noqa: E402
from pillway.storage import json_store  # noqa: E402
from pillway.storage.file_lock import FileLock  # noqa: E402
from pillway.storage.patient_store import PatientStore  # noqa: E402
from pillway.ui.live_sync import LiveSyncMixin  # noqa: E402
from tests.test_natural_conversation import FakeSDK, natural_service, talk  # noqa: E402
from tests.test_turn_taking_and_intake import call_app  # noqa: E402

DENIED = PermissionError(13, "Permission denied")


def fail_first(times, real):
    """A stand-in that raises "Access is denied" `times` times, then does the real thing."""
    calls = {"n": 0}

    def fake(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= times:
            raise PermissionError(5, "Access is denied")
        return real(*args, **kwargs)
    return fake


# ---- 1. the Windows file race -------------------------------------------------------------------

class FileRaceTests(unittest.TestCase):
    def setUp(self):
        use_temp_settings()
        self.path = Path(get_settings().storage.data_folder) / "patients" / "test.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('{"n": 0}', encoding="utf-8")

    def test_the_retry_time_is_a_setting(self):
        self.assertEqual(get_settings().storage.file_busy_retry_seconds, 2.0)

    def test_a_read_retries_while_the_file_is_being_swapped(self):
        real = Path.read_text
        with mock.patch.object(Path, "read_text", fail_first(3, real)):
            self.assertEqual(json_store.read_json(self.path), {"n": 0})

    def test_a_save_retries_while_someone_is_reading(self):
        real = os.replace
        with mock.patch.object(json_store.os, "replace", fail_first(3, real)):
            json_store.write_json(self.path, {"n": 1})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"n": 1})
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])          # no leftover temp file

    def test_it_gives_up_after_the_retry_time(self):
        get_settings().storage.file_busy_retry_seconds = 0.1
        started = time.monotonic()
        with mock.patch.object(json_store.os, "replace", side_effect=DENIED):
            with self.assertRaises(PermissionError):
                json_store.write_json(self.path, {"n": 1})
        self.assertLess(time.monotonic() - started, 1.5)

    def test_the_lock_waits_instead_of_crashing_on_a_lock_file_being_deleted(self):
        real = os.open
        with mock.patch("pillway.storage.file_lock.os.open", fail_first(2, real)):
            with FileLock(self.path):
                pass

    def test_saving_and_reading_at_the_same_time_never_fails(self):
        """The real thing: one thread saves while another reads, like the app does after "send"."""
        errors, stop = [], threading.Event()

        def saver():
            n = 0
            while not stop.is_set():
                n += 1
                try:
                    json_store.update_json(self.path, lambda data, n=n: data.update(n=n), {"n": 0})
                except Exception as error:   # noqa: BLE001 - we count every kind of failure
                    errors.append(f"save: {error!r}")
        thread = threading.Thread(target=saver)
        thread.start()
        deadline = time.monotonic() + 1.5
        reads = 0
        while time.monotonic() < deadline:
            try:
                json_store.read_json(self.path)
                reads += 1
            except Exception as error:      # noqa: BLE001
                errors.append(f"read: {error!r}")
        stop.set()
        thread.join()
        self.assertGreater(reads, 50)
        self.assertEqual(errors[:3], [])


class HonestToastTests(unittest.TestCase):
    """If Sarah fails, the toast must tell the truth: was the patient's message saved or not?"""

    def make_app(self, handle):
        use_temp_settings()
        store = PatientStore()
        store.reset_demo()
        app = SimpleNamespace(
            role="patient", chat_entry=None, chat_placeholder="Type a message", chat_draft="",
            chat_focus_requested=False, patient_id="maria", store=store, render=lambda: None,
            service=SimpleNamespace(busy=set(), handle_message=handle), lang="en",
            t=lambda key: key, _background_errors=[], _background_done=False, _unsent_chat=[])
        app.run_in_background = lambda work, friendly: LiveSyncMixin.run_in_background(app, work, friendly)
        return app

    def send_and_wait(self, app, text):
        PillwayApp.send_chat_message(app, text=text)
        deadline = time.monotonic() + 5
        while not app._background_done and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_message_not_saved_says_so_and_comes_back_to_the_box(self):
        def handle(patient_id, message, channel):
            raise PermissionError(5, "Access is denied")
        app = self.make_app(handle)
        self.send_and_wait(app, "on the bottom of my right foot")
        self.assertEqual(app._background_errors, ["chat.send_failed"])
        self.assertEqual(app._unsent_chat, ["on the bottom of my right foot"])

    def test_message_saved_but_no_reply_says_it_is_saved(self):
        def handle(patient_id, message, channel):
            app.store.update(patient_id, lambda r: r["messages"].append(
                {"id": "msg-test", "role": "patient", "text": message, "time": "2026-12-09T10:00:00-05:00"}))
            raise TimeoutError("the AI is slow")
        app = self.make_app(handle)
        self.send_and_wait(app, "on the bottom of my right foot")
        self.assertEqual(app._background_errors, ["chat.reply_failed"])
        self.assertEqual(app._unsent_chat, [])

    def test_the_unsent_words_are_put_back_in_the_message_box(self):
        class Entry:
            def __init__(self, text):
                self.value = text
            def get(self):
                return self.value
            def delete(self, *_):
                self.value = ""
            def insert(self, _index, text):
                self.value = text + self.value
            def configure(self, **_):
                pass
            def winfo_exists(self):
                return True
        app = SimpleNamespace(chat_entry=Entry("Type a message"), chat_placeholder="Type a message",
                              chat_draft="", _unsent_chat=["on the bottom of my right foot"])
        PillwayApp.restore_unsent_chat(app)
        self.assertEqual(app.chat_entry.get(), "on the bottom of my right foot")
        self.assertEqual(app.chat_draft, "on the bottom of my right foot")
        self.assertEqual(app._unsent_chat, [])

    def test_the_messages_exist_in_english_and_french(self):
        strings = json.loads((Path(get_settings().path("data/french_strings.json"))).read_text(encoding="utf-8"))
        for key in ("chat.send_failed", "chat.reply_failed"):
            self.assertTrue(strings["strings"][key]["en"] and strings["strings"][key]["fr"], key)


# ---- 2. the call loop survives a failed step -----------------------------------------------------

class CallLoopSurvivesTests(unittest.TestCase):
    def test_a_failed_read_does_not_stop_the_call(self):
        app = call_app(reply_ready=True)
        app.store = SimpleNamespace(load=mock.Mock(side_effect=PermissionError(13, "Permission denied")))
        app.patient_id, app.render = "maria", mock.Mock()
        PillwayApp._tick_call(app)               # must not raise, and must come back next tick
        from pillway.ui.patient.call_audio import call_tick_ms
        app.after.assert_called_with(call_tick_ms(), app._tick_call)
        self.assertTrue(app.call_state.get("reply_ready"))    # the new reply is picked up next time

    def test_a_closed_call_is_not_restarted(self):
        app = call_app()
        app._speak_new_replies = mock.Mock(side_effect=lambda: setattr(app, "call_open", False))
        PillwayApp._tick_call(app)
        app.after.assert_not_called()


# ---- 3. a medication question is not a symptom -----------------------------------------------------

class FlagSDK(FakeSDK):
    """The AI's second safety check calls the message a (non-urgent) concern."""
    def __init__(self, conversation, flag):
        super().__init__(conversation)
        self.flag = json.dumps(flag)

    def generate_content(self, model, contents, config):
        if "second safety check" in config["system_instruction"]:
            self.calls.append({"system": config["system_instruction"], "contents": contents})
            return SimpleNamespace(text=self.flag)
        return super().generate_content(model, contents, config)


MED_CONCERN = {"is_concern": True, "tier": 2, "topic": "possible medication side effects",
               "reason": "Ibuprofen with ramipril can affect the kidneys.", "ask_next": ""}


class MedicationQuestionTests(unittest.TestCase):
    def test_a_medication_question_gets_no_how_bad_question(self):
        sdk = FlagSDK([talk("Good question. Ibuprofen like Advil can affect blood pressure and the kidneys "
                            "with a medicine like ramipril, so it's worth checking first.",
                            medication_question=True)], MED_CONCERN)
        service = natural_service(sdk)
        record = service.handle_message("maria", "Quick question, can I take Advil with my ramipril?")
        reply = record["messages"][-1]["text"]
        self.assertNotIn(advice("symptom_followup_ask", "en"), reply)
        self.assertNotIn("symptom_check", record["conversation"])
        self.assertTrue(any(r["reason"].startswith("Medication question") for r in record["pharmacist_requests"]))

    def test_same_when_the_ai_reply_fails_and_the_backup_path_answers(self):
        sdk = FlagSDK([json.dumps({"reply": ""})], MED_CONCERN)          # the AI gave no usable reply
        service = natural_service(sdk)
        record = service.handle_message("maria", "Quick question, can I take Advil with my ramipril?")
        self.assertNotIn(advice("symptom_followup_ask", "en"), record["messages"][-1]["text"])
        self.assertNotIn("symptom_check", record["conversation"])

    def test_a_symptom_inside_a_medication_question_is_still_followed_up(self):
        sdk = FlagSDK([talk("Sorry your foot hurts. Advil isn't always the best fit with ramipril, so let's "
                            "check with your pharmacist.", medication_question=True)],
                      dict(MED_CONCERN, topic="foot pain"))
        service = natural_service(sdk)
        record = service.handle_message("maria", "my foot hurts, can I take Advil for it?")
        self.assertIn("symptom_check", record["conversation"])


# ---- 4. an answer the AI is still asking for is not saved ------------------------------------------

class StillAskingTests(unittest.TestCase):
    def ask_diet_then(self, said, **ai):
        sdk = FakeSDK([
            talk("Nothing new, got it. How do you feel about what you eat day to day?",
                 answered=[{"id": "changes", "value": "no"}], asking="diet"),
            talk("Six hours is short, no wonder you're tired. So, food: how's that been going?", **ai),
        ])
        service = natural_service(sdk)
        service.handle_message("maria", "nope nothing new")
        return service.handle_message("maria", said)

    def test_reported_answered_but_asked_again_stays_open(self):
        record = self.ask_diet_then("I sleep about six hours, a bit tired",
                                    answered=[{"id": "diet", "value": "sleeps six hours"}], asking="diet")
        self.assertNotIn("diet", record["conversation"]["answers"])
        self.assertEqual(record["conversation"]["question_index"], 0)

    def test_a_value_that_says_not_answered_is_not_saved(self):
        for value in ("not answered yet, talked about sleep instead", "pas encore répondu, a parlé du sommeil",
                      "no clear salt answer; described diet as mostly pasta and bread"):   # from the re-run
            with self.subTest(value=value):
                record = self.ask_diet_then("I sleep about six hours, a bit tired",
                                            answered=[{"id": "diet", "value": value}])
                self.assertNotIn("diet", record["conversation"]["answers"])   # and no safety net either

    def test_a_real_answer_still_counts(self):
        record = self.ask_diet_then("mostly pasta and bread",
                                    answered=[{"id": "diet", "value": "mostly pasta and bread"}],
                                    asking="protein_limit")
        self.assertEqual(record["conversation"]["answers"]["diet"]["text"], "mostly pasta and bread")


# ---- 5. an urgent message is only an answer to a question about the same thing -----------------

class UrgentMessageAnswerTests(unittest.TestCase):
    """From the re-run: during "has a doctor told you to limit protein?" the patient said "oh and
    actually I have a sore on my foot that won't heal". The urgent path saved it as the protein
    answer "yes", which tells Sarah a doctor limited protein (so no protein advice)."""

    def at_question(self, question_id, demo=False):
        from pillway.core.conversation_flow import question_list
        if demo:
            from pillway.core.conversation_service import ConversationService
            use_temp_settings(demo_mode=True)
            service = ConversationService()
            service.accept_consent("maria")
            service.handle_message("maria", "hi")
        else:
            service = natural_service(FakeSDK([]))
        ids = [q["id"] for q in question_list(service.store.load("maria"))]

        def go(record):
            convo = record["conversation"]
            convo.update(stage="questions", question_index=ids.index(question_id), last_asking=question_id)
            for earlier in ids[:ids.index(question_id)]:
                convo["answers"][earlier] = {"value": "ok", "text": "ok", "time": "2026-12-09T10:00:00-05:00"}
        service.store.update("maria", go)
        return service

    def test_a_foot_sore_is_not_the_protein_answer(self):
        for demo in (False, True):
            with self.subTest(demo=demo):
                service = self.at_question("protein_limit", demo)
                record = service.handle_message("maria", "oh and actually I have a sore on my foot that won't heal")
                convo = record["conversation"]
                self.assertNotIn("protein_limit", convo["answers"])
                self.assertFalse(any("limit protein" in r["reason"] for r in record["pharmacist_requests"]))
                if demo:
                    self.assertEqual(convo["stage"], "questions")
                else:   # audit S4: with the AI, the check-in waits after something urgent; a yes resumes it here
                    self.assertEqual((convo["stage"], convo.get("ready_resume")), ("ready", "questions"))
                self.assertEqual(convo["pending_flag_followup"]["resume"]["id"], "protein_limit")   # asked again later
                self.assertTrue(any(f["tier"] == 1 for f in record["flags"]))                      # still urgent

    def test_a_foot_sore_still_answers_the_feet_question(self):
        service = self.at_question("feet")
        record = service.handle_message("maria", "I have a sore on my foot that won't heal")
        self.assertIn("feet", record["conversation"]["answers"])

    def test_a_dangerous_sugar_reading_still_answers_the_sugar_question(self):
        service = self.at_question("blood_sugar")
        record = service.handle_message("maria", "my sugar was 2.8 this morning and I felt shaky")
        self.assertIn("blood_sugar", record["conversation"]["answers"])

    def test_anything_urgent_answers_what_worries_you_most(self):
        service = self.at_question("concerns")
        record = service.handle_message("maria", "I have a sore on my foot that won't heal")
        self.assertIn("concerns", record["conversation"]["answers"])

    def test_every_question_lists_what_urgent_topics_answer_it(self):
        from pillway.core.content import load
        from pillway.core.safety_rules import load_buzzwords
        topics = {rule["topic"] for tier in ("tier1", "tier2") for rule in load_buzzwords()[tier]}
        kinds = {"blood sugar", "blood pressure"}
        for question in load("questions")["questions"]:
            for topic in question.get("answered_by_alerts", []):
                self.assertIn(topic, topics | kinds | {"*"}, f"{question['id']}: unknown topic {topic!r}")


if __name__ == "__main__":
    unittest.main()
