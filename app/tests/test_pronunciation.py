"""DeepSeek's voice read "it" as "I.T." and "1 to 10" in Chinese (user's log #3).

Checked against the real voice + Whisper: a capital "It" and number words were read right 40/40.
"""
import unittest

from pillway.voice.natural_voice import speech_text


class PronunciationTests(unittest.TestCase):
    def test_it_is_never_read_as_letters(self):
        said = speech_text("Okay, I've noted it. How bad is it? If it's bad, that'll do it.")
        self.assertNotRegex(said, r"\bit\b")
        self.assertIn("noted It.", said)
        self.assertIn("If It's", said)

    def test_small_number_ranges_are_words(self):
        self.assertIn("from one to ten", speech_text("How bad is it, from 1 to 10?"))
        self.assertIn("one to ten", speech_text("Rate it 1-10."))

    def test_real_readings_keep_their_digits(self):
        said = speech_text("Your sugar was 7.2 and blood pressure 142/90.")
        self.assertIn("7.2", said)
        self.assertIn("142 over 90", said)
        self.assertIn("0.8 to 1.0 grams", speech_text("Aim for 0.8-1.0 g/kg."))
        self.assertIn("5 to 10.5", speech_text("between 5 to 10.5"))
        self.assertIn("one to ten.", speech_text("Rate it 1 to 10."))

    def test_french_is_untouched(self):
        self.assertIn("1 à 10", speech_text("De 1 à 10?", "fr"))

    def test_words_containing_it_are_untouched(self):
        self.assertIn("with a little bit", speech_text("Start with a little bit of fruit."))


if __name__ == "__main__":
    unittest.main()
