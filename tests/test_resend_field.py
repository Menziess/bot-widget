"""A parse-failed turn puts its message back in the field for resend, once, and not over a draft.

Offscreen Qt. widget.json is a temp file. No network.
"""

import os
import tempfile
import unittest

from botwidget import config


class ResendField(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        old_path = config.CONFIG_PATH
        config.CONFIG_PATH = os.path.join(folder.name, "widget.json")
        self.addCleanup(setattr, config, "CONFIG_PATH", old_path)
        config._config_read[:] = [None, {}]
        from botwidget.qt_ui.face import FaceWindow

        self.window = FaceWindow("t", "Ada", spot=(300, 400))
        self.addCleanup(self.window.close_face)
        self.window._poll_timer.stop()
        self.window._anim_timer.stop()
        self.window._latest = lambda: {"messages": [], "activity": "", "resend": "keep me"}

    def _sync(self):
        self.window._sync_bubble({"messages": [], "activity": "", "resend": "keep me"}, force=True)

    def test_a_draft_in_the_field_does_not_eat_the_resend(self):
        self.window.bubble._entry.setText("draft")
        self._sync()
        self.assertEqual(self.window.bubble._entry.text(), "draft")
        self.assertNotEqual(getattr(self.window, "_resend_shown", ""), "keep me")
        self.window.bubble._entry.setText("")
        self._sync()
        self.assertEqual(self.window.bubble._entry.text(), "keep me")
        self.assertEqual(self.window._resend_shown, "keep me")
        # Shown once: clearing the field and polling again does not put it back.
        self.window.bubble._entry.setText("")
        self._sync()
        self.assertEqual(self.window.bubble._entry.text(), "")


if __name__ == "__main__":
    unittest.main()
