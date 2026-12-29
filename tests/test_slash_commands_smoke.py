"""Every slash command the bubble lists, submitted the way the field submits it.

Enter in the field is the entry: with the list open it picks the row, otherwise it sends the line.
Neither path calls a command handler on its own. The model is a pure function, so nothing listens
on a port. /demo's checkers, the feedback browser and the vault keychain are faked; quit, restart,
money and send are not slash commands, so this test does not run them.
"""

import io
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Words after the command. Anything absent is submitted with no arguments.
SAMPLE_ARGS = {"/review": "HEAD"}
# What the bubble must show. A command that is not here must show the model's reply, or a page.
MARKERS = {
    "/settings": "Sound on a new answer",
    "/bots": "Bots",
    "/connections": "Apps",
    "/memory": "Memory",
    "/vault": "Vault",
    "/approvals": "approvals",
    "/feedback": "browser",
    "/demo": "Demo checklist",
    "/pause": "Paused",
}
REPLY = "Smoke reply."


class FakeModel:
    """The same reply every time. No socket."""

    def __init__(self):
        self.calls = []

    def answer(self, text: str) -> str:
        self.calls.append(text)
        return REPLY


class FakeLink:
    """A link with the same active() a real turn uses before the face has drawn activity."""

    def __init__(self, model):
        self.model = model
        self.jobs_finished = 0
        self.stopped = False
        self.on_change = None
        self._hold = False  # a turn already running, with an empty activity line
        self._sending = False
        self.peak = 0
        self.overlaps = []
        self.messages = [{"role": "bot", "text": "Ready."}]
        self._lock = threading.Lock()

    def available_commands(self):
        return (("/review", "Look at a diff"),)

    def active(self):
        with self._lock:
            return self._hold or self._sending

    def hold_turn(self):
        with self._lock:
            self._hold = True
            self.peak = max(self.peak, 1)

    def release_turn(self):
        with self._lock:
            self._hold = False
        if self.on_change:
            self.on_change()

    def send(self, text):
        with self._lock:
            if self._hold or self._sending:
                self.overlaps.append(text)
            self._sending = True
            self.peak = max(self.peak, int(self._hold) + 1)
        try:
            answer = self.model.answer(text)
            with self._lock:
                self.messages.append({"role": "user", "text": text})
                self.messages.append({"role": "bot", "text": answer})
        finally:
            with self._lock:
                self._sending = False
        return True, ""

    def chat(self):
        with self._lock:
            return {"messages": [dict(item) for item in self.messages], "activity": ""}

    def attention(self):
        return {}

    def ask_agent(self, _method, _params=None):
        return {"text": REPLY}

    def note(self):
        return ""

    def trouble(self):
        return ""

    def resume(self):
        self.stopped = False

    def close(self):
        return None

    def cancel(self):
        return None

    def interrupt(self):
        return None


class _Faces:
    """Enough of the menu host for a page to draw. No login item, no update probe, no real bots."""

    faces = {}
    code_update = False

    def menu_state(self):
        return {
            "version": "0", "channel": "local", "switch_label": "", "hotkey": "",
            "update": "", "staged_update": "", "sound": False, "quiet_hours": False,
            "always_on_top": False, "can_pick_desktops": False, "can_glass": False,
            "glass_clear": 0, "all_desktops": False, "login": False, "check_updates": False,
            "save_battery": False, "can_install_updates": False, "auto_update": False,
            "bots": [{"id": "t", "name": "Test", "on": True, "source": "harness", "acp": True, "muted": False}],
            "openbot": True, "automation_ready": True, "gbot": False, "grok": "Ready",
            "hermes": False, "wanted": [], "sources_off": [], "connections": [],
            "approvals_text": "{}", "armed": "", "reset_done": "",
        }

    def close_bubbles_except(self, _agent_id):
        return None

    def hold_arc(self):
        return None

    def release_bots_arc(self):
        return None

    def raise_bubbles(self):
        return None


