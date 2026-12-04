"""Daily tasks (alarms) made from what the patient actually said, in the Alarm-style Tasks layout.

Called by: core/conversation_service.py after the care plan draft is made.

BUG FIX: every patient used to get the same five alarms (7:30, 8:00, 12:00, 6:30, 9:00). Now each
task comes from THEIR check-in and care plan:
  * blood pressure / sugar checks at the time they said they usually check ("142/90 at 8 am"),
  * one task per goal in their plan, at the time the goal names ("walk after dinner" -> 7:00 PM),
  * a foot check (worded about the sore if one was reported), "book your eye exam" if recommended,
  * plus tasks the AI suggested from the conversation (checked: real time, no medication).
Rules: NO medication reminders, ever (medication stays with the pharmacy). Tasks only ring after
the patient allows reminders (CASL), and every task can be switched off. No duplicates.
"""

import re

from ..storage.patient_store import new_id

MEDICATION_WORDS = ("medication", "medicine", "pill", "tablet", "dose", "insulin", "metformin", "refill", "médicament")
TIME_RE = re.compile(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])\.?\s*m\b\.?", re.I)
# words -> (hour 0-23, minute) when no clock time was given
WHEN_WORDS = (("before breakfast", (7, 30)), ("after breakfast", (8, 30)), ("breakfast", (7, 30)),
              ("after lunch", (13, 0)), ("lunch", (12, 0)), ("after dinner", (19, 0)), ("after supper", (19, 0)),
              ("biggest meal", (19, 0)), ("dinner", (18, 0)), ("supper", (18, 0)), ("bedtime", (21, 30)),
              ("before bed", (21, 30)), ("morning", (8, 0)), ("evening", (19, 0)), ("night", (21, 0)),
              ("déjeuner", (7, 30)), ("dîner", (12, 0)), ("souper", (18, 0)), ("matin", (8, 0)), ("soir", (19, 0)))


MAX_TASKS = 6
# one task per topic, so the list stays short and never repeats itself. A topic is what the task
# DOES (checking your sugar, walking...), not a word it mentions: "Walk after dinner to lower your
# blood sugar" is a walk, and "Swap sugary drinks for water" is not a sugar check (BUG FIX: both
# used to be thrown away as repeats of the morning sugar check).
TOPICS = {"walk": r"\bwalk|\bmarch|activit", "plate": r"plate|assiette|vegetable|légume",
          "feet": r"\bfoot\b|\bfeet\b|\bpieds?\b", "eye": r"\beyes?\b|\bvue\b",
          "sugar": r"\b(?:check|test|measure|mesurez|vérifiez)\b[^.]{0,25}\b(?:sugar|glyc)",
          "pressure": r"\b(?:check|measure|take|mesurez|prenez)\b[^.]{0,25}\b(?:blood pressure|tension)"}


def topic_of(label):
    return next((name for name, pattern in TOPICS.items() if re.search(pattern, label, re.I)), None)


def is_medication_task(label, label_fr=""):
    return any(word in f"{label} {label_fr}".lower() for word in MEDICATION_WORDS)


def clock(hour, minute):
    """(19, 0) -> ("7:00", "PM")"""
    return f"{(hour % 12) or 12}:{minute:02d}", "AM" if hour < 12 else "PM"


def find_time(text, default):
    """The time someone mentioned ("8 am", "8:30 pm", "after dinner"), else `default` (hour, minute)."""
    text = (text or "").lower()
    match = TIME_RE.search(text)
    if match:
        hour = int(match.group(1)) % 12 + (12 if match.group(3).lower() == "p" else 0)
        return hour, int(match.group(2) or 0)
    for words, when in WHEN_WORDS:
        if words in text:
            return when
    return default


def _answer(record, qid):
    item = record["conversation"]["answers"].get(qid) or {}
    return str(item.get("text") or item.get("value") or "")


def _plan_lines(record):
    plan = record.get("care_plan") or {}
    return {line["id"]: line for section in plan.get("sections", []) for line in section["lines"]
            if line.get("included", True)}


def _task(when, label_en, label_fr, why):
    time, ampm = clock(*when)
    return {"id": new_id("task"), "time": time, "ampm": ampm, "label_en": label_en, "label_fr": label_fr,
            "on": True, "source": "care_plan", "why": why}


