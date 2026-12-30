"""Final-answer goal judge: off by default, one nudge on 'no', fail-open on timeout."""

import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from acp.schema import TextContentBlock

from harness.agent.agent import LeanAgent
from harness.agent.turn import GoalJudge, goal_judge_enabled, parse_goal_judge
from tests.answers import on_screen
from tests.test_h7_diffs import ScriptModel, _Conn


class JudgeModel(ScriptModel):
    """Scripted streams, and a scripted queue of judge replies for complete()."""

    def __init__(self, scripts, verdicts=()):
        super().__init__(scripts)
        self.verdicts = list(verdicts)
        self.complete_calls = 0
        self.complete_requests = []

    def complete(self, messages):
        self.complete_calls += 1
        self.complete_requests.append(messages)
        reply = self.verdicts.pop(0) if self.verdicts else "yes: ok"
        return reply() if callable(reply) else reply


class GoalJudgeTests(unittest.TestCase):
    def test_parse_yes_no_and_unparseable(self):
        self.assertEqual(parse_goal_judge("yes: it answers"), (True, "it answers"))
        self.assertEqual(parse_goal_judge("No - it only promises work"), (False, "it only promises work"))
        self.assertEqual(parse_goal_judge("maybe"), (None, ""))

    def test_cap_is_one_nudge(self):
        judge = GoalJudge()
        first = judge.review("no: missing the capital")
        self.assertIsNotNone(first)
        self.assertIn("missing the capital", first.code)
        self.assertIsNone(judge.review("no: still missing"))
        self.assertIsNone(GoalJudge().review("yes: fine"))

    def test_off_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HARNESS_GOAL_JUDGE", None)
            self.assertFalse(goal_judge_enabled())
        with mock.patch.dict(os.environ, {"HARNESS_GOAL_JUDGE": "1"}):
            self.assertTrue(goal_judge_enabled())
        with mock.patch.dict(os.environ, {"HARNESS_GOAL_JUDGE": "0"}):
            self.assertFalse(goal_judge_enabled())


class GoalJudgeAgentTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, scripts, verdicts=(), **env):
        for key, value in env.items():
            os.environ[key] = value
            self.addCleanup(os.environ.pop, key, None)
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = JudgeModel(scripts, verdicts)
        agent = LeanAgent("st", model, folder=folder)
        conn = _Conn()
        agent.on_connect(conn)
        opened = await agent.new_session(cwd=folder)
        await agent.prompt(opened.session_id,
                          [TextContentBlock(type="text", text="Tell me the capital of France")])
        return agent, model, on_screen(u for _s, u in conn.updates)

    async def test_no_nudges_once_then_yes_closes(self):
        _agent, model, text = await self._run(
            [[("text", "Paris is a city."), ("finish", "stop")],
             [("text", "The capital of France is Paris."), ("finish", "stop")]],
            ["no: it does not say the capital", "yes: it names the capital"],
            HARNESS_GOAL_JUDGE="1")
        self.assertEqual(text, "The capital of France is Paris.")
        self.assertEqual(model.complete_calls, 2)
        self.assertIn("capital of France", str(model.complete_requests[0]))

    async def test_yes_closes_at_once(self):
        _agent, model, text = await self._run(
            [[("text", "The capital of France is Paris."), ("finish", "stop")]],
            ["yes: it names the capital"], HARNESS_GOAL_JUDGE="1")
        self.assertEqual(text, "The capital of France is Paris.")
        self.assertEqual(model.complete_calls, 1)

    async def test_second_no_still_closes(self):
        _agent, model, text = await self._run(
            [[("text", "Paris is a city."), ("finish", "stop")],
             [("text", "Paris is a city, in France."), ("finish", "stop")],
             [("text", "The capital of France is Paris."), ("finish", "stop")]],
            ["no: incomplete", "no: still incomplete"], HARNESS_GOAL_JUDGE="1")
        self.assertEqual(text, "Paris is a city, in France.")
        self.assertEqual(model.complete_calls, 2)
        self.assertEqual(len(model.scripts), 1, "no third model step after the cap")

    async def test_timeout_closes_the_turn(self):
        def slow():
            time.sleep(0.3)
            return "yes: late"

        _agent, model, text = await self._run(
            [[("text", "The capital of France is Paris."), ("finish", "stop")]],
            [slow], HARNESS_GOAL_JUDGE="1", HARNESS_GOAL_JUDGE_TIMEOUT_S="0.05")
        self.assertEqual(text, "The capital of France is Paris.")
        self.assertEqual(model.complete_calls, 1)

    async def test_off_by_default_makes_no_judge_call(self):
        _agent, model, text = await self._run(
            [[("text", "Paris is a city."), ("finish", "stop")]], ["no: incomplete"])
        self.assertEqual(text, "Paris is a city.")
        self.assertEqual(model.complete_calls, 0)


if __name__ == "__main__":
    unittest.main()
