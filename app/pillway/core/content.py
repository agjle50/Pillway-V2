"""Loads the editable content files in data/ (questions, advice, care plan template, check-ins).

Called by: most of pillway/core and pillway/ai. Files are read once and cached;
call clear_cache() after editing a file while the app runs (tests do this).
"""

import json
import re

from config import get_settings

_cache = {}

FILES = {
    "questions": lambda s: s.safety.questions_file,
    "advice": lambda s: "data/advice.json",
    "care_plan_template": lambda s: "data/care_plan_template.json",
    "check_in_messages": lambda s: s.check_ins.check_in_messages_file,
    "french_strings": lambda s: s.french.french_strings_file,
    "follow_up_topics": lambda s: "data/follow_up_topics.json",
    "date_words": lambda s: "data/date_words.json",
    "consult_summary": lambda s: "data/consult_summary.json",
    "keywords": lambda s: getattr(s.ai, "keywords_file", "") or "data/keywords.json",
    "word_lists": lambda s: getattr(s.ai, "word_lists_file", "") or "data/word_lists.json",
}


def load(name):
    if name not in _cache:
        settings = get_settings()
        path = settings.path(FILES[name](settings))
        _cache[name] = json.loads(path.read_text(encoding="utf-8"))
    return _cache[name]


def clear_cache():
    _cache.clear()
    _patterns.clear()


_patterns = {}


def keywords(name):
    """One entry of data/keywords.json (the words the app uses to hear and understand the patient),
    without its "_about" note."""
    entry = load("keywords")[name]
    return {k: v for k, v in entry.items() if k != "_about"} if isinstance(entry, dict) else entry


def keyword_pattern(name, key="regex"):
    """A regex from data/keywords.json, compiled once (case-insensitive)."""
    if (name, key) not in _patterns:
        _patterns[(name, key)] = re.compile(keywords(name)[key], re.I)
    return _patterns[(name, key)]


def advice(key, lang, **values):
    """Fetch an advice sentence like advice('protein.target', 'en', weight=78)."""
    node = load("advice")
    for part in key.split("."):
        node = node[part]
    text = node.get(lang) or node["en"]
    return text.format_map(_KeepMissing(values))


class _KeepMissing(dict):
    """Leaves unknown {placeholders} as they are instead of crashing."""

    def __missing__(self, key):
        return "{" + key + "}"
