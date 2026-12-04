"""Settings > AI connection: the key is saved only to API_KEY.txt (gitignored)."""

import tempfile
import unittest
from pathlib import Path

from tests.helpers import use_temp_settings

use_temp_settings()

try:
    from pillway.ui.patient.ai_connection import KEY_PATTERN, save_key_to_local_file
except ImportError:  # no tkinter on this computer
    raise unittest.SkipTest("tkinter is not installed")

KEY = "AIzaSy" + "a" * 33


class SaveKeyTests(unittest.TestCase):
    def test_the_key_is_saved_in_api_key_txt_and_read_back(self):
        from config.loader import read_key_file
        with tempfile.TemporaryDirectory() as folder:
            path = save_key_to_local_file(Path(folder), KEY)
            self.assertEqual(path.name, "API_KEY.txt")
            self.assertEqual(read_key_file(folder), KEY)
            save_key_to_local_file(Path(folder), "sk-" + "b" * 32)      # a new key replaces the old one
            self.assertEqual(read_key_file(folder), "sk-" + "b" * 32)
            self.assertNotIn(KEY, path.read_text())

    def test_first_start_creates_the_file_and_moves_an_old_key_into_it(self):
        from config.loader import ensure_key_file, read_key_file
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "pillway_config.local.toml").write_text('[ai]\napi_key = "sk-oldplace1234567890abcd"\n')
            path = ensure_key_file(folder)
            self.assertIn("Paste your AI key", path.read_text())
            self.assertEqual(read_key_file(folder), "sk-oldplace1234567890abcd")
        with tempfile.TemporaryDirectory() as folder:          # nothing to move: an empty file with the note
            ensure_key_file(folder)
            self.assertEqual(read_key_file(folder), "")

    def test_only_real_looking_keys_are_accepted(self):
        self.assertTrue(KEY_PATTERN.match(KEY))
        for bad in ("", "hello", "AIzashort", "sk-ant-" + "a" * 40):
            self.assertFalse(KEY_PATTERN.match(bad))

    def test_the_local_file_is_gitignored(self):
        root = Path(__file__).resolve().parents[2]
        self.assertIn("API_KEY.txt", (root / ".gitignore").read_text())


if __name__ == "__main__":
    unittest.main()
