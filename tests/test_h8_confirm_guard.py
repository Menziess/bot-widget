"""H8 item 7: confirmation follows the tool's `writes` flag, not its name.

A read runs without a question; a write waits for yes on the exact payload
the user sees, and a no leaves it unrun. Undo and job_cancel change state,
so they are writes too.
"""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from harness.agent.agent import LeanAgent
from harness.agent.tools import Tool, Tools
from harness.agent.workspace import EditStore, workspace_builtins
from tests.test_h7_diffs import ScriptModel, _Conn


class ConfirmGuard(unittest.IsolatedAsyncioTestCase):
    async def _agent(self, conn):
        self.folder = tempfile.mkdtemp()
        self.ws = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.addCleanup(shutil.rmtree, self.ws, True)
        agent = LeanAgent("guard", ScriptModel(), folder=self.folder)
        agent.on_connect(conn)
        agent.tools = Tools("", set(), workspace=self.ws, permission="ask")
        for tool in workspace_builtins(self.ws, EditStore()):
            agent.tools.add(tool)
        opened = await agent.new_session(cwd=self.ws)
        return agent, opened.session_id, agent.stores[opened.session_id]

    @staticmethod
    def _call(name, arguments, call_id="1"):
        return {"id": call_id, "function": {"name": name, "arguments": json.dumps(arguments)}}

    def _paint_tool(self, agent, runs):
        agent.tools.add(Tool("paint", "Paint a wall. Needs user permission.",
                             {"type": "object", "properties": {"color": {"type": "string"},
                                                              "target": {"type": "string"}}},
                             lambda a: runs.append(dict(a)) or "painted",
                             writes=True))

    async def test_read_runs_without_confirmation(self):
        conn = _Conn()  # a question would be cancelled: reads must not ask
        agent, sid, store = await self._agent(conn)
        Path(self.ws, "note.txt").write_text("hello\n")
        result = await agent._use_tool(sid, store, self._call("read_file", {"path": "note.txt"}))
        self.assertIn("hello", result)
        self.assertEqual(conn.permission_requests, [])

    async def test_write_waits_for_yes_on_the_exact_payload(self):
        conn = _Conn()
        conn._responses.append(("selected", "allow"))
        agent, sid, store = await self._agent(conn)
        runs = []
        self._paint_tool(agent, runs)
        result = await agent._use_tool(sid, store, self._call("paint", {"color": "red", "target": "wall"}))
        self.assertEqual(result, "painted")
        self.assertEqual(runs, [{"color": "red", "target": "wall"}])
        self.assertEqual(len(conn.permission_requests), 1)
        self.assertEqual(conn.permission_requests[0]["tool_call"].title,
                         "paint: color=red, target=wall")

    async def test_no_leaves_the_write_unrun(self):
        conn = _Conn()  # default response: cancelled, i.e. no
        agent, sid, store = await self._agent(conn)
        runs = []
        self._paint_tool(agent, runs)
        result = await agent._use_tool(sid, store, self._call("paint", {"color": "red", "target": "wall"}))
        self.assertIn("declined", result)
        self.assertEqual(runs, [])
        self.assertEqual(len(conn.permission_requests), 1)

    def test_undo_and_job_cancel_are_writes(self):
        tools = {t.name: t for t in workspace_builtins(tempfile.mkdtemp(), EditStore())}
        self.assertTrue(tools["undo_edit"].writes)
        self.assertTrue(tools["undo_last"].writes)
        self.assertFalse(tools["read_file"].writes)
        agent = LeanAgent("guard", ScriptModel(), folder=tempfile.mkdtemp())
        agent.tools = Tools("", set(), workspace=tempfile.mkdtemp(), permission="ask")
        agent._ensure_job_tools()
        self.assertTrue(agent.tools.find("job_cancel").writes)
        self.assertFalse(agent.tools.find("jobs").writes)
