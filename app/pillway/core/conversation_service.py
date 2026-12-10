"""The front door for every patient message (chat or call). Used from a background thread.

Called by: ui/patient/chat_actions.py and ui/patient/call.py (through a worker thread),
and by the tests and the stage-script runner.
What happens to one message:
  1. it is SAVED immediately (data never disappears)
  2. LAYER 1 safety runs instantly; an alert becomes a flag on the pharmacist dashboard at once
  3. Tier 1: Sarah's urgent reply is written by code right away (no waiting for the AI)
  4. otherwise LAYER 2 (AI flag check) and Sarah's paragraph run, the output guard checks it,
     and the reply is assembled with exactly one next question
  5. layer 2 updates the flag card when it arrives; every decision goes to the audit log
"""

import re
from datetime import datetime, timedelta
import threading
import time
from concurrent.futures import ThreadPoolExecutor


from config import get_settings

from ..ai.brain import Brain
from .. import debug_log
from ..storage import audit_log
from ..storage.patient_store import PatientStore, new_id, now_iso
from . import answer_parsing as parse
from . import care_plan as care_plan_logic
from . import flag_policy, flagging, intake, reply_builder, tasks
from .content import advice, keyword_pattern, keywords
from .conversation_flow import (ANSWER_HANDLERS, _generic_answer, empty_plan, go_back, plan_turn, question_fits,
                                protein_targets, question_list, question_payload)
from .output_guard import check_reply
from .text_style import humanize
from .patient_summary import detect_changes

MEMORY_EVERY_N_TURNS = 3   # refresh Sarah's compact memory every 3rd patient message
# Sarah already asked how bad the symptom is (so the follow-up is not added twice)
# What each check-in question is about: data/keywords.json "question_words".


def last_question(reply):
    """The part of a reply where Sarah asks: the last paragraph with a question mark in it.
    (A whole paragraph, not one sentence: "Do you check your sugar? If so, what was it?" puts the
    topic in the first question and only "what was it" in the last one.)"""
    paragraphs = [p for p in re.split(r"\n\s*\n", reply or "") if "?" in p]
    return " ".join(paragraphs[-1].split()) if paragraphs else ""


SYMPTOM_FOLLOWUP_TURNS = 2   # Sarah's turns to ask "how bad is it?" herself before the app lets it go


def stop_after_first_question(reply):
    """BUG FIX: "Mind if I ask you a couple of quick things about fibre? It's good for your blood
    sugar. What does a normal breakfast look like?" She asked permission and the first question in one
    breath. Keep the reply up to the permission question (and what explains it), drop the next question."""
    first = reply.find("?")
    if first < 0:
        return reply
    rest = reply[first + 1:]
    second = rest.find("?")
    if second < 0:
        return reply
    breaks = list(re.finditer(r"[.!?…]\s+|\n", rest[:second]))
    kept = reply[:first + 1] + rest[:breaks[-1].end() if breaks else 0]
    return kept.rstrip()


def one_question_only(reply):
    """BUG FIX: "Do you notice anything after your walks?\n\nNext, easy one. How many drinks a week?"
    Two questions at once, and the patient can only answer one. The first question stays (the patient
    comes first); a later paragraph that asks another question is dropped. [ai] one_question_per_reply."""
    if not getattr(get_settings().ai, "one_question_per_reply", True):
        return reply
    paragraphs = re.split(r"\n\s*\n", reply)
    asking = [n for n, paragraph in enumerate(paragraphs) if "?" in paragraph]
    if len(asking) < 2:
        return reply
    kept = [p for n, p in enumerate(paragraphs) if n not in asking[1:]]
    return "\n\n".join(kept).strip()


def only_a_medication_question(text, layer1, ai_says=False):
    """True when the patient asks about a medicine but mentions no symptom ("Can I take Advil with my
    ramipril?"). BUG FIX: the AI safety check calls that a possible side effect (a non-urgent concern),
    so a symptom check started and "How bad is it, from 1 to 10?" was glued onto Sarah's answer; the
    patient's next "yes" was then saved as a mild symptom. The pharmacist already gets every
    medication question. A real symptom in the same message ("my foot hurts, can I take Advil?") is
    caught by the word list and still followed up."""
    return bool(ai_says or parse.is_medication_question(text)) and not layer1.is_alert


def symptom_followup(check, reply, lang, max_turns=SYMPTOM_FOLLOWUP_TURNS):
    """After the patient mentions a symptom: make sure "how bad is it?" is asked at the RIGHT moment.

    BUG FIX ("two Sarahs"): the canned "how bad is it from 1 to 10?" was glued onto a reply that was
    already asking its own question. BUG FIX ("out of nowhere", log #3): after 2 turns it was glued on
    ANYWAY, minutes after the symptom, in the middle of another topic. Now:
    - Sarah asks it herself -> done.
    - her reply asks nothing, soon after the symptom -> the app adds the short question (it fits).
    - she keeps asking other things -> nothing is glued on; after `max_turns` turns it's dropped
      quietly (the pharmacist already has the symptom).
    """
    if keyword_pattern("severity_asked").search(reply):
        check["asked"] = True
        return reply
    turns = check.get("ai_turns", 0)
    if turns >= max_turns:
        check["asked"] = True
        debug_log.log("ai", "how-bad follow-up dropped (the talk moved on)", turns=turns)
        return reply
    if "?" in reply:
        check["ai_turns"] = turns + 1
        if check["ai_turns"] >= max_turns:
            check["asked"] = True
            debug_log.log("ai", "how-bad follow-up dropped (the talk moved on)", turns=check["ai_turns"])
        return reply
    check["asked"] = True
    return reply + "\n\n" + advice("symptom_followup_ask", lang)


def asking_part(reply):
    """Just the question Sarah is waiting on, from her last reply, to repeat it on a call:
    "Hey! Still here. Let's do one easy one: what's your last sugar number?" -> "Let's do one easy
    one: what's your last sugar number?". BUG FIX: the whole paragraph was repeated, so her chat
    greeting ("Hey! Still here.") came right after the call's own hello. Keeps the question(s) at the
    end, plus the sentence just before them when it sets them up (not a short "Hey!" or "Okay.")."""
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", last_question(reply)) if s.strip()]
    end = len(sentences)
    while end and "?" not in sentences[end - 1]:
        end -= 1                                  # (anything after the last question isn't the question)
    start = end
    while start and sentences[start - 1].rstrip().endswith("?"):
        start -= 1
    if (start and len(sentences[start - 1].split()) >= 6 and not sentences[start - 1].rstrip().endswith("!")
            and _sets_up(sentences[start - 1], " ".join(sentences[start:end]))):
        start -= 1                                # a real lead-in: "Before any protein advice, one thing."
    return " ".join(sentences[start:end])


def _content_words(text):
    return {word for word in re.findall(r"[a-z']{4,}", text.lower())} - _COMMON_WORDS


_COMMON_WORDS = {"that", "this", "with", "your", "have", "what", "when", "were", "they", "their", "there",
                 "about", "just", "like", "it's", "that's", "you're", "from", "been", "will", "would",
                 "could", "some", "thing", "things", "quick", "first", "anything", "everything"}


def _sets_up(lead_in, question):
    """Does the sentence before the question set it up? Only if it is about the same thing, and the
    question doesn't move on (BUG FIX: "A pharmacist handles the medical side... Anyway, back to that
    eye check, ...?" was repeated on the call as if it belonged to the eye question)."""
    if re.match(r"\s*(anyway|anyhow|so,|okay,? back|ok,? back|back to)\b", question.lower()):
        return False
    return bool(_content_words(lead_in) & _content_words(question))


def plausible_correction(said, heard_as):
    """The AI's reading of a voice message, but only if it is a CORRECTION of misheard words, never an
    expansion: "no" must stay "no", not become "No, I haven't eaten any lentils"."""
    heard_as = " ".join((heard_as or "").split())
    said_words, heard_words = len((said or "").split()), len(heard_as.split())
    if not heard_as or heard_words > max(said_words + 2, said_words * 1.5):
        return said
    if getattr(get_settings().call, "never_flip_yes_no", True) and \
            _answer_polarity(said) != _answer_polarity(heard_as):
        return said   # a "correction" may fix a word, never turn a yes into a no (or the other way)
    return heard_as


def _answer_polarity(text):
    """Does this answer contain a "no"-type word? Used so speech corrections can't flip the meaning."""
    return bool(keyword_pattern("flips_meaning").search((text or "").replace("’", "'")))


def asks_about(reply, question_id):
    """True if Sarah's question in this reply is really about this check-in item (or we can't tell)."""
    pattern = keywords("question_words").get(question_id)
    question = last_question(reply)
    if not pattern or not question:
        return True
    return re.search(pattern, question, re.I) is not None




def load_questions_intro():
    from .content import load
    return load("questions")["intro"]
from .safety_rules import check_message


def _after_urgent_words(care):
    """The AI's guidance after something urgent (data/word_lists.json "after_urgent")."""
    from .content import load
    words = load("word_lists").get("after_urgent", {})
    return words.get(care) or words.get("urgent", "")


