"""The merged LoopDetector.check against the three separate guards it replaces.

The old guards (`stuck`, `failed`, `searched`) are frozen here as the reference: for the same
steps and results, one `check` call must fire on the same steps, and when several budgets are
over at once the reasons come back in priority order (repeat, failed, search). The last test adds
a fourth budget the way the merge makes trivial: one more rule in `check`, one env var, no new
call site in agent.py.
"""

import json
import os
import unittest

from harness.agent.turn import SEARCHES, LoopDetector, LoopReason, Step, call_key


def step(text="", *names):
    calls = [{"id": name, "function": {"name": name, "arguments": json.dumps({"n": 1})}} for name in names]
    return Step(chunks=[text], calls=calls)


def shell_step(command):
    call = {"id": "s", "function": {"name": "shell", "arguments": json.dumps({"command": command})}}
    return Step(chunks=[""], calls=[call])


def _kind(call):
    function = call.get("function") or {}
    name = function.get("name") or ""
    if name != "shell":
        return name
    try:
        words = str(json.loads(function.get("arguments") or "{}").get("command") or "").split()
    except json.JSONDecodeError:
        words = []
    return f"shell {words[0]}" if words else name


class OldLoops:
    """The three separate guards as they were before the merge, frozen as the reference."""

    def __init__(self, repeats, search_steps=0):
        self.repeats = repeats
        self.search_steps = search_steps
        self.recent: list[str] = []
        self.kinds: list[str] = []
        self.searching = 0

    def stuck(self, step):
        self.recent.append("|".join(sorted({call_key(call) for call in step.calls})))
        if self.repeats > 1 and len(self.recent) >= self.repeats and len(set(self.recent[-self.repeats:])) == 1:
            return (step.calls[-1].get("function") or {}).get("name") or "a tool"
        return ""

    def failed(self, step, results):
        if not step.calls or not all(str(result).startswith("The tool failed") for result in results):
            self.kinds.clear()
            return ""
        self.kinds.append("|".join(sorted({_kind(call) for call in step.calls})))
        if self.repeats > 1 and len(self.kinds) >= self.repeats and len(set(self.kinds[-self.repeats:])) == 1:
            return self.kinds[-1]
        return ""

    def searched(self, step):
        only_search = bool(step.calls) and step.tool_names <= SEARCHES
        self.searching = self.searching + 1 if only_search else 0
        return self.search_steps > 0 and self.searching >= self.search_steps


def feed(old: OldLoops, new: LoopDetector, cases):
    """Drive both detectors over the same (step, results) sequence."""
    old_fired, new_fired = [], []
    for step_, results in cases:
        old_fired.append(bool(old.stuck(step_) or old.failed(step_, results) or old.searched(step_)))
        reasons = new.check(step_, results)
        new_fired.append(bool(reasons))
    return old_fired, new_fired


class MergedMatchesTheThreeGuards(unittest.TestCase):
    def test_the_same_call_repeated_fires_on_the_same_step(self):
        cases = [(step("", "shell"), ["text"])] * 4
        old_fired, new_fired = feed(OldLoops(3), LoopDetector(3), cases)
        self.assertEqual(old_fired, [False, False, True, True])
        self.assertEqual(new_fired, old_fired)

    def test_the_same_call_with_another_answer_each_time_is_progress(self):
        cases = [(shell_step("xdotool getmouselocation"), [f"x:{n}"]) for n in range(5)]
        detector = LoopDetector(3)
        self.assertEqual([bool(detector.check(*case)) for case in cases], [False] * 5)
        same = [(shell_step("xdotool getmouselocation"), ["x:1"])] * 3
        detector = LoopDetector(3)
        self.assertEqual([bool(detector.check(*case)) for case in same], [False, False, True])

    def test_a_different_step_breaks_the_run(self):
        cases = [(step("", name), ["text"]) for name in ("shell", "edit", "shell", "read_file")]
        old_fired, new_fired = feed(OldLoops(3), LoopDetector(3), cases)
        self.assertEqual(old_fired, [False] * 4)
        self.assertEqual(new_fired, old_fired)

    def test_zero_turns_the_repeat_budget_off(self):
        cases = [(step("", "shell"), ["text"])] * 5
        old_fired, new_fired = feed(OldLoops(0), LoopDetector(0), cases)
        self.assertEqual(old_fired, [False] * 5)
        self.assertEqual(new_fired, old_fired)

    def test_the_same_kind_failing_fires_on_the_same_step(self):
        failed = ["The tool failed: no"]
        cases = [(shell_step(f"ls /x{n}"), failed) for n in range(4)]
        old_fired, new_fired = feed(OldLoops(3), LoopDetector(3), cases)
        self.assertEqual(old_fired, [False, False, True, True])
        self.assertEqual(new_fired, old_fired)

    def test_a_success_or_another_program_breaks_the_failing_run(self):
        failed = ["The tool failed: no"]
        cases = [(shell_step(command), result) for command, result in
                 (("ls a", failed), ("ls b", failed), ("ls c", ["fine"]), ("ls d", failed),
                  ("ls e", failed), ("cat f", failed))]
        old_fired, new_fired = feed(OldLoops(3), LoopDetector(3), cases)
        self.assertEqual(old_fired, [False] * 6)
        self.assertEqual(new_fired, old_fired)

    def test_too_many_search_steps_fire_on_the_same_step(self):
        cases = [(step("", "search"), ["text"])] * 4
        old_fired, new_fired = feed(OldLoops(3, 3), LoopDetector(3, search_steps=3), cases)
        self.assertEqual(old_fired, [False, False, True, True])
        self.assertEqual(new_fired, old_fired)

    def test_another_step_resets_the_search_count(self):
        cases = [(step("", name), ["text"]) for name in ("search", "search", "read_file", "search", "search")]
        old_fired, new_fired = feed(OldLoops(3, 3), LoopDetector(3, search_steps=3), cases)
        self.assertEqual(old_fired, [False] * 5)
        self.assertEqual(new_fired, old_fired)

    def test_every_budget_that_is_over_comes_back_in_priority_order(self):
        # The same search call failing every time: repeat, failed and search are all over at step 3.
        failed = ["The tool failed: no"]
        cases = [(step("", "search"), failed)] * 3
        loop = LoopDetector(3, search_steps=3)
        for step_, results in cases[:2]:
            self.assertEqual(loop.check(step_, results), [])
        reasons = loop.check(cases[2][0], cases[2][1])
        self.assertEqual([reason.kind for reason in reasons], ["repeat", "failed", "search"])


