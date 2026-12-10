"""Keeps the screen in step with the shared data, and runs slow work off the UI thread.

Called by: pillway/app.py (start_live_sync) and the chat/call/pharmacist screens.
- Every 0.7 s it checks whether any patient file changed (this window OR another window /
  process). If so, it redraws: the pharmacist's red badge, live chat and ACTIVE dot update
  within about a second, with no restart.
- run_in_background(work) runs AI calls in a worker thread so the window never freezes.
"""

import threading


POLL_MS = 700


def _poll_ms():
    """[ui] live_refresh_seconds in settings.toml."""
    try:
        from config import get_settings
        return max(200, round(float(get_settings().ui.live_refresh_seconds) * 1000))
    except Exception:
        return POLL_MS


class LiveSyncMixin:
    def start_live_sync(self):
        self._last_stamp = None
        self._background_done = False
        self._background_errors = []
        self._pending_session_ends = {}
        self.after(_poll_ms(), self._poll_changes)

    def refresh_record(self):
        """Load the latest copy of the patient shown on the patient side."""
        if self.role == "patient":
            self.record = self.store.load(self.patient_id)
            self.lang = self.record.get("language", self.lang)
        return self.record

    def _poll_changes(self):
        try:
            for (patient_id, session_id), duration_s in list(self._pending_session_ends.items()):
                if patient_id not in self.service.busy:
                    self._pending_session_ends.pop((patient_id, session_id), None)
                    self.service.end_session(patient_id, session_id, duration_s)
            stamp = (self.store.stamp(), tuple(sorted(self.service.busy)))
            if getattr(self, "_unsent_chat", None):
                self.restore_unsent_chat()    # a message that never reached Sarah goes back in the box
            client = getattr(getattr(self.service, "brain", None), "client", None)
            if client is not None and getattr(client, "take_offline_notice", lambda: False)():
                from ..core.content import advice     # audit B15: say so, once, when the AI goes offline
                self._background_errors.append(advice("ai_offline_notice", getattr(self, "lang", "en")))
            if self._background_errors:
                error = self._background_errors.pop(0)
                self.toast = error
                # BUG FIX: it never closed on its own (stayed up, even on other pages)
                self._toast_token = getattr(self, "_toast_token", 0) + 1
                token = self._toast_token
                from config import get_settings
                self.after(round(get_settings().ui.error_toast_seconds * 1000), lambda: self._clear_toast(token))
            if self.role and (stamp != self._last_stamp or self._background_done):
                self._background_done = False
                first = self._last_stamp is None
                self._last_stamp = stamp
                if self.role == "patient" and not first and getattr(self, "patient_id", None):
                    # the patient asked Sarah to switch language (audit C5): the whole window follows,
                    # the same as pressing the language button (call voice, chat translation)
                    stored = self.store.load(self.patient_id).get("language", self.lang)
                    if stored != self.lang and hasattr(self, "set_language"):
                        self.set_language(stored)
                        return
                if not first and not self._user_is_typing_elsewhere():
                    self.render()
        finally:
            self.after(_poll_ms(), self._poll_changes)

    def end_session_when_idle(self, patient_id, session_id, duration_s=None):
        if patient_id in self.service.busy:
            self._pending_session_ends[(patient_id, session_id)] = duration_s
        else:
            self.service.end_session(patient_id, session_id, duration_s)

    def _user_is_typing_elsewhere(self):
        """Don't redraw under a pharmacist who is typing in a box (it would lose focus)."""
        focused = self.focus_get()
        return focused is not None and focused is not self.chat_entry and focused.winfo_class() in ("Entry", "Text")

    def run_in_background(self, work, friendly_error="Something went wrong. Please try again."):
        """Run work() in a thread; the poll loop redraws when it finishes.
        friendly_error: the toast text, or a function(error) -> text that can check what really happened."""
        def runner():
            try:
                work()
            except Exception as error:  # never crash the window
                message = friendly_error
                if callable(friendly_error):
                    try:
                        message = friendly_error(error)
                    except Exception:
                        message = "Something went wrong. Please try again."
                self._background_errors.append(message)
                print(f"[background] {type(error).__name__}: {error}")
            finally:
                self._background_done = True
        threading.Thread(target=runner, daemon=True).start()

