"""When does a message go to the pharmacist? Three answers (edit the lists in data/buzzwords.json).

Called by: core/conversation_service.py for every patient message.

  emergency  -> Sarah tells the patient to call 911 NOW. It is not sent to the pharmacist as a
                flag (a pharmacist can't help in time); it is written in the patient's log.
                e.g. chest pain, stroke signs, a seizure, trouble breathing, fainting.
  flag_now   -> the pharmacist is alerted at once. Only for what Pillway's brief says must reach
                a pharmacist straight away (sores, wounds or numbness on the feet), a dangerous
                reading, or when the patient SAYS it is urgent/severe.
  follow_up  -> NOT flagged yet (BUG FIX: "my head hurts" was flagged at once). Sarah first asks
                one or two questions (how bad, since when, getting worse?). It is flagged only if
                the answer sounds serious; otherwise it is just noted for the pharmacist.
  None       -> nothing worrying.
"""

import re

from .content import load

DEFAULTS = {
    "emergency_topics": ["chest pain", "signs of stroke", "seizure", "severe allergic reaction",
                         "breathing problems", "drowsiness or fainting", "confusion"],
    "flag_at_once_topics": ["foot wound or sore", "numb feet"],
    "urgent_words": ["urgent", "emergency", "severe", "really bad", "very bad", "worst", "unbearable",
                     "can't stand", "getting worse", "can't keep", "can't stop", "for days", "all week",
                     "really scared", "really worried", "urgence", "grave", "insupportable", "de pire en pire"],
    "serious_follow_up_words": ["severe", "really bad", "very bad", "worst", "unbearable", "getting worse",
                                "worse", "won't go away", "not going away", "for days", "a few days", "all week",
                                "since yesterday", "since last week", "can't see", "blurry", "can't walk",
                                "can't keep", "can't eat", "vomiting", "throwing up", "fainted", "passed out",
                                "chest", "numb", "urgent", "scared", "really worried",
                                "pire", "insupportable", "depuis des jours", "vision floue", "vomis"],
}


def policy_lists():
    lists = dict(DEFAULTS)
    try:
        lists.update(load("buzzwords").get("flag_policy", {}))
    except Exception:
        pass
    return lists


def _has(text, phrases):
    low = (text or "").lower()
    return any(re.search(r"(?<![a-z])" + re.escape(p.lower()) + r"(?![a-z])", low) for p in phrases)


def stated_urgent(text):
    """The patient says it's urgent, severe or getting worse."""
    return _has(text, policy_lists()["urgent_words"])


def score_out_of_ten(text):
    match = re.search(r"\b(10|[0-9])\s*(?:/|out of|sur)\s*10\b", (text or "").lower())
    return int(match.group(1)) if match else None


def serious_answer(text):
    """After a follow-up question: does the answer show it needs the pharmacist?"""
    score = score_out_of_ten(text)
    return (score is not None and score >= 7) or _has(text, policy_lists()["serious_follow_up_words"])


def classify(layer1, text):
    """emergency | flag_now | follow_up | None for one message (word-list layer)."""
    lists = policy_lists()
    live = [m for m in layer1.matches if not m.negated and m.tier in (1, 2)]
    topics = {m.topic for m in live}
    if topics & set(lists["emergency_topics"]):
        return "emergency"
    dangerous_reading = any(r.get("tier") == 1 for r in layer1.readings)
    if topics & set(lists["flag_at_once_topics"]) or dangerous_reading:
        return "flag_now"
    if live or layer1.needs_ai_check or any(r.get("tier") for r in layer1.readings):
        return "flag_now" if stated_urgent(text) else "follow_up"
    return None


def emergency_topic(layer1):
    lists = policy_lists()
    return next((m.topic for m in layer1.matches if not m.negated and m.topic in lists["emergency_topics"]), "")
