"""A turn of the agent as data: what one model step produced, and the loop budgets.

The loop in agent.py only moves messages. What a step means is decided here and in
harness.agent.obligations: a step with tool calls is progress, a step without them is the
end of the turn unless a guard sends the model back to work. The guards read the facts
of the turn — which tools ran, in which order — and answer with their code or nothing.
"""

import json
import os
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
    "LoopDetector", "LoopReason", "StopRule", "STOP_RULES",
    "GoalJudge", "goal_judge_enabled", "goal_judge_timeout", "goal_judge_messages", "parse_goal_judge",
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



def _normalize_args(args):
    """The same argument in different formatting: trim string values, collapse repeated whitespace, and use one slash."""
    if isinstance(args, str):
        return re.sub(r"\s+", " ", args).strip().replace("\\", "/")
    if isinstance(args, dict):
        return {key: _normalize_args(value) for key, value in args.items()}
    if isinstance(args, (list, tuple)):
        return [_normalize_args(value) for value in args]
    return args


def call_key(call: dict) -> str:
    """The same call in the same words: tool name plus sorted, normalised arguments."""
    name = (call.get("function") or {}).get("name") or ""
    raw = (call.get("function") or {}).get("arguments") or "{}"
    try:
        return json.dumps({"name": name, "args": _normalize_args(json.loads(repair_json(raw)))}, sort_keys=True)
    except json.JSONDecodeError:
        return raw



class LoopReason(NamedTuple):
    """Why a step trips a budget: which one, what the loop is on, and the budget's size."""

    kind: str  # "repeat", "stale", "failed", "search", "max_steps" or "circling"
    subject: str  # the tool the repeat is on, the kind the failures are of, or "search"
    budget: int

    @property
    def notice(self) -> str:
        template = next((rule.notice for rule in STOP_RULES if rule.name == self.kind), "")
        return template.format(subject=self.subject, budget=self.budget) if template else ""


@dataclass(frozen=True)
class StopRule:
    """One row of the stop-rule table: a name, a predicate over the step and its results, a limit,
    the env var that sets it, and the notice template. A new stop condition is one row here."""

    name: str
    predicate: object  # callable(detector, step, results, limit, step_index) -> LoopReason | None
    limit: int
    env: str | None
    notice: str


# This many steps in a row that only repeat earlier calls with earlier results, in any order, is going in circles.
STALE_STEPS = 10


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


def _observe(detector: "LoopDetector", step: Step, results: list) -> str:
    """Record one step's call/result fingerprint once, for the repeat and stale rules.

    The result is part of the call: asking the same thing again and getting another answer is progress (a
    pointer position after each move, a window list after each click), not a loop.
    """
    if detector._observed_check == detector._check_seq:
        return detector._observed_name
    detector.recent.append("|".join(sorted({call_key(call) for call in step.calls}))
                           + "=" + str(hash(tuple(map(str, results)))))
    name = (step.calls[-1].get("function") or {}).get("name") or "a tool" if step.calls else "a tool"
    detector.stale = detector.stale + 1 if detector.recent[-1] in detector.known else 0
    detector.known.add(detector.recent[-1])
    detector._observed_check, detector._observed_name = detector._check_seq, name
    return name


def _repeat(detector, step, results, limit, step_index=None):
    name = _observe(detector, step, results)
    # Pressing the same button again is input, not a loop (1000 is three presses of 0 with the same answer each
    # time): desktop input only has the stale budget.
    acting = bool(step.calls) and all(((call.get("function") or {}).get("name") or "").startswith("computer_")
                                      for call in step.calls)
    if limit > 1 and not acting and len(detector.recent) >= limit and len(set(detector.recent[-limit:])) == 1:
        return LoopReason("repeat", name, limit)
    return None


def _stale(detector, step, results, limit, step_index=None):
    name = _observe(detector, step, results)
    # The stale budget is off with the repeat budget (detector.repeats <= 1), as before.
    if detector.repeats > 1 and detector.stale >= limit:
        return LoopReason("stale", name, limit)
    return None


def _failed(detector, step, results, limit, step_index=None):
    # One entry per step: a step in which every call failed is one kind of failure — the tool name, and for
    # shell the program that ran; any step with a success starts the fail count again.
    if not step.calls or not all(risky_output(result) for result in results):
        detector.kinds.clear()
        return None
    detector.kinds.append("|".join(sorted({_kind(call) for call in step.calls})))
    if limit > 1 and len(detector.kinds) >= limit and len(set(detector.kinds[-limit:])) == 1:
        return LoopReason("failed", detector.kinds[-1], limit)
    return None


def _search(detector, step, results, limit, step_index=None):
    only_search = bool(step.calls) and step.tool_names <= SEARCHES
    detector.searching = detector.searching + 1 if only_search else 0
    if limit > 0 and detector.searching >= limit:
        # budget carries the actual search-phase length, so the notice reports the count, not just the limit.
        return LoopReason("search", "search", detector.searching)
    return None


