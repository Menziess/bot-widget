"""The stage every answer passes through, and the cost of passing: it runs on every piece of a streamed answer."""

import random
import re
import unittest
from unittest import mock

from harness import stream_text
from harness.stream_text import _LEAK, _glued, _strip_leak, _tail_cut, collapse_repeats, fold_chunk


def reference(text: str, endings) -> str:
    """What the stage did before it looked only at the end of a text: the same patterns over the whole text."""
    text = _LEAK.sub("", text)
    names = "|".join(re.escape(name) for name in sorted(endings, key=len, reverse=True))
    letter = rf"(?<=[a-z0-9])(?:{names + '|' if names else ''}[a-z]+(?:me|user))+$"
    punct = rf"(?<=[.,;:!?])(?:{names + '|' if names else ''}[a-z]+(?:_[a-z]+)+)$"
    return re.sub(letter + "|" + punct, "", text, flags=re.I)


class SameAnswers(unittest.TestCase):
    def test_looking_only_at_the_end_gives_the_answers_the_whole_text_gave(self):
        pieces = ["Booked.", " ", "\n", "not_for_me", "not_for", "_me", "wait_for_user", "done", "Done", "noteddone",
                  "x", "2026", ".", "WAIT_FOR", "notforme", "undone"]
        rng = random.Random(7)
        for _ in range(3000):
            text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
            for endings in ((), ("done",), ("done", "not_for_me", "wait_for_user")):
                self.assertEqual(_strip_leak(text, endings), reference(text, endings), (text, endings))


class Cost(unittest.TestCase):
    def test_only_the_end_of_a_long_text_is_looked_at(self):
        seen = []

        class Spy:
            def search(self, text):
                seen.append(len(text))
                return _glued(()).search(text)

        text = "word " * 200_000 + ".not_for_menot_for_me"
        self.assertEqual(_tail_cut(Spy(), text), "word " * 200_000 + ".")
        # The window may step back one word boundary, still only the end.
        self.assertLessEqual(max(seen), stream_text._WINDOW + stream_text._EDGE + 1)

    def test_a_run_longer_than_the_window_goes_whole(self):
        text = "Answer." + "not_for_me" * 100
        self.assertEqual(_strip_leak(text, ()), "Answer.")

    def test_a_file_name_split_mid_word_keeps_its_underscore(self):
        # A piece ending inside a backtick-quoted name is not a leak: the
        # next piece completes the word, so no cut may happen yet.
        shown = ""
        for piece in ("- Nieuw: `wip_token", "izer.py`", " klaar"):
            shown = fold_chunk(shown, piece)
        self.assertEqual(shown, "- Nieuw: `wip_tokenizer.py` klaar")

    def test_a_streamed_answer_folds_to_itself_piece_by_piece(self):
        answer = "".join(f"Paragraph {i} with some words.\n\n" for i in range(300))
        shown = ""
        for end in range(0, len(answer) + 7, 7):
            shown = fold_chunk(shown, answer[:end])
        self.assertEqual(shown, answer)


class CJKGlue(unittest.TestCase):
    def test_cjk_glued_to_a_latin_word_is_dropped(self):
        self.assertEqual(fold_chunk('', 'wacht op jouw指令.'), 'wacht op jouw.')
        self.assertEqual(fold_chunk('', 'wel相似 zijn maar niet相同'), 'wel zijn maar niet')
        self.assertEqual(fold_chunk('', "Ik zie geen '指令' hier"), "Ik zie geen '指令' hier")
        self.assertEqual(fold_chunk('', '你好，世界'), '你好，世界')
        self.assertEqual(fold_chunk(fold_chunk('', 'jouw'), '指令'), 'jouw')
        for text in ("使用Python处理数据", "Python的列表", "API接口", "de API接口 werkt"):
            with self.subTest(text=text):
                self.assertEqual(fold_chunk('', text), text, "a name or a Chinese phrase stays")

    def test_only_the_new_end_is_scanned_for_glued_cjk(self):
        seen = []
        real = stream_text._drop_stray_cjk

        def spy(text):
            seen.append(len(text))
            return real(text)

        piece = "woord " * 20_000
        with mock.patch.object(stream_text, "_drop_stray_cjk", spy):
            shown = ""
            for end in range(0, len(piece) + 64, 64):
                shown = fold_chunk(shown, piece[:end])
        self.assertEqual(shown, piece)
        self.assertLessEqual(max(seen), stream_text._CJK_OVERLAP + 64)


class GluedCapital(unittest.TestCase):
    def test_the_pieces_inside_one_model_call_are_kept_as_written(self):
        def fold(*pieces):
            text = ""
            for piece in pieces:
                text = fold_chunk(text, piece)
            return text

        self.assertEqual(fold("`", "Details", "Step", ".tsx", "`"), "`DetailsStep.tsx`")
        self.assertEqual(fold("in web/src/", "Details", "Step", ".tsx"), "in web/src/DetailsStep.tsx")
        self.assertEqual(fold("use", "Context"), "useContext")
        self.assertEqual(fold("mac", "OS"), "macOS")

    def test_another_model_call_still_starts_a_new_paragraph(self):
        self.assertEqual(fold_chunk("Ok.", "Next", new_step=True), "Ok.\n\nNext")
        self.assertEqual(fold_chunk("moet", "Ik", new_step=True), "moet\n\nIk")


class Repeats(unittest.TestCase):
    def test_a_paragraph_the_one_before_says_again_goes_and_the_later_copy_stays(self):
        said = "The script is still running, I am waiting for the result.\n\nThe script is still running, I am waiting for the result!"
        self.assertEqual(collapse_repeats(said), "The script is still running, I am waiting for the result!")
        thrice = "Waiting for the job to end now.\n\n" * 2 + "Waiting for the job to end now."
        self.assertEqual(collapse_repeats(thrice), "Waiting for the job to end now.")

    def test_a_paraphrase_a_short_line_and_a_code_block_stay(self):
        paraphrase = ("The background task for Wednesday 25 November 2026 is still running. I am waiting for the result.\n\n"
                      "The booking job for Wednesday 25 November 2026 is still busy. I am waiting.")
        self.assertEqual(collapse_repeats(paraphrase), paraphrase)
        self.assertEqual(collapse_repeats("Ok.\n\nOk."), "Ok.\n\nOk.")
        code = "Run this:\n\n```sh\nmake test\n```\n\n```sh\nmake test\n```"
        self.assertEqual(collapse_repeats(code), code)
        self.assertEqual(collapse_repeats("One.\n\nTwo is different here.\n\nThree is not like it."),
                         "One.\n\nTwo is different here.\n\nThree is not like it.")
        self.assertEqual(collapse_repeats(""), "")
