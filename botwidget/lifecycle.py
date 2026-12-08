"""A line per start and stop of this process, so a silent exit can be explained afterwards."""

import atexit
import faulthandler
import os
import signal
import tempfile
import time

LOG = os.path.join(tempfile.gettempdir(), "bot_widget_lifecycle.log")
MAX_BYTES = 200_000
_role = "?"
_fh = None


def note(text: str):
    if _fh:
        _fh.write(f"{time.strftime('%F %T')} {_role} {os.getpid()}: {text}\n")
        _fh.flush()


def _open_append(path: str):
    """The log stays open for the life of the process: `note` and faulthandler keep writing to it, and faulthandler
    needs the same file descriptor until it is disabled. So there is no `with` block that closes it."""
    return open(path, "a")


def install(role: str):
    """A crash gets a traceback in the log (faulthandler) and SIGHUP is logged. SIGKILL cannot be caught: then
    the start line has no exit line."""
    global _role, _fh
    if os.path.exists(LOG) and os.path.getsize(LOG) > MAX_BYTES:
        os.replace(LOG, LOG + ".1")
    _role, _fh = role, _open_append(LOG)
    faulthandler.enable(_fh, all_threads=True)
    note(f"started, parent {os.getppid()}")
    atexit.register(note, "exit")
    if hasattr(signal, "SIGHUP"):
        def hangup(num, _frame):
            note("SIGHUP")
            signal.signal(num, signal.SIG_DFL)
            os.kill(os.getpid(), num)

        signal.signal(signal.SIGHUP, hangup)
