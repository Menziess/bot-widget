"""Threshold-triggered batch stubbing of old tool results.

Below the RESULT_SHARE pool every result stays verbatim; once the total
crosses it, all results older than the newest RESULT_KEEP flip to stubs in
one build, the newest stay verbatim, and a second build with no new tool call
emits identical result sections.
"""

import shutil
import tempfile
import unittest

from harness.agent import context
from harness.agent.context import build
from harness.agent.store import SessionStore


def _sections(built):
    return [m["content"] for m in built if "Earlier tool results" in m["content"]]


class BatchStubbing(unittest.TestCase):
    def _store(self, count, body_len):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        for i in range(count):
            text = f"head{i} " + "x" * body_len + f" TAIL{i}"
            store.add_tool_result(f"tool{i}", text, text)
        return store

    def test_below_threshold_all_verbatim_and_stable(self):
        store = self._store(context.RESULT_KEEP + 2, 1000)  # ~8k chars, under the pool
        before = store.tool_results(None)
        first = _sections(build(store, "Test", model_window=32000))
        second = _sections(build(store, "Test", model_window=32000))
        self.assertEqual(first, second)
        self.assertTrue(first)
        self.assertNotIn("(shortened)", first[0])
        self.assertIn("TAIL0", first[0])
        self.assertEqual(store.tool_results(None), before, "no row may be stubbed below the threshold")

    def test_above_threshold_all_older_flip_in_one_build(self):
        store = self._store(context.RESULT_KEEP + 3, 4000)  # ~36k chars, over the pool
        before = store.tool_results(None)
        first = _sections(build(store, "Test", model_window=32000))
        rows = store.tool_results(None)
        for row, original in zip(rows[:3], before[:3], strict=True):
            self.assertIn("(shortened)", row["shown"])
            self.assertNotIn("TAIL", row["shown"])
            self.assertEqual(row["full"], original["full"], "the complete answer stays in full")
        for row, original in zip(rows[3:], before[3:], strict=True):
            self.assertEqual(row["shown"], original["shown"], "newest RESULT_KEEP stay verbatim")
        self.assertTrue(first)
        self.assertIn("TAIL8", first[0])
        self.assertNotIn("TAIL0", first[0])
        self.assertEqual(first, _sections(build(store, "Test", model_window=32000)),
                         "a second build with no new tool call must emit identical result sections")

    def test_pool_below_threshold_keeps_all_verbatim(self):
        store = self._store(3, 100)  # total ~300 chars, pool is 3000 at budget 10000
        text, _ = context._tool_result_pool(store, budget=10000, result_keep=1, used=0)
        self.assertNotIn("(shortened)", text)
        self.assertIn("TAIL0", text)
        self.assertIn("TAIL2", text)

    def test_pool_above_threshold_stubs_only_older(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add_tool_result("tool0", "head0 " + "x" * 4000 + " TAIL0", "head0 " + "x" * 4000 + " TAIL0")
        for i in (1, 2):  # small kept results ride verbatim; the total still crosses the pool
            store.add_tool_result(f"tool{i}", f"head{i} ok TAIL{i}", f"head{i} ok TAIL{i}")
        text, _ = context._tool_result_pool(store, budget=10000, result_keep=2, used=0)
        self.assertIn("(shortened)", text)
        self.assertNotIn("TAIL0", text)
        self.assertIn("TAIL1", text)
        self.assertIn("TAIL2", text)


if __name__ == "__main__":
    unittest.main()
