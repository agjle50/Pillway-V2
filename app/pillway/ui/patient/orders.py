"""Orders tab: recent orders with status pills.

Called by: ui/patient/dashboard.py.
"""


from ..theme import (
    BORDER,
    BORDER_SOFT,
    INK,
    RADIUS,
    WHITE,
    NAVY,
    SOFT_BLUE,
    TEXT_MUTED,
)
from ..sample_content import ORDERS


class OrdersMixin:
    def draw_orders(self, x1, x2, y):
        self.list_header(x1, x2, y, "Recent orders")
        y += self.S(52)
        row_h = self.S(98)
        # one white rounded card for all orders, rows split by soft lines
        self.rrect(x1, y, x2, y + row_h * len(ORDERS), self.S(RADIUS), fill=WHITE, outline=BORDER)
        colours = {"Processing": ("#fff4e5", "#b26a00"), "Shipped": (SOFT_BLUE, NAVY),
                   "Delivered": ("#e8f6ee", "#1e7a46")}
        for number, (title, sub, status) in enumerate(ORDERS):
            self.text(x1 + self.S(22), y + self.S(38), title, 24, INK, "normal")
            self.text(x1 + self.S(22), y + self.S(70), sub, 14, TEXT_MUTED)
            bg, fg = colours[status]
            pw = self.S(120)
            right = x2 - self.S(20)
            self.rrect(right - pw, y + self.S(33), right, y + self.S(65), self.S(16), fill=bg, outline="")
            self.text(right - pw / 2, y + self.S(49), status, 13, fg, "bold", anchor="center")
            y += row_h
            if number < len(ORDERS) - 1:
                self.c.create_line(x1 + self.S(22), y, x2 - self.S(22), y, fill=BORDER_SOFT)
