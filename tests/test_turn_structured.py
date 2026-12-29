"""Obligations discharged by structured facts: which tools ran, in what order.

The guards in harness.agent.obligations never decide from the last 200 characters of
closing text whether an obligation is met. Discharge is `Turn.called` plus the order
in `Turn.history`: a checker only counts when it ran after the last change.
"""

import json
import unittest

from harness.agent.obligations import ClaimGuard, EffectGuard, Governor, ReceiptGuard, ReviewGuard
from harness.agent.turn import Step, Turn

OFFERED = {"write_file", "shell", "edit", "read_file", "search", "browser_measure"}


def turn(**kwargs):
    return Turn(user_text="hi", offered=OFFERED, **kwargs)


def step(text="", *names):
    calls = [{"id": name, "function": {"name": name, "arguments": json.dumps({"n": 1})}} for name in names]
    return Step(chunks=[text], calls=calls)


def recorded(*names):
    t = turn()
    t.record(names)
    return t


class RecordOrder(unittest.TestCase):
    def test_record_keeps_order_and_called(self):
        t = recorded("read_file", "edit", "shell")
        self.assertEqual(t.history, ["read_file", "edit", "shell"])
        self.assertEqual(t.called, {"read_file", "edit", "shell"})
        self.assertFalse(t.unchecked, "the shell ran after the edit")

    def test_a_checker_before_the_change_does_not_verify_it(self):
        t = recorded("read_file", "edit")
        self.assertTrue(t.unchecked)
        self.assertFalse(t.checked_since_change())
        self.assertTrue(t.needs_check)

    def test_a_checker_after_the_change_verifies_it(self):
        t = recorded("edit", "read_file")
        self.assertFalse(t.unchecked)
        self.assertTrue(t.checked_since_change())

    def test_record_accepts_a_generator_and_skips_empty_names(self):
        t = turn()
        t.record(iter(["", "edit", ""]))
        self.assertEqual(t.history, ["edit"])
        self.assertTrue(t.unchecked)


class StructuredDischarge(unittest.TestCase):
    def test_done_claim_needs_a_checker_after_the_change_not_before_it(self):
        before = recorded("read_file", "edit")
        self.assertEqual(Governor().review(before, step("Done, the bug is fixed.")).code, "claim")
        after = recorded("edit", "read_file")
        self.assertEqual(Governor().review(after, step("Done, the bug is fixed.")).code,
                         "Before ending, confirm the result: say what changed and what you checked, then end.",
                         "verified: one confirmation round, not a re-check")

    def test_receipt_fires_only_when_the_last_change_is_unchecked(self):
        self.assertEqual(ReceiptGuard().review(recorded("edit"), step("I changed it.")).code, "receipt")
        self.assertIsNone(ReceiptGuard().review(recorded("edit", "shell"), step("I changed it.")))
        self.assertIsNone(ReceiptGuard().review(recorded("edit", "read_file"), step("I changed it.")))

    def test_write_claim_needs_a_writer_not_any_tool(self):
        self.assertIsNotNone(ClaimGuard().review(turn(called={"list_dir"}), step("The file is written.")))
        self.assertIsNone(ClaimGuard().review(turn(called={"write_file"}), step("The file is written.")))

    def test_review_guard_needs_a_change_and_a_check(self):
        self.assertIsNone(ReviewGuard().review(recorded("read_file"), step("Done.")))
        self.assertIsNone(ReviewGuard().review(recorded("edit"), step("Done.")),
                           "unverified: receipt/claim own it")
        self.assertIsNotNone(ReviewGuard().review(recorded("edit", "shell"), step("Done.")))

    def test_memory_write_after_a_verified_edit_does_not_unverify_it(self):
        t = recorded("edit", "read_file", "memory_write")
        self.assertFalse(t.unchecked)
        self.assertFalse(t.needs_check)
        self.assertTrue(t.checked_since_change(), "memory_write is not a file change needing a checker")
        self.assertIsNone(ReceiptGuard().review(t, step("I changed it.")))
        self.assertEqual(Governor().review(t, step("Done, the bug is fixed.")).code,
                         "Before ending, confirm the result: say what changed and what you checked, then end.",
                         "verified edit: review confirmation, not a claim nudge")

    def test_memory_forget_after_a_verified_edit_does_not_unverify_it(self):
        t = recorded("edit", "shell", "memory_forget")
        self.assertTrue(t.checked_since_change())
        self.assertFalse(t.needs_check)

    def test_memory_write_alone_needs_no_checker(self):
        t = recorded("memory_write")
        self.assertFalse(t.unchecked)
        self.assertTrue(t.checked_since_change())

    def test_memory_write_is_not_a_checker_for_an_edit(self):
        t = recorded("edit", "memory_write")
        self.assertTrue(t.unchecked)
        self.assertTrue(t.needs_check)
        self.assertFalse(t.checked_since_change())
        self.assertEqual(ReceiptGuard().review(t, step("I changed it.")).code, "receipt")

    def test_memory_write_before_an_edit_does_not_verify_it(self):
        t = recorded("memory_write", "edit")
        self.assertTrue(t.unchecked)
        self.assertFalse(t.checked_since_change())

    def test_manual_called_and_unchecked_still_work_without_history(self):
        self.assertTrue(turn(called={"edit"}, unchecked=True).needs_check)
        self.assertFalse(turn(called={"edit"}, unchecked=False).needs_check)
        self.assertTrue(turn(called={"edit"}, unchecked=False).checked_since_change())


class EffectGuardVisualClaims(unittest.TestCase):
    def test_in_the_middle_without_a_browser_measurement_triggers_the_nudge(self):
        nudge = EffectGuard().review(recorded("edit"), step("The button is now in the middle."))
        self.assertIsNotNone(nudge)
        self.assertEqual(nudge.code, "effect")

    def test_in_the_middle_after_a_browser_measurement_is_discharged(self):
        self.assertIsNone(EffectGuard().review(recorded("edit", "browser_measure"),
                                               step("The button is now in the middle.")))

    def test_a_browser_measurement_before_a_later_edit_does_not_discharge(self):
        self.assertIsNotNone(EffectGuard().review(recorded("browser_measure", "edit"),
                                                  step("The button is now in the middle.")))

    def test_a_browser_measurement_before_a_second_edit_does_not_discharge(self):
        self.assertIsNotNone(EffectGuard().review(recorded("edit", "browser_measure", "edit"),
                                                  step("The button is now in the middle.")))

    def test_a_browser_measurement_before_a_shell_change_does_not_discharge(self):
        self.assertIsNotNone(EffectGuard().review(recorded("edit", "browser_measure", "shell"),
                                                  step("The button is now in the middle.")))

    def test_a_browser_measurement_after_a_shell_change_discharges(self):
        self.assertIsNone(EffectGuard().review(recorded("edit", "shell", "browser_measure"),
                                               step("The button is now in the middle.")))


class WholeTextClaims(unittest.TestCase):
    def test_a_done_claim_buried_before_the_last_200_chars_is_still_caught(self):
        said = "Done. " + ("padding " * 30)
        self.assertIsNotNone(ReviewGuard().review(recorded("edit", "shell"), step(said)))

    def test_a_claim_beyond_the_last_200_chars_is_still_caught(self):
        self.assertIsNotNone(Governor().review(turn(), step("Done. " + ("padding " * 30))))


if __name__ == "__main__":
    unittest.main()
