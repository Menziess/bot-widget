"""Computer control asks first, then calls one backend."""

import asyncio
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from botwidget.demo_chat import throwaway
from botwidget.system import control
from harness.agent.agent import LeanAgent
from harness.agent.store import SessionStore
from harness.agent.tools import ToolError, Tools
from tests.fake_control import Fake


class _ChoiceConn:
    """Answers a permission request with one option id, and records the request."""

    def __init__(self, choice):
        self.choice = choice
        self.permission_requests = []

    async def session_update(self, session_id, update):
        pass

    async def request_permission(self, **kwargs):
        self.permission_requests.append(kwargs)

        class Outcome:
            outcome = "selected"
            option_id = self.choice

        class Response:
            outcome = Outcome()

        return Response()


class _Conn:
    def __init__(self, allow):
        self.allow = allow
        self.permission_requests = []

    async def session_update(self, session_id, update):
        pass

    async def request_permission(self, **kwargs):
        self.permission_requests.append(kwargs)

        class Outcome:
            outcome = "selected" if self.allow else "cancelled"
            option_id = "allow" if self.allow else "decline"

        class Response:
            outcome = Outcome()

        return Response()


class FakeBackend(unittest.TestCase):
    def test_a_fake_records_each_action(self):
        """Should record click, scroll, type, key, drag and a window move."""
        backend = Fake()
        moved = []
        desk = control.Desktop(backend, mover=lambda x, y: moved.append((x, y)))
        for action, arguments in (
            ("click", {"x": 1, "y": 2, "button": "left"}),
            ("scroll", {"dx": 0, "dy": -1}),
            ("type_text", {"text": "hi"}),
            ("key", {"combo": "ctrl+a"}),
            ("drag", {"x": 1, "y": 2, "to_x": 3, "to_y": 4}),
            ("move_window", {"x": 9, "y": 8}),
        ):
            self.assertEqual(control.perform(desk, action, arguments, approved=True), "ok")
        self.assertEqual(backend.calls, [
            ("click", 1, 2, "left"),
            ("scroll", 0, -1),
            ("type_text", "hi"),
            ("key", "ctrl+a"),
            ("drag", 1, 2, 3, 4),
        ])
        self.assertEqual(moved, [(9, 8)])

    def test_an_edge_move_uses_the_screen(self):
        """Should place the window on the named screen edge."""
        moved = []
        desk = control.Desktop(Fake(), mover=lambda x, y: moved.append((x, y)),
                               screen=(100, 80), size=(10, 10))
        control.perform(desk, "move_window", {"edge": "right"}, approved=True)
        self.assertEqual(moved, [(90, 35)])


class TimingPerAction(unittest.TestCase):
    def test_should_log_each_action_and_time_from_request_to_first(self):
        """Should log duration per action, and request-to-action only for the first after a request."""
        timings = []
        desk = control.Desktop(Fake(), timings=timings)
        desk.dispatch("click", {"x": 1, "y": 2})
        self.assertEqual(timings[0]["action"], "click")
        self.assertEqual(timings[0]["outcome"], "ok")
        self.assertIsNone(timings[0]["request_to_action_ms"])
        desk.note_request()
        desk.dispatch("key", {"combo": "a"})
        self.assertIsInstance(timings[1]["request_to_action_ms"], int)
        self.assertGreaterEqual(timings[1]["duration_ms"], 0)

    def test_should_log_a_blocked_action_with_the_reason(self):
        """Should log a failed dispatch with its reason and still raise it."""
        timings = []
        backend = Fake()
        def blocked(x, y, button="left"):
            raise control.ControlUnavailable("Wayland needs ydotool")
        backend.click = blocked
        desk = control.Desktop(backend, timings=timings)
        with self.assertRaisesRegex(control.ControlUnavailable, "ydotool"):
            desk.dispatch("click", {"x": 1, "y": 2})
        self.assertEqual(timings[0]["outcome"], "failed")
        self.assertIn("ydotool", timings[0]["error"])

    def test_should_report_a_blocked_wayland_backend_and_its_options(self):
        """Should name ydotool and /dev/uinput as options without installing anything."""
        backend = control.Linux("wayland", which=lambda _name: None, run=lambda argv: None)
        with self.assertRaisesRegex(control.ControlUnavailable, r"ydotool.*uinput"):
            backend.click(1, 2, "left")

    def test_should_probe_linux_read_only(self):
        """Should report session, tools, accessibility view and blockers without spawning input."""
        with tempfile.NamedTemporaryFile() as uinput:
            row = control.measure_linux_input(
                environ={"XDG_SESSION_TYPE": "wayland"},
                which=lambda name: "/usr/bin/wtype" if name == "wtype" else None,
                accessibility=lambda: {"available": True, "reason": "AT-SPI"},
                uinput_path=uinput.name)
        self.assertTrue(row["blocked"])
        self.assertIn("ydotool", row["reason"])
        self.assertEqual(row["view"], "accessibility tree")
        self.assertTrue(row["read_only"])
        self.assertFalse(row["installed"])
        self.assertTrue(any("uinput" in option for option in row["options"]))
        row = control.measure_linux_input(
            environ={"XDG_SESSION_TYPE": "x11"}, which=lambda name: "/usr/bin/xdotool" if name == "xdotool" else None,
            accessibility=lambda: {"available": False, "reason": "no bus"}, uinput_path="/dev/uinput-missing")
        self.assertFalse(row["blocked"])
        self.assertIn("screenshot fallback", row["view"])
        self.assertFalse(row["uinput"]["exists"])