def _max_steps(detector, step, results, limit, step_index=None):
    if step_index is not None and step.calls and limit > 0 and step_index >= limit:
        return LoopReason("max_steps", "steps", limit)
    return None


def _call_args(call: dict) -> dict:
    try:
        return json.loads(repair_json((call.get("function") or {}).get("arguments") or "{}"))
    except json.JSONDecodeError:
        return {}


def _written_paths(calls: list) -> set[str]:
    """Paths a step writes: a write tool's path, or the edited path in a shell command."""
    paths: set[str] = set()
    for call in calls:
        name = (call.get("function") or {}).get("name") or ""
        args = _call_args(call)
        if name in FILE_WRITERS:
            if args.get("path"):
                paths.add(str(args["path"]))
        elif name in ("shell", "shell_background"):
            paths.update(_shell_written_paths(str(args.get("command") or "")))
    return paths


def _shell_written_paths(command: str) -> set[str]:
    import shlex

    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    paths: set[str] = set()
    for match in re.finditer(r"(?:&>>?|>>?)\s*([^\s;|&]+)", command):
        target = match.group(1).strip("\"'")
        if target and target != "/dev/null":
            paths.add(target)
    if not tokens:
        return paths
    program = tokens[0].rsplit("/", 1)[-1]
    if program in ("cp", "mv", "install") and len(tokens) >= 3:
        paths.add(tokens[-1].strip("\"'"))
    if program in ("sed", "awk") and any(t == "-i" or t.startswith("-i") or t == "--in-place" for t in tokens[1:]):
        paths.add(tokens[-1].strip("\"'"))
    for index, token in enumerate(tokens):
        if token == "tee":
            for target in tokens[index + 1:]:
                if not target.startswith("-"):
                    paths.add(target.strip("\"'"))
                    break
    return {path for path in paths if path and not path.startswith("-")}


def _circling(detector, step, results, limit, step_index=None):
    # Fires on calls that succeed: a write, then a failing check, then the same write again is no progress,
    # however new the arguments. A pass or a different file resets the count; reads never count.
    written = _written_paths(step.calls)
    if written:
        if limit > 1 and written & detector._circle_last and detector._circle_failed:
            detector.circling += 1
            if detector.circling >= limit:
                return LoopReason("circling", next(iter(written & detector._circle_last)), limit)
        else:
            detector.circling = 0
        detector._circle_last = written
    if results:
        detector._circle_failed = any(risky_output(result) for result in results)
    return None


# The one stop-rule table, in priority order. Limits here are the defaults; LoopDetector overrides
# them from its constructor (agent.py reads the env vars and passes the values in).
STOP_RULES = (
    StopRule("repeat", _repeat, 3, "HARNESS_LOOP_REPEATS",
             "I stopped: I called {subject} with the same arguments {budget} times in a row and that is not "
             "getting anywhere. Tell me what to try instead."),
    StopRule("stale", _stale, STALE_STEPS, None,
             "I stopped: {budget} steps in a row without anything new, so I am going in circles. "
             "Tell me what to try instead."),
    StopRule("failed", _failed, 3, "HARNESS_FAIL_STEPS",
             "I stopped: {subject} failed {budget} times in a row, with different arguments each time. "
             "Tell me what to try instead."),
    StopRule("search", _search, 10, "HARNESS_SEARCH_STEPS",
             "I stopped: {budget} searches in a row and no answer yet. Tell me where to look, or what to try "
             "instead. Search phase used {budget} steps."),
    StopRule("max_steps", _max_steps, 200, "HARNESS_MAX_STEPS",
             "I stopped after {budget} steps in one turn. Say continue and I will carry on from here."),
    StopRule("circling", _circling, 3, "HARNESS_CIRCLE_STEPS",
             "I stopped: I kept changing {subject} and it still failed {budget} times in a row, and that is not "
             "getting anywhere. Tell me what to try instead."),
)

_KNOWN_RULES = {rule.name for rule in STOP_RULES}


