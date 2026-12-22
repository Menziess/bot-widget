"""Notes and circles the bot draws on the screen: what is accepted, how the widget answers, and the window itself."""

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from botwidget import self_desc
from botwidget.marks import parse_mark


class Parse(unittest.TestCase):
    def test_a_note_and_a_circle_are_plain_data_with_limits(self):
        self.assertEqual(parse_mark({"kind": "note", "x": "10", "y": 20, "text": "  click   here "}),
                         {"kind": "note", "x": 10, "y": 20, "text": "click here", "radius": 40, "seconds": 8})
        circle = parse_mark({"kind": "circle", "x": 1, "y": 2, "radius": 9999, "seconds": -5})
        self.assertEqual((circle["radius"], circle["seconds"]), (400, 1))
        self.assertEqual(len(parse_mark({"kind": "note", "x": 1, "y": 1, "text": "a" * 500})["text"]), 120)
        self.assertEqual(parse_mark({"kind": "clear", "x": "junk"}), {"kind": "clear"})

    def test_bad_input_is_refused_with_a_reason(self):
        for params in ({}, {"kind": "arrow"}, {"kind": "note", "x": 1, "y": 1}, {"kind": "circle", "x": "a", "y": 1},
                       {"kind": "circle", "y": 1}, {"kind": "circle", "x": 1, "y": 1, "radius": "big"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                parse_mark(params)


class Answer(unittest.TestCase):
    def test_the_widget_draws_what_is_valid_and_says_why_when_it_is_not(self):
        drawn = []
        said = self_desc.answer("mark", {"kind": "circle", "x": 5, "y": 6}, [], None, None, drawn.append)
        self.assertEqual(drawn[0]["kind"], "circle")
        self.assertIn("circle shown", said["text"])
        self.assertIn("error", self_desc.answer("mark", {"kind": "note", "x": 1, "y": 1}, [], None, None, drawn.append))
        self.assertEqual(len(drawn), 1)
        self.assertIn("error", self_desc.answer("mark", {"kind": "clear"}, [], None, None))

    def test_the_bot_has_the_tool_and_it_asks(self):
        from harness.agent.agent import LeanAgent
        agent = LeanAgent("Test", object(), folder=tempfile.mkdtemp())
        tool = next(tool for tool in agent._self_tools() if tool.name == "show_on_screen")
        self.assertTrue(tool.writes)


class Window(unittest.TestCase):
    def test_it_covers_the_desktop_lets_clicks_through_and_goes_away(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from botwidget.qt_ui.marks import Marks
        QApplication.instance() or QApplication([])
        window = Marks()
        self.addCleanup(window.close)
        self.assertTrue(window.windowFlags() & Qt.WindowTransparentForInput)
        self.assertTrue(window.windowFlags() & Qt.Tool)
        self.assertTrue(window.testAttribute(Qt.WA_MacAlwaysShowToolWindow), "it must stay up while another app is in front")
        window.show_mark({"kind": "circle", "x": 50, "y": 60, "text": "here", "seconds": 5})
        self.assertTrue(window.isVisible())
        self.assertEqual(len(window.marks), 1)
        window.grab()  # painting a circle with text must not raise
        window.show_mark({"kind": "clear"})
        self.assertFalse(window.isVisible())
        self.assertEqual(window.marks, [])


class FromTheAgentThread(unittest.TestCase):
    def test_a_mark_asked_from_another_thread_is_drawn_on_the_ui_thread(self):
        """The agent answers on its own thread; a window made there never showed (a plain function as the slot)."""
        import threading

        from PySide6.QtWidgets import QApplication

        from botwidget.qt_ui import face
        app = QApplication.instance() or QApplication([])
        window = face.FaceWindow("t", "Test", spot=(300, 400))
        window._poll_timer.stop()
        self.addCleanup(window.close_face)
        window.mark_widget.connect(window.show_mark)
        threading.Thread(target=window.mark_widget.emit, args=({"kind": "circle", "x": 5, "y": 5},)).start()
        for _ in range(50):
            app.processEvents()
            if face._marks:
                break
            threading.Event().wait(0.02)
        self.assertTrue(face._marks and face._marks[0].isVisible())
        self.addCleanup(face._marks[0].clear)


if __name__ == "__main__":
    unittest.main()


class SelfEdit(unittest.TestCase):
    def test_the_link_locks_while_the_agent_rewrites_the_widget_and_unlocks_with_the_turn(self):
        from botwidget.acplink import SELF_EDIT_NOTE, AcpLink
        link = AcpLink("local")
        self.assertEqual(link._ask_widget("self_edit", {"on": True}), {"text": "ok"})
        self.assertTrue(link.self_editing)
        self.assertEqual(link.chat()["activity"], SELF_EDIT_NOTE)
        link._ask_widget("self_edit", {"on": False})
        self.assertFalse(link.self_editing)
        self.assertNotEqual(link.chat()["activity"], SELF_EDIT_NOTE)

    def test_the_bubble_disables_the_field_and_says_why(self):
        from PySide6.QtWidgets import QApplication

        from botwidget.acplink import SELF_EDIT_NOTE
        from botwidget.qt_ui import face
        QApplication.instance() or QApplication([])
        window = face.FaceWindow("t", "Test", spot=(300, 400))
        window._poll_timer.stop()
        self.addCleanup(window.close_face)
        entry = window.bubble._entry
        window.bubble.set_queueing(True, locked=True)
        self.assertFalse(entry.isEnabled())
        self.assertEqual(entry.placeholderText(), SELF_EDIT_NOTE)
        window.bubble.set_queueing(False)
        self.assertTrue(entry.isEnabled())
        self.assertEqual(entry.placeholderText(), "Send a message…")


class UpdateDot(unittest.TestCase):
    def test_a_click_on_the_blue_dot_opens_settings_and_a_click_elsewhere_does_not(self):
        from unittest import mock

        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication

        from botwidget.qt_ui import face
        QApplication.instance() or QApplication([])
        window = face.FaceWindow("t", "Test", spot=(300, 400))
        window._poll_timer.stop()
        self.addCleanup(window.close_face)
        window.faces = mock.Mock(code_update=True)
        self.assertTrue(window._on_update_dot(QPoint(5, 5)))
        self.assertFalse(window._on_update_dot(QPoint(50, 50)))
        window._arc_mask_key = None
        window._mask_arc()
        self.assertTrue(window.mask().contains(QPoint(9, 1)), "the arc mask does not cut off the arrow")

        def press(x, y):
            return QMouseEvent(QMouseEvent.MouseButtonPress, QPointF(x, y), QPointF(x, y), Qt.LeftButton,
                               Qt.LeftButton, Qt.NoModifier)
        with mock.patch.object(window, "open_menu") as open_menu:
            window.mousePressEvent(press(5, 5))
        open_menu.assert_called_once_with("settings")
        window.faces = mock.Mock(code_update=False)
        self.assertFalse(window._on_update_dot(QPoint(5, 5)), "no dot, no button")
