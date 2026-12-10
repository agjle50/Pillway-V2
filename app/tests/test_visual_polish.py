"""Bug 15: four small visual issues seen in the real window.

1. An error toast ("Something went wrong...") from background work never went away.
2. Care plan tab: the plan's scroll area covered the round chat button (only a red sliver showed).
3. The check-in popup sat on the Call/Chat cards with nothing behind it: bits of them stuck out.
4. "Sarah is responding" stayed up to 0.7 s after her reply was ready.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from tests.helpers import use_temp_settings

use_temp_settings()

from pillway.ui.components import smooth  # noqa: E402
from pillway.ui.live_sync import LiveSyncMixin  # noqa: E402
from pillway.ui.patient.chat import ChatMixin, chat_pacing, start_pacing  # noqa: E402
from pillway.ui.patient.check_in_popup import CheckInPopupMixin  # noqa: E402
from pillway.ui.patient.dashboard import PatientDashboardMixin  # noqa: E402


class Window(LiveSyncMixin):
    """Just enough of the app window for the live-sync loop."""

    def __init__(self, error):
        self.timers, self.toast, self._toast_token = [], "", 0
        self._pending_session_ends, self._unsent_chat = {}, None
        self.service, self.store = SimpleNamespace(busy=set()), SimpleNamespace(stamp=lambda: 1)
        self._background_errors, self._background_done = [error], True
        self.role, self._last_stamp = "patient", (1, ())

    def after(self, ms, fn):
        self.timers.append((ms, fn))

    def render(self):
        pass

    def _user_is_typing_elsewhere(self):
        return False

    def _clear_toast(self, token=None):
        if token == self._toast_token:
            self.toast = ""


class ErrorToastTests(unittest.TestCase):
    def test_a_background_error_toast_goes_away_by_itself(self):
        settings = use_temp_settings()
        settings.ui.error_toast_seconds = 6.0
        window = Window("Something went wrong. Please try again.")
        window._poll_changes()
        self.assertEqual(window.toast, "Something went wrong. Please try again.")
        clear = [fn for ms, fn in window.timers if ms == 6000]
        self.assertEqual(len(clear), 1, "an error toast needs its own timer (errors get a bit longer to read)")
        clear[0]()
        self.assertEqual(window.toast, "")


class CarePlanChatButtonTests(unittest.TestCase):
    def app(self, tab):
        app = SimpleNamespace(tab=tab, sw=300, w=1500, h=900, S=lambda v: v,
                              panel_box=lambda: (314, 92, 1486, 886))
        app.chat_fab_spot = lambda: PatientDashboardMixin.chat_fab_spot(app)
        return app

    def test_the_plan_stops_above_the_round_chat_button(self):
        app = self.app("Care plan")
        _cx, cy, r = PatientDashboardMixin.chat_fab_spot(app)
        self.assertLess(PatientDashboardMixin.content_bottom(app, 886), cy - r)

    def test_tabs_without_a_scroll_area_keep_their_full_height(self):
        self.assertEqual(PatientDashboardMixin.content_bottom(self.app("Check up"), 886), 886 - 16)


class PopupBackdropTests(unittest.TestCase):
    def test_the_backdrop_is_see_through(self):
        image = smooth.veil_image(40, 30, (11, 18, 64), 0.35)
        self.assertEqual(image.size, (40, 30))
        self.assertEqual(image.getpixel((5, 5)), (11, 18, 64, round(0.35 * 255)))

    def test_the_popup_dims_the_page_behind_it_first(self):
        settings = use_temp_settings()
        settings.ui.popup_backdrop_opacity = 0.35
        calls = []
        app = MagicMock()
        app.S = lambda v: v
        app.tr = lambda text: text
        app.veil.side_effect = lambda *a, **k: calls.append("veil")
        app.rrect.side_effect = lambda *a, **k: calls.append("card")
        CheckInPopupMixin.draw_check_in_popup(app, 314, 92, 1486, 886)
        self.assertEqual(calls[0], "veil")
        args = app.veil.call_args[0]
        self.assertEqual(args[:4], (314, 92, 1486, 886))

    def test_no_backdrop_when_turned_off(self):
        settings = use_temp_settings()
        settings.ui.popup_backdrop_opacity = 0.0
        app = MagicMock()
        app.S = lambda v: v
        app.tr = lambda text: text
        CheckInPopupMixin.draw_check_in_popup(app, 314, 92, 1486, 886)
        app.veil.assert_not_called()


class RespondingDotsTests(unittest.TestCase):
    def setUp(self):
        self.settings = use_temp_settings()
        self.settings.ui.chat_reply_check_seconds = 0.1
        self.app = SimpleNamespace(patient_id="maria", service=SimpleNamespace(busy={"maria"}), chat_open=True,
                                   _chat_pace_job=None, timers=[], render=MagicMock())
        self.app.after = lambda ms, fn: self.app.timers.append((ms, fn)) or "job"
        self.app._chat_pace_tick = lambda: ChatMixin._chat_pace_tick(self.app)
        with patch("pillway.ui.patient.chat.time.monotonic", return_value=100.0):
            start_pacing(self.app, {"messages": []})

    def test_while_she_types_the_chat_checks_often_for_her_reply(self):
        _shown, typing, wake = chat_pacing(self.app, {"messages": []}, now=105.0)
        self.assertTrue(typing)
        self.assertAlmostEqual(wake, 0.1)          # was 0.25 s plus a full redraw each time

    def test_the_check_is_cheap_until_her_reply_is_back(self):
        self.app._chat_typing_shown = True
        ChatMixin._chat_pace_tick(self.app)
        self.app.render.assert_not_called()        # nothing changed: no redraw (one costs 0.1-0.3 s)
        self.assertEqual(self.app.timers[-1][0], 100)
        self.app.service.busy.clear()              # her reply is back
        ChatMixin._chat_pace_tick(self.app)
        self.app.render.assert_called_once()


if __name__ == "__main__":
    unittest.main()
