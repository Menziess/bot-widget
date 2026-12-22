"""The macOS backend, against a stand-in for osascript: what is asked, how the answers read, and what the user is told."""

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from botwidget.system import control, macos_desktop
from botwidget.system.macos_desktop import Macos, explain, parse_combo


class Osascript:
    def __init__(self, stdout="", stderr="", code=0):
        self.calls = []
        self.answer = SimpleNamespace(stdout=stdout, stderr=stderr, returncode=code)

    def __call__(self, argv):
        self.calls.append(argv)
        return self.answer


class Backend(unittest.TestCase):
    def test_an_action_is_a_constant_script_and_its_arguments_are_json(self):
        osa = Osascript()
        Macos(osa).type_text("it's \"quoted\" `x` $(rm -rf /)")
        argv = osa.calls[0]
        self.assertEqual(argv[:4], ["osascript", "-l", "JavaScript", "-e"])
        self.assertEqual(json.loads(argv[5]), {"text": "it's \"quoted\" `x` $(rm -rf /)"})
        self.assertNotIn("rm -rf", argv[4], "text from the model is data, never part of the code")

    def test_each_action_carries_what_it_needs(self):
        osa = Osascript()
        mac = Macos(osa)
        mac.click(10, 20, "right")
        mac.scroll(0, -3)
        mac.drag(1, 2, 3, 4)
        mac.move_window("Chrome", 5, 6, 700, 500)
        mac.key("cmd+shift+a")
        mac.window_state("Chrome", "minimize")
        sent = [json.loads(call[5]) for call in osa.calls]
        self.assertEqual(sent[0], {"x": 10, "y": 20, "button": "right"})
        self.assertEqual(sent[1], {"dx": 0, "dy": -3})
        self.assertEqual(sent[2], {"x": 1, "y": 2, "to_x": 3, "to_y": 4})
        self.assertEqual(sent[3], {"app": "Chrome", "x": 5, "y": 6, "width": 700, "height": 500, "index": 0})
        self.assertEqual(sent[4], {"key": "a", "code": None, "mods": ["command down", "shift down"]})
        self.assertEqual(sent[5], {"app": "Chrome", "state": "minimize", "index": 0})

    def test_maximize_picks_the_screen_the_window_is_on_not_the_first(self):
        osa = Osascript()
        Macos(osa).window_state("Chrome", "maximize")
        self.assertIn("screens.count", osa.calls[0][4])
        self.assertNotIn("objectAtIndex(0), full", osa.calls[0][4])

    def test_windows_come_back_as_data(self):
        listing = [{"app": "Chrome", "frontmost": True, "windows": [{"title": "Tab", "x": 1, "y": 2, "width": 3, "height": 4}]}]
        self.assertEqual(Macos(Osascript(stdout=json.dumps(listing))).windows(), listing)

    def test_punctuation_keys_have_names_and_a_bare_plus_works(self):
        for combo, key in (("+", "+"), ("plus", "+"), ("cmd++", "+"), ("shift+equal", "="), ("cmd+minus", "-")):
            with self.subTest(combo=combo):
                self.assertEqual(macos_desktop.parse_combo(combo)["key"], key)

    def test_a_window_that_is_not_there_is_not_called_a_permission_problem(self):
        self.assertIn("no running app", macos_desktop.explain("System Events got an error: Invalid index. (-1719)"))

    def test_controls_come_from_the_accessibility_api(self):
        rows = [{"role": "AXButton", "name": "OK", "value": "", "x": 1, "y": 2, "width": 3, "height": 4}]
        with mock.patch.object(macos_desktop, "process_id", return_value=42), \
                mock.patch.object(macos_desktop.macos_ax, "locked", return_value=False), \
                mock.patch.object(macos_desktop.macos_ax, "controls", return_value=rows) as read:
            self.assertEqual(Macos(Osascript()).controls("Finder", limit=5), rows)
        read.assert_called_once_with(42, 0, 5)

    def test_an_app_that_is_not_running_is_said_so(self):
        with mock.patch.object(macos_desktop.subprocess, "run", return_value=SimpleNamespace(stdout="")), \
                self.assertRaisesRegex(control.ControlUnavailable, "no running app"):
            macos_desktop.process_id("Nothing")

    def test_press_presses_sets_a_value_and_says_what_is_wrong(self):
        ax = macos_desktop.macos_ax
        mac = Macos(Osascript())
        with mock.patch.object(macos_desktop, "process_id", return_value=42), \
                mock.patch.object(ax, "locked", return_value=False), \
                mock.patch.object(ax, "find", return_value="element") as find, \
                mock.patch.object(ax, "press", return_value=True) as press, \
                mock.patch.object(ax, "set_value", return_value=True) as set_value, \
                mock.patch.object(ax, "is_secret", return_value=False) as secret:
            mac.press("Finder", "Save", "AXButton")
            find.assert_called_once_with(42, "Save", "AXButton", 0)
            press.assert_called_once_with("element")
            mac.press("Notes", "Title", value="it's $(x)")
            set_value.assert_called_once_with("element", "it's $(x)")
            secret.return_value = True
            with self.assertRaisesRegex(control.ControlUnavailable, "password"):
                mac.press("Notes", "Title", value="x")
            find.return_value = None
            with mock.patch.object(ax, "controls", return_value=[{"name": "All Clear", "role": "AXButton"}]), \
                    self.assertRaisesRegex(control.ControlUnavailable, "list the controls.*All Clear"):
                mac.press("Finder", "x")
        with self.assertRaises(control.ControlUnavailable):
            mac.press("Finder", "  ")

    def test_open_menu_raise_and_front_carry_what_they_need(self):
        osa = Osascript(stdout="Notes\n")
        mac = Macos(osa)
        mac.open_app("Notes", "/tmp/a.txt")
        self.assertEqual(osa.calls[0], ["open", "-a", "Notes", "/tmp/a.txt"])
        mac.menu("Notes", "File > Save As...")
        self.assertEqual(json.loads(osa.calls[1][5]), {"app": "Notes", "path": ["File", "Save As..."]})
        mac.window_state("Notes", "raise")
        self.assertEqual(json.loads(osa.calls[2][5])["state"], "raise")
        self.assertEqual(mac.frontmost(), "Notes")
        self.assertEqual(Macos(Osascript(stdout="Notes\tUntitled\n")).front_state(), ("Notes", "Untitled"))
        for bad in ("File", "", " > "):
            with self.subTest(path=bad), self.assertRaises(control.ControlUnavailable):
                mac.menu("Notes", bad)
        with self.assertRaises(control.ControlUnavailable):
            Macos(Osascript(stderr="no such app", code=1)).open_app("Nope")
        with self.assertRaises(control.ControlUnavailable) as caught:
            Macos(Osascript(stderr="execution error: MENU_MISSING", code=1)).menu("Notes", "File > Nope")
        self.assertIn("File > Save As", str(caught.exception))

    def test_a_refusal_tells_the_user_what_to_allow(self):
        for stderr, word in (("execution error: NOT_TRUSTED", "Accessibility"),
                             ("Not authorized to send Apple events to System Events. (-1743)", "Automation"),
                             ("Can't get process \"Nope\". (-1728)", "no running app")):
            with self.subTest(stderr=stderr), self.assertRaises(control.ControlUnavailable) as caught:
                Macos(Osascript(stderr=stderr, code=1)).click(1, 1)
            self.assertIn(word, str(caught.exception))
        self.assertEqual(explain("boom\nwhat happened"), "what happened")

    def test_a_key_is_a_named_key_or_one_character_and_a_modifier_is_known(self):
        self.assertEqual(parse_combo("enter"), {"key": "enter", "code": 36, "mods": []})
        self.assertEqual(parse_combo("ctrl+a")["mods"], ["control down"])
        for bad in ("hyper+a", "ctrl+", "ctrl+ab", ""):
            with self.subTest(combo=bad), self.assertRaises(control.ControlUnavailable):
                parse_combo(bad)

    def test_this_is_the_backend_on_darwin(self):
        self.assertIsInstance(control.make_backend("darwin"), Macos)
        self.assertTrue(macos_desktop.PRELUDE.strip().startswith("ObjC.import"))


if __name__ == "__main__":
    unittest.main()
