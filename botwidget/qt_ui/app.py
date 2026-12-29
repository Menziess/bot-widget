"""Entry point of the widget."""

import os
import signal
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from botwidget import __version__, channel, lifecycle, remote, startup, updates
from botwidget.cli import cli_exit, help_requested, print_help
from botwidget.config import auto_update, remote_control
from botwidget.instance import ensure_single_instance
from botwidget.qt_ui.faces import Faces
from botwidget.qt_ui.fonts import install_font_fallbacks
from botwidget.system.current import (
    hide_from_dock,
    prepare_gui_environment,
    register_hotkey,
)


def icon_path() -> str:
    """The icon of this build, else the one the Linux installer put in your folder. The window, the app menu and the
    dock must show the same one, or a running widget looks like a nameless process."""
    beside = [os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "icon.png")]
    if getattr(sys, "_MEIPASS", ""):
        beside.insert(0, os.path.join(sys._MEIPASS, "icon.png"))
    beside.append(os.path.expanduser("~/.local/share/botwidget/icon.png"))
    # On Linux also try the system icon theme so the app menu and search find it.
    if sys.platform == "linux":
        beside.append(os.path.expanduser("~/.local/share/icons/hicolor/512x512/apps/botwidget.png"))
        beside.append("/usr/share/icons/hicolor/512x512/apps/botwidget.png")
        beside.append("/usr/share/pixmaps/botwidget.png")
    return next((path for path in beside if os.path.exists(path)), "")


def _login_item(args: list):
    """botwidget --login-item on|off|status|restart: manage the login item without starting the widget."""
    action = args[0] if args else "status"
    if action == "restart":
        startup.restart()
        return
    if action in ("on", "off"):
        startup.set_enabled(action == "on")
    print("start at login:", "on" if startup.is_enabled() else "off")


def install_quit_signals(app, wake=None):
    """Ctrl+C and SIGTERM quit. The default handler prints a traceback from the Qt loop."""
    def stop(signum, _frame):
        lifecycle.note(f"signal {signum}")
        app.quit()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    # Qt sits in C until a Python callback runs, so the signal waits for this timer.
    if wake is None:
        wake = QTimer(app)
        wake.timeout.connect(lambda: None)
    wake.start(500)
    return stop


def optional(call, *args, default=False):
    """A startup extra: when it fails, log it and carry on without it."""
    try:
        return call(*args)
    except Exception as error:
        lifecycle.note(f"{getattr(call, '__name__', call)} failed: {error!r}")
        return default


def main():
    if help_requested(sys.argv[1:]):
        print_help()
        return
    if "--version" in sys.argv[1:]:
        print(__version__)
        return
    if "doctor" in sys.argv[1:]:
        from botwidget.system.a11y import doctor
        print(doctor())
        return
    code = cli_exit(sys.argv[1:])
    if code is not None:
        sys.exit(code)
    if "--login-item" in sys.argv[1:]:
        _login_item(sys.argv[sys.argv.index("--login-item") + 1:])
        return
    if "--dev" in sys.argv[1:]:
        from botwidget.dev import run
        run()
        return
    # The bundled OpenSSL looks for certificates in a folder of the build machine, so every https call failed.
    if getattr(sys, "frozen", False):
        import certifi
        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    # An update that was staged earlier takes effect now: the widget quits and starts again.
    updates.clean_staging()
    if auto_update() and updates.install_staged():
        sys.exit(0)
    lifecycle.install("widget")
    prepare_gui_environment()
    from botwidget.system.a11y import log_once
    log_once()
    app = QApplication(sys.argv)
    install_quit_signals(app)
    # WM_CLASS class must be botwidget (StartupWMClass). "Bot Widget" as the class made GNOME show a
    # second dock icon next to the face windows, whose instance name is __main__.py under python -m.
    app.setApplicationName("botwidget")
    app.setApplicationDisplayName("Bot Widget")
    app.setDesktopFileName("botwidget")
    icon = icon_path()
    if icon:
        app.setWindowIcon(QIcon(icon))
    hide_from_dock()
    # The faces and bubbles are Tool windows; closing one must not stop the app.
    app.setQuitOnLastWindowClosed(False)
    install_font_fallbacks()
    ensure_single_instance()
    channel.remember_local()
    if "--keep-login" in sys.argv[1:]:
        optional(startup.set_enabled, True)
    faces = Faces()
    if remote_control():
        optional(remote.serve, faces)
    faces.hotkey_on = optional(register_hotkey, faces.hotkey)
    # No Escape tap at startup: Faces.sync_double_escape creates it on the first turn and switches it off after.
    faces.welcome(optional(startup.apply_default))
    first = next(iter(faces.faces.values()), None)
    if first and os.environ.get("BOT_WIDGET_OPEN_CHAT"):
        QTimer.singleShot(800, first.pin)
    try:
        code = app.exec()
    except KeyboardInterrupt:
        code = 0
    for face in faces.faces.values():
        if face.acp:
            face.acp.close(wait=1.5)
    sys.exit(code)
