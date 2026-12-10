"""DEMO MODE: realistic offline replies with no API call. Same JSON shapes as the real AI.

Called by: ai/brain.py when demo_mode = true, when there is no API key, or when an AI call
fails mid-demo (then the reply shows a small "offline mode" note).
Built on the team's existing rule-based assistant (core/medical_robot.py) and data/advice.json.
"""

import re

from ..core import answer_parsing as parse
from ..core.content import advice
from ..core.medical_robot import MedicalRobot
from ..core.patient_summary import side_effect_matches
from ..core.text_normalize import normalize

FOOT_TOPICS = {"foot wound or sore", "numb feet", "foot problem", "slow healing", "tingling or numbness"}
MISSED_BY_WORDS = re.compile(r"\b(?:toe|toes|foot|feet)\b.*\b(?:purple|blue|grey|gray|cold|turned dark|smells?)\b", re.I)


class DemoBrain:
    source = "demo"

    def __init__(self):
        self._robots = {}

    # ---- layer 2 flag check ---------------------------------------------------

    def flag_check(self, record, text, layer1):
        if MISSED_BY_WORDS.search(text):
            return {"is_concern": True, "tier": 1, "reason": "Colour or temperature change in the foot: possible poor blood flow.",
                    "ask_next": "Since when has your toe looked like this? Is it painful or cold?"}
        live = [m for m in layer1.matches if not m.negated and m.tier in (1, 2)]
        if not live and not any(r.get("tier") for r in layer1.readings):
            if layer1.needs_ai_check:
                return {"is_concern": False, "tier": None, "reason": "Patient says they do not have this symptom.", "ask_next": ""}
            return {"is_concern": False, "tier": None, "reason": "", "ask_next": ""}
        topics = {m.topic for m in live}
        if topics & FOOT_TOPICS and any(m.tier == 1 for m in live):
            reason = "Non-healing foot sore and/or numb toes: risk of diabetic foot ulcer and amputation if missed."
        elif "dizziness" in topics and side_effect_matches(text, record["medications"]):
            med = side_effect_matches(text, record["medications"])[0]["medication"]
            reason = f"Dizziness, possibly a side effect of {med}" + (" or a new pill" if "new" in normalize(text) else "") + "."
        else:
            reason = "Reported " + ", ".join(sorted(topics) or [r["kind"] for r in layer1.readings]) + "."
        tier = min([m.tier for m in live] + [r["tier"] for r in layer1.readings if r.get("tier")])
        return {"is_concern": True, "tier": tier, "reason": reason, "ask_next": layer1.ask_next}

    # ---- Sarah's paragraph for one turn ---------------------------------------

    def reply(self, record, plan, text, layer1=None):
        lang = record["language"]
        result = {"advice": "", "possible_issues": [], "summary_updates": [],
                  "medication_question": parse.is_medication_question(text), "needs_pharmacist": False}
        if plan.get("advice_key") and plan["advice_key"] != "greeting":
            result["advice"] = advice(plan["advice_key"], lang, **_values(record, plan))
        if plan["ai_role"] == "changes":
            if any(u["value"] == "dizziness" for u in plan["updates"]):
                result["advice"] = {"en": "Thank you for telling me. Please stand up slowly, and sit down if you feel dizzy.",
                                    "fr": "Merci de me le dire. Levez-vous lentement et assoyez-vous si vous êtes étourdie."}[lang]
            for match in plan["side_effects"]:
                result["possible_issues"].append({
                    "issue": "a side effect from a medicine",
                    "reason": f"{match['symptom']} started recently and is a common side effect of {match['medication']}"})
        if layer1 and layer1.tier == 1 and {m.topic for m in layer1.matches} & FOOT_TOPICS:
            result["possible_issues"].append({
                "issue": "a diabetes-related foot problem",
                "reason": "a sore that won't heal and numb toes can be signs of nerve and blood-flow problems in the feet"})
        if plan["ai_role"] == "free" and not result["advice"]:
            result["advice"] = self.free_reply(record, text)
        return result

    def free_reply(self, record, text):
        session_id = record["conversation"].get("session_id")
        session = next(
            (item for item in record.get("sessions", []) if item.get("id") == session_id),
            {},
        )
        previous = session.get("previous_interaction") or {}
        normalized = normalize(text)
        recap_request = re.search(
            r"\b(recap|remind me|last time|what did we|what were we|continue|pick that up|"
            r"discuss that|about that|résumé|rappellez|rappeler|dernière fois|reprendre|continuer)\b",
            normalized,
        )
        if previous and recap_request:
            topic = previous.get("topic") or "our last conversation"
            if record["language"] == "fr":
                return f"La dernière fois, vous avez parlé de : {topic}. Voulez-vous continuer ou parler d'un nouveau sujet?"
            return f"Last time, you mentioned: {topic}. Would you like to continue with that, or talk about something new?"
        if record["language"] == "fr":
            return advice("after_flow", "fr")
        robot = self._robots.setdefault(record["id"], MedicalRobot())
        robot.assessment_stage = "complete"
        answer = robot.reply(text)
        return advice("after_flow", "en") if answer == "Prompt Claude" else answer

    # ---- care plan lifestyle lines --------------------------------------------

    def care_plan_lifestyle(self, record):
        """Backup for the AI's part of the plan: the rules' SMART goals, no value changes."""
        from ..core.care_plan import rule_goals
        answers = record["conversation"]["answers"]
        barrier = answers.get("barriers", {}).get("value")
        barrier_plans = []
        if barrier:
            plan_key = f"barriers.{parse.choose(barrier, {'time': ['time', 'temps'], 'cost': ['cost', 'coût'], 'motivation': ['motivation'], 'pain': ['pain', 'tired', 'douleur', 'fatigue']}) or 'other'}"
            barrier_plans.append({"barrier_en": barrier, "barrier_fr": barrier,
                                  "plan_en": advice(plan_key, "en").replace(" I'll add this to your care plan.", ""),
                                  "plan_fr": advice(plan_key, "fr").replace(" Je l'ajoute à votre plan de soins.", "")})
        return {"smart_goals": rule_goals(record), "values": [], "recommendations": [], "barrier_plans": barrier_plans}

    # ---- pharmacist recap --------------------------------------------------------

    def recap(self, record):
        """BUG FIX: it took the OLDEST urgent flag, so a newer 911 emergency (stroke signs) was hidden
        behind an older foot sore, other open flags were not mentioned, and it always said "a pharmacist
        will contact them" even when Sarah had told the patient to call 911.
        Now: 911 emergencies first, then urgent, then watch; newest first inside each."""
        open_flags = [f for f in record["flags"] if f["status"] == "open"]
        if not open_flags:
            return ["No open flags.", "Check-in up to date.", "No action needed today."]
        emergencies = {m.get("flag_id") for m in record.get("messages", []) if m.get("emergency")}
        newest = sorted(open_flags, key=lambda f: f.get("updated") or f["time"], reverse=True)
        first = min(newest, key=lambda f: (f["id"] not in emergencies, f["tier"]))   # min keeps the newest on ties
        emergency = first["id"] in emergencies
        label = "EMERGENCY" if emergency else ("URGENT" if first["tier"] == 1 else "Watch")
        more = len(open_flags) - 1
        more_text = f" (+{more} more open flag{'s' if more != 1 else ''})" if more else ""
        details = [d["text"] for d in first.get("details", [])][:1]
        if emergency:
            next_step = "Sarah told the patient to call 911 now. Suggested next step: check on them as soon as you can."
        elif first["tier"] == 1:
            next_step = "Patient told a pharmacist will contact them. Suggested next step: call today."
        else:
            next_step = "Suggested next step: review at next check-in."
        return [f"{label}: {first['topic']} reported in {first['source']}.{more_text}",
                f"Patient said: \"{first['text'][:90]}\"" + (f" Then: \"{details[0][:60]}\"" if details else ""),
                next_step]


def _values(record, plan):
    values = dict(plan.get("advice_values", {}))
    profile = record["profile"]
    values.setdefault("first_name", profile.get("first_name", ""))
    return values
