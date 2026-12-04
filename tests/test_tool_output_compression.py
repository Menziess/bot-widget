"""H9 queue item: compress tool output before the model reads it.

Before the model sees a tool result, keep only the lines relevant to the current
task (the user's request), by a simple keyword heuristic. Short results and results
without a relevance signal pass through untouched.
"""

import unittest

from harness.agent import spill


class CompressToolOutput(unittest.TestCase):
    """spill.compress(text, query): keep relevant lines, drop the rest."""

    def test_short_result_is_unchanged(self):
        """A result of few lines is kept whole, even with a query."""
        short = "line 1\nline 2\nline 3"
        self.assertEqual(spill.compress(short, "line"), short)

    def test_empty_query_returns_unchanged(self):
        """No query means no filtering."""
        text = "hello\nworld\nmore\nlines\nhere"
        self.assertEqual(spill.compress(text, ""), text)

    def test_few_lines_return_unchanged(self):
        """Five lines or fewer are kept whole."""
        text = "apple\nbanana\ncherry\napple pie\napple tart"
        self.assertEqual(spill.compress(text, "apple"), text)

    def test_relevant_lines_are_kept(self):
        """Lines matching a query keyword are kept."""
        text = "\n".join([
            "error: file not found",
            "info: starting process",
            "error: permission denied",
            "debug: verbose output here",
            "warning: slow disk",
            "trace: more debug info",
            "critical: system failure",
        ])
        result = spill.compress(text, "error")
        self.assertIn("error: file not found", result)
        self.assertIn("error: permission denied", result)
        self.assertNotIn("debug:", result)

    def test_irrelevant_lines_are_dropped_with_a_note(self):
        """Lines without a keyword are removed, and a note says how many."""
        lines = [f"line {i}" for i in range(20)]
        lines.insert(10, "ERROR: something broke")
        text = "\n".join(lines)
        result = spill.compress(text, "ERROR")
        self.assertIn("ERROR: something broke", result)
        # Middle lines with no keyword are gone; the note counts them.
        self.assertNotIn("line 5", result)
        self.assertNotIn("line 15", result)
        self.assertIn("omitted", result)

    def test_case_insensitive_matching(self):
        """Keywords match case-insensitively."""
        text = "\n".join([
            "Error: uppercase",
            "error: lowercase",
            "ERROR: all caps",
            "info: unrelated",
            "more: noise",
            "and: more",
        ])
        result = spill.compress(text, "error")
        self.assertIn("Error: uppercase", result)
        self.assertIn("error: lowercase", result)
        self.assertIn("ERROR: all caps", result)
        self.assertNotIn("info:", result)

    def test_no_matching_lines_returns_unchanged(self):
        """If no lines match, the full text is returned (better than showing nothing)."""
        text = "\n".join(f"line {i}" for i in range(10))
        self.assertEqual(spill.compress(text, "NOTFOUND"), text)

    def test_all_lines_matching_returns_unchanged(self):
        """If all lines match, no note is added."""
        lines = ["error 1", "error 2", "error 3", "error 4", "error 5", "error 6"]
        text = "\n".join(lines)
        self.assertEqual(spill.compress(text, "error"), text)

    def test_multiple_keywords_are_or_d(self):
        """A line with any keyword is kept."""
        text = "\n".join([
            "warning: disk space low",
            "info: process started",
            "error: timeout exceeded",
            "debug: trace output",
            "trace: more debug",
            "critical: system failure",
        ])
        result = spill.compress(text, "error critical")
        self.assertIn("error: timeout", result)
        self.assertIn("critical: system", result)
        # Middle lines with no keyword are dropped.
        self.assertNotIn("debug: trace output", result)
        self.assertNotIn("trace: more debug", result)

    def test_first_and_last_lines_are_always_kept(self):
        """The head and tail of the output survive, so context is never lost."""
        lines = ["HEAD line", "middle one", "middle two", "middle three",
                 "middle four", "middle five", "TAIL line"]
        text = "\n".join(lines)
        result = spill.compress(text, "middle")
        self.assertIn("HEAD line", result)
        self.assertIn("TAIL line", result)

    def test_spill_path_note_is_kept(self):
        """A line that points at the full-output file is never dropped."""
        lines = ["first line", "second line", "third line", "fourth line",
                 "fifth line", "The full output (100 characters) is in /tmp/x.txt."]
        text = "\n".join(lines)
        result = spill.compress(text, "nothingmatches")
        self.assertIn("/tmp/x.txt", result)

    def test_non_string_input_returns_unchanged(self):
        """If text is not a string, return it as-is (defensive)."""
        self.assertEqual(spill.compress(None, "x"), None)

    def test_query_tokens_are_distinctive_only(self):
        """Common short words in the query are not treated as keywords."""
        # "the" and "is" are stopwords; only "database" is distinctive.
        text = "\n".join([
            "the config is fine",
            "database connection refused",
            "the server is up",
            "unrelated noise line",
            "more noise here now",
            "database timeout reached",
        ])
        result = spill.compress(text, "the database is")
        self.assertIn("database connection refused", result)
        self.assertIn("database timeout reached", result)


if __name__ == "__main__":
    unittest.main()
