"""Build the double-click Windows app: a folder with Pillway.exe that runs WITHOUT Python or VS Code.

Run from the project folder:   python app/tools/build_windows_app.py
Result:   dist/Pillway/            (the app folder: double-click Pillway.exe)
          dist/Pillway-Windows.zip (the same folder zipped, to send to the team)
Folder only, no zip:            python app/tools/build_windows_app.py --no-zip

What goes in:
- the app's code and every library it uses (Python itself is inside too),
- next to Pillway.exe: settings.toml, data/ and ai_instructions/ (so they stay editable),
- a short "START HERE.txt".
What NEVER goes in: API_KEY.txt / .env (your keys). Without a key the app opens in demo mode;
a teammate can paste their own key on the "AI connection" page, or you can give a trusted
teammate your API_KEY.txt privately to drop into the folder.
Speech models (Whisper) are not inside either: they download once, the first time the
microphone is used on that computer (or use Cloudflare speech, which needs no download).
"""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
DIST = ROOT / "dist"
BUILD = ROOT / "build"
NAME = "Pillway"

# Copied next to Pillway.exe (editable after the build). Never the key files.
FILES_NEXT_TO_EXE = ["settings.toml", "data", "ai_instructions"]
NEVER_SHIPPED = {"API_KEY.txt", ".env", "pillway_config.local.toml"}

# Libraries that carry their own files (models, DLLs) PyInstaller can't find by itself.
COLLECT_ALL = ["faster_whisper", "ctranslate2", "vosk", "sounddevice", "_sounddevice_data", "edge_tts",
               "certifi", "tokenizers", "onnxruntime", "av"]

START_HERE = """PILLWAY - how to start
======================

1. Unzip this whole folder somewhere (for example your Desktop). Don't run it from inside the zip.
2. Double-click  Pillway.exe
   - Windows may say "Windows protected your PC" (the app isn't signed by a company):
     click "More info", then "Run anyway".
3. Sign in with the demo accounts shown on the first screen.

Sarah's AI
- Without a key, Sarah runs in demo mode (scripted replies).
- To use the real AI: open Settings > AI connection and paste a DeepSeek key,
  or put the API_KEY.txt file you were given into this folder (next to Pillway.exe).

Voice calls
- The first call downloads the speech model once (a few hundred MB, needs internet),
  unless Cloudflare speech is set up in API_KEY.txt.

Settings you can change: settings.toml (open it with Notepad). Restart the app after a change.
"""


def _check():
    try:
        import PyInstaller.__main__  # noqa: F401
    except ImportError:
        print("PyInstaller is missing:  python -m pip install pyinstaller")
        return False
    for name in NEVER_SHIPPED & set(FILES_NEXT_TO_EXE):
        print(f"refusing to ship {name}")
        return False
    return True


def _icon():
    """A Windows .ico of the app icon (pillway/ui/components/app_icon.py), or None."""
    sys.path.insert(0, str(APP))
    from pillway.ui.components.app_icon import icon_image
    image = icon_image(256)
    if image is None:
        return None
    BUILD.mkdir(exist_ok=True)
    out = BUILD / "pillway.ico"
    image.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return out


def build():
    if not _check():
        return 1
    import PyInstaller.__main__
    args = [str(ROOT / "Pillway.py"), "--name", NAME, "--noconfirm", "--windowed",
            "--distpath", str(DIST), "--workpath", str(BUILD), "--specpath", str(BUILD),
            "--paths", str(APP),
            "--add-data", f"{APP / 'pillway' / 'assets'}{';' if sys.platform == 'win32' else ':'}pillway/assets",
            "--collect-submodules", "pillway", "--collect-submodules", "config"]
    for package in COLLECT_ALL:
        try:
            __import__(package)
            args += ["--collect-all", package]
        except ImportError:
            print(f"(skipping {package}: not installed)")
    icon = _icon()
    if icon:
        args += ["--icon", str(icon)]
    PyInstaller.__main__.run(args)

    folder = DIST / NAME
    for name in FILES_NEXT_TO_EXE:
        source, target = ROOT / name, folder / name
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        elif source.exists():
            shutil.copy2(source, target)
    (folder / "START HERE.txt").write_text(START_HERE, encoding="utf-8")
    leaked = [p for p in folder.rglob("*") if p.name in NEVER_SHIPPED]
    for path in leaked:
        path.unlink()
    if "--no-zip" in sys.argv:          # just the folder (zip it yourself, e.g. with your API_KEY.txt in it)
        print(f"\nDone.\n  App folder: {folder}  (no zip: --no-zip)")
        return 0
    zip_path = shutil.make_archive(str(DIST / f"{NAME}-Windows"), "zip", DIST, NAME)
    size = Path(zip_path).stat().st_size / 1e6
    print(f"\nDone.\n  App folder: {folder}\n  To share:   {zip_path}  ({size:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(build())
