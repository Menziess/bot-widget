"""Tests for H9: background extract deduplication of repeated tool outputs.

When the same tool output (same file read, same grep, same shell command with the
same args) appears twice in the kept window, the older occurrence is replaced with
a one-line reference such as "read_file path.py: same content as result 1". This
saves context tokens without losing information.

Tests are written first: they fail against the current code, pass after the change.
"""

import os
import shutil
import tempfile
import unittest

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent import context, dedup
from harness.agent.store import SessionStore


class TestDeduplicateResults(unittest.TestCase):
    """Unit tests for the deduplicate_results function."""

    def test_identical_contents_collapse_to_one(self):
        """Two identical reads: newest is kept, older gets a ref."""
        item = {"name": "read_file", "shown": "Hello world", "full": "Hello world", "path": "a.py"}
        results = [item, item]  # newest first
        out = dedup.deduplicate_results(results)
        self.assertEqual(len(out), 2)
        # The newest (first in list) should be kept as-is
        self.assertNotIn("ref", out[0])
        self.assertEqual(out[0]["shown"], "Hello world")
        # The older (second) should have a ref
        self.assertIn("ref", out[1])

    def test_different_contents_pass_through_unchanged(self):
        """Different reads pass through unchanged."""
        results = [
            {"name": "read_file", "shown": "First", "full": "First", "path": "a.py"},
            {"name": "read_file", "shown": "Second", "full": "Second", "path": "b.py"},
        ]
        out = dedup.deduplicate_results(results)
        self.assertEqual(len(out), 2)
        self.assertNotIn("ref", out[0])
        self.assertNotIn("ref", out[1])
        self.assertEqual(out[0]["shown"], "First")
        self.assertEqual(out[1]["shown"], "Second")

    def test_three_results_two_are_duplicates(self):
        """Three results: two identical ones, one different. Older duplicate gets ref."""
        dup = {"name": "read_file", "shown": "Duplicate", "full": "Duplicate", "path": "a.py"}
        unique = {"name": "shell", "shown": "unique output", "full": "unique output", "path": ""}
        results = [dup, unique, dup]  # newest=dup, middle=unique, oldest=dup
        out = dedup.deduplicate_results(results)
        self.assertEqual(len(out), 3)
        # Newest dup is first → kept as-is
        self.assertNotIn("ref", out[0])
        # Unique stays as-is
        self.assertNotIn("ref", out[1])
        # Oldest dup is a duplicate of result 1 → gets a ref
        self.assertIn("ref", out[2])

    def test_ref_points_to_the_newest_match(self):
        """The reference points to the earliest (newest) result index + 1."""
        dup = {"name": "shell", "shown": "same", "full": "same", "path": ""}
        results = [dup, dup, dup]
        out = dedup.deduplicate_results(results)
        # First occurrence (index 0) is kept; refs point to result 1 (index 0 + 1)
        self.assertIn("result 1", out[1]["ref"])
        self.assertIn("result 1", out[2]["ref"])

    def test_empty_list_returns_empty(self):
        self.assertEqual(dedup.deduplicate_results([]), [])

    def test_case_sensitive(self):
        """"hello" and "Hello" are different (case-sensitive hash)."""
        results = [
            {"name": "read_file", "shown": "hello", "full": "hello", "path": "a.py"},
            {"name": "read_file", "shown": "Hello", "full": "Hello", "path": "a.py"},
        ]
        out = dedup.deduplicate_results(results)
        self.assertEqual(len(out), 2)
        self.assertNotIn("ref", out[0])
        self.assertNotIn("ref", out[1])


class TestDedupInBuild(unittest.TestCase):
    """Integration: dedup works within context.build()."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)

    def tearDown(self):
        self.store.close()

    def test_two_identical_reads_collapse_in_context(self):
        """Two identical tool reads in the store → one reference in the built context."""
        self.store.add("user", "hi")
        self.store.add("bot", "ok")
        # Add two identical tool results
        self.store.add_tool_result("read_file", "file content line 1\nfile content line 2",
                                   "file content line 1\nfile content line 2", "")
        self.store.add("user", "next question")
        self.store.add("bot", "answering")
        self.store.add_tool_result("read_file", "file content line 1\nfile content line 2",
                                   "file content line 1\nfile content line 2", "")

        context_msgs = context.build(self.store, "Bench")
        full_text = " ".join(m.get("content", "") for m in context_msgs)
        # Should contain a ref, not the full text twice
        self.assertIn(": same content as result", full_text)

    def test_different_reads_pass_through(self):
        """Different tool results are not collapsed."""
        self.store.add("user", "hi")
        self.store.add("bot", "ok")
        self.store.add_tool_result("read_file", "first file", "first file", "")
        self.store.add_tool_result("shell", "second output", "second output", "")

        context_msgs = context.build(self.store, "Bench")
        full_text = " ".join(m.get("content", "") for m in context_msgs)
        # Both should appear as full results, no refs
        self.assertIn("[read_file]", full_text)
        self.assertIn("[shell]", full_text)
        self.assertNotIn(": same content as result", full_text)


class TestDedupReferenceFormat(unittest.TestCase):
    """The reference string is a short, readable one-liner."""

    def test_ref_format(self):
        """Ref contains tool name and result index."""
        dup = {"name": "grep", "shown": "match", "full": "match", "path": ""}
        results = [dup, dup]
        out = dedup.deduplicate_results(results)
        ref = out[1]["ref"]
        self.assertIn("grep", ref)
        self.assertIn("result 1", ref)


if __name__ == "__main__":
    unittest.main()
