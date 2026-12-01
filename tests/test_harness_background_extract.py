"""Tests for the background extract helpers in harness/agent/context.py.

These exercise _extract_user_lines, _extract_bot_lines, _build_background,
_has_token_like, _mentions_remember and _has_meaningful_number. They exist so
that later tuning of these heuristics does not silently change what survives
compaction without a rolling summary (H8 refactor).
"""

import unittest

from harness.agent.context import (
    _build_background,
    _extract_bot_lines,
    _extract_user_lines,
    _has_meaningful_number,
    _has_token_like,
    _mentions_remember,
)

# ── Helpers ──────────────────────────────────────────────────────────


class HasTokenLikeTests(unittest.TestCase):

    def test_caps_token_with_dash(self):
        self.assertTrue(_has_token_like("DT-1234-ABC"))
        self.assertTrue(_has_token_like("ABC-123"))

    def test_all_caps_no_dash(self):
        self.assertFalse(_has_token_like("ABC123"))

    def test_lowercase(self):
        self.assertFalse(_has_token_like("abc-def-ghi"))

    def test_mixed_caps_and_text(self):
        self.assertTrue(_has_token_like("Please check DT-1234-ABC now"))

    def test_single_word_caps(self):
        self.assertFalse(_has_token_like("HELLO"))

    def test_no_caps_token(self):
        self.assertFalse(_has_token_like("just a normal sentence"))

    def test_three_group_token(self):
        self.assertTrue(_has_token_like("ART-456-EFF"))

    def test_token_with_leading_text(self):
        self.assertTrue(_has_token_like("ref DT-99-XY is the one"))


class MentionsRememberTests(unittest.TestCase):

    def test_uppercase_remember(self):
        self.assertTrue(_mentions_remember("Remember this"))

    def test_lowercase_keep(self):
        self.assertTrue(_mentions_remember("keep this note"))

    def test_save_in_sentence(self):
        self.assertTrue(_mentions_remember("please save the result"))

    def test_no_remember_word(self):
        self.assertFalse(_mentions_remember("just a regular sentence"))

    def test_case_insensitive_note(self):
        self.assertTrue(_mentions_remember("Note that the value is 42"))

    def test_numbers_only(self):
        self.assertFalse(_mentions_remember("The numbers are 123 456"))


class HasMeaningfulNumberTests(unittest.TestCase):

    def test_two_digit_number(self):
        self.assertTrue(_has_meaningful_number("version 12"))

    def test_decimal(self):
        self.assertTrue(_has_meaningful_number("ratio is 1.5"))

    def test_three_digit_number(self):
        self.assertTrue(_has_meaningful_number("count 100"))

    def test_single_digit_no_match(self):
        self.assertFalse(_has_meaningful_number("pick number 5"))

    def test_float_like(self):
        self.assertTrue(_has_meaningful_number("3.14 is the value"))

    def test_no_number(self):
        self.assertFalse(_has_meaningful_number("just words here"))

    def test_large_number(self):
        self.assertTrue(_has_meaningful_number("id is 1234567"))

    def test_year_is_meaningful(self):
        self.assertTrue(_has_meaningful_number("done in 2026"))


# ── User line extraction ────────────────────────────────────────────


class ExtractUserLinesTests(unittest.TestCase):

    def test_caps_token_line(self):
        result = _extract_user_lines("Check DT-1234-ABC for me")
        self.assertEqual(result, ["Check DT-1234-ABC for me"])

    def test_remember_line(self):
        result = _extract_user_lines("Remember the password")
        self.assertEqual(result, ["Remember the password"])

    def test_meaningful_number_line(self):
        result = _extract_user_lines("The timeout is 30 seconds")
        self.assertEqual(result, ["The timeout is 30 seconds"])

    def test_no_match_returns_full_text(self):
        result = _extract_user_lines("Hello world, how are you")
        self.assertEqual(result, ["Hello world, how are you"])

    def test_mixed_lines_keeps_only_matching(self):
        text = (
            "Check DT-1234-ABC\n"
            "Just chatting today\n"
            "Note the value 42"
        )
        result = _extract_user_lines(text)
        self.assertEqual(result, ["Check DT-1234-ABC", "Note the value 42"])

    def test_empty_lines_skipped(self):
        text = "First line\n\n\nThird line with DT-1234-ABC"
        result = _extract_user_lines(text)
        self.assertEqual(result, ["Third line with DT-1234-ABC"])

    def test_duplicate_lines_deduplicated(self):
        text = "DT-1234-ABC\nSome text\nDT-1234-ABC"
        result = _extract_user_lines(text)
        self.assertEqual(result, ["DT-1234-ABC"])

    def test_single_digit_not_meaningful(self):
        result = _extract_user_lines("Pick number 5 please")
        self.assertEqual(result, ["Pick number 5 please"])

    def test_keep_synonym(self):
        result = _extract_user_lines("Keep this in mind")
        self.assertEqual(result, ["Keep this in mind"])

    def test_save_synonym(self):
        result = _extract_user_lines("Save the configuration")
        self.assertEqual(result, ["Save the configuration"])


