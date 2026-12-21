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

    def test_controls_come_back_as_data_and_the_walk_is_capped(self):
        rows = [{"role": "AXButton", "name": "OK", "value": "", "x": 1, "y": 2, "width": 3, "height": 4}]
        osa = Osascript(stdout=json.dumps(rows))
        with mock.patch.object(macos_desktop, "wake") as wake:
            self.assertEqual(Macos(osa).controls("Finder", limit=5), rows)
        wake.assert_called_once_with("Finder")
        self.assertIn("depth > 30", osa.calls[0][4], "an Electron window nests its controls far deeper than 10 levels")
        self.assertEqual(json.loads(osa.calls[0][5]), {"app": "Finder", "index": 0, "limit": 5})
        self.assertIn("AXSecureTextField", osa.calls[0][4], "a password field shows no value")
        self.assertIn("AXStaticText", osa.calls[0][4], "a display or status line can be read")
        self.assertIn("Date.now() < stop", osa.calls[0][4], "a huge window gives a partial list, not osascript's 60 s timeout")

    def test_waking_an_app_that_is_not_running_does_nothing(self):
        with mock.patch.object(macos_desktop.subprocess, "run", return_value=SimpleNamespace(stdout="")), \
                mock.patch.object(macos_desktop.time, "sleep") as sleep:
            macos_desktop.wake("Nothing")
        sleep.assert_not_called()

    def test_press_sends_the_name_as_data_and_a_value_only_for_a_field(self):
        osa = Osascript()
        mac = Macos(osa)
        mac.press("Finder", "Save", "AXButton")
        mac.press("Notes", "Title", value="it's $(x)")
        first, second = (json.loads(call[5]) for call in osa.calls)
        self.assertEqual(first, {"app": "Finder", "name": "Save", "role": "AXButton", "index": 0, "value": None})
        self.assertEqual(second["value"], "it's $(x)")
        self.assertNotIn("$(x)", osa.calls[1][4], "text from the model is data, never part of the code")
        with self.assertRaises(control.ControlUnavailable):
            mac.press("Finder", "  ")

    def test_a_missing_or_secret_control_says_what_to_do(self):
        for stderr, word in (("execution error: NOT_FOUND", "list the controls"),
                             ("execution error: SECURE_FIELD", "password")):
            with self.subTest(stderr=stderr), self.assertRaises(control.ControlUnavailable) as caught:
                Macos(Osascript(stderr=stderr, code=1)).press("Finder", "x")
            self.assertIn(word, str(caught.exception))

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
