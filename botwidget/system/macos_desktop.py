"""Other apps' windows, the pointer and the keyboard on macOS, the way a user does it.

macOS lets a program do this once the user has allowed it under System Settings > Privacy & Security >
Accessibility (events and windows) and Automation (System Events). Scripts run in osascript, as JavaScript for
Automation: no package to install. A script is a constant and its arguments travel as JSON in argv, so a text from
the model is never part of the code.
"""

import ctypes
import ctypes.util
import json
import os
import subprocess
import time

from botwidget.system import macos_ax

PRELUDE = """
ObjC.import("ApplicationServices");
function allowed() {
  if (!$.AXIsProcessTrusted()) {
    $.AXIsProcessTrustedWithOptions($({AXTrustedCheckOptionPrompt: true}));
    throw new Error("NOT_TRUSTED");
  }
}
function mouse(type, x, y, button) {
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, type, $.CGPointMake(x, y), button));
}
const events = {
  left: [$.kCGEventLeftMouseDown, $.kCGEventLeftMouseUp, $.kCGMouseButtonLeft, $.kCGEventLeftMouseDragged],
  right: [$.kCGEventRightMouseDown, $.kCGEventRightMouseUp, $.kCGMouseButtonRight, $.kCGEventRightMouseDragged],
  middle: [$.kCGEventOtherMouseDown, $.kCGEventOtherMouseUp, $.kCGMouseButtonCenter, $.kCGEventOtherMouseDragged],
};
"""

CLICK = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  const [down, up, button] = events[a.button];
  mouse($.kCGEventMouseMoved, a.x, a.y, button); delay(0.02);
  mouse(down, a.x, a.y, button); mouse(up, a.x, a.y, button);
}"""

SCROLL = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateScrollWheelEvent2(null, $.kCGScrollEventUnitLine, 2, a.dy, a.dx, 0));
}"""

DRAG = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  const [down, up, button, dragged] = events.left, steps = 20;
  mouse($.kCGEventMouseMoved, a.x, a.y, button); delay(0.05);
  mouse(down, a.x, a.y, button); delay(0.05);
  for (let i = 1; i <= steps; i++) {
    mouse(dragged, a.x + (a.to_x - a.x) * i / steps, a.y + (a.to_y - a.y) * i / steps, button); delay(0.01);
  }
  mouse(up, a.to_x, a.to_y, button);
}"""

TYPE = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  Application("System Events").keystroke(a.text);
}"""

KEY = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  const events = Application("System Events");
  if (a.code === null) events.keystroke(a.key, {using: a.mods}); else events.keyCode(a.code, {using: a.mods});
}"""

MOVE = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  const window = Application("System Events").processes.byName(a.app).windows[a.index];
  window.position = [a.x, a.y];
  if (a.width) window.size = [a.width, a.height];
}"""

STATE = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  const windows = Application("System Events").processes.byName(a.app).windows;
  if (a.state === "restore") {
    for (const window of windows()) window.attributes.byName("AXMinimized").value = false;
    return;
  }
  const window = windows[a.index];
  if (a.state === "raise") {
    window.attributes.byName("AXMinimized").value = false;
    Application("System Events").processes.byName(a.app).frontmost = true;
    try { window.actions.byName("AXRaise").perform(); } catch (e) {}
    return;
  }
  if (a.state === "minimize") {
    window.attributes.byName("AXMinimized").value = true;
  } else {
    window.attributes.byName("AXMinimized").value = false;
    ObjC.import("AppKit");
    const screens = $.NSScreen.screens, primary = screens.objectAtIndex(0).frame.size.height;
    const [wx, wy] = window.position(), [ww, wh] = window.size(), cx = wx + ww / 2, cy = wy + wh / 2;
    let screen = screens.objectAtIndex(0);
    for (let i = 0; i < screens.count; i++) {
      const f = screens.objectAtIndex(i).frame, top = primary - f.origin.y - f.size.height;
      if (cx >= f.origin.x && cx < f.origin.x + f.size.width && cy >= top && cy < top + f.size.height) {
        screen = screens.objectAtIndex(i);
      }
    }
    const room = screen.visibleFrame;
    window.position = [room.origin.x, primary - room.origin.y - room.size.height];
    window.size = [room.size.width, room.size.height];
  }
}"""

WINDOWS = """function run(argv) {
  const se = Application("System Events"), out = [];
  for (const process of se.processes.whose({backgroundOnly: false})()) {
    let windows = [];
    try {
      windows = process.windows().map(w => ({title: w.name() || "", x: w.position()[0], y: w.position()[1],
                                             width: w.size()[0], height: w.size()[1]}));
    } catch (e) {}
    out.push({app: process.name(), frontmost: process.frontmost(), windows});
  }
  return JSON.stringify(out);
}"""

AX = """
const roles = ["AXButton", "AXTextField", "AXTextArea", "AXCheckBox", "AXRadioButton", "AXPopUpButton",
               "AXMenuButton", "AXComboBox", "AXSlider", "AXLink"];
