"""Combines LAYER 1 (hard rules) and LAYER 2 (AI context) into one flag decision.

Called by: core/conversation_service.py for every patient chat message and call sentence.
The rules that protect patients live here:
  * A Tier 1 from layer 1 can never be removed or downgraded by the AI.
  * The AI may ADD a flag or RAISE its tier ("I can't feel my toes").
  * The AI may only clear a match that layer 1 itself marked "needs AI check"
    (a negated phrase like "my foot doesn't hurt").
  * If the AI is unavailable, layer 1 still shows its flag with "AI context unavailable".
Every decision is written to the audit log.
"""

import re
from datetime import datetime, timedelta

from ..storage import audit_log
from .deidentify import redact_text
from ..storage.patient_store import new_id, now_iso
from .content import load as _load_content

AI_OK, AI_UNAVAILABLE, AI_DISABLED = "ok", "unavailable", "disabled"


def decide(layer1, layer2, ai_status):
    """Return the final decision dict. layer2 is a validated dict or None."""
    base = layer1.tier if layer1.tier in (1, 2) else None
    final = base
    ai_says_concern = bool(layer2 and layer2.get("is_concern") and layer2.get("tier") in (1, 2))
    if ai_says_concern:
        final = min(final or 9, layer2["tier"])
    if base is None and layer1.needs_ai_check and not ai_says_concern:
        if ai_status != AI_OK or layer2 is None:
            final = 2  # never fail silently: let the pharmacist look
    reason = _reason(layer1, layer2, ai_status, final)
    ask_next = layer1.ask_next if base == 1 else ((layer2 or {}).get("ask_next") or layer1.ask_next)
    return {
        "final_tier": final,
        "colour": {1: "red", 2: "amber"}.get(final),
        "reason": reason,
        "ask_next": ask_next,
        "ai_status": ai_status,
        "matched_words": layer1.matched_words,
        "readings": [r for r in layer1.readings if r.get("tier")],
        "context_topics": sorted({m.topic for m in layer1.matches if m.tier == 3 and not m.negated}),
        "low_sugar": is_low_sugar(layer1),
    }


def is_low_sugar(layer1):
    """A LOW blood sugar: a reading under [safety] blood_sugar_low, or low-sugar words ("shaky, I think
    I'm low"). Sarah then says what to do right now (bug 10). Off with [safety] low_sugar_first_aid."""
    from config import get_settings
    safety = get_settings().safety
    if not safety.low_sugar_first_aid:
        return False
    if any(r.get("kind") == "blood sugar" and r.get("mmol") is not None and r["mmol"] < safety.blood_sugar_low
           for r in layer1.readings):
        return True
    from .safety_rules import load_buzzwords
    topics = set(load_buzzwords().get("flag_policy", {}).get("low_sugar_topics", []))
    return any(m.topic in topics and not m.negated and m.tier in (1, 2) for m in layer1.matches)


def _reason(layer1, layer2, ai_status, final):
    if layer2 and layer2.get("reason"):
        return layer2["reason"]
    parts = []
    if layer1.matched_words:
        parts.append("Matched: " + ", ".join(layer1.matched_words[:4]))
    for reading in layer1.readings:
        if reading.get("tier"):
            parts.append(f"{reading['kind']} reading {reading['value']} is past the safety threshold")
    if final and not parts and layer1.needs_ai_check:
        parts.append("A danger word was used with 'no/not'; please check the wording")
    note = {AI_UNAVAILABLE: " (AI context unavailable)", AI_DISABLED: " (AI check turned off)"}.get(ai_status, "")
    return ("; ".join(parts) or "Flagged by safety rules") + note


def what_sarah_asked(record, flag):
    """The questions Sarah really asked in her reply right after the flagged message ("" if she asked
    none, or hasn't replied yet). BUG FIX: the card showed the word list's whole set of suggested
    questions as "Sarah asked", but she asks only one, like a person would (reply_builder)."""
    messages = record.get("messages", [])
    ids = [m.get("id") for m in messages]
    if flag.get("message_id") not in ids:
        return ""
    for message in messages[ids.index(flag["message_id"]) + 1:]:
        if message.get("role") == "patient":
            return ""
        if message.get("role") == "sarah":
            return " ".join(q.strip() for q in re.findall(r"[^.!?\n]*\?", message.get("text", "")))
    return ""


