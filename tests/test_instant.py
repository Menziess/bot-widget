"""One fixed action runs without a model call, through the same approval and refusal list as a model's tool call."""

import shutil
import tempfile
import unittest

from botwidget.system import control
from harness.agent import instant
from harness.agent.agent import LeanAgent
from harness.agent.tools import Tools
from tests.fake_control import Fake
from tests.test_control import _Conn


class Parse(unittest.TestCase):
    def test_exactly_one_fixed_action_is_taken_and_a_sentence_is_not(self):
        for text, want in (("scroll down", ("computer_scroll", {"dx": 0, "dy": -5})),
                           ("Scroll up 3.", ("computer_scroll", {"dx": 0, "dy": 3})),
                           ("scroll omlaag", ("computer_scroll", {"dx": 0, "dy": -5})),
                           ("open Notes", ("computer_open", {"app": "Notes"})),
                           ("open  Google Chrome!", ("computer_open", {"app": "Google Chrome"})),
                           ("press cmd+t", ("computer_key", {"combo": "cmd+t"})),
                           ("druk op enter", ("computer_key", {"combo": "enter"}))):
            with self.subTest(text=text):
                self.assertEqual(instant.parse(text), want)
        for text in ("scroll down the page and tell me what is there", "open the settings page", "open README.md",
                     "open de map", "press the save button", "press cmd+t and then type hello", "hello", "again", ""):
            with self.subTest(text=text):
                self.assertIsNone(instant.parse(text))

    def test_again_repeats_the_last_one_only_when_there_is_one(self):
        last = ("computer_scroll", {"dx": 0, "dy": -5})
        self.assertEqual(instant.parse("again", last), last)
        self.assertEqual(instant.parse("opnieuw", last), last)


class Route(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.backend = Fake()
        previous = control.desktop.backend
        control.bind_backend(self.backend)
        self.addCleanup(control.bind_backend, previous)

        class NoModel:
            def __getattr__(self, name):
                raise AssertionError("an instant action must not call the model")

        self.agent = LeanAgent("Test", NoModel(), folder=self.folder, tools=Tools())
        self.agent.on_connect(_Conn(True))
        self.session = (await self.agent.new_session(cwd=self.folder)).session_id

    async def say(self, text):
        class Block:
            pass
        block = Block()
        block.text = text
        return await self.agent.prompt(self.session, [block])

    async def test_it_asks_first_runs_the_tool_and_answers_without_the_model(self):
        response = await self.say("scroll down 2")
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertEqual(len(self.agent.conn.permission_requests), 1, "the approval still asks")
        self.assertEqual(self.backend.calls, [("scroll", 0, -2)])
        self.assertEqual(self.agent.stores[self.session].messages()[-1]["text"], "Done.")
        await self.say("again")
        self.assertEqual(self.backend.calls, [("scroll", 0, -2), ("scroll", 0, -2)])

    async def test_a_declined_action_does_nothing_and_a_refused_app_says_why(self):
        self.agent.conn = _Conn(False)
        await self.say("press cmd+t")
        self.assertEqual(self.backend.calls, [])
        self.assertNotEqual(self.agent.stores[self.session].messages()[-1]["text"], "Done.")
        self.agent.conn = _Conn(True)
        await self.say("open System Settings")
        self.assertEqual(self.backend.calls, [])
        self.assertIn("refusal list", self.agent.stores[self.session].messages()[-1]["text"])


if __name__ == "__main__":
    unittest.main()
