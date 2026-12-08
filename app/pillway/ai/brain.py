"""Sarah's brain: one interface for the real AI and demo mode, with automatic fallback.

Called by: core/conversation_service.py and the pharmacist screens (recaps).
Every method returns (data, source): source is "ai", "demo" (demo mode on / no key) or
"offline" (the AI failed mid-demo, so demo mode answered and the UI shows a small note).
This file builds the de-identified context; ai/client.py sends it.
"""

import json
import re

from config import get_settings

from .. import debug_log
from ..core import intake
from ..core.deidentify import PLACEHOLDER, redact_text, restore_name, safe_profile
from ..core.medical_guidance import CARE_PLAN_REFERENCE, MEDICAL_KEYWORDS
from .client import OK, AIClient
from .demo_mode import DemoBrain

# Sarah's instructions are plain text files that anyone on the team can edit (no code):
# see ai_instructions/README.md. The folder is set by [ai] instructions_folder in settings.toml.
INSTRUCTION_FILES = {"rules": "sarah_rules.md", "conversation": "conversation.md", "chat": "chat.md",
                     "call": "call.md", "safety": "safety_check.md",
                     "care_plan": "care_plan.md", "recap": "pharmacist_recap.md", "memory": "memory.md",
                     "health_profile": "health_profile.md", "translate": "translate.md", "tones": "tones.md"}


def instructions_folder():
    return get_settings().path(get_settings().ai.instructions_folder)


def instructions(name):
    """The text of one instruction file (read fresh, so edits apply the next time the AI is asked).

    Forgiving on purpose, because people edit these by hand: a file saved by a Windows editor in
    "ANSI" still reads, and a file missing from a custom folder falls back to ai_instructions/.
    """
    path = instructions_folder() / INSTRUCTION_FILES[name]
    if not path.exists():
        fallback = get_settings().path("ai_instructions") / INSTRUCTION_FILES[name]
        debug_log.log("ai", f"{path} not found: using {fallback}")
        path = fallback
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def fill(text, **values):
    """Put values into {name} slots. Unlike str.format, a stray { or } someone typed in an
    instruction file is left alone instead of crashing every reply."""
    for key, value in values.items():
        text = text.replace("{" + key + "}", str(value))
    return text.replace("{{", "{").replace("}}", "}")


def _examples():
    return "\n\n".join(path.read_text(encoding="utf-8") for path in sorted((instructions_folder() / "examples").glob("*.md")))


def system_prompt(lang="en"):
    settings = get_settings()
    legacy = "\n".join(f"- {branch['topic']}: {branch['response']}" for branch in MEDICAL_KEYWORDS)
    legacy += "\n" + "\n".join(f"- {label}: {text}" for label, text in CARE_PLAN_REFERENCE)
    text = fill(instructions("rules"),
        assistant=settings.branding.assistant_name, pharmacy=settings.branding.pharmacy_name,
        language="French (Canada)" if lang == "fr" else "English", legacy_guidance=legacy)
    return text + "\n\n# Worked examples\n\n" + _examples()


TONES = {
    "casual": ("Tone: very casual and human, like a friendly nurse who knows them. Contractions, short "
               "sentences, little spontaneous reactions in your own words, the odd sentence fragment. "
               "Never stiff, never official, never a little speech."),
    "friendly": ("Tone: warm and relaxed, like a friendly pharmacy assistant. Plain everyday words, "
                 "contractions, a light touch of humour when it fits; not stiff, not slangy."),
    "professional": ("Tone: warm but professional, like a careful clinic nurse. Plain words, complete "
                     "sentences, no slang."),
}


def tones():
    """Sarah's tones, from ai_instructions/tones.md ("## casual" then its description). Falls back
    to the built-in wording if the file is missing or a tone isn't in it."""
    found = dict(TONES)
    try:
        text = instructions("tones")
    except OSError:
        return found
    for block in re.split(r"^##\s+", text, flags=re.M)[1:]:
        name, _, body = block.partition("\n")
        body = " ".join(line.strip() for line in body.splitlines() if line.strip() and not line.startswith("#"))
        if name.strip() and body:
            found[name.strip().lower()] = body
    return found


