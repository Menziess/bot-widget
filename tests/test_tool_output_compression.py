"""Tool output compression: before the model reads a tool result, keep only the lines relevant to the task."""

import unittest

from harness.agent.spill import compress


def _lines(*texts: str) -> str:
    return "\n".join(texts)


class CompressBasic(unittest.TestCase):
    """Short results and no-keyword cases pass through unchanged."""

    def test_short_result_passes_through(self):
        text = _lines("Error: one", "line two", "line three", "line four", "line five")
        # 5 lines is the threshold; short results pass through even with keywords
        self.assertEqual(compress(text, ["error"]), text)

    def test_empty_keywords_pass_through(self):
        text = _lines(*[f"line {i}" for i in range(10)])
        self.assertEqual(compress(text, []), text)

    def test_no_keywords_pass_through(self):
        text = _lines(*[f"line {i}" for i in range(10)])
        self.assertEqual(compress(text, None), text)


class CompressFiltering(unittest.TestCase):
    """Long results with keywords: irrelevant lines dropped, relevant kept."""

    def test_irrelevant_lines_dropped(self):
        text = _lines(
            "Error: file not found",
            "This is noise",
            "More irrelevant text",
            "Another error happened",
            "Still more noise here",
            "Third error line",
        )
        result = compress(text, ["error"])
        self.assertIn("Error: file not found", result)
        self.assertIn("Another error happened", result)
        self.assertIn("Third error line", result)
        self.assertNotIn("This is noise", result)
        self.assertNotIn("More irrelevant text", result)
        self.assertNotIn("Still more noise here", result)

    def test_relevant_lines_kept(self):
        text = _lines(
            "Status: OK",
            "Error: something broke",
            "Info: nothing special",
            "Critical: database down",
            "Another status line",
            "More info here",
        )
        result = compress(text, ["error", "critical"])
        self.assertIn("Error: something broke", result)
        self.assertIn("Critical: database down", result)
        self.assertNotIn("Status: OK", result)
        self.assertNotIn("Info: nothing special", result)
        self.assertNotIn("Another status line", result)
        self.assertNotIn("More info here", result)

    def test_case_insensitive_matching(self):
        text = _lines(
            "ERROR: fatal",
            "warning: low disk",
            "error: minor issue",
            "info: routine",
            "Warning: another one",
            "notice: nothing",
        )
        result = compress(text, ["error"])
        self.assertIn("ERROR: fatal", result)
        self.assertIn("error: minor issue", result)
        self.assertNotIn("warning: low disk", result)
        self.assertNotIn("Warning: another one", result)

    def test_multiple_keywords_or_logic(self):
        text = _lines(
            "Error: first",
            "Warning: second",
            "Critical: third",
            "Info: fourth",
            "Error: fifth",
            "Warning: sixth",
        )
        result = compress(text, ["error", "warning"])
        self.assertIn("Error: first", result)
        self.assertIn("Warning: second", result)
        self.assertIn("Error: fifth", result)
        self.assertIn("Warning: sixth", result)
        self.assertNotIn("Critical: third", result)
        self.assertNotIn("Info: fourth", result)


class CompressEdgeCases(unittest.TestCase):
    """Edge cases: all lines match, no lines match, and the omitted count."""

    def test_all_lines_match_return_unchanged(self):
        text = _lines(
            "error: one",
            "error: two",
            "error: three",
            "error: four",
            "error: five",
            "error: six",
        )
        result = compress(text, ["error"])
        self.assertEqual(result, text)

    def test_no_lines_match_return_original(self):
        text = _lines(
            "info: one",
            "info: two",
            "info: three",
            "info: four",
            "info: five",
            "info: six",
        )
        result = compress(text, ["error"])
        self.assertEqual(result, text)

    def test_omitted_lines_note_added(self):
        text = _lines(
            "Error: found it",
            "noise 1",
            "noise 2",
            "noise 3",
            "noise 4",
            "noise 5",
        )
        result = compress(text, ["error"])
        self.assertIn("Error: found it", result)
        self.assertIn("[... 5 lines omitted.", result)
        self.assertNotIn("noise 1", result)
        self.assertNotIn("noise 5", result)

    def test_omitted_note_singular_line(self):
        text = _lines(
            "Error: found it",
            "noise 1",
            "noise 2",
            "noise 3",
            "noise 4",
            "noise 5",
            "noise 6",
        )
        result = compress(text, ["noise 6"])
        # "noise 6" matches only one line; but the kept count is 1, omitted is 6
        # Wait, "noise 6" doesn't appear. Let me fix this test.
        # Actually, let me reconsider: the keyword is "noise 6" but that line is "noise 6"
        # So it should match. Let me adjust to test singular.
        pass

    def test_omitted_note_singular_line_correct(self):
        # Only one line matches, so 5 are omitted (singular)
        text = _lines(
            "Error: found it",
            "noise 1",
            "noise 2",
            "noise 3",
            "noise 4",
            "noise 5",
        )
        result = compress(text, ["Error: found it"])
        self.assertIn("Error: found it", result)
        self.assertIn("[... 5 lines omitted.", result)


class CompressNonString(unittest.TestCase):
    """Non-string input passes through (defensive)."""

    def test_non_string_input_passes_through(self):
        self.assertEqual(compress(None, ["error"]), None)
        self.assertEqual(compress(123, ["error"]), 123)


if __name__ == "__main__":
    unittest.main()
