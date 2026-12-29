"""ReviewGuard: a verified change claimed done gets one confirmation round before the turn ends."""

import json
import unittest

from harness.agent.turn import REVIEW_NUDGE, Governor, ReviewGuard, Step, Turn

OFFERED = {"write_file", "shell", "edit", "read_file"}


def turn(user="hi", **kwargs):
    return Turn(user_text=user, offered=OFFERED, **kwargs)


def step(text="", *names):
    calls = [{"id": name, "function": {"name": name, "arguments": json.dumps({"n": 1})}} for name in names]
    return Step(chunks=[text], calls=calls)


class test_review_guard(unittest.TestCase):
    def test_a_verified_change_claimed_done_is_sent_back_for_confirmation(self):
        nudge = Governor().review(turn(called={"edit", "shell"}, unchecked=False),
                                  step("Done, the bug is fixed."))
        self.assertEqual(nudge.code, REVIEW_NUDGE)

    def test_the_confirmation_round_goes_only_once(self):
        governor = Governor()
        asked = turn(called={"write_file"}, unchecked=False)
        self.assertEqual(governor.review(asked, step("Done, written.")).code, REVIEW_NUDGE)
        self.assertIsNone(governor.review(asked, step("Done, written.")))

    def test_a_change_nothing_has_checked_is_left_to_the_receipt_and_claim_guards(self):
        nudge = Governor().review(turn(called={"edit"}, unchecked=True), step("Done, the bug is fixed."))
        self.assertEqual(nudge.code, "claim")

    def test_a_turn_that_changed_nothing_gets_no_confirmation(self):
        self.assertIsNone(Governor().review(turn(called={"read_file"}, unchecked=False), step("Done.")))

    def test_a_failed_tool_does_not_get_a_confirmation(self):
        nudge = Governor().review(turn(called={"edit"}, unchecked=False, tool_failed=True), step("Done."))
        self.assertEqual(nudge.code, "failed_tool")

    def test_a_question_is_not_a_done_claim(self):
        self.assertIsNone(Governor().review(turn(called={"edit"}, unchecked=False), step("Is it done?")))

    def test_a_step_with_calls_is_not_a_closing_step(self):
        self.assertIsNone(ReviewGuard().review(turn(called={"edit"}, unchecked=False),
                                               step("Done.", "shell")))

    def test_budget_warning_does_not_change_governor_decisions(self):
        warned = turn(called={"edit"}, unchecked=False,
                      budget_warning="Context budget exceeded: trimmed 3 older message(s).")
        plain = turn(called={"edit"}, unchecked=False)
        self.assertEqual(Governor().review(warned, step("Done, the bug is fixed.")).code, REVIEW_NUDGE)
        self.assertEqual(Governor().review(plain, step("Done, the bug is fixed.")).code, REVIEW_NUDGE)
        self.assertIsNone(Governor().review(warned, step("Context budget warning: older turns were trimmed to fit.")))

    def test_the_guard_reads_the_whole_message_not_just_the_last_200_chars(self):
        said = "Done. " + ("padding " * 30)
        self.assertIsNotNone(ReviewGuard().review(turn(called={"edit"}, unchecked=False), step(said)))
        said = ("padding " * 30) + "Done."
        self.assertIsNotNone(ReviewGuard().review(turn(called={"edit"}, unchecked=False), step(said)))
        said = "Done. " + ("padding " * 30)
        self.assertIsNotNone(ReviewGuard().review(turn(called={"edit"}, unchecked=False), step(said)))


if __name__ == "__main__":
    unittest.main()
