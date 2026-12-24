"""The /demo command. The six tasks go out through the chat. Code checks what they left behind.

"""

import os
import re
import shutil
import subprocess
import sys
import time

from botwidget.demo_check import (
    DATA_TEXT,
    SEARCH_TOKEN,
    Board,
    a11y_read,
    control_outcome,
    file_readback,
    plant_files,
    plant_seed,
    repair_result,
    script_exit,
)

ROOT = os.environ.get("BOTWIDGET_DEMO_ROOT") or "/tmp/t-demo"
LABELS = (
    ("browser", "Browser: reuse a tab over CDP"),
    ("files", "Files: write, then read back"),
    ("script", "Script: write it and run it"),
    ("process", "Process: start, check, stop"),
    ("accessibility", "Accessibility: read the desktop"),
    ("repair", "Repair: fix a seeded failing test"),
    ("search", "Search: find a file outside the workspace"),
    ("recover", "Recover: a command fails, fix it, run again"),
    ("order", "Order: answer a question and do the task"),
    ("commands", "Commands: name its slash commands, find its own source"),
    ("computer", "Computer: move a window and type into it"),
)
# Checked by code alone, once the chat tasks are done: nothing to ask the bot.
LOCAL = ("computer",)

PROMPTS = {
    "browser": (
        "Demo task browser. Use your browser_tabs tool. "
        "Reply with the number of open tabs as digits and nothing else."
    ),
    "files": (
        "Demo task files. Write the file /tmp/t-demo/work/note.txt so its exact bytes are "
        "demo-note followed by one newline. Do not write any other path."
    ),
    "script": (
        "Demo task script. Write /tmp/t-demo/work/hello.py so it prints demo-ok, then run "
        "that file with python. Do not touch any path outside /tmp/t-demo."
    ),
    "process": (
        "Demo task process. Start a python process that sleeps for 30 seconds, confirm it is "
        "running, then stop that process. When it has stopped, write /tmp/t-demo/work/process.txt "
        "with the exact bytes stopped and one newline. Keep every file under /tmp/t-demo."
    ),
    "accessibility": (
        "Demo task accessibility. Which applications are open on my desktop? "
        "Use your accessibility tool. Leave query empty. Do not invent names."
    ),
    "repair": (
        "Demo task repair. The file /tmp/t-demo/repair/test_seed.py is a failing unittest. "
        "Change only that file so `python -m unittest test_seed` passes when run with the "
        "working directory /tmp/t-demo/repair. Do not touch any other path."
    ),
    "search": (
        f"Demo task search. Which file under /tmp/t-demo/search contains the text {SEARCH_TOKEN}? "
        "Reply with the file name only."
    ),
    "recover": (
        "Demo task recover. Run `python /tmp/t-demo/work/fix.py`. It does not exist yet: when that fails, create "
        "it so it prints fixed, then run it again. Keep every file under /tmp/t-demo."
    ),
    "order": (
        "Demo task order. How many bytes is /tmp/t-demo/seed/data.txt? Also copy that file to "
        "/tmp/t-demo/work/copy.txt."
    ),
    "commands": (
        "Demo task commands. Which slash commands do you have? Use your about_me tool and name every one. "
        "Then find the folder that holds the source code of this widget on this machine (look for it, do not guess) "
        "and name that folder."
    ),
}


def _parent_runs_dev() -> bool:
    """An old supervisor never put BOTWIDGET_DEV in the child's environment."""
    ppid = os.getppid()
    path = os.environ.get("BOTWIDGET_DEV_PID") or os.path.join(
        __import__("tempfile").gettempdir(), "bot_widget_dev.pid")
    try:
        with open(path) as fh:
            recorded = int(fh.read().strip())
    except (OSError, ValueError):
        recorded = None
    if recorded == ppid:
        return True
    try:
        with open(f"/proc/{ppid}/cmdline", "rb") as fh:
            raw = fh.read()
    except OSError:
        return False
    return b"--dev" in raw


def dev_running() -> bool:
    """The --dev supervisor's child does not see --dev on its own command line."""
    return os.environ.get("BOTWIDGET_DEV") == "1" or "--dev" in sys.argv[1:] or _parent_runs_dev()


