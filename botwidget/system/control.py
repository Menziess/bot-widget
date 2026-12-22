"""Mouse, keyboard and moving this widget. Each action is approved before it runs.

Linux uses xdotool on X11 and ydotool on Wayland when that program is on PATH.
A missing program is named in CONSENT and nothing is installed from here.
macOS uses osascript once the user has allowed it (macos_desktop.py). Windows is named and not implemented.
A window this process owns can still be moved and typed into without any of that.
"""

import os
import shutil
import subprocess
import sys
import time

from harness.agent.procs import CANCEL

# The in-widget dialog is not built. install_after_agree is the only install entry.
CONSENT = {
    "built": False,
    "title": "Computer control",
    "packages": ("xdotool", "ydotool"),
    "choices": ("Agree", "Not now"),
    "install": "install_after_agree",
}

LOCKED = "the screen is locked, so no app can be seen or used. Tell the user to unlock it, then try again"
QUIET_S = 2.0  # this long without input and the mouse and keyboard are the bot's to use
YIELD_WAIT_S = 15.0

_BUTTONS = {"left": "1", "middle": "2", "right": "3"}


# Apps that hold secrets. The owner replaces this list with "computer_refuse_apps" in widget.json (a list of names,
# empty to refuse none). The bot cannot change it: it is not one of the settings change_setting may write.
REFUSED_APPS = ("Keychain Access", "Passwords", "1Password", "Bitwarden", "LastPass", "Dashlane", "KeePassXC",
                "System Settings", "System Preferences")


def refused_apps() -> list:
    from botwidget.config import widget_config
    configured = widget_config().get("computer_refuse_apps")
    return [str(name) for name in configured] if isinstance(configured, list) else list(REFUSED_APPS)


def allowed_apps() -> list:
    """The apps the owner confines the bot to ("computer_allow_apps" in widget.json); empty means no confinement."""
    from botwidget.config import widget_config
    configured = widget_config().get("computer_allow_apps")
    return [str(name) for name in configured] if isinstance(configured, list) else []


def check_app(app: str) -> None:
    """The one place every computer action passes before it touches an app."""
    name = app.strip().lower()
    if name in {entry.strip().lower() for entry in refused_apps()}:
        raise ControlUnavailable(f"{app} is on the owner's refusal list (computer_refuse_apps in widget.json); "
                                 "the user does that one by hand")
    allowed = allowed_apps()
    if allowed and name not in {entry.strip().lower() for entry in allowed}:
        raise ControlUnavailable(f"{app} is not on the owner's allow list (computer_allow_apps in widget.json); "
                                 "the user does that one by hand")


class ControlUnavailable(Exception):
    """This desktop cannot do the action. The text is what the bot is told."""


class Fake:
    """Records calls. Tests use this in place of the desktop."""

    def __init__(self):
        self.calls = []
        self.front = ""

    def click(self, x, y, button="left"):
        self.calls.append(("click", int(x), int(y), button or "left"))

    def scroll(self, dx, dy):
        self.calls.append(("scroll", int(dx), int(dy)))

    def type_text(self, text):
        self.calls.append(("type_text", str(text)))

    def key(self, combo):
        self.calls.append(("key", str(combo)))

    def drag(self, x, y, to_x, to_y):
        self.calls.append(("drag", int(x), int(y), int(to_x), int(to_y)))

    def move_window(self, app, x, y, width=0, height=0):
        self.calls.append(("move_window", app, int(x), int(y), int(width), int(height)))

    def window_state(self, app, state):
        self.calls.append(("window_state", app, state))

    def press(self, app, name, role="", value=None):
        self.calls.append(("press", app, name, role, value))

    def open_app(self, app, path=""):
        self.calls.append(("open_app", app, path))

    def menu(self, app, path):
        self.calls.append(("menu", app, path))

    def frontmost(self):
        return self.front

    def front_state(self):
        return self.front, "Title"


class Stub:
    """Windows until that backend exists."""

    def __init__(self, title):
        self.title = title

    def _refuse(self, *_args, **_kwargs):
        raise ControlUnavailable(f"{self.title} computer control is not implemented")

    click = scroll = type_text = key = drag = _refuse


