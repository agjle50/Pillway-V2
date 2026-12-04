"""Medications tab: the patient's medication list.

Called by: ui/patient/dashboard.py.
"""


from ..theme import (
    BORDER,
    BORDER_SOFT,
    INK,
    RADIUS,
    RED,
    TEXT_DARK,
    TEXT_MUTED,
    WHITE,
)


class MedicationsMixin:
    def draw_medications(self, x1, x2, y):
        """The pharmacy's list (entered by the pharmacist) plus prescriptions the patient added."""
        meds = (self.record or {}).get("medications", [])
        if not self.prescriptions and not meds:
            cx = (x1 + x2) / 2
            bottom = self.h - self.S(30)
            cy = (y + bottom) / 2
            self.text(cx, cy - self.S(38), "Let's add your first prescription!", 20,
                      TEXT_DARK, anchor="center")
            self._add_prescription_button(cx, cy, min(self.S(440), x2 - x1))
            return
        self.list_header(x1, x2, y, self.t("meds.on_file"))
        y += self.S(52)
        rows = [(f"{m['name']} {m.get('dose', '')}".strip(), f"{m.get('frequency', '')}  ·  {m.get('indication', '')}")
                for m in meds] + [(name, "Prescription added today") for name in self.prescriptions]
        row_h = self.S(76)
        # one white rounded card for the whole list, rows split by soft lines
        self.rrect(x1, y, x2, y + row_h * len(rows), self.S(RADIUS), fill=WHITE, outline=BORDER)
        for number, (title, sub) in enumerate(rows):
            self.text(x1 + self.S(22), y + self.S(28), title, 19, INK)
            self.text(x1 + self.S(22), y + self.S(53), sub, 13, TEXT_MUTED)
            y += row_h
            if number < len(rows) - 1:
                self.c.create_line(x1 + self.S(22), y, x2 - self.S(22), y, fill=BORDER_SOFT)
        self._add_prescription_button((x1 + x2) / 2, y + self.S(28), min(self.S(360), x2 - x1))

    def _add_prescription_button(self, cx, top, width):
        bh = self.S(62)
        self.rrect(cx - width / 2, top, cx + width / 2, top + bh, self.S(14), fill=RED, outline="", tags="addrx")
        self.draw_icon("plus", cx - self.S(52), top + bh / 2, self.S(20), WHITE, "addrx")
        self.text(cx - self.S(34), top + bh / 2, self.t("meds.add"), 18, WHITE, "bold", tag="addrx")
        self.clickable("addrx", self.add_prescription)
