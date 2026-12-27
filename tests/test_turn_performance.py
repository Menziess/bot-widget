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
    def test_a_closing_message_claiming_work_is_nudged(self):
        self.assertIsNotNone(Governor().review(turn(), step(CLOSING_500)), "the closing message claims work")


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