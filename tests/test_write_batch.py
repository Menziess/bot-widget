"""Consecutive writes to one file share one confirm in _execute_calls."""

import json
import os
import shutil
import tempfile
import unittest

from harness.agent.agent import LeanAgent
from harness.agent.tools import Tools
from harness.agent.workspace import EditStore, workspace_builtins


class _Conn:
    def __init__(self):
        self.permission_requests = []
        self.updates = []
        self._responses = []

    async def session_update(self, session_id, update):
        self.updates.append((session_id, update))

    async def request_permission(self, **kwargs):
        self.permission_requests.append(kwargs)
        outcome, option_id = self._responses.pop(0) if self._responses else ("selected", "allow")

        class Outcome:
            pass

        o = Outcome()
        o.outcome = outcome
        o.option_id = option_id

        class Response:
            pass

        r = Response()
        r.outcome = o
        return r


class _Model:
    model = "script"
    context_size = 32768

    def ready(self):
        pass

    def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
        return iter(())
        yield  # pragma: no cover

    def complete(self, messages):
        return "notes"


def _call(call_id, name, **arguments):
    return {"id": call_id, "function": {"name": name, "arguments": json.dumps(arguments)}}


class WriteBatch(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.workspace = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.addCleanup(shutil.rmtree, self.workspace, True)
        os.environ["HARNESS_WORKSPACE"] = self.workspace
        os.environ["HARNESS_DIFF_PERMISSIONS"] = "ask"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        self.addCleanup(os.environ.pop, "HARNESS_DIFF_PERMISSIONS", None)
        self.agent = LeanAgent("test-batch", _Model(), folder=self.folder)
        self.conn = _Conn()
        self.agent.on_connect(self.conn)
        self.agent.tools = Tools("", set(), workspace=self.workspace, permission="ask")
        for tool in workspace_builtins(self.workspace, EditStore()):
            self.agent.tools.add(tool)

    async def _session(self):
        session_id = (await self.agent.new_session(cwd=self.workspace)).session_id
        return session_id, self.agent.stores[session_id]

    async def test_two_edits_to_one_file_get_one_confirm_and_apply_in_order(self):
        """Should list both hunks in one prompt and apply both edits in order."""
        with open(os.path.join(self.workspace, "a.txt"), "w") as fh:
            fh.write("alpha\nbeta\n")
        session_id, store = await self._session()
        self.conn._responses.append(("selected", "allow"))
        results = await self.agent._execute_calls(session_id, store, [
            _call("1", "edit", path="a.txt", old_string="alpha", new_string="ALPHA"),
            _call("2", "edit", path="a.txt", old_string="beta", new_string="BETA"),
        ])
        self.assertEqual(len(self.conn.permission_requests), 1)
        diff = self.conn.permission_requests[0]["tool_call"].field_meta["diff"]
        self.assertIn("-alpha", diff)
        self.assertIn("+ALPHA", diff)
        self.assertIn("-beta", diff)
        self.assertIn("+BETA", diff)
        with open(os.path.join(self.workspace, "a.txt")) as fh:
            self.assertEqual(fh.read(), "ALPHA\nBETA\n")
        self.assertEqual(len(results), 2)

    async def test_writes_to_different_files_confirm_each(self):
        """Should ask separately for writes to different files."""
        session_id, store = await self._session()
        self.conn._responses.extend([("selected", "allow"), ("selected", "allow")])
        await self.agent._execute_calls(session_id, store, [
            _call("1", "write_file", path="a.txt", content="one\n"),
            _call("2", "write_file", path="b.txt", content="two\n"),
        ])
        self.assertEqual(len(self.conn.permission_requests), 2)
        self.assertTrue(os.path.exists(os.path.join(self.workspace, "a.txt")))
        self.assertTrue(os.path.exists(os.path.join(self.workspace, "b.txt")))

    async def test_batch_decline_applies_nothing(self):
        """Should apply nothing when the one batch confirm is declined."""
        with open(os.path.join(self.workspace, "a.txt"), "w") as fh:
            fh.write("alpha\nbeta\n")
        session_id, store = await self._session()
        self.conn._responses.append(("selected", "decline"))
        results = await self.agent._execute_calls(session_id, store, [
            _call("1", "edit", path="a.txt", old_string="alpha", new_string="ALPHA"),
            _call("2", "edit", path="a.txt", old_string="beta", new_string="BETA"),
        ])
        self.assertEqual(len(self.conn.permission_requests), 1)
        with open(os.path.join(self.workspace, "a.txt")) as fh:
            self.assertEqual(fh.read(), "alpha\nbeta\n")
        self.assertIn("declined", results[0].lower())
        self.assertIn("declined", results[1].lower())

    def test_write_and_edit_descriptions_say_independent_writes_may_share_a_step(self):
        """Should tell the model independent writes to different files go in one step,
        and consecutive writes to the same file share one confirm (not one per write)."""
        descriptions = {tool.name: tool.description
                        for tool in workspace_builtins(self.workspace, EditStore())}
        for name in ("write_file", "edit"):
            description = descriptions[name]
            self.assertIn("Independent", description)
            self.assertIn("different files", description)
            self.assertIn("one step", description)
            self.assertIn("one confirm", description)
            self.assertNotIn("each confirms", description)
            self.assertLessEqual(len(description), 80)
        self.assertIn("same one confirm", descriptions["write_file"])
        self.assertIn("same file one confirm", descriptions["edit"])


if __name__ == "__main__":
    unittest.main()
