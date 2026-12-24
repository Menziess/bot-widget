"""Two Escape presses close together stop a running turn, from any app."""

import ctypes
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from botwidget.qt_ui import faces
from botwidget.system import linux, macos, windows


class DoubleEscape(unittest.TestCase):
    """Should stop only running faces, and only on the second press within the window."""

    def _face(self, running):
        return SimpleNamespace(_turn_running=lambda: running, stop_turn=mock.Mock())

    def test_a_single_press_stops_nothing(self):
        """Should wait for the second press before stopping."""
        face = self._face(True)
        me = SimpleNamespace(faces={"a": face}, _esc_last=0.0)
        faces.Faces.double_escape(me)
        face.stop_turn.emit.assert_not_called()

    def test_the_second_press_stops_running_faces_only(self):
        """Should stop every running face, and leave an idle one alone."""
        busy, idle = self._face(True), self._face(False)
        me = SimpleNamespace(faces={"a": busy, "b": idle}, _esc_last=time.monotonic())
        faces.Faces.double_escape(me)
        busy.stop_turn.emit.assert_called_once_with()
        idle.stop_turn.emit.assert_not_called()
        self.assertEqual(me._esc_last, 0.0, "the pair is spent, so a third press starts a new one")

    def test_presses_far_apart_do_not_stop(self):
        """Should treat a late press as the first of a new pair, not a stop."""
        face = self._face(True)
        me = SimpleNamespace(faces={"a": face}, _esc_last=time.monotonic() - 10)
        faces.Faces.double_escape(me)
        face.stop_turn.emit.assert_not_called()
        faces.Faces.double_escape(me)
        face.stop_turn.emit.assert_called_once_with()


class MacTap(unittest.TestCase):
    """Should call back only on an Escape key-down, and pass the key through."""

    def test_the_tap_calls_back_only_for_escape(self):
        """Should name the callback on Escape, and re-enable a disabled tap."""
        cg = SimpleNamespace(CGEventGetIntegerValueField=lambda _event, _field: macos.ESCAPE_KEY_CODE,
                            CGEventTapEnable=mock.Mock())
        calls = []
        handler, tap_ref = macos._double_escape_handler(lambda: calls.append(1), cg)
        tap_ref[0] = ctypes.c_void_p(99)
        event = ctypes.c_void_p(7)
        self.assertEqual(handler(None, macos.KEY_DOWN, event, None), 7)
        self.assertEqual(calls, [1])
        cg.CGEventGetIntegerValueField = lambda _event, _field: 0
        handler(None, macos.KEY_DOWN, event, None)
        self.assertEqual(calls, [1])
        handler(None, -1, event, None)
        cg.CGEventTapEnable.assert_called_once()
        self.assertEqual(cg.CGEventTapEnable.call_args[0][0].value, 99)
        self.assertTrue(cg.CGEventTapEnable.call_args[0][1])


@unittest.skipUnless(sys.platform == "darwin", "needs the macOS frameworks")
class MacSymbols(unittest.TestCase):
    """Should name only functions macOS has: a fake library accepts any name."""

    def test_every_function_of_the_tap_exists(self):
        """Should look up each one in the real frameworks, without installing a tap."""
        macos._tap_libraries()


class WindowsHook(unittest.TestCase):
    """Should call back only on an Escape key-down, and pass the key through."""

    def test_the_hook_calls_back_only_for_escape(self):
        """Should name the callback on Escape key-down, and pass every key through."""
        calls = []
        user32 = SimpleNamespace(CallNextHookEx=lambda hook, *args: 42)
        hook_ref = [ctypes.c_void_p(5)]
        handler = windows._double_escape_handler(lambda: calls.append(1), user32, hook_ref)
        key = ctypes.c_uint32(windows.VK_ESCAPE)
        self.assertEqual(handler(0, windows.WM_KEYDOWN, ctypes.addressof(key)), 42)
        self.assertEqual(calls, [1])
        other = ctypes.c_uint32(65)
        self.assertEqual(handler(0, windows.WM_KEYDOWN, ctypes.addressof(other)), 42)
        self.assertEqual(handler(0, 0x0101, ctypes.addressof(key)), 42)  # key-up
        self.assertEqual(calls, [1])


class NoGlobalListener(unittest.TestCase):
    """Should say no where a global listener would steal the key or does not exist."""

    def test_linux_has_no_global_listener(self):
        """Should refuse, so the in-bubble stop stays the only one."""
        self.assertFalse(linux.register_double_escape(lambda: None))

    @unittest.skipUnless(sys.platform != "win32", "Windows has a hook")
    def test_windows_hook_is_unavailable_off_windows(self):
        """Should refuse when there is no user32."""
        self.assertFalse(windows.register_double_escape(lambda: None))