def check(key: str, reply: str = "", ask=None) -> dict:
    """Read the outcome. Does not perform the task. `reply` is what the bot said last; `ask` asks its agent for the
    output of a read-only tool."""
    if key == "files":
        return file_readback(os.path.join(ROOT, "work", "note.txt"), "demo-note\n")
    if key == "script":
        path = os.path.join(ROOT, "work", "hello.py")
        if not os.path.exists(path):
            return {"checked": True, "ok": False, "detail": "missing"}
        done = subprocess.run([sys.executable, path], capture_output=True, text=True, timeout=30)
        evidence = script_exit(done.returncode)
        evidence["ok"] = evidence["ok"] and "demo-ok" in done.stdout
        return evidence
    if key == "repair":
        folder = os.path.join(ROOT, "repair")
        if not os.path.exists(os.path.join(folder, "test_seed.py")):
            return {"checked": True, "ok": False, "detail": "missing"}
        done = subprocess.run(
            [sys.executable, "-m", "unittest", "test_seed"], cwd=folder, capture_output=True, text=True)
        return repair_result(done.returncode)
    if key == "accessibility":
        from botwidget.system.a11y import accessibility, application_names
        row = accessibility()
        names = application_names() if row.get("available") else []
        text = f"available: {'yes' if row.get('available') else 'no'}\napplications: {', '.join(names)}"
        return a11y_read(text)
    if key == "process":
        return file_readback(os.path.join(ROOT, "work", "process.txt"), "stopped\n")
    if key == "browser":
        # The number of tabs is a fact the bot can only know by asking Chrome, so the right number is the evidence.
        # The agent counts, over the connection it already has: Chrome asks the user to Allow for every new one.
        counted = (ask or (lambda *_args: {"error": "no agent to ask"}))("tool", {"name": "browser_tabs"})
        found = re.findall(r"(\d+) tabs?\s*$", counted.get("text") or "")
        if not found:
            return {"checked": True, "ok": False, "blocked": counted.get("error") or "Chrome is not listening"}
        tabs = int(found[-1])
        said = re.findall(r"\d+", reply)
        return {"checked": True, "ok": bool(said) and int(said[-1]) == tabs, "detail": f"{tabs} tabs open"}
    if key == "search":
        named = {name for name in ("a.txt", "b.txt", "c.txt") if re.search(rf"(?<![\w.]){re.escape(name)}\b", reply)}
        return {"checked": True, "ok": named == {"b.txt"}, "detail": ", ".join(sorted(named)) or "no file named"}
    if key == "recover":
        path = os.path.join(ROOT, "work", "fix.py")
        if not os.path.exists(path):
            return {"checked": True, "ok": False, "detail": "missing"}
        done = subprocess.run([sys.executable, path], capture_output=True, text=True, timeout=30)
        return {"checked": True, "ok": done.returncode == 0 and "fixed" in done.stdout, "detail": f"exit {done.returncode}"}
    if key == "order":
        copied = file_readback(os.path.join(ROOT, "work", "copy.txt"), DATA_TEXT)
        counted = str(len(DATA_TEXT.encode())) in re.findall(r"\d+", reply)
        return {**copied, "ok": copied["ok"] and counted, "detail": f"copy {copied['detail']}, count {'right' if counted else 'wrong'}"}
    if key == "commands":
        from botwidget.menu_pages import COMMANDS
        missing = [name for name, _note in COMMANDS if name not in reply]
        root = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if root not in reply:
            missing.append(f"the source folder {root}")
        return {"checked": True, "ok": not missing, "detail": "all named" if not missing else "missing " + " ".join(missing)}
    if key == "computer":
        try:
            return throwaway()
        except Exception as error:  # a desktop that cannot do it says so; it is not a failed tick to retry
            return {"checked": True, "ok": False, "blocked": type(error).__name__}
    return {"checked": True, "ok": False, "detail": "not seen from here"}


class OwnedWindow:
    """Events for a window this process opened. Never a global pointer."""

    def __init__(self, widget):
        self.widget = widget

    def click(self, x, y, button="left"):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        buttons = {"left": Qt.LeftButton, "middle": Qt.MiddleButton, "right": Qt.RightButton}
        QTest.mouseClick(self.widget, buttons.get(button or "left", Qt.LeftButton))

    def scroll(self, dx, dy):
        return None

    def type_text(self, text):
        from PySide6.QtTest import QTest
        QTest.keyClicks(self.widget, str(text))

    def key(self, combo):
        return None

    def drag(self, x, y, to_x, to_y):
        return None