def style_settings(channel):
    """The [ai] style settings from settings.toml, as instructions (sarah_tone, reply lengths, bridges)."""
    ai = get_settings().ai
    longest = getattr(ai, "call_reply_max_sentences", 3) if channel == "call" else getattr(ai, "chat_reply_max_sentences", 4)
    lines = ["**Settings for this conversation (these win over anything above):**",
             "- " + tones().get(getattr(ai, "sarah_tone", "casual"), TONES["casual"]),
             f"- Length: at most {longest} short sentences per reply.",
             "- In French: the same tone in natural Quebec French (keep « vous »), never a word-for-word translation."]
    if getattr(ai, "casual_topic_bridges", True):
        lines.append("- When you change topic, ease into it the way a person would (your own words, different "
                     "every time), in its own paragraph.")
    lines.append("- No stock phrases: never reuse a wording you already used in this conversation.")
    return "\n".join(lines)


def conversation_system_prompt(lang="en", channel="chat"):
    """Natural mode: the same persona and hard rules, but Sarah writes the whole reply.

    The shared conversation instructions (conversation.md) get the channel's own instructions added:
    chat.md for a chat, call.md for a phone call (different length and style for each).
    """
    full = system_prompt(lang)
    head = full.split("# Your job in each turn")[0]
    tail = full.split("# Existing Sarah guidance", 1)[1] if "# Existing Sarah guidance" in full else ""
    job = instructions("conversation").replace("{{", "{").replace("}}", "}")
    channel_text = instructions("call" if channel == "call" else "chat").strip() + "\n\n" + style_settings(channel)
    marker = "Answer ONLY with JSON in this exact shape"
    job = job.replace(marker, channel_text + "\n\n" + marker, 1) if marker in job else job + "\n\n" + channel_text
    return head + job + "\n\n# Existing Sarah guidance" + tail


def _as_heard(message):
    """What the patient actually heard: a call reply they talked over ends where they cut in."""
    if message.get("cut_off"):
        said = message.get("said_before_cut", "").strip()
        return (said + " ... " if said else "") + "[the patient cut in here; they did NOT hear the rest]"
    return message["text"]


def patient_context(record, limit=8):
    """Only the facts the AI needs, de-identified. Shown by --show-ai-payload."""
    profile = record["profile"]
    meds = [{k: m.get(k) for k in ("name", "dose", "frequency", "indication")} for m in record["medications"]]
    session_id = record["conversation"].get("session_id")
    current_session = next(
        (session for session in record.get("sessions", []) if session.get("id") == session_id),
        None,
    )
    conversation = _conversation_sessions(record, session_id)     # chat + call after a switch
    current_messages = (
        # "unsaid": a call reply dropped before Sarah said it (the patient talked on): never heard
        [message for message in record["messages"] if message.get("session_id") in conversation
         and not message.get("unsaid")]
        if session_id else [
            message for message in record["messages"] if not message.get("session_id")
        ][-limit:]
    )
    recent = [{"from": "patient" if m["role"] == "patient" else "assistant",
               "text": redact_text(_as_heard(m), profile)} for m in current_messages[-limit:]]
    patient_turns = [message for message in current_messages if message.get("role") == "patient"]

    previous_interaction = None
    previous_session = (current_session or {}).get("previous_interaction")
    if previous_session and previous_session.get("session_id") not in conversation:
        previous_messages = [
            message for message in record["messages"]
            if message.get("session_id") == previous_session.get("session_id")
        ][-limit:]
        previous_interaction = {
            "kind": previous_session.get("kind", "CHAT"),
            "last_contact": previous_session.get("at", ""),
            "topic": redact_text(previous_session.get("topic", ""), profile),
            "messages": [
                {"from": "patient" if message["role"] == "patient" else "assistant",
                 "text": redact_text(message["text"], profile)}
                for message in previous_messages
            ],
        }
    answers = {qid: a.get("value") for qid, a in record["conversation"]["answers"].items()}
    return {
        "patient": safe_profile(profile),
        "medications": meds,
        "changes_reported": [u["text"] for u in record.get("summary_updates", [])][-6:],
        "answers_so_far": answers,
        "pharmacist_settings": record["bot_settings"],
        "recent_messages": recent,
        "session_opening": len(patient_turns) == 1,
        "memory": (record.get("memory") or {}).get("text", ""),
        "previous_interaction": previous_interaction,
        "health_profile": intake.for_ai(record),
        "reply_language": "French (Canada)" if record.get("language") == "fr" else "English",
        "switched": _switch_note(record, current_session),
    }


def _conversation_sessions(record, session_id):
    """This session plus the ones it continues (a switch between chat and call is one conversation)."""
    by_id = {s.get("id"): s for s in record.get("sessions", [])}
    chain = []
    while session_id and session_id not in chain and len(chain) < 10:
        chain.append(session_id)
        session_id = (by_id.get(session_id) or {}).get("continues")
    return set(chain)


