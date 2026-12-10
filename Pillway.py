"""Start Pillway:  python Pillway.py   (add --help to see options like --check-config or --role).

This file only checks your Python setup, reads the command-line options and opens the window.
"""

import sys
from pathlib import Path

# All the code lives in the app/ folder; the settings and content you edit live next to this file.
sys.path.insert(0, str(Path(__file__).resolve().parent / "app"))

MINIMUM_PYTHON = (3, 11)


def _log_to_file_without_console():
    """The double-click app has no console window: print() output goes to a log file instead
    (some libraries crash when there is nowhere to write)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    import os
    folder = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Pillway"
    folder.mkdir(parents=True, exist_ok=True)
    log = open(folder / "pillway_log.txt", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log


def main():
    _log_to_file_without_console()
    if sys.version_info < MINIMUM_PYTHON:
        print(f"Pillway needs Python {MINIMUM_PYTHON[0]}.{MINIMUM_PYTHON[1]} or newer. You have "
              f"{sys.version.split()[0]}. Install the latest Python from https://www.python.org/downloads/")
        return 1
    from pillway.cli import run
    role = run()
    if role is None:
        return 0
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("Python's window toolkit (tkinter) is missing.\n"
              "  Windows/Mac: reinstall Python from python.org and keep 'tcl/tk' ticked.\n"
              "  Mac with Homebrew: brew install python-tk\n"
              "  Linux: sudo apt install python3-tk")
        return 1
    from pillway.app import PillwayApp
    app = PillwayApp(start_role=role)
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
