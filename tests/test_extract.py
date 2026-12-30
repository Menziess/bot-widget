"""Tests for harness/agent/extract.py pick_lines and its _build_background wrapper.

pick_lines keeps user lines with CAPS-LIKE tokens, remember words, or meaningful
numbers (keeping a user message whole when nothing matches), and bot lines with
tokens or numbers only. They exist so tuning these heuristics does not silently
change what survives compaction without a rolling summary.
"""

import unittest

from harness.agent import extract, memory
from harness.agent.context import _build_background
from harness.agent.extract import pick_lines


def _pick(text, role="user", budget=4000):
    return pick_lines([{"role": role, "text": text}], budget)


class SharedScoringTests(unittest.TestCase):
    def test_memory_and_extract_share_one_scoring_function(self):
        """Should be the same _score_tokens, so tuning it changes both at once."""
        self.assertIs(memory._score_tokens, extract._score_tokens)

    def test_same_scored_tokens_for_the_same_input(self):
        """Should return the same scored tokens from both paths for one input."""
        for text in ("Check DT-1234-ABC for me",
                     "Remember the timeout is 30 seconds, ratio 1.5",
                     "Hello world, how are you",
                     "Pick number 5 please"):
            with self.subTest(text=text):
                self.assertEqual(memory._score_tokens(text), extract._score_tokens(text))
        self.assertIn("DT-1234-ABC", extract._score_tokens("Check DT-1234-ABC for me"))
        self.assertIn("1.5", extract._score_tokens("ratio is 1.5"))
        self.assertNotIn("5", extract._score_tokens("Pick number 5 please"))

    def test_pick_lines_keeps_lines_from_the_shared_tokens(self):
        """Should keep a line whose scored tokens carry a caps or number signal."""
        self.assertEqual(_pick("The count is 42", "bot"), ["The count is 42"])
        self.assertEqual(_pick("The count is 7", "bot"), [])


class PickLinesUserTests(unittest.TestCase):
    def test_caps_token_line(self):
        """Should keep a user line with a CAPS-LIKE token."""
        self.assertEqual(_pick("Check DT-1234-ABC for me"), ["Check DT-1234-ABC for me"])

    def test_token_variants(self):
        """Should keep tokens with two or three dash groups, not plain caps words."""
        self.assertEqual(_pick("ABC-123"), ["ABC-123"])
        self.assertEqual(_pick("ART-456-EFF"), ["ART-456-EFF"])
        self.assertEqual(_pick("ABC123"), ["ABC123"])  # no match: whole message kept

    def test_remember_words(self):
        """Should keep user lines saying remember, keep, note, or save."""
        for text in ("Remember the password", "Keep this in mind",
                     "please save the result", "Note that the value is 42"):
            self.assertEqual(_pick(text), [text])

    def test_meaningful_numbers(self):
        """Should keep two-digit, decimal, and year numbers, not single digits."""
        self.assertEqual(_pick("The timeout is 30 seconds"), ["The timeout is 30 seconds"])
        self.assertEqual(_pick("ratio is 1.5"), ["ratio is 1.5"])
        self.assertEqual(_pick("done in 2026"), ["done in 2026"])
        self.assertEqual(_pick("Pick number 5 please"), ["Pick number 5 please"])  # fallback

    def test_no_match_returns_full_text(self):
        """Should keep a user message whole when no line matches."""
        self.assertEqual(_pick("Hello world, how are you"), ["Hello world, how are you"])

    def test_mixed_lines_keeps_only_matching(self):
        """Should keep only matching lines from a multi-line user message."""
        self.assertEqual(_pick("Check DT-1234-ABC\nJust chatting today\nNote the value 42"),
                         ["Check DT-1234-ABC", "Note the value 42"])

    def test_empty_lines_skipped_and_duplicates_deduped(self):
        """Should skip blank lines and repeat a matching user line once."""
        self.assertEqual(_pick("First line\n\n\nThird line with DT-1234-ABC"),
                         ["Third line with DT-1234-ABC"])
        self.assertEqual(_pick("DT-1234-ABC\nSome text\nDT-1234-ABC"), ["DT-1234-ABC"])

    def test_content_key_fallback(self):
        """Should read the content key when a message has no text key."""
        self.assertEqual(pick_lines([{"role": "user", "content": "Check DT-1234-ABC"}]),
                         ["Check DT-1234-ABC"])