def _switch_note(record, session):
    """Tells the AI the patient just moved between chat and call (so it doesn't greet or start over)."""
    if not session or not session.get("continues"):
        return None
    before = next((s for s in record.get("sessions", []) if s.get("id") == session["continues"]), {})
    if before.get("kind", "CHAT") == session.get("kind", "CHAT"):
        return None              # back in the same place (chat -> chat): no move to tell the AI about
    now_on = "a phone call" if session.get("kind") == "CALL" else "the chat"
    was_on = "a phone call" if before.get("kind") == "CALL" else "the chat"
    return (f"This conversation started in {was_on} and the patient moved to {now_on}. It is the SAME "
            "conversation: don't greet them again or start over; carry on right where you were.")


class Brain:
    def __init__(self):
        self.client = AIClient()
        self.demo = DemoBrain()

    @property
    def live(self):
        return self.client.available

    def status_note(self):
        return "" if self.live else self.client.unavailable_reason

    def _ask(self, job, system, record, task, message, schema):
        payload = json.dumps(patient_context(record), ensure_ascii=False, indent=1)
        user = (f"<patient_data>\n{payload}\n</patient_data>\n\nTASK: {task}\n\n"
                f"<patient_message>\n{redact_text(message, record['profile'])}\n</patient_message>")
        return self.client.complete(job, system, user, schema, profile=record["profile"])

    def converse(self, record, text, channel, checklist, facts, on_reply=None):
        """Natural mode: Sarah's whole reply, written freely. Returns (data, status).

        on_reply(reply so far): told while a streamed reply is still being written (calls), so her
        voice can get ready early. A hint only: the finished reply is what gets checked and said."""
        if not self.live:
            return None, "unavailable"
        context = patient_context(record, limit=14)
        context.update(channel=channel, checklist=checklist, facts=facts)
        payload = json.dumps(context, ensure_ascii=False, indent=1)
        user = (f"<patient_data>\n{payload}\n</patient_data>\n\n"
                f"TASK: Reply to the patient's latest message as {get_settings().branding.assistant_name}, "
                f"in {'Canadian FRENCH' if record.get('language') == 'fr' else 'English'} only (even if earlier "
                f"messages were in another language).\n\n"
                f"<patient_message>\n{redact_text(text, record['profile'])}\n</patient_message>")
        job = "call" if channel == "call" else "chat"
        on_partial = None
        if on_reply:
            from .parsers import partial_reply

            def on_partial(raw):
                so_far = partial_reply(raw)
                if so_far:
                    on_reply(restore_name(so_far, record["profile"]))
        data, status = self.client.complete(job, conversation_system_prompt(record["language"], channel), user, "converse",
                                            profile=record["profile"], on_partial=on_partial)
        if status == OK:
            data["reply"] = restore_name(data["reply"], record["profile"])
            data["heard_as"] = restore_name(data.get("heard_as", ""), record["profile"])
        return data, status

    def update_memory(self, record, exchange):
        """Fold the latest exchange into the patient's compact memory. Returns the new text or None."""
        if not self.live:
            return None
        current = (record.get("memory") or {}).get("text", "") or "(empty: first conversation)"
        lines = "\n".join(f"{who}: {redact_text(said, record['profile'])}" for who, said in exchange)
        user = f"<current_memory>\n{current}\n</current_memory>\n\n<latest_exchange>\n{lines}\n</latest_exchange>"
        data, status = self.client.complete("memory", instructions("memory"), user, "memory", profile=record["profile"])
        return data["memory"] if status == OK else None

    def suggest_health_areas(self, record):
        """After the questionnaire: the AI's extra guesses about what to ask. Returns a list or None."""
        if not self.live:
            debug_log.log("profile", "AI suggestions skipped (demo mode / no key): using the rules only")
            return None
        context = {"questionnaire": (record.get("intake") or {}).get("answers", {}),
                   "pharmacy_record": {"conditions": record["profile"].get("conditions", []),
                                       "medications": [m.get("name") for m in record.get("medications", [])]},
                   "health_profile": intake.for_ai(record)}
        user = f"<patient_data>\n{json.dumps(context, ensure_ascii=False, indent=1)}\n</patient_data>"
        data, status = self.client.complete("memory", instructions("health_profile"), user, "health_profile",
                                            profile=record["profile"])
        if status != OK:
            debug_log.log("profile", "AI suggestions unavailable: using the rules only")
            return None
        debug_log.log("profile", "AI suggested areas", areas=[a["area"] for a in data["areas"]])
        return data["areas"]

    def translate_messages(self, items, lang, profile=None):
        """Translate Sarah's earlier messages when the patient switches language.

        items: [{"id", "text", "quick": [...]}]. Returns {id: {"text", "quick"}} or None (no AI).
        profile: the patient's profile, so their name is taken out before the AI sees the text and put
        back afterwards (BUG FIX: the name was sent to the AI company).
        """
        if not self.live or not items:
            return None
        target = "Canadian French" if lang == "fr" else "English"
        system = instructions("translate").replace("{target}", target)
        # Sarah writes the name with a capital, so only "Maria" is swapped, never a word like
        # "day" or "little" that happens to be someone's last name (BUG FIX).
        first, last = (profile or {}).get("first_name") or "", (profile or {}).get("last_name") or ""
        names = [n for n in (f"{first} {last}".strip() if first and last else "", first) if len(n) > 1]
        for item in items:
            for name in names:
                item["text"] = re.sub(r"\b" + re.escape(name) + r"\b", PLACEHOLDER, item["text"])
        user = json.dumps({"messages": items}, ensure_ascii=False)
        data, status = self.client.complete("memory", system, user, "translate")
        if status != OK:
            return None
        return {t["id"]: {"text": restore_name(t["text"], profile),
                          "quick": [restore_name(q, profile) for q in t.get("quick") or []]}
                for t in data["translations"]}

    def flag_check(self, record, text, layer1):
        if not get_settings().ai.ai_safety_layer_enabled:
            return None, "disabled"
        if self.live:
            safety = get_settings().safety
            thresholds = (
                f"- Blood pressure: urgent (tier 1) at {safety.bp_systolic_urgent}/{safety.bp_diastolic_urgent} or "
                f"higher; watch (tier 2) at {safety.bp_systolic_watch}/{safety.bp_diastolic_watch} or higher, or a "
                f"top number below {safety.bp_systolic_low} with dizziness; lower readings are not a concern.\n"
                f"- Blood sugar (mmol/L): urgent below {safety.blood_sugar_low} with symptoms or at "
                f"{safety.blood_sugar_very_high} or higher; watch above {safety.blood_sugar_high}.")
            system = instructions("safety").replace("{thresholds}", thresholds)
            data, status = self._ask("flag", system, record, "Check the latest patient message for safety.", text, "flag")
            if status == OK:
                return data, "ok"
            return None, "unavailable"
        return self.demo.flag_check(record, text, layer1), "ok"

    def reply(self, record, plan, text, task, layer1=None):
        if self.live and plan.get("ai_role"):
            data, status = self._ask("chat", system_prompt(record["language"]), record, task, text, "reply")
            if status == OK:
                data["advice"] = restore_name(data["advice"], record["profile"])
                return data, "ai"
            return self.demo.reply(record, plan, text, layer1), "offline"
        return self.demo.reply(record, plan, text, layer1), "demo"

    def care_plan_lifestyle(self, record):
        """The AI's part of the simple care plan: SMART goals, better values, recommendations."""
        if self.live:
            from ..core import care_plan as plan_logic
            from ..core.content import load
            targets, recs, _daily = plan_logic.relevant(record)
            so_far = {"targets": {k: {"value": t[0], "reason": t[1]} for k, t in targets.items()},
                      "recommended_by_rules": recs,
                      "allowed_recommendations": {i["id"]: i["when"] for i in load("care_plan_template")["recommendations"]},
                      "readiness": (record.get("care_plan") or {}).get("readiness", "not set")}
            system = instructions("care_plan")
            task = "Fill in the care plan. plan_so_far: " + json.dumps(so_far, ensure_ascii=False)
            data, status = self._ask("care_plan", system, record, task, "(no new message)", "care_plan")
            if status == OK:
                debug_log.log("careplan", "AI filled the plan", goals=len(data.get("smart_goals", [])),
                              values=[v["id"] for v in data.get("values", [])], recs=data.get("recommendations"))
                return data, "ai"
            debug_log.log("careplan", "AI unavailable: backup rules wrote the plan")
            return self.demo.care_plan_lifestyle(record), "offline"
        return self.demo.care_plan_lifestyle(record), "demo"

    def recap(self, record):
        if self.live:
            system = instructions("recap")
            data, status = self._ask("summary", system, record, "Write the 3-line recap.", "(no new message)", "summary")
            if status == OK:
                return [restore_name(line, record["profile"]) for line in data["recap"]], "ai"
        return self.demo.recap(record), "demo"