def _primary_topic(layer1, layer2):
    live = sorted((m for m in layer1.matches if not m.negated and m.tier in (1, 2)), key=lambda m: m.tier)
    ai_topic = (layer2 or {}).get("topic") if (layer2 or {}).get("is_concern") else ""
    if live and ai_topic and (layer2.get("tier") or 9) < live[0].tier:
        # BUG FIX: the AI found something MORE serious than the word list did ("droopy face + weak arm":
        # word list "tiredness or weakness", AI "signs of stroke"). Name the card after the serious one.
        return ai_topic
    if live:
        return live[0].topic
    if any(r.get("tier") for r in layer1.readings):
        return next(r["kind"] for r in layer1.readings if r.get("tier"))
    return (layer2 or {}).get("topic") or "concern noted by AI"


_WORDS = _load_content("word_lists")["flagging"]   # data/word_lists.json
_TOPIC_FILLER = set(_WORDS['topic_filler'])
_TOPIC_SAME = dict(_WORDS['topic_same'])


def _topic_words(topic):
    words = (w.strip(".,()/").lower() for w in str(topic or "").replace("-", " ").split())
    return {_TOPIC_SAME.get(w, w) for w in words if w and w not in _TOPIC_FILLER}


def related_open_flag(record, topic, hours=3):
    """An open URGENT flag about the same thing (e.g. "foot sore" and "foot problem"), raised in the last
    few hours: a new urgent finding about it is an update to that alert, not a second alarm."""
    words = _topic_words(topic)
    if not words:
        return None
    cutoff = datetime.now().astimezone() - timedelta(hours=hours)
    for flag in reversed(record["flags"]):
        if (flag["status"] == "open" and flag["tier"] == 1 and datetime.fromisoformat(flag["time"]) > cutoff
                and words & _topic_words(flag["topic"])):
            return flag
    return None


def apply_flag(record, message, decision, layer1, layer2, source="chat"):
    """Add (or group into) a flag on the patient record. Returns the flag dict or None."""
    if not decision["final_tier"]:
        _audit(record["id"], message, decision, layer1, layer2, None)
        return None
    topic = _primary_topic(layer1, layer2)
    cutoff = datetime.now().astimezone() - timedelta(hours=24)
    for flag in record["flags"]:
        if flag["status"] == "open" and flag["topic"] == topic and datetime.fromisoformat(flag["time"]) > cutoff:
            flag["occurrences"].append({"message_id": message["id"], "text": message["text"], "time": message["time"]})
            flag["tier"] = min(flag["tier"], decision["final_tier"])
            flag["updated"] = now_iso()
            _audit(record["id"], message, decision, layer1, layer2, flag["id"], grouped=True)
            return flag
    context = [m["text"] for m in record["messages"][-4:-1]]
    flag = {
        "id": new_id("flag"), "message_id": message["id"], "time": message["time"], "updated": now_iso(),
        "text": message["text"], "context": context, "topic": topic, "tier": decision["final_tier"],
        "matched_words": decision["matched_words"], "readings": decision["readings"],
        "ai_reason": decision["reason"], "ai_status": decision["ai_status"], "ask_next": decision["ask_next"],
        "source": source, "status": "open", "resolved_by": None, "resolved_at": None,
        "notes": [], "feedback": None, "occurrences": [],
        "layer1_tier": layer1.tier, "layer2": layer2,
    }
    record["flags"].append(flag)
    _audit(record["id"], message, decision, layer1, layer2, flag["id"])
    return flag


def upgrade_with_layer2(record, flag_id, layer1, layer2, ai_status):
    """Layer 2 arrived later: re-decide and update the existing card (can only add/raise)."""
    decision = decide(layer1, layer2, ai_status)
    for flag in record["flags"]:
        if flag["id"] == flag_id:
            flag["tier"] = min(flag["tier"], decision["final_tier"] or flag["tier"])
            flag["ai_reason"], flag["ai_status"], flag["layer2"] = decision["reason"], ai_status, layer2
            return flag
    return None


def open_flags(record):
    return [flag for flag in record.get("flags", []) if flag["status"] == "open"]


def _audit(patient_id, message, decision, layer1, layer2, flag_id, grouped=False):
    audit_log.record(
        "flag_decision", patient_id, message_id=message["id"], message_text=redact_text(message["text"]),
        message_time=message.get("time"), flag_id=flag_id, grouped=grouped,
        layer1_tier=layer1.tier, layer1_words=layer1.matched_words, needs_ai_check=layer1.needs_ai_check,
        layer2=layer2, ai_status=decision["ai_status"], final_tier=decision["final_tier"],
    )
