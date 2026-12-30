"""A turn of the agent as data: what one model step produced, and the loop budgets.

The loop in agent.py only moves messages. What a step means is decided here and in
harness.agent.obligations: a step with tool calls is progress, a step without them is the
end of the turn unless a guard sends the model back to work. The guards read the facts
of the turn — which tools ran, in which order — and answer with their code or nothing.
"""

import json
import re
from dataclasses import dataclass, field
from typing import NamedTuple

from harness.agent.obligations import (
    CHANGERS,
    CHECKERS,
    CLOSING,
    FILE_WRITERS,
    OBSERVERS,
    QUOTED,
    READ_ASK,
    READ_PATH,
    READERS,
    REVIEW_NUDGE,
    SEARCHES,
    WRITERS,
    ClaimGuard,
    EffectGuard,
    FailedToolGuard,
    Governor,
    Guard,
    NamedToolGuard,
    Nudge,
    ReadGuard,
    ReceiptGuard,
    RepeatGuard,
    ReviewGuard,
    SkillGuard,
    named_tools,
    run_skill_block,
    skill_requested,
)
from harness.agent.tools import repair_json

__all__ = [
    "CHECKERS", "CHANGERS", "FILE_WRITERS", "SEARCHES", "WRITERS", "READERS", "OBSERVERS",
    "Governor", "Guard", "Nudge", "ClaimGuard", "EffectGuard", "FailedToolGuard", "NamedToolGuard",
    "ReadGuard", "ReceiptGuard", "RepeatGuard", "ReviewGuard", "SkillGuard", "REVIEW_NUDGE",
    "named_tools", "run_skill_block", "skill_requested", "CLOSING", "READ_ASK", "READ_PATH", "QUOTED",
]


@dataclass
class Step:
    """One request to the model, read to its end."""

    chunks: list = field(default_factory=list)  # the text as it came, piece by piece
    calls: list = field(default_factory=list)
    pending: list = field(default_factory=list)  # (call, cache key, task) of reads started mid-stream
    finish: str = ""
    thought_chars: int = 0
    cancelled: bool = False
    referenced: set[str] = field(default_factory=set)  # ids of prior tool results this step quotes

    @property
    def text(self) -> str:
        return "".join(self.chunks)

    @property
    def tool_names(self) -> set[str]:
        return {(call.get("function") or {}).get("name") or "" for call in self.calls}


@dataclass
class Turn:
    """What the guards may look at: the request, and the tools that ran, in the order they ran."""

    user_text: str
    offered: set[str]
    skill_on: bool = False
    called: set[str] = field(default_factory=set)
    unchecked: bool = False  # a file was changed and nothing has read it back or run it since
    has_risky_output: bool = False  # a tool result reported an error, a missing thing, or a non-zero exit
    tool_failed: bool = False  # the step before this one called tools, and every one failed
    earlier: tuple = ()  # the bot's earlier answers in this session, oldest first
    prior_user: str = ""  # the user message before this one, when there is one
    budget_warning: str = ""  # store warning when build trimmed to fit; trimming is not an obligation

    history: list[str] = field(default_factory=list)  # tool names in the order they ran

    def record(self, names) -> None:
        """Note tools that just ran, in order, and re-derive `unchecked` from that order."""
        for name in names:
            if name:
                self.history.append(name)
                self.called.add(name)
        for name in reversed(self.history):
            if name in CHECKERS:
                self.unchecked = False
                return
            if name in FILE_WRITERS:
                self.unchecked = True
                return

    @property
    def needs_check(self) -> bool:
        """A change is still unverified: no checker has run since the last file change."""
        return self.unchecked

    def changed(self) -> bool:
        """A tool that changes state ran this turn."""
        return bool(self.called & CHANGERS)

    def checked_since_change(self) -> bool:
        """A checker ran after the last file change, in the order the tools ran.

        Only file writers need a checker, matching `record()` and `needs_check`: a
        memory_write or memory_forget after a verified edit does not unverify it,
        and one before an edit does not count as its checker either.
        With no recorded order, fall back to the `unchecked` flag a caller set directly.
        A turn that changed nothing needs no check, so it counts as checked."""
        for name in reversed(self.history):
            if name in CHECKERS:
                return True
            if name in FILE_WRITERS:
                return False
        return True if self.history else not self.unchecked


