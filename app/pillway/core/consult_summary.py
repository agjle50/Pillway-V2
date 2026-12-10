"""The pharmacist's consultation-record pages, built from the patient's REAL record.

Called by: ui/pharmacist/consult_pages.py and consult_pages_more.py (Summary for today's
discussion, Take home summary, Checklist for completeness, User account information).
BUG FIX (bug 16): these pages used to show fixed, made-up text ("No clinical measurements are
saved", an A1C target of 6.5% that contradicted the approved plan, "Not recorded" everywhere).
Words live in data/consult_summary.json.
"""

import re

from . import care_plan as plans
from .content import load


def _words():
    return load("consult_summary")


def _answers(record):
    return (record.get("conversation") or {}).get("answers") or {}


def _said(answer):
    """What the patient said, in the plainest useful form: their own words if the summary value is
    a placeholder ("no reading", "not answered yet...")."""
    value = str(answer.get("value") or "").strip()
    text = str(answer.get("text") or "").strip()
    if not value or value.startswith(("no reading", "not answered", "unsure")):
        return f'"{text}"' if text else ""
    return value


def key_findings(record):
    """Measurements and habits the patient reported (check-in answers + questionnaire)."""
    words = _words()
    answers = _answers(record)
    out = []
    intake = (record.get("intake") or {}).get("answers") or {}
    if intake.get("bp_systolic") and intake.get("bp_diastolic"):
        out.append(f"{words['intake_bp']}: {intake['bp_systolic']}/{intake['bp_diastolic']}")
    if intake.get("weight_kg") and intake.get("height_cm"):
        out.append(f"{words['weight']}: {intake['weight_kg']:g} kg / {intake['height_cm']:g} cm")
    for answer_id, label in words["answer_labels"].items():
        said = _said(answers.get(answer_id) or {})
        if said:
            out.append(f"{label}: {said}")
    return out


def patient_concerns(record):
    """Symptoms and worries the patient raised, open flags, and their own goal."""
    words = _words()
    out = []
    for update in record.get("summary_updates") or []:
        if update.get("type") == "symptom":
            text = str(update.get("text") or "")
            text = text.split(":", 1)[1].strip() if ":" in text[:12] else text
            text = re.sub(r"\s*\(asked how bad[^)]*\)", "", text).strip()   # internal note
            if text and text not in out:
                out.append(text)
    for flag in record.get("flags") or []:
        if flag.get("status") == "open" and flag.get("text"):
            out.append(f"{words['flag_prefix']}: \"{flag['text']}\"")
    answers = _answers(record)
    for answer_id, label in words["concern_labels"].items():
        said = _said(answers.get(answer_id) or {})
        if said:
            out.append(f"{label}: {said}")
    return out


def take_home_lines(record, lang="en", wanted=None):
    """(section title, line) pairs from the patient's own care plan; [] when there is no plan."""
    plan = record.get("care_plan")
    if not plan or not plan.get("sections"):
        return []
    wanted = wanted or _words()["take_home_sections"]
    out = []
    for section in plan["sections"]:
        if section.get("id") not in wanted:
            continue
        for line in plans.visible_lines(section):
            out.append((section.get(lang) or section.get("en", ""), plans.render_line(line, lang, plan)))
    return out


def resources(record, lang="en"):
    """(section title, line) for the programs and resources in the patient's care plan."""
    return take_home_lines(record, lang, _words()["resource_sections"])


def checklist(record):
    """(label, done) for each consultation step, worked out from the record."""
    plan = record.get("care_plan") or {}
    approved = plan.get("status") == "approved"
    done = {
        "intake": bool((record.get("intake") or {}).get("answers")),
        "medications": bool(record.get("medications")),
        "check_in": (record.get("conversation") or {}).get("stage") == "done",
        "goals": bool(plan.get("goals")) or bool(_answers(record).get("goal")),
        "approved": approved,
        "follow_up": False,
        "resources": approved and any(s.get("id") == "resources" and plans.visible_lines(s)
                                      for s in plan.get("sections") or []),
        "referrals": False,
    }
    return [(label, done.get(key, False)) for label, key in _words()["checklist"]]


def journey(record):
    """Done/not done for: request submitted, pre-assessment, consultation, care plan, follow-up."""
    plan = record.get("care_plan") or {}
    return [bool((record.get("consent") or {}).get("accepted")),
            bool((record.get("intake") or {}).get("completed")),
            (record.get("conversation") or {}).get("stage") == "done",
            plan.get("status") == "approved",
            False]


def language_name(code):
    return _words()["languages"].get(code or "", code or "")


def nothing_yet(kind):
    return _words()["nothing_yet"][kind]