class TheFailBudgetIsItsOwn(unittest.TestCase):
    def test_fail_steps_is_configurable_separately_from_repeats(self):
        failed = ["The tool failed: no"]
        cases = [(shell_step(f"ls /x{n}"), failed) for n in range(3)]
        loop = LoopDetector(repeats=2, fail_steps=3)
        fired = [bool(loop.check(step_, results)) for step_, results in cases]
        self.assertEqual(fired, [False, False, True], "two repeats stop the same call, but the fail budget is three")

    def test_fail_steps_two_stops_two_failures(self):
        failed = ["The tool failed: no"]
        cases = [(shell_step(f"ls /x{n}"), failed) for n in range(3)]
        loop = LoopDetector(fail_steps=2)
        fired = [bool(loop.check(step_, results)) for step_, results in cases]
        self.assertEqual(fired, [False, True, True])


class CallsThatComeBackRound(unittest.TestCase):
    def fired(self, names, repeats=3):
        loop = LoopDetector(repeats)
        return [loop.check(step("", name), ["text"]) for name in names]

    def test_two_calls_alternating_trip_on_the_sixth_step(self):
        fired = self.fired(["read_file", "shell"] * 3)
        self.assertEqual([bool(reasons) for reasons in fired], [False] * 5 + [True])
        self.assertEqual((fired[-1][0].kind, fired[-1][0].subject), ("cycle", "2"))
        self.assertIn("came back round 3 times", fired[-1][0].notice)

    def test_three_calls_in_turn_trip_on_the_ninth_step(self):
        fired = self.fired(["read_file", "shell", "edit"] * 3)
        self.assertEqual([bool(reasons) for reasons in fired], [False] * 8 + [True])

    def test_a_shorter_alternation_or_a_different_call_in_between_does_not_trip(self):
        self.assertEqual([bool(r) for r in self.fired(["read_file", "shell"] * 2)], [False] * 4)
        names = ["read_file", "shell", "read_file", "shell", "read_file", "edit"]
        self.assertEqual([bool(r) for r in self.fired(names)], [False] * 6)

    def test_zero_turns_it_off(self):
        self.assertEqual([bool(r) for r in self.fired(["read_file", "shell"] * 4, repeats=0)], [False] * 8)


class AFourthBudgetIsTrivial(unittest.TestCase):
    def test_a_new_budget_needs_one_rule_and_one_env_var(self):
        os.environ["HARNESS_MAX_TOOL_CALLS_PER_STEP"] = "5"
        self.addCleanup(os.environ.pop, "HARNESS_MAX_TOOL_CALLS_PER_STEP", None)
        budget = int(os.environ["HARNESS_MAX_TOOL_CALLS_PER_STEP"])

        class MaxToolCalls(LoopDetector):
            """The fourth budget: too many tool calls across the turn."""

            def check(self, step_, results):
                reasons = super().check(step_, results)
                self.seen = getattr(self, "seen", 0) + len(step_.calls)
                if self.seen >= budget:
                    reasons.append(LoopReason("calls", "tool calls", self.seen))
                return reasons

        loop = MaxToolCalls(0)  # the base budgets are off: this test is about the fourth budget alone
        fired = [loop.check(step("", "read_file"), ["text"]) for _ in range(budget + 1)]
        self.assertEqual([bool(reasons) for reasons in fired], [False] * (budget - 1) + [True, True])
        self.assertEqual(fired[-1][-1].kind, "calls")
        self.assertEqual(fired[-1][-1].subject, "tool calls")


class DesktopInput(unittest.TestCase):
    def test_pressing_the_same_button_three_times_is_input_and_twelve_times_is_a_loop(self):
        press = Step(chunks=[""], calls=[{"id": "p", "function": {"name": "computer_press",
                                                                  "arguments": json.dumps({"name": "0"})}}])
        detector = LoopDetector(3)
        fired = [bool(detector.check(press, ["ok. In front now: Calculator"])) for _ in range(12)]
        self.assertEqual(fired, [False] * 11 + [True])