def risky_output(result) -> bool:
    """A tool result that may not have done what it claimed: an error or a missing thing, or a non-zero exit.

    The exit code is read from the shapes the tools use ("shell failed (127)", "exit code 1",
    "exit_code: 2"); a zero exit is a clean run, not a risk.
    """
    text = str(result)
    if text.startswith("The tool failed"):
        return True
    if re.search(r"\b(?:errors?|not found)\b", text, re.IGNORECASE):
        return True
    return any(int(match.group(1)) != 0
               for match in re.finditer(r"(?:failed \(|exit code[: ]+|exit_code[: ]+|exit[: ]+|returncode[: ]+)(\d+)",
                                       text, re.IGNORECASE))


def mark_referenced(step: Step, prior: list) -> None:
    """Record which prior tool results *step* quotes, by id, in ``step.referenced``.

    A result counts as referenced when the step's text carries its first
    sentence (or its first line when it has no sentence mark), so a paraphrase
    does not count: only reusing what the result said does. Results that
    existed before the step are judged here, never the ones the step itself
    produced, which the model has not seen yet.
    """
    text = step.text
    if not text.strip() or not prior:
        return
    for item in prior:
        if "id" not in item:
            continue
        body = item.get("shown") or item.get("full") or ""
        first = re.split(r"[.!?\n]", " ".join(body.split()), maxsplit=1)[0].strip()
        if len(first) >= 12 and first.lower() in text.lower():
            step.referenced.add(str(item["id"]))



def call_key(call: dict) -> str:
    """The same call in the same words: tool name plus sorted arguments."""
    name = (call.get("function") or {}).get("name") or ""
    raw = (call.get("function") or {}).get("arguments") or "{}"
    try:
        return json.dumps({"name": name, "args": json.loads(repair_json(raw))}, sort_keys=True)
    except json.JSONDecodeError:
        return raw



class LoopReason(NamedTuple):
    """Why a step trips a budget: which one, what the loop is on, and the budget's size."""

    kind: str  # "repeat", "stale", "failed" or "search"
    subject: str  # the tool the repeat is on, the kind the failures are of, or "search"
    budget: int

    @property
    def notice(self) -> str:
        if self.kind == "repeat":
            return (f"I stopped: I called {self.subject} with the same arguments {self.budget} times in a row "
                    "and that is not getting anywhere. Tell me what to try instead.")
        if self.kind == "stale":
            return (f"I stopped: {self.budget} steps in a row without anything new, so I am going in circles. "
                    "Tell me what to try instead.")
        if self.kind == "failed":
            return (f"I stopped: {self.subject} failed {self.budget} times in a row, with different arguments "
                    "each time. Tell me what to try instead.")
        return (f"I stopped: {self.budget} searches in a row and no answer yet. Tell me where to look, or what to "
                f"try instead. Search phase used {self.budget} steps.")


# This many steps in a row that only repeat earlier calls with earlier results, in any order, is going in circles.
STALE_STEPS = 10


