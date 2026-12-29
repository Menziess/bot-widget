"""The closing guards read one message once: every closing claim shares a single scan, and a review stays fast."""

import time
import unittest

from harness.agent.turn import Governor, Step, Turn

OFFERED = {"write_file", "shell", "edit"}


def turn(user="hi", **kwargs):
    return Turn(user_text=user, offered=OFFERED, **kwargs)


def step(text):
    return Step(chunks=[text])


CLOSING_500 = ("The file is written, the tests pass, it is done and executed. " * 9)[:500]


class SingleScan(unittest.TestCase):
    def test_every_closing_claim_is_read_in_one_scan(self):
        from harness.agent import obligations as obligations_module

        class CountingScan:
            def __init__(self, real):
                self.real, self.scans = real, 0

            def finditer(self, text):
                self.scans += 1
                return self.real.finditer(text)

        original = obligations_module.CLOSING
        counting = CountingScan(original)
        obligations_module.CLOSING = counting
        try:
            nudge = Governor().review(turn(), step(CLOSING_500))
        finally:
            obligations_module.CLOSING = original
        self.assertIsNotNone(nudge, "the closing message claims work")
        self.assertEqual(counting.scans, 1, "one scan of the closing text for every claim")


class ReviewSpeed(unittest.TestCase):
    def test_a_500_char_closing_message_is_reviewed_in_under_a_millisecond(self):
        self.assertEqual(len(CLOSING_500), 500)
        t = turn("Do the work")
        s = step(CLOSING_500)
        Governor().review(t, s)  # warm up
        start = time.perf_counter()
        for _ in range(50):
            Governor().review(t, s)
        per_review = (time.perf_counter() - start) / 50
        self.assertLess(per_review, 0.001, "a closing message must be reviewed in under a millisecond")


if __name__ == "__main__":
    unittest.main()