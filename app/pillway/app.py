"""The main window: creates the canvas, holds UI state, scales and routes drawing to screens.

Called by: Pillway.py (python Pillway.py).
Each screen lives in its own file under pillway/ui/ and is mixed into PillwayApp below.
To add a screen: write a mixin in pillway/ui/..., add it to the class list, and route to it in render().
No business rules live here: those are in pillway/core.
"""

import ctypes
import sys
import time
import tkinter as tk
from tkinter import messagebox  # noqa: F401  (tests patch pillway.app.messagebox)

from config import get_settings

from .core.conversation_service import ConversationService
from .core.medical_robot import MedicalRobot
from .storage import app_state
from .storage.chat_history import ChatHistoryStore
from .storage.patient_store import PatientStore
from .storage.profile_store import ProfileStore
from .ui.canvas_helpers import CanvasHelpersMixin
from .ui.components.buttons import ButtonsMixin
from .ui.components.dropdown import DropdownMixin
from .ui.components import app_icon, smooth
from .ui.components.icons import IconMixin
from .ui.components.motion import MotionMixin
from .ui.components.scroll_area import ScrollAreaMixin
from .ui.i18n import I18nMixin
from .ui.live_sync import LiveSyncMixin
from .ui.login import LoginMixin
from .ui.patient.call import CallMixin
from .ui.patient.call_audio import CallAudioMixin
from .ui.patient.care_plan import PatientCarePlanMixin
from .ui.patient.chat import ChatMixin
from .ui.patient.chat_actions import ChatActionsMixin
from .ui.patient.check_up import CheckUpMixin
from .ui.patient.consent import ConsentMixin
from .ui.patient.dashboard import PatientDashboardMixin
from .ui.patient.info_pages import InfoPagesMixin, has_info_page
from .ui.patient.check_in_popup import CheckInPopupMixin
from .ui.patient.intake import IntakeMixin
from .ui.patient.ai_connection import AIConnectionMixin
from .ui.patient.manage_profiles import ManageProfilesMixin
from .ui.patient.medications import MedicationsMixin
from .ui.patient.orders import OrdersMixin
from .ui.patient.prescription import PrescriptionMixin
from .ui.patient.settings import SettingsMixin
from .ui.patient.tasks import TasksMixin
from .ui.pharmacist.bot_settings import BotSettingsMixin
from .ui.pharmacist.care_plan_editor import CarePlanEditorMixin
from .ui.pharmacist.check_ins import CheckInsMixin
from .ui.pharmacist.consult_pages import ConsultPagesMixin
from .ui.pharmacist.consult_pages_more import ConsultPagesMoreMixin
from .ui.pharmacist.dashboard import PharmacistDashboardMixin
from .ui.pharmacist.flags import FlagsMixin
from .ui.pharmacist.highlights import HighlightsMixin
from .ui.pharmacist.log import LogMixin
from .ui.pharmacist.medication_review import MedicationReviewMixin
from .ui.pharmacist.patient_detail import PatientDetailMixin
from .ui.pharmacist.workspace_router import WorkspaceRouterMixin
from .ui.profile_actions import ProfileActionsMixin
from .ui.shell.header import HeaderMixin
from .ui.shell.sidebar import SidebarMixin
from .ui.theme import BASE_H, BASE_W, BORDER, RED, SURFACE, pick_font
from .ui import theme


def enable_high_dpi():
    """Keep every Tk canvas primitive at the screen's physical resolution, and load our font."""
    from .ui.theme import load_bundled_fonts
    load_bundled_fonts()
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


