"""macOS: ps for processes, afplay for sound.

The face stays below normal windows, through the system's window level.
"""

import ctypes
import ctypes.util
import functools
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import time

from botwidget.system import posix

SOUND_FILE = "/System/Library/Sounds/Tink.aiff"
BUNDLE_ID = "com.bot-widget.app"
DEV_LAUNCHER_NAME = "Bot Widget (dev)"
SM_ENABLED = 1  # SMAppServiceStatusEnabled
DESKTOP_ICON_LEVEL_KEY = 18  # kCGDesktopIconWindowLevelKey
CAN_JOIN_ALL_SPACES = 1 << 0
STATIONARY = 1 << 4
MANAGED = 1 << 2
FULL_SCREEN_AUXILIARY = 1 << 8
MOVE_TO_ACTIVE_SPACE = 1 << 1
CAN_PICK_DESKTOPS = True
# Qt.Tool is an NSPanel: no Dock tile, no Cmd-Tab. hide_from_dock also sets accessory policy.
FACE_IS_TOOL = True
# Resting the pointer on a face puts the cursor in its field.
FOCUS_ON_HOVER = True
ACCESSORY = 1  # NSApplicationActivationPolicyAccessory
HOTKEY_LABEL = "⌃⌥Space"
KEY_SPACE, CONTROL_KEY, OPTION_KEY = 49, 1 << 12, 1 << 11
EVENT_CLASS_KEYBOARD, EVENT_HOTKEY_PRESSED = 0x6B657962, 5  # 'keyb'
HOTKEY_SIGNATURE = 0x42574447  # 'BWDG'
_hotkey_refs = []  # the C callback must outlive the call that installed it
_esc_tap_refs = []  # the Escape tap callback must outlive the call that installed it
_esc_tap = None  # (cg, tap) once registered; the tap stays disabled until a turn runs
_esc_enabled = False
KEY_DOWN, ESCAPE_KEY_CODE, LISTEN_ONLY = 10, 53, 1  # CGEvent type, hardware key code for Escape, and the listen-only tap option
SESSION_EVENT_TAP, KEYCODE_FIELD = 1, 9  # kCGSessionEventTap, kCGKeyboardEventKeycode

process_cmdline = posix.process_cmdline


def prepare_gui_environment() -> None:
    # Without this Qt activates the app when the first window shows, which takes the keyboard from the app in front.
    os.environ["QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM"] = "1"


def play_notification() -> None:
    posix.spawn_first((["afplay", SOUND_FILE],))


def data_home() -> str:
    return os.path.expanduser("~/Library/Application Support")


@functools.cache
def _objc():
    objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    return objc


def _class(objc, name: bytes):
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    return objc.objc_getClass(name)


def _nswindow(win_id: int):
    """The NSWindow of a Qt window id, which is its NSView."""
    objc = _objc()
    return _send(objc, ctypes.c_void_p)(win_id, objc.sel_registerName(b"window"))


def hide_from_dock() -> None:
    """No Dock icon: run as an accessory app. A packaged app says so in its Info.plist; a plain Python does not."""
    objc = _objc()
    app = _send(objc, ctypes.c_void_p)(_class(objc, b"NSApplication"), objc.sel_registerName(b"sharedApplication"))
    _send(objc, ctypes.c_bool, ctypes.c_long)(app, objc.sel_registerName(b"setActivationPolicy:"), ACCESSORY)


def activate_app() -> None:
    """Bring this app to the front, so typing goes to the chat even when another app has focus."""
    objc = _objc()
    app = _send(objc, ctypes.c_void_p)(_class(objc, b"NSApplication"), objc.sel_registerName(b"sharedApplication"))
    _send(objc, None, ctypes.c_bool)(app, objc.sel_registerName(b"activateIgnoringOtherApps:"), True)


_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


def _hotkey_handler(callback):
    """The C function the system calls when the key combination is pressed."""
    def on_event(_call, _event, _data):
        callback()
        return 0
    return _HANDLER(on_event)


def install_voice_hotkey() -> bool:
    """No desktop keybinding here: the voice hotkey is a GNOME-only binding."""
    return False


def uninstall_voice_hotkey() -> bool:
    """Nothing was installed here."""
    return False


