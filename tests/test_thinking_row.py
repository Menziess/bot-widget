"""A muted Thinking line under each face that is working.

Offscreen Qt only: no display and no network.
"""

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class ThinkingRowUnderWorkingFace(unittest.TestCase):
    """Should show a muted Thinking line under a face only while that bot is working."""

    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication

            from botwidget.qt_ui.faces import Faces
        except ImportError as error:
            raise unittest.SkipTest(f"no Qt: {error}") from error
        cls.Faces = Faces
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        with open(path, "w") as fh:
            json.dump({"enabled": ["home", "away"], "pos": {"home": [400, 400], "away": [520, 400]}}, fh)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        bots = [
            {"id": "home", "name": "Home", "threadId": "t-home", "hue": None, "seed": "home", "status": "ready"},
            {"id": "away", "name": "Away", "threadId": "t-away", "hue": None, "seed": "away", "status": "ready"},
        ]
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.STATE_PATH", path))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.list_bots", return_value=bots))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.gbot_installed", return_value=False))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.hermesbot.is_hermes_installed", return_value=False))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.check_updates", return_value=False))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.threading.Thread", return_value=mock.Mock()))
        stack.enter_context(mock.patch("botwidget.qt_ui.face.latest_chat", return_value={"messages": [], "activity": ""}))
        stack.enter_context(mock.patch("botwidget.qt_ui.face.openbot_installed", return_value=False))
        stack.enter_context(mock.patch("botwidget.qt_ui.face.gbot_installed", return_value=False))
        self.faces = self.Faces()
        self.window = self.faces.faces["home"]
        self.other = self.faces.faces["away"]
        self.app.processEvents()
        for face in self.faces.faces.values():
            face._poll_timer.stop()
            face._anim_timer.stop()
        self.addCleanup(self._close)

    def _close(self):
        self.faces._semicircle_timer.stop()
        self.faces._semicircle_hide_timer.stop()
        app = type(self).app
        app.removeEventFilter(self.faces)
        for face in list(self.faces.faces.values()) + list(self.faces._arc_guests.values()):
            face._poll_timer.stop()
            face._anim_timer.stop()
            face.close_face()
        self.faces._catcher.close()
        app.processEvents()

    def _rows(self, face):
        """Visible Thinking lines that belong to this face."""
        from PySide6.QtWidgets import QApplication
        found = []
        for widget in QApplication.allWidgets():
            if widget is face or not widget.isVisible():
                continue
            text = widget.text() if callable(getattr(widget, "text", None)) else ""
            if text not in ("Thinking", "Waking", "Watching"):
                continue
            if widget.parent() is face or getattr(widget, "face", None) is face:
                found.append(widget)
        return found

    def _work(self, face, on: bool):
        """The same turn state the thinking cloud uses: activity while the bot works."""
        face._sync_bubble({"messages": [], "activity": "reading" if on else ""})

    def _geom(self, face):
        return (face.x(), face.y(), face.width(), face.height())

    def test_should_follow_the_layer_and_desktop_setting_of_its_face(self):
        face = self.window
        self.assertTrue(face._thinking.travels)
        for on_top, behind in ((False, 1), (True, 0)):
            with self.subTest(always_on_top=on_top), \
                    mock.patch("botwidget.qt_ui.face.always_on_top", return_value=on_top), \
                    mock.patch("botwidget.qt_ui.face.send_behind_windows") as send:
                face._thinking.hide()
                face._thinking.show()
                rows = [call.args[0] for call in send.call_args_list]
                self.assertEqual(len(rows), behind)
                face._thinking.hide()

    def test_should_hide_the_row_when_the_face_is_idle(self):
        self._work(self.window, False)
        self.assertEqual(self._rows(self.window), [])

    def test_should_say_waking_while_the_model_loads(self):
        face = self.window
        face._sync_bubble({"messages": [], "activity": "reading", "waking": True})
        self.assertEqual([row.text() for row in self._rows(face)], ["Waking"])
        self._work(face, True)
        self.assertEqual([row.text() for row in self._rows(face)], ["Thinking"])

    def test_should_say_watching_from_the_start_of_screenshot_mode_until_the_shot_is_taken(self):
        """Also when the bot is not working: the row is for the screenshot the user is making."""
        from botwidget.qt_ui import screenshot
        face = self.window
        self._work(face, False)
        self.assertEqual(self._rows(face), [])
        face._screenshot_active = True
        face._place_thinking()
        self.assertEqual([row.text() for row in self._rows(face)], ["Watching"])
        screenshot._cleanup_screenshot_mode(face)
        self.assertEqual(self._rows(face), [], "gone as soon as the shot is taken, or the mode is left")
        self._work(face, True)
        self.assertEqual([row.text() for row in self._rows(face)], ["Thinking"], "and a working bot says Thinking again")

    def test_should_show_thinking_under_a_working_face(self):
        from PySide6.QtCore import QPoint, Qt
        self._work(self.window, True)
        rows = self._rows(self.window)
        self.assertEqual(len(rows), 1, "a working face shows one Thinking row")
        row = rows[0]
        self.assertEqual(row.text(), "Thinking")
        top = row.mapToGlobal(QPoint(0, 0))
        face_bottom = self.window.mapToGlobal(QPoint(0, int(self.window.head_bottom)))
        self.assertGreaterEqual(top.y(), face_bottom.y())
        self.assertLessEqual(top.y(), self.window.frameGeometry().bottom() + 8)
        face_mid = self.window.mapToGlobal(QPoint(self.window.width() // 2, 0)).x()
        row_mid = row.mapToGlobal(QPoint(row.width() // 2, 0)).x()
        self.assertLessEqual(abs(face_mid - row_mid), 4)
        click_through = bool(row.windowFlags() & Qt.WindowTransparentForInput) or row.testAttribute(
            Qt.WA_TransparentForMouseEvents)
        self.assertTrue(click_through, "the row must not take clicks meant for the face")

    def test_should_hide_the_row_when_the_turn_stops(self):
        self._work(self.window, True)
        self.assertEqual(len(self._rows(self.window)), 1)
        self._work(self.window, False)
        self.assertEqual(self._rows(self.window), [])

    def test_should_keep_the_face_geometry_while_working(self):
        before = self._geom(self.window)
        self._work(self.window, True)
        during = self._geom(self.window)
        self._work(self.window, False)
        after = self._geom(self.window)
        self.assertEqual(before, during)
        self.assertEqual(during, after)

    def test_should_show_a_row_only_under_the_working_bot(self):
        self._work(self.window, True)
        self._work(self.other, False)
        self.assertEqual(len(self._rows(self.window)), 1)
        self.assertEqual(self._rows(self.other), [])

    def test_should_keep_the_row_when_the_thinking_cloud_is_muted(self):
        with mock.patch("botwidget.qt_ui.face.openbot_installed", return_value=True):
            self.window._muted = False
            self._work(self.window, True)
            self.window._muted = True
            self._work(self.window, True)
            self.assertNotEqual(self.window.bubble.kind, "think")
            self.assertEqual(len(self._rows(self.window)), 1)

    def test_should_draw_the_row_in_a_muted_colour(self):
        from PySide6.QtGui import QColor, QImage

        from botwidget.theme import SAND_INK
        self._work(self.window, True)
        row = self._rows(self.window)[0]
        image = QImage(row.size(), QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        row.render(image)
        ink = None
        for y in range(image.height()):
            for x in range(image.width()):
                pixel = image.pixelColor(x, y)
                if pixel.alpha() > (ink.alpha() if ink is not None else 0):
                    ink = pixel
        self.assertIsNotNone(ink, "the row draws no text")
        normal = QColor(SAND_INK)
        muted = ink.alpha() < normal.alpha() or (ink.red() + ink.green() + ink.blue()) > (
            normal.red() + normal.green() + normal.blue())
        self.assertTrue(muted, f"row ink {ink.name(QColor.HexArgb)} is not quieter than {normal.name()}")

    def test_should_hide_the_row_while_the_thinking_cloud_is_open_and_show_it_when_that_cloud_is_muted_or_closed(self):
        """Should show Thinking only when the bot works and its cloud is muted or closed."""
        with mock.patch("botwidget.qt_ui.face.openbot_installed", return_value=True):
            self.window._muted = False
            self.window._think_quiet = False
            self.window._pointer_on_head = lambda: True
            self._work(self.window, True)
            self.assertEqual(self.window.bubble.kind, "think")
            self.assertTrue(self.window.bubble.isVisible())
            self.assertEqual(self._rows(self.window), [], "the live cloud is up, so the row stays away")
            self.window._pointer_on_head = lambda: False
            self._work(self.window, True)
            self.assertNotEqual(self.window.bubble.kind, "think", "no pointer on it: no cloud at all")
            self.assertEqual(len(self._rows(self.window)), 1, "only Thinking under the face")
            self.window._pointer_on_head = lambda: True
            self.window._muted = True
            self._work(self.window, True)
            self.assertNotEqual(self.window.bubble.kind, "think")
            self.assertEqual(len(self._rows(self.window)), 1, "muted: the row stands in for the cloud")
            self.window._muted = False
            self.window._think_quiet = True
            self.window._pointer_on_head = lambda: False
            self._work(self.window, True)
            self.assertNotEqual(self.window.bubble.kind, "think")
            self.assertEqual(len(self._rows(self.window)), 1, "the cloud closed itself")

    def test_should_show_the_row_from_the_moment_a_message_is_on_its_way(self):
        """Should say Thinking right after a send, before the bot is marked as working, with no cloud."""
        with mock.patch("botwidget.qt_ui.face.openbot_installed", return_value=True):
            self.window._pointer_on_head = lambda: False
            self.window._working = False
            for state in ("_sending", "_asked"):  # on its way, or asked and the bot has not reported work yet
                setattr(self.window, state, True)
                self.window._place_thinking()
                self.assertEqual(len(self._rows(self.window)), 1, state)
                setattr(self.window, state, False)
                self.window._place_thinking()
                self.assertEqual(self._rows(self.window), [], "nothing on its way and no work: no row")

    def test_should_hide_the_row_while_the_face_wants_attention(self):
        """Should hide Thinking for a prompt, an approval or a browser takeover."""
        self.window._attention = {"prompts": [{"requestId": "p", "questions": [
            {"id": "q", "question": "Go on?"}]}]}
        self._work(self.window, True)
        self.assertTrue(self.window._has_attention())
        self.assertEqual(self._rows(self.window), [])
        self.window._attention = {"approvals": [{"requestId": "a", "kind": "command"}]}
        self._work(self.window, True)
        self.assertEqual(self._rows(self.window), [])
        self.window._attention = {"browserTakeovers": [{"requestId": "shot"}]}
        self._work(self.window, True)
        self.assertEqual(self._rows(self.window), [])
        self.window._attention = {}
        self._work(self.window, True)
        self.assertEqual(len(self._rows(self.window)), 1, "back once nothing is waiting")

    def test_should_paint_a_faint_glass_behind_the_word(self):
        """Should draw a rounded translucent plate a little larger than the word Thinking."""
        from PySide6.QtGui import QFontMetrics, QImage
        self._work(self.window, True)
        row = self._rows(self.window)[0]
        metrics = QFontMetrics(row.font())
        self.assertGreaterEqual(row.width() - metrics.horizontalAdvance("Thinking"), 8)
        self.assertGreaterEqual(row.height() - metrics.height(), 4)
        self.assertEqual(row.text(), "Thinking")
        image = QImage(row.size(), QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        row.render(image)
        again = QImage(row.size(), QImage.Format_ARGB32_Premultiplied)
        again.fill(0)
        row.render(again)
        self.assertEqual(image, again, "the row does not animate")
        plate = image.pixelColor(3, image.height() // 2)
        self.assertGreater(plate.alpha(), 20, "no glass in the padding beside the word")
        self.assertLess(plate.alpha(), 250, "the glass is translucent")



class ThinkingIndicatorOnSubmit(unittest.TestCase):
    """The Thinking row must appear synchronously when the user submits a question,
    before any network call or agent response arrives."""

    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication

            from botwidget.qt_ui.faces import Faces
        except ImportError as error:
            raise unittest.SkipTest(f"no Qt: {error}") from error
        cls.Faces = Faces
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        with open(path, "w") as fh:
            json.dump({"enabled": ["home"], "pos": {"home": [400, 400]}}, fh)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        bots = [
            {"id": "home", "name": "Home", "threadId": "t-home", "hue": None, "seed": "home",
             "status": "ready"},
        ]
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.STATE_PATH", path))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.list_bots", return_value=bots))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.gbot_installed", return_value=False))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.hermesbot.is_hermes_installed", return_value=False))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.check_updates", return_value=False))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.acplink.configured_bots", return_value=[]))
        stack.enter_context(mock.patch("botwidget.qt_ui.faces.source_enabled", return_value=True))
        self.faces = self.Faces()
        self.window = self.faces.faces["home"]
        self.app.processEvents()
        self.window._poll_timer.stop()
        self.addCleanup(self._close)

    def _close(self):
        self.faces._semicircle_timer.stop()
        self.faces._semicircle_hide_timer.stop()
        app = type(self).app
        app.removeEventFilter(self.faces)
        for face in list(self.faces.faces.values()) + list(self.faces._arc_guests.values()):
            face._poll_timer.stop()
            face._anim_timer.stop()
            face.close_face()
        self.faces._catcher.close()
        app.processEvents()

    def _rows(self, face):
        """Visible Thinking lines that belong to this face."""
        from PySide6.QtWidgets import QApplication

        found = []
        for widget in QApplication.allWidgets():
            if widget is face or not widget.isVisible():
                continue
            text = widget.text() if callable(getattr(widget, "text", None)) else ""
            if text not in ("Thinking", "Watching"):
                continue
            if widget.parent() is face or getattr(widget, "face", None) is face:
                found.append(widget)
        return found

    def _submit(self):
        """Submit a message via on_user_message and return after processEvents."""
        with mock.patch("botwidget.qt_ui.face.openbot_installed", return_value=True), \
                mock.patch("botwidget.qt_ui.face.automation_ready", return_value=True):
            self.window.bubble._entry.setText("Hello")
            self.window.on_user_message("Hello")
        self.app.processEvents()

    def test_thinking_shows_immediately_after_submit(self):
        """Submitting a question must make the Thinking indicator visible
        after one processEvents call — no network call needed."""
        # Ensure the face starts idle.
        self.window._asked = False
        self.window._working = False
        self.window._sending = False
        self.window._outbox.items.clear()
        self.window.bubble.close_bubble("close")
        self.app.processEvents()
        rows = self._rows(self.window)
        self.assertEqual(len(rows), 0, "idle: no Thinking row")
        # Submit a message.
        self._submit()
        rows = self._rows(self.window)
        self.assertGreaterEqual(len(rows), 1, "Thinking row must appear after submit")
        self.assertEqual(rows[-1].text(), "Thinking")

    def test_thinking_clears_on_error(self):
        """When the send fails, the Thinking indicator goes away."""
        # Ensure the face starts idle.
        self.window._asked = False
        self.window._working = False
        self.window._sending = False
        self.window._outbox.items.clear()
        self.window.bubble.close_bubble("close")
        self.app.processEvents()
        # Submit a message.
        self._submit()
        rows = self._rows(self.window)
        self.assertGreaterEqual(len(rows), 1, "Thinking row must appear after submit")
        # Simulate a send failure: message_done emits with ok=False.
        # Use the real CID from the outbox so outbox.failed() finds and drops the item.
        cid = self.window._outbox.items[0]["cid"] if self.window._outbox.items else "any-cid"
        self.window._on_message_done(cid, ok=False, retryable=False, error="Network error")
        self.app.processEvents()
        rows = self._rows(self.window)
        self.assertEqual(len(rows), 0, "Thinking row must disappear on error")

    def test_thinking_clears_on_cancel(self):
        """When the user cancels, the Thinking indicator goes away."""
        # Ensure the face starts idle.
        self.window._asked = False
        self.window._working = False
        self.window._sending = False
        self.window._outbox.items.clear()
        self.window.bubble.close_bubble("close")
        self.app.processEvents()
        # Submit a message.
        self._submit()
        rows = self._rows(self.window)
        self.assertGreaterEqual(len(rows), 1, "Thinking row must appear after submit")
        # First simulate the send failing (permanent), which clears the outbox item and _asked.
        cid = self.window._outbox.items[0]["cid"] if self.window._outbox.items else "any-cid"
        self.window._on_message_done(cid, ok=False, retryable=False, error="Cancelled.")
        self.app.processEvents()
        # Simulate the agent cancelling: activity cleared, stop signal.
        import datetime
        failed_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.window._sync_bubble({
            "messages": [], "activity": "",
            "failed": "Cancelled.", "failed_at": failed_at,
        })
        self.app.processEvents()
        rows = self._rows(self.window)
        self.assertEqual(len(rows), 0, "Thinking row must disappear after cancel")
