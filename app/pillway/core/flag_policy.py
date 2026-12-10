"""When does a message go to the pharmacist? Three answers (edit the lists in data/buzzwords.json).

Called by: core/conversation_service.py for every patient message.

  emergency  -> Sarah tells the patient to call 911 NOW (a pharmacist can't help in time). It is
                ALSO put on the pharmacist's dashboard as an urgent flag, so they know about it.
                e.g. chest pain, stroke signs, a seizure, trouble breathing, fainting.
  flag_now   -> the pharmacist is alerted at once: anything on the URGENT (tier 1) word list (foot
                sores, wounds, numbness or colour changes; low-sugar or DKA signs...), a word the
                pharmacist added for this patient, a dangerous reading, or when the patient SAYS it
                is urgent/severe.
  follow_up  -> everyday (tier 2) symptoms are NOT flagged yet (BUG FIX: "my head hurts" was
                flagged at once). Sarah first asks
                one or two questions (how bad, since when, getting worse?). It is flagged only if
                the answer sounds serious; otherwise it is just noted for the pharmacist.
  None       -> nothing worrying.
"""

import re

from .content import load
from .content import load as _load_content

DEFAULTS = {
    "emergency_topics": ["chest pain", "signs of stroke", "seizure", "severe allergic reaction",
                         "breathing problems", "drowsiness or fainting", "confusion"],
    "flag_at_once_topics": ["foot wound or sore", "numb feet", "pharmacist watch word"],
    "urgent_words": ["urgent", "emergency", "severe", "really bad", "very bad", "worst", "unbearable",
                     "can't stand", "getting worse", "can't keep", "can't stop", "for days", "all week",
                     "really scared", "really worried", "urgence", "grave", "insupportable", "de pire en pire"],
    "serious_follow_up_words": ["severe", "really bad", "very bad", "worst", "unbearable", "getting worse",
                                "worse", "won't go away", "not going away", "for days", "a few days", "all week",
                                "since yesterday", "since last week", "can't see", "blurry", "can't walk",
                                "can't keep", "can't eat", "vomiting", "throwing up", "fainted", "passed out",
                                "chest", "numb", "urgent", "scared", "really worried",
                                "pire", "empire", "insupportable", "depuis des jours", "vision floue", "vomis"],
}

# "not worse", "nothing urgent", "pas grave": a word right after one of these doesn't count
# Only words that negate the phrase itself ("not worse", "nothing urgent", "doesn't feel worse",
# "pas grave"), NOT a negated verb before it ("haven't slept for days", "hasn't stopped").
NEGATION = re.compile(r"(?:\b(?:not|no|never|nothing)\s+(?:(?:any|that|so|too|very|really|getting|feeling)\s+)?"
                      r"|n't\s+(?:feel|feels|seem|seems|look|looks|get|getting|think it's)\s+(?:any\s+)?"
                      r"|\bpas\s+(?:si\s+|très\s+|trop\s+)?)$")
DURATION = re.compile(r"^(?:for|since|all|a few|depuis)\b")
_WORDS = _load_content("word_lists")["flag_policy"]   # data/word_lists.json
NUMBER_WORDS = dict(_WORDS['number_words'])


def policy_lists():
    lists = dict(DEFAULTS)
    # BUG FIX (found in the Dec 10 audit fixes): this used load("buzzwords"), a name content.load
    # doesn't know, and the error was swallowed, so edits to data/buzzwords.json "flag_policy" never
    # took effect. It is read the same way as the rest of buzzwords.json now.
    from .safety_rules import load_buzzwords
    try:
        lists.update(load_buzzwords().get("flag_policy", {}))
    except (OSError, ValueError) as error:
        print(f"[safety] data/buzzwords.json flag_policy not read, using the built-in lists: {error}")
    return lists


def _has(text, phrases):
    """True if one of the phrases is in the text as whole words, and not negated ("not worse")."""
    low = (text or "").lower().replace("\u2019", "'")
    for phrase in phrases:
        for found in re.finditer(r"(?<![a-zà-ÿ])" + re.escape(phrase.lower()) + r"(?![a-zà-ÿ])", low):
            if DURATION.match(phrase.lower()) or not NEGATION.search(low[:found.start()]):
                return True
    return False


def stated_urgent(text):
    """The patient says it's urgent, severe or getting worse."""
    return _has(text, policy_lists()["urgent_words"])


