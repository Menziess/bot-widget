"""The window keeps one size while the bubble grows, so no unpainted part of it shows.

Offscreen Qt only: no display and no network.
"""

from tests import test_right_click_settings


class GrowingBubble(test_right_click_settings.RightClickOnlySettings.__bases__[0]):
    setUpClass = classmethod(test_right_click_settings.RightClickOnlySettings.setUpClass.__func__)
    setUp = test_right_click_settings.RightClickOnlySettings.setUp
    _close = test_right_click_settings.RightClickOnlySettings._close

    def _windows_while_growing(self):
        bubble = self.window.bubble
        self.assertIsNotNone(bubble._growth)
        bubble._slide.stop()
        seen = set()
        for progress in (0.0, 0.3, 0.6, 0.9, 1.0):
            bubble._growth_step(progress)
            self.assertTrue(bubble.geometry().contains(bubble.card()))
            seen.add(bubble.geometry().getRect())
        bubble._growth_done()
        bubble._release_hold()  # a real pointer that happens to be on it keeps the old area, rightly
        self.assertEqual(bubble.geometry(), bubble.card())
        return seen

    def test_should_keep_one_window_size_from_opening_and_while_an_open_bubble_grows(self):
        self.window.open_menu("settings")
        self.assertEqual(len(self._windows_while_growing()), 1)
        self.window.open_menu("bots")
        self.assertEqual(len(self._windows_while_growing()), 1)
