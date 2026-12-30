"""Harness action 4: large tool output spills to a file; the session keeps a short stub and the
spill path, so the full output is never carried into the store; old results shrink at build time."""

import json
import os
import shutil
import tempfile
import time
import unittest

from harness.agent import context, spill
from harness.agent.agent import LeanAgent
from harness.agent.store import (
    TOOL_RESULTS_KEEP,
    TOOL_RESULTS_MAX_ROWS,
    TOOL_RESULTS_MAX_SHOWN,
    SessionStore,
)
from harness.agent.tools import Tools
from harness.agent.workspace import EditStore, _ws_read, is_read_only_command, workspace_builtins
from tests.test_h7_diffs import ScriptModel, _Conn


class _SpillEnv(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for key, value in (("HARNESS_SPILL_DIR", self.dir), ("HARNESS_TOOL_OUTPUT_LIMIT", "1000")):
            os.environ[key] = value
            self.addCleanup(os.environ.pop, key, None)


class Spill(_SpillEnv):
    def test_small_output_is_untouched(self):
        self.assertEqual(spill.spill("short", "shell"), ("short", ""))

    def test_large_output_gets_head_tail_and_a_path(self):
        text = "HEAD" + "x" * 5000 + "TAIL"
        shown, path = spill.spill(text, "shell")
        self.assertTrue(shown.startswith("HEAD"))
        self.assertTrue(shown.endswith("TAIL"))
        self.assertIn(path, shown)
        self.assertLess(len(shown), 1300)
        with open(path) as fh:
            self.assertEqual(fh.read(), text)
        if os.name != "nt":
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_the_same_output_twice_gets_the_same_path(self):
        # A volatile spill name makes every repeat look like a new answer and blinds the loop detector.
        text = "HEAD" + "x" * 5000 + "TAIL"
        _, path1 = spill.spill(text, "shell")
        _, path2 = spill.spill(text, "shell")
        self.assertEqual(path1, path2)

    def test_limit_can_be_turned_off_or_changed(self):
        os.environ["HARNESS_TOOL_OUTPUT_LIMIT"] = "0"
        self.assertEqual(spill.spill("y" * 50000)[1], "")
        os.environ["HARNESS_TOOL_OUTPUT_LIMIT"] = "100"
        self.assertTrue(spill.spill("y" * 500)[1])

    def test_an_unwritable_folder_still_shows_head_and_tail(self):
        os.environ["HARNESS_SPILL_DIR"] = os.path.join(self.dir, "file")
        open(os.path.join(self.dir, "file"), "w").close()
        shown, path = spill.spill("z" * 5000)
        self.assertEqual(path, "")
        self.assertIn("could not be saved", shown)

    def test_old_spill_files_are_pruned(self):
        old = os.path.join(self.dir, "old.txt")
        open(old, "w").close()
        os.utime(old, (time.time() - 30 * 86400,) * 2)
        spill.spill("q" * 5000)
        self.assertFalse(os.path.exists(old))


class ReadingTheSpill(_SpillEnv):
    def test_read_file_reads_parts_of_a_spilled_file_outside_the_workspace(self):
        ws = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, ws, True)
        _shown, path = spill.spill("\n".join(f"line {i}" for i in range(1, 400)), "shell")
        self.assertEqual(_ws_read(ws, path, 5, 2), "5: line 5\n6: line 6\n")
        self.assertTrue(is_read_only_command(ws, f"rg 'line 3' {path}"))


class AgentStubsLargeResults(_SpillEnv, unittest.IsolatedAsyncioTestCase):
    async def test_model_sees_head_and_tail_and_the_session_keeps_a_stub(self):
        folder = tempfile.mkdtemp()
        ws = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, ws, True)
        big = "A" + "m" * 6000 + "Z"
        with open(os.path.join(ws, "big.txt"), "w") as fh:
            fh.write(big)
        agent = LeanAgent("sp", ScriptModel(), folder=folder)
        agent.on_connect(_Conn())
        agent.tools = Tools("", set(), workspace=ws, permission="allow")
        for tool in workspace_builtins(ws, EditStore()):
            agent.tools.add(tool)
        opened = await agent.new_session(cwd=ws)
        store = agent.stores[opened.session_id]
        call = {"id": "r1", "function": {"name": "read_file", "arguments": json.dumps({"path": "big.txt"})}}
        shown = await agent._use_tool(opened.session_id, store, call)
        self.assertLess(len(shown), 1300)
        self.assertTrue(shown.startswith("1: A") and shown.endswith("Z"))
        kept = store.tool_results()
        # The path is extra: a long macOS temp dir used to push the whole line past 120 and drop the head.
        self.assertTrue(kept[0]["shown"].startswith("1: A"))
        self.assertTrue(kept[0]["shown"].endswith(kept[0]["path"]))
        self.assertLessEqual(len(kept[0]["shown"]) - len(kept[0]["path"]), 120)
        self.assertEqual(kept[0]["full"], kept[0]["shown"], "the full output is not carried into the store")
        self.assertTrue(os.path.exists(kept[0]["path"]))
        with open(kept[0]["path"]) as fh:
            self.assertEqual(fh.read(), "1: " + big)  # the whole (numbered) output lives in the spill file
        # the next turn's request carries the stub, with the path to read the rest
        text = "\n".join(m["content"] for m in context.build(store, "sp"))
        self.assertIn(kept[0]["path"], text)


