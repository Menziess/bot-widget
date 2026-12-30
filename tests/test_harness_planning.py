"""HARNESS_PLANNING_INTERVAL: a planning line every N tool steps, with a stored one-line plan."""

import json
import os
import shutil
import tempfile
import unittest

from acp.schema import TextContentBlock

from harness.agent import agent as agent_module
from harness.agent.agent import LeanAgent
from harness.agent.context import build_prefix
from harness.agent.tools import Tool
from tests.answers import on_screen
from tests.test_h7_diffs import ScriptModel, _Conn

PLAN = "Next: finish the remaining pings."


def _call(i, **args):
    return {"id": f"c{i}", "type": "function", "function": {"name": "ping", "arguments": json.dumps(args)}}


class PlanningModel(ScriptModel):
    def __init__(self, scripts):
        super().__init__(scripts)
        self.seen = []  # one copy of the messages per stream request
        self.complete_calls = 0

    def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
        self.seen.append([dict(m) for m in messages])
        yield from super().stream(messages, tools, stop, opened, tool)

    def complete(self, messages):
        self.complete_calls += 1
        return PLAN


def _planning_lines(messages):
    return [m.get("content", "") for m in messages
            if m.get("role") == "system" and "steps remaining" in m.get("content", "")]


class Planning(unittest.IsolatedAsyncioTestCase):
    async def _run(self, scripts, **env):
        for key, value in env.items():
            os.environ[key] = value
            self.addCleanup(os.environ.pop, key, None)
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = PlanningModel(scripts)
        agent = LeanAgent("st", model, folder=folder)
        conn = _Conn()
        agent.on_connect(conn)
        self.pings = []
        agent.tools.add(Tool("ping", "x", {"type": "object", "properties": {"n": {"type": "integer"}}},
                             lambda a: self.pings.append(a) or "pong"))
        opened = await agent.new_session(cwd=folder)
        await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="go")])
        store = agent.stores[opened.session_id]
        return agent, model, store, on_screen(u for _s, u in conn.updates)

    def test_default_is_off(self):
        self.assertEqual(agent_module.PLANNING_INTERVAL, 0)

    async def test_interval_three_plans_after_steps_three_and_six(self):
        scripts = [[("tool_calls", [_call(i, n=i)]), ("finish", "tool_calls")] for i in range(9)]
        scripts.append([("text", "all done"), ("finish", "stop")])
        _agent, model, store, text = await self._run(scripts, HARNESS_PLANNING_INTERVAL="3")
        self.assertEqual(len(self.pings), 9)
        self.assertIn("all done", text)
        self.assertEqual(model.complete_calls, 3, "one plan call after steps 3, 6 and 9")
        self.assertEqual(store.get("plan"), PLAN)
        # The request after step 3 (seen[3]) and after step 6 (seen[6]) carry the hint.
        self.assertTrue(_planning_lines(model.seen[3]), model.seen[3])
        self.assertIn("you have 197 steps remaining", _planning_lines(model.seen[3])[0])
        self.assertIn(PLAN, _planning_lines(model.seen[3])[0])
        self.assertTrue(_planning_lines(model.seen[6]), model.seen[6])
        self.assertTrue(any("you have 194 steps remaining" in line for line in _planning_lines(model.seen[6])))
        # No planning line before the first checkpoint.
        self.assertEqual(_planning_lines(model.seen[0]), [])
        self.assertEqual(_planning_lines(model.seen[2]), [])
        # The final request contains the latest planning line.
        self.assertTrue(_planning_lines(model.seen[-1]))
        self.assertIn(PLAN, _planning_lines(model.seen[-1])[0])
        # The stored plan rides in the pinned prefix next to the facts.
        prefix = build_prefix(store, "st")
        self.assertIn("Current plan:\n" + PLAN, [m.get("text", "") for m in prefix])

    async def test_interval_zero_adds_nothing(self):
        scripts = [[("tool_calls", [_call(i, n=i)]), ("finish", "tool_calls")] for i in range(9)]
        scripts.append([("text", "all done"), ("finish", "stop")])
        _agent, model, store, text = await self._run(scripts, HARNESS_PLANNING_INTERVAL="0")
        self.assertEqual(len(self.pings), 9)
        self.assertIn("all done", text)
        self.assertEqual(model.complete_calls, 0)
        self.assertEqual(store.get("plan"), "")
        for messages in model.seen:
            self.assertEqual(_planning_lines(messages), [])

    async def test_a_turn_shorter_than_the_interval_is_unchanged(self):
        scripts = [[("tool_calls", [_call(i, n=i)]), ("finish", "tool_calls")] for i in range(2)]
        scripts.append([("text", "done"), ("finish", "stop")])
        _agent, model, store, text = await self._run(scripts, HARNESS_PLANNING_INTERVAL="3")
        self.assertIn("done", text)
        self.assertEqual(model.complete_calls, 0)
        self.assertEqual(store.get("plan"), "")
        for messages in model.seen:
            self.assertEqual(_planning_lines(messages), [])


if __name__ == "__main__":
    unittest.main()