function attribute(element, name) { try { return element[name](); } catch (e) { return ""; } }
function ax(element, name) {
  try { const value = element.attributes.byName(name).value(); return value === null ? "" : String(value); } catch (e) { return ""; }
}
function label(element) {
  return ax(element, "AXTitle") || ax(element, "AXDescription") || ax(element, "AXIdentifier") || attribute(element, "name") || "";
}
function walk(root, visit) {
  let seen = 0;
  const stop = Date.now() + 20000;
  const stack = [[root, 0]];
  while (stack.length && seen < 800 && Date.now() < stop) {
    const [element, depth] = stack.pop();
    if (depth > 30) continue;
    const children = attribute(element, "uiElements") || [];
    for (let i = children.length - 1; i >= 0; i--) stack.push([children[i], depth + 1]);
    for (const child of children) {
      seen++;
      if (visit(child) === false) return;
    }
  }
}
"""

MENU = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  const process = Application("System Events").processes.byName(a.app);
  const same = (left, right) => left.trim().toLowerCase().replace("...", "\u2026") ===
                                right.trim().toLowerCase().replace("...", "\u2026");
  process.frontmost = true;
  let entry = null;
  for (const [i, name] of a.path.entries()) {
    const list = i === 0 ? process.menuBars[0].menuBarItems : entry.menus[0].menuItems;
    entry = list().find(item => same(String(item.name() || ""), name));
    if (!entry) throw new Error("MENU_MISSING");
  }
  entry.click();
}"""

FRONT = """function run(argv) {
  allowed();
  const front = Application("System Events").processes.whose({frontmost: true})();
  if (!front.length) return "";
  let title = "";
  try { title = front[0].windows[0].name() || ""; } catch (e) {}
  return front[0].name() + "\\t" + title;
}"""

MODIFIERS = {"ctrl": "control down", "control": "control down", "cmd": "command down", "command": "command down",
             "super": "command down", "alt": "option down", "option": "option down", "shift": "shift down"}
KEY_CHARS = {"plus": "+", "minus": "-", "equal": "=", "equals": "=", "comma": ",", "period": ".", "slash": "/",
             "asterisk": "*"}
KEY_CODES = {"enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 51, "esc": 53,
             "escape": 53, "left": 123, "right": 124, "down": 125, "up": 126}
NOT_ALLOWED = ("NOT_TRUSTED", "-25211", "assistive")
NOT_AUTHORISED = ("-1743", "Not authorized")


def _unavailable(text: str):
    """control builds its backend when it loads, so this module cannot import it first."""
    from botwidget.system.control import ControlUnavailable
    return ControlUnavailable(text)


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=60)


def explain(stderr: str) -> str:
    """What the user has to do, when macOS refused; otherwise what osascript said."""
    if any(word in stderr for word in NOT_ALLOWED):
        return ("macOS has not allowed this to control the computer. A prompt was shown: allow the app that runs the "
                "widget (Terminal, or Python) under System Settings > Privacy & Security > Accessibility, then ask again.")
    if any(word in stderr for word in NOT_AUTHORISED):
        return ("macOS asks whether this may control System Events: answer Allow, or set it under System Settings > "
                "Privacy & Security > Automation, then ask again.")
    if "NOT_FOUND" in stderr:
        return "no control with that role and name in that window; list the controls of the app first"
    if "MENU_MISSING" in stderr:
        return "no such menu item; write the path as File > Save As... with the names the menu shows"
    if "SECURE_FIELD" in stderr:
        return "that is a password field; the user types it, never the bot"
    if "Can't get process" in stderr or "Invalid index" in stderr:
        return "no running app with that name and window"
    return stderr.strip().splitlines()[-1] if stderr.strip() else "osascript failed"


def parse_combo(combo: str) -> dict:
    """`cmd+shift+a` as a key and its modifiers: a key code for a named key, else the character itself."""
    text = str(combo).strip()
    if text == "+" or text.endswith("++"):
        text = text[:-1] + "plus"
    *mods, key = [part.strip().lower() for part in text.split("+") if part.strip()] or [""]
    key = KEY_CHARS.get(key, key)
    unknown = [mod for mod in mods if mod not in MODIFIERS]
    if unknown or not key or (key not in KEY_CODES and len(key) != 1):
        raise _unavailable(f"cannot press {combo}")
    return {"key": key, "code": KEY_CODES.get(key), "mods": [MODIFIERS[mod] for mod in mods]}


_pids: dict = {}  # asking System Events for a pid takes longer than reading the whole window


def process_id(app: str) -> int:
    """The pid of a running app by the name System Events knows it by. Electron and Chromium build their accessibility
    tree only when asked, and the ask is a flag on the app (another kind of app answers with an error, which is fine).
    The tree appears a moment later, so the first look waits for it."""
    app = str(app)
    if app in _pids:
        try:
            os.kill(_pids[app], 0)
            return _pids[app]
        except OSError:
            del _pids[app]  # it quit since, and may be back under another pid
    pids = subprocess.run(["osascript", "-e", 'on run argv\ntell application "System Events" to return unix id of process (item 1 of argv)\nend run', app],
                          capture_output=True, text=True, timeout=30).stdout.split()
    if not pids:
        raise _unavailable(explain("Can't get process"))
    _pids[app] = pid = int(pids[0])
    if macos_ax.wake(pid):
        time.sleep(2)
    return pid


