"""The Pillway app icon (window corner, taskbar and Pillway.exe): a white "P" on a brand-red
rounded square, drawn with Pillow so it needs no image file.

Called by: pillway/app.py (window icon) and app/tools/build_windows_app.py (the .exe icon).
"""

from pathlib import Path

FONT = Path(__file__).resolve().parents[2] / "assets" / "fonts" / "PillwaySans-Bold.ttf"


def icon_image(size=256, red="#e3432a"):
    """A square RGBA Pillow image, or None without Pillow."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    big = size * 4                                     # drawn large, then shrunk: smooth edges
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, big - 1, big - 1), radius=big * 0.24, fill=red)
    try:
        font = ImageFont.truetype(str(FONT), int(big * 0.68))
    except OSError:
        font = ImageFont.load_default()
    box = draw.textbbox((0, 0), "P", font=font)
    x = (big - (box[2] - box[0])) / 2 - box[0]
    y = (big - (box[3] - box[1])) / 2 - box[1]
    draw.text((x, y), "P", font=font, fill="white")
    return image.resize((size, size), Image.LANCZOS)


def set_window_icon(window, red="#e3432a"):
    """Put the icon on a Tk window (keeps a reference so Tk doesn't lose it)."""
    image = icon_image(64, red)
    if image is None:
        return
    try:
        from PIL import ImageTk
        window._pillway_icon = ImageTk.PhotoImage(image)
        window.iconphoto(True, window._pillway_icon)
    except Exception:          # an icon is never worth breaking the window over
        pass
