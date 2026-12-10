"""Bugs found in the Dec 10 audit (docs/audit-2026-12-10.md, B1-B5)."""
import tkinter as tk
import unittest
from types import SimpleNamespace

from tests.helpers import use_temp_settings


class BlankMessageTests(unittest.TestCase):
    """B1: a blank message (spaces only) from voice typing or a quick reply left "Sarah is
    responding" on forever, and every message after it was ignored until a restart."""

    def setUp(self):
        from pillway.core.conversation_service import ConversationService
        use_temp_settings()
        self.service = ConversationService()
        self.service.accept_consent("maria")

    def test_a_blank_message_does_not_leave_her_busy(self):
        self.service.busy.add("maria")              # the window marks her busy before sending
        self.assertIsNone(self.service.handle_message("maria", "   "))
        self.assertNotIn("maria", self.service.busy)

    def test_the_window_never_sends_a_blank_message(self):
        from pillway.ui.patient.chat_actions import ChatActionsMixin
        sent = []
        window = SimpleNamespace(role="patient", chat_entry=None, chat_placeholder="Type a message",
                                 patient_id="maria", service=SimpleNamespace(busy=set()),
                                 run_in_background=lambda *a: sent.append(a))
        ChatActionsMixin.send_chat_message(window, text="   ")
        self.assertEqual(sent, [])
        self.assertEqual(window.service.busy, set())


class FakeCanvas:
    """Just enough of a Tk canvas: the switch's track is drawn as a picture (no "fill")."""
    def __init__(self):
        self.moves = []

    def find_withtag(self, tag):
        return (1,)

    def bbox(self, tag):
        return (0, 0, 40, 20) if tag.endswith("track") else (0, 0, 20, 20)

    def itemcget(self, item, option):
        raise tk.TclError('unknown option "-fill"')

    def move(self, *args):
        self.moves.append(args)

    def itemconfigure(self, *args, **kwargs):
        pass


class TaskSwitchTests(unittest.TestCase):
    """B2 (owner's log, Dec 9): ticking a task crashed the switch animation with
    'unknown option "-fill"'. The tick was saved but the switch didn't move."""

    def test_flipping_a_task_animates_without_crashing(self):
        from pillway.ui.patient.tasks import TasksMixin
        use_temp_settings()
        colours = []
        window = SimpleNamespace(
            tasks=[["8:00", "AM", "Walk", False]], task_ids=[], c=FakeCanvas(), _task_toggle_jobs={},
            after=lambda ms, job: None, after_cancel=lambda job: None, render=lambda: None,
            recolor=lambda tag, fill: colours.append(fill), _blend_color=lambda start, end, amount: end)
        TasksMixin.flip_task(window, 0)
        self.assertTrue(window.tasks[0][3])
        self.assertTrue(window.c.moves)          # the knob started moving
        self.assertTrue(colours)


class CallWordsTests(unittest.TestCase):
    """B3: "um" threw away Sarah's ready answer. B4: "sorry wait, I meant 8.7", said softly while
    she talked, was dropped. B5: hanging up while the patient's words were still being written
    down lost them (never saved, never answered)."""

    def setUp(self):
        use_temp_settings()

    def test_um_is_only_a_filler(self):
        from pillway.ui.patient.call_audio import only_filler
        for text in ("um", "Um...", "mm-hmm", "uh, hmm"):
            self.assertTrue(only_filler(text), text)
        for text in ("um, actually 8.7", "wait", "no", "okay"):
            self.assertFalse(only_filler(text), text)

    def test_her_own_voice_coming_back_is_echo(self):
        from pillway.ui.patient.call_audio import is_echo
        said = ["Thanks for that. Your fasting sugar of 7.8 is a bit above target, so let's keep an eye on it."]
        self.assertTrue(is_echo("your fasting sugar of 7.8 is a bit above", said))
        self.assertFalse(is_echo("sorry wait, I meant 8.7", said))
        self.assertTrue(is_echo("", said))

    def test_words_left_at_hang_up_are_collected(self):
        import queue
        from pillway.ui.patient.call_audio import unsent_words
        events = queue.Queue()
        for event in (("level", 0.3), ("final", "they tingle at night"), ("partial", "and")):
            events.put(event)
        state = {"heard": ["I have a question about my feet"]}
        self.assertEqual(unsent_words(state, events),
                         ["I have a question about my feet", "they tingle at night"])

    def test_words_left_at_hang_up_reach_sarah(self):
        import queue
        from pillway.ui.patient.call_audio import send_words_after_hang_up
        sent = []
        events = queue.Queue()
        events.put(("final", "they tingle at night"))
        listener = SimpleNamespace(activity={"speaking": False, "pending": 0})
        service = SimpleNamespace(busy=set(), handle_message=lambda pid, text, channel: sent.append((pid, text, channel)))
        send_words_after_hang_up(service, "maria", {"heard": ["my feet"]}, events, listener, wait=False)
        self.assertEqual(sent, [("maria", "my feet they tingle at night", "call")])

    def test_nothing_is_sent_when_muted(self):
        import queue
        from pillway.ui.patient.call_audio import send_words_after_hang_up
        sent = []
        service = SimpleNamespace(busy=set(), handle_message=lambda *a: sent.append(a))
        send_words_after_hang_up(service, "maria", {"heard": ["psst"], "muted": True}, queue.Queue(), None, wait=False)
        self.assertEqual(sent, [])