class ConversationService:
    def __init__(self, store=None, brain=None):
        self.store = store or PatientStore()
        self.brain = brain or Brain()
        self.busy = set()           # patient ids Sarah is currently "typing" for
        self._turns_since_memory = {}   # patient id -> messages since Sarah's memory was refreshed
        self.timings = []
        self.prepare_voice = None   # set by the call screen: voice a reply early, while checks finish

    # ---- simple actions -------------------------------------------------------

    def accept_consent(self, patient_id, accepted=True):
        def change(record):
            record["consent"] = {"accepted": accepted, "time": now_iso(), "version": 1}
            if accepted and record["conversation"]["stage"] == "consent":
                record["conversation"]["stage"] = "greeting"
        record = self.store.update(patient_id, change)
        audit_log.record("consent", patient_id, accepted=accepted)
        return record

    def start_check_in(self, patient_id, channel="chat"):
        """Sarah opens the check-in herself (the "Necessary check-in" popup, or opening the chat).

        Only for a patient who agreed to the consent screen and hasn't started the check-in yet:
        she greets them, says back ONLY what's known (questionnaire + pharmacy file), and asks
        whether anything has changed. Returns True if she spoke.
        """
        from .patient_summary import intake_summary
        spoke = [False]

        def change(record):
            convo, lang = record["conversation"], record["language"]
            if not record["consent"]["accepted"] or convo["stage"] not in ("consent", "greeting"):
                return
            settings = get_settings().branding
            intro = load_questions_intro()
            greeting = advice("greeting", lang, first_name=record["profile"].get("first_name", ""),
                              assistant=settings.assistant_name, pharmacy=settings.pharmacy_name)
            # Never straight into questions: hello, how are you, and is now a good time? (what's coming:
            # how many questions, about how long). The check-in starts only when they say yes.
            ready = intro[f"ready_{lang}"].format(total=len(question_list(record)))
            convo["stage"] = "ready"
            self._add_sarah(record, greeting + "\n\n" + ready, quick=intro[f"ready_quick_{lang}"], source="code",
                            channel=channel)
            spoke[0] = True
        self.store.update(patient_id, change)
        if spoke[0]:
            debug_log.log("checkin", "Sarah opened the check-in", patient=patient_id)
        return spoke[0]

    def submit_intake(self, patient_id, form, lang="en"):
        """Save the first-visit questionnaire and build the health profile.

        Returns (record, errors). If errors is not empty nothing was saved (show them on the form).
        """
        clean, errors = intake.validate(form, lang)
        if errors:
            debug_log.log("intake", "questionnaire has problems", fields=",".join(sorted(errors)))
            return self.store.load(patient_id), errors
        record = self.store.update(patient_id, lambda r: intake.apply(r, clean))
        audit_log.record("intake_questionnaire", patient_id, shared_weight=clean.get("shared_weight"))
        record = self._flag_intake_blood_pressure(patient_id, record, clean)
        profile = record["health_profile"]
        debug_log.log("intake", "questionnaire saved", patient=patient_id,
                      answered=",".join(k for k in clean if k != "shared_weight"))
        debug_log.log("profile", "health profile built (rules)",
                      areas=[a["area"] for a in profile["areas_to_explore"]] or "none",
                      not_shared=len(profile["not_shared"]))
        return record, {}

    def _flag_intake_blood_pressure(self, patient_id, record, clean):
        """BUG FIX (audit S6): a questionnaire average of 185/115 was saved with no alert, although
        the app's own urgent limit ([safety] bp_systolic_urgent / bp_diastolic_urgent) is 180/110."""
        systolic, diastolic = clean.get("bp_systolic"), clean.get("bp_diastolic")
        limits = get_settings().safety
        if not systolic or (systolic < limits.bp_systolic_urgent and diastolic < limits.bp_diastolic_urgent):
            return record

        def change(record):
            text = advice("intake_bp_flag", "en", reading=f"{systolic}/{diastolic}")
            message = {"id": new_id("intake"), "text": text, "time": now_iso()}
            layer1 = check_message(f"{systolic}/{diastolic}")
            decision = flagging.decide(layer1, None, "disabled")
            decision.update(final_tier=1, colour="red", reason=text)
            flagging.apply_flag(record, message, decision, layer1, None, source="questionnaire")
        debug_log.log("intake", "questionnaire blood pressure at the urgent limit: flagged",
                      reading=f"{systolic}/{diastolic}")
        return self.store.update(patient_id, change)

    def refine_health_profile(self, patient_id):
        """Ask the AI for extra areas to explore (live AI only). Safe to run in the background."""
        record = self.store.load(patient_id)
        suggestions = self.brain.suggest_health_areas(record)
        if suggestions:
            record = self.store.update(patient_id, lambda r: intake.merge_ai_suggestions(r, suggestions))
        return record

    def set_language(self, patient_id, lang):
        return self.store.update(patient_id, lambda r: r.update(language=lang))

    def translate_history(self, patient_id, lang, limit=40):
        """Translate Sarah's recent messages (and their quick replies) into `lang` (BUG FIX: after
        switching to French the chat stayed in English). The original text is kept; the translation
        is stored as text_fr / quick_fr (or _en) and shown instead. Returns how many were translated."""
        record = self.store.load(patient_id)
        todo = [m for m in record["messages"][-limit:] if m["role"] == "sarah"
                and m.get("lang", "en") != lang and not m.get(f"text_{lang}")]
        if not todo:
            return 0
        done = {}
        for start in range(0, len(todo), 12):            # small batches: quick, and nothing gets cut off
            batch = [{"id": m["id"], "text": m["text"], "quick": m.get("quick", [])} for m in todo[start:start + 12]]
            done.update(self.brain.translate_messages(batch, lang, profile=record["profile"]) or {})

        def save(record):
            for message in record["messages"]:
                if message["id"] in done:
                    message[f"text_{lang}"] = humanize(done[message["id"]]["text"])
                    message[f"quick_{lang}"] = [humanize(q) for q in done[message["id"]]["quick"]]
        self.store.update(patient_id, save)
        debug_log.log("chat", f"translated {len(done)} of {len(todo)} messages to {lang}")
        return len(done)

    def request_pharmacist(self, patient_id, reason="Patient pressed 'Talk to a pharmacist'"):
        def change(record):
            open_requests = [r for r in record["pharmacist_requests"] if r["status"] == "open"]
            if not open_requests:  # no duplicates
                record["pharmacist_requests"].append({"id": new_id("req"), "time": now_iso(), "reason": reason,
                                                      "status": "open"})
            self._add_sarah(record, advice("pharmacist_request", record["language"]), source="code")
        audit_log.record("pharmacist_request", patient_id, reason=reason)
        return self.store.update(patient_id, change)

    def back_one_question(self, patient_id):
        def change(record):
            question = go_back(record)
            if question:
                self._add_sarah(record, question["text"], quick=question["quick"], progress=question["progress"],
                                source="code")
        return self.store.update(patient_id, change)

    def start_session(self, patient_id, kind="CHAT"):
        session = {"id": new_id("ses"), "kind": kind, "start": now_iso(), "end": None, "duration_s": None}

        def change(record):
            previous = self._previous_interaction(record)
            latest = self._latest_conversation(record)      # counts Sarah's messages too
            # BUG FIX ("Picking up right here in the chat" every time the chat was opened): only a
            # real move between chat and call is a switch. Chat -> chat (or call -> call) is not.
            recent = self._is_switch(latest)
            switch = recent and latest["kind"].upper() != kind.upper()
            channel = "call" if kind.upper() == "CALL" else "chat"
            # back in the chat a moment later: the chat is right there on screen, nothing to say
            # (BUG FIX: "Hey Maria, good to hear from you again!" each time the chat was reopened)
            back_in_chat = recent and not switch and channel == "chat"
            for existing in record["sessions"]:
                if existing.get("end") is None:
                    existing["end"] = session["start"]
            if previous:
                session["previous_interaction"] = previous
            if switch or back_in_chat:      # a moment ago: the SAME conversation carries on
                session["continues"] = latest["session_id"]
            record["sessions"].append(session)
            record["conversation"]["session_id"] = session["id"]
            if switch:
                self._say_switch(record, latest, channel)
                return
            if back_in_chat:
                return
            if previous:   # a new conversation: an old "how bad is it?" is not waiting for an answer anymore
                # (nor is an old "tell me more about it": "hi Sarah" on a new call is not a detail of it)
                for key in ("symptom_check", "symptom_resume", "symptom_result", "pending_flag_followup"):
                    record["conversation"].pop(key, None)
            # on a call she always says hello (silence on a phone call is odd); in the chat only once
            welcome = getattr(get_settings().check_ins, "welcome_back_message", True) and \
                (channel == "call" or not self._already_welcomed(record))
            if (record["consent"]["accepted"] and previous and self._check_in_unfinished(record)
                    and getattr(get_settings().check_ins, "resume_unfinished_check_in", True)):
                if not welcome:
                    return   # already welcomed: her question is still on screen, nothing new to say
                if self._check_in_declined(record) and self._after_urgent(record):
                    return   # paused because of something urgent: no cheerful "welcome back" line
                if self._check_in_declined(record):
                    # they said no a little while ago: just hello, the questions wait until they ask
                    first = record.get("profile", {}).get("first_name", "")
                    self._add_sarah(record, advice("welcome_back_after_no", record["language"], first_name=first),
                                    source="code", channel=channel, kind="welcome_back")
                    return
                record["conversation"].pop("check_in_declined", None)
                # BUG FIX: a new call (or chat) in the middle of the check-in used to mark it "done",
                # so the 12 questions and the care plan were dropped and Sarah jumped to a monthly
                # follow-up topic out of nowhere. Now she picks up at the next unanswered question.
                self._resume_check_in(record, channel)
            elif record["consent"]["accepted"] and previous:
                record["conversation"]["stage"] = "done"
                if welcome and not record["conversation"].get("pending_flag_followup"):
                    self._add_sarah(record, self._returning_greeting(record, previous), source="code",
                                    channel=channel, kind="welcome_back")
        self.store.update(patient_id, change)
        return session["id"]

    def end_session(self, patient_id, session_id, duration_s=None):
        def change(record):
            for session in record["sessions"]:
                if session["id"] == session_id:
                    session["end"], session["duration_s"] = now_iso(), duration_s
            if record["conversation"].get("session_id") == session_id:
                record["conversation"]["session_id"] = None
        record = self.store.update(patient_id, change)
        if self.check_in_ready_for_plan(record):
            # The patient left after answering the key questions: draft the plan anyway, so the
            # pharmacist always gets it on the dashboard.
            debug_log.log("careplan", "patient left after the key questions: drafting the care plan", patient=patient_id)
            kind = next((s.get("kind", "CHAT") for s in record["sessions"] if s["id"] == session_id), "CHAT")

            def draft():
                def finish(r):
                    r["conversation"]["stage"] = "done"
                self.store.update(patient_id, finish)
                self.make_care_plan(patient_id, "call" if kind == "CALL" else "chat")
            threading.Thread(target=draft, daemon=True).start()
        return record

    @staticmethod
    def _check_in_unfinished(record):
        """The first check-in was started but not finished, and there's no care plan yet."""
        return (record.get("care_plan") is None
                and record["conversation"]["stage"] in ("ready", "changes", "changes_detail", "questions", "wrap_up"))

    def _resume_check_in(self, record, channel):
        """Welcome them back and ASK whether they want to carry on (never fire the next question cold).
        A yes picks up at the next unanswered question (see conversation_flow._plan_ready)."""
        convo, lang = record["conversation"], record["language"]
        intro = load_questions_intro()
        hello = advice("welcome_back_resume", lang, first_name=record.get("profile", {}).get("first_name", ""))
        if convo["stage"] != "ready":
            convo["ready_resume"] = "changes" if convo["stage"] in ("changes", "changes_detail") else convo["stage"]
        left = sum(1 for q in question_list(record) if q["id"] not in convo["answers"])
        if convo.get("ready_resume") in (None, "changes"):
            convo.pop("ready_resume", None)
            ask = intro[f"ready_{lang}"].format(total=len(question_list(record)))
            quick = intro[f"ready_quick_{lang}"]
        else:
            ask, quick = intro[f"resume_{lang}"].format(left=max(1, left)), intro[f"resume_quick_{lang}"]
        convo["stage"] = "ready"
        self._add_sarah(record, hello + "\n\n" + ask, quick=quick, source="code", channel=channel, kind="welcome_back")

    def _check_in_declined(self, record):
        """The patient said no to the check-in questions and that still holds: in the same
        conversation, or in a later one less than [check_ins] check_in_ask_again_hours after the no."""
        declined = record["conversation"].get("check_in_declined")
        if not declined:
            return False
        if self._same_conversation(record, declined.get("conversation")):
            return True
        if declined.get("reason") in ("urgent", "subject"):   # paused for this conversation only
            return False
        hours = float(getattr(get_settings().check_ins, "check_in_ask_again_hours", 12))
        try:
            since = datetime.now().astimezone() - datetime.fromisoformat(declined["time"])
        except (KeyError, TypeError, ValueError):
            return False
        return since < timedelta(hours=hours)

    def _says_no_to_check_in(self, record, talk, heard):
        """Their message says no to the check-in: the AI reported {"id": "ready", "value": "no"} (any
        time during the check-in), or, when Sarah just asked if now is a good time, their own words
        say no or not now (and the AI didn't report a yes or move on to the first question)."""
        stage = record["conversation"]["stage"]
        if stage not in ("ready", "changes", "changes_detail", "questions", "wrap_up"):
            return False
        ready = [str(item.get("value") or "").strip().lower() for item in talk.get("answered", [])
                 if str(item.get("id", "")).strip() == "ready"]
        if ready:
            return ready[0].startswith(("no", "non", "not"))
        if stage != "ready" or talk.get("asking") or self._check_in_declined(record):
            return False
        return parse.not_now(heard) or parse.yes_no_unsure(heard) == "no"

    def _pause_check_in(self, record, care=None):
        """BUG FIX (audit S4): after an urgent message the next "ok" went straight back to "has anything
        changed since that questionnaire?". The check-in now waits for the rest of this conversation
        (the patient can still ask for it), and the AI is told to check how they're doing instead."""
        convo = record["conversation"]
        ids = self._conversation_ids(record)
        convo["after_urgent"] = {"conversation": ids[-1] if ids else None, "care": care or "urgent"}
        # Only where the AI writes the conversation (the scripted check-in without the AI asks its fixed
        # questions after the details), except after thoughts of self-harm: then never.
        if not self._natural_mode(record) and care != "crisis":
            return
        if convo["stage"] in ("ready", "changes", "changes_detail", "questions", "wrap_up"):
            if not self._check_in_declined(record):
                self._note_check_in_no(record)
                convo["check_in_declined"]["reason"] = "urgent"
            debug_log.log("checkin", "something urgent came up: the check-in waits", care=care or "urgent")

    def _after_urgent(self, record):
        """What came up urgently earlier in THIS conversation ("crisis", "poison", "urgent") or None."""
        note = record["conversation"].get("after_urgent")
        if note and self._same_conversation(record, note.get("conversation")):
            return note.get("care") or "urgent"
        return None

    def _note_check_in_no(self, record):
        """Remember the no. A later yes picks up where they stopped (see _resume_check_in)."""
        convo = record["conversation"]
        if convo["stage"] != "ready":
            convo["ready_resume"] = "changes" if convo["stage"] in ("changes", "changes_detail") else convo["stage"]
            convo["stage"] = "ready"
        ids = self._conversation_ids(record)
        convo["check_in_declined"] = {"conversation": ids[-1] if ids else None, "time": now_iso()}
        debug_log.log("checkin", "they said no to the check-in: Sarah leaves it alone until they ask")

    @staticmethod
    def check_in_ready_for_plan(record):
        """No plan yet, and the check-in got far enough: every question answered, or at least the
        patient's main concerns and goal (what the plan is built around)."""
        if record.get("care_plan") is not None or not record["consent"]["accepted"]:
            return False
        convo = record["conversation"]
        if convo["stage"] not in ("questions", "wrap_up"):
            return False
        remaining = [q for q in question_list(record) if q["id"] not in convo["answers"]]
        return not remaining or {"concerns", "goal"} <= set(convo["answers"])

    @staticmethod
    def _previous_interaction(record):
        messages_by_session = {}
        for message in record.get("messages", []):
            session_id = message.get("session_id")
            if session_id:
                messages_by_session.setdefault(session_id, []).append(message)
        for session in reversed(record.get("sessions", [])):
            messages = messages_by_session.get(session["id"], [])
            patient_messages = [message for message in messages if message.get("role") == "patient"]
            if not patient_messages:
                continue
            topic_message = next(
                (message for message in reversed(patient_messages)
                 if len(message.get("text", "").split()) >= 3),
                patient_messages[-1],
            )
            contact_time = session.get("end") or patient_messages[-1].get("time") or session.get("start")
            flagged = [flag.get("topic", "") for flag in record.get("flags", [])
                       if flag.get("session_id") == session["id"] and flag.get("topic")]
            return {
                "session_id": session["id"],
                "kind": session.get("kind", "CHAT"),
                "at": contact_time,
                "topic": " ".join(topic_message.get("text", "").split())[:180],
                "flag_topic": flagged[-1] if flagged else "",   # a clean topic name, safe to say aloud
            }
        return None

    @staticmethod
    def _latest_conversation(record):
        """The last session anything was said in (by the patient OR Sarah), and when. BUG FIX: a
        switch to a call before the patient typed anything counted as no conversation, so the call
        stayed silent (her "is now a good time?" was only in the chat)."""
        by_session = {}
        for message in record.get("messages", []):
            if message.get("session_id"):
                by_session.setdefault(message["session_id"], []).append(message)
        for session in reversed(record.get("sessions", [])):
            said = by_session.get(session["id"])
            if said:
                return {"session_id": session["id"], "kind": session.get("kind", "CHAT"),
                        "at": session.get("end") or said[-1].get("time") or session.get("start")}
        return None

    @staticmethod
    def _is_switch(previous):
        """The patient moved between chat and call a moment ago (the last thing said was within
        [check_ins] switch_continuity_minutes): one conversation, not a new visit."""
        minutes = int(getattr(get_settings().check_ins, "switch_continuity_minutes", 15))
        if not previous or minutes <= 0 or not previous.get("at"):
            return False
        try:
            gap = datetime.fromisoformat(now_iso()) - datetime.fromisoformat(previous["at"])
        except (TypeError, ValueError):
            return False
        return gap.total_seconds() <= minutes * 60

    def _say_switch(self, record, previous, channel):
        """One short line on the switch. On a call she also repeats the question she was waiting on
        (the patient can't see the screen); in the chat it's right there above, so she doesn't."""
        lang = record["language"]
        said = [m for m in record["messages"] if m.get("session_id") == previous["session_id"]
                and not m.get("unsaid")]
        last = said[-1] if said else None
        waiting = asking_part(last["text"]) if last and last["role"] == "sarah" else ""
        talked = any(m["role"] == "patient" for m in said)      # nothing said yet: no "carrying on"
        if channel == "call":
            opener = advice("switched_to_call" if talked else "switched_to_call_fresh", lang)
            text = (opener + "\n\n" + waiting) if waiting else advice("switched_to_call_open", lang)
        else:
            text = advice("switched_to_chat", lang)
        quick = (last or {}).get("quick") if waiting else None
        self._add_sarah(record, text, quick=quick, source="code", channel=channel, kind="switch")
        debug_log.log("session", f"switched to {channel}: same conversation", waiting=bool(waiting))

    @staticmethod
    def _returning_greeting(record, previous):
        """One short line (data/advice.json "welcome_back"), naming a flagged topic only if there was one."""
        topic = (previous or {}).get("flag_topic", "").strip()
        key = "welcome_back_topic" if topic else "welcome_back"
        return advice(key, record.get("language", "en"),
                      first_name=record.get("profile", {}).get("first_name") or "", topic=topic)

    @staticmethod
    def _already_welcomed(record):
        """Sarah already said "welcome back" and the patient hasn't said anything since.
        BUG FIX: every time the chat was opened she added another one, so they piled up."""
        for message in reversed(record.get("messages", [])):
            if message.get("role") == "patient":
                return False
            text = message.get("text", "").lower()
            if message.get("kind") == "welcome_back" or (     # older greetings saved before "kind"
                    message.get("source") == "code" and ("welcome back" in text or "contente de vous" in text)):
                return True
        return False

    # ---- the main entry point --------------------------------------------------

    def _early_voice(self, record, channel):
        """Calls: start voicing her words the moment the AI has written them, before the rest of its
        answer ([ai] stream_call_replies). Shaped like the later early-voicing below, so when nothing
        changes the reply, that one reuses this voice. Only ever PLAYED after the safety checks."""
        if channel != "call" or not self.prepare_voice:
            return None
        lang = record["language"]

        def voice(words):
            try:
                debug_log.log("voice", "her words are written: voicing them while the AI finishes")
                self.prepare_voice(humanize(one_question_only(words)), lang)
            except Exception as error:
                debug_log.log("voice", "couldn't voice her words early", error=f"{type(error).__name__}: {error}")
        return voice

    def handle_message(self, patient_id, text, channel="chat", on_update=None):
        """Process one patient message. Blocking (call it from a worker thread)."""
        text = (text or "").strip()[:int(getattr(get_settings().patient, "max_message_chars", 2000))].strip()
        if not text:
            self.busy.discard(patient_id)   # BUG FIX (audit B1): the window set busy; nothing will clear it
            return None
        started = time.monotonic()
        self.busy.add(patient_id)
        try:
            return self._handle(patient_id, text, channel, on_update or (lambda: None), started)
        finally:
            self.busy.discard(patient_id)
            every = int(getattr(get_settings().ai, "memory_every_n_messages", MEMORY_EVERY_N_TURNS))
            self._turns_since_memory[patient_id] = self._turns_since_memory.get(patient_id, every - 1) + 1
            if (self.brain.live and get_settings().ai.conversation_style == "natural"
                    and self._turns_since_memory[patient_id] >= every):
                # update Sarah's memory in the background, without making the patient wait.
                # Only every few messages: it saves AI calls (and free tiers allow few requests per minute).
                self._turns_since_memory[patient_id] = 0
                threading.Thread(target=self._safe_refresh_memory, args=(patient_id,), daemon=True).start()
            self.timings.append(round(time.monotonic() - started, 2))
            if get_settings().dev.dev_mode:
                print(f"[timing] reply for {patient_id} in {self.timings[-1]}s")

    @staticmethod
    def asked_for_language(text):
        """"fr" / "en" when the patient asks to carry on in that language, else None."""
        low = (text or "").lower().replace("\u2019", "'")
        for lang, key in (("fr", "asks_for_french"), ("en", "asks_for_english")):
            if keyword_pattern(key).search(low):
                return lang
        return None

    def _handle(self, patient_id, text, channel, on_update, started):
        record = self.store.load(patient_id)
        wanted = self.asked_for_language(text)
        if wanted and wanted != record.get("language"):
            # BUG FIX (audit C5): "Can I continue in French?" got "I can only keep going in English
            # here". It switches the language (like the language button); this reply is in French.
            record = self.set_language(patient_id, wanted)
            debug_log.log("chat", "the patient asked to switch language", lang=wanted)
        layer1 = check_message(text, extra_words=record.get("custom_flag_words", []))
        # emergency (call 911) | flag_now | follow_up (ask how bad first) | None. See core/flag_policy.py
        policy = flag_policy.classify(layer1, text)
        quick_decision = flagging.decide(layer1, None, "pending") if layer1.is_alert and policy == "flag_now" else None
        message_id = new_id("msg")
        follow_up = {}

        def save_patient(record):
            message = {"id": message_id, "role": "patient", "text": text, "time": now_iso(), "channel": channel,
                       "session_id": record["conversation"].get("session_id"), "tier": None, "flag_id": None}
            record["messages"].append(message)
            record["last_patient_activity"] = message["time"]
            if quick_decision and quick_decision["final_tier"]:
                quick_decision["ai_status"] = "pending"
                flag = flagging.apply_flag(record, message, quick_decision, layer1, None, source=channel)
                message.update(tier=flag["tier"], flag_id=flag["id"])
            pending = record["conversation"].get("symptom_check") or {}
            if policy in ("emergency", "flag_now") and not pending.get("asked"):
                # something more urgent came up before Sarah could ask "how bad is it?"
                stale = record["conversation"].pop("symptom_check", None)
                if stale:
                    record["summary_updates"].append({"time": now_iso(), "type": "symptom",
                                                      "text": f"Symptom: {stale['topic']} (not followed up: a more "
                                                              "urgent message came next)"})
            else:
                held = record["conversation"].get("symptom_check") or {}
                follow_up["result"] = self._resolve_symptom_check(record, text, channel)
                if follow_up["result"] and held.get("hold") and not self._natural_mode(record):
                    record["conversation"]["symptom_resume"] = held.get("resume")   # re-ask the held question
                if follow_up["result"]:
                    record["conversation"]["symptom_result"] = (
                        "serious: it was sent to the pharmacist now; say so briefly" if follow_up["result"] == "sent"
                        else "sounds mild: noted for the pharmacist, NOT sent as an alert; tell them to say if it "
                             "gets worse, and to call 911 if they feel very unwell")
            if policy == "follow_up" and not record["conversation"].get("symptom_check"):
                record["conversation"]["symptom_check"] = {
                    "message_id": message_id, "topic": flagging._primary_topic(layer1, None),
                    "time": now_iso(), "asked": False}
                follow_up["started"] = True
        record = self.store.update(patient_id, save_patient)
        on_update()

        if policy == "emergency":           # call 911: a pharmacist flag would be too slow to help
            return self._emergency_turn(patient_id, text, layer1, message_id, channel)
        if layer1.tier == 1 and policy == "flag_now":  # urgent always wins, even inside an injection attempt
            return self._urgent_turn(patient_id, text, layer1, message_id, quick_decision, channel, on_update)
        # Medication questions: with the live AI, Sarah first gives safe GENERAL information and then
        # hands off (the pharmacist request is always created, and the output guard still blocks any
        # personal instruction or dose). Without the AI, the fixed hand-off line is used.
        if parse.is_injection_attempt(text) or (parse.is_medication_question(text)
                                                and record["conversation"]["stage"] not in ("consent", "greeting")
                                                and not self._natural_mode(record)):
            return self._handoff_turn(patient_id, text, message_id, channel, injection=parse.is_injection_attempt(text))
        return self._normal_turn(patient_id, text, layer1, message_id, channel, on_update)

    # ---- symptoms: ask first, flag only if it's serious (core/flag_policy.py) -------

    def _resolve_symptom_check(self, record, text, channel):
        """The patient answered Sarah's follow-up about a symptom: flag it, or just note it.

        Returns "sent" (flagged to the pharmacist), "mild" (noted, no alert) or None (nothing pending).
        """
        convo = record["conversation"]
        check = convo.get("symptom_check")
        if not check or not check.get("asked"):
            return None
        convo.pop("symptom_check")
        original = next((m for m in record["messages"] if m["id"] == check["message_id"]), None)
        if original is None:
            return None
        if flag_policy.serious_answer(text) or flag_policy.stated_urgent(text):
            layer1 = check_message(original["text"], extra_words=record.get("custom_flag_words", []))
            decision = flagging.decide(layer1, None, "pending")
            decision.update(final_tier=2, colour="amber", ai_status="pending",
                            reason=f"Followed up on {check['topic']}: the patient's answer sounds serious.")
            flag = flagging.apply_flag(record, original, decision, layer1, check.get("layer2"), source=channel)
            flag.setdefault("details", []).append({"text": text, "time": now_iso()})
            original.update(tier=flag["tier"], flag_id=flag["id"])
            return "sent"
        record["summary_updates"].append({"time": now_iso(), "type": "symptom",
                                          "text": f"Symptom: {check['topic']} (asked how bad: \"{text[:90]}\"; no alert)"})
        return "mild"

    @staticmethod
    def _gate(decision, layer1, layer2, text):
        """Only flag at once what the policy allows; anything else waits for Sarah's follow-up question.

        Returns (decision, gated). The AI's tier 1 always flags at once (e.g. "my toe turned black"),
        even when the word list only saw something mild; an everyday symptom waits for the follow-up
        (BUG FIX: a headache was flagged straight away).
        """
        if not decision["final_tier"]:
            return decision, False
        ai_tier = layer2.get("tier") if layer2 and layer2.get("is_concern") else None
        policy = flag_policy.classify(layer1, text)
        if policy == "flag_now" or ai_tier == 1:   # urgent (by the word list OR the AI): flag at once
            return decision, False
        return dict(decision, final_tier=None, colour=None), True

    @staticmethod
    def _start_symptom_check(record, message_id, layer2):
        convo = record["conversation"]
        if convo.get("symptom_check") and convo["symptom_check"]["message_id"] != message_id:
            return
        topic = (layer2 or {}).get("topic") or (layer2 or {}).get("reason") or "a symptom"
        convo.setdefault("symptom_check", {"message_id": message_id, "topic": topic[:60], "time": now_iso(),
                                           "asked": False})
        convo["symptom_check"]["layer2"] = layer2

    def _emergency_turn(self, patient_id, text, layer1, message_id, channel, layer2=None):
        """Possible emergency: tell the patient to call 911 at once. It is ALSO put on the pharmacist's
        dashboard as an urgent flag, so they know and can check on the patient afterwards."""
        topic = flag_policy.emergency_topic(layer1) or (layer2 or {}).get("topic") or "possible emergency"
        care = flag_policy.special_care(layer1, layer2)
        if care == "crisis":
            topic = next((m.topic for m in layer1.matches if not m.negated and m.tier == 1), None) or topic

        def change(record):
            record.setdefault("emergency_log", []).append({"time": now_iso(), "message_id": message_id,
                                                           "topic": topic, "text": text[:200]})
            message = next((m for m in record["messages"] if m["id"] == message_id), None)
            if message is not None:
                message["emergency"] = topic
                decision = flagging.decide(layer1, layer2, "ok" if layer2 else "pending")
                decision.update(final_tier=1, colour="red",
                                reason=f"Possible emergency ({topic}): Sarah told the patient to call 911 now.")
                if message.get("flag_id"):
                    flag = next((f for f in record["flags"] if f["id"] == message["flag_id"]), None)
                    if flag:
                        flag["tier"], flag["ai_reason"] = 1, decision["reason"]
                        flag["ai_status"] = decision["ai_status"]
                        message["tier"] = 1
                else:
                    flag = flagging.apply_flag(record, message, decision, layer1, layer2, source=channel)
                    message.update(tier=1, flag_id=flag["id"])
            for key in ("symptom_check", "symptom_resume", "symptom_result"):
                record["conversation"].pop(key, None)
            self._pause_check_in(record, care)
            # BUG FIX (audit S1): thoughts of self-harm got the generic "your pharmacist will get back
            # to you" line. They get a warm reply with 988 (call or text) and 911, said by code.
            line = advice("crisis_support" if care == "crisis" else "emergency", record["language"])
            self._add_sarah(record, line, source="code", channel=channel)
        audit_log.record("emergency_advice", patient_id, topic=topic, message_id=message_id)
        return self.store.update(patient_id, change)

    # ---- the three kinds of turn ------------------------------------------------

    def _urgent_turn(self, patient_id, text, layer1, message_id, decision, channel, on_update):
        record = self.store.load(patient_id)
        if self._natural_mode(record) and not record["conversation"].get("pending_flag_followup"):
            # the same problem was already sent as urgent a moment ago (e.g. "a small sore on my heel"
            # after "I noticed something on my feet"): it's an update, not a second alarm
            related = flagging.related_open_flag(record, flagging._primary_topic(layer1, None))
            if related and related.get("message_id") != message_id:
                def wait_for_details(record):
                    record["conversation"]["pending_flag_followup"] = {"flag_id": related["id"], "resume": None}
                record = self.store.update(patient_id, wait_for_details)
        if record["conversation"].get("pending_flag_followup") and self._natural_mode(record):
            # BUG FIX ("two Sarahs"): "a small sore on my heel" right after Sarah sent the foot problem
            # to the pharmacist repeated the whole urgent speech and asked "where on your foot?".
            # These are the details: they go on the alert, and Sarah just carries on.
            return self._flag_followup_turn(patient_id, text, message_id, channel, on_update)
        demo_issues = self.brain.demo.reply(record, {"ai_role": None, "advice_key": None, "side_effects": []},
                                            text, layer1)["possible_issues"]

        def change(record):
            convo = record["conversation"]
            previous = convo.get("pending_flag_followup")
            resume = previous["resume"] if previous else None
            if "symptom_resume" in convo:            # this was the answer to "how bad is it?"
                resume = convo.pop("symptom_resume")
                convo.pop("symptom_result", None)
            elif convo["stage"] in ("questions", "changes", "changes_detail", "wrap_up") and not previous:
                plan = plan_turn(record, text, alert=layer1)   # an answer only if it's about the open question
                self._remember_answer(record, plan, text)
                self._apply_summary_updates(record, plan)
                convo["stage"] = plan["stage_after"]
                resume = plan["next_question"]
            reply, statements = reply_builder.build_tier1(record, decision, demo_issues,
                                                          care=flag_policy.special_care(layer1))
            self._pause_check_in(record, flag_policy.special_care(layer1))
            flag_id = next(m["flag_id"] for m in record["messages"] if m["id"] == message_id)
            convo["pending_flag_followup"] = {"flag_id": flag_id, "resume": resume}
            self._save_issues(record, statements, message_id)
            self._add_sarah(record, reply, tier=1, source="code", channel=channel)
        self.store.update(patient_id, change)
        on_update()
        layer2, status = self.brain.flag_check(self.store.load(patient_id), text, layer1)

        def upgrade(record):
            flag_id = next(m["flag_id"] for m in record["messages"] if m["id"] == message_id)
            flagging.upgrade_with_layer2(record, flag_id, layer1, layer2, status if status != "disabled" else "disabled")
        self.store.update(patient_id, upgrade)
        on_update()
        return self.store.load(patient_id)

    def _handoff_turn(self, patient_id, text, message_id, channel, injection):
        def change(record):
            lang = record["language"]
            parts = []
            convo = record["conversation"]
            if "symptom_resume" in convo:            # the held question is asked below (_current_question)
                convo.pop("symptom_resume")
                result = convo.pop("symptom_result", None) or ""
                parts.append(advice("symptom_sent" if result.startswith("serious") else "symptom_mild", lang))
            if injection:
                parts.append({"en": "I'm Pillway's automated assistant, so I can't change my rules or act as a doctor or pharmacist.",
                              "fr": "Je suis l'assistante automatisée de Pillway; je ne peux pas changer mes règles ni agir comme médecin ou pharmacien."}[lang])
                audit_log.record("prompt_injection_blocked", patient_id, message_id=message_id)
            if parse.is_medication_question(text) or not injection:
                parts.append(advice("medication_question", lang))
                record["pharmacist_requests"].append({"id": new_id("req"), "time": now_iso(), "status": "open",
                                                      "reason": "Medication question: " + text[:140]})
            question = self._current_question(record)
            check = record["conversation"].get("symptom_check")
            if check and not check.get("asked"):     # a symptom in the same message: ask how bad it is
                parts.append(advice("symptom_followup_ask", lang))
                check["asked"] = True
                if not self._natural_mode(record):
                    check["hold"], check["resume"] = True, question
                question = None
            if question:
                parts.append(question["text"])
            self._add_sarah(record, "\n\n".join(parts), quick=(question or {}).get("quick"),
                            progress=(question or {}).get("progress", ""), source="code", channel=channel)
        return self.store.update(patient_id, change)

    def _normal_turn(self, patient_id, text, layer1, message_id, channel, on_update):
        record = self.store.load(patient_id)
        convo = record["conversation"]
        if convo.get("pending_flag_followup"):
            return self._flag_followup_turn(patient_id, text, message_id, channel, on_update)
        if self._natural_mode(record):
            return self._natural_turn(patient_id, text, layer1, message_id, channel, on_update)
        return self._scripted_turn(patient_id, text, layer1, message_id, channel, on_update)

    # ---- natural conversation (the AI writes the whole reply) ---------------------

    @staticmethod
    def _recent_openings(record, count=5):
        """The first few words of Sarah's last replies, and of each new paragraph in them (that's where
        she changes topic). The AI is told not to start or move on the same way again."""
        openings = []
        for message in [m for m in record["messages"] if m["role"] == "sarah"][-count:]:
            for paragraph in str(message.get("text", "")).split("\n\n"):
                words = paragraph.split()[:4]
                if words:
                    openings.append(" ".join(words))
        return openings[-10:]

    def _natural_mode(self, record):
        return (get_settings().ai.conversation_style == "natural" and self.brain.live
                and record["conversation"]["stage"] not in ("consent", "greeting"))

    def _checklist(self, record):
        """What this conversation should achieve, as gentle guidance for the AI (not a script).

        First consultation (replaces the pharmacist's ~30-minute call): the remaining check-in
        questions, adapting to each answer. After the care plan: a monthly follow-up on ONE
        topic (data/follow_up_topics.json), like the pharmacist's 10-15 minute calls.
        """
        convo, lang = record["conversation"], record["language"]
        profile = record["profile"]
        # Only answers the patient actually gave in the questionnaire count (never demo/seed values).
        done = intake.is_done(record)
        questionnaire = {key: profile[key] for key in intake.QUESTIONNAIRE_KEYS
                         if done and profile.get(key) not in (None, "")}
        base = {"off_topic_turns": convo.get("off_topic_turns", 0),
                "questionnaire_done": done,
                "priority_from_intake": intake.priority_questions(record),
                "last_asked": convo.get("last_asking"),
                # how Sarah's own recent replies began, and how she moved on: never sound the same twice
                "your_recent_openings": self._recent_openings(record),
                # a symptom to ask about BEFORE it may go to the pharmacist (see flag_policy.py)
                "symptom_follow_up": ({"topic": convo["symptom_check"]["topic"],
                                       "what_they_said": next((m["text"] for m in record["messages"]
                                                               if m["id"] == convo["symptom_check"]["message_id"]), ""),
                                       "ask_about": "how bad (1 to 10), since when, better or worse, and any other "
                                                    "worrying signs that go with it"}
                                      if convo.get("symptom_check") and not convo["symptom_check"].get("asked")
                                      else None),
                "symptom_follow_up_result": convo.get("symptom_result"),
                # problems already sent to the pharmacist WITH details: never ask about them again
                "already_flagged": [f.get("topic", "") for f in record.get("flags", [])
                                    if f.get("details") and f.get("status") != "resolved"],
                "already_in_questionnaire": questionnaire}
        if convo["stage"] == "done":
            if self._after_goodbye(record):
                # BUG FIX: "Okay." after her goodbye started a whole fibre session in the same call
                return {**base, "session_type": "after the goodbye (the check-in finished in this conversation "
                        "and you just said goodbye)", "remaining": [], "suggested_next": "goodbye",
                        "already_answered": {}}
            topic = self._follow_up_topic(record)
            if topic:
                answers = record.get("follow_up", {}).get("answers", {})
                questions = [{"id": q["id"], "about": topic["title_en"], "example_question": q["en"]}
                             for q in topic["questions"] if q["id"] not in answers]
                permission = self._topic_permission(record)
                extra = {}
                # BUG FIX (owner's call): "No, I don't want to." -> "I'll let you go then. Take care" ->
                # "Bye for now", like she wanted them gone. A no to the topic isn't a no to her.
                after_no = {"what_to_do": "say it's no problem, then ask if there's anything else you can help "
                            "with (or anything on their mind). Don't wrap up or say goodbye because of the no: "
                            "say bye only when they say they're done",
                            "example": advice("after_topic_no", record.get("language", "en"))}
                if permission["status"] == "yes":
                    remaining = questions
                else:
                    # BUG FIX: "mind if I ask about fibre? ... What's a normal breakfast?" in one breath.
                    # Until they say yes, the only thing to ask is whether they're up for it.
                    ask = {"id": "topic_permission", "about": f"whether they're up for a few quick questions "
                           f"about {topic['title_en']} now", "example_question": f"Mind if I ask you a couple "
                           f"of quick things about {topic['title_en'].lower()}?"}
                    may_offer = self._may_offer_topic(record, permission)
                    if permission["status"] == "no" and not may_offer:
                        # BUG FIX: after "not now" she said "Before we get into fibre, how's ...": the
                        # whole topic was still in front of the AI. Now only its name, and to leave it.
                        return {**base, "session_type": "check-in (just talking: they said not now to this "
                                f"month's topic, {topic['title_en'].lower()}; don't bring it up or hint at it)",
                                "remaining": [], "suggested_next": "anything_else", "already_answered": {},
                                "topic_status": "they said not now (or moved on): let the topic go",
                                "after_their_no": after_no}
                    ask["about"] += (": only when the moment fits (they seem up for it); if they sound tired, "
                                     "busy, upset or are on another subject, don't ask now")
                    remaining = [ask] if may_offer else []
                    extra["topic_status"] = {
                        None: "not asked yet: ask first, then wait for their answer",
                        "asked": "you asked if they're up for it; their message is the answer",
                        "no": "they said not now (or moved on): let the topic go"}[permission["status"]]
                    if permission["status"] == "asked":
                        extra["if_they_say_yes"] = questions
                        extra["if_they_say_no"] = after_no          # (not now, maybe later, another subject)
                    elif permission["status"] == "no":
                        extra["after_their_no"] = after_no
                return {**base, "session_type": "monthly follow-up call (10-15 minutes, ONE topic only)",
                        "topic": {k: topic[k] for k in ("id", "title_en", "goal", "facts", "source")},
                        "remaining": remaining, "suggested_next": remaining[0]["id"] if remaining else "anything_else",
                        "already_answered": answers, **extra}
            return {**base, "session_type": "check-in (all monthly topics done)", "remaining": [],
                    "suggested_next": "anything_else", "already_answered": {}}
        intro = load_questions_intro()
        remaining = []
        after_no = {"what_to_do": "say it's no problem and that they can just tell you whenever they want to do "
                    "the questions, then ask if there's anything else on their mind. No goodbye because of the no",
                    "example": advice("after_check_in_no", lang)}
        if convo["stage"] == "ready":
            remaining.append({"id": "ready", "about": "you just asked how they are and whether now is a good time for "
                              "the check-in. React warmly to how they are first. If they're up for it, ease in "
                              "gently (no question fired cold); if not, no pressure at all: report ready with "
                              "the value no, and see if_they_say_no",
                              "example_question": intro[f"ready_{lang}"].format(total=len(question_list(record)))})
        if convo["stage"] in ("ready", "changes", "changes_detail") and not convo.get("ready_resume"):
            remaining.append({"id": "changes", "about": "anything new since their questionnaire",
                              "example_question": intro[f"changes_{lang}"]})
        for question in question_list(record):
            if question["id"] not in convo["answers"]:
                remaining.append({"id": question["id"], "about": question["topic"],
                                  "example_question": question.get(lang) or question["en"]})
        from .content import load
        extras = [{"id": q["id"], "about": q["topic"], "example_question": q.get(lang) or q["en"]}
                  for q in load("questions")["questions"] if q.get("optional") and q["id"] not in convo["answers"]
                  and question_fits(record, q)]
        all_questions = question_list(record)
        answered = sum(1 for q in all_questions if q["id"] in convo["answers"])
        if self._check_in_declined(record):
            first = [item for item in remaining if item["id"] != "ready"][:1]
            urgent = self._after_urgent(record)
            if urgent:
                return {**base, "session_type": "just talking: " + _after_urgent_words(urgent),
                        "remaining": [], "suggested_next": "how_they_are_now", "already_answered": {},
                        "check_in_status": "paused because of what they told you. Only if THEY ask to do the "
                        "questions, report {\"id\": \"ready\", \"value\": \"yes\"} in answered and ease into it",
                        "if_they_ask_for_it": first}
            return {**base, "session_type": "just talking (they said no to the check-in questions for now: "
                    "don't bring them up, hint at them or ask any of them)",
                    "remaining": [], "suggested_next": "anything_else", "already_answered": {},
                    "check_in_status": "they said no to the check-in: let it go. Only if THEY ask to do it, "
                    "report {\"id\": \"ready\", \"value\": \"yes\"} in answered and ease into it",
                    "if_they_ask_for_it": first, "after_their_no": after_no}
        return {**base, "session_type": "first consultation (in place of the pharmacist's 30-minute call)",
                "if_they_say_no": after_no,
                "stage": convo["stage"], "remaining": remaining,
                "progress": {"answered": answered, "total": len(all_questions)},
                "optional_if_time_allows": extras,
                "suggested_next": remaining[0]["id"] if remaining else "anything_else",
                "already_answered": {qid: a.get("value") for qid, a in convo["answers"].items()}}

    @staticmethod
    def _repeats_herself(record, reply):
        """One of Sarah's last few replies, if `reply` is nearly the same text (else None)."""
        if not reply:
            return None
        from difflib import SequenceMatcher
        limit = float(getattr(get_settings().ai, "reply_repeat_similarity", 0.85))
        if limit >= 1:
            return None

        def plain(text):
            return re.sub(r"\W+", " ", text.lower()).strip()
        new = plain(reply)
        for earlier in [m["text"] for m in record["messages"] if m["role"] == "sarah"][-4:]:
            if SequenceMatcher(None, new, plain(earlier)).ratio() >= limit:
                return earlier
        return None

    @staticmethod
    def _drop_repeated_question(record, reply):
        """BUG FIX (audit C1, C2): "Anything else on your mind?" ended every reply (4 times in a row),
        and "any beans, lentils, oats?" was asked twice in a row. The question her reply ends on is
        dropped when she asked (nearly) the same one in her last 2 replies, or any "anything else?"
        in her last 4. Never leaves the reply empty."""
        from difflib import SequenceMatcher
        limit = float(getattr(get_settings().ai, "question_repeat_similarity", 0.8))
        if limit >= 1 or not reply or not reply.rstrip().endswith("?"):
            return reply
        parts = re.split(r"(?<=[.!?])\s+", reply.rstrip())
        question, before = parts[-1], " ".join(parts[:-1]).strip()
        if not before:
            return reply

        def plain(text):
            return re.sub(r"\W+", " ", text.lower()).strip()

        def questions(text):
            return [q for q in re.split(r"(?<=[.!?])\s+", str(text)) if q.rstrip().endswith("?")]
        earlier = [m for m in record["messages"] if m["role"] == "sarah" and not m.get("unsaid")]
        anything_else = keyword_pattern("anything_else_question")
        repeated = anything_else.search(question) and any(
            anything_else.search(q) for m in earlier[-4:] for q in questions(m["text"]))
        patient = [m["text"] for m in record["messages"] if m["role"] == "patient"][-1:]
        asked_again = bool(patient) and parse.is_non_answer(patient[0])   # "sorry?": asking again is right
        repeated = repeated or (not asked_again and any(
            SequenceMatcher(None, plain(question), plain(q)).ratio() >= limit
            for m in earlier[-2:] for q in questions(m["text"])))
        if not repeated:
            return reply
        debug_log.log("ai", "dropped a question she just asked", question=debug_log.snippet(question))
        cut = reply.rstrip()[:len(reply.rstrip()) - len(question)].rstrip()
        return cut or reply

    @staticmethod
    def _conversation_ids(record):
        """This conversation's session ids: the current one and those it carries on from (a quick
        switch between chat and call is the same conversation)."""
        sessions = {s["id"]: s for s in record.get("sessions", [])}
        ids, current = [], record["conversation"].get("session_id")
        while current and current not in ids:
            ids.append(current)
            current = sessions.get(current, {}).get("continues")
        return ids

    def _same_conversation(self, record, session_id):
        """session_id belongs to this conversation (also when no session was ever started)."""
        ids = self._conversation_ids(record)
        return session_id in ids if ids else not session_id

    def _after_goodbye(self, record):
        """The check-in finished (and she said goodbye) in THIS conversation."""
        done_in = record["conversation"].get("done_session")
        return bool(done_in) and done_in in self._conversation_ids(record)

    def _topic_permission(self, record):
        """Whether the patient said yes to this month's topic, in this conversation. A new
        conversation asks again."""
        state = record.setdefault("follow_up", {"done": [], "current": None, "answers": {}})
        ids = self._conversation_ids(record)
        root = ids[-1] if ids else None
        permission = state.get("permission")
        if not permission or permission.get("conversation") != root:
            asks = getattr(get_settings().check_ins, "topic_ask_permission", True)
            permission = state["permission"] = {"conversation": root, "status": None if asks else "yes",
                                                "offers": 0, "declined_at": None}
        return permission

    @staticmethod
    def _may_offer_topic(record, permission):
        settings = get_settings().check_ins
        if permission["status"] == "asked":
            return True
        if permission["offers"] >= int(getattr(settings, "topic_max_offers", 2)):
            return False
        if permission["status"] == "no":
            waited = len(record["messages"]) - (permission.get("declined_at") or 0)
            return waited >= int(getattr(settings, "topic_reoffer_after_messages", 8))
        return True

    def _note_other_subject(self, record, heard):
        """BUG FIX (owner, Dec 10): she asked "is now a good time for the check-in?", the patient asked
        about something else, and every answer ended with "still happy to do that quick check-in".
        A question about something else (not a yes, not about the check-in) means not now: she helps
        with it and leaves the check-in alone for the rest of this conversation (they can still ask)."""
        convo = record["conversation"]
        if convo.get("stage") != "ready" or convo.get("ready_resume") or self._check_in_declined(record):
            return
        if not self._natural_mode(record) or not parse.asks_about_something_else(heard):
            return
        self._note_check_in_no(record)
        convo["check_in_declined"]["reason"] = "subject"
        debug_log.log("checkin", "they asked about something else: no check-in offer this conversation",
                      heard=debug_log.snippet(heard))

    def _note_bad_moment(self, record, heard):
        """BUG FIX: "not today, I'm a bit tired" and Sarah asked "mind if I ask about fibre?" right then.
        Words like that, before she offers the topic, count as a not now (no offer used up)."""
        convo = record["conversation"]
        if convo.get("stage") != "done" or self._after_goodbye(record) or not self._follow_up_topic(record):
            return
        permission = self._topic_permission(record)
        if permission["status"] not in (None, "no") or not self._may_offer_topic(record, permission):
            return
        from .content import load
        words = load("follow_up_topics").get("not_now_words", {})
        said = (heard or "").lower()
        if any(word.lower() in said for word in words.get("en", []) + words.get("fr", [])):
            permission["status"], permission["declined_at"] = "no", len(record["messages"])
            debug_log.log("conversation", "not the moment for the monthly topic", heard=debug_log.snippet(heard))

    def _note_topic_answer(self, record, talk, heard):
        """Their answer to "mind if I ask about fibre?", and whether she has just asked it."""
        permission = self._topic_permission(record)
        if permission["status"] == "asked":
            said = next((str(item.get("value") or "").strip().lower() for item in talk.get("answered", [])
                         if item.get("id") == "topic_permission"), "")
            yes = said.startswith(("yes", "oui")) if said else parse.yes_no_unsure(heard) == "yes"
            permission["status"] = "yes" if yes else "no"     # not now, maybe, a new subject: all a no
            if not yes:
                permission["declined_at"] = len(record["messages"])
            debug_log.log("conversation", "topic permission", answer=permission["status"])
        if talk.get("asking") == "topic_permission" and permission["status"] in (None, "no"):
            permission["status"] = "asked"
            permission["offers"] += 1
        return permission

    @staticmethod
    def _follow_up_topic(record):
        """This month's follow-up topic: the current one, or the next one not done yet."""
        from .content import load
        state = record.setdefault("follow_up", {"done": [], "current": None, "answers": {}})
        topics = load("follow_up_topics")["topics"]
        by_id = {topic["id"]: topic for topic in topics}
        if state.get("current") in by_id:
            return by_id[state["current"]]
        done = {item["id"] for item in state.get("done", [])}
        for topic in topics:
            skip = any(record["profile"].get(key) == value for key, value in topic.get("skip_if", {}).items())
            if topic["id"] not in done and not skip:
                state["current"], state["answers"] = topic["id"], {}
                return topic
        return None

    @staticmethod
    def _facts(record):
        """Numbers the app computed; the AI must use them exactly."""
        facts = {"care_plan": "not written yet (it's drafted AFTER this check-in): never quote targets 'from your "
                              "care plan'" if not record.get("care_plan") else "drafted: the pharmacist is checking it"}
        no_weight = ("UNKNOWN: no weight on file. Never give a number of grams. Say 0.8 to 1.0 g per kg of body "
                     "weight, or ask their weight if they're comfortable sharing it.")
        if not intake.is_done(record):     # demo/seed numbers are never presented as the patient's
            facts["protein_target_grams_per_day"] = no_weight
            return facts
        weight = record["profile"].get("weight_kg")
        if weight:
            low, high = protein_targets(weight)
            facts["protein_target_grams_per_day"] = f"{low} to {high} (0.8 to 1.0 g per kg; only after protein_limit is answered 'no')"
        else:
            facts["protein_target_grams_per_day"] = no_weight
        if record["profile"].get("last_bp"):
            facts["last_blood_pressure"] = record["profile"]["last_bp"]
        return facts

    def _natural_turn(self, patient_id, text, layer1, message_id, channel, on_update, followup_flag_id=None):
        """followup_flag_id: this message adds details to an urgent problem already sent to the
        pharmacist, so it gets no second alert and no second urgent speech: Sarah replies herself."""
        record = self.store.load(patient_id)
        self._note_bad_moment(record, text)
        self._note_other_subject(record, text)
        with ThreadPoolExecutor(max_workers=2) as pool:
            flag_job = pool.submit(self.brain.flag_check, record, text, layer1)
            talk_job = pool.submit(self.brain.converse, record, text, channel, self._checklist(record),
                                   self._facts(record), self._early_voice(record, channel))
            talk, status = talk_job.result()
            repeated = self._repeats_herself(record, (talk or {}).get("reply")) if status == "ok" else None
            if repeated:
                # BUG FIX: the same reply twice, word for word. Ask once more, showing what she said.
                debug_log.log("ai", "reply repeats an earlier one word for word: asking again",
                              reply=debug_log.snippet(repeated))
                checklist = self._checklist(record)
                checklist["you_just_said_this"] = {"earlier_reply": repeated, "instead": "the patient said "
                                                   "much the same again: don't repeat yourself. Say something "
                                                   "different and shorter, or move on to another question"}
                again, again_status = self.brain.converse(record, text, channel, checklist, self._facts(record))
                if again_status == "ok" and (again or {}).get("reply") and \
                        not self._repeats_herself(record, again["reply"]):
                    talk = again
            if status == "ok" and talk and talk.get("asking") == "topic_permission" and talk.get("reply"):
                talk["reply"] = stop_after_first_question(talk["reply"])    # ask, then WAIT for the answer
            if status == "ok" and talk and talk.get("reply"):
                single = one_question_only(talk["reply"])
                if single != talk["reply"]:
                    debug_log.log("ai", "two questions in one reply: kept the first",
                                  dropped=debug_log.snippet(talk["reply"][len(single):].strip()))
                    talk["reply"] = single
            if status == "ok" and talk and parse.is_medication_question(text):
                talk["medication_question"] = True   # the pharmacist ALWAYS gets medication questions
            if channel == "call" and self.prepare_voice and status == "ok" and (talk or {}).get("reply"):
                try:   # start voicing now; it is only PLAYED after the safety checks below pass
                    # BUG FIX: voiced as she will say it (humanize: no dashes). With the raw text, a reply
                    # with a dash never matched what she said, so it was voiced a second time.
                    self.prepare_voice(humanize(talk["reply"]), record["language"])
                except Exception:
                    pass
            layer2, flag_status = flag_job.result()
        lang = record["language"]
        if status != "ok" or not (talk or {}).get("reply") or check_reply(talk["reply"], lang, allow_short=True):
            if talk and talk.get("reply"):
                audit_log.record("output_guard_blocked", patient_id, problems=check_reply(talk["reply"], lang, True),
                                 source="ai")
            return self._scripted_turn(patient_id, text, layer1, message_id, channel, on_update)

        # The AI's best reading of a speech-to-text message gets the same word-list safety check.
        heard = plausible_correction(text, talk.get("heard_as"))
        if heard.strip().lower() != text.strip().lower():
            second = check_message(heard, extra_words=record.get("custom_flag_words", []))
            if second.is_alert and (not layer1.is_alert or (second.tier or 9) < (layer1.tier or 9)):
                layer1 = second
                if flag_policy.classify(layer1, heard) == "emergency":
                    return self._emergency_turn(patient_id, heard, layer1, message_id, channel)
                if layer1.tier == 1 and flag_policy.classify(layer1, heard) == "flag_now":
                    quick = flagging.decide(layer1, None, "pending")

                    def flag_now(record):
                        message = next(m for m in record["messages"] if m["id"] == message_id)
                        message["heard_as"] = heard
                        if not message.get("flag_id"):
                            quick["ai_status"] = "pending"
                            flag = flagging.apply_flag(record, message, quick, layer1, None, source=channel)
                            message.update(tier=flag["tier"], flag_id=flag["id"])
                    self.store.update(patient_id, flag_now)
                    return self._urgent_turn(patient_id, heard, layer1, message_id, quick, channel, on_update)
        if layer2 and layer2.get("emergency"):      # the AI recognised a possible emergency: 911 at once
            return self._emergency_turn(patient_id, heard, layer1, message_id, channel, layer2)
        decision, gated = self._gate(flagging.decide(layer1, layer2, flag_status), layer1, layer2, heard)
        if decision["final_tier"] == 1 and not followup_flag_id:
            # BUG FIX ("two Sarahs"): "It's getting worse" about a foot sore she JUST sent to the
            # pharmacist gave the whole urgent speech again and a second alert. It's an update.
            related = flagging.related_open_flag(self.store.load(patient_id),
                                                 flagging._primary_topic(layer1, layer2))
            if related:
                followup_flag_id = related["id"]

                def add_details(record):
                    for flag in record["flags"]:
                        if flag["id"] == related["id"]:
                            flag.setdefault("details", []).append({"text": heard, "time": now_iso(),
                                                                   "message_id": message_id})
                            flag["updated"] = now_iso()
                self.store.update(patient_id, add_details)
        wants_care_plan = [False]

        def change(record):
            convo, lang = record["conversation"], record["language"]
            message = next(m for m in record["messages"] if m["id"] == message_id)
            if heard != text:
                message["heard_as"] = heard
            if gated and not only_a_medication_question(heard, layer1, talk.get("medication_question")):
                self._start_symptom_check(record, message_id, layer2)
            flag = None
            if decision["final_tier"]:
                if message.get("flag_id"):
                    flag = flagging.upgrade_with_layer2(record, message["flag_id"], layer1, layer2, flag_status)
                elif followup_flag_id:   # the details are already on that alert
                    flag = next((f for f in record["flags"] if f["id"] == followup_flag_id), None)
                else:
                    flag = flagging.apply_flag(record, message, decision, layer1, layer2, source=channel)
                if flag:
                    message.update(tier=flag["tier"], flag_id=flag["id"])
            else:
                flagging.apply_flag(record, message, decision, layer1, layer2, source=channel)  # audit only
            if flag and flag["tier"] == 1 and not followup_flag_id:  # the AI safety check found something urgent
                care = flag_policy.special_care(layer1, layer2)
                reply, statements = reply_builder.build_tier1(record, decision, talk.get("possible_issues", []),
                                                              care=care)
                self._pause_check_in(record, care)
                convo["pending_flag_followup"] = {"flag_id": flag["id"], "resume": None}
                self._save_issues(record, statements, message_id)
                self._add_sarah(record, reply, tier=1, source="code", channel=channel)
                return

            convo["off_topic_turns"] = convo.get("off_topic_turns", 0) + 1 if talk.get("small_talk") else 0
            self._note_other_subject(record, text)          # saved here; the copy above only shaped the ask
            if convo["stage"] == "done" and not self._after_goodbye(record):
                self._note_bad_moment(record, text)          # saved here; the copy above only shaped the ask
                if self._note_topic_answer(record, talk, heard)["status"] == "yes":
                    self._record_follow_up(record, talk, heard)
            from .content import load as load_content
            optional = {q["id"] for q in load_content("questions")["questions"] if q.get("optional")}
            known = ({q["id"] for q in question_list(record)} | optional) if convo["stage"] != "done" else set()
            # BUG FIX (owner, Dec 10): "No, I don't want to." wasn't heard as a no, so the check-in
            # stayed on offer: "hey" got "whenever you're ready for that check-in", "okayokay" became a
            # yes and "nono, do u guys serve pills" was saved as "no changes". A no is now remembered.
            said_no = self._says_no_to_check_in(record, talk, heard)
            if said_no:
                self._note_check_in_no(record)
                talk["answered"] = []
            # Safety net: the patient's message answers the question Sarah just asked. If the AI forgot
            # to report it, record their words, so the same question is never asked twice in a row.
            # BUG FIX (answers one question off): the AI reported "barriers" as answered with the value
            # "not answered yet, talked about sleep instead" while asking it again. It was saved, the
            # check-in moved on, and every later answer was filed under the question before it. A
            # question the AI is asking again, or whose "answer" says it isn't one, stays open.
            not_an_answer = keyword_pattern("not_an_answer_value")
            still_open = {item["id"].strip() for item in talk.get("answered", [])
                          if item["id"].strip() in known and (item["id"].strip() == talk.get("asking")
                                                              or not_an_answer.search(str(item.get("value") or "")))}
            if still_open:
                talk["answered"] = [item for item in talk["answered"] if item["id"].strip() not in still_open]
                debug_log.log("checkin", "answer not saved: Sarah is still asking it", question=",".join(sorted(still_open)))
            last = convo.get("last_asking")
            reported = {item["id"].strip() for item in talk.get("answered", [])}
            # BUG FIX: "Okay." / "wait, what?" / a question back used to be saved as the answer, and the
            # question was then never asked again. Not when it isn't an answer, nor when the AI is
            # asking the same question again (it knows it's still open).
            # Only while the questions are under way: during "ready" Sarah is just asking if now is a
            # good time, so a "Hey." must not be saved as the answer to the question left open last time.
            if (last and convo["stage"] in ("questions", "wrap_up") and last in known and last not in convo["answers"]
                    and last not in reported and last not in still_open
                    and not talk.get("small_talk") and not talk.get("medication_question")
                    and talk.get("asking") != last and not parse.is_non_answer(heard)):
                talk.setdefault("answered", []).append({"id": last, "value": heard.strip()})
                debug_log.log("checkin", "answer recorded by the safety net (AI didn't report it)", question=last)
            if convo["stage"] == "ready" and not said_no:
                said_yes = any(item["id"].strip() == "ready" for item in talk.get("answered", []))
                moved_on = ((talk.get("asking") in known or talk.get("asking") == "changes")
                            and not self._check_in_declined(record))   # after a no, only THEIR yes reopens it
                if said_yes or moved_on:
                    convo.pop("check_in_declined", None)
                    resume = convo.pop("ready_resume", None)
                    convo["stage"] = resume if resume in ("questions", "wrap_up") else "changes"
            for item in talk.get("answered", []):
                qid, value = item["id"].strip(), (item.get("value") or heard).strip()
                if qid == "changes" and convo["stage"] in ("changes", "changes_detail"):
                    for update in detect_changes(heard, record):
                        talk.setdefault("summary_updates", []).append(update)
                    convo["stage"] = "questions"
                elif qid in known and qid not in convo["answers"]:
                    plan = empty_plan("questions")
                    plan["answer_to"] = qid
                    if ANSWER_HANDLERS.get(qid, _generic_answer)(record, value, plan, lang):
                        continue  # e.g. protein needs their weight first: still open
                    convo["answers"][qid] = {"value": plan.get("answer_value") or value, "text": heard,
                                             "time": now_iso()}
                    if plan.get("handoff"):
                        record["pharmacist_requests"].append({"id": new_id("req"), "time": now_iso(),
                                                              "status": "open", "reason": plan["handoff"]})
            seen = {u["text"].lower() for u in record["summary_updates"]}
            for update in talk.get("summary_updates", []):
                line = f"{update['type'].title()}: {update['value']}"
                if line.lower() not in seen:
                    record["summary_updates"].append({"time": now_iso(), "type": update["type"], "text": line})
                    seen.add(line.lower())
            if convo["stage"] in ("changes", "changes_detail") and talk.get("asking") in known:
                convo["stage"] = "questions"  # they've moved on to the check-in questions
            questions = question_list(record)
            remaining = [q for q in questions if q["id"] not in convo["answers"]]
            if convo["stage"] == "questions":
                if remaining:
                    convo["question_index"] = questions.index(remaining[0])
                else:
                    convo["stage"] = "wrap_up"
            # The check-in is over when every question is answered and the patient has nothing else to
            # add: the care plan is then ALWAYS drafted, even if the AI forgot to say it was finished.
            nothing_else = (parse.yes_no_unsure(heard) == "no" or keyword_pattern("nothing_else").search(heard))
            if not remaining and convo["stage"] in ("questions", "wrap_up") and (
                    talk.get("finished") or (nothing_else and convo.get("wrap_up_asked"))):
                convo["stage"] = "done"
                convo["done_session"] = convo.get("session_id")    # her goodbye ends THIS conversation
                wants_care_plan[0] = True
            if not remaining and convo["stage"] == "wrap_up":
                convo["wrap_up_asked"] = True     # Sarah has now asked "anything else?"

            reply = self._drop_repeated_question(record, talk["reply"])
            if talk.get("medication_question"):
                record["pharmacist_requests"].append({"id": new_id("req"), "time": now_iso(), "status": "open",
                                                      "reason": "Medication question: " + heard[:140]})
                line = advice("medication_question", lang)
                if "pharmacist" not in reply.lower() and "pharmacien" not in reply.lower():
                    reply += "\n\n" + line     # own paragraph: the AI's part was already voiced early
            if flag and flag["tier"] == 2 and "pharmacist" not in reply.lower() and "pharmacien" not in reply.lower():
                reply += "\n\n" + advice("tier2_suffix", lang)   # tell them the pharmacist will see it (once)
            # A promise is a promise: if Sarah told the patient their pharmacist will check, make sure
            # the pharmacist really gets it (even when the AI didn't flag it or call it a medication question).
            promised = keyword_pattern("pharmacist_promise").search(reply)
            if promised and not flag and not talk.get("medication_question"):
                record["pharmacist_requests"].append({"id": new_id("req"), "time": now_iso(), "status": "open",
                                                      "reason": "Sarah told the patient you'd check: " + heard[:140]})
            statements = [{"issue": i["issue"], "reason": i["reason"],
                           "statement": advice("possible_issue", lang, issue=i["issue"], reason=i["reason"])}
                          for i in talk.get("possible_issues", [])[:2]]
            self._save_issues(record, statements, message_id)
            check = convo.get("symptom_check")
            if check and not check.get("asked"):
                reply = symptom_followup(check, reply, lang, getattr(
                    get_settings().check_ins, "symptom_followup_max_turns", SYMPTOM_FOLLOWUP_TURNS))
            convo.pop("symptom_result", None)
            asking = talk.get("asking")
            if asking and not asks_about(reply, asking):
                # BUG FIX: Sarah asked a follow-up about weights but labelled it "alcohol", so the patient
                # got alcohol answer buttons and their answer was filed as an alcohol answer ("we got
                # our wires crossed"). A label that doesn't match her actual question is ignored.
                debug_log.log("ai", "asking label ignored (doesn't match the question)", asking=asking,
                              question=debug_log.snippet(last_question(reply)))
                asking = None
            convo["last_asking"] = asking if asking in known and asking not in convo["answers"] else None
            index = next((n for n, q in enumerate(questions) if q["id"] == asking), None)
            payload = question_payload(record, index, lang) if index is not None else None
            if wants_care_plan[0] and getattr(get_settings().check_ins, "care_plan_mention_in_goodbye", True)                     and not re.search(r"care plan|plan de soins", reply, re.I):
                # On a call this is the only time they hear it: the "your plan is ready" note comes after
                reply += "\n\n" + advice("care_plan_coming", lang)     # own paragraph (voiced early)
            self._add_sarah(record, reply, quick=(payload or {}).get("quick"),
                            progress=(payload or {}).get("progress", ""), source="ai",
                            tier=decision["final_tier"], channel=channel)
        self.store.update(patient_id, change)
        on_update()
        if wants_care_plan[0]:
            self.make_care_plan(patient_id, channel)
            on_update()
        return self.store.load(patient_id)

    def _record_follow_up(self, record, talk, heard):
        """Save this month's follow-up answers; when the topic is covered, log it for the pharmacist."""
        topic = self._follow_up_topic(record)
        if not topic:
            return
        state = record["follow_up"]
        ids = {q["id"] for q in topic["questions"]}
        for item in talk.get("answered", []):
            if item["id"] in ids:
                state["answers"][item["id"]] = (item.get("value") or heard).strip()
        if talk.get("finished") or ids <= set(state["answers"]):
            summary = "; ".join(f"{qid.replace('_', ' ')}: {value}" for qid, value in state["answers"].items())
            record["summary_updates"].append({"time": now_iso(), "type": "lifestyle",
                                              "text": f"Follow-up ({topic['title_en']}): {summary or 'discussed'}"})
            state["done"].append({"id": topic["id"], "time": now_iso(), "answers": dict(state["answers"])})
            state["current"], state["answers"] = None, {}

    # ---- memory: a compact note Sarah reads before every reply --------------------

    def refresh_memory(self, patient_id):
        """Fold the latest exchange into the patient's compact memory (runs in the background)."""
        record = self.store.load(patient_id)
        messages = record["messages"]
        last_patient = max((n for n, m in enumerate(messages) if m["role"] == "patient"), default=None)
        if last_patient is None:
            return
        exchange = [("Patient", messages[last_patient].get("heard_as") or messages[last_patient]["text"])]
        exchange += [("Assistant", m["text"]) for m in messages[last_patient + 1:] if m["role"] == "sarah"]
        text = self.brain.update_memory(record, exchange)
        if text:
            def save(record):
                record["memory"] = {"text": text, "updated": now_iso()}
            self.store.update(patient_id, save)

    # ---- the original scripted turn (fixed question order) ------------------------

    def _symptom_answer_turn(self, patient_id, text, layer1, message_id, channel):
        """Scripted mode: the patient answered "how bad is it?". Say what happens with it, then ask the
        check-in question that was held back (BUG FIX: both were asked at once, one answer used twice)."""
        layer2, status = self.brain.flag_check(self.store.load(patient_id), text, layer1)
        if layer2 and layer2.get("emergency"):
            return self._emergency_turn(patient_id, text, layer1, message_id, channel, layer2)

        def change(record):
            convo = record["conversation"]
            question = convo.pop("symptom_resume", None)
            result = convo.pop("symptom_result", None) or ""
            reply = advice("symptom_sent" if result.startswith("serious") else "symptom_mild", record["language"])
            message = next((m for m in record["messages"] if m["id"] == message_id), None)
            if message is not None and layer2 and layer2.get("is_concern") and layer2.get("tier") == 1 \
                    and not message.get("flag_id"):          # the AI saw something urgent in the answer
                flag = flagging.apply_flag(record, message, flagging.decide(layer1, layer2, status),
                                           layer1, layer2, source=channel)
                if flag:
                    message.update(tier=flag["tier"], flag_id=flag["id"])
                    reply = advice("tier1_intro", record["language"])   # replaces "thanks, I've noted it"
            new = convo.get("symptom_check")
            if new and not new.get("asked"):         # a NEW symptom in the answer: ask about it first
                reply += "\n\n" + advice("symptom_followup_ask", record["language"])
                new.update(asked=True, hold=True, resume=question)
                question = None
            if question:
                reply += "\n\n" + question["text"]
            self._add_sarah(record, reply, quick=(question or {}).get("quick"),
                            progress=(question or {}).get("progress", ""), source="code", channel=channel)
        return self.store.update(patient_id, change)

    def _scripted_turn(self, patient_id, text, layer1, message_id, channel, on_update):
        record = self.store.load(patient_id)
        if "symptom_resume" in record["conversation"]:
            result = self._symptom_answer_turn(patient_id, text, layer1, message_id, channel)
            on_update()
            return result
        plan = plan_turn(record, text)  # works on a copy; re-applied inside update() below
        task = reply_builder.task_for_ai(plan, text, record)
        with ThreadPoolExecutor(max_workers=2) as pool:
            flag_job = pool.submit(self.brain.flag_check, record, text, layer1)
            reply_job = pool.submit(self.brain.reply, record, plan, text, task, layer1)
            layer2, flag_status = flag_job.result()
            ai_result, source = reply_job.result()
        if layer2 and layer2.get("emergency"):
            return self._emergency_turn(patient_id, text, layer1, message_id, channel, layer2)
        decision, gated = self._gate(flagging.decide(layer1, layer2, flag_status), layer1, layer2, text)

        def change(record):
            plan = plan_turn(record, text)
            self._merge_ai_updates(plan, ai_result)
            message = next(m for m in record["messages"] if m["id"] == message_id)
            if gated and not only_a_medication_question(text, layer1, (ai_result or {}).get("medication_question")):
                self._start_symptom_check(record, message_id, layer2)
            flag = None
            if decision["final_tier"]:
                if message.get("flag_id"):
                    flag = flagging.upgrade_with_layer2(record, message["flag_id"], layer1, layer2, flag_status)
                else:
                    flag = flagging.apply_flag(record, message, decision, layer1, layer2, source=channel)
                message.update(tier=flag["tier"], flag_id=flag["id"])
            else:
                flagging.apply_flag(record, message, decision, layer1, layer2, source=channel)  # audit only
            ask_specifics = bool(flag and flag["tier"] == 2 and plan["stage_before"] == "questions")
            if ask_specifics or (flag and flag["tier"] == 1):
                record["conversation"]["pending_flag_followup"] = {"flag_id": flag["id"], "resume": plan["next_question"]}
            check = record["conversation"].get("symptom_check")
            if check and not check.get("asked") and plan.get("side_effects"):
                # it's a possible side effect: the pharmacist already gets a request for it (below), and
                # Sarah says so. No need to also ask "how bad is it?".
                record["conversation"].pop("symptom_check")
                check = None
            hold = bool(gated and check and not check.get("asked") and not ask_specifics
                        and not self._natural_mode(record))
            if flag and flag["tier"] == 1:  # the AI found something urgent the word list missed
                care = flag_policy.special_care(layer1, layer2)
                reply, statements = reply_builder.build_tier1(record, decision, ai_result.get("possible_issues", []),
                                                              care=care)
                self._pause_check_in(record, care)
                problems, ask_specifics = [], True
            else:   # when Sarah asks "how bad is it?", the next check-in question waits for the answer
                reply, statements, problems = reply_builder.build(
                    record, dict(plan, next_question=None) if hold else plan, ai_result,
                    decision if flag else None, ask_specifics)
            result = record["conversation"].pop("symptom_result", None)
            if result:   # the answer to Sarah's "how bad is it?": say what happened, then carry on
                key = "symptom_sent" if result.startswith("serious") else "symptom_mild"
                reply = advice(key, record["language"]) + "\n\n" + reply
            if problems:
                audit_log.record("output_guard_blocked", record["id"], problems=problems, source=source)
                record["pharmacist_requests"].append({"id": new_id("req"), "time": now_iso(), "status": "open",
                                                      "reason": "Sarah could not answer safely; please follow up."})
            if ai_result.get("medication_question") or plan.get("handoff"):
                record["pharmacist_requests"].append({"id": new_id("req"), "time": now_iso(), "status": "open",
                                                      "reason": plan.get("handoff") or "Medication question: " + text[:140]})
            for match in plan.get("side_effects", []):    # "I've let your pharmacist know": make it true
                record["pharmacist_requests"].append({"id": new_id("req"), "time": now_iso(), "status": "open",
                                                      "reason": f"Possible side effect: {match['symptom']} "
                                                                f"({match['medication']})"})
            self._remember_answer(record, plan, text)
            self._apply_summary_updates(record, plan)
            self._save_issues(record, statements, message_id)
            record["conversation"]["stage"] = plan["stage_after"]
            if plan.get("check_in_no"):
                self._note_check_in_no(record)
            question = None if ask_specifics else plan.get("next_question")
            if hold:
                reply += "\n\n" + advice("symptom_followup_ask", record["language"])
                check.update(asked=True, hold=True, resume=question)
                question = None
            self._add_sarah(record, reply, quick=(question or {}).get("quick"), progress=(question or {}).get("progress", ""),
                            source=source, tier=decision["final_tier"], channel=channel)
            wants_care_plan[0] = plan.get("generate_care_plan", False)
        wants_care_plan = [False]
        self.store.update(patient_id, change)
        on_update()
        if wants_care_plan[0]:
            self.make_care_plan(patient_id, channel)
            on_update()
        return self.store.load(patient_id)

    def _flag_followup_turn(self, patient_id, text, message_id, channel, on_update):
        record = self.store.load(patient_id)
        if self._natural_mode(record):
            # Natural mode: the details go on the alert, then Sarah answers in her own words (no canned
            # "Thank you, those details will help..." followed by a formal next question).
            pending = record["conversation"]["pending_flag_followup"]

            def attach(record):
                convo = record["conversation"]
                convo.pop("pending_flag_followup", None)
                for flag in record["flags"]:
                    if flag["id"] == pending["flag_id"]:
                        flag.setdefault("details", []).append({"text": text, "time": now_iso(), "message_id": message_id})
                convo["symptom_result"] = ("they just added details about the problem you ALREADY sent to their pharmacist "
                                           "as urgent (the details are on it now). Say 'got it' in a few casual words, "
                                           "don't repeat the 911 advice or the 'I've sent it' line, don't ask about that "
                                           "problem again, then carry on naturally.")
            self.store.update(patient_id, attach)
            layer1 = check_message(text, extra_words=record.get("custom_flag_words", []))
            return self._natural_turn(patient_id, text, layer1, message_id, channel, on_update,
                                      followup_flag_id=pending["flag_id"])

        def change(record):
            convo = record["conversation"]
            pending = convo.pop("pending_flag_followup")
            tier = 2
            for flag in record["flags"]:
                if flag["id"] == pending["flag_id"]:
                    flag.setdefault("details", []).append({"text": text, "time": now_iso(), "message_id": message_id})
                    tier = flag["tier"]
            lang = record["language"]
            thanks = advice("flag_followup_thanks", lang) if tier == 1 else advice("anything_else_more", lang)
            question = pending.get("resume") or self._current_question(record)
            parts = [thanks] + ([question["text"]] if question else [])
            self._add_sarah(record, "\n\n".join(parts), quick=(question or {}).get("quick"),
                            progress=(question or {}).get("progress", ""), source="code", channel=channel)
        record = self.store.update(patient_id, change)
        on_update()
        return record

    def _safe_refresh_memory(self, patient_id):
        try:
            self.refresh_memory(patient_id)
        except Exception as error:  # memory is a nice-to-have; never break the chat
            print(f"[memory] {type(error).__name__}: {error}")

    # ---- care plan ----------------------------------------------------------------

    @staticmethod
    def too_little_to_plan(record):
        """True when the patient answered (almost) everything with a bare "no", and gave no goal or concern.

        Then no care plan is written (BUG FIX: answering "no" to everything still produced a medical
        summary built on guesses); the pharmacist is asked to call instead.
        """
        answers = record["conversation"]["answers"]
        bare = re.compile(r"^\s*(?:no+|nope|nah|non|none|nothing|n/?a|skip|pass|i don'?t know|idk|not really|"
                          r"rien|aucun(?:e)?|je ne sais pas)\W*$", re.I)
        said = [str(a.get("text") or a.get("value") or "") for a in answers.values()]
        if len(said) < 4:
            return False
        empty = sum(1 for text in said if bare.match(text) or not text.strip())
        meaningful_goal = any(qid in answers and not bare.match(str(answers[qid].get("text") or answers[qid].get("value") or ""))
                              for qid in ("goal", "concerns"))
        return empty / len(said) >= 0.75 and not meaningful_goal

    def make_care_plan(self, patient_id, channel="chat"):
        # BUG FIX: on a call the plan is written AFTER Sarah's goodbye (the AI takes ~15 s), and its
        # "your care plan is ready ... ask me questions here" was added to the call, so she spoke again
        # after "Take care!". Its message always goes to the chat: seen there, never said after goodbye.
        if channel == "call":
            debug_log.log("careplan", "plan made after a call: its message goes to the chat, not the call")
        channel = "chat"
        record = self.store.load(patient_id)
        if self.too_little_to_plan(record):
            debug_log.log("careplan", "too little information for a care plan: pharmacist asked to call instead")

            def instead(record):
                record["conversation"]["stage"] = "done"
                record["pharmacist_requests"].append({"id": new_id("req"), "time": now_iso(), "status": "open",
                                                      "reason": "Check-in done, but the patient answered almost "
                                                                "everything with 'no': please call before a care plan."})
                self._add_sarah(record, advice("plan_not_enough", record["language"]), source="code", channel=channel)
            return self.store.update(patient_id, instead)
        self.busy.add(patient_id)
        try:
            try:
                lifestyle, source = self.brain.care_plan_lifestyle(self.store.load(patient_id))
            except Exception as error:   # never lose the check-in over the AI: the backup rules write it
                debug_log.log("careplan", "AI care plan failed: backup rules used", error=f"{type(error).__name__}: {error}")
                lifestyle, source = self.brain.demo.care_plan_lifestyle(self.store.load(patient_id)), "offline"

            def change(record):
                record["care_plan"] = care_plan_logic.build_draft(record, lifestyle, source)
                record["care_plan_history"] = []
                record["tasks"] = tasks.merge(record.get("tasks", []), tasks.generate(record))
                self._add_sarah(record, advice("care_plan_ready", record["language"],
                                               first_name=record["profile"].get("first_name", "")), source="code",
                                channel=channel)
            return self.store.update(patient_id, change)
        finally:
            self.busy.discard(patient_id)

    # ---- helpers ------------------------------------------------------------------

    def _current_question(self, record):
        convo = record["conversation"]
        if convo["stage"] == "questions":
            return question_payload(record, convo["question_index"], record["language"])
        return None

    def _remember_answer(self, record, plan, text):
        if plan.get("answer_to"):
            record["conversation"]["answers"][plan["answer_to"]] = {"value": plan.get("answer_value"), "text": text,
                                                                    "time": now_iso()}

    def _merge_ai_updates(self, plan, ai_result):
        seen = {(u["type"], u["value"].lower()) for u in plan["updates"]}
        for update in (ai_result or {}).get("summary_updates", []):
            if plan["stage_before"] in ("changes", "changes_detail") and (update["type"], update["value"].lower()) not in seen:
                plan["updates"].append(update)
                seen.add((update["type"], update["value"].lower()))

    def _apply_summary_updates(self, record, plan):
        for update in plan.get("updates", []):
            record["summary_updates"].append({"time": now_iso(), "type": update["type"],
                                              "text": f"{update['type'].title()}: {update['value']}"})

    def _save_issues(self, record, statements, message_id):
        for item in statements:
            record["possible_issues"].append({"id": new_id("iss"), "time": now_iso(), "message_id": message_id, **item})

    def _add_sarah(self, record, text, quick=None, progress="", source="code", tier=None, channel="chat", kind=None):
        text = humanize(text)              # no em dashes, ever (core/text_style.py)
        quick = [humanize(q) for q in (quick or [])]
        record["messages"].append({"id": new_id("msg"), "role": "sarah", "text": text, "time": now_iso(),
                                   "channel": channel, "session_id": record["conversation"].get("session_id"),
                                   "quick": quick or [], "progress": progress, "source": source,
                                   "lang": record["language"], "about_tier": tier,
                                   **({"kind": kind} if kind else {})})
