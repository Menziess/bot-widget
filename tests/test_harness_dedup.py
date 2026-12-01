"""Background extract deduplication — collapse repeated tool outputs.

H8 item 8 (continuous harness loop backlog).  When the same file is read
twice, or a shell command runs with the same args and produces the same
output, the second result is replaced with a one-line reference.

Tests:
  - Two identical reads collapse to one
  - Different reads pass through unchanged
  - The context build includes the dedup reference and the model can proceed
"""

import os
import shutil
import tempfile
import unittest

from harness.agent import context, dedup
from harness.agent.agent import LeanAgent
from harness.agent.store import SessionStore
from tests.test_h7_diffs import ScriptModel, _Conn


class TestDedupBasic(unittest.TestCase):
    """Pure dedup function tests."""

    def test_two_identical_results_collapse(self):
        results = [
            {"name": "read_file", "shown": "A" * 500, "full": "A" * 500, "path": "a.py"},
            {"name": "read_file", "shown": "A" * 500, "full": "A" * 500, "path": "a.py"},
        ]
        out = dedup.dedup_results(results)
        self.assertEqual(len(out), 2)
        self.assertFalse(out[0].get("_dedup"))
        self.assertTrue(out[1]["_dedup"])
        self.assertIn("same as result 1", out[1]["shown"])

    def test_different_results_pass_through(self):
        results = [
            {"name": "read_file", "shown": "AAAA", "full": "AAAA", "path": "a.py"},
            {"name": "read_file", "shown": "BBBB", "full": "BBBB", "path": "b.py"},
        ]
        out = dedup.dedup_results(results)
        self.assertEqual(len(out), 2)
        self.assertFalse(out[0].get("_dedup"))
        self.assertFalse(out[1].get("_dedup"))
        self.assertEqual(out[0]["shown"], "AAAA")
        self.assertEqual(out[1]["shown"], "BBBB")

    def test_three_results_two_are_same(self):
        results = [
            {"name": "read_file", "shown": "AAA", "full": "AAA", "path": "a.py"},
            {"name": "read_file", "shown": "BBB", "full": "BBB", "path": "b.py"},
            {"name": "read_file", "shown": "AAA", "full": "AAA", "path": "a.py"},
        ]
        out = dedup.dedup_results(results)
        self.assertEqual(len(out), 3)
        self.assertFalse(out[0].get("_dedup"))
        self.assertFalse(out[1].get("_dedup"))
        self.assertTrue(out[2]["_dedup"])

    def test_window_limits_lookback(self):
        results = [
            {"name": "r", "shown": "X" * 200, "full": "X" * 200, "path": "f"},
            {"name": "r", "shown": "Y" * 200, "full": "Y" * 200, "path": "f"},
            {"name": "r", "shown": "Z" * 200, "full": "Z" * 200, "path": "f"},
            {"name": "r", "shown": "X" * 200, "full": "X" * 200, "path": "f"},  # dup of #1, but window=2
        ]
        out = dedup.dedup_results(results, window=2)
        # window=2 only checks results 0 and 1; the last one (index 3) is beyond window
        self.assertEqual(len(out), 4)
        self.assertFalse(out[3].get("_dedup"))  # not deduped because outside window

    def test_empty_results(self):
        self.assertEqual(dedup.dedup_results([]), [])

    def test_single_result_unchanged(self):
        results = [{"name": "r", "shown": "solo", "full": "solo", "path": ""}]
        out = dedup.dedup_results(results)
        self.assertEqual(len(out), 1)
        self.assertFalse(out[0].get("_dedup"))


class TestDedupInContextBuild(unittest.TestCase):
    """Dedup is applied in context.build() before tool results go into the prompt."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)
        # Small window so results fill up fast
        os.environ["HARNESS_CONTEXT_TOKENS"] = "32000"
        self.addCleanup(os.environ.pop, "HARNESS_CONTEXT_TOKENS", None)

    def test_two_identical_reads_collapse_in_context(self):
        self.store.add_tool_result("read_file", "short content", "short content", "a.py")
        self.store.add_tool_result("read_file", "short content", "short content", "a.py")
        text = "\n".join(m["content"] for m in context.build(self.store, "b"))
        # The second read should be a reference, not duplicated content
        self.assertIn("same as result", text)
        # "short content" appears once from the first result, the dedup ref has "read_file" not the content
        count = text.count("short content")
        self.assertEqual(count, 1)  # only in the first result's shown text

    def test_different_reads_pass_through(self):
        self.store.add_tool_result("read_file", "alpha", "alpha", "a.py")
        self.store.add_tool_result("read_file", "beta", "beta", "b.py")
        text = "\n".join(m["content"] for m in context.build(self.store, "b"))
        self.assertIn("alpha", text)
        self.assertIn("beta", text)
        self.assertNotIn("same as result", text)


class TestDedupWithAgent(unittest.IsolatedAsyncioTestCase):
    """End-to-end: two identical tool calls in a row should produce a dedup reference."""

    async def test_identical_reads_collapse(self):
        folder = tempfile.mkdtemp()
        ws = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, ws, True)

        # Create a file with known content
        file_content = "Hello, this is file content for dedup testing.\n" * 10
        with open(os.path.join(ws, "dedup_test.txt"), "w") as fh:
            fh.write(file_content)

        agent = LeanAgent("dedup_test", ScriptModel(scripts=[
            [
                {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "dedup_test.txt"}},
            ]
        ]), folder=folder)
        agent.on_connect(_Conn(auto_allow=True))
        from harness.agent.tools import Tools
        agent.tools = Tools("", set(), workspace=ws, permission="allow")
        from harness.agent.workspace import workspace_builtins, EditStore
        for tool in workspace_builtins(ws, EditStore()):
            agent.tools.add(tool)

        opened = await agent.new_session(cwd=ws)
        store = agent.stores[opened.session_id]

        # First read
        call1 = {"id": "r1", "function": {"name": "read_file", "arguments": '{"path": "dedup_test.txt"}'}}
        shown1 = await agent._use_tool(opened.session_id, store, call1)

        # Second read — same args, same output
        call2 = {"id": "r2", "function": {"name": "read_file", "arguments": '{"path": "dedup_test.txt"}'}}
        shown2 = await agent._use_tool(opened.session_id, store, call2)

        # Check that the context includes a dedup reference
        text = "\n".join(m["content"] for m in context.build(store, "dedup_test"))
        self.assertIn("same as result", text)


class TestDedupIntegration(unittest.TestCase):
    """Verify the integration point: dedup is called in context.build() tool results section."""

    def test_dedup_module_is_importable_from_context(self):
        """The dedup module should be importable and have the expected interface."""
        from harness.agent import dedup as d
        self.assertTrue(hasattr(d, "dedup_results"))
        self.assertTrue(callable(d.dedup_results))

    def test_dedup_with_path_in_reference(self):
        """Dedup reference includes the tool name and slot number."""
        results = [
            {"name": "read_file", "shown": "content here", "full": "content here", "path": "/tmp/f.py"},
            {"name": "read_file", "shown": "content here", "full": "content here", "path": "/tmp/f.py"},
        ]
        out = dedup.dedup_results(results)
        ref = out[1]["shown"]
        self.assertIn("read_file", ref)
        self.assertIn("same as result 1", ref)


if __name__ == "__main__":
    unittest.main()