class SaidOverSarahTests(unittest.TestCase):
    """B4, through the call's own loop."""

    def run_call(self, heard_over_her):
        import time
        from tests.test_turn_taking_and_intake import call_app
        from pillway.app import PillwayApp
        use_temp_settings()
        app = call_app(sarah_speaking=True, spoken={"m1"})       # she is saying m1 right now
        app.call_caption_lines = lambda: [{"role": "sarah", "id": "m1", "text":
                                           "Your fasting sugar of 7.8 is a bit above target, so keep an eye on it."}]
        app.call_listener.activity = {"speaking": False, "pending": 0}
        app.call_events.put(("final", heard_over_her))
        PillwayApp._tick_call(app)                      # she is still talking: nothing is sent
        app._send_call_text.assert_not_called()
        app.call_state["sarah_speaking"] = False         # she finished (and the echo tail is over)
        app.call_state["deaf_until"] = time.monotonic() - 0.01
        PillwayApp._tick_call(app)
        return app._send_call_text

    def test_a_correction_said_over_her_is_sent_when_she_finishes(self):
        self.run_call("sorry wait, I meant 8.7").assert_called_once_with("sorry wait, I meant 8.7")

    def test_her_own_echo_is_not(self):
        self.run_call("fasting sugar of 7.8 is a bit above target").assert_not_called()


class QuestionnaireUnitsTests(unittest.TestCase):
    """B9: the questionnaire refused "78 kg", "172 lbs" and "5'4", and called "1.62" (metres) unusual."""

    def check(self, **answers):
        from pillway.core import intake
        use_temp_settings()
        form = {"checks_bp": "no", "tobacco": "no", "weight_unit": "kg", "height_unit": "cm"}
        form.update(answers)
        return intake.validate(form)

    def test_weights_with_units(self):
        for text, unit, kg in (("78 kg", "kg", 78), ("172 lbs", "kg", 78.0), ("172", "lb", 78.0),
                               ("78kg", "lb", 78), ("78,5", "kg", 78.5)):
            clean, errors = self.check(weight=text, weight_unit=unit)
            self.assertEqual(errors, {}, text)
            self.assertAlmostEqual(clean["weight_kg"], kg, delta=0.1, msg=text)

    def test_heights_with_units(self):
        for text, unit, cm in (("5'4", "cm", 163), ("5 ft 4", "cm", 163), ("5'4\"", "in", 163),
                               ("1.62", "cm", 162), ("1,62 m", "cm", 162), ("162 cm", "in", 162), ("64", "in", 163)):
            clean, errors = self.check(height=text, height_unit=unit)
            self.assertEqual(errors, {}, text)
            self.assertEqual(clean["height_cm"], cm, text)

    def test_nonsense_is_still_refused(self):
        self.assertIn("weight", self.check(weight="heavy")[1])
        self.assertIn("height", self.check(height="tall")[1])
        self.assertIn("height", self.check(height="1.62", height_unit="in")[1])     # 1.62 inches: no


class SendLimitsTests(unittest.TestCase):
    """B12: a quick reply pressed while Sarah was busy vanished. B13: no length limit."""

    def window(self, busy=False):
        use_temp_settings()
        sent, flashes = [], []
        return SimpleNamespace(role="patient", chat_entry=None, chat_placeholder="Type a message", lang="en",
                               patient_id="maria", service=SimpleNamespace(busy={"maria"} if busy else set()),
                               _unsent_chat=[], flash=flashes.append, sent=sent, flashes=flashes,
                               run_in_background=lambda *a: sent.append(a))

    def test_a_quick_reply_while_she_is_busy_goes_in_the_box(self):
        from pillway.ui.patient.chat_actions import ChatActionsMixin
        window = self.window(busy=True)
        ChatActionsMixin.send_chat_message(window, text="Yes, now is fine")
        self.assertEqual(window._unsent_chat, ["Yes, now is fine"])
        self.assertTrue(window.flashes)

    def test_a_very_long_message_is_cut(self):
        from pillway.core.conversation_service import ConversationService
        use_temp_settings()
        service = ConversationService()
        service.accept_consent("maria")
        record = service.handle_message("maria", "word " * 3000)
        said = [m["text"] for m in record["messages"] if m["role"] == "patient"][-1]
        self.assertLessEqual(len(said), 2000)


class MedicationDetailsTests(unittest.TestCase):
    """B14: the pharmacist's "Add medication" accepted "Jardiance" as the dose and how often."""

    def test_nonsense_is_caught(self):
        from pillway.ui.pharmacist.medication_review import medication_problems
        problems = medication_problems({"name": "Jardiance", "dose": "Jardiance", "frequency": "Jardiance"})
        self.assertEqual(len(problems), 3)

    def test_normal_details_pass(self):
        from pillway.ui.pharmacist.medication_review import medication_problems
        self.assertEqual(medication_problems({"name": "Jardiance", "dose": "10 mg", "frequency": "once a day"}), [])
        self.assertEqual(medication_problems({"name": "Insulin", "dose": "", "frequency": "as directed"}), [])


class DamagedFileTests(unittest.TestCase):
    """B10: a damaged patient file was moved aside and the patient silently started from scratch."""

    def test_the_last_good_copy_is_put_back(self):
        from pillway.core.conversation_service import ConversationService
        settings = use_temp_settings()
        service = ConversationService()
        service.accept_consent("maria")
        service.handle_message("maria", "hi")
        path = service.store.path("maria")
        path.with_suffix(".json.last").unlink(missing_ok=True)
        service.handle_message("maria", "I walk most days")     # makes the copy
        self.assertTrue(path.with_suffix(".json.last").exists())
        path.write_text("{ this is not json", encoding="utf-8")  # the file gets damaged
        record = service.store.load("maria")
        self.assertTrue(record["consent"]["accepted"])            # not a fresh start
        self.assertTrue(path.with_suffix(".json.broken").exists())


if __name__ == "__main__":
    unittest.main()
