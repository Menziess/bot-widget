"""Unchanged-read stub across turns (H9): a repeat read_file of an unchanged region returns a
short pointer to the earlier result while that result is still verbatim in the context, and the
file itself once the earlier result is gone. Identical reads in a turn are capped."""

import json
import os
import shutil
import tempfile
import time
import unittest

from harness.agent import read_stub
from harness.agent.agent import LeanAgent
from harness.agent.store import SessionStore
from harness.agent.tools import Tools
from harness.agent.workspace import EditStore, workspace_builtins
from tests.test_h7_diffs import ScriptModel, _Conn


def _call(i, name="read_file", **args):
    return {"id": f"c{i}", "function": {"name": name, "arguments": json.dumps(args)}}


def _agent(folder, workspace=None):
    agent = LeanAgent("ur", ScriptModel([[("text", "ok")]]), folder=folder, tools=Tools(""))
    agent.on_connect(_Conn())
    if workspace is not None:
        from harness.agent.workspace import resolve_workspace

        agent.tools.workspace = resolve_workspace(workspace)
        for tool in workspace_builtins(agent.tools.workspace, EditStore()):
            agent.tools.add(tool)
    return agent


class ReadKey(unittest.TestCase):
    def test_offset_limit_and_mtime_are_part_of_the_key(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "note.txt")
        with open(path, "w") as fh:
            fh.write("alpha\n")
        base = read_stub.read_key("read_file", {"path": path})
        self.assertEqual(read_stub.read_key("read_file", {"path": path, "offset": 5, "limit": 2}),
                         base + "|5|2", "offset and limit change the key")
        os.utime(path, (time.time() + 10, time.time() + 10))
        self.assertNotEqual(read_stub.read_key("read_file", {"path": path}), base,
                            "a changed mtime changes the key")

    def test_a_changed_file_is_not_stubbed(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "note.txt")
        with open(path, "w") as fh:
            fh.write("alpha\n")
        store = SessionStore(folder)
        self.addCleanup(store.close)
        key = read_stub.read_key("read_file", {"path": path})
        store.set(read_stub.META_KEY, f"{key}|alpha\n")  # an earlier read is still verbatim
        self.assertIsNotNone(read_stub.unchanged(store, key), "the same read stubs")
        before = os.stat(path)
        with open(path, "w") as fh:
            fh.write("bravo\n")  # same size as "alpha\n", so timestamps alone may not tell it apart
        # A coarse-timestamp filesystem can keep the same mtime for this rewrite; restore it.
        # On Windows ctime is birth time, so it stays put across the rewrite as well.
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        new_key = read_stub.read_key("read_file", {"path": path})
        self.assertNotEqual(key, new_key, "a same-size rewrite in the same mtime tick still changes the key")
        self.assertIsNone(read_stub.unchanged(store, new_key),
                          "a changed file must return the file, not the stub")

    def test_a_different_key_is_not_stubbed(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "note.txt")
        with open(path, "w") as fh:
            fh.write("alpha\nbeta\n")
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.set(read_stub.META_KEY, f"{read_stub.read_key('read_file', {'path': path})}|alpha\nbeta\n")
        self.assertIsNone(read_stub.unchanged(store, read_stub.read_key("read_file", {"path": path, "offset": 2})),
                          "reading a different part of the file is not a repeat")