class LoopDetector:
    """One call per tool step: `check(step, results)` returns every budget that is over, in table order.

    Each row of STOP_RULES has its own size and env var (see the table). Below 2, or 0 for the search and
    max_steps budgets, turns that budget off. A row whose name is not in the table is ignored."""

    def __init__(self, repeats: int = 0, search_steps: int = 0, fail_steps: int = 3,
                 max_steps: int = 0, circle_steps: int = 3, rules=None):
        self.repeats = repeats
        self.search_steps = search_steps
        self.fail_steps = fail_steps
        self.max_steps = max_steps
        self.circle_steps = circle_steps
        limits = {"repeat": repeats, "stale": STALE_STEPS, "failed": fail_steps,
                  "search": search_steps, "max_steps": max_steps, "circling": circle_steps}
        self.rules = list(rules) if rules is not None else [
            StopRule(rule.name, rule.predicate, limits[rule.name], rule.env, rule.notice)
            for rule in STOP_RULES]
        self.recent: list[str] = []
        self.known: set[str] = set()
        self.stale = 0
        self.kinds: list[str] = []
        self.searching = 0
        self._check_seq = 0
        self._observed_check = -1
        self._observed_name = ""
        self.circling = 0  # consecutive rewrites of the last written path, each after a failing result
        self._circle_last: set[str] = set()  # paths written by the last step that wrote anything
        self._circle_failed = False  # a failing result since that write
        # Budget kinds already nudged this turn: each kind gets one nudge; the second trip of the same kind stops.
        self.nudged: set[str] = set()

    @property
    def search_step_count(self) -> int:
        """Steps in the current run of search-only steps; a non-search step resets it to 0."""
        return self.searching

    def check(self, step: Step, results: list, step_index: int | None = None) -> list[LoopReason]:
        """Call once after the step's tools ran. Empty while every budget holds."""
        self._check_seq += 1
        reasons: list[LoopReason] = []
        for rule in self.rules:
            if rule.name not in _KNOWN_RULES or not callable(rule.predicate):
                continue  # an unknown rule name is ignored, not a crash
            reason = rule.predicate(self, step, results, rule.limit, step_index)
            if reason is not None:
                reasons.append(reason)
        return reasons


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


def _verdict(turn: Turn, governor: Governor, loop: LoopDetector, step: Step, results: list,
             step_index: int | None = None) -> Verdict:
    """Every check votes on this step and the strongest reason wins, so a new guard or budget needs no loop
    change. The guards vote on a closing step (no calls); the stop rules vote once the tools have run."""
    if step.cancelled:
        return Verdict("stop")
    if step.calls:
        if any(risky_output(result) for result in results):
            turn.has_risky_output = True
        elif step.tool_names & CHECKERS and results:
            turn.has_risky_output = False  # a checker that came back clean verified what was risky
        reasons = loop.check(step, results, step_index=step_index)
        if reasons:
            # A budget tripping is not automatically a dead end: the first time, nudge the model onto a
            # different path; the second time the same budget trips, stop the turn.
            if reasons[0].kind in loop.nudged:
                return Verdict("stop", reason=reasons[0])
            # The step cap has no nudge round: once the cap is reached the turn stops, even if an
            # earlier budget tripped for the first time on this same step.
            capped = next((reason for reason in reasons if reason.kind == "max_steps"), None)
            if capped is not None:
                return Verdict("stop", reason=capped)
            loop.nudged.add(reasons[0].kind)
            return Verdict("nudge", nudge=Nudge(LOOP_NUDGE))
        return Verdict("continue")
    nudge = governor.review(turn, step)
    return Verdict("nudge", nudge=nudge) if nudge else Verdict("stop")


def goal_judge_enabled() -> bool:
    """Off unless HARNESS_GOAL_JUDGE says so; a judge call on every closing step is a cost, not a guard."""
    return os.environ.get("HARNESS_GOAL_JUDGE", "").strip().lower() in ("1", "true", "yes", "on")


def goal_judge_timeout() -> float:
    """Seconds the judge may take; a slow judge must not hold a closing step open."""
    try:
        return max(float(os.environ.get("HARNESS_GOAL_JUDGE_TIMEOUT_S") or 10), 0.01)
    except ValueError:
        return 10.0


def goal_judge_messages(request: str, answer: str) -> list[dict]:
    """The cheap check: one short prompt, no tools, the same model answers yes or no."""
    return [{"role": "system",
             "content": "Judge whether a final answer satisfies the user's request. "
                        "Reply with 'yes' or 'no', then a short reason on the same line."},
            {"role": "user", "content": f"Request:\n{request}\n\nFinal answer:\n{answer}"}]


def parse_goal_judge(raw: str) -> tuple[bool | None, str]:
    """(True/False, reason) from the judge's first word; None when it did not answer yes/no."""
    text = (raw or "").strip()
    match = re.match(r"(yes|no)\b[^\w]?", text, re.IGNORECASE)
    if not match:
        return None, ""
    reason = re.sub(r"^[^\w]+", "", text[match.end():]).strip()
    return match.group(1).lower() == "yes", reason[:240]


class GoalJudge:
    """One retry per turn: a 'no' nudges the model back once, a second 'no' closes the turn anyway."""

    limit = 1

    def __init__(self):
        self.used = 0

    def review(self, raw: str) -> Nudge | None:
        verdict, reason = parse_goal_judge(raw)
        if verdict is not False or self.used >= self.limit:
            return None
        self.used += 1
        return Nudge("Your final answer does not satisfy the request"
                     + (f": {reason}" if reason else "") + ". Give an answer that does.")