class PickLinesBotTests(unittest.TestCase):
    def test_token_and_number_lines(self):
        """Should keep bot lines with tokens or meaningful numbers only."""
        self.assertEqual(_pick("Done. DT-1234-ABC was updated.", "bot"),
                         ["Done. DT-1234-ABC was updated."])
        self.assertEqual(_pick("The file has 150 lines.", "bot"), ["The file has 150 lines."])
        self.assertEqual(_pick("Version 2.1 was used.", "bot"), ["Version 2.1 was used."])

    def test_no_match_returns_empty(self):
        """Should drop bot lines without a token or meaningful number."""
        self.assertEqual(_pick("The task is complete.", "bot"), [])
        self.assertEqual(_pick("The answer is 7.", "bot"), [])
        self.assertEqual(_pick("\n\n\n", "bot"), [])

    def test_remember_is_not_a_bot_filter(self):
        """Should not keep a bot line merely for saying remember."""
        self.assertEqual(_pick("Remember to check the file.", "bot"), [])

    def test_mixed_lines(self):
        """Should keep only meaningful bot lines from a multi-line answer."""
        self.assertEqual(_pick("DT-1234-ABC was processed.\nAll done now.\nThe count is 42.", "bot"),
                         ["DT-1234-ABC was processed.", "The count is 42."])


class PickLinesBudgetTests(unittest.TestCase):
    def test_empty_and_blank_messages(self):
        """Should return nothing for no messages or blank text."""
        self.assertEqual(pick_lines([]), [])
        self.assertEqual(pick_lines([{"role": "user", "text": ""},
                                      {"role": "user", "text": "DT-1234-ABC"}]),
                         ["DT-1234-ABC"])

    def test_first_line_always_kept(self):
        """Should keep the first line even when it alone exceeds the budget."""
        self.assertEqual(_pick("Check DT-1234-ABC", budget=5), ["Check DT-1234-ABC"])

    def test_stops_once_budget_would_be_exceeded(self):
        """Should stop adding lines once the kept total would exceed the budget."""
        messages = [{"role": "user", "text": "Check DT-1234-ABC"},
                    {"role": "user", "text": "Note the value 42"}]
        self.assertEqual(pick_lines(messages, 25), ["Check DT-1234-ABC"])

    def test_none_budget_means_default(self):
        """Should treat a None budget as the 4000 default."""
        self.assertEqual(_pick("Check DT-1234-ABC", budget=None), ["Check DT-1234-ABC"])


class BuildBackgroundTests(unittest.TestCase):
    def test_empty_input(self):
        """Should return an empty string for no older turns."""
        self.assertEqual(_build_background([]), "")

    def test_prefix_suffix_and_kept_lines(self):
        """Should wrap kept lines in the BACKGROUND markers."""
        result = _build_background([{"role": "user", "text": "Check DT-1234-ABC for me"}])
        self.assertTrue(result.startswith("[BACKGROUND — earlier turns awaiting a rolling summary:\n"))
        self.assertIn("Check DT-1234-ABC for me", result)
        self.assertTrue(result.rstrip().endswith("]"))

    def test_bot_line_without_meaningful_content_dropped(self):
        """Should drop a bot line with no token or number."""
        result = _build_background([{"role": "bot", "text": "All done now, thanks"}])
        self.assertNotIn("All done now, thanks", result)

    def test_budget_keeps_first_line_only(self):
        """Should not blow a tiny budget with a long matching line."""
        result = _build_background([{"role": "user", "text": "DT-1234-ABC " * 100}], budget=50)
        self.assertLessEqual(len(result.split("\n")), 5)

    def test_interleaved_roles(self):
        """Should keep user fallbacks and meaningful bot lines in order."""
        result = _build_background([
            {"role": "user", "text": "Check DT-1234-ABC for me"},
            {"role": "bot", "text": "Done. 42 files were updated."},
            {"role": "user", "text": "Thanks, that is all"},
        ])
        self.assertIn("Check DT-1234-ABC for me", result)
        self.assertIn("Done. 42 files were updated.", result)
        self.assertIn("Thanks, that is all", result)


if __name__ == "__main__":
    unittest.main()
