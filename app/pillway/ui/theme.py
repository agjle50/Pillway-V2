"""Colours, fonts and sizes for the whole UI (the one theme file).

Read by: every screen file. Brand colours come from [branding] in settings.toml,
so Pillway can re-skin the app without touching code.
Change a colour here only if it is NOT a brand colour (brand colours live in the config).
"""

from config import get_settings

_brand = get_settings().branding

# Brand colours (from the config file)
NAVY = _brand.navy
NAVY_DARK = _brand.navy_dark
RED = _brand.red
TEXT_DARK = _brand.text_dark
TEXT_MUTED = _brand.text_muted
BORDER = _brand.border

# Supporting colours, matched to www.pillway.com: white top bar and menu, light grey page
# (#f5f5f6), white rounded cards, dark ink headings, red-orange (#e3432a) pill buttons.
RED_DARK = "#c7361f"
RED_TEXT = "#c7361f"       # the accent red, deepened for small text on white (4.9:1 contrast)
TEXT_SUBTLE = "#6a6a7c"    # timestamps and hints (5.3:1 on white)
BORDER_SOFT = "#ececf0"    # dividers inside cards
NAV_SELECTED = "#f5f5f6"   # selected row in the pharmacist's patient sidebar
SURFACE = "#eceef2"        # window background: the soft grey gap around the page
SURFACE_HIGH = "#f5f5f6"   # quiet fills: assistant bubbles, message box
TONAL = "#f0f0f3"
ORANGE = "#e3432a"
HOVER = "#ececf0"          # grey shown under the pointer (buttons, menu rows)
SIDEBAR_BG = "#f1f2f5"     # soft grey menu so the screen is not one big white glare
SIDEBAR_HOVER = "#e7e9ee"
SIDEBAR_SELECTED = "#ffffff"   # the open page's row lifts to white, with a red marker
SIDEBAR_SELECTED_SOFT = "#fdf1ef"  # light red tint for a chosen option
SIDEBAR_TEXT = "#2c2d46"
SIDEBAR_ICON = "#6a6a7c"
SIDEBAR_SELECTED_TEXT = "#e3432a"
SIDEBAR_DIVIDER = "#e3e5ea"
SIDEBAR_EDGE = "#dfe1e6"
AMBER = "#9a5b00"
AMBER_SOFT = "#fff4e5"
GREEN = "#1e7a46"
GREEN_SOFT = "#e8f6ee"
LIVE_GREEN = "#22c55e"
RED_SOFT = "#fdecea"
TEXT_OFF = "#8a8b9c"
WHITE = "#ffffff"
SOFT_BLUE = "#eef0f8"
INK = "#060725"            # names and strong text
NAV_TEXT = "#2c2d46"
NAV_ICON = "#e6e6ee"
DIVIDER = "#ececf0"
SHADOW = "#e6e6ea"
TOGGLE_OFF = "#d5d6de"
CHAT_BG = "#f7f8fa"         # chat sits on the off-white page; bubbles are white cards
PAGE_BG = "#f7f8fa"         # the page sheet: off-white, so white cards stand out on it
BLACK_SIDEBAR = "#f1f2f5"
BLACK_SIDEBAR_SELECTED = "#ffffff"
BLACK_SIDEBAR_TEXT = "#2c2d46"
FOCUS = "#2563eb"
HEADER_BG = "#f7f8fa"       # top bar, same tone as the page sheet
RADIUS = int(getattr(get_settings().ui, "corner_radius", 14))                # corner radius for cards and inputs (base pixels); buttons are pills

# Fonts: the first one installed on this computer wins (Windows, Mac, then Linux).
# "Pillway Sans" is the bundled font (Montserrat, renamed; see pillway/assets/fonts). It is
# loaded into this app only (not installed on the computer) by load_bundled_fonts().
FONT_CHOICES = ("Pillway Sans", "Montserrat", "Century Gothic", "Segoe UI", "SF Pro Text",
                "SF Pro", "Helvetica Neue", "Arial", "DejaVu Sans")
FONT = FONT_CHOICES[0]

# The design canvas size. Everything is drawn at this size and scaled to the window.
BASE_W, BASE_H = 1500, 900
# Smallest text size in base pixels (nothing smaller is drawn: readability).
MIN_TEXT = int(getattr(get_settings().ui, "min_text_size", 12))   # [ui] min_text_size
# Smallest tap target in base pixels (accessibility: at least 44 px).
MIN_TAP = 44


def load_bundled_fonts():
    """Make the bundled font usable by this app (Windows: private to this process).

    Call before the Tk window is created. On Mac/Linux the font falls back to the system's.
    """
    import sys
    from pathlib import Path
    folder = Path(__file__).resolve().parent.parent / "assets" / "fonts"
    if sys.platform != "win32":
        return
    try:
        import ctypes
        for path in folder.glob("*.ttf"):
            ctypes.windll.gdi32.AddFontResourceExW(str(path), 0x10, 0)  # 0x10 = FR_PRIVATE
    except Exception:
        pass


def pick_font(root):
    """Choose the first installed font from FONT_CHOICES. Needs a Tk window to exist."""
    global FONT
    try:
        from tkinter import font as tkfont
        installed = {name.lower() for name in tkfont.families(root)}
    except Exception:
        return FONT
    for choice in FONT_CHOICES:
        if choice.lower() in installed:
            FONT = choice
            return FONT
    FONT = "TkDefaultFont"
    return FONT
