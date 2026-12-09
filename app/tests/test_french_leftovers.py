"""Bug 13: English left on the patient's screens in French mode (Dec 2026 run).

Sarah and the main screens were French, but the chat dates and times, the microphone test page,
the AI connection page and several toasts and status lines stayed English. Every label the patient
sees is translated through data/french_ui.json (English -> French); these were simply missing.
The guard test below reads the patient-side code and fails if any English sentence in it has no
French, so new screens can't slip through again.
"""

import ast
import pathlib
import re
import unittest
from datetime import datetime

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.storage.chat_history import format_chat_time, local_date_label  # noqa: E402
from pillway.ui.i18n import to_french  # noqa: E402

UI = pathlib.Path(__file__).resolve().parents[1] / "pillway" / "ui"
NOW = datetime.fromisoformat("2026-12-09T16:00:00-05:00")
NOT_SHOWN_CALLS = {"log", "snippet", "get", "startswith", "endswith", "replace", "split", "join", "search", "match",
                   "sub", "compile", "fullmatch", "findall", "setdefault", "pop"}
FRENCH = re.compile(r"[éèàçùâêîôûœ]|\b(?:vous|votre|une|des|du|est|pour|avec)\b", re.I)   # already French
SENTENCE = re.compile(r"^[A-Z][a-z']+ [a-z]")
LOG_ONLY = {"Sarah is talking"}      # a reason written to the debug log, never on screen


def untranslated_sentences():
    found = []
    for path in sorted(UI.rglob("*.py")):
        if "pharmacist" in path.parts:
            continue                                  # the pharmacist side is English on purpose
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

        def hidden(node):
            parent = parents.get(node)
            if isinstance(parent, ast.Expr):          # a docstring
                return True
            if isinstance(parent, ast.IfExp) and re.search(r"\bfr\b|lang", ast.unparse(parent.test)):
                return True                           # "Micro coupé" if fr else "You're on mute": already paired
            while parent is not None:
                if isinstance(parent, ast.Call) and isinstance(parent.func, ast.Attribute) \
                        and parent.func.attr in NOT_SHOWN_CALLS:
                    return True                       # debug logs, string tests
                parent = parents.get(parent)
            return False

        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant):
                lead = node.values[0].value
                if SENTENCE.match(lead) and not hidden(node) and not FRENCH.search(lead) \
                        and to_french(lead + "X") == lead + "X":
                    found.append(f"{path.name}:{node.lineno} f{lead!r}...")
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            text = node.value
            if not SENTENCE.match(text) or len(text.split()) < 3 or FRENCH.search(text) or hidden(node)                     or text in LOG_ONLY:
                continue
            if isinstance(parents.get(node), ast.JoinedStr):
                continue                              # checked above as a whole
            if to_french(text) == text:
                found.append(f"{path.name}:{node.lineno} {text[:80]!r}")
    return found


class FrenchLeftoverTests(unittest.TestCase):
    def test_every_english_sentence_on_the_patient_side_has_french(self):
        self.assertEqual(untranslated_sentences(), [])

    def test_profile_descriptions_have_french(self):
        from pillway.storage.profiles import PROFILES
        for profile in PROFILES:
            with self.subTest(profile=profile["id"]):
                self.assertNotEqual(to_french(profile["description"]), profile["description"])

    def test_chat_times_in_french(self):
        self.assertEqual(format_chat_time("2026-12-09T15:45:00-05:00", NOW, "fr"), "15 h 45")
        self.assertEqual(format_chat_time("2026-12-08T09:05:00-05:00", NOW, "fr"), "Hier, 9 h 05")
        self.assertEqual(format_chat_time("2026-12-03T15:45:00-05:00", NOW, "fr"), "3 déc., 15 h 45")
        self.assertEqual(format_chat_time("", NOW, "fr"), "Heure inconnue")

    def test_chat_times_in_english_are_unchanged(self):
        self.assertEqual(format_chat_time("2026-12-09T15:45:00-05:00", NOW), "3:45 PM")
        self.assertEqual(format_chat_time("2026-12-08T09:05:00-05:00", NOW), "Yesterday, 9:05 AM")
        self.assertEqual(format_chat_time("2026-12-03T15:45:00-05:00", NOW), "Dec 03, 3:45 PM")

    def test_the_chat_date_line(self):
        self.assertEqual(local_date_label(NOW, "fr"), "mercredi 9 décembre 2026")
        self.assertEqual(local_date_label(NOW), "Wednesday, December 09, 2026")

    def test_lines_built_while_the_app_runs(self):
        # the changing part (a name, a model, Windows' own error text) stays as it is; the rest is French
        for english, french in (
                ("Microphone test failed: device is busy", "Échec du test du microphone : device is busy"),
                ("Could not save microphone selection: access denied",
                 "Impossible d'enregistrer le choix du microphone : access denied"),
                ("Connected: Sarah is using DeepSeek (deepseek-flash)", "Connectée : Sarah utilise DeepSeek (deepseek-flash)"),
                ("Maria added as a local demo patient.", "Maria ajouté(e) comme patient(e) de démonstration local(e)."),
                ("Delete Maria and permanently remove their saved chat log?",
                 "Supprimer Maria et effacer définitivement son historique de clavardage?"),
                ("✓ Connected. DeepSeek (deepseek-flash) answered. Sarah will now have real conversations.",
                 "✓ Connectée. DeepSeek (deepseek-flash) a répondu. Sarah aura maintenant de vraies conversations.")):
            with self.subTest(english=english[:40]):
                self.assertEqual(to_french(english), french)
        key_note = to_french("The key is saved only in API_KEY.txt on this computer. That file is never uploaded to "
                             "GitHub. Never paste your key into chat, email or the shared config file. "
                             "DeepSeek API use is pay-as-you-go: top up your balance at platform.deepseek.com.")
        self.assertFalse(re.search(r"(?:the|is|your|never|use)", key_note, re.I), key_note)

if __name__ == "__main__":
    unittest.main()