class PillwayApp(
    # sign-in and live updates
    LoginMixin, LiveSyncMixin,
    # patient screens
    PatientDashboardMixin, IntakeMixin, CheckInPopupMixin, CheckUpMixin, CallMixin, CallAudioMixin, ChatMixin, ChatActionsMixin, ConsentMixin,
    MedicationsMixin, PrescriptionMixin, OrdersMixin, TasksMixin, PatientCarePlanMixin, SettingsMixin, InfoPagesMixin, AIConnectionMixin,
    ManageProfilesMixin, ProfileActionsMixin,
    # pharmacist screens
    PharmacistDashboardMixin, PatientDetailMixin, FlagsMixin, HighlightsMixin, LogMixin,
    CarePlanEditorMixin, MedicationReviewMixin, CheckInsMixin, BotSettingsMixin,
    WorkspaceRouterMixin, ConsultPagesMixin, ConsultPagesMoreMixin,
    # shared shell and components
    SidebarMixin, HeaderMixin, DropdownMixin, ScrollAreaMixin, ButtonsMixin, IconMixin,
    I18nMixin, CanvasHelpersMixin, MotionMixin,
    tk.Tk,
):
    def __init__(self, start_role=""):
        enable_high_dpi()
        super().__init__()
        settings = get_settings()
        self.title(settings.branding.app_name)
        app_icon.set_window_icon(self, RED)
        self.geometry("1500x900")
        self.minsize(900, 560)
        self.configure(bg=SURFACE)
        self.protocol("WM_DELETE_WINDOW", self.close_application)
        pick_font(self)
        self.option_add("*Font", (theme.FONT, 11))

        self.c = tk.Canvas(self, bg=SURFACE, highlightthickness=0, bd=0)
        self.c.pack(fill="both", expand=True)
        self._click_targets = []
        self.c.bind("<Button-1>", self._dispatch_expanded_click, add="+")
        self.c.bind("<Button-1>", self.close_dropdown_on_outside_click, add="+")
        self.page_scroll = 0
        self._page_overflow = 0
        self._page_scroll_key = None
        self._page_drag = None
        self._page_thumb_geo = (0, 0)
        self.c.bind("<B1-Motion>", self._page_drag_move, add="+")
        self.c.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_page_drag", None), add="+")
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_all(sequence, self._page_wheel, add="+")

        # shared data (one source of truth for both roles)
        self.store = PatientStore()
        if settings.call.speech_to_text_engine in ("auto", "whisper"):
            from .storage.paths import data_folder
            from .voice import whisper_input
            if whisper_input.available():  # load the speech model now, so the mic is instant later
                whisper_input.preload(data_folder() / "models", lang=settings.patient.default_language)
        from .voice import tts
        tts.preload(settings.patient.default_language)   # calls and Read aloud: the first one doesn't wait
        self.service = ConversationService(store=self.store)
        self.role = None                  # None = sign-in screen, "patient" or "pharmacist"
        self.lang = settings.patient.default_language
        self.patient_id = "maria"         # the patient record shown on the patient side
        self.record = None                # cached copy of that record (refreshed by live sync)

        # UI state
        self.section = "Dashboard"
        self.tab = "Check up"
        self.banner = True
        self.dropdown = None              # None | "notifications" | "profile"
        self.dropdown_frame = None
        self.dropdown_menu = None
        self._branded_menu_window = None   # the open in-window menu, if any
        self.dropdown_window = None
        self._popover_kind = None
        self._popover_opened_now = False
        self._popover_bindings = False
        self.profile_edit_vars = {}         # unsaved edits in the profile editor
        self.ai_connection_status = ""      # Settings > AI connection
        self.ai_key_entry = None
        self.profile_page_index = 0
        self._profile_page_frame = self._profile_viewport = None
        self._profile_slide_in = 0
        self._profile_drag_dx = 0
        self._profile_swipe_origin = None
        self._chat_toast_x = self._chat_toast_y = None
        self._toast_token = 0
        self.notification_prefs = {}      # Settings > Notifications switches (this session only)
        self.anim = 1.0                   # 0 -> 1 slide-in for the Check up bars
        self._checkup_animation_job = None
        self._checkup_animation_started = None
        self.status = ""                  # small message under Check up bars
        self.toast = ""                   # short confirmation message ("Saved", "Resolved")
        self.prescriptions = []
        self.notifications = []
        self.profile_status = ""
        self.doctor_status = ""
        self.doctor_section = "User account information"
        self.detail_section = "Flagged messages"
        self.doctor_workspace_open = False
        prefs = app_state.load()
        if "microphone_device" in prefs:
            settings.call.microphone_device = str(prefs["microphone_device"])
        self.dash_filter, self.dash_sort, self.dash_view = prefs["filter"], prefs["sort"], prefs["view"]
        if "review_required" in prefs:  # the pharmacist's switch on the care plan screen
            settings.pharmacist.pharmacist_review_required = prefs["review_required"]
        self.recently_moved = {}
        self.expanded_flags = set()
        self.consent_declined = False
        self.task_ids = []
        self._last_order = []
        self._dropdown_opened_by_click = False
        self.bell_box = (0, 0)
        self.profile_box = (0, 0)
        self.show_resolved = False
        self.show_history = False

        # accounts (Manage profiles) and the older per-profile chat log (kept for compatibility)
        self.profile_store = ProfileStore()
        self.profiles = {profile["id"]: profile for profile in self.profile_store.load()}
        patient_ids = [pid for pid, p in self.profiles.items() if p["role"] == "Patient"]
        self.active_profile_id = "patient" if "patient" in patient_ids else patient_ids[0]
        self.selected_patient_id = "maria"
        self.chat_history = ChatHistoryStore(self.profiles)
        self.chat_logs = self.chat_history.load()
        self.chat_messages = self.chat_logs[self.active_profile_id]
        self.medical_robots = {pid: MedicalRobot() for pid in patient_ids}
        self.medical_robot = self.medical_robots[self.active_profile_id]

        self.prescription_flow = False
        self.prescription_stage = None
        self.prescription_photo = ""
        self.prescription_draft = ""
        self.prescription_entry = None
        self.chat_open = False
        self.call_open = False
        self.intake_open = False          # the first-visit health questionnaire is showing
        self.intake_later = False         # the patient pressed "Do this later" (this sign-in only)
        self.intake_form = None
        self.intake_errors = {}
        self.check_in_popup_dismissed = False   # "Later" on the Necessary check-in popup (this sign-in)
        self.call_state = {}
        self.call_listener = None
        self.call_events = None
        self._call_poll_job = None
        self.microphone_test_listener = None
        self.microphone_test_events = None
        self.microphone_test_active = False
        self.microphone_test_level = 0.0
        self.microphone_test_status = ""
        self.microphone_test_error = False
        self._mic_test_job = None
        self.chat_draft = ""
        self._unsent_chat = []      # messages that never reached Sarah, put back in the box
        self.chat_focus_requested = False
        self.chat_entry = None
        self.voice_listener = None
        self.voice_events = None
        self.voice_typing_active = False
        self.voice_typing_status = ""
        self.voice_typing_had_text = False
        self.voice_typing_error = False
        self._voice_typing_job = None
        self.chat_view_frame = None
        self.chat_message_canvas = None
        self.chat_scrollbar = None
        self.embedded_frames = []
        self.doctor_tabs_frame = None
        self.doctor_log_frame = None
        self.doctor_patients_frame = None
        self.profiles_view_frame = None
        self.tasks = []
        self._task_toggle_jobs = {}

        self._job = None
        self.c.bind("<Configure>", self._schedule_render)
        self.bind_all("<Escape>", lambda _e: self.on_escape())
        self.start_live_sync()
        if start_role in ("patient", "pharmacist"):
            self.after(50, lambda: self.sign_in(start_role))
        else:
            self.after(50, self.render)

    def _schedule_render(self, _event=None):
        if self._job:
            self.after_cancel(self._job)
        self._job = self.after(10, self.render)

    # ---- drawing ------------------------------------------------------------------

    # ---- page scrolling ---------------------------------------------------------------
    # Every page is drawn at full height; if it is taller than the window, the page is
    # shifted up by page_scroll, the parts outside the panel are covered, and a slim
    # scrollbar plus the mouse wheel let the person reach everything.

    # ---- page animations: each new page glides up into place; leaving a call glides it down ----

    def _anim_seconds(self, base):
        ui = get_settings().ui
        return base / ui.animation_speed if ui.animations else 0.0

    def _start_page_enter(self, distance):
        duration = self._anim_seconds(0.26)
        if not duration:
            return
        self._enter = {"start": time.monotonic(), "duration": duration, "distance": self.S(distance), "applied": 0.0}
        if not getattr(self, "_enter_job", None):
            self._enter_job = self.after(16, self._page_enter_tick)

    def _page_enter_offset(self):
        enter = getattr(self, "_enter", None)
        if not enter:
            return 0.0
        p = min(1.0, (time.monotonic() - enter["start"]) / enter["duration"])
        return enter["distance"] * (1 - p) ** 3          # ease-out: fast at first, then settles

    def _apply_page_enter(self):
        """Freshly drawn page items start at the current animation offset."""
        enter = getattr(self, "_enter", None)
        if enter:
            offset = self._page_enter_offset()
            self.c.move("page_enter", 0, offset)
            enter["applied"] = offset

    def _page_enter_tick(self):
        self._enter_job = None
        enter = getattr(self, "_enter", None)
        if not enter:
            return
        offset = self._page_enter_offset()
        self.c.move("page_enter", 0, offset - enter["applied"])
        enter["applied"] = offset
        if offset > 0.5:
            self._enter_job = self.after(16, self._page_enter_tick)
        else:
            self.c.move("page_enter", 0, -offset)
            self._enter = None

    def animate_page_exit(self, then, distance=26):
        """Glide the page down a little, then run `then` (used when a call ends)."""
        duration = self._anim_seconds(0.18)
        if not duration:
            then()
            return
        start, moved = time.monotonic(), [0.0]

        def tick():
            p = min(1.0, (time.monotonic() - start) / duration)
            target = self.S(distance) * p * p
            self.c.move("page_enter", 0, target - moved[0])
            moved[0] = target
            if p < 1:
                self.after(16, tick)
            else:
                then()
        tick()

    def _page_key(self):
        return (self.role, self.section, self.tab,
                getattr(self, "intake_open", None), getattr(self, "intake_step", None),
                self.chat_open, self.call_open, getattr(self, "doctor_workspace_open", None),
                getattr(self, "prescription_flow", None), getattr(self, "selected_patient_id", None))

    def _scroll_page(self, first_target):
        key = self._page_key()
        if key != self._page_scroll_key:
            entering_call = self.call_open and not (self._page_scroll_key or (None,) * 7)[6]
            self._page_scroll_key = key
            self.page_scroll = 0
            self._start_page_enter(28 if entering_call else 14)
        self._page_overflow = 0
        px1, py1, px2, py2 = self.panel_box()
        # the sidebar/header, the white sheet and floating buttons stay put
        fixed = set()
        for tag in ("chrome", "sheet", "chat_fab"):
            fixed |= set(self.c.find_withtag(tag))
        items = [i for i in self.c.find_all() if i not in fixed]
        for item in items:
            self.c.addtag_withtag("page_enter", item)
        boxes = [self.c.bbox(i) for i in items]
        bottoms = [b[3] for b in boxes if b]
        if not bottoms:
            return
        overflow = max(bottoms) - (py2 + self.S(4))
        if overflow <= 0:
            self.page_scroll = 0
            return
        overflow += self.S(24)  # a little breathing room under the last button
        self._page_overflow = overflow
        self.page_scroll = max(0, min(self.page_scroll, overflow))
        shift = -self.page_scroll
        for item in items:
            self.c.addtag_withtag("page_content", item)
        if shift:
            self.c.move("page_content", 0, shift)
            moved = []
            for x1, y1, x2, y2, bounds, func in self._click_targets[first_target:]:
                b = (bounds[0], bounds[1] + shift, bounds[2], bounds[3] + shift)
                if b[3] > py1 and b[1] < py2:  # only buttons you can actually see
                    moved.append((x1, y1 + shift, x2, y2 + shift, b, func))
            self._click_targets[first_target:] = moved
        # typing boxes etc. float above the canvas, so hide any that slid out of view
        for item in items:
            if self.c.type(item) == "window":
                box = self.c.bbox(item)
                if box and (box[1] < py1 or box[3] > py2):
                    self.c.itemconfigure(item, state="hidden")
        bg = self.c.cget("bg")
        for box in ((self.sw, 0, self.w, py1), (self.sw, py2, self.w, self.h)):
            self.c.create_rectangle(*box, fill=bg, outline="", tags="page_cover")
        self.c.create_line(px1, py1, px2, py1, fill=BORDER, tags="page_cover")
        self.c.create_line(px1, py2, px2, py2, fill=BORDER, tags="page_cover")
        self.c.tag_raise("page_cover")
        self.c.tag_raise("chrome")
        self.c.tag_raise("chat_fab")
        # slim scrollbar on the right edge of the panel
        track_top, track_bottom = py1 + self.S(8), py2 - self.S(8)
        track = track_bottom - track_top
        view = py2 - py1
        thumb = max(self.S(40), track * view / (view + overflow))
        top = track_top + (track - thumb) * self.page_scroll / overflow
        x = px2 - self.S(9)
        self.c.create_line(x, track_top, x, track_bottom, fill="#eceef2",
                           width=max(4, self.S(6)), capstyle="round", tags="page_track")
        self.c.create_line(x, top, x, top + thumb, fill="#b9bfca",
                           width=max(4, self.S(6)), capstyle="round", tags="page_thumb")
        self._page_thumb_geo = (track_top, track - thumb)
        self.c.tag_bind("page_thumb", "<ButtonPress-1>", self._page_thumb_press)
        self.c.tag_bind("page_thumb", "<Enter>", lambda e: self.c.configure(cursor="hand2"))
        self.c.tag_bind("page_thumb", "<Leave>", lambda e: self.c.configure(cursor=""))
        self.c.tag_bind("page_track", "<ButtonPress-1>", self._page_track_click)

    def _page_thumb_press(self, event):
        self._page_drag = (event.y, self.page_scroll)
        return "break"

    def _page_track_click(self, event):
        track_top, room = self._page_thumb_geo
        if room > 0:
            self.page_scroll = (event.y - track_top) / room * self._page_overflow
            self.render()
        return "break"

    def _page_drag_move(self, event):
        if not self._page_drag or not self._page_overflow:
            return
        start_y, start_scroll = self._page_drag
        room = self._page_thumb_geo[1] or 1
        self.page_scroll = start_scroll + (event.y - start_y) * self._page_overflow / room
        self.render()

    def _page_wheel(self, event):
        if not self._page_overflow or self.dropdown:
            return
        widget = event.widget
        try:
            if widget.winfo_toplevel() is not self:
                return
        except (AttributeError, tk.TclError):
            return
        # lists with their own scroll box (care plan, tasks, ...) scroll themselves
        while widget is not None and widget is not self.c:
            if isinstance(widget, tk.Canvas) and widget.bind("<MouseWheel>"):
                return
            widget = getattr(widget, "master", None)
        if getattr(event, "num", None) == 4:
            step = -1
        elif getattr(event, "num", None) == 5:
            step = 1
        else:
            step = -1 if event.delta > 0 else 1
        before = self.page_scroll
        self.page_scroll = max(0, min(self._page_overflow, self.page_scroll + step * self.S(70)))
        if self.page_scroll != before:
            self.render()

    def _clear_embedded_widgets(self):
        """Embedded Tk widgets sit above the canvas, so they are rebuilt on every render."""
        if self.prescription_entry and self.prescription_entry.winfo_exists():
            self.prescription_draft = self.prescription_entry.get()
            self.prescription_entry.destroy()
            self.prescription_entry = None
        if self.chat_entry and self.chat_entry.winfo_exists():
            current = self.chat_entry.get()
            self.chat_draft = "" if current == self.t("chat.placeholder") else current
            self.chat_entry.destroy()
            self.chat_entry = None
        for attribute in ("chat_view_frame", "doctor_tabs_frame", "doctor_log_frame", "profiles_view_frame",
                          "doctor_patients_frame", "dropdown_frame"):
            frame = getattr(self, attribute)
            if frame and frame.winfo_exists():
                frame.destroy()
            setattr(self, attribute, None)
        # (self.embedded_frames: kept until the redraw is done, so a scrolling area in the same place
        # is reused instead of rebuilt: see start_redraw_keeping_scrolls in scroll_area.py)
        self.chat_message_canvas = None
        self.chat_scrollbar = None

    def render(self):
        self._job = None
        if not self.chat_open and self.voice_listener:
            self._stop_voice_typing()
        if self.section != "Microphone" and self.microphone_test_listener:
            self._stop_microphone_test()
        self._click_targets = []
        for job in self._task_toggle_jobs.values():
            self.after_cancel(job)
        self._task_toggle_jobs.clear()
        restore_chat_focus = self.chat_focus_requested or (
            self.chat_entry is not None and self.chat_entry.winfo_exists() and self.focus_get() == self.chat_entry)
        self.chat_focus_requested = False
        self._clear_embedded_widgets()
        self.start_redraw_keeping_scrolls()     # BUG FIX (blinking text): scrolling areas are kept
        smooth.forget(self.c)
        w, h = max(self.c.winfo_width(), 1), max(self.c.winfo_height(), 1)
        self.w, self.h = w, h
        self.s = min(w / BASE_W, h / BASE_H)
        self.sw = self.S(300)  # sidebar width
        if self.role is None:
            self.draw_login()
            self.drop_unused_scrolls()
            return
        self.refresh_record()
        self.draw_sidebar()
        self.draw_header()
        self.c.addtag_all("chrome")  # sidebar + header never scroll
        first_target = len(self._click_targets)
        if self.section == "Dashboard":
            if self.role == "pharmacist":
                if self.doctor_workspace_open:
                    self.draw_patient_detail()
                else:
                    self.draw_pharmacist_dashboard()
            else:
                self.draw_dashboard()
        else:
            # every other page sits on the same white sheet as the dashboard
            self.draw_sheet(*self.panel_box())
        if self.section == "Dashboard":
            pass
        elif self.section == "Settings":
            self.draw_settings()
        elif self.section == "Manage profiles":
            self.draw_manage_profiles()
        elif self.section == "Edit profile":
            self.draw_profile_editor()
        elif self.section == "AI connection":
            self.draw_ai_connection()
        elif self.section == "Microphone":
            self.draw_microphone_settings()
        elif self.section != "FAQ" and has_info_page(self.section):
            self.draw_info_page(self.section)
        else:
            self.draw_placeholder_page(self.section)
        self._scroll_page(first_target)
        self._apply_page_enter()          # a page that is gliding in starts at its current offset
        if self.toast:
            self.draw_toast()
        if self.lang == "fr" and self.role == "patient":
            self.translate_screen()
        self.lift_popover()
        if self.dropdown:
            self.draw_dropdown()
        self.drop_unused_scrolls()
        if restore_chat_focus and self.chat_open and self.chat_entry:
            self.chat_entry.focus_set()
            self.chat_focus_in()
            self.chat_entry.icursor(tk.END)

    # ---- navigation -----------------------------------------------------------------

    def go(self, section):
        self._cancel_checkup_animation()
        if self.call_open:
            self.close_call_preview()
        elif self.chat_open:
            self._end_chat_session()
        self._stop_call_input()
        self.dropdown = None
        self.chat_open = False
        self.call_open = False
        if section in ("Medications", "Orders", "Tasks", "Care plan") and self.role == "patient":
            self.section = "Dashboard"
            self.select_tab(section)
            return
        self.section = section
        if section == "Dashboard":
            if self.role == "patient":
                self.select_tab(self.tab)
                return
            self.doctor_workspace_open = False
        self.render()

    def toggle_dropdown(self, which):
        self.dropdown = None
        menu_open = getattr(self, "_branded_menu_window", None) is not None
        if menu_open and getattr(self, "_popover_kind", None) == which:  # second click closes it
            self._close_branded_menu()
            return
        if which is None:
            self.render()
        else:
            self.show_menu(which)

    def on_escape(self):
        if getattr(self, "_branded_menu_window", None):
            self._close_branded_menu()
        elif getattr(self, "dropdown_window", None):
            self._close_profile_menu()
        elif self.dropdown:
            self.toggle_dropdown(None)
        elif self.role == "pharmacist" and self.doctor_workspace_open:
            self.return_to_doctor_patient_list()
        elif self.chat_open or self.call_open:
            self.close_chat()

    def flash(self, message):
        """Show a short confirmation (instant feedback on every click)."""
        self.toast = message
        self.render()
        self._toast_token += 1
        token = self._toast_token
        self.after(self.toast_ms(), lambda: self._clear_toast(token))

    def _clear_toast(self, token=None):
        if self.toast and (token is None or token == self._toast_token):
            self.dismiss_toast()

    def close_application(self):
        listener = self.call_listener
        voice_listener = self.voice_listener
        microphone_test_listener = self.microphone_test_listener
        if self.call_open:
            state = self.call_state or {}
            if state.get("session_id"):
                self.service.end_session(self.patient_id, state["session_id"])
        elif self.chat_open:
            self._end_chat_session()
        self._stop_call_input()
        self._stop_voice_typing()
        self._stop_microphone_test()
        if listener and listener.is_alive():
            listener.thread.join(timeout=1)
        if voice_listener and voice_listener.is_alive():
            voice_listener.thread.join(timeout=1)
        if microphone_test_listener and microphone_test_listener.is_alive():
            microphone_test_listener.thread.join(timeout=1)
        self._cancel_checkup_animation()
        for job in self._task_toggle_jobs.values():
            self.after_cancel(job)
        self._task_toggle_jobs.clear()
        self.destroy()