def register_hotkey(callback) -> bool:
    """Call callback on Control+Option+Space, in any app. False when the system refuses the key."""
    class EventTypeSpec(ctypes.Structure):
        _fields_ = [("event_class", ctypes.c_uint32), ("event_kind", ctypes.c_uint32)]

    class EventHotKeyID(ctypes.Structure):
        _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]

    carbon = ctypes.cdll.LoadLibrary(ctypes.util.find_library("Carbon"))
    carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
    carbon.InstallEventHandler.argtypes = [ctypes.c_void_p, _HANDLER, ctypes.c_uint32,
                                           ctypes.POINTER(EventTypeSpec), ctypes.c_void_p, ctypes.c_void_p]
    carbon.InstallEventHandler.restype = ctypes.c_int32
    carbon.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, EventHotKeyID, ctypes.c_void_p,
                                           ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    carbon.RegisterEventHotKey.restype = ctypes.c_int32
    target = carbon.GetApplicationEventTarget()
    handler = _hotkey_handler(callback)
    spec = EventTypeSpec(EVENT_CLASS_KEYBOARD, EVENT_HOTKEY_PRESSED)
    if carbon.InstallEventHandler(target, handler, 1, ctypes.byref(spec), None, None) != 0:
        return False
    ref = ctypes.c_void_p()
    status = carbon.RegisterEventHotKey(KEY_SPACE, CONTROL_KEY | OPTION_KEY, EventHotKeyID(HOTKEY_SIGNATURE, 1),
                                        target, 0, ctypes.byref(ref))
    _hotkey_refs.append((handler, ref))
    return status == 0


def _double_escape_handler(callback, cg):
    """The C function the system calls for every key press, listen-only so the key still goes to the app in front."""
    tap_ref = [None]

    def on_event(_proxy, kind, event, _data):
        if kind < 0:  # the tap was disabled by a timeout or the user: turn it back on, but only while a turn runs
            if _esc_enabled and tap_ref[0]:
                cg.CGEventTapEnable(tap_ref[0], True)
            return event
        if kind == KEY_DOWN and cg.CGEventGetIntegerValueField(event, KEYCODE_FIELD) == ESCAPE_KEY_CODE:
            callback()
        return event

    handler = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32,
                               ctypes.c_void_p, ctypes.c_void_p)(on_event)
    return handler, tap_ref


def _tap_libraries():
    """CoreGraphics and CoreFoundation with every call of the key tap declared, which also looks each one up."""
    cg = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics"))
    cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
    pointer = ctypes.c_void_p
    for library, name, result, args in (
            (cg, "CGRequestListenEventAccess", ctypes.c_bool, []),
            (cg, "CGEventTapCreate", pointer, [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                                               ctypes.c_uint64, pointer, pointer]),
            (cg, "CGEventTapEnable", None, [pointer, ctypes.c_bool]),
            (cg, "CGEventGetIntegerValueField", ctypes.c_int64, [pointer, ctypes.c_uint32]),
            (cf, "CFMachPortCreateRunLoopSource", pointer, [pointer, pointer, ctypes.c_long]),
            (cf, "CFRunLoopGetMain", pointer, []),
            (cf, "CFRunLoopAddSource", None, [pointer, pointer, pointer])):
        function = getattr(library, name)
        function.restype, function.argtypes = result, args
    return cg, cf


def register_double_escape(callback) -> bool:
    """Create the listen-only Escape tap, disabled until a turn runs. The key still reaches the app, so a single
    Escape keeps its usual meaning. False when Input Monitoring is not granted; the request prompts for it."""
    global _esc_tap
    try:
        cg, cf = _tap_libraries()
    except (OSError, AttributeError):  # an optional shortcut never stops the widget from starting
        return False
    if not cg.CGRequestListenEventAccess():
        return False
    handler, tap_ref = _double_escape_handler(callback, cg)
    tap = cg.CGEventTapCreate(SESSION_EVENT_TAP, 0, LISTEN_ONLY, 1 << KEY_DOWN, handler, None)
    if not tap:
        return False
    tap_ref[0] = tap
    # Without a source on the run loop Qt runs, the tap exists but never delivers a key.
    source = cf.CFMachPortCreateRunLoopSource(None, tap, 0)
    cf.CFRunLoopAddSource(cf.CFRunLoopGetMain(), source, ctypes.c_void_p.in_dll(cf, "kCFRunLoopCommonModes"))
    _esc_tap = (cg, tap)
    _esc_tap_refs.append((handler, tap, source))
    return True


