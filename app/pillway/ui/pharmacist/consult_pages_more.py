"""More consultation record pages (resources, summary, take-home summary, chat log, empty pages).

Called by: ui/pharmacist/workspace_router.py.
"""



from ..theme import (RED_TEXT, 
    BORDER,
    INK,
    TEXT_DARK,
    TEXT_MUTED,
    WHITE,
)
from ...core import consult_summary


class ConsultPagesMoreMixin:
    def _draw_doctor_empty_page(self, x, y, width, message):
        self._doctor_card(x, y, width, self.S(185), self.doctor_section)
        cx = x + width / 2
        self.text(cx, y + self.S(98), message, 12, TEXT_MUTED, anchor="center")

    def _draw_doctor_resources_page(self, x, y, width, record):
        """The programs and resources in this patient's own care plan."""
        lines = consult_summary.resources(record)
        sections = []
        for section, line in lines:
            if not sections or sections[-1][0] != section:
                sections.append((section, []))
            sections[-1][1].append(line)
        if not sections:
            self._doctor_list_card(x, y, width, "Resources", [], consult_summary.nothing_yet("resources"))
            return
        for title, items in sections:
            y = self._doctor_list_card(x, y, width, title, items, "") + self.S(14)

    def _doctor_list_card(self, x, y, width, title, items, empty, min_h=0):
        """A card that grows to fit its list; returns its bottom edge."""
        pad = self.S(18)
        text = "\n".join(f"•  {item}" for item in items) if items else empty
        item = self.c.create_text(x + pad, y + self.S(48), text=text, anchor="nw", width=width - pad * 2,
                                  fill=TEXT_DARK if items else TEXT_MUTED, font=self.font(10))
        box = self.c.bbox(item) or (0, 0, 0, y + self.S(60))
        bottom = max(y + min_h, box[3] + self.S(20))
        self._doctor_card(x, y, width, bottom - y, title)
        self.c.tag_raise(item)
        return bottom

    def _draw_doctor_summary_page(self, x, y, width, patient):
        record = patient["record"]
        conditions = self._patient_value(patient["profile"].get("conditions"), "")
        reason = [f"Check-in for {conditions}" if conditions else "Check-in with Sarah"]
        bottom = self._doctor_list_card(x, y, width, "Reason for visit", reason, "")
        section_y = bottom + self.S(14)
        gap = self.S(14)
        card_w = (width - gap) / 2
        findings = consult_summary.key_findings(record)
        concerns = consult_summary.patient_concerns(record)
        left = self._doctor_list_card(x, section_y, card_w, "Key findings", findings,
                                      consult_summary.nothing_yet("findings"), self.S(150))
        right = self._doctor_list_card(x + card_w + gap, section_y, card_w, "Patient concerns", concerns,
                                       consult_summary.nothing_yet("concerns"), self.S(150))
        return max(left, right)

    def _draw_doctor_take_home_page(self, x, y, width, record):
        lines = consult_summary.take_home_lines(record)
        pad = self.S(24)
        first = self.text(x + pad, y + self.S(26), "pillway", 18, RED_TEXT, "bold")
        self.text(x + pad, y + self.S(62), "Your care plan", 20, INK, "bold")
        status = (record.get("care_plan") or {}).get("status")
        note = ("Approved by your pharmacist." if status == "approved"
                else "Draft: your pharmacist still has to approve it.")
        self.text(x + pad, y + self.S(86), note if lines else consult_summary.nothing_yet("take_home"),
                  10, TEXT_MUTED)
        row_y = y + self.S(114)
        last_section = None
        for section, line in lines:
            label = section if section != last_section else ""
            last_section = section
            if label and last_section is not None and row_y > y + self.S(114):
                row_y += self.S(6)
            if label:
                self.text(x + pad, row_y, label, 11, RED_TEXT, "bold", anchor="nw")
            body = self.c.create_text(x + self.S(220), row_y, text=line, fill=TEXT_DARK, anchor="nw",
                                      width=width - self.S(244), font=self.font(10))
            box = self.c.bbox(body) or (0, 0, 0, row_y + self.S(16))
            row_y = box[3] + self.S(8)
        bottom = row_y + self.S(14)
        card = self.rrect(x, y, x + width, max(bottom, y + self.S(120)), self.S(12), fill=WHITE, outline=BORDER,
                          width=self.S(1))
        self.c.tag_lower(card, first)       # the card goes behind this page's words

