"""The small router names a route without a second model, and a wrong route falls back to main."""

import json
import os
import shutil
import tempfile
import unittest

from botwidget.system import control
from harness.agent import router
from harness.agent.agent import LeanAgent
from harness.agent.tools import Tools
from harness.benchmark import ScriptModel
from harness.latency import measure
from tests.fake_control import Fake
from tests.test_control import _Conn


class Classify(unittest.TestCase):
    def test_routes_by_cue(self):
        """Should route a greeting directly, a file lookup to tools, and an app action to computer."""
        self.assertEqual(router.classify("Hello"), "direct")
        self.assertEqual(router.classify("Read data.txt and tell me the code."), "tools")
        self.assertEqual(router.classify("Open Notes"), "computer")
        self.assertEqual(router.classify("What is the capital of France?"), "direct")

    def test_mixed_or_long_goes_to_main(self):
        """Should fall back to main when cues mix or the request is long."""
        self.assertEqual(router.classify("Open Notes and read data.txt"), "main")
        self.assertEqual(router.classify("This is a much longer request that mixes a question and a request to run things"), "main")
        self.assertEqual(router.classify(""), "main")

    def test_a_wrong_classifier_label_falls_back(self):
        """Should not let a direct label hide a tool or computer request."""
        self.assertEqual(router.classify("Read data.txt", lambda _text: "direct"), "main")
        self.assertEqual(router.classify("Open Notes", lambda _text: "tools"), "main")
        self.assertEqual(router.classify("Hello", lambda _text: "nonsense"), "main")

    def test_a_classifier_that_raises_falls_back(self):
        """Should route to main when the classifier raises."""
        def boom(_text):
            raise RuntimeError("no classifier")
        self.assertEqual(router.classify("Hello", boom), "main")

    def test_first_reply_only_for_work_routes(self):
        """Should give a short first reply for tools and computer, none otherwise."""
        self.assertTrue(router.first_reply("tools"))
        self.assertTrue(router.first_reply("computer"))
        self.assertEqual(router.first_reply("direct"), "")
        self.assertEqual(router.first_reply("main"), "")


def _usage(folder):
    with open(os.path.join(folder, "usage.jsonl")) as fh:
        return json.loads([line for line in fh if line.strip()][-1])


class RoutedAgent(unittest.IsolatedAsyncioTestCase):
    async def _say(self, agent, session, text):
        class Block:
            pass
        block = Block()
        block.text = text
        return await agent.prompt(session, [block])

    async def test_routed_lookup_reaches_the_same_result(self):
        """Should answer with the tool result and log the tools route and first action."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(folder, "data.txt"), "w") as fh:
            fh.write("CORAL-TREE-19\n")

        def tool_step(stop):
            yield ("tool_calls", [{"id": "t1", "function": {"name": "read_file",
                             "arguments": json.dumps({"path": os.path.join(folder, "data.txt")})}}])
            yield ("usage", {"prompt_tokens": 20, "completion_tokens": 5})

        model = ScriptModel([tool_step, [("text", "The file says CORAL-TREE-19."),
                                         ("usage", {"prompt_tokens": 25, "completion_tokens": 8})]])
        model.reply = type("Reply", (), {"close": lambda self: None})()
        agent = LeanAgent("Test", model, folder=folder, tools=Tools("", workspace=folder))
        agent.on_connect(_Conn(True))
        session = (await agent.new_session(cwd=folder)).session_id
        await self._say(agent, session, "Read data.txt and tell me the code.")
        self.assertIn("CORAL-TREE-19", agent.stores[session].messages()[-1]["text"])
        usage = _usage(folder)
        self.assertEqual(usage["route"], "tools")
        self.assertGreater(usage["first_action_ms"], 0)

    async def test_wrong_route_still_reaches_the_main_model(self):
        """Should fall back to main when the classifier says direct for a lookup."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(folder, "data.txt"), "w") as fh:
            fh.write("CORAL-TREE-19\n")

        def tool_step(stop):
            yield ("tool_calls", [{"id": "t1", "function": {"name": "read_file",
                             "arguments": json.dumps({"path": os.path.join(folder, "data.txt")})}}])
            yield ("usage", {"prompt_tokens": 20, "completion_tokens": 5})

        model = ScriptModel([tool_step, [("text", "The file says CORAL-TREE-19."),
                                         ("usage", {"prompt_tokens": 25, "completion_tokens": 8})]])
        model.reply = type("Reply", (), {"close": lambda self: None})()
        agent = LeanAgent("Test", model, folder=folder, tools=Tools("", workspace=folder))
        agent.router_classifier = lambda _text: "direct"  # wrong for this request
        agent.on_connect(_Conn(True))
        session = (await agent.new_session(cwd=folder)).session_id
        await self._say(agent, session, "Read data.txt and tell me the code.")
        self.assertIn("CORAL-TREE-19", agent.stores[session].messages()[-1]["text"])
        self.assertEqual(_usage(folder)["route"], "main")


class LatencyBaseline(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_requests_are_logged_with_first_times(self):
        """Should log first visible and first action times for chat, lookup, and computer."""
        backend = Fake()
        previous = control.desktop.backend
        control.bind_backend(backend)
        self.addCleanup(control.bind_backend, previous)

        def make_model(request_id):
            if request_id == "computer":
                class NoModel:
                    def __getattr__(self, name):
                        raise AssertionError("an instant action must not call the model")
                return NoModel()
            if request_id == "chat":
                return ScriptModel([[("text", "The capital of France is Paris."),
                                     ("usage", {"prompt_tokens": 10, "completion_tokens": 8})]])
            def tool_step(stop):
                yield ("tool_calls", [{"id": "t1", "function": {"name": "read_file",
                                 "arguments": json.dumps({"path": "data.txt"})}}])
                yield ("usage", {"prompt_tokens": 20, "completion_tokens": 5})
            model = ScriptModel([tool_step, [("text", "The file says CORAL-TREE-19."),
                                              ("usage", {"prompt_tokens": 25, "completion_tokens": 8})]])
            model.reply = type("Reply", (), {"close": lambda self: None})()
            return model

        report = await measure(make_model)
        rows = {row["id"]: row for row in report["requests"]}
        self.assertEqual(set(rows), {"chat", "lookup", "computer"})
        self.assertTrue(all(row["ok"] for row in rows.values()), rows)
        self.assertEqual(rows["computer"]["route"], "computer")
        self.assertGreaterEqual(rows["computer"]["first_action_ms"], 0)
        self.assertIn("gpu_free_mib", report)


if __name__ == "__main__":
    unittest.main()
