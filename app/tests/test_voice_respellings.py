"""Sarah's voice misread some words. Tested on the real DeepSeek voice with Whisper listening back:
"Ugh" came out as "You"/"Ew" (0 of 4 right), "Ugg" was right 3 of 4; "Rough" at the start of a
sentence came out as "Arf"/"After" (1 of 6), "Ruff" was right 3 of 3. The voice gets the respelling
from data/keywords.json "voice_respellings"; the captions keep the normal spelling."""
import unittest

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.core.content import keywords  # noqa: E402
from pillway.voice.natural_voice import speech_text  # noqa: E402


class VoiceRespellingTests(unittest.TestCase):
    def test_ugh_and_rough_are_respelled_for_the_voice(self):
        self.assertEqual(speech_text("Ugh, that sounds rough."), "Ugg, that sounds ruff.")
        self.assertEqual(speech_text("Rough week, huh? ugh."), "Ruff week, huh? Ugg.")

    def test_only_whole_words(self):
        self.assertEqual(speech_text("Roughly a week, through the rough patch."),
                         "Roughly a week, through the ruff patch.")

    def test_the_list_lives_in_the_data_file(self):
        self.assertEqual(keywords("voice_respellings")["rough"], "ruff")

    def test_french_is_left_alone(self):
        self.assertEqual(speech_text("Ugh, rough.", "fr"), "Ugh, rough.")


if __name__ == "__main__":
    unittest.main()
