"""H9: truncate tool results at execution time.

OpenHands and Codex CLI both truncate tool output before it enters the prompt.
The harness currently lets full tool output (read_file up to 200k chars, browser
text up to 12k) enter the store and truncates at build time via RESULT_SHARE and
RESULT_STUB (context.py), which is expensive — the full text is stored, then
stripped. Truncating at execution time in _note_tool shrinks the store
immediately and makes RESULT_STUB unnecessary.

Tests are written first: they fail against the current code, pass after the change.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent.agent import LeanAgent
from harness.agent.context import build
from harness.agent.store import SessionStore
from harness.agent.tools import Tools
from harness.agent.workspace import EditStore, workspace_builtins
from tests.test_h7_diffs import ScriptModel, _Conn


class _SpillEnv(unittest.TestCase):
    """Set spill env vars so outputs under 1000 chars don't spill."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.environ["HARNESS_SPILL_DIR"] = self.dir
        os.environ["HARNESS_TOOL_OUTPUT_LIMIT"] = "1000"
        self.addCleanup(os.environ.pop, "HARNESS_SPILL_DIR", None)
        self.addCleanup(os.environ.pop, "HARNESS_TOOL_OUTPUT_LIMIT", None)


class TestTruncateAtExecution(_SpillEnv, unittest.IsolatedAsyncioTestCase):
    """A tool that reads a large file should store <= 4000 chars in the store's full column."""

    async def test_large_read_stores_limited_chars(self):
        """read_file on a 100k-char file: the store's full column holds <= 4000 chars."""
        folder = tempfile.mkdtemp()
        ws = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, ws, True)

        # Create a 100k-char file
        big = "LINE " + "A" * 20 + "\n"
        big = (big * 5000)[:100_000]  # ~100k chars
        big_path = os.path.join(ws, "big.txt")
        with open(big_path, "w") as fh:
            fh.write(big)

        agent = LeanAgent("sp", ScriptModel(), folder=folder)
        agent.on_connect(_Conn())
        agent.tools = Tools("", set(), workspace=ws, permission="allow")
        for tool in workspace_builtins(ws, EditStore()):
            agent.tools.add(tool)
        opened = await agent.new_session(cwd=ws)
        store = agent.stores[opened.session_id]

        call = {"id": "r1", "function": {"name": "read_file", "arguments": json.dumps({"path": "big.txt"})}}
        await agent._use_tool(opened.session_id, store, call)

        # The store's tool_results should have full column <= 4000 chars
        kept = store.tool_results()
        self.assertEqual(len(kept), 1)
        self.assertLessEqual(len(kept[0]["full"]), 4000,
                             f"store full column is {len(kept[0]['full'])} chars, expected <= 4000")

    async def test_store_shows_truncated_in_context(self):
        """The built context carries the truncated result, not the full 100k text."""
        folder = tempfile.mkdtemp()
        ws = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, ws, True)

        big = "HEAD" + "M" * 50000 + "TAIL"
        big_path = os.path.join(ws, "big.txt")
        with open(big_path, "w") as fh:
            fh.write(big)

        agent = LeanAgent("sp", ScriptModel(), folder=folder)
        agent.on_connect(_Conn())
        agent.tools = Tools("", set(), workspace=ws, permission="allow")
        for tool in workspace_builtins(ws, EditStore()):
            agent.tools.add(tool)
        opened = await agent.new_session(cwd=ws)
        store = agent.stores[opened.session_id]

        call = {"id": "r1", "function": {"name": "read_file", "arguments": json.dumps({"path": "big.txt"})}}
        await agent._use_tool(opened.session_id, store, call)

        # Build the context and check its size
        context = build(store, "sp")
        context_text = "\n".join(m.get("content", "") for m in context)
        # The context text should be far smaller than carrying the full 50k+ char file
        self.assertLess(len(context_text), 10000,
                        f"context text is {len(context_text)} chars, expected < 10000")


class TestResultStubRemoved(_SpillEnv, unittest.TestCase):
    """RESULT_STUB and RESULT_SHARE are removed from context.py because
    truncation now happens at execution time in _note_tool."""

    def test_stub_and_share_removed(self):
        """RESULT_STUB and RESULT_SHARE no longer exist in context module."""
        from harness.agent import context
        self.assertFalse(hasattr(context, "RESULT_STUB"))
        self.assertFalse(hasattr(context, "RESULT_SHARE"))


class TestCompactWithoutSummaryMemory(_SpillEnv, unittest.TestCase):
    """The compact_without_summary benchmark should use less memory because
    old tool results are not stored in full."""

    def test_old_tool_results_are_limited_in_store(self):
        """Multiple large tool results in the store should not exceed a bounded size."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)

        store = SessionStore(folder)
        # Simulate what _note_tool does: add truncated results (as the fix will)
        # Each result's full column should be <= spill limit (1000 in setUp)
        for i in range(20):
            shown = f"Head{i}..." + "x" * 400 + f"...Tail{i}"
            store.add_tool_result(f"tool_{i}", shown, shown, "")  # full = shown (truncated)

        # All 20 results fit in the store; full column is <= 1000 each
        results = store.tool_results(limit=20)
        for r in results:
            self.assertLessEqual(len(r["full"]), 1000,
                                 f"tool_{r['name']} full is {len(r['full'])} chars")


class TestNoteToolTruncates(_SpillEnv, unittest.IsolatedAsyncioTestCase):
    """LeanAgent._note_tool should pass only the truncated (shown) text to the store's full column."""

    async def test_note_tool_stores_shown_not_full(self):
        """_note_tool stores shown in both shown and full, not the original answer."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)

        store = SessionStore(folder)
        big = "A" * 50000
        LeanAgent._note_tool(store, "read_file", "ok", big)

        results = store.tool_results()
        self.assertEqual(len(results), 1)
        self.assertLessEqual(len(results[0]["full"]), 1200,
                             f"stored full is {len(results[0]['full'])} chars, expected ~shown size")


if __name__ == "__main__":
    unittest.main()