class LoopDetector:
    """One call per tool step: `check(step, results)` returns every budget that is over, in priority order.

    Each budget has its own size, one env var each: the same call with the same arguments and the same result this many times in a row
    (HARNESS_LOOP_REPEATS, not for desktop input), STALE_STEPS steps without a new call or result (off with the repeat
    budget), one kind of call failing this many times in a row (HARNESS_FAIL_STEPS), and too many
    search steps in a row (HARNESS_SEARCH_STEPS). Below 2, or 0 for the search budget, turns that budget off.

    One entry per step: the same call three times inside one answer is one step, not three in a row. A step in which
    every call failed is one kind of failure: the tool name, and for shell the program that ran; any step with a
    success starts the fail count again."""

    def __init__(self, repeats: int = 0, search_steps: int = 0, fail_steps: int = 3):
        self.repeats = repeats
        self.search_steps = search_steps
        self.fail_steps = fail_steps
        self.recent: list[str] = []
        self.known: set[str] = set()
        self.stale = 0
        self.kinds: list[str] = []
        self.searching = 0
        # Budget kinds already nudged this turn: each kind gets one nudge; the second trip of the same kind stops.
        self.nudged: set[str] = set()

    @property
    def search_step_count(self) -> int:
        """Steps in the current run of search-only steps; a non-search step resets it to 0."""
        return self.searching

    def check(self, step: Step, results: list) -> list[LoopReason]:
        """Call once after the step's tools ran. Empty while every budget holds."""
        reasons: list[LoopReason] = []
        # The result is part of the call: asking the same thing again and getting another answer is progress (a
        # pointer position after each move, a window list after each click), not a loop.
        self.recent.append("|".join(sorted({call_key(call) for call in step.calls})) + "=" + str(hash(tuple(map(str, results)))))
        name = (step.calls[-1].get("function") or {}).get("name") or "a tool" if step.calls else "a tool"
        self.stale = self.stale + 1 if self.recent[-1] in self.known else 0
        self.known.add(self.recent[-1])
        # Pressing the same button again is input, not a loop (1000 is three presses of 0 with the same answer each
        # time): desktop input only has the stale budget.
        acting = bool(step.calls) and all(((call.get("function") or {}).get("name") or "").startswith("computer_")
                                          for call in step.calls)
        repeats = self.repeats
        if repeats > 1 and not acting and len(self.recent) >= repeats and len(set(self.recent[-repeats:])) == 1:
            reasons.append(LoopReason("repeat", name, repeats))
        elif repeats > 1 and self.stale >= STALE_STEPS:
            reasons.append(LoopReason("stale", name, STALE_STEPS))
        if not step.calls or not all(risky_output(result) for result in results):
            self.kinds.clear()
        else:
            self.kinds.append("|".join(sorted({_kind(call) for call in step.calls})))
            if self.fail_steps > 1 and len(self.kinds) >= self.fail_steps and len(set(self.kinds[-self.fail_steps:])) == 1:
                reasons.append(LoopReason("failed", self.kinds[-1], self.fail_steps))
        only_search = bool(step.calls) and step.tool_names <= SEARCHES
        self.searching = self.searching + 1 if only_search else 0
        if self.search_steps > 0 and self.searching >= self.search_steps:
            # budget carries the actual search-phase length, so the notice reports the count, not just the limit.
            reasons.append(LoopReason("search", "search", self.searching))
        return reasons


def _kind(call: dict) -> str:
    function = call.get("function") or {}
    name = function.get("name") or ""
    if name != "shell":
        return name
    try:
        words = str(json.loads(function.get("arguments") or "{}").get("command") or "").split()
    except json.JSONDecodeError:
        words = []
    return f"shell {words[0]}" if words else name


class Verdict(NamedTuple):
    """What one step's checks decide: carry on, send the model back with a nudge, or stop the turn."""

    action: str  # "continue", "nudge" or "stop"
    nudge: Nudge | None = None  # the guard's code the model is told on a "nudge"
    reason: LoopReason | None = None  # the budget a "stop" tripped, when a budget did


# The one nudge a looped turn gets before it is stopped. A budget tripping is not automatically a dead end:
# the model is handed this once and allowed to act on it; if it trips the same budget again, the turn stops.
# Kept out of context.OBLIGATIONS because that block is at its size budget and a loop is not a
# closing-message obligation — it is a mid-tool-step recovery hint.
LOOP_NUDGE = ("You are going in circles: this is not producing new information. Conclude from what you "
              "already have, or take a different approach.")


def _verdict(turn: Turn, governor: Governor, loop: LoopDetector, step: Step, results: list) -> Verdict:
    """Every check votes on this step and the strongest reason wins, so a new guard or budget needs no loop
    change. The guards vote on a closing step (no calls); the loop budgets vote once the tools have run."""
    if step.cancelled:
        return Verdict("stop")
    if step.calls:
        if any(risky_output(result) for result in results):
            turn.has_risky_output = True
        elif step.tool_names & CHECKERS and results:
            turn.has_risky_output = False  # a checker that came back clean verified what was risky
        reasons = loop.check(step, results)
        if reasons:
            # A budget tripping is not automatically a dead end: the first time, nudge the model onto a
            # different path; the second time the same budget trips, stop the turn.
            if reasons[0].kind in loop.nudged:
                return Verdict("stop", reason=reasons[0])
            loop.nudged.add(reasons[0].kind)
            return Verdict("nudge", nudge=Nudge(LOOP_NUDGE))
        return Verdict("continue")
    nudge = governor.review(turn, step)
    return Verdict("nudge", nudge=nudge) if nudge else Verdict("stop")