class SlashCommandSmoke(unittest.TestCase):
    """Should run every registered command from the field, idle and while a turn is still on the link."""

    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError as error:
            raise unittest.SkipTest(f"no Qt: {error}") from error
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from botwidget import vault
        self._dev = os.environ.get("BOTWIDGET_DEV")
        os.environ["BOTWIDGET_DEV"] = "1"
        vault._activate_fake()
        self.addCleanup(self._restore)

    def _restore(self):
        from botwidget import vault
        vault._restore_real()
        if self._dev is None:
            os.environ.pop("BOTWIDGET_DEV", None)
        else:
            os.environ["BOTWIDGET_DEV"] = self._dev

    def _window(self):
        from botwidget.qt_ui.face import FaceWindow
        model = FakeModel()
        window = FaceWindow("t", "Test", spot=(300, 400), faces=_Faces(), link=FakeLink(model))
        window._poll_timer.stop()
        window._anim_timer.stop()
        window._model = model
        return window

    def _close(self, window):
        if window is None:
            return
        if getattr(window, "_screenshot_active", False):
            window._leave_screenshot_mode()
        window._poll_timer.stop()
        window._anim_timer.stop()
        window.close_face()

    def _submit(self, window, command):
        """Enter in the chat field. The field decides pick-versus-send; this does not call the handler."""
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        extra = SAMPLE_ARGS.get(command, "")
        line = f"{command} {extra}".strip() if extra else command
        window.show()
        window._sync_bubble(window._latest(), force=True, show_field=True)
        self.app.processEvents()
        entry = window.bubble._entry
        entry.setFocus()
        entry.setText(line)
        self.app.processEvents()
        QTest.keyClick(entry, Qt.Key_Return)
        self.app.processEvents()

    def _shown(self, window):
        parts = [window.bubble.full_text]
        parts += [item.get("text") or "" for item in window._local]
        return "\n".join(parts)

    def _result(self, window, command):
        if command == "/screenshot":
            return "screenshot" if getattr(window, "_screenshot_active", False) else ""
        shown = self._shown(window)
        marker = MARKERS.get(command)
        if marker:
            return marker if marker.lower() in shown.lower() else ""
        if window._menu_page and window.bubble.full_text.strip():
            return window.bubble.full_text
        if REPLY in shown:
            return REPLY
        return ""

    def _spin(self, seconds, stop):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.processEvents()
            if stop():
                return
            time.sleep(0.005)

    def _run(self, command, running):
        from PySide6.QtCore import QTimer
        errors = []
        old_sys, old_thread = sys.excepthook, threading.excepthook

        def _sys(etype, value, _tb):
            errors.append(value)

        def _thread(args):
            errors.append(args.exc_value)

        sys.excepthook = _sys
        threading.excepthook = _thread
        stderr = io.StringIO()
        window = None
        real_shot = QTimer.singleShot

        def soon(msec, *args, **kwargs):
            # /demo waits 500ms between tasks. Zero keeps the same callback, without the pause.
            return real_shot(0, *args, **kwargs)

        try:
            with redirect_stderr(stderr), mock.patch.object(QTimer, "singleShot", soon):
                window = self._window()
                link = window.acp
                if running:
                    link.hold_turn()
                self._submit(window, command)
                if running:
                    # The turn is still the one that was already running. A second send here is the bug.
                    self._spin(0.25, lambda: bool(link.overlaps))
                    self.assertFalse(link.overlaps, f"{command} started a second turn: {link.overlaps}")
                    self.assertLessEqual(link.peak, 1)
                    link.release_turn()
                self._spin(4, lambda: bool(self._result(window, command)))
                self.assertFalse(errors, errors)
                logged = stderr.getvalue()
                self.assertNotIn("Traceback", logged, logged[-500:])
                self.assertFalse(link.overlaps, f"{command} started a second turn: {link.overlaps}")
                self.assertLessEqual(link.peak, 1, command)
                self.assertTrue(self._result(window, command), f"{command} showed nothing")
        finally:
            sys.excepthook = old_sys
            threading.excepthook = old_thread
            self._close(window)

    def test_every_registered_command_runs_idle_and_during_a_turn(self):
        """Should discover the registry, refuse an empty one, and submit each command both ways."""
        from botwidget import demo_chat
        window = self._window()
        try:
            rows = window.command_rows()
        finally:
            self._close(window)
        self.assertGreater(len(rows), 0, "slash registry is empty")
        root = tempfile.mkdtemp(prefix="slash-demo-")
        self.addCleanup(__import__("shutil").rmtree, root, True)
        canned = {"checked": True, "ok": True, "detail": "ok"}
        with mock.patch("PySide6.QtGui.QDesktopServices.openUrl", return_value=True), \
                mock.patch.object(demo_chat, "check", return_value=canned), \
                mock.patch.object(demo_chat, "ROOT", root):
            for command, _note in rows:
                for running in (False, True):
                    with self.subTest(command=command, turn="running" if running else "idle"):
                        self._run(command, running)
