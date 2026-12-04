"""Tests for config/: defaults, validation messages, API key lookup and the key safety net."""

import tempfile
import unittest
from pathlib import Path

from config import ConfigError, load_settings
from config.loader import ROOT

FAKE_KEY = "AIza" + "x" * 31 + "ABCD"


class ConfigTests(unittest.TestCase):
    def make_root(self, shared="", local=None, dotenv=None, gitignore="API_KEY.txt\npillway_config.local.toml\n"):
        folder = Path(tempfile.mkdtemp())
        (folder / "settings.toml").write_text(shared, encoding="utf-8")
        if local is not None:
            (folder / "pillway_config.local.toml").write_text(local, encoding="utf-8")
        if dotenv is not None:
            (folder / ".env").write_text(dotenv, encoding="utf-8")
        (folder / ".gitignore").write_text(gitignore, encoding="utf-8")
        return folder

    def test_real_repo_config_loads(self):
        settings = load_settings(ROOT, env={})
        self.assertEqual(settings.ai.provider, "deepseek")
        self.assertEqual(settings.ai.flag_model, "deepseek-flash")
        self.assertTrue(settings.ai.deidentify_before_ai)

    def test_defaults_when_file_is_empty(self):
        settings = load_settings(self.make_root(), env={})
        self.assertEqual(settings.ai.chat_model, "deepseek-flash")
        self.assertEqual(settings.branding.assistant_name, "Sarah")

    def test_typo_gives_plain_english_error_naming_the_setting(self):
        root = self.make_root('[safety]\nblood_sugar_high = "lots"\n')
        with self.assertRaises(ConfigError) as caught:
            load_settings(root, env={})
        self.assertIn("`blood_sugar_high` must be a number", str(caught.exception))

    def test_local_file_overrides_shared_file(self):
        root = self.make_root('[ai]\nchat_model = "gemini-3.8-flash"\n',
                              local='[ai]\nchat_model = "gemini-3.5-flash-lite"\n')
        self.assertEqual(load_settings(root, env={}).ai.chat_model, "gemini-3.5-flash-lite")

    def test_key_lookup_order(self):
        # the key saved in the app comes first, then the computer's settings, then .env
        root = self.make_root(local='[ai]\napi_key = "sk-from-app"\n', dotenv="DEEPSEEK_API_KEY=sk-from-dotenv\n")
        self.assertEqual(load_settings(root, env={"DEEPSEEK_API_KEY": "sk-from-env"}).api_key, "sk-from-app")
        (root / "pillway_config.local.toml").write_text("", encoding="utf-8")
        self.assertEqual(load_settings(root, env={"DEEPSEEK_API_KEY": "sk-from-env"}).api_key, "sk-from-env")
        self.assertEqual(load_settings(root, env={}).api_key, "sk-from-dotenv")

    def test_switching_provider_is_one_line(self):
        from pillway.ai.client import model_for
        root = self.make_root('[ai]\nprovider = "gemini"\nchat_model = "deepseek-flash"\n')
        settings = load_settings(root, env={"GEMINI_API_KEY": "from-env"})
        self.assertEqual(settings.api_key, "from-env")             # the provider's usual variable
        self.assertEqual(model_for("chat", settings.ai), "gemini-3.8-flash")   # not a DeepSeek model
        settings.ai.provider = "deepseek"
        self.assertEqual(model_for("chat", settings.ai), "deepseek-flash")
        self.assertEqual(model_for("care_plan", settings.ai), "deepseek-v4-pro")

    def test_api_key_txt_comes_first_and_old_settings_files_still_work(self):
        root = self.make_root(local='[ai]\napi_key = "sk-from-old-local-file"\n')
        (root / "API_KEY.txt").write_text("# paste your key below\n\n  sk-from-key-file  \n", encoding="utf-8")
        settings = load_settings(root, env={"DEEPSEEK_API_KEY": "sk-from-env"})
        self.assertEqual((settings.api_key, settings.api_key_source), ("sk-from-key-file", "API_KEY.txt"))
        old = Path(tempfile.mkdtemp())                          # an older copy: pillway_config.toml only
        (old / "pillway_config.toml").write_text('[branding]\nassistant_name = "Sam"\n', encoding="utf-8")
        (old / ".gitignore").write_text("API_KEY.txt\n", encoding="utf-8")
        self.assertEqual(load_settings(old, env={}).branding.assistant_name, "Sam")

    def test_a_key_in_settings_toml_refuses_to_start(self):
        root = self.make_root('[ai]\napi_key = "x"\n')
        with self.assertRaises(ConfigError) as caught:
            load_settings(root, env={})
        self.assertIn("API_KEY.txt", str(caught.exception))

    def test_no_key_means_empty_key(self):
        settings = load_settings(self.make_root(), env={})
        self.assertEqual(settings.api_key, "")
        self.assertEqual(settings.masked_key(), "(none)")

    def test_key_is_masked_in_repr(self):
        settings = load_settings(self.make_root(local=f'[ai]\napi_key = "{FAKE_KEY}"\n'), env={})
        self.assertNotIn(FAKE_KEY, repr(settings))
        self.assertIn("ABCD", settings.masked_key())

    def test_key_in_shared_file_refuses_to_start(self):
        root = self.make_root(f'# {FAKE_KEY}\n')
        with self.assertRaises(ConfigError) as caught:
            load_settings(root, env={})
        self.assertIn("Remove your API key from this file", str(caught.exception))

    def test_missing_gitignore_entry_warns(self):
        settings = load_settings(self.make_root(gitignore=""), env={})
        self.assertTrue(any(".gitignore" in warning for warning in settings.warnings))

    def test_choice_setting_lists_allowed_values(self):
        root = self.make_root('[patient]\ndefault_language = "es"\n')
        with self.assertRaises(ConfigError) as caught:
            load_settings(root, env={})
        self.assertIn('"en", "fr"', str(caught.exception))


if __name__ == "__main__":
    unittest.main()