class LockedScreen(unittest.TestCase):
    def test_should_do_nothing_on_a_locked_screen(self):
        backend = Fake()
        backend.locked = lambda: True
        desk = control.Desktop(backend)
        for action in ("key", "click", "press", "open_app"):
            with self.subTest(action=action), self.assertRaisesRegex(control.ControlUnavailable, "locked"):
                desk.dispatch(action, {"combo": "a", "app": "TextEdit", "names": ["x"]})
        self.assertEqual(backend.calls, [])


class PressInOneStep(unittest.TestCase):
    def test_should_press_a_sequence_and_say_what_was_done_before_a_miss(self):
        backend = Fake()
        desk = control.Desktop(backend)
        desk.dispatch("press", {"app": "Calculator", "names": ["1", "Add", "2"]})
        self.assertEqual([call[2] for call in backend.calls], ["1", "Add", "2"])

        def press(app, name, role="", value=None):
            if name == "nope":
                raise control.ControlUnavailable("no control")

        backend.press = press
        with self.assertRaisesRegex(control.ControlUnavailable, "no control. Already pressed: 1"):
            desk.dispatch("press", {"app": "Calculator", "names": ["1", "nope"]})


class OutOfTheUsersWay(unittest.TestCase):
    def test_should_do_nothing_while_the_user_types_or_another_app_is_in_front(self):
        backend = Fake()
        backend.front = "Code"
        desk = control.Desktop(backend)
        with self.assertRaisesRegex(control.ControlUnavailable, "Code is in front"):
            desk.dispatch("key", {"combo": "a", "app": "Calculator"})
        backend.idle_seconds = lambda: 0.0
        with mock.patch.object(control, "YIELD_WAIT_S", 0), \
                self.assertRaisesRegex(control.ControlUnavailable, "user is using"):
            desk.dispatch("key", {"combo": "a", "app": "Code"})
        self.assertEqual(backend.calls, [])

    def test_should_not_click_outside_the_app(self):
        backend = Fake()
        backend.front = "Calculator"
        backend.windows = lambda: [{"app": "Calculator", "windows": [{"x": 700, "y": 500, "width": 200, "height": 400}]}]
        desk = control.Desktop(backend)
        with self.assertRaisesRegex(control.ControlUnavailable, "x 700 to 900, y 500 to 900"):
            desk.dispatch("click", {"x": 272, "y": 855, "app": "Calculator"})
        desk.dispatch("click", {"x": 800, "y": 600, "app": "Calculator"})
        self.assertEqual(backend.calls, [("click", 800, 600, "left")])

    def test_should_tell_the_model_why_it_was_refused(self):
        backend = Fake()
        backend.front = "Code"
        previous = control.desktop.backend
        control.bind_backend(backend)
        self.addCleanup(control.bind_backend, previous)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        agent = LeanAgent("Test", object(), folder=folder, tools=Tools())
        agent.conn = _Conn(True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        call = {"id": "c1", "function": {"name": "computer_key",
                                         "arguments": json.dumps({"combo": "1", "app": "Calculator"})}}
        self.assertIn("Code is in front", asyncio.run(agent._use_tool("s", store, call)))

    def test_should_not_take_its_own_input_for_the_users(self):
        backend = Fake()
        backend.idle_seconds = lambda: 0.4
        desk = control.Desktop(backend)
        desk.acted = time.monotonic() - 0.4
        desk.dispatch("key", {"combo": "a"})
        self.assertEqual(backend.calls, [("key", "a")])


class Approval(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.backend = Fake()
        self.previous = control.desktop.backend
        control.bind_backend(self.backend)
        self.addCleanup(control.bind_backend, self.previous)
        self.tools = Tools()
        self.agent = LeanAgent("Test", object(), folder=self.folder, tools=self.tools)
        self.store = SessionStore(self.folder)
        self.addCleanup(self.store.close)

    def test_every_computer_tool_asks(self):
        """Should mark pointer, keyboard and window moves as writes."""
        names = (
            "computer_click", "computer_scroll", "computer_type", "computer_key",
            "computer_drag", "computer_window", "computer_press",
            "computer_open", "computer_menu",
        )
        for name in names:
            tool = self.tools.find(name)
            self.assertIsNotNone(tool, name)
            self.assertTrue(tool.writes, name)

    def test_a_denial_does_not_call_the_backend(self):
        """Should leave the backend untouched when perform is not approved."""
        desk = control.Desktop(self.backend, mover=lambda x, y: self.backend.calls.append(("move", x, y)))
        for action in ("click", "scroll", "type_text", "key", "drag", "move_window"):
            self.assertEqual(control.perform(desk, action, {"x": 1, "y": 2, "text": "a", "combo": "a",
                                                            "to_x": 3, "to_y": 4, "dx": 1, "dy": 1},
                                             approved=False), "declined")
        self.assertEqual(self.backend.calls, [])

    async def _call(self, name, arguments, allow):
        self.agent.conn = _Conn(allow)
        call = {"id": "c1", "function": {"name": name, "arguments": json.dumps(arguments)}}
        return await self.agent._use_tool("s", self.store, call)

    async def test_the_bubble_decline_does_not_call_the_backend(self):
        """Should decline in the existing approval bubble and skip the backend."""
        result = await self._call("computer_click", {"x": 3, "y": 4, "button": "left"}, allow=False)
        self.assertIn("declined", result)
        self.assertEqual(self.backend.calls, [])
        options = self.agent.conn.permission_requests[0]["options"]
        self.assertEqual([(option.option_id, option.name) for option in options],
                         [("allow", "Allow"), ("allow_always", "Session"), ("decline", "Decline")])

    async def test_silence_is_reported_as_no_answer_and_not_as_a_refusal(self):
        class Silent(_Conn):
            async def request_permission(self, **kwargs):
                response = await super().request_permission(**kwargs)
                response.field_meta = {"timeout": True}
                return response

        self.agent.conn = Silent(False)
        call = {"id": "c1", "function": {"name": "computer_click",
                "arguments": json.dumps({"x": 3, "y": 4, "button": "left"})}}
        result = await self.agent._use_tool("s", self.store, call)
        self.assertIn("not a refusal", result)
        self.assertNotIn("declined", result)
        self.assertEqual(self.backend.calls, [])

    async def test_the_bubble_accept_calls_the_backend(self):
        """Should call the backend after Accept."""
        result = await self._call("computer_click", {"x": 3, "y": 4, "button": "right"}, allow=True)
        self.assertIn("ok", result)
        self.assertEqual(self.backend.calls, [("click", 3, 4, "right")])

    async def test_press_asks_first_and_reaches_the_backend_only_after_accept(self):
        """Should press a control by name only after Accept, and say so where the desktop cannot."""
        arguments = {"app": "Finder", "names": ["Save"], "role": "AXButton"}
        await self._call("computer_press", arguments, allow=False)
        self.assertEqual(self.backend.calls, [])
        self.assertIn("ok", await self._call("computer_press", arguments, allow=True))
        self.assertEqual(self.backend.calls, [("press", "Finder", "Save", "AXButton", None)])
        desk = control.Desktop(object())
        with self.assertRaises(control.ControlUnavailable):
            desk.dispatch("press", arguments)

    async def test_open_and_menu_ask_first_and_reach_the_backend_after_accept(self):
        await self._call("computer_open", {"app": "Notes"}, allow=False)
        self.assertEqual(self.backend.calls, [])
        await self._call("computer_open", {"app": "Notes", "path": "/tmp/a.txt"}, allow=True)
        await self._call("computer_menu", {"app": "Notes", "path": "File > Save"}, allow=True)
        self.assertEqual(self.backend.calls, [("open_app", "Notes", "/tmp/a.txt"), ("menu", "Notes", "File > Save")])

    async def test_a_refused_app_never_reaches_the_backend_whatever_the_tool(self):
        """Should stop press, menu, open, window and a pointer action on a refused app in the one shared place."""
        for name, arguments in (("computer_press", {"app": "keychain access", "names": ["x"]}),
                                ("computer_menu", {"app": "1Password", "path": "File > Lock"}),
                                ("computer_open", {"app": "System Settings"}),
                                ("computer_window", {"app": "Passwords", "state": "raise"})):
            with self.subTest(tool=name):
                self.assertIn("refusal list", await self._call(name, arguments, allow=True))
        self.assertEqual(self.agent.conn.permission_requests, [], "a refused app is not even asked about")
        self.backend.front = "Bitwarden"
        self.assertIn("refusal list", await self._call("computer_click", {"x": 1, "y": 2}, allow=True))
        self.assertEqual(self.backend.calls, [])
        self.backend.front = "Notes"
        self.assertIn("ok", await self._call("computer_click", {"x": 1, "y": 2}, allow=True))
        self.assertIn("(in Notes)", self.agent.conn.permission_requests[0]["tool_call"].title,
                      "the question names the app a click or key will land on")

    def test_the_owner_list_replaces_the_default_and_the_bot_cannot_edit_it(self):

        from botwidget.config import SETTING_KEYS
        self.assertNotIn("computer_refuse_apps", SETTING_KEYS)
        self.assertNotIn("computer_allow_apps", SETTING_KEYS)
        with mock.patch("botwidget.config.widget_config", return_value={"computer_refuse_apps": ["Mail"]}):
            self.assertRaises(control.ControlUnavailable, control.check_app, "mail")
            control.check_app("Keychain Access")
        with mock.patch("botwidget.config.widget_config", return_value={}):
            self.assertRaises(control.ControlUnavailable, control.check_app, "Keychain Access")

    async def test_an_allow_list_confines_the_bot_and_an_action_reports_what_is_in_front(self):
        self.backend.front = "Notes"
        with mock.patch("botwidget.config.widget_config", return_value={"computer_allow_apps": ["notes"]}):
            self.assertIn("allow list", await self._call("computer_open", {"app": "Mail"}, allow=True))
            self.assertIn("allow list", await self._call("computer_press", {"app": "Mail", "names": ["x"]}, allow=True))
            self.assertEqual(self.backend.calls, [])
            said = await self._call("computer_press", {"app": "Notes", "names": ["New Note"]}, allow=True)
        self.assertIn("In front now: Notes, window 'Title'", said, "the answer says what is in front after the action")
        self.assertEqual(len(self.backend.calls), 1)
        with mock.patch("botwidget.config.widget_config", return_value={"computer_allow_apps": ["notes"],
                                                                         "computer_refuse_apps": ["Notes"]}):
            self.assertRaises(control.ControlUnavailable, control.check_app, "Notes")

    def test_the_bot_is_told_why_a_computer_or_browser_action_failed(self):
        from harness.agent.agent import _failure_description
        for message, word in (("no control with that role and name in that window; list the controls of the app first",
                               "list the controls"),
                              ("that is a password field; the user types it, never the bot", "never you"),
                              ("no link or button with the text 'x' on that page", "exact text"),
                              ("no such menu item; write the path", "menu item"),
                              ("click needs text: the visible text of the link or button", "fill needs text")):
            with self.subTest(message=message):
                self.assertIn(word, _failure_description("computer_press", message))

    async def test_an_accepted_move_puts_the_window_of_that_app_there(self):
        """Should move the window of another app only after Accept."""
        result = await self._call("computer_window", {"app": "Chrome", "state": "move", "x": 15, "y": 25, "width": 800, "height": 600},
                                  allow=True)
        self.assertIn("ok", result)
        self.assertEqual(self.backend.calls, [("move_window", "Chrome", 15, 25, 800, 600)])
        self.backend.calls.clear()
        await self._call("computer_window", {"app": "Chrome", "state": "move", "x": 1, "y": 1}, allow=False)
        self.assertEqual(self.backend.calls, [])

    async def test_computer_window_offers_always_for_that_app_and_that_state(self):
        """Should remember one app and one window action, and still ask for a click."""
        self.agent.conn = _ChoiceConn("allow_always")
        call = {"id": "c1", "function": {"name": "computer_window",
                "arguments": json.dumps({"app": "Firefox", "state": "maximize"})}}
        result = await self.agent._use_tool("s", self.store, call)
        self.assertIn("ok", result)
        options = self.agent.conn.permission_requests[0]["options"]
        self.assertEqual([option.option_id for option in options], ["allow", "allow_always", "decline"])
        self.assertIn("computer_window Firefox maximize", options[1].name)
        self.backend.calls.clear()
        self.agent.conn.permission_requests.clear()
        again = await self.agent._use_tool("s", self.store, call)
        self.assertIn("ok", again)
        self.assertEqual(self.agent.conn.permission_requests, [])
        self.assertEqual(self.backend.calls, [("window_state", "Firefox", "maximize")])
        self.agent.conn.choice = "allow"
        other = {"id": "c2", "function": {"name": "computer_window",
                 "arguments": json.dumps({"app": "Firefox", "state": "minimize"})}}
        await self.agent._use_tool("s", self.store, other)
        self.assertEqual(len(self.agent.conn.permission_requests), 1)
        click = {"id": "c3", "function": {"name": "computer_click",
                 "arguments": json.dumps({"x": 3, "y": 4, "button": "left"})}}
        self.agent.conn.permission_requests.clear()
        await self.agent._use_tool("s", self.store, click)
        self.assertEqual([(option.option_id, option.name) for option in self.agent.conn.permission_requests[0]["options"]],
                         [("allow", "Allow"), ("allow_always", "Session"), ("decline", "Decline")])

    async def test_session_covers_a_tool_until_an_hour_passes_without_it(self):

        from harness.agent import workspace
        self.agent.rules.allow_for_session("computer_click")
        self.assertTrue(self.agent.rules.decide(["computer_click"], session=False))
        later = workspace.time.monotonic() + workspace.SESSION_IDLE_S - 1
        with mock.patch.object(workspace.time, "monotonic", return_value=later):
            self.assertTrue(self.agent.rules.decide(["computer_click"], session=False), "use renews it")
        with mock.patch.object(workspace.time, "monotonic", return_value=later + workspace.SESSION_IDLE_S + 1):
            self.assertIsNone(self.agent.rules.decide(["computer_click"], session=False))

    async def test_an_accepted_window_state_reaches_the_backend_and_a_decline_does_not(self):
        result = await self._call("computer_window", {"app": "Chrome", "state": "minimize"}, allow=True)
        self.assertIn("ok", result)
        self.assertEqual(self.backend.calls, [("window_state", "Chrome", "minimize")])
        self.backend.calls.clear()
        await self._call("computer_window", {"app": "Chrome", "state": "maximize"}, allow=False)
        self.assertEqual(self.backend.calls, [])


class Platforms(unittest.TestCase):
    def test_windows_is_not_implemented(self):
        """Should refuse Windows with a clear not-implemented result."""
        backend = control.make_backend("win32")
        for name in ("click", "scroll", "type_text", "key", "drag"):
            with self.assertRaises(control.ControlUnavailable) as caught:
                getattr(backend, name)(0, 0) if name == "scroll" else (
                    backend.click(0, 0, "left") if name == "click"
                    else backend.type_text("a") if name == "type_text"
                    else backend.key("a") if name == "key"
                    else backend.drag(0, 0, 1, 1))
            self.assertIn("not implemented", str(caught.exception).lower())
            self.assertIn("Windows", str(caught.exception))

    def test_a_backend_without_window_moves_says_so(self):
        desk = control.Desktop(control.make_backend("win32"))
        with self.assertRaises(control.ControlUnavailable) as caught:
            control.perform(desk, "move_app_window", {"app": "x", "x": 1, "y": 1}, approved=True)
        self.assertIn("not available", str(caught.exception))

    def test_a_backend_without_window_states_says_so(self):
        desk = control.Desktop(control.make_backend("win32"))
        with self.assertRaises(control.ControlUnavailable) as caught:
            control.perform(desk, "window_state", {"app": "x", "state": "minimize"}, approved=True)
        self.assertIn("not available", str(caught.exception))

    def test_this_session_is_wayland_or_x11(self):
        """Should read XDG_SESSION_TYPE, then Wayland, then X11."""
        self.assertEqual(control.session_type({"XDG_SESSION_TYPE": "wayland"}), "wayland")
        self.assertEqual(control.session_type({"WAYLAND_DISPLAY": "wayland-0"}), "wayland")
        self.assertEqual(control.session_type({"DISPLAY": ":0"}), "x11")

    def test_a_missing_linux_tool_does_not_run(self):
        """Should name the package and spawn nothing when the tool is absent."""
        spawned = []
        backend = control.Linux("wayland", which=lambda _name: None, run=lambda argv: spawned.append(argv))
        with self.assertRaises(control.ControlUnavailable) as caught:
            backend.click(1, 2, "left")
        self.assertIn("ydotool", str(caught.exception))
        self.assertEqual(spawned, [])
        self.assertIn("ydotool", control.CONSENT["packages"])
        self.assertFalse(control.CONSENT["built"])

    def test_x11_calls_xdotool_without_a_shell(self):
        """Should pass xdotool an argument list."""
        spawned = []

        class Done:
            returncode = 0
            stderr = ""

        backend = control.Linux("x11", which=lambda name: "/usr/bin/xdotool" if name == "xdotool" else None,
                                run=lambda argv: spawned.append(argv) or Done())
        backend.click(4, 5, "left")
        backend.type_text("ab")
        self.assertEqual(spawned[0][:3], ["/usr/bin/xdotool", "mousemove", "4"])
        self.assertEqual(spawned[1][:2], ["/usr/bin/xdotool", "type"])
        self.assertNotIn("shell", spawned[0])

    def test_linux_names_the_window_in_front_and_opens_a_program_by_name(self):
        """Should read the front window through xdotool and start a program detached, so the refusal list and the
        app on the question work on Linux too."""
        calls = []

        class Done:
            returncode = 0
            stdout = "Firefox\n"

        backend = control.Linux("x11", which=lambda name: f"/usr/bin/{name}" if name != "nothing" else None,
                                run=lambda argv: calls.append(argv) or Done())
        self.assertEqual(backend.frontmost(), "Firefox")
        self.assertEqual(calls[0], ["/usr/bin/xdotool", "getwindowfocus", "getwindowclassname"])
        with mock.patch.object(control.subprocess, "Popen") as popen:
            backend.open_app("Google Chrome", "https://example.com")
            backend.open_app("nothing", "/tmp/a.txt")
        self.assertEqual(popen.call_args_list[0].args[0], ["/usr/bin/google-chrome", "https://example.com"])
        self.assertEqual(popen.call_args_list[1].args[0], ["/usr/bin/xdg-open", "/tmp/a.txt"])
        with self.assertRaises(control.ControlUnavailable):
            backend.open_app("nothing")

    def test_a_tool_turns_an_unavailable_backend_into_text(self):
        """Should return the not-implemented reason as a tool error."""
        control.bind_backend(control.make_backend("win32"))
        self.addCleanup(control.bind_backend, self.backend if hasattr(self, "backend") else control.make_backend())
        tool = Tools().find("computer_type")
        with self.assertRaises(ToolError) as caught:
            tool.run({"text": "hi"})
        self.assertIn("not implemented", str(caught.exception).lower())


class DemoControl(unittest.TestCase):
    def test_the_tick_needs_the_position_and_the_text(self):
        """Should tick only when the window sits where asked and holds the text."""
        from botwidget.demo_check import Board, control_outcome
        board = Board()
        board.consider("computer", control_outcome(True, "demo-key", "demo-key"))
        self.assertTrue(board.ticked("computer"))
        board.consider("computer", control_outcome(True, "other", "demo-key"))
        self.assertFalse(board.ticked("computer"))
        board.consider("computer", control_outcome(False, "demo-key", "demo-key"))
        self.assertFalse(board.ticked("computer"))

    def test_the_throwaway_window_lands_the_text(self):
        """Should move a window this test owns and type into it."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        evidence = throwaway(text="demo-key", x=40, y=30)
        self.assertTrue(evidence["ok"], evidence)
        self.assertEqual(evidence["detail"], "landed")
