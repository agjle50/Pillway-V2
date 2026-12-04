"""Consent screen shown once before the first chat (PHIPA and AI consent), one point at a time.

Called by: ui/patient/chat.py (and the Call screen) when consent hasn't been given yet.
"Agree" is stored with a timestamp in the patient record; "Not now" keeps the chat closed.
"""

from ..theme import BORDER, INK, RED, TEXT_DARK, TEXT_MUTED, WHITE


class ConsentMixin:
    CONSENT_POINTS = ("consent.1", "consent.privacy", "consent.2", "consent.3", "consent.4")

    def draw_consent(self, x1, y1, x2, y2):
        """One short point at a time (less to read at once), with dots showing how many are left."""
        step = min(getattr(self, "consent_step", 0), len(self.CONSENT_POINTS) - 1)
        last = step == len(self.CONSENT_POINTS) - 1
        width = min(self.S(560), x2 - x1 - self.S(60))
        cx = (x1 + x2) / 2
        top = y1 + max(self.S(30), (y2 - y1 - self.S(380)) / 2)
        bottom = top + self.S(380)
        self.rrect(cx - width / 2, top, cx + width / 2, bottom, self.S(22), fill=WHITE, outline=BORDER,
                   width=self.S(1.4))
        self.text(cx, top + self.S(46), self.t("consent.title"), 24, INK, "bold", anchor="center")
        self.c.create_text(cx, top + self.S(150), text=self.t(self.CONSENT_POINTS[step]), fill=TEXT_DARK,
                           justify="center", font=self.font(19), width=width - self.S(100))
        # progress dots
        gap = self.S(18)
        dots_x = cx - gap * (len(self.CONSENT_POINTS) - 1) / 2
        for index in range(len(self.CONSENT_POINTS)):
            r = self.S(5 if index == step else 4)
            fill = RED if index == step else BORDER
            dx = dots_x + index * gap
            self.c.create_oval(dx - r, top + self.S(232) - r, dx + r, top + self.S(232) + r, fill=fill, outline="")
        if getattr(self, "consent_declined", False):
            self.c.create_text(cx, top + self.S(262), text=self.t("consent.declined"), fill=TEXT_MUTED,
                               font=self.font(13), width=width - self.S(80))
        button_w, button_h = self.S(190), self.S(54)
        by = bottom - button_h - self.S(28)
        right_label = self.t("consent.agree") if last else "Next"
        right_action = (lambda: self.give_consent(True)) if last else (lambda: self._consent_step(1))
        self.rrect(cx + self.S(10), by, cx + self.S(10) + button_w, by + button_h, button_h / 2, fill=RED,
                   outline="", tags="consent_yes")
        self.text(cx + self.S(10) + button_w / 2, by + button_h / 2, right_label, 17, WHITE, "bold",
                  anchor="center", tag="consent_yes")
        self.clickable("consent_yes", right_action)
        left_label = self.t("consent.not_now") if step == 0 or last else "Back"
        left_action = (lambda: self.give_consent(False)) if step == 0 or last else (lambda: self._consent_step(-1))
        self.rrect(cx - self.S(10) - button_w, by, cx - self.S(10), by + button_h, button_h / 2, fill=WHITE,
                   outline=BORDER, width=self.S(1.4), tags="consent_no")
        self.text(cx - self.S(10) - button_w / 2, by + button_h / 2, left_label, 17, INK, "bold",
                  anchor="center", tag="consent_no")
        self.clickable("consent_no", left_action)

    def _consent_step(self, delta):
        self.consent_step = max(0, min(len(self.CONSENT_POINTS) - 1, getattr(self, "consent_step", 0) + delta))
        self.render()

    def give_consent(self, accepted):
        self.consent_declined = not accepted
        self.consent_step = 0
        if accepted:
            self.service.accept_consent(self.patient_id, True)
            if self.chat_open:
                self.service.start_check_in(self.patient_id, "chat")   # Sarah speaks first
            self.chat_focus_requested = True
        self.render()
