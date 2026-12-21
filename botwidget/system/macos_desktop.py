"""Other apps' windows, the pointer and the keyboard on macOS, the way a user does it.

macOS lets a program do this once the user has allowed it under System Settings > Privacy & Security >
Accessibility (events and windows) and Automation (System Events). Scripts run in osascript, as JavaScript for
Automation: no package to install. A script is a constant and its arguments travel as JSON in argv, so a text from
the model is never part of the code.
"""

import ctypes
import ctypes.util
import json
import subprocess
import time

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

CONTROLS = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  const out = [];
  let texts = 0;
  walk(Application("System Events").processes.byName(a.app).windows[a.index], child => {
    const role = attribute(child, "role");
    if (role === "AXStaticText" && texts < 15) {
      const text = String(attribute(child, "value") || "").slice(0, 80);
      if (text && !/^[\\uE000-\\uF8FF]+$/.test(text)) {  // an icon font's glyph is no line of text
        texts++;
        const [x, y] = attribute(child, "position") || [0, 0], [width, height] = attribute(child, "size") || [0, 0];
        out.push({role, name: "", value: text, x, y, width, height});
      }
      return true;
    }
    if (!roles.includes(role)) return true;
    const secret = attribute(child, "subrole") === "AXSecureTextField";
    const value = secret ? "" : String(attribute(child, "value") || "").slice(0, 80);
    const [x, y] = attribute(child, "position") || [0, 0], [width, height] = attribute(child, "size") || [0, 0];
    out.push({role, name: label(child), value, x, y, width, height});
    return out.length - texts < a.limit;
  });
  return JSON.stringify(out);
}"""

PRESS = """function run(argv) {
  const a = JSON.parse(argv[0]); allowed();
  const same = (left, right) => left.trim().toLowerCase() === right.trim().toLowerCase();
  let found = null;
  walk(Application("System Events").processes.byName(a.app).windows[a.index], child => {
    const role = attribute(child, "role");
    if (!roles.includes(role) || (a.role && role !== a.role) || !same(label(child), a.name)) return true;
    found = child;
    return false;
  });
  if (!found) throw new Error("NOT_FOUND");
  if (a.value !== null) {
    if (attribute(found, "subrole") === "AXSecureTextField") throw new Error("SECURE_FIELD");
    found.value = a.value;
    return;
  }
  try { found.actions.byName("AXPress").perform(); } catch (e) {
    const [x, y] = found.position(), [width, height] = found.size(), [down, up, button] = events.left;
    mouse($.kCGEventMouseMoved, x + width / 2, y + height / 2, button); delay(0.02);
    mouse(down, x + width / 2, y + height / 2, button); mouse(up, x + width / 2, y + height / 2, button);
  }
}"""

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
KEY_CODES = {"enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 51, "esc": 53,
             "escape": 53, "left": 123, "right": 124, "down": 125, "up": 126}
NOT_ALLOWED = ("NOT_TRUSTED", "-25211", "-1719", "assistive")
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
    *mods, key = [part.strip().lower() for part in str(combo).split("+") if part.strip()] or [""]
    unknown = [mod for mod in mods if mod not in MODIFIERS]
    if unknown or not key or (key not in KEY_CODES and len(key) != 1):
        raise _unavailable(f"cannot press {combo}")
    return {"key": key, "code": KEY_CODES.get(key), "mods": [MODIFIERS[mod] for mod in mods]}


_woken = set()


def wake(app: str) -> None:
    """Electron and Chromium build their accessibility tree only when asked, and the ask is this flag on the app. Another
    kind of app answers with an error, which is fine. The tree appears a moment later, so the first look waits for it."""
    pids = subprocess.run(["osascript", "-e", 'on run argv\ntell application "System Events" to return unix id of process (item 1 of argv)\nend run', app],
                          capture_output=True, text=True).stdout.split()
    if not pids or pids[0] in _woken:
        return
    _woken.add(pids[0])
    services = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))
    core = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    core.CFStringCreateWithCString.restype = ctypes.c_void_p
    core.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    services.AXUIElementCreateApplication.restype = ctypes.c_void_p
    services.AXUIElementCreateApplication.argtypes = [ctypes.c_int]
    services.AXUIElementSetAttributeValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    flag = core.CFStringCreateWithCString(None, b"AXManualAccessibility", 0x08000100)
    if services.AXUIElementSetAttributeValue(services.AXUIElementCreateApplication(int(pids[0])), flag,
                                             ctypes.c_void_p.in_dll(core, "kCFBooleanTrue")) == 0:
        time.sleep(2)


class Macos:
    """The same actions as the Linux backend, plus the windows of other apps."""

    def __init__(self, run=None):
        self.run = run or _run

    def _script(self, script: str, arguments: dict) -> str:
        done = self.run(["osascript", "-l", "JavaScript", "-e", PRELUDE + AX + script, json.dumps(arguments)])
        if getattr(done, "returncode", 0) != 0:
            raise _unavailable(explain(getattr(done, "stderr", "") or ""))
        return (getattr(done, "stdout", "") or "").strip()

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
        lines of text (a calculator's display, a status line) as AXStaticText. A password field shows no value. Asking costs one request per control, so the walk stops at limit controls."""
        wake(str(app))
        return json.loads(self._script(CONTROLS, {"app": str(app), "index": int(index), "limit": int(limit)}) or "[]")

    def press(self, app, name, role="", value=None, index=0):
        """Press the control with that name (and role, when given), or set its value for a text field. Falls back to a
        click in the middle of the control when it has no press action."""
        if not str(name).strip():
            raise _unavailable("press needs the name of the control")
        self._script(PRESS, {"app": str(app), "name": str(name), "role": str(role or ""), "index": int(index),
                             "value": None if value is None else str(value)})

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
