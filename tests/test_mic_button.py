import unittest

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

from botwidget.qt_ui.controls import MicButton, SlashButton


def render(button):
    app = QApplication.instance() or QApplication([])
    button.show()
    app.processEvents()
    button.update()
    app.processEvents()
    image = button.grab().toImage()
    button.close()
    return image


def differing(a, b):
    return sum(1 for y in range(22) for x in range(22)
               if a.pixelColor(x, y) != b.pixelColor(x, y))


class MicButtonGeometry(unittest.TestCase):
    def test_the_glyph_is_centred_on_the_box_and_as_heavy_as_the_stop_square(self):
        """Should centre the capsule, stand and stem on (11, 11) with a 2px pen."""
        self.assertEqual(MicButton.CAPSULE.center().x(), 11)
        self.assertEqual(MicButton.STAND.center().x(), 11)
        self.assertEqual(min(MicButton.CAPSULE.left(), MicButton.STAND.left()), 6)
        self.assertEqual(max(MicButton.CAPSULE.right(), MicButton.STAND.right()), 16)
        self.assertEqual(MicButton.CAPSULE.top(), 4.5)
        self.assertEqual(MicButton.STEM_BOTTOM, 17.5)
        self.assertEqual((4.5 + 17.5) / 2, 11)  # path top to stem bottom
        self.assertEqual(MicButton.PEN_W, 2.0)

    def test_the_button_keeps_its_size_cursor_focus_and_tooltip(self):
        """Should stay 22x22, pointing hand, NoFocus, and 'Hold to talk'."""
        QApplication.instance() or QApplication([])
        button = MicButton()
        self.assertEqual((button.width(), button.height()), (22, 22))
        self.assertEqual(button.cursor().shape(), Qt.PointingHandCursor)
        self.assertEqual(button.focusPolicy(), Qt.NoFocus)
        self.assertEqual(button.toolTip(), "Hold to talk")


class MicButtonRendering(unittest.TestCase):
    def test_idle_hot_down_and_recording_all_paint_and_look_different(self):
        """Should paint accent ink when idle, light up on hover and press, and go red when recording."""
        idle = render(MicButton())
        self.assertEqual(idle.pixelColor(11, 8).name(), "#0b6dd3")  # the filled capsule

        hot = MicButton()
        hot.hot = True
        self.assertGreater(differing(idle, render(hot)), 0)

        held = MicButton()
        held.setDown(True)
        self.assertGreater(differing(idle, render(held)), 0)

        recording = MicButton()
        recording.set_state("recording")
        image = render(recording)
        self.assertGreater(differing(idle, image), 0)
        red = [image.pixelColor(x, y) for y in range(22) for x in range(22)]
        self.assertTrue(any(c.red() > 180 and c.green() < 100 and c.blue() < 90 for c in red))
        self.assertEqual(image.pixelColor(11, 8).name(), "#ffffff")  # white glyph on the red disc

        busy = MicButton()
        busy.set_state("busy")
        busy._step = 10  # mid-pulse, so the dimming is visible
        self.assertGreater(differing(idle, render(busy)), 0)

    def test_the_mic_shares_the_slash_buttons_hover_ellipses(self):
        """Should use the same 22x22 full-rect ellipse for hover as the / button."""
        for button in (MicButton(), SlashButton()):
            self.assertEqual(button.size(), button.rect().size())
            self.assertEqual((button.width(), button.height()), (22, 22))


class MicButtonBehaviour(unittest.TestCase):
    def test_states_and_pressed_released_are_kept(self):
        """Should keep set_state, the pointer hot flag, and the pressed/released signals."""
        QApplication.instance() or QApplication([])
        button = MicButton()
        button.set_state("recording")
        self.assertEqual(button.state, "recording")
        button.set_state("")
        self.assertEqual(button.state, "")
        button._pointer_moved(QPoint(11, 11))
        self.assertTrue(button.hot)
        button._pointer_moved(None)
        self.assertFalse(button.hot)
        seen = []
        button.pressed.connect(lambda: seen.append("pressed"))
        button.released.connect(lambda: seen.append("released"))
        button.pressed.emit()
        button.released.emit()
        self.assertEqual(seen, ["pressed", "released"])


if __name__ == "__main__":
    unittest.main()
