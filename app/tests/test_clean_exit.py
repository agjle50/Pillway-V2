"""Exit crash: "Fatal Python error: _enter_buffered_busy ... at interpreter shutdown, possibly due to
daemon threads". Background threads (voice, speech, AI) write debug lines; if one was mid-line when
the program ended, Python aborted. Reproduced 4 times in 8 runs before the fix."""
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]

PROGRAM = textwrap.dedent("""
    import sys, threading, time
    sys.path.insert(0, sys.argv[1])
    from pillway import debug_log
    debug_log.force(True)
    def chatter():
        while True:
            debug_log.log("voice", "voice ready", seconds=0.42, tries=1)
    for _ in range(4):
        threading.Thread(target=chatter, daemon=True).start()
    time.sleep(0.3)
""")


class CleanExitTests(unittest.TestCase):
    def test_busy_background_logging_never_crashes_the_exit(self):
        for attempt in range(6):
            result = subprocess.run([sys.executable, "-c", PROGRAM, str(APP)], capture_output=True, text=True,
                                    timeout=60, errors="replace")
            with self.subTest(attempt=attempt):
                self.assertNotIn("Fatal Python error", result.stderr)
                self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
