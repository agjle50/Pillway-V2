"""The double-click Windows app (see app/tools/build_windows_app.py).

A packaged app has no Pillway.py next to its code: it must find settings.toml, data/ and
ai_instructions/ next to Pillway.exe, and the build must never put API_KEY.txt in the package.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.helpers import use_temp_settings

use_temp_settings()

from config import loader  # noqa: E402


class PackagedAppTests(unittest.TestCase):
    def test_a_packaged_app_reads_its_files_next_to_the_exe(self):
        exe = Path("C:/Users/someone/Desktop/Pillway/Pillway.exe")
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(exe)):
            self.assertEqual(loader.project_root(), exe.parent)

    def test_from_source_the_project_folder_is_used(self):
        self.assertTrue((loader.project_root() / "settings.toml").exists())

    def test_the_build_never_ships_the_keys(self):
        from tools import build_windows_app
        shipped = {Path(item).name for item in build_windows_app.FILES_NEXT_TO_EXE}
        self.assertNotIn("API_KEY.txt", shipped)
        self.assertNotIn(".env", shipped)
        self.assertIn("settings.toml", shipped)


if __name__ == "__main__":
    unittest.main()