class Linux:
    """One external program, argv only, no shell. Absent means do nothing."""

    def __init__(self, session, which=None, run=None):
        self.session = session or "unknown"
        self.which = which or shutil.which
        self.run = run or _run

    def click(self, x, y, button="left"):
        code = _BUTTONS.get(button or "left")
        if code is None:
            raise ControlUnavailable(f"unknown button {button}")
        tool = self._tool()
        if self.session == "x11":
            self._spawn([tool, "mousemove", str(int(x)), str(int(y)), "click", code])
            return
        self._spawn([tool, "mousemove", "--absolute", "-x", str(int(x)), "-y", str(int(y))])
        self._spawn([tool, "click", code])

    def scroll(self, dx, dy):
        # shortcut: xdotool scroll buttons; ydotool uses the same click codes when present.
        button = "4" if int(dy) > 0 else "5" if int(dy) < 0 else "6" if int(dx) > 0 else "7" if int(dx) < 0 else ""
        if not button:
            return
        steps = abs(int(dy) or int(dx))
        tool = self._tool()
        argv = [tool, "click", "--repeat", str(steps), button] if self.session == "x11" else [tool, "click", button]
        self._spawn(argv)

    def type_text(self, text):
        tool = self._tool(typing=True)
        if os.path.basename(tool) == "wtype":
            self._spawn([tool, str(text)])
            return
        self._spawn([tool, "type", "--", str(text)])

    def key(self, combo):
        tool = self._tool(typing=True)
        if os.path.basename(tool) == "wtype":
            self._spawn([tool, "-k", str(combo)])
            return
        self._spawn([tool, "key", str(combo)])

    def drag(self, x, y, to_x, to_y):
        tool = self._tool()
        if self.session == "x11":
            self._spawn([tool, "mousemove", str(int(x)), str(int(y)), "mousedown", "1",
                         "mousemove", str(int(to_x)), str(int(to_y)), "mouseup", "1"])
            return
        self._spawn([tool, "mousemove", "--absolute", "-x", str(int(x)), "-y", str(int(y))])
        self._spawn([tool, "mousedown", "1"])
        self._spawn([tool, "mousemove", "--absolute", "-x", str(int(to_x)), "-y", str(int(to_y))])
        self._spawn([tool, "mouseup", "1"])

    def _front(self, what):
        if self.session != "x11" or not self.which("xdotool"):
            return ""
        done = self.run([self.which("xdotool"), "getwindowfocus", what])
        return (getattr(done, "stdout", "") or "").strip() if getattr(done, "returncode", 1) == 0 else ""

    def frontmost(self):
        """The class of the window in front (X11 only), so the refusal list reaches a click or a key on Linux too."""
        return self._front("getwindowclassname") or self._front("getwindowname")

    def front_state(self):
        return self.frontmost(), self._front("getwindowname")

    def open_app(self, app, path=""):
        """Start a program by name, or hand a file or address to the desktop's opener."""
        program = self.which(str(app).strip().lower().replace(" ", "-")) if str(app).strip() else None
        if program:
            argv = [program] + ([str(path)] if path else [])
        elif path and self.which("xdg-open"):
            argv = [self.which("xdg-open"), str(path)]
        else:
            raise ControlUnavailable(f"no program called {app} on this desktop")
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)

    def _tool(self, typing=False):
        if self.session == "x11":
            path = self.which("xdotool")
            if path:
                return path
            raise ControlUnavailable("X11 needs xdotool. " + _consent_line())
        if self.session == "wayland":
            path = self.which("ydotool") or (self.which("wtype") if typing else None)
            if path:
                return path
            raise ControlUnavailable("Wayland needs ydotool. " + _consent_line())
        raise ControlUnavailable("no desktop session to control. " + _consent_line())

    def _spawn(self, argv):
        done = self.run(argv)
        if getattr(done, "returncode", 0) != 0:
            raise ControlUnavailable(getattr(done, "stderr", "") or "input tool failed")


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


