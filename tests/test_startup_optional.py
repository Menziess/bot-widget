import sys
import unittest
from unittest import mock

from botwidget.qt_ui import app


class OptionalStartup(unittest.TestCase):
    def test_every_optional_feature_may_fail(self):
        """Should reach the event loop when remote control, the login item and both shortcuts all raise."""
        broken = mock.Mock(side_effect=OSError("no"))
        faces = mock.Mock(faces={})
        names = ("QApplication", "install_quit_signals", "lifecycle", "prepare_gui_environment", "hide_from_dock",
                 "install_font_fallbacks", "ensure_single_instance", "channel", "updates")
        patches = [mock.patch.object(app, name) for name in names]
        patches += [
            mock.patch.object(app, "Faces", return_value=faces),
            mock.patch.object(app, "icon_path", return_value=""),
            mock.patch.object(app, "auto_update", return_value=False),
            mock.patch.object(app, "remote_control", return_value=True),
            mock.patch.object(app.remote, "serve", broken),
            mock.patch.object(app.startup, "set_enabled", broken),
            mock.patch.object(app.startup, "apply_default", broken),
            mock.patch.object(app, "register_hotkey", broken),
            mock.patch.object(app, "register_double_escape", broken),
            mock.patch("botwidget.system.a11y.log_once"),
            mock.patch.object(sys, "argv", ["botwidget", "--keep-login"]),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        app.QApplication.return_value.exec.return_value = 0
        with self.assertRaises(SystemExit) as stopped:
            app.main()
        self.assertEqual(stopped.exception.code, 0)
        self.assertEqual(broken.call_count, 5)
        self.assertIs(faces.hotkey_on, False)
        faces.welcome.assert_called_once_with(False)