class ShrinkingOldResults(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def _results(self, n, size):
        for i in range(n):
            self.store.add_tool_result(f"read_file{i}", f"R{i}" + "." * size, "full", "")

    def test_a_tool_results_row_is_a_stub_not_a_user_line(self):
        """A stored result is a tail stub. It is not folded into a user line."""
        self._results(3, 200)
        text = "\n".join(m.get("content") or "" for m in context.build(self.store, "b"))
        self.assertIn("Earlier tool results", text)
        self.assertNotIn("Tool outcomes", text)

    def test_a_native_tool_message_keeps_its_text(self):
        self.store.add("bot", "", calls='[{"id": "c0", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]')
        self.store.add("tool", "R0" + "." * 100, call_id="c0")
        text = "\n".join(m.get("content") or "" for m in context.build(self.store, "b"))
        self.assertIn("R0", text)
        self.assertNotIn("Earlier tool results", text)
        self.assertNotIn("(shortened)", text)

    def test_declined_and_failed_results_are_not_replayed(self):
        LeanAgent._note_tool(self.store, "shell", "declined by the user", "declined")
        LeanAgent._note_tool(self.store, "shell", "ok", "fine")
        self.assertEqual([r["full"] for r in self.store.tool_results()], ["fine"])


class BoundedToolResults(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def _spill_file(self, name):
        path = os.path.join(self.dir, f"{name}.txt")
        with open(path, "w") as fh:
            fh.write("full output")
        return path

    def test_past_the_row_cap_the_oldest_rows_and_their_spill_files_go(self):
        paths = {}
        for i in range(TOOL_RESULTS_MAX_ROWS + 5):
            path = self._spill_file(f"tool{i}")
            paths[f"tool{i}"] = path
            self.store.add_tool_result(f"tool{i}", f"shown {i}", f"full {i}", path)
        rows = self.store.tool_results(None)
        self.assertEqual(len(rows), TOOL_RESULTS_MAX_ROWS)
        self.assertEqual([r["name"] for r in rows[-TOOL_RESULTS_KEEP:]],
                          [f"tool{i}" for i in range(TOOL_RESULTS_MAX_ROWS + 5 - TOOL_RESULTS_KEEP,
                                                    TOOL_RESULTS_MAX_ROWS + 5)])
        for i in range(5):
            self.assertFalse(os.path.exists(paths[f"tool{i}"]), f"tool{i}'s spill file must be removed")
        for i in range(5, TOOL_RESULTS_MAX_ROWS + 5):
            self.assertTrue(os.path.exists(paths[f"tool{i}"]), f"tool{i}'s spill file must survive")

    def test_past_the_shown_cap_the_oldest_rows_go_and_the_newest_keep(self):
        size = TOOL_RESULTS_MAX_SHOWN // 10  # 12 rows exceed the cap; the newest 8 fit under it
        for i in range(12):
            self.store.add_tool_result(f"tool{i}", f"{i:02d}" + "x" * (size - 2), f"full {i}")
        rows = self.store.tool_results(None)
        self.assertEqual([r["name"] for r in rows], [f"tool{i}" for i in range(2, 12)])
        self.assertLessEqual(sum(len(r["shown"]) for r in rows), TOOL_RESULTS_MAX_SHOWN)
        self.assertEqual([r["name"] for r in rows[-TOOL_RESULTS_KEEP:]],
                         [f"tool{i}" for i in range(12 - TOOL_RESULTS_KEEP, 12)])

    def test_a_spill_file_still_used_by_a_surviving_row_stays(self):
        shared = self._spill_file("shared")
        for i in range(TOOL_RESULTS_MAX_ROWS + 5):
            # tool0 and tool100 share one spill file; tool0 is pruned, tool100 survives.
            path = shared if i in (0, 100) else self._spill_file(f"tool{i}")
            self.store.add_tool_result(f"tool{i}", f"shown {i}", f"full {i}", path)
        self.assertNotIn("tool0", [r["name"] for r in self.store.tool_results(None)])
        self.assertIn("tool100", [r["name"] for r in self.store.tool_results(None)])
        self.assertTrue(os.path.exists(shared))


if __name__ == "__main__":
    unittest.main()