# ── Bot line extraction ─────────────────────────────────────────────


class ExtractBotLinesTests(unittest.TestCase):

    def test_caps_token_line_kept(self):
        result = _extract_bot_lines("Done. DT-1234-ABC was updated.")
        self.assertEqual(result, ["Done. DT-1234-ABC was updated."])

    def test_meaningful_number_line_kept(self):
        result = _extract_bot_lines("The file has 150 lines.")
        self.assertEqual(result, ["The file has 150 lines."])

    def test_decimal_line_kept(self):
        result = _extract_bot_lines("Version 2.1 was used.")
        self.assertEqual(result, ["Version 2.1 was used."])

    def test_no_match_returns_empty(self):
        result = _extract_bot_lines("The task is complete.")
        self.assertEqual(result, [])

    def test_mixed_lines_keeps_only_meaningful(self):
        text = (
            "DT-1234-ABC was processed.\n"
            "All done now.\n"
            "The count is 42."
        )
        result = _extract_bot_lines(text)
        self.assertEqual(result, ["DT-1234-ABC was processed.", "The count is 42."])

    def test_empty_lines_skipped(self):
        text = "DT-1234-ABC\n\n\nAll done"
        result = _extract_bot_lines(text)
        self.assertEqual(result, ["DT-1234-ABC"])

    def test_all_empty_returns_empty(self):
        result = _extract_bot_lines("\n\n\n")
        self.assertEqual(result, [])

    def test_remember_not_a_bot_filter(self):
        """Bot lines with 'remember' do NOT match (remember is user-only)."""
        result = _extract_bot_lines("Remember to check the file.")
        self.assertEqual(result, [])

    def test_single_digit_not_meaningful(self):
        result = _extract_bot_lines("The answer is 7.")
        self.assertEqual(result, [])


# ── _build_background end-to-end ────────────────────────────────────


class BuildBackgroundTests(unittest.TestCase):

    def test_empty_input(self):
        self.assertEqual(_build_background([]), "")

    def test_simple_user_message(self):
        messages = [{"role": "user", "text": "Check DT-1234-ABC for me"}]
        result = _build_background(messages)
        self.assertIn("[BACKGROUND", result)
        self.assertIn("Check DT-1234-ABC for me", result)
        self.assertIn("]", result.strip())

    def test_simple_bot_message_with_number(self):
        messages = [{"role": "bot", "text": "The count is 42"}]
        result = _build_background(messages)
        self.assertIn("The count is 42", result)

    def test_bot_message_without_meaningful_content(self):
        messages = [{"role": "bot", "text": "All done now, thanks"}]
        result = _build_background(messages)
        self.assertNotIn("All done now, thanks", result)

    def test_budget_respected(self):
        short_text = "DT-1234-ABC " * 100
        messages = [{"role": "user", "text": short_text}]
        result = _build_background(messages, budget=50)
        lines = result.split("\n")
        self.assertLessEqual(len(lines), 5)

    def test_prefix_and_suffix_present(self):
        messages = [{"role": "user", "text": "Hello"}]
        result = _build_background(messages)
        self.assertTrue(result.startswith(
            "[BACKGROUND — earlier turns awaiting a rolling summary:\n"))
        self.assertTrue(result.rstrip().endswith("]"))

    def test_empty_text_skipped(self):
        messages = [
            {"role": "user", "text": ""},
            {"role": "user", "text": "DT-1234-ABC"},
        ]
        result = _build_background(messages)
        self.assertIn("DT-1234-ABC", result)

    def test_multiple_roles_interleaved(self):
        messages = [
            {"role": "user", "text": "Check DT-1234-ABC for me"},
            {"role": "bot", "text": "Done. 42 files were updated."},
            {"role": "user", "text": "Thanks, that is all"},
        ]
        result = _build_background(messages)
        self.assertIn("Check DT-1234-ABC for me", result)
        self.assertIn("Done. 42 files were updated.", result)
        # "Thanks, that is all" has no token/number/remember → full fallback
        self.assertIn("Thanks, that is all", result)


if __name__ == "__main__":
    unittest.main()