class Macos:
    """The same actions as the Linux backend, plus the windows of other apps."""

    def __init__(self, run=None):
        self.run = run or _run

    def _script(self, script: str, arguments: dict) -> str:
        done = self.run(["osascript", "-l", "JavaScript", "-e", PRELUDE + AX + script, json.dumps(arguments)])
        if getattr(done, "returncode", 0) != 0:
            raise _unavailable(explain(getattr(done, "stderr", "") or ""))
        return (getattr(done, "stdout", "") or "").strip()

    def locked(self) -> bool:
        return macos_ax.locked()

    def idle_seconds(self) -> float:
        """Since the last mouse or keyboard input of anyone, the bot included."""
        services = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))
        since = services.CGEventSourceSecondsSinceLastEventType
        since.restype, since.argtypes = ctypes.c_double, [ctypes.c_int32, ctypes.c_uint32]
        return since(0, 0xFFFFFFFF)  # the combined session state, any input

    def click(self, x, y, button="left"):
        if button not in ("left", "right", "middle"):
            raise _unavailable(f"unknown button {button}")
        self._script(CLICK, {"x": int(x), "y": int(y), "button": button})

    def scroll(self, dx, dy):
        self._script(SCROLL, {"dx": int(dx), "dy": int(dy)})

    def type_text(self, text):
        self._script(TYPE, {"text": str(text)})

    def key(self, combo):
        self._script(KEY, parse_combo(combo))

    def drag(self, x, y, to_x, to_y):
        self._script(DRAG, {"x": int(x), "y": int(y), "to_x": int(to_x), "to_y": int(to_y)})

    def move_window(self, app, x, y, width=0, height=0, index=0):
        """The window of another app, to a place and, when asked, a size."""
        self._script(MOVE, {"app": str(app), "x": int(x), "y": int(y), "width": int(width), "height": int(height),
                            "index": int(index)})

    def window_state(self, app, state, index=0):
        """Minimize a window, bring every minimized window of the app back, stretch it over the visible screen (the Dock and menu bar stay), or raise it and make the app the one in front."""
        if state not in ("minimize", "restore", "maximize", "raise"):
            raise _unavailable(f"unknown window state {state}")
        self._script(STATE, {"app": str(app), "state": state, "index": int(index)})

    def windows(self) -> list:
        """Every app with a window: name, whether it is in front, and each window's title, place and size."""
        return json.loads(self._script(WINDOWS, {}) or "[]")

    def controls(self, app, index=0, limit=60) -> list:
        """The buttons, fields, boxes, menus and links of one window: role, name, value, place and size, and up to 15
        lines of text (a calculator's display, a status line) as AXStaticText. A password field shows no value."""
        if self.locked():
            from botwidget.system.control import LOCKED
            raise _unavailable(LOCKED)
        try:
            return macos_ax.controls(process_id(app), int(index), int(limit))
        except IndexError:
            raise _unavailable(f"{app} has no window on this screen; computer_open brings it here") from None

    def press(self, app, name, role="", value=None, index=0):
        """Press the control with that name (and role, when given), or set its value for a text field. Falls back to a
        click in the middle of the control when it has no press action."""
        if not str(name).strip():
            raise _unavailable("press needs the name of the control")
        try:
            found = macos_ax.find(process_id(app), str(name), str(role or ""), int(index))
        except IndexError:
            raise _unavailable(f"{app} has no window on this screen; computer_open brings it here") from None
        if found is None:
            have = ", ".join(dict.fromkeys(row["name"] for row in self.controls(app, index)
                                           if row["name"] and row["role"] in macos_ax.ROLES))
            raise _unavailable(f"{explain('NOT_FOUND')}. It has now: {have or 'none'}")
        if value is not None:
            if macos_ax.is_secret(found):
                raise _unavailable(explain("SECURE_FIELD"))
            if not macos_ax.set_value(found, str(value)):
                raise _unavailable(f"{name} does not take a value")
        elif not macos_ax.press(found):
            self.click(*macos_ax.centre(found))

    def open_app(self, app, path=""):
        """Start an app, or open a file in it, the way `open -a` does."""
        if not str(app).strip():
            raise _unavailable("open needs the name of an app")
        done = self.run(["open", "-a", str(app)] + ([str(path)] if path else []))
        if getattr(done, "returncode", 0) != 0:
            raise _unavailable((getattr(done, "stderr", "") or "").strip() or f"cannot open {app}")

    def menu(self, app, path):
        """Pick a menu item of an app by its path, such as File > Save As..."""
        names = [part.strip() for part in str(path).split(">") if part.strip()]
        if len(names) < 2:
            raise _unavailable("a menu path has a menu and an item, such as File > Save")
        self._script(MENU, {"app": str(app), "path": names})

    def frontmost(self) -> str:
        """The name of the app that is in front."""
        return self.front_state()[0]

    def front_state(self) -> tuple:
        """The app in front and the title of its first window: the cheap way to see what an action did."""
        app, _, title = self._script(FRONT, {}).partition("\t")
        return app, title
