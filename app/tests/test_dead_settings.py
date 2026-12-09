"""Bug 7: settings in settings.toml that did nothing (Dec 2026 test run).

call_enabled, listening_mode, the weekly summary day/time, the quiet hours, logo_path and
fake_watch_data were never read: changing them changed nothing. Each one now either works or is
gone, and a guard test makes sure every setting in the schema is used somewhere in the app.
"""

import pathlib
import re
import unittest
from unittest import mock

from tests.helpers import use_temp_settings

use_temp_settings()

from config import get_settings  # noqa: E402
from config.schema import SCHEMA  # noqa: E402
from pillway.ai.client import PROVIDER_MODELS  # noqa: E402
from pillway.app import PillwayApp  # noqa: E402
from pillway.ui.shell import sidebar  # noqa: E402

APP = pathlib.Path(__file__).resolve().parents[1]

# Settings the app reads without writing their name out in full.
READ_BY_NAME = {f"ai.{job}_model" for job in PROVIDER_MODELS["deepseek"]}     # client.model_for(job)
# A placeholder that only allows its one working value (email / SMS alerts are Phase 2).
ONE_VALUE_ONLY = {"pharmacist.alert_method"}


class EverySettingIsUsedTests(unittest.TestCase):
    def test_every_setting_is_read_somewhere(self):
        code = "\n".join(p.read_text(encoding="utf-8") for folder in ("pillway", "config")
                         for p in (APP / folder).rglob("*.py")
                         if p.name not in ("schema.py", "validation.py"))   # checking a format is not using it
        dead = [f"{section}.{key}" for section, keys in SCHEMA.items() for key in keys
                if f"{section}.{key}" not in READ_BY_NAME | ONE_VALUE_ONLY
                and not re.search(r"\b" + re.escape(key) + r"\b", code)]
        self.assertEqual(dead, [], "settings nothing reads: make them work or remove them")

    def test_removed_settings_are_gone_from_settings_toml_too(self):
        text = (APP.parent / "settings.toml").read_text(encoding="utf-8")
        for key in ("listening_mode", "fake_watch_data"):
            self.assertNotIn(key, SCHEMA["call"] | SCHEMA["demo"])
            self.assertNotRegex(text, rf"(?m)^{key}\s*=")

    def test_settings_toml_has_no_key_the_schema_does_not_know(self):
        from config.loader import _read_toml
        from config.validation import validate
        _clean, errors, warnings = validate(_read_toml(APP.parent / "settings.toml"), "settings.toml")
        self.assertEqual(errors + [w for w in warnings if "unknown" in w], [])


def checkup_app():
    app = mock.Mock()
    app.S = lambda value: value
    app.t = lambda key: key
    app.anim, app.status = 1.0, ""
    app.service.busy = set()
    app.intake_gate = lambda: False
    return app


class CallEnabledTests(unittest.TestCase):
    def tearDown(self):
        use_temp_settings()

    def bars(self):
        app = checkup_app()
        PillwayApp.draw_checkup(app, 0, 500, 0)
        return [call.args[0] for call in app.clickable.call_args_list]

    def test_call_is_offered_when_on(self):
        self.assertEqual(self.bars(), ["bar::Call", "bar::Chat"])

    def test_call_is_hidden_when_off(self):
        get_settings().call.call_enabled = False
        self.assertEqual(self.bars(), ["bar::Chat"])

    def test_anything_that_starts_a_call_opens_the_chat_instead_when_off(self):
        get_settings().call.call_enabled = False
        app = checkup_app()
        app.call_open = False
        PillwayApp.checkup_choice(app, "Call")
        app.open_profile_chat.assert_called_once()
        self.assertFalse(app.call_open)


class CheckInTimesTests(unittest.TestCase):
    def test_the_pharmacist_sees_the_weekly_summary_time_and_quiet_hours(self):
        use_temp_settings()
        settings = get_settings().check_ins
        settings.weekly_summary_day, settings.weekly_summary_time = "Friday", "17:30"
        settings.quiet_hours_start, settings.quiet_hours_end = "22:00", "07:00"
        from pillway.core.conversation_service import ConversationService
        record = ConversationService().store.load("maria")
        app = mock.Mock()
        app.S = lambda value: value
        app.bottom_of.return_value = app.section_title.return_value = app.btn.return_value = 0
        PillwayApp.draw_check_ins_section(app, record, 0, 0, 900, 900)
        shown = [call.args[3] for call in app.tx.call_args_list]
        self.assertIn("Friday at 17:30", shown)
        self.assertIn("no reminders from 22:00 to 07:00", shown)
        self.assertFalse(any("Step and watch data" in line for line in shown))


class Window:
    """Stands in for the app window (logo_image keeps its cache on it)."""


class LogoPathTests(unittest.TestCase):
    def tearDown(self):
        use_temp_settings()

    def test_a_logo_file_replaces_the_pillway_logo(self):
        import tempfile
        folder = pathlib.Path(tempfile.mkdtemp())
        logo = folder / "my_pharmacy.png"
        logo.write_bytes(b"png")
        get_settings().branding.logo_path = str(logo)
        image = mock.Mock()
        image.height.return_value = 40
        with mock.patch.object(sidebar.tk, "PhotoImage", return_value=image) as photo:
            self.assertIs(PillwayApp.logo_image(Window(), 40), image)
        self.assertEqual(photo.call_args.kwargs["file"], str(logo))

    def test_a_missing_logo_file_falls_back_to_the_pillway_logo(self):
        get_settings().branding.logo_path = "C:/nowhere/logo.png"
        with mock.patch.object(sidebar.tk, "PhotoImage") as photo:
            PillwayApp.logo_image(Window(), 40)
        self.assertIn("pillway-red-40.png", photo.call_args.kwargs["file"])


if __name__ == "__main__":
    unittest.main()
