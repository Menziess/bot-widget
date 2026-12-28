"""exceed_context_size_error inside one turn: stub the current turn's tool results and retry once."""

import json
import os
import shutil
import tempfile
import unittest

from acp.schema import TextContentBlock

from harness.agent.agent import LeanAgent
from harness.agent.models import ModelError
from harness.agent.tools import Tool
from tests.answers import on_screen
from tests.test_h7_diffs import ScriptModel, _Conn


def _call(i, name="ping", **args):
    return {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _exceed(stop):
    raise ModelError('HTTP 400: {"error": {"code": "exceed_context_size_error", '
                     '"message": "Context size has been exceeded."}}')
    yield


def _other_400(stop):
    raise ModelError("HTTP 400: bad request")
    yield


class RecordingModel(ScriptModel):
    def __init__(self, scripts=()):
        super().__init__(scripts)
        self.requests = []

    def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
        self.requests.append([dict(m) for m in messages])
        return super().stream(messages, tools=tools, stop=stop, opened=opened, tool=tool)


class ContextOverflow(unittest.IsolatedAsyncioTestCase):
    async def _run(self, scripts, preset=(), **env):
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        for key, value in env.items():
            os.environ[key] = value
            self.addCleanup(os.environ.pop, key, None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = RecordingModel(scripts)
        agent = LeanAgent("ctx", model, folder=folder)
        conn = _Conn()
        agent.on_connect(conn)
        agent.tools.add(Tool("ping", "x", {"type": "object", "properties": {"n": {"type": "integer"}}},
                             lambda _a: "data " * 4000))
        opened = await agent.new_session(cwd=folder)
        store = agent.stores[opened.session_id]
        for i, text in enumerate(preset):
            store.add("user" if i % 2 == 0 else "bot", text)
        response = await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="go")])
        return agent, model, response, conn, store

    async def test_fewer_than_four_stored_messages_stubs_and_retries(self):
        """Should answer after one retry when the stored history is too short to condense."""
        _agent, model, response, conn, _store = await self._run([
            [("tool_calls", [_call(1, n=1)]), ("finish", "tool_calls")],
            _exceed,
            [("text", "recovered"), ("finish", "stop")],
        ])
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertIn("recovered", on_screen(u for _s, u in conn.updates))
        # The retry request carried a stub, not the oversized result.
        retry_tools = [m for m in model.requests[-1] if m["role"] == "tool"]
        self.assertEqual(len(retry_tools), 1)
        self.assertLessEqual(len(retry_tools[0]["content"]), 200)
        self.assertIn("shortened to fit", retry_tools[0]["content"])

    async def test_oversized_tool_result_stubs_instead_of_condensing(self):
        """Should stub the current turn's largest tool result, leaving older turns alone."""
        _agent, model, response, conn, store = await self._run([
            [("tool_calls", [_call(1, n=1)]), ("finish", "tool_calls")],
            _exceed,
            [("text", "recovered"), ("finish", "stop")],
        ], preset=("old 0", "old 1", "old 2", "old 3"), HARNESS_TOOL_OUTPUT_LIMIT="0")
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertIn("recovered", on_screen(u for _s, u in conn.updates))
        self.assertIn("old 0", [m["text"] for m in store.messages()], "stubbing is not condensing")
        retry_tools = [m for m in model.requests[-1] if m["role"] == "tool"]
        self.assertLessEqual(len(retry_tools[0]["content"]), 200)

    async def test_a_second_failure_says_the_context_size_in_plain_words(self):
        """Should give one clear message naming the context size, not the raw HTTP error."""
        _agent, _model, response, conn, store = await self._run([
            [("tool_calls", [_call(1, n=1)]), ("finish", "tool_calls")],
            _exceed,
            _exceed,
        ])
        text = on_screen(u for _s, u in conn.updates)
        self.assertIn("context size", text)
        self.assertNotIn("exceed_context_size_error", text)
        self.assertNotIn("HTTP 400", text)
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertIn("context size", store.messages()[-1]["text"])

    async def test_other_400_errors_behave_as_before(self):
        """Should not stub-and-retry a plain 400 with no older turns to condense."""
        _agent, _model, response, _conn, _store = await self._run([
            _other_400,
            [("text", "recovered"), ("finish", "stop")],
        ])
        self.assertEqual(response.stop_reason, "refusal")
        self.assertIn("bad request", response.field_meta["error"])


if __name__ == "__main__":
    unittest.main()
