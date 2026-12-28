"""Repair of near-miss tool-call JSON: repair_json, _use_tool and call_key."""

import json
import os
import shutil
import tempfile
import unittest

from harness.agent.agent import LeanAgent
from harness.agent.tools import repair_json
from harness.agent.turn import call_key


class _FakeModel:
    model = "fake"


class RepairJson(unittest.TestCase):
    def test_a_trailing_comma_parses(self):
        """Should parse a trailing comma in an object and in an array."""
        self.assertEqual(json.loads(repair_json('{"path": "a.txt",}')), {"path": "a.txt"})
        self.assertEqual(json.loads(repair_json('{"n": [1, 2,],}')), {"n": [1, 2]})

    def test_a_missing_brace_is_balanced(self):
        """Should add the closing brace a missing one left out."""
        self.assertEqual(json.loads(repair_json('{"path": "a.txt"')), {"path": "a.txt"})
        self.assertEqual(json.loads(repair_json('{"a": {"b": 1}')), {"a": {"b": 1}})

    def test_single_quotes_become_double_quotes(self):
        """Should convert single-quoted keys and values to JSON strings."""
        self.assertEqual(json.loads(repair_json("{'path': 'a.txt', 'n': 2}")), {"path": "a.txt", "n": 2})

    def test_smart_quotes_are_normalised(self):
        """Should normalise curly quotes to plain JSON quotes."""
        self.assertEqual(json.loads(repair_json('{"path": “a.txt”}')), {"path": "a.txt"})

    def test_an_unescaped_newline_in_a_string_is_escaped(self):
        """Should escape a literal newline inside a string value."""
        self.assertEqual(json.loads(repair_json('{"content": "one\ntwo"}')), {"content": "one\ntwo"})

    def test_valid_json_is_byte_identical(self):
        """Should return valid JSON untouched, byte for byte."""
        raw = '{"path": "a.txt", "n": 2, "ok": true}'
        self.assertEqual(repair_json(raw), raw)

    def test_garbage_is_returned_unchanged(self):
        """Should leave unrepairable input as given, so the caller keeps its error."""
        self.assertEqual(repair_json("not json at all"), "not json at all")
        with self.assertRaises(json.JSONDecodeError):
            json.loads(repair_json("not json at all"))


class CallKey(unittest.TestCase):
    def test_repaired_arguments_key_like_the_valid_call(self):
        """Should give a repaired call the same LoopDetector key as the valid call."""
        valid = {"id": "1", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}}
        repaired = {"id": "1", "function": {"name": "read_file", "arguments": "{'path': 'a.txt',}"}}
        self.assertEqual(call_key(repaired), call_key(valid))
        self.assertEqual(json.loads(call_key(repaired))["args"], {"path": "a.txt"})


class UseTool(unittest.IsolatedAsyncioTestCase):
    async def _agent(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        agent = LeanAgent("repair", _FakeModel(), folder=folder)
        opened = await agent.new_session(cwd=folder)
        return agent, opened.session_id, agent.stores[opened.session_id]

    async def test_repaired_arguments_run_the_tool(self):
        """Should run a read_file call whose arguments have a trailing comma."""
        agent, session_id, store = await self._agent()
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "README.md")
        raw = json.dumps({"path": os.path.realpath(path)})
        call = {"id": "1", "function": {"name": "read_file", "arguments": raw[:-1] + ",}"}}
        result = await agent._use_tool(session_id, store, call)
        self.assertNotIn("not valid JSON", result)
        self.assertNotIn("The tool failed", result)

    async def test_garbage_still_returns_the_old_error(self):
        """Should keep today's error for arguments no repair can fix."""
        agent, session_id, store = await self._agent()
        call = {"id": "1", "function": {"name": "read_file", "arguments": "not json at all"}}
        self.assertEqual(await agent._use_tool(session_id, store, call), "The arguments were not valid JSON.")


if __name__ == "__main__":
    unittest.main()
