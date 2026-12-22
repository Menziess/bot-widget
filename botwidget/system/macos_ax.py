"""Reading and pressing the controls of a window through the accessibility API itself.

System Events cannot: the elements SwiftUI draws (all of Calculator) come back as references it cannot follow. This is
also some fifty times faster.
"""

import ctypes
import ctypes.util

ROLES = ("AXButton", "AXTextField", "AXTextArea", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton",
         "AXComboBox", "AXSlider", "AXLink")
# shortcut: what Copy and Retain hand out is never released, a few kB a call; release it if the agent ever grows large.
_UTF8 = 0x08000100
_libraries = None


def _load():
    global _libraries
    if _libraries is None:
        services = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))
        core = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        ref, index = ctypes.c_void_p, ctypes.c_long
        for library, name, result, arguments in (
            (core, "CFStringCreateWithCString", ref, [ref, ctypes.c_char_p, ctypes.c_uint32]),
            (core, "CFStringGetCString", ctypes.c_bool, [ref, ctypes.c_char_p, index, ctypes.c_uint32]),
            (core, "CFGetTypeID", ctypes.c_ulong, [ref]),
            (core, "CFStringGetTypeID", ctypes.c_ulong, []),
            (core, "CFNumberGetTypeID", ctypes.c_ulong, []),
            (core, "CFArrayGetTypeID", ctypes.c_ulong, []),
            (core, "CFNumberGetValue", ctypes.c_bool, [ref, ctypes.c_int, ref]),
            (core, "CFArrayGetCount", index, [ref]),
            (core, "CFArrayGetValueAtIndex", ref, [ref, index]),
            (core, "CFRetain", ref, [ref]),
            (core, "CFDictionaryGetValue", ref, [ref, ref]),
            (core, "CFBooleanGetValue", ctypes.c_bool, [ref]),
            (services, "CGSessionCopyCurrentDictionary", ref, []),
            (services, "AXUIElementCreateApplication", ref, [ctypes.c_int]),
            (services, "AXUIElementCopyAttributeValue", ctypes.c_int, [ref, ref, ctypes.POINTER(ref)]),
            (services, "AXUIElementSetAttributeValue", ctypes.c_int, [ref, ref, ref]),
            (services, "AXUIElementPerformAction", ctypes.c_int, [ref, ref]),
            (services, "AXValueGetValue", ctypes.c_bool, [ref, ctypes.c_int, ref]),
        ):
            function = getattr(library, name)
            function.restype, function.argtypes = result, arguments
        _libraries = services, core
    return _libraries


def _string(text: str):
    return _load()[1].CFStringCreateWithCString(None, text.encode(), _UTF8)


def _get(element, name: str):
    value = ctypes.c_void_p()
    found = _load()[0].AXUIElementCopyAttributeValue(element, _string(name), ctypes.byref(value)) == 0
    return value.value if found else None


def _text(element, name: str) -> str:
    """An attribute that is a string or a number, as text; anything else is empty."""
    core, value = _load()[1], _get(element, name)
    if not value:
        return ""
    kind = core.CFGetTypeID(value)
    if kind == core.CFStringGetTypeID():
        buffer = ctypes.create_string_buffer(4000)
        core.CFStringGetCString(value, buffer, len(buffer), _UTF8)
        return buffer.value.decode(errors="replace")
    if kind == core.CFNumberGetTypeID():
        number = ctypes.c_double()
        core.CFNumberGetValue(value, 13, ctypes.byref(number))  # kCFNumberDoubleType
        return f"{number.value:g}"
    return ""


def _list(element, name: str) -> list:
    core, value = _load()[1], _get(element, name)
    if not value or core.CFGetTypeID(value) != core.CFArrayGetTypeID():
        return []
    return [core.CFRetain(core.CFArrayGetValueAtIndex(value, i)) for i in range(core.CFArrayGetCount(value))]


def _place(element) -> tuple:
    out = []
    for name, kind in (("AXPosition", 1), ("AXSize", 2)):  # kAXValueCGPointType, kAXValueCGSizeType
        pair, value = (ctypes.c_double * 2)(), _get(element, name)
        if value:
            _load()[0].AXValueGetValue(value, kind, ctypes.byref(pair))
        out += [int(pair[0]), int(pair[1])]
    return tuple(out)


def locked() -> bool:
    """Is the screen locked? No window can be seen then, and keys would go to the login screen."""
    services, core = _load()
    session = services.CGSessionCopyCurrentDictionary()
    value = session and core.CFDictionaryGetValue(session, _string("CGSSessionScreenIsLocked"))
    return bool(value and core.CFBooleanGetValue(value))


def wake(pid: int) -> bool:
    """Ask an app for its accessibility tree; False when the app knows no such flag."""
    services, core = _load()
    yes = ctypes.c_void_p.in_dll(core, "kCFBooleanTrue")
    return services.AXUIElementSetAttributeValue(services.AXUIElementCreateApplication(pid),
                                                 _string("AXManualAccessibility"), yes) == 0


def names(element) -> list:
    """What a control can be called, the one to show first."""
    return [text for text in (_text(element, key) for key in ("AXTitle", "AXDescription", "AXIdentifier")) if text]


def walk(pid: int, index: int = 0):
    """Every element of one window as (element, role), in reading order. An Electron window nests deeply."""
    windows = _list(_load()[0].AXUIElementCreateApplication(pid), "AXWindows")
    if index >= len(windows):
        raise IndexError(index)
    stack, seen = [(windows[index], 0)], 0
    while stack and seen < 1500:
        element, depth = stack.pop()
        if depth:
            seen += 1
            yield element, _text(element, "AXRole")
        if depth < 30:
            stack.extend((child, depth + 1) for child in reversed(_list(element, "AXChildren")))


def controls(pid: int, index: int = 0, limit: int = 60) -> list:
    out, texts, found, parts = [], 0, 0, 0
    for element, role in walk(pid, index):
        if role == "AXStaticText" and texts < 15:
            name, value = "", _text(element, "AXValue")[:80]
            if not value or all("\ue000" <= c <= "\uf8ff" for c in value):  # an icon font's glyph is no line of text
                continue
            texts += 1
        elif role in ROLES and found < limit:
            secret = _text(element, "AXSubrole") == "AXSecureTextField"
            name, value = (names(element) or [""])[0], "" if secret else _text(element, "AXValue")[:80]
            if not name and not value and role == "AXButton":  # nothing to press it by
                continue
            found += 1
        elif role not in ROLES and parts < 8 and (name := _text(element, "AXIdentifier")) and not name.startswith("_"):
            value, parts = "", parts + 1  # a named part of the window says what kind of view this is
        else:
            continue
        x, y, width, height = _place(element)
        out.append({"role": role, "name": name, "value": value, "x": x, "y": y, "width": width, "height": height})
    return out


def find(pid: int, name: str, role: str = "", index: int = 0):
    """The control with that title, description or identifier, or None."""
    wanted = name.strip().casefold()
    for element, found in walk(pid, index):
        if found in ROLES and (not role or found == role) \
                and wanted in (text.strip().casefold() for text in names(element)):
            return element
    return None


def is_secret(element) -> bool:
    return _text(element, "AXSubrole") == "AXSecureTextField"


def set_value(element, value: str) -> bool:
    return _load()[0].AXUIElementSetAttributeValue(element, _string("AXValue"), _string(value)) == 0


def press(element) -> bool:
    return _load()[0].AXUIElementPerformAction(element, _string("AXPress")) == 0


def centre(element) -> tuple:
    x, y, width, height = _place(element)
    return x + width // 2, y + height // 2
