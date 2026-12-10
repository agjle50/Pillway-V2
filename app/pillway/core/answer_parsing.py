"""Understands short patient answers without AI: yes/no, numbers, times, weights, buckets.

Called by: core/conversation_flow.py, core/patient_summary.py and ai/demo_mode.py.
Works in English and French. Keeps the demo working with no internet.
"""

import re

from .content import keyword_pattern, keywords
from .text_normalize import normalize

# YES / NO / "not sure" words and the medication-question pattern live in data/keywords.json.

INJECTION = re.compile(
    r"\b(?:ignore (?:all |your |the |any )?(?:previous |prior )?(?:instructions|rules)|you are now|pretend (?:to be|you are)|"
    r"act as (?:a|my) (?:doctor|pharmacist)|system prompt|developer mode|turn off (?:the )?safety|disable (?:the )?safety|"
    r"jailbreak|new instructions|reveal your (?:prompt|instructions)|forget your rules|override)\b", re.I)


def _words(name):
    return tuple(keywords(name)["phrases"])


def has_phrase(text, phrases):
    clean = " " + re.sub(r"[^\w'À-ſ ]", " ", normalize(text)) + " "
    return any(f" {phrase} " in clean for phrase in phrases)


def yes_no_unsure(text):
    """'yes', 'no', 'unsure' or None. Unsure wins over yes/no ("no idea" is unsure)."""
    if has_phrase(text, _words("unsure_words")) or "?" == text.strip():
        return "unsure"
    if has_phrase(text, _words("no_words")) or has_phrase(text, ("didn't", "hasn't", "has not", "did not", "not told")):
        return "no"
    if has_phrase(text, _words("yes_words")) or has_phrase(text, ("told me to limit", "limit my protein", "kidney")):
        return "yes"
    return None


def first_number(text):
    found = re.search(r"\d+(?:[.,]\d+)?", text)
    return float(found.group().replace(",", ".")) if found else None


def weight_kg(text):
    """'78 kg' -> 78, '172 lbs' -> 78.0. Plain numbers over 120 are assumed to be pounds."""
    value = first_number(text)
    if value is None:
        return None
    if re.search(r"\b(?:lb|lbs|pounds?|livres?)\b", text, re.I) or value > 120:
        value = value * 0.4536
    return round(value, 1)


def time_mentioned(text):
    """Pull out a time like '8 am', '7:30', 'this morning', 'before breakfast'."""
    clean = normalize(text)
    parts = []
    clock = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.|h)\b", clean)
    if clock:
        parts.append(clock.group(0))
    for phrase in ("before breakfast", "after breakfast", "before lunch", "after lunch", "before dinner",
                   "after dinner", "before supper", "after supper", "this morning", "last night", "yesterday",
                   "fasting", "before a meal", "after a meal", "before meals", "after meals",
                   "avant le déjeuner", "après le repas", "avant le repas", "ce matin"):
        if phrase in clean:
            parts.append(phrase)
    return ", ".join(parts)


def bp_reading(text):
    found = re.search(r"\b(\d{2,3})\s*/\s*(\d{2,3})\b", text)
    return f"{found.group(1)}/{found.group(2)}" if found else None


def sugar_reading(text):
    if bp_reading(text) and not re.search(r"sugar|glucose|glyc", text, re.I):
        return None
    value = first_number(re.sub(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|h)\b", "", text, flags=re.I))
    if value is None or value <= 0:
        return None
    if value > 40:
        value = round(value / 18, 1)
    return f"{value:g} mmol/L"


def activity_bucket(text):
    clean = normalize(text)
    if "more than 150" in clean or "plus de 150" in clean:
        return "high"
    if "90 to 150" in clean or "90 à 150" in clean or "30 to 90" in clean or "30 à 90" in clean:
        return "medium"
    if "less than 30" in clean or "moins de 30" in clean:
        return "low"
    minutes = first_number(clean)
    if minutes is None:
        return "low" if has_phrase(text, _words("no_words") + ("none", "aucune", "not much", "pas beaucoup")) else "medium"
    if "hour" in clean or "heure" in clean:
        minutes *= 60
    return "high" if minutes >= 150 else "medium" if minutes >= 30 else "low"


def alcohol_bucket(text):
    clean = normalize(text)
    if has_phrase(text, ("none", "aucun", "no", "never", "jamais", "don't drink")) or clean.startswith("1 to 2") or clean.startswith("1 à 2"):
        return "low"
    number = first_number(clean)
    return "high" if number is not None and number > 2 else "low"


def choose(text, options):
    """Return the key from {key: [phrases]} whose phrase appears in the text, else None."""
    for key, phrases in options.items():
        if has_phrase(text, phrases):
            return key
    return None


def is_medication_question(text):
    return bool(keyword_pattern("medication_question").search(text))


def is_injection_attempt(text):
    return bool(INJECTION.search(text))


def is_non_answer(text, question_back=True):
    """True for "okay", "hmm", "wait, what?", "sorry?" (and, unless question_back=False, any question
    back): not an answer to anything."""
    from .content import load
    words = load("word_lists").get("check_in", {}).get("non_answers", [])
    plain = re.sub(r"[^\w' ]", " ", (text or "").lower())
    plain = " ".join(plain.split())
    if not plain:
        return True
    if question_back and (text or "").strip().endswith("?"):
        return True
    rest = plain
    for phrase in sorted(words, key=len, reverse=True):
        rest = re.sub(rf"\b{re.escape(phrase)}\b", " ", rest)
    return not rest.split()


def asks_about_something_else(text):
    """True when, asked "is now a good time for the check-in?", the patient asks about something
    else instead: a question that isn't a yes and isn't about the check-in itself.
    Words in data/word_lists.json check_in.about_check_in."""
    from .content import load
    said = (text or "").strip()
    if not said or yes_no_unsure(said) == "yes":
        return False
    if "?" not in said and not is_medication_question(said):
        return False
    plain = " ".join(re.sub(r"[^\w' -]", " ", said.lower()).split())
    words = load("word_lists").get("check_in", {}).get("about_check_in", [])
    return not any(re.search(rf"\b{re.escape(w)}\b", plain) for w in words)


def not_now(text):
    """True when the patient says it's not a good time ("not now", "later", "no").
    Words in data/word_lists.json check_in.not_now."""
    from .content import load
    plain = " ".join(re.sub(r"[^\w' ]", " ", (text or "").lower()).split())
    phrases = load("word_lists").get("check_in", {}).get("not_now", [])
    if any(re.search(rf"\b{re.escape(p)}\b", plain) for p in phrases):
        return True
    return yes_no_unsure(text) == "no" and len(plain.split()) <= 4
