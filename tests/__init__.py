# Ensure tests always run in offscreen mode, even when the desktop session
# already exports QT_QPA_PLATFORM (setdefault would then be a no-op)
import atexit
import os
import shutil
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"

# A host git config leaks into every git a test runs: the loop harness injects GIT_CONFIG_* with a no-push pushurl,
# so a test pushing to its own bare origin fails with 128, and a hook's GIT_DIR would point it at the real repo.
# Drop them before anything runs git, the way the pre-push hook does.
for _name in list(os.environ):
    if _name.startswith("GIT_CONFIG_") or _name in (
            "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX",
            "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR"):
        os.environ.pop(_name, None)

# uv lives in ~/.local/bin, which a stripped PATH (the loop's /bin/sh) does not carry; without it the wheel test
# falls back to pip, which a uv venv has none. Capture it before HOME is replaced below.
_local_bin = os.path.join(os.path.expanduser("~"), ".local", "bin")

# Nor may a test touch the real home of the person running it: it filled ~/.local/share/botwidget with hundreds of
# folders and wrote to the real approval log. Set before anything reads "~", so no module keeps the real path.
if os.path.isdir(_local_bin):
    os.environ["PATH"] = _local_bin + os.pathsep + os.environ.get("PATH", "")

_HOME = tempfile.mkdtemp(prefix="botwidget-test-home-")
atexit.register(shutil.rmtree, _HOME, True)
os.environ.update(HOME=_HOME, USERPROFILE=_HOME, XDG_CONFIG_HOME=os.path.join(_HOME, ".config"),
                  XDG_DATA_HOME=os.path.join(_HOME, ".local", "share"))

from botwidget import lifecycle as _lifecycle  # noqa: E402

_lifecycle.LOG = os.path.join(_HOME, "lifecycle.log")

# Nothing in a test may reach the real desktop of the person running it: bringing the app to the front took the
# keyboard away from whatever they were typing in, and a notification played a sound.
from botwidget.system import current as _current  # noqa: E402

for _name in ("activate_app", "play_notification", "hide_from_dock"):
    setattr(_current, _name, lambda *args, **kwargs: None)
    setattr(_current._os, _name, lambda *args, **kwargs: None)

# An offscreen window has no native view: on macOS these two dereference it and crash the whole run. Only the
# `current` aliases are replaced, so the tests of the macOS module itself still reach the real functions. Only on
# macOS: the other systems have run them on offscreen windows without trouble, and the tests were written with them.
import sys  # noqa: E402

if sys.platform == "darwin":
    for _name in ("send_behind_windows", "raise_window"):
        setattr(_current, _name, lambda *args, **kwargs: None)

# Tests that pretend to run on X11 must not call the real desktop functions of this system on an offscreen window.
from botwidget.qt_ui import desktops  # noqa: E402

desktops.set_desktops = lambda *args: None
desktops.is_shown_here = lambda *args: True
desktops.on_active_space = lambda *args: True
desktops.move_to_active_space = lambda *args: None

# The widget's own settings and drafts of a test go to a folder of its own, never to the widget.json of the person
# running it.
import tempfile  # noqa: E402

# macOS temp folders sit behind a symlink (/var -> /private/var); the workspace code compares real paths.
tempfile.tempdir = os.path.realpath(tempfile.gettempdir())

from botwidget import config as _config  # noqa: E402

_folder = tempfile.mkdtemp(prefix="botwidget-tests-")
_config.CONFIG_PATH = os.path.join(_folder, "widget.json")

# A test that answers a question must not write to the approval log of the person running it.
from harness import approvals as _approvals  # noqa: E402

_approvals.PATH = os.path.join(_folder, "approvals.jsonl")

# ...and what a bot remembered must not leak into a test: a stored memory adds a message to every built context.
os.environ["HARNESS_MEMORY_DIR"] = os.path.join(_folder, "memory")

# The host shell may export HARNESS_CONTEXT_PATHS, HARNESS_WORKSPACE and HARNESS_MODEL_BASE_URL:
# each changes what a built context or a default model says, so a test on either must not inherit them.
for _name in ("HARNESS_CONTEXT_PATHS", "HARNESS_WORKSPACE", "HARNESS_MODEL_BASE_URL"):
    os.environ.pop(_name, None)

# ...and each test starts with no widget.json at all: a draft or setting of one test must not reach the next.
import unittest  # noqa: E402

_run = unittest.TestCase.run


def _run_clean(self, result=None):
    try:
        os.remove(_config.CONFIG_PATH)
    except OSError:
        pass
    return _run(self, result)


unittest.TestCase.run = _run_clean

# Whether the computer that runs the tests is on its battery must not change what they find.
from botwidget import power as _power  # noqa: E402

_power._probe = lambda: False

# The grace a bubble gets after the pointer left depends on time and speed. Tests that are not about it expect the
# bubble to go when the pointer is gone; the ones about the grace set it back.
from botwidget.qt_ui import bubble_window as _bubble_window  # noqa: E402

_bubble_window.LEAVE_MAX_S = 0.0


def action_labels(widgets) -> list:
    """The buttons the bubble shows, in order: a row of actions counts each one."""
    labels = []
    for widget in widgets:
        labels += [label for label, _command in widget._actions] if hasattr(widget, "_actions") else [widget.text()]
    return labels


def press(widgets, label: str) -> None:
    """Click the button with this label, the way a click on it would."""
    for widget in widgets:
        if hasattr(widget, "_actions"):
            for name, command in widget._actions:
                if name == label:
                    widget.chosen.emit(command)
                    return
        elif widget.text() == label:
            widget.click()
            return
    raise AssertionError(f"no button {label!r} in {action_labels(widgets)}")


# gbot installed in the real home (~/.local/bin is on the PATH) does not count either: a CI runner has none, and a
# test must not reach the real Grok Bot through it. uv and the rest of that PATH stay usable.
import botwidget.openbot as _openbot  # noqa: E402

_openbot.GBOT = os.path.join(_HOME, ".local", "bin", "gbot")

# A reply id is a file another process reads. Tests must not write the real one in /tmp.
os.environ["BOTWIDGET_REPLIES"] = os.path.join(_folder, "replies.json")
os.environ["BOTWIDGET_REPLY_ARM"] = "0"
