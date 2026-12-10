"""Safe JSON file reading and writing (atomic save + lock), shared by every store.

Called by: storage/patient_store.py, storage/app_state.py.
Why: data must never disappear. We write to a temporary file and then swap it in,
so a crash mid-save can never leave a half-written file.

BUG FIX (Windows, Dec 2026): Windows refuses to swap in the new copy while another thread has the
file open for reading, and refuses to open it for reading during the swap ("Access is denied").
The app does both at once right after "send" (save in the background, redraw on screen), so
messages were lost. Reads and swaps now wait and retry for [storage] file_busy_retry_seconds.
"""

import json
import os
import time
from pathlib import Path

from .file_lock import FileLock


RETRY_SECONDS = 2.0      # used only if settings can't be read; see [storage] in settings.toml


def retry_seconds():
    try:
        from config import get_settings
        return max(0.0, float(get_settings().storage.file_busy_retry_seconds))
    except Exception:
        return RETRY_SECONDS


def when_free(action):
    """Do action(); while Windows says the file is busy ("Access is denied"), wait a moment and retry."""
    deadline = time.monotonic() + retry_seconds()
    pause = 0.01
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(pause)
            pause = min(pause * 2, 0.1)


def read_json(path, default=None):
    path = Path(path)
    try:
        return json.loads(when_free(lambda: path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as error:
        backup = path.with_suffix(path.suffix + ".broken")
        path.replace(backup)
        # BUG FIX (audit B10): the patient silently started from scratch. The last good copy is put
        # back first (losing at most a minute), and it is said loudly in the log.
        last = path.with_suffix(path.suffix + ".last")
        try:
            data = json.loads(last.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError(f"{path.name} was damaged; it was moved to {backup.name}.") from error
        write_json(path, data, keep_copy=False)
        _warn(f"{path.name} was damaged (moved to {backup.name}); its last good copy was put back.")
        return data


def _warn(text):
    print(f"[storage] {text}")
    try:
        from .. import debug_log
        debug_log.log("storage", text)
    except Exception:
        pass


def _copy_every():
    try:
        from config import get_settings
        return float(get_settings().storage.last_good_copy_every_seconds)
    except Exception:
        return 60.0


def keep_last_good_copy(path):
    """Copy a good file to name.json.last, at most every [storage] last_good_copy_every_seconds."""
    every = _copy_every()
    last = path.with_suffix(path.suffix + ".last")
    if every <= 0 or not path.exists():
        return
    temporary = last.with_name(last.name + f".{os.getpid()}.tmp")
    try:
        if last.exists() and time.time() - last.stat().st_mtime < every:
            return
        content = path.read_bytes()
        json.loads(content.decode("utf-8"))                   # only a file that is still good
        temporary.write_bytes(content)
        os.replace(temporary, last)
    except (OSError, ValueError):
        pass                                                  # a copy must never stop a save
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def write_json(path, data, keep_copy=True):
    """Atomic write: temp file then replace. Caller should hold the lock."""
    path = Path(path)
    if keep_copy and path.suffix == ".json":
        keep_last_good_copy(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        when_free(lambda: os.replace(temporary, path))
    finally:
        if temporary.exists():
            temporary.unlink()


def update_json(path, change, default):
    """Lock, re-read the latest version from disk, apply change(data), save. Returns the new data."""
    with FileLock(path):
        data = read_json(path, default)
        result = change(data)
        if result is not None:
            data = result
        write_json(path, data)
        return data


def modified_time(path):
    try:
        return Path(path).stat().st_mtime_ns
    except FileNotFoundError:
        return 0