def set_double_escape_enabled(on: bool) -> bool:
    """Enable or disable the tap; False when it was never registered."""
    global _esc_enabled
    if not _esc_tap:
        return False
    cg, tap = _esc_tap
    cg.CGEventTapEnable(tap, on)
    _esc_enabled = on
    return True


def desktop_behavior(everywhere: bool, travels: bool = False) -> int:
    """On every desktop at once, or on one that you can change in Mission Control; always over full-screen apps.
    A window that travels opens on the desktop you are on each time it is shown, instead of taking you to the one
    it was last shown on."""
    if everywhere:
        return CAN_JOIN_ALL_SPACES | FULL_SCREEN_AUXILIARY
    return (MOVE_TO_ACTIVE_SPACE if travels else MANAGED) | FULL_SCREEN_AUXILIARY


def set_desktops(win_id: int, everywhere: bool, travels: bool = False) -> None:
    """A face lives on one desktop. A bubble belongs on the desktop of its face, wherever that is now: left to
    itself it stays on the desktop it was last shown on, and showing it takes you back there."""
    objc = _objc()
    window = _nswindow(win_id)
    _send(objc, None, ctypes.c_ulong)(window, objc.sel_registerName(b"setCollectionBehavior:"),
                                      desktop_behavior(everywhere, travels))


def on_active_space(win_id: int) -> bool:
    """Is this window on the desktop you are looking at?"""
    objc = _objc()
    window = _nswindow(win_id)
    return bool(_send(objc, ctypes.c_bool)(window, objc.sel_registerName(b"isOnActiveSpace")))


def is_shown_here(win_id: int) -> bool:
    """On the screen you are looking at: ordered in, and on this desktop. Qt keeps calling a window visible that
    macOS took off the screen or that stayed behind on the desktop you left."""
    objc = _objc()
    window = _nswindow(win_id)
    return bool(_send(objc, ctypes.c_bool)(window, objc.sel_registerName(b"isVisible"))
                and _send(objc, ctypes.c_bool)(window, objc.sel_registerName(b"isOnActiveSpace")))