def session_type(environ=None) -> str:
    """x11, wayland, or unknown. The session variable wins over the display name."""
    environ = os.environ if environ is None else environ
    kind = (environ.get("XDG_SESSION_TYPE") or "").lower()
    if kind in ("x11", "wayland"):
        return kind
    if environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def make_backend(platform=None, session=None, which=None, run=None):
    """The backend for this operating system. Stubs refuse instead of guessing."""
    platform = platform or sys.platform
    if platform == "win32":
        return Stub("Windows")
    if platform == "darwin":
        from botwidget.system.macos_desktop import Macos
        return Macos(run)
    return Linux(session if session is not None else session_type(), which, run)


def edge_point(edge, screen, size) -> tuple:
    """Top-left of a window sitting on one edge of the screen."""
    width, height = screen
    win_w, win_h = size
    edge = (edge or "").lower()
    if edge not in ("left", "right", "top", "bottom"):
        raise ControlUnavailable(f"unknown edge {edge}")
    x = 0 if edge == "left" else (width - win_w if edge == "right" else (width - win_w) // 2)
    y = 0 if edge == "top" else (height - win_h if edge == "bottom" else (height - win_h) // 2)
    return int(x), int(y)


class Desktop:
    """One backend plus the widget window, when one is bound."""

    def __init__(self, backend, mover=None, screen=(1920, 1080), size=(64, 64)):
        self.backend = backend
        self.mover = mover
        self.screen = screen
        self.size = size
        self.acted = float("-inf")  # when the bot last did something itself

    def yield_to_user(self) -> None:
        """Wait until the user leaves the mouse and keyboard alone. The system counts the bot's own input too, so only
        input from after the bot's last action is the user's."""
        idle = getattr(self.backend, "idle_seconds", None)
        if idle is None:
            return
        cancel = CANCEL.get()
        deadline = time.monotonic() + YIELD_WAIT_S
        while True:
            quiet = idle()
            if quiet >= QUIET_S or quiet >= time.monotonic() - self.acted - 0.5:
                return
            if cancel is not None and cancel.is_set():
                raise ControlUnavailable("the user stopped the turn")
            if time.monotonic() >= deadline:
                raise ControlUnavailable("the user is using the mouse or keyboard, so nothing was done. computer_press "
                                         "and computer_menu work without them; otherwise ask the user to let go")
            time.sleep(0.25)

    def check(self, arguments, pointer=False) -> str:
        """Refuse an app on the refusal list: the one named, or for the pointer and keyboard the one in front.
        Raises ControlUnavailable. The agent calls it before it asks the user, so nobody accepts what will be refused.
        Returns the app the action will land on, so the question can name it."""
        if arguments.get("app"):
            check_app(str(arguments["app"]))
            return str(arguments["app"])
        front = getattr(self.backend, "frontmost", None)
        if pointer and front is not None:
            app = str(front() or "")
            check_app(app)
            return app
        return ""

    def dispatch(self, action, arguments) -> str:
        arguments = arguments or {}
        locked = getattr(self.backend, "locked", None)
        if action != "move_window" and locked is not None and locked():
            raise ControlUnavailable(LOCKED)
        pointer = action in ("click", "scroll", "type_text", "key", "drag")
        if pointer:
            self.yield_to_user()
        self.check(arguments, pointer=pointer)
        app = str(arguments.get("app") or "")
        if pointer and app and hasattr(self.backend, "frontmost"):
            front = str(self.backend.frontmost() or "")
            if front:
                check_app(front)
            if front and app.lower() not in front.lower():
                raise ControlUnavailable(f"{front} is in front, not {app}, so nothing was done: the input would have "
                                         f"gone to {front}. Use computer_press, or raise {app} with computer_window first")
        if action in ("click", "drag") and app:
            self._inside(app, int(arguments.get("x") or 0), int(arguments.get("y") or 0))
        try:
            return self._do(action, arguments)
        finally:
            self.acted = time.monotonic()

    def _inside(self, app: str, x: int, y: int) -> None:
        """A click for an app lands in one of its windows: a guessed position would hit whatever else is there."""
        windows = getattr(self.backend, "windows", None)
        if windows is None:
            return
        rects = [(w["x"], w["y"], w["width"], w["height"]) for entry in windows()
                 if app.lower() in entry["app"].lower() for w in entry["windows"]]
        if not any(left <= x < left + width and top <= y < top + height for left, top, width, height in rects):
            where = "; ".join(f"x {left} to {left + width}, y {top} to {top + height}"
                              for left, top, width, height in rects) or "no window on this screen"
            raise ControlUnavailable(f"({x}, {y}) is outside {app}, so nothing was clicked. It has {where}")

    def _do(self, action, arguments) -> str:
        if action == "move_window":
            edge = str(arguments.get("edge") or "")
            if edge:
                x, y = edge_point(edge, self.screen, self.size)
            else:
                x, y = int(arguments.get("x") or 0), int(arguments.get("y") or 0)
            if self.mover is None:
                raise ControlUnavailable("no widget window is bound")
            self.mover(x, y)
            return "ok"
        if action == "move_app_window":
            move = getattr(self.backend, "move_window", None)
            if move is None:
                raise ControlUnavailable("moving the window of another app is not available on this desktop")
            move(str(arguments.get("app") or ""), int(arguments.get("x") or 0), int(arguments.get("y") or 0),
                 int(arguments.get("width") or 0), int(arguments.get("height") or 0))
            return "ok"
        if action == "window_state":
            change = getattr(self.backend, "window_state", None)
            if change is None:
                raise ControlUnavailable("minimizing or maximizing the window of another app is not available "
                                         "on this desktop")
            change(str(arguments.get("app") or ""), str(arguments.get("state") or ""))
            return "ok"
        if action in ("open_app", "menu"):
            run = getattr(self.backend, action, None)
            if run is None:
                raise ControlUnavailable("opening an app or picking a menu item is not available on this desktop")
            run(str(arguments.get("app") or ""), str(arguments.get("path") or ""))
            return "ok"
        if action == "press":
            press = getattr(self.backend, "press", None)
            if press is None:
                raise ControlUnavailable("pressing a control by name is not available on this desktop")
            value = arguments.get("value")
            names = arguments.get("names") or ""
            done: list = []
            for name in [names] if isinstance(names, str) else names:
                try:
                    press(str(arguments.get("app") or ""), str(name), str(arguments.get("role") or ""),
                          None if value is None else str(value))
                except ControlUnavailable as error:
                    if not done:
                        raise
                    raise ControlUnavailable(f"{error}. Already pressed: {', '.join(done)}") from error
                done.append(str(name))
            return "ok"
        if action == "click":
            self.backend.click(int(arguments.get("x") or 0), int(arguments.get("y") or 0),
                               str(arguments.get("button") or "left"))
        elif action == "scroll":
            self.backend.scroll(int(arguments.get("dx") or 0), int(arguments.get("dy") or 0))
        elif action == "type_text":
            self.backend.type_text(str(arguments.get("text") or ""))
        elif action == "key":
            self.backend.key(str(arguments.get("combo") or ""))
        elif action == "drag":
            self.backend.drag(int(arguments.get("x") or 0), int(arguments.get("y") or 0),
                              int(arguments.get("to_x") or 0), int(arguments.get("to_y") or 0))
        else:
            raise ControlUnavailable(f"unknown action {action}")
        return "ok"


def perform(desktop, action, arguments, approved) -> str:
    """Run one action after approval. A denial does not touch the backend."""
    if not approved:
        return "declined"
    return desktop.dispatch(action, arguments)


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=10)


def _consent_line() -> str:
    return f"Agree in the widget to install {', '.join(CONSENT['packages'])}. Nothing is installed yet."


desktop = Desktop(make_backend())


def bind_backend(backend) -> None:
    desktop.backend = backend


def bind_mover(mover, screen=None, size=None) -> None:
    """The widget window that move_me moves. The last face to open wins."""
    desktop.mover = mover
    if screen is not None:
        desktop.screen = screen
    if size is not None:
        desktop.size = size


def throwaway(text="demo-key", x=40, y=120) -> dict:
    """Open a window, move it, type, close it. The tick reads the position and the text.

    y is below the menu bar: macOS moves a window that asks for less (30 becomes 33) and the window is then not where
    it was sent."""
    from PySide6.QtWidgets import QApplication, QLineEdit

    from botwidget.demo_check import control_outcome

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