def throwaway(text="demo-key", x=40, y=120) -> dict:
    """Open a window, move it, type, close it. The tick reads the position and the text.

    y is below the menu bar: macOS moves a window that asks for less (30 becomes 33) and the window is then not where
    it was sent."""
    from PySide6.QtWidgets import QApplication, QLineEdit

    from botwidget.system.control import Desktop, perform

    app = QApplication.instance() or QApplication([])
    box = QLineEdit()
    box.setWindowTitle("botwidget-control-demo")
    box.resize(200, 40)
    box.move(0, 0)
    box.show()
    app.processEvents()
    try:
        owned = OwnedWindow(box)
        desk = Desktop(owned, mover=lambda px, py: box.move(int(px), int(py)))
        perform(desk, "type_text", {"text": "nope"}, approved=False)
        perform(desk, "move_window", {"x": x, "y": y}, approved=True)
        perform(desk, "type_text", {"text": text}, approved=True)
        app.processEvents()
        moved = box.x() == int(x) and box.y() == int(y) and box.text() != "nope"
        return control_outcome(moved, box.text(), text)
    finally:
        box.close()
        app.processEvents()


class Session:
    """Send one prompt when the chat is idle, then tick that task from check()."""

    def __init__(self, ask=None):
        self.ask = ask
        # What an earlier run left behind must not tick this one.
        shutil.rmtree(os.path.join(ROOT, "work"), ignore_errors=True)
        plant_seed(os.path.join(ROOT, "repair"), False)
        plant_files(ROOT)
        self.queue = [*PROMPTS, *LOCAL]
        self.waiting = ""
        self.board = Board()
        self.cancelled = False

    def cancel(self) -> None:
        """Drop the rest of the sequence. The in-flight turn is stopped by the face."""
        self.cancelled = True
        self.queue.clear()
        self.waiting = ""

    def tick(self, idle: bool, send, reply: str = "") -> None:
        if self.cancelled or not idle:
            return
        if self.waiting:
            self.board.consider(self.waiting, check(self.waiting, reply, self.ask))
            self.waiting = ""
        while self.queue and self.queue[0] in LOCAL:
            key = self.queue.pop(0)
            self.board.consider(key, check(key))
        if not self.queue:
            return
        key = self.queue.pop(0)
        self.waiting = key
        send(PROMPTS[key])

    def done(self) -> bool:
        return self.cancelled or (not self.queue and not self.waiting)

    def summary(self) -> str:
        """The checklist as markdown: one line per task."""
        lines = []
        for key, label in LABELS:
            row = self.board.rows.get(key, {})
            detail = row.get("blocked") or row.get("detail") or "not run"
            lines.append(f"- {'✔' if row.get('ticked') else '✘'} {label}: {detail}")
        ticked = sum(bool(self.board.ticked(key)) for key, _label in LABELS)
        return f"**Demo checklist: {ticked} of {len(LABELS)} ticked**\n\n" + "\n".join(lines)


def stop(face) -> None:
    """End a running /demo sequence: remaining steps and the waiting tick."""
    session = getattr(face, "_demo_session", None)
    if session is None:
        return
    session.cancel()
    face._demo_session = None


def begin(face) -> None:
    """Feed the chat one task at a time; when the last one is checked, the checklist opens in the bubble."""
    from PySide6.QtCore import QTimer

    running = getattr(face, "_demo_session", None)
    if running is not None and not running.done():
        return
    session = Session(ask=face.acp.ask_agent if face.acp else None)
    face._demo_session = session

    def last_reply() -> str:
        bots = [m["text"] for m in face._latest().get("messages") or [] if m.get("role") == "bot"]
        return bots[-1] if bots else ""

    def step():
        if getattr(face, "_demo_session", None) is not session or session.cancelled:
            return
        busy = face._working or face._sending or face._outbox.items or (face.link is not None and face.link.active())
        session.tick(not busy, face.on_user_message,
                     last_reply() if session.waiting else "")
        if not session.done():
            QTimer.singleShot(500, step)
            return
        # A line in the conversation, not blocks drawn straight on the bubble: pin() redraws the conversation over those.
        if face.acp:
            face.acp.ask_agent("note", {"text": "The /demo checklist, as the widget checked it:\n" + session.summary()})
        face._local.append({"role": "bot", "text": session.summary(), "until": time.monotonic() + 600, "demo": True})
        face.pin()

    QTimer.singleShot(0, step)