def move_to_active_space(win_id: int) -> None:
    """Pull a window that lives on another desktop onto this one. Afterwards set_desktops pins it here."""
    objc = _objc()
    window = _nswindow(win_id)
    _send(objc, None, ctypes.c_ulong)(window, objc.sel_registerName(b"setCollectionBehavior:"),
                                      MOVE_TO_ACTIVE_SPACE | FULL_SCREEN_AUXILIARY)
    _send(objc, None)(window, objc.sel_registerName(b"orderFrontRegardless"))


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _Size(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _Rect(ctypes.Structure):
    _fields_ = [("origin", _Point), ("size", _Size)]


CAN_BLUR = True
POPOVER_MATERIAL = 6  # NSVisualEffectMaterialPopover: light, bright and soft
BEHIND_WINDOW = 0  # blur what is behind the window, not what is in it
ALWAYS_ACTIVE = 1  # also while the app is in the background, which is where a bubble usually is
BELOW = -1  # NSWindowBelow
_backdrops: dict = {}  # window -> (effect view, frame, mask) of the blur behind it


def set_backdrop(win_id: int, x: float, y: float, w: float, h: float, mask_png: bytes) -> bool:
    """Blur what is behind the window inside the shape of a picture (its transparency is the shape), in the
    rectangle x, y (from the top left of the window), w, h. The window itself draws the tint over it. False when
    the system would not."""
    try:
        objc = _objc()
        sel = objc.sel_registerName
        window = _nswindow(win_id)
        content = _send(objc, ctypes.c_void_p)(window, sel(b"contentView"))
        frame_view = _send(objc, ctypes.c_void_p)(content, sel(b"superview"))
        height = _send(objc, _Rect)(frame_view, sel(b"bounds")).size.height
        known = _backdrops.get(win_id)
        effect = known[0] if known else None
        if effect and _send(objc, ctypes.c_void_p)(effect, sel(b"window")) != window:
            effect = None
        if not effect:
            alloc = _send(objc, ctypes.c_void_p)(_class(objc, b"NSVisualEffectView"), sel(b"alloc"))
            effect = _send(objc, ctypes.c_void_p)(alloc, sel(b"init"))
            _send(objc, None, ctypes.c_long)(effect, sel(b"setMaterial:"), POPOVER_MATERIAL)
            _send(objc, None, ctypes.c_long)(effect, sel(b"setBlendingMode:"), BEHIND_WINDOW)
            _send(objc, None, ctypes.c_long)(effect, sel(b"setState:"), ALWAYS_ACTIVE)
            name = _send(objc, ctypes.c_void_p, ctypes.c_char_p)(_class(objc, b"NSString"),
                                                                  sel(b"stringWithUTF8String:"), b"NSAppearanceNameAqua")
            light = _send(objc, ctypes.c_void_p, ctypes.c_void_p)(_class(objc, b"NSAppearance"),
                                                                   sel(b"appearanceNamed:"), name)
            _send(objc, None, ctypes.c_void_p)(effect, sel(b"setAppearance:"), light)
            _send(objc, None, ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p)(
                frame_view, sel(b"addSubview:positioned:relativeTo:"), effect, BELOW, content)
            known = None
        rect = (round(x, 1), round(y, 1), round(w, 1), round(h, 1), round(height, 1))
        if known and known[1] == rect and known[2] == mask_png:
            return True
        _send(objc, None, _Rect)(effect, sel(b"setFrame:"), _Rect(_Point(x, height - y - h), _Size(w, h)))
        data = _send(objc, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ulong)(
            _class(objc, b"NSData"), sel(b"dataWithBytes:length:"), mask_png, len(mask_png))
        image = _send(objc, ctypes.c_void_p)(_send(objc, ctypes.c_void_p)(_class(objc, b"NSImage"), sel(b"alloc")),
                                             sel(b"init"))
        image = _send(objc, ctypes.c_void_p, ctypes.c_void_p)(image, sel(b"initWithData:"), data)
        _send(objc, None, _Size)(image, sel(b"setSize:"), _Size(w, h))
        _send(objc, None, ctypes.c_void_p)(effect, sel(b"setMaskImage:"), image)
        _send(objc, None)(image, sel(b"release"))
        _backdrops[win_id] = (effect, rect, mask_png)
        return True
    except Exception:
        return False


def clear_backdrop(win_id: int) -> None:
    known = _backdrops.pop(win_id, None)
    if known:
        try:
            objc = _objc()
            _send(objc, None)(known[0], objc.sel_registerName(b"removeFromSuperview"))
        except Exception:
            pass


def raise_window(win_id: int) -> bool:
    """To the front of its layer without activating the app: Qt's raise() does, and with the app in the
    background macOS then takes you to a desktop where one of its windows last was."""
    objc = _objc()
    window = _nswindow(win_id)
    _send(objc, None)(window, objc.sel_registerName(b"orderFrontRegardless"))
    return True


RESIZABLE = 1 << 3  # NSWindowStyleMaskResizable


def before_show(win_id: int, layer: str = "") -> None:
    """Qt leaves a frameless window resizable from its edges on macOS, and the size of ours is not the user's."""
    if not win_id or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return
    objc = _objc()
    window = _nswindow(win_id)
    mask = _send(objc, ctypes.c_ulong)(window, objc.sel_registerName(b"styleMask"))
    _send(objc, None, ctypes.c_ulong)(window, objc.sel_registerName(b"setStyleMask:"), mask & ~RESIZABLE)


def pointer_window() -> int | None:
    """Only needed under XWayland; here the pointer position is known."""
    return None


def send_behind_windows(win_id: int) -> None:
    """Just above the desktop icons and below all normal windows, on every desktop.

    Qt's StaysOnBottomHint is ignored here: tool windows get the level of floating
    windows. Via the Objective-C runtime, so no extra package is needed.
    """
    objc = _objc()
    cg = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics"))
    cg.CGWindowLevelForKey.restype = ctypes.c_int32
    cg.CGWindowLevelForKey.argtypes = [ctypes.c_int32]
    level = cg.CGWindowLevelForKey(DESKTOP_ICON_LEVEL_KEY) + 1

    window = _nswindow(win_id)
    _send(objc, None, ctypes.c_long)(window, objc.sel_registerName(b"setLevel:"), level)
    behavior = CAN_JOIN_ALL_SPACES | STATIONARY
    _send(objc, None, ctypes.c_ulong)(window, objc.sel_registerName(b"setCollectionBehavior:"), behavior)


def _launch_agent() -> str:
    return os.path.expanduser("~/Library/LaunchAgents/com.bot-widget.app.plist")


def _dev_launcher() -> str:
    return os.path.join(data_home(), "botwidget", DEV_LAUNCHER_NAME + ".app", "Contents", "MacOS", DEV_LAUNCHER_NAME)


STUB = r"""
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
extern char **environ;
static pid_t child;
static void relay(int sig) { if (child > 0) kill(child, sig); }
int main(int argc, char **argv) {
    char path[4096], *slash;
    strncpy(path, argv[0], sizeof path - 32);
    path[sizeof path - 32] = 0;
    slash = strrchr(path, '/');
    if (!slash) return 1;
    strcpy(slash, "/../Resources/command");
    FILE *fh = fopen(path, "r");
    if (!fh) return 1;
    char *args[64], line[4096];
    int n = 0;
    while (n < 63 && fgets(line, sizeof line, fh)) {
        line[strcspn(line, "\n")] = 0;
        args[n++] = strdup(line);
    }
    args[n] = NULL;
    fclose(fh);
    signal(SIGTERM, relay);
    signal(SIGINT, relay);
    if (posix_spawn(&child, args[0], NULL, NULL, args, environ)) return 1;
    int status;
    while (waitpid(child, &status, 0) < 0) {}
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
"""


def _write_dev_app(command: list) -> None:
    """The dev login item as a small app of its own. macOS asks for access to folders, the desktop and the like in
    the name of the app that started a program: with a bare script that is Python itself, here it is Bot Widget."""
    launcher = _dev_launcher()
    bundle = os.path.dirname(os.path.dirname(os.path.dirname(launcher)))
    contents = os.path.join(bundle, "Contents")
    os.makedirs(os.path.dirname(launcher), exist_ok=True)
    os.makedirs(os.path.join(contents, "Resources"), exist_ok=True)
    with open(os.path.join(contents, "Resources", "command"), "w") as fh:
        fh.write("\n".join(command) + "\n")
    with open(os.path.join(contents, "Info.plist"), "wb") as fh:
        plistlib.dump({"CFBundleIdentifier": BUNDLE_ID + ".dev", "CFBundleName": DEV_LAUNCHER_NAME,
                       "CFBundleExecutable": DEV_LAUNCHER_NAME, "CFBundlePackageType": "APPL",
                       "LSUIElement": True, "NSMicrophoneUsageDescription": "Voice input for your bot."}, fh)
    subprocess.run(["cc", "-x", "c", "-", "-o", launcher], input=STUB.encode(), check=True)
    try:  # ad-hoc signing is best effort; codesign exists only on macOS
        subprocess.run(["codesign", "--force", "--sign", "-", bundle], capture_output=True)
    except FileNotFoundError:
        pass


def _send(objc, restype, *argtypes):
    """objc_msgSend with the right types for one call."""
    proto = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)
    return proto(("objc_msgSend", objc))


