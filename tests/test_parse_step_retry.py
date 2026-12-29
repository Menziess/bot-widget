"""A parse failure mid-step retries only that step, even after reasoning streamed.

The agent rolls the partial answer back and cancels pending reads; writes wait for the end
of the step, so an earlier completed write is never repeated. After two retries the turn
fails plainly and the user message stays available for resend.
"""

import json
import os
import shutil
import tempfile
import unittest

from acp.schema import AgentMessageChunk, TextContentBlock

from harness.agent.agent import LeanAgent
from harness.agent.models import ModelError, ParseError
from harness.agent.tools import Tool
from tests.answers import on_screen
from tests.test_h7_diffs import ScriptModel, _Conn

PEG = "The model server failed: The model produced output that does not match the expected peg-native format"


def _call(i, name="ping", **args):
    return {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _fail_after(events):
    def step(stop):
        yield from events
        raise ParseError(PEG, request_id="req-1")
    return step


def _fail_with(error):
    def step(stop):
        raise error
    return step


class ParseStepRetry(unittest.IsolatedAsyncioTestCase):
    async def _run(self, scripts, tool=None, text="go"):
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = ScriptModel(scripts)
        agent = LeanAgent("st", model, folder=folder)
        conn = _Conn(auto_allow=True)
        agent.on_connect(conn)
        if tool is not None:
            agent.tools.add(tool)
        opened = await agent.new_session(cwd=folder)
        response = await agent.prompt(opened.session_id, [TextContentBlock(type="text", text=text)])
        return agent, model, conn, response

    async def test_reasoning_then_parse_error_recovers_without_duplicating_text(self):
        agent, model, conn, response = await self._run([
            _fail_after([("thought", "thinking..."), ("text", "half ")]),
            [("text", "answer"), ("finish", "stop")],
        ])
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertEqual(len(model.scripts), 0)
        self.assertEqual(on_screen(u for _s, u in conn.updates), "answer")
        # The failed step's "half " was taken back with a replace chunk, not left on screen.
        self.assertIn(("", True), [(u.content.text, bool((u.field_meta or {}).get("replace")))
                                   for _s, u in conn.updates if isinstance(u, AgentMessageChunk)])
        self.assertEqual(agent.stores[next(iter(agent.stores))].messages()[-1]["text"], "answer")

    async def test_retry_after_a_completed_write_does_not_repeat_the_write(self):
        writes = []
        tool = Tool("write", "x", {"type": "object", "properties": {}}, lambda a: writes.append(a) or "written",
                    writes=True)
        agent, model, conn, response = await self._run([
            [("tool_calls", [_call(1, name="write")]), ("finish", "tool_calls")],
            _fail_after([("thought", "again...")]),
            [("text", "done"), ("finish", "stop")],
        ], tool=tool)
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertEqual(len(writes), 1)
        self.assertEqual(on_screen(u for _s, u in conn.updates), "done")

    async def test_always_failing_after_reasoning_stops_after_three_attempts_and_keeps_the_message(self):
        agent, model, conn, response = await self._run([
            _fail_after([("thought", "thinking...")]),
            _fail_after([("thought", "thinking...")]),
            _fail_after([("thought", "thinking...")]),
            [("text", "never reached"), ("finish", "stop")],
        ], text="keep me")
        self.assertEqual(response.stop_reason, "refusal")
        self.assertEqual(response.field_meta["error"],
                         "The model server could not parse its output. Your message is still available to send again.")
        self.assertTrue(response.field_meta["parse_failure"])
        self.assertEqual(response.field_meta["resend"], "keep me")
        self.assertEqual(len(model.scripts), 1, "at most three attempts: the initial try plus two retries")
        store = agent.stores[next(iter(agent.stores))]
        self.assertIn("keep me", [m["text"] for m in store.messages() if m["role"] == "user"])
        self.assertTrue(any("could not parse its output" in m["text"] for m in store.messages()
                            if m["role"] == "bot"))

    async def test_a_parse_retry_and_a_stall_share_one_budget(self):
        # Two retries in total, however they mix: the parse retry and the silent-model retry
        # together still leave room for the success on the third attempt.
        agent, model, conn, response = await self._run([
            _fail_after([("thought", "thinking...")]),
            _fail_with(ModelError("The model sent no data for 120 s")),
            [("text", "answer"), ("finish", "stop")],
        ])
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertEqual(len(model.scripts), 0)
        self.assertEqual(on_screen(u for _s, u in conn.updates), "answer")

    async def test_a_stall_then_a_parse_retry_share_one_budget(self):
        agent, model, conn, response = await self._run([
            _fail_with(ModelError("The model sent no data for 120 s")),
            _fail_after([("thought", "thinking...")]),
            [("text", "answer"), ("finish", "stop")],
        ])
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertEqual(len(model.scripts), 0)
        self.assertEqual(on_screen(u for _s, u in conn.updates), "answer")

    async def test_mixed_failures_stop_after_two_retries_and_keep_the_message(self):
        agent, model, conn, response = await self._run([
            _fail_after([("thought", "thinking...")]),
            _fail_with(ModelError("The model sent no data for 120 s")),
            _fail_after([("thought", "thinking...")]),
            [("text", "never reached"), ("finish", "stop")],
        ], text="keep me")
        self.assertEqual(response.stop_reason, "refusal")
        self.assertEqual(response.field_meta["resend"], "keep me")
        self.assertEqual(len(model.scripts), 1, "three attempts, two retries, no more")


if __name__ == "__main__":
    unittest.main()
