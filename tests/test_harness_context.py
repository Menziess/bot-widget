"""Hard cap in context.build(): a prompt over the window is trimmed and warned, never refused."""

import json
import shutil
import tempfile
import unittest
from unittest import mock

from harness.agent import context
from harness.agent.store import SessionStore


class BudgetHardCap(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def _seed(self, pairs: int = 10) -> None:
        for i in range(pairs):
            self.store.add("user", f"question {i} " + "word " * 50)
            self.store.add("bot", f"answer {i} " + "word " * 50)
        self.store.add("user", "LAST-QUESTION-123")
        self.store.add_tool_result("read_file", "result " + "x " * 2000, "full")

    def test_budget_hard_cap(self):
        """Should complete at a 1000-token window, keep the newest turn, drop older ones, and warn."""
        self._seed()
        built = context.build(self.store, "Ada", model_window=1000)
        self.assertIsInstance(built, list)
        self.assertTrue(built)
        text = "\n".join(message["content"] for message in built if message["role"] != "system")
        self.assertIn("LAST-QUESTION-123", text)
        self.assertNotIn("question 0", text)
        warning = self.store.get("warning")
        self.assertTrue(warning)
        self.assertIn("1000", warning)
        self.assertIn("trimmed", warning)

    def test_budget_hard_cap_fits_when_pinned_fits(self):
        """Should fit prompt plus margin inside an 8192-token window once trimming has run."""
        self.store.set_summary("Earlier.")
        for i in range(6):
            self.store.add("user", f"question {i} " + "字" * 3500)
            self.store.add("bot", f"answer {i} " + "字" * 3500)
        self.store.add("user", "LAST-QUESTION-123")
        built = context.build(self.store, "Ada", model_window=8192)
        estimated = sum(context.estimate(message["content"]) for message in built)
        self.assertLessEqual(estimated + context._hard_cap_margin(8192), 8192)
        self.assertTrue(self.store.get("warning"))
        self.assertIn("LAST-QUESTION-123", "\n".join(message["content"] for message in built))

    def test_budget_hard_cap_short_tool_result_terminates(self):
        """Should terminate and warn when only a short tool result can be shortened under a pinned prefix."""
        messages = [
            {"role": "system", "text": "word " * 2000},
            {"role": "user", "text": "LAST-QUESTION-123"},
            {"role": "tool", "text": "result " + "y " * 27},
        ]
        context._enforce_hard_cap(messages, len(messages), 1000, None, self.store)
        self.assertEqual(messages[1]["text"], "LAST-QUESTION-123")
        self.assertLess(len(messages[2]["text"]), 61)
        warning = self.store.get("warning")
        self.assertTrue(warning)
        self.assertIn("pinned prefix alone still exceeds the window", warning)

    def test_no_warning_when_prompt_fits(self):
        """Should leave no warning when the prompt fits the window."""
        self.store.add("user", "hi")
        context.build(self.store, "Ada", model_window=32000)
        self.assertEqual(self.store.get("warning"), "")


class CacheBreakGuard(unittest.TestCase):
    """Two consecutive builds with no store changes share the prefix up to the per-turn tail."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)
        for i in range(26):
            self.store.add("user", f"remember PROJECT-X{i} budget {42 + i}")
            self.store.add("bot", f"noted PROJECT-X{i} budget {42 + i}")
        self.store.add_tool_result("read_file", "first result", "first result")
        self.store.add_tool_result("read_file", "second result", "second result")

    def _prefix(self, built):
        return json.dumps([m for m in built if m.get("cache") is True])

    def test_two_builds_share_identical_prefix_up_to_the_tail(self):
        """Should give byte-identical cache-marked prefixes and the same tool-result pool."""
        first = context.build(self.store, "Ada", model_window=32000)
        second = context.build(self.store, "Ada", model_window=32000)
        self.assertTrue(any(m.get("cache") is True for m in first), "no cache-marked prefix to compare")
        self.assertEqual(self._prefix(first), self._prefix(second),
                         "the prefix must not move between two builds with no store changes")
        pool = [m["content"] for m in first if m["content"].startswith("Earlier tool results")]
        self.assertTrue(pool, "the tool result pool must be present to guard")
        self.assertEqual(pool, [m["content"] for m in second
                                if m["content"].startswith("Earlier tool results")],
                         "the tool result pool must be byte-identical when unchanged")

    def test_guard_skips_recomputing_the_background_extract(self):
        """Should not recompute the background extract when its inputs are unchanged."""
        with mock.patch.object(context, "_build_background",
                                wraps=context._build_background) as extract:
            context.build(self.store, "Ada", model_window=32000)
            context.build(self.store, "Ada", model_window=32000)
        self.assertEqual(extract.call_count, 1)

    def test_new_tool_result_rebuilds_the_pool(self):
        """Should include a newly stored tool result instead of reusing the old pool bytes."""
        context.build(self.store, "Ada", model_window=32000)
        self.store.add_tool_result("read_file", "third result", "third result")
        built = context.build(self.store, "Ada", model_window=32000)
        self.assertIn("third result", "\n".join(m["content"] for m in built))


if __name__ == "__main__":
    unittest.main()