def _login_service():
    """This app's SMAppService (macOS 13+), or None.

    Outside an .app it does not exist: then "this app" is the Python that runs us.
    """
    if not _bundle_path():
        return None
    objc = _objc()
    ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ServiceManagement.framework/ServiceManagement")
    cls = _class(objc, b"SMAppService")
    if not cls:
        return None
    return _send(objc, ctypes.c_void_p)(cls, objc.sel_registerName(b"mainAppService"))


def _remove_launch_agent():
    if os.path.exists(_launch_agent()):
        os.remove(_launch_agent())
    bundle = os.path.dirname(os.path.dirname(os.path.dirname(_dev_launcher())))
    if bundle.endswith(".app"):  # a path derived by dirname must never make this delete a plain folder
        shutil.rmtree(bundle, ignore_errors=True)


def launch_at_login() -> bool:
    service = _login_service()
    if service:
        # A switch turned off in System Settings is also right here: the status is different then.
        return _send(_objc(), ctypes.c_long)(service, _objc().sel_registerName(b"status")) == SM_ENABLED
    return os.path.exists(_launch_agent())


def set_launch_at_login(command: list, on: bool) -> None:
    """The app as a login item, with its own name and icon in System Settings.

    As plain Python (development) that is a user LaunchAgent, through a small script
    with its own name so it does not show up as "python" in the list.
    """
    service = _login_service()
    if service:
        objc = _objc()
        selector = b"registerAndReturnError:" if on else b"unregisterAndReturnError:"
        _send(objc, ctypes.c_bool, ctypes.c_void_p)(service, objc.sel_registerName(selector), None)
        _remove_launch_agent()  # an old LaunchAgent is no longer needed
        return
    if not on:
        _remove_launch_agent()
        return
    launcher = _dev_launcher()
    _write_dev_app(command)
    os.makedirs(os.path.dirname(_launch_agent()), exist_ok=True)
    with open(_launch_agent(), "wb") as fh:
        # Without ProcessType launchd runs the agent at background priority, which stretches 16 ms frames to 60+.
        plistlib.dump({"Label": BUNDLE_ID, "ProgramArguments": [launcher], "RunAtLoad": True,
                       "ProcessType": "Interactive"}, fh)