class UnchangedReadStub(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.agent = _agent(self.folder)
        self.store = SessionStore(self.folder)
        self.addCleanup(self.store.close)
        self.path = os.path.join(self.folder, "note.txt")
        with open(self.path, "w") as fh:
            fh.write("alpha\nbeta\n")

    async def _read(self, i=1, **kwargs):
        return await self.agent._use_tool("s1", self.store, _call(i, path=self.path, **kwargs))

    async def test_a_repeat_read_of_an_unchanged_file_is_stubbed_to_the_earlier_result(self):
        first = await self._read(1)
        self.assertIn("beta", first)  # the first read sends the file
        second = await self._read(2)
        self.assertIn("unchanged since", second)
        self.assertNotIn("beta", second, "a stub must not re-send the file")

    async def test_a_changed_file_returns_the_file_again(self):
        await self._read(1)
        with open(self.path, "w") as fh:
            fh.write("gamma\n")
        again = await self._read(2)
        self.assertIn("gamma", again)

    async def test_a_stubbed_read_is_not_stored_as_a_new_result(self):
        await self._read(1)
        before = len(self.store.tool_results(50))
        await self._read(2)
        self.assertEqual(len(self.store.tool_results(50)), before,
                         "a stubbed repeat adds no tool result to replay")

    async def test_the_stub_points_at_the_earlier_result_only_while_it_is_verbatim(self):
        await self._read(1)
        # Clear the meta key to simulate the earlier result leaving the context.
        self.store.set(read_stub.META_KEY, "")
        again = await self._read(2)
        self.assertIn("beta", again, "when the earlier result is evicted the file must come back")

    async def test_a_failed_first_read_is_not_stubbed(self):
        first = await self.agent._use_tool("s1", self.store,
                                           _call(1, path=os.path.join(self.folder, "gone.txt")))
        self.assertTrue(first.startswith("The tool failed"), "a failed read returns the failure, not a stub")
        again = await self.agent._use_tool("s1", self.store,
                                           _call(2, path=os.path.join(self.folder, "gone.txt")))
        self.assertTrue(again.startswith("The tool failed"), "an error is not stubbed as unchanged")

    async def test_a_read_with_a_line_window_is_a_different_read(self):
        await self._read(1, offset=2)
        again = await self._read(2)
        self.assertIn("beta", again, "a window read is a different region, so the file comes back")


class RepeatedIdenticalReads(unittest.IsolatedAsyncioTestCase):
    async def test_the_third_identical_read_is_refused_with_a_hint(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "note.txt")
        with open(path, "w") as fh:
            fh.write("alpha\n")
        agent = _agent(folder)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        read_stub.reset(agent)  # what prompt() does at the start of a turn
        call = lambda i: _call(i, path=path)  # noqa: E731
        first = await agent._use_tool("s1", store, call(1))
        self.assertIn("alpha", first)
        second = await agent._use_tool("s1", store, call(2))
        self.assertIn("unchanged", second.lower(), "the second read stubs")
        third = await agent._use_tool("s1", store, call(3))
        self.assertIn("already", third.lower())
        self.assertIn("above", third.lower(), "the hint points at the text the model still sees")
        self.assertNotIn("alpha", third, "the refused read does not re-send the file")

    async def test_a_new_turn_starts_the_count_at_zero(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "note.txt")
        with open(path, "w") as fh:
            fh.write("alpha\n")
        agent = _agent(folder)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        agent._read_counts = {"x": 5}  # a previous turn hit the cap
        read_stub.reset(agent)  # what prompt() does at the start of a turn
        result = await agent._use_tool("s1", store, _call(1, path=path))
        self.assertIn("alpha", result, "a new turn reads the file again, unchanged by an old cap")


class WorkspaceReadsStubbedToo(unittest.IsolatedAsyncioTestCase):
    async def test_the_workspace_read_file_tool_is_stubbed_across_turns(self):
        workspace = os.path.realpath(tempfile.mkdtemp())
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, workspace, True)
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(workspace, "note.txt"), "w") as fh:
            fh.write("gamma\n")
        agent = _agent(folder, workspace=workspace)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        first = await agent._use_tool("s1", store, _call(1, path="note.txt"))
        self.assertIn("gamma", first)
        second = await agent._use_tool("s1", store, _call(2, path="note.txt"))
        self.assertIn("unchanged", second, "the workspace read_file is the same tool, so it stubs too")


if __name__ == "__main__":
    unittest.main()