def score_out_of_ten(text, bare_number=False):
    """The 0-10 score in "8/10", "8 out of 10" or "8 sur 10". With bare_number (the answer to
    "how bad, from 1 to 10?"), also "8", "an 8", "about a seven" (BUG FIX: "9" counted as mild)."""
    low = (text or "").lower()
    match = re.search(r"\b(10|[0-9])\s*(?:/|out of|sur)\s*10\b", low)
    if match:
        return int(match.group(1))
    if not bare_number:
        return None
    # Only a number that IS the score: the whole answer ("9"), the start or end of it ("8, since
    # yesterday"), or "a/an/about/maybe/it's 7". Other numbers (times, readings, "7 months pregnant")
    # are not guessed at (BUG FIX: the highest number anywhere in the answer was used).
    number = r"(10|[0-9]|zero|one|two|three|four|five|six|seven|eight|nine|ten|un|deux|trois|quatre|cinq|sept|huit|neuf|dix)"
    for pattern in (r"^\W*" + number + r"\W*$",
                    r"(?:\b(?:a|an|une?|about|around|maybe|like|it's|its|it is|c'est|environ|say|probably)\s+)"
                    + number + r"\b(?![.,]\d)",
                    r"^\W*" + number + r"\b(?![.,]\d|\s*(?:am|pm|h\b|:|o'clock|months?|mois|days?|jours?|weeks?|years?))",
                    r"\b" + number + r"\W*$"):
        match = re.search(pattern, low)
        if match:
            word = match.group(1)
            return int(word) if word.isdigit() else NUMBER_WORDS[word]
    return None


def serious_answer(text):
    """After a follow-up question: does the answer show it needs the pharmacist?"""
    score = score_out_of_ten(text, bare_number=True)
    return (score is not None and score >= 7) or _has(text, policy_lists()["serious_follow_up_words"])


def classify(layer1, text):
    """emergency | flag_now | follow_up | None for one message (word-list layer)."""
    lists = policy_lists()
    live = [m for m in layer1.matches if not m.negated and m.tier in (1, 2)]
    topics = {m.topic for m in live}
    if topics & (set(lists["emergency_topics"]) | set(lists.get("crisis_topics", []))):
        return "emergency"
    # BUG FIX (audit S2): "my sugar is 28 and I'm really thirsty and confused" got "how bad is it,
    # 1 to 10?". A very high sugar with confusion, vomiting or breathing trouble can be DKA/HHS: 911.
    if very_high_sugar(layer1) and topics & set(lists.get("high_sugar_emergency_topics", [])):
        return "emergency"
    dangerous_reading = any(r.get("tier") == 1 for r in layer1.readings)
    urgent_match = any(m.tier == 1 for m in live)      # Pillway's urgent list: never wait for a follow-up
    if urgent_match or topics & set(lists["flag_at_once_topics"]) or dangerous_reading:
        return "flag_now"
    # BUG FIX (audit S5): a typed reading at "watch" level (BP 165/100) was only followed up, and
    # when the answer sounded mild nothing reached the pharmacist although Sarah said they'd look.
    # A number is a fact, not a feeling: it is sent at once (as "watch", not urgent).
    if any(r.get("tier") for r in layer1.readings):
        return "flag_now"
    if live:
        return "flag_now" if stated_urgent(text) else "follow_up"
    # Only a negated danger word ("no sores on my feet"): not a symptom. The AI check decides.
    return None


def emergency_topic(layer1):
    lists = policy_lists()
    return next((m.topic for m in layer1.matches if not m.negated and m.topic in lists["emergency_topics"]), "")


def very_high_sugar(layer1):
    """A blood sugar at or above [safety] blood_sugar_very_high in this message."""
    from config import get_settings
    limit = float(get_settings().safety.blood_sugar_very_high)
    return any(r.get("kind") == "blood sugar" and (r.get("mmol") or 0) >= limit for r in layer1.readings)


def special_care(layer1, layer2=None):
    """"crisis" (thoughts of self-harm: 988), "poison" (too much medicine: Poison Centre) or None.

    From the word list first (works with the AI down), else from the AI safety check's topic/reason.
    """
    lists = policy_lists()
    topics = {m.topic for m in layer1.matches if not m.negated}
    if topics & set(lists.get("crisis_topics", [])):
        return "crisis"
    if topics & set(lists.get("poison_topics", [])):
        return "poison"
    if layer2 and layer2.get("is_concern"):
        said = f"{layer2.get('topic') or ''} {layer2.get('reason') or ''}".lower()
        if any(word in said for word in lists.get("crisis_ai_words", [])):
            return "crisis"
        if any(word in said for word in lists.get("poison_ai_words", [])):
            return "poison"
    return None