def _short(text, limit=70):
    text = " ".join(str(text).split())
    first = re.split(r"(?<=[.;])\s|,\s(?:and|then)\s", text)[0].rstrip(".;")
    return first if len(first) <= limit else first[:limit - 1].rsplit(" ", 1)[0] + "…"


def generate(record):
    """The task list for this patient, from their own answers and care plan (does not save)."""
    lines = _plan_lines(record)
    tasks, from_ai = [], []
    ai_tasks = (record.get("care_plan") or {}).get("ai_tasks") or []
    for item in ai_tasks:                          # the AI's suggestions from the conversation, checked
        match = TIME_RE.fullmatch(f"{item.get('time', '')}".strip())
        if match and item.get("label_en") and not is_medication_task(item["label_en"], item.get("label_fr", "")):
            when = (int(match.group(1)) % 12 + (12 if match.group(3).lower() == "p" else 0), int(match.group(2) or 0))
            from .text_style import humanize
            from_ai.append(_task(when, humanize(item["label_en"][:80]), humanize((item.get("label_fr") or item["label_en"])[:80]),
                                 "suggested from the conversation"))

    if "bp_daily" in lines:
        said = _answer(record, "blood_pressure")
        tasks.append(_task(find_time(said, (8, 0)), "Check and write down your blood pressure",
                           "Mesurez et notez votre tension artérielle",
                           f"you said: {said[:40]}" if said else "daily blood pressure check"))
    if "sugar_checks" in lines:
        said = _answer(record, "blood_sugar")
        tasks.append(_task(find_time(said, (7, 30)), "Check your blood sugar and write it down",
                           "Mesurez votre glycémie et notez-la", f"you said: {said[:40]}" if said else "sugar check"))
        if "after your biggest meal" in lines["sugar_checks"].get("value", ""):
            tasks.append(_task((20, 0), "Sugar check 2 hours after dinner (3 days a week)",
                               "Glycémie 2 heures après le souper (3 jours par semaine)", "from your care plan"))
    tasks.extend(from_ai)                          # after the patient's own times, before goal-based ones
    for line_id, line in lines.items():          # one task per goal, at the time the goal names
        if line_id.startswith("goal_"):
            when = find_time(line.get("en", ""), (18, 30))
            tasks.append(_task(when, _short(line.get("en", "")), _short(line.get("fr") or line.get("en", "")),
                               "your goal"))
    if "feet_daily" in lines:
        sore = "following up on the sore" in lines["feet_daily"].get("en", "")
        tasks.append(_task((21, 0), "Check the sore on your foot and keep it covered" if sore else "Check your feet",
                           "Vérifiez la plaie au pied et gardez-la couverte" if sore else "Vérifiez vos pieds",
                           "you told Sarah about a foot sore" if sore else "daily foot check (diabetes)"))
    if "rec_eye_exam" in lines and "in the last year" not in _answer(record, "eyes").lower():
        tasks.append(_task((10, 0), "Book your eye exam", "Prenez rendez-vous pour votre examen de la vue",
                           "recommended in your care plan"))

    seen, topics, result = set(), set(), []
    for task in tasks:                          # first one wins: the patient's own time, then the AI, then goals
        key, topic = task["label_en"].lower(), topic_of(task["label_en"])
        if key in seen or (topic and topic in topics) or is_medication_task(task["label_en"], task["label_fr"]):
            continue
        seen.add(key)
        if topic:
            topics.add(topic)
        result.append(task)
    result = result[:MAX_TASKS]
    result.sort(key=lambda t: (t["ampm"] == "PM", int(t["time"].split(":")[0]) % 12, t["time"]))
    return result


def merge(existing, new):
    """Replace the old care-plan tasks with the new ones; keep tasks the patient added or kept themselves."""
    kept = [task for task in existing if task.get("source") != "care_plan"]
    labels = {task["label_en"] for task in kept}
    turned_off = {task["label_en"] for task in existing if task.get("source") == "care_plan" and not task.get("on", True)}
    return kept + [dict(task, on=False) if task["label_en"] in turned_off else task
                   for task in new if task["label_en"] not in labels]
