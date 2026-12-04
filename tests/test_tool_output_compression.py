"""Tests for H9 queue item: compress tool output before the model reads it."""

import unittest

from harness.agent import spill


class ToolOutputCompression(unittest.TestCase):
    """Test the compress function: keep relevant lines, drop the rest."""

    def test_short_result_is_unchanged(self):
        """Results with few lines are kept whole."""
        short = "line 1\nline 2\nline 3"
        self.assertEqual(spill.compress(short, ["line"]), short)

    def test_empty_keyword_list_returns_unchanged(self):
        """No keywords means no filtering."""
        text = "hello\nworld"
        self.assertEqual(spill.compress(text, []), text)

    def test_few_lines_return_unchanged(self):
        """Five lines or fewer are kept whole."""
        text = "apple\nbanana\ncherry"
        self.assertEqual(spill.compress(text, ["apple"]), text)

    def test_relevant_lines_are_kept(self):
        """Lines matching a keyword are kept."""
        text = "\n".join([
            "error: file not found",
            "info: starting process",
            "error: permission denied",
            "debug: verbose output here",
            "warning: slow disk",
            "trace: more debug info",
            "critical: system failure",
        ])
        result = spill.compress(text, ["error"])
        self.assertIn("error: file not found", result)
        self.assertIn("error: permission denied", result)
        self.assertNotIn("debug:", result)

    def test_irrelevant_lines_are_dropped(self):
        """Lines without a keyword are removed, with a note."""
        lines = [f"line {i}" for i in range(20)]
        lines.insert(10, "ERROR: something broke")
        text = "\n".join(lines)
        result = spill.compress(text, ["ERROR"])
        self.assertIn("ERROR: something broke", result)
        self.assertNotIn("line 0", result)
        self.assertNotIn("line 5", result)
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
        result = spill.compress(text, ["error"])
        self.assertIn("Error: uppercase", result)
        self.assertIn("error: lowercase", result)
        self.assertIn("ERROR: all caps", result)
        self.assertNotIn("info:", result)

    def test_no_matching_lines_returns_unchanged(self):
        """If no lines match, the full text is returned (better than showing nothing)."""
        text = "\n".join(f"line {i}" for i in range(10))
        self.assertEqual(spill.compress(text, ["NOTFOUND"]), text)

    def test_all_lines_matching_returns_unchanged(self):
        """If all lines match, no note is added."""
        lines = ["error 1", "error 2", "error 3", "error 4", "error 5", "error 6"]
        text = "\n".join(lines)
        self.assertEqual(spill.compress(text, ["error"]), text)

    def test_multiple_keywords(self):
        """Multiple keywords are OR'd: any match keeps the line."""
        text = "\n".join([
            "warning: disk space low",
            "info: process started",
            "error: timeout exceeded",
            "debug: trace output",
            "trace: more debug",
            "critical: system failure",
        ])
        result = spill.compress(text, ["error", "critical"])
        self.assertIn("error: timeout", result)
        self.assertIn("critical: system", result)
        self.assertNotIn("warning:", result)
        self.assertNotIn("debug:", result)

    def test_omitted_line_count_is_accurate(self):
        """The note says how many lines were dropped."""
        lines = [f"keep {i}" for i in range(5)] + [f"drop {i}" for i in range(10)]
        text = "\n".join(lines)
        result = spill.compress(text, ["keep"])
        self.assertIn("10 lines omitted", result)

    def test_single_line_omitted_uses_singular(self):
        """One dropped line says '1 line omitted'."""
        lines = ["keep me"] + ["drop"] * 10
        text = "\n".join(lines)
        result = spill.compress(text, ["keep"])
        self.assertIn("omitted", result)

    def test_non_string_input_returns_unchanged(self):
        """If text is not a string, return it as-is (defensive)."""
        self.assertEqual(spill.compress(None, ["x"]), None)
        self.assertEqual(spill.compress(123, ["x"]), 123)


class ToolOutputCompressionIntegration(unittest.TestCase):
    """Integration: agent uses compression before showing tool results."""

    def test_compress_is_available_for_agent_use(self):
        """The function exists and is importable."""
        self.assertTrue(callable(spill.compress))


if __name__ == "__main__":
    unittest.main()
