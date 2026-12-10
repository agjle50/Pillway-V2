"""Bug 16: the pharmacist's consultation-record pages showed made-up or empty text.

Seen in the real window with a patient who had finished a full check-in:
- "Summary for today's discussion" said "No clinical measurements are saved" and "No patient chat
  entries are saved", while the Log right next to it was full (it read an old, unused chat list).
- "Take home summary" showed a fixed text ("A1C ... a 6.5% target") that contradicted the patient's
  own approved care plan (A1C 7.0% or lower).
- "Checklist for completeness" said "Not recorded" for everything, even the approved care plan.
- "Preferred language" showed the code "en".
- Every page carried a developer note "(Phase 2: these pages are a static mock-up ...)".
"""
import unittest

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.core import consult_summary  # noqa: E402


def finished_record():
    return {
        "language": "en",
        "profile": {"conditions": ["Type 2 diabetes (newly diagnosed)", "High blood pressure"]},
        "intake": {"answers": {"bp_systolic": 142, "bp_diastolic": 90, "weight_kg": 78.0, "height_cm": 162}},
        "conversation": {"stage": "done", "answers": {
            "blood_sugar": {"value": "no reading", "text": "usually around 7 in the morning"},
            "blood_pressure": {"value": "138/88", "text": "last time it was 138 over 88"},
            "activity": {"value": "walks about twice a week for 20 minutes", "text": "I walk twice a week"},
            "goal": {"value": "wants to walk more, ideally every day", "text": "I'd like to walk more"},
        }},
        "summary_updates": [
            {"type": "symptom", "text": "Symptom: foot wound or sore"},
            {"type": "symptom", "text": 'Symptom: tiredness (asked how bad: "about a 4 out of 10"; no alert)'},
            {"type": "lifestyle", "text": "Lifestyle: diet mostly pasta and bread, few vegetables"},
        ],
        "flags": [{"status": "open", "text": "I have a sore on my foot that won't heal"}],
        "medications": [{"name": "Metformin"}],
        "messages": [{"role": "patient", "text": "hello"}],
        "care_plan": {
            "status": "approved", "protein_target": "62-78", "goals": ["I'd like to walk more"],
            "sections": [
                {"id": "smart_goals", "en": "Your goals", "lines": [
                    {"id": "goal_0", "en": "Walk 15 minutes after dinner.", "included": True}]},
                {"id": "targets", "en": "Your targets", "lines": [
                    {"id": "a1c_target", "en": "A1C: {blank} % or lower", "value": "7.0", "included": True},
                    {"id": "bp_target", "en": "Blood pressure: below {blank} mmHg", "value": "130/80",
                     "included": True},
                    {"id": "fibre", "en": "Fibre: {blank} g a day", "value": "", "included": False}]},
                {"id": "resources", "en": "Helpful resources", "lines": [
                    {"id": "res_diabetes", "en": "Diabetes Canada", "included": True}]},
            ]},
    }


class ConsultRecordTests(unittest.TestCase):
    def test_key_findings_come_from_what_the_patient_said(self):
        findings = " ".join(consult_summary.key_findings(finished_record()))
        self.assertIn("138/88", findings)
        self.assertIn("7 in the morning", findings)
        self.assertIn("142/90", findings, "the questionnaire's average blood pressure counts too")

    def test_patient_concerns_come_from_symptoms_and_flags(self):
        concerns = " ".join(consult_summary.patient_concerns(finished_record()))
        self.assertIn("foot wound or sore", concerns)
        self.assertNotIn("Symptom:", concerns, "the internal prefix is not shown")
        self.assertIn("tiredness", concerns)
        self.assertNotIn("no alert", concerns, "internal notes are not shown to the pharmacist as concerns")
        self.assertIn("walk more", concerns, "the patient's own goal is part of what matters to them")

    def test_take_home_summary_is_the_patients_own_plan(self):
        lines = consult_summary.take_home_lines(finished_record())
        text = " ".join(f"{label} {value}" for label, value in lines)
        self.assertIn("7.0 % or lower", text)
        self.assertIn("130/80", text)
        self.assertNotIn("6.5%", text)
        self.assertNotIn("Fibre", text, "lines the pharmacist removed are not shown")

    def test_no_plan_means_no_made_up_take_home_summary(self):
        record = finished_record()
        record.pop("care_plan")
        self.assertEqual(consult_summary.take_home_lines(record), [])

    def test_checklist_reflects_the_record(self):
        done = {label: ok for label, ok in consult_summary.checklist(finished_record())}
        self.assertTrue(done["Care plan published"])
        self.assertTrue(done["Goals discussed"])
        self.assertTrue(done["Patient information reviewed"])
        self.assertFalse(done["Follow-up booked"])

    def test_resources_are_the_ones_in_the_patients_plan(self):
        lines = consult_summary.resources(finished_record())
        self.assertIn("Diabetes Canada", " ".join(text for _section, text in lines))
        record = finished_record()
        record.pop("care_plan")
        self.assertEqual(consult_summary.resources(record), [])

    def test_language_shows_as_a_word(self):
        self.assertEqual(consult_summary.language_name("en"), "English")
        self.assertEqual(consult_summary.language_name("fr"), "French")

    def test_no_developer_note_on_the_pages(self):
        from pillway.ui.pharmacist import bot_settings, workspace_router
        for module in (workspace_router, bot_settings):
            source = open(module.__file__, encoding="utf-8").read()
            self.assertNotIn("Phase 2:", source.split('"""', 2)[-1])


if __name__ == "__main__":
    unittest.main()