def restart_login_item(command: list) -> None:
    """Stop the widget and let launchd start it, as it does at login. Only the development LaunchAgent: a packaged
    app has no plist and restarts itself after an update."""
    set_launch_at_login(command, True)  # written again every time, so a newer launcher or Info.plist takes effect
    # os.getuid is missing on Windows. This command only runs on macOS; the domain is still built wherever the
    # module is imported and the restart is called from a test.
    getuid = getattr(os, "getuid", None)
    domain = f"gui/{getuid() if getuid else 0}"
    # kickstart would keep the plist that was loaded earlier: a changed launcher would never start.
    subprocess.run(["launchctl", "bootout", f"{domain}/{BUNDLE_ID}"], capture_output=True)
    # bootout returns before the job is gone, and bootstrap fails until it is.
    for _ in range(20):
        if not subprocess.run(["launchctl", "bootstrap", domain, _launch_agent()], capture_output=True).returncode:
            return
        time.sleep(0.5)
    subprocess.run(["launchctl", "bootstrap", domain, _launch_agent()], check=True)


UPDATE_ASSET = "BotWidget-macOS.zip"

# Wait until the widget is gone, swap the app and start it again. Unpack first, only then swap: that
# takes a moment, and on an error the old app stays in place.
_SWAP_SCRIPT = """#!/bin/sh
zip="$1"; bundle="$2"; pid="$3"
work="$(mktemp -d "$(dirname "$bundle")/.botwidget-update.XXXXXX")" || exit 1
ditto -x -k "$zip" "$work" || { rm -rf "$work"; exit 1; }
new="$work/Bot Widget.app"
[ -d "$new" ] || { rm -rf "$work"; exit 1; }
while kill -0 "$pid" 2>/dev/null; do sleep 0.2; done
if ! mv "$bundle" "$work/old.app" || ! mv "$new" "$bundle"; then
  [ -d "$work/old.app" ] && mv "$work/old.app" "$bundle"
  rm -rf "$work"; exit 1
fi
xattr -dr com.apple.quarantine "$bundle" 2>/dev/null
rm -rf "$work"
[ -n "$BOTWIDGET_NO_RELAUNCH" ] || open "$bundle"
"""


def _bundle_path() -> str | None:
    """The .app this widget runs from, or None if that is not an app."""
    bundle = os.path.dirname(os.path.dirname(os.path.dirname(sys.executable)))
    return bundle if getattr(sys, "frozen", False) and bundle.endswith(".app") else None


def can_install_update() -> bool:
    """Only the packaged app on Apple Silicon, in a place where we may write."""
    bundle = _bundle_path()
    return bool(bundle) and platform.machine() == "arm64" and os.access(os.path.dirname(bundle), os.W_OK)


def apply_bundle_update(archive: str, bundle: str, pid: int) -> None:
    posix.spawn_script(_SWAP_SCRIPT, archive, bundle, str(pid))


def install_update(archive: str) -> bool:
    """Start the swap; True if the widget should quit now."""
    bundle = _bundle_path()
    if not bundle:
        return False
    apply_bundle_update(archive, bundle, os.getpid())
    return True


def stable_app_command() -> list | None:
    """This is how you start the installed app; arguments for the app come after it."""
    for base in ("/Applications", os.path.expanduser("~/Applications")):
        bundle = os.path.join(base, "Bot Widget.app")
        if os.path.isdir(bundle):
            return ["open", bundle, "--args"]
    return None
