"""Last safety net for how Sarah's text LOOKS: no em or en dashes (a giveaway of AI writing).

Called by: core/conversation_service.py (every message Sarah adds), core/care_plan.py (AI-written
lines) and the chat translation. The AI is told never to use them (ai_instructions/sarah_rules.md);
this catches any that slip through. Number ranges keep a plain hyphen ("6-8").
"""

import re


def humanize(text):
    if not text or ("—" not in text and "–" not in text):
        return text
    text = re.sub(r"(\d)\s*[–—]\s*(\d)", r"\1-\2", text)            # 6–8 -> 6-8
    text = re.sub(r"\s*[—–]\s*(?=[.!?,;:]|$)", "", text)               # dash right before punctuation / end
    text = re.sub(r"^\s*[—–]\s*", "", text, flags=re.M)                # dash starting a line
    text = re.sub(r"\s*[—–]+\s*", ", ", text)                          # word — word -> word, word
    text = re.sub(r",\s*,", ",", text)
    text = re.sub(r",\s*([.!?])", r"\1", text)
    return text
