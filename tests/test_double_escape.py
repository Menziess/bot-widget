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

    def setUp(self):
        self._saved = macos._esc_enabled
        macos._esc_enabled = False
        self.addCleanup(setattr, macos, "_esc_enabled", self._saved)

    def test_the_tap_calls_back_only_for_escape(self):
        """Should name the callback on Escape, and re-enable a disabled tap only while a turn runs."""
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
        cg.CGEventTapEnable.assert_not_called()  # no turn: stay off
        macos._esc_enabled = True
        handler(None, -1, event, None)
        cg.CGEventTapEnable.assert_called_once()
        self.assertEqual(cg.CGEventTapEnable.call_args[0][0].value, 99)
        self.assertTrue(cg.CGEventTapEnable.call_args[0][1])

    def test_enable_switches_the_tap(self):
        """Should toggle CGEventTapEnable once registered, and refuse before that."""
        self.assertFalse(macos.set_double_escape_enabled(True))
        cg = SimpleNamespace(CGEventTapEnable=mock.Mock())
        tap = ctypes.c_void_p(3)
        saved = macos._esc_tap
        macos._esc_tap = (cg, tap)
        self.addCleanup(setattr, macos, "_esc_tap", saved)
        self.assertTrue(macos.set_double_escape_enabled(True))
        self.assertTrue(macos._esc_enabled)
        self.assertTrue(macos.set_double_escape_enabled(False))
        self.assertFalse(macos._esc_enabled)
        self.assertEqual(cg.CGEventTapEnable.call_args_list,
                         [mock.call(tap, True), mock.call(tap, False)])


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

    def test_linux_has_nothing_to_switch(self):
        """Should stay off: there is no global listener to switch."""
        self.assertFalse(linux.set_double_escape_enabled(True))
        self.assertFalse(linux.set_double_escape_enabled(False))


class FacesSync(unittest.TestCase):
    """Should switch the tap on for the first running turn and off after the last one ends."""

    def _me(self, running):
        return SimpleNamespace(faces={"a": SimpleNamespace(_turn_running=lambda: running)},
                               double_escape_on=False, _esc_registered=False,
                               double_escape=mock.Mock())

    def test_idle_registers_nothing(self):
        """Should not create a tap when no turn runs."""
        me = self._me(False)
        with mock.patch.object(faces, "register_double_escape") as register, \
                mock.patch.object(faces, "set_double_escape_enabled") as switch:
            faces.Faces.sync_double_escape(me)
        register.assert_not_called()
        switch.assert_not_called()
        self.assertFalse(me.double_escape_on)

    def test_on_at_turn_start_off_after_end(self):
        """Should register once and switch on at start, then off when the turn ends."""
        me = self._me(True)
        with mock.patch.object(faces, "register_double_escape", return_value=True) as register, \
                mock.patch.object(faces, "set_double_escape_enabled", return_value=True) as switch:
            faces.Faces.sync_double_escape(me)
        register.assert_called_once()
        switch.assert_called_once_with(True)
        self.assertTrue(me.double_escape_on)
        me.faces["a"] = SimpleNamespace(_turn_running=lambda: False)
        with mock.patch.object(faces, "set_double_escape_enabled", return_value=True) as switch:
            faces.Faces.sync_double_escape(me)
        switch.assert_called_once_with(False)
        self.assertFalse(me.double_escape_on)

    def test_second_bot_keeps_it_on_until_both_end(self):
        """Should stay on while any bot runs, and register only once."""
        me = self._me(True)
        me.faces["b"] = SimpleNamespace(_turn_running=lambda: False)
        with mock.patch.object(faces, "register_double_escape", return_value=True) as register, \
                mock.patch.object(faces, "set_double_escape_enabled", return_value=True) as switch:
            faces.Faces.sync_double_escape(me)  # a runs: on
            me.faces["a"] = SimpleNamespace(_turn_running=lambda: False)
            me.faces["b"] = SimpleNamespace(_turn_running=lambda: True)
            faces.Faces.sync_double_escape(me)  # b runs: still on, no re-register
            me.faces["b"] = SimpleNamespace(_turn_running=lambda: False)
            faces.Faces.sync_double_escape(me)  # both idle: off
        register.assert_called_once()
        self.assertEqual(switch.call_args_list, [mock.call(True), mock.call(False)])

    def test_failed_register_stays_off(self):
        """Should not switch on when registration was refused."""
        me = self._me(True)
        with mock.patch.object(faces, "register_double_escape", return_value=False), \
                mock.patch.object(faces, "set_double_escape_enabled") as switch:
            faces.Faces.sync_double_escape(me)
        switch.assert_not_called()
        self.assertFalse(me.double_escape_on)


class WindowsInstall(unittest.TestCase):
    """Should install the hook only on, and remove it when off."""

    def setUp(self):
        self._saved = (windows._hook_callback, windows._hook_installed, list(windows._hook_refs))
        windows._hook_callback, windows._hook_installed, windows._hook_refs = None, False, []
        self.addCleanup(self._restore)

    def _restore(self):
        windows._hook_callback, windows._hook_installed, windows._hook_refs = self._saved

    def test_register_keeps_hook_off_until_enabled(self):
        """Should store the callback without installing, then install and unhook on switch."""
        unhook = mock.Mock(return_value=True)
        user32 = SimpleNamespace(
            SetWindowsHookExW=lambda *args: ctypes.c_void_p(42),
            CallNextHookEx=lambda *args: 0,
            UnhookWindowsHookEx=unhook)
        with mock.patch.object(windows, "_user32", return_value=user32):
            self.assertTrue(windows.register_double_escape(lambda: None))
            self.assertFalse(windows._hook_installed)
            self.assertTrue(windows.set_double_escape_enabled(True))
            self.assertTrue(windows._hook_installed)
            self.assertTrue(windows.set_double_escape_enabled(True))  # already on: no second hook
            self.assertTrue(windows.set_double_escape_enabled(False))
            self.assertFalse(windows._hook_installed)
        unhook.assert_called_once()
        self.assertEqual(unhook.call_args[0][0].value, 42)
        # A new turn installs it again.
        with mock.patch.object(windows, "_user32", return_value=user32):
            self.assertTrue(windows.set_double_escape_enabled(True))
            self.assertTrue(windows._hook_installed)

    def test_enable_without_register_refuses(self):
        """Should refuse to switch on before a callback was registered."""
        self.assertFalse(windows.set_double_escape_enabled(True))
