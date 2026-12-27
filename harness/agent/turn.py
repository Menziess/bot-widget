"""A turn of the agent as data: what one model step produced, and the checks that decide whether the turn may end.

The loop in agent.py only moves messages. What a step means is decided here:

- A step with tool calls is progress. Its text is commentary and never the answer.
- A step without tool calls is the end of the turn, unless a guard sends the model back to work.
- A guard reads the facts of the turn and answers with its code or nothing; the obligations block in
  harness.agent.context tells the model what each code means. Each guard speaks at most `limit` times
  per turn, so a check that can never be satisfied cannot hold a turn forever.
- A request or a claim is an obligation, and only a call of the right tool discharges it.
"""

import difflib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple

from harness import RESUME_PROMPT
from harness.agent.tools import TOOL_OUTPUT, repair_json

# Generic, language-shaped signals instead of word lists: past participles are
# recognised by their suffix (-ed, -en, -d), promises by a first-person token
# followed by a verb-shaped token, and negation by a short token ending in t or o
# (or n't). The model decides the meaning; these shapes only decide whether a
# closing message looks like a claim or an acknowledgement.

def _words(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+(?:['-][^\W\d_]+)*", (text or "").lower())


def _participle(text: str) -> bool:
    # Past-participle suffixes only: -ed, -en, -d. A bare -t or -n is too
    # common in plain nouns ("mascot", "taken"), so it is not a claim shape.
    # A claim is a predicate, so the participle needs a preceding word: a
    # bare token ("SILVER-ORCHID-7") is a value, not a claim about work.
    words = _words(text)
    return any(i > 0 and len(w) >= 5 and (w.endswith("ed") or w.endswith("en") or w.endswith("d"))
              and not words[i - 1].isdigit() for i, w in enumerate(words))


def _negated_before(text: str, start: int) -> bool:
    for w in _words(text[:start])[-3:]:
        if "n't" in w or (len(w) <= 4 and (w.endswith("t") or w.endswith("o"))):
            return True
    return False


def _claim_kind(text: str) -> str | None:
    words = _words(text)
    if not words or text.strip().endswith("?"):
        return None
    if any(w in ("i", "ik", "we", "wij", "me", "mij") or w.startswith("let") for i, w in enumerate(words)
           if any(x.endswith("y") or x.endswith("ing") or x.endswith("en") for x in words[i + 1:i + 4])):
        return "promise"
    if _participle(text):
        return "participle"
    if len(words) >= 3 and 4 <= len(words[0]) <= 5 and words[0].endswith("e"):
        return "status"
    return None
WRITERS = {"write_file", "edit", "shell", "delete_file"}
SEARCHES = {"search", "find_files"}
READERS = SEARCHES | {"read_file", "list_dir"}
FILE_WRITERS = {"write_file", "edit", "delete_file"}
CHECKERS = READERS | {"shell", "shell_background"}  # what reads a change back or runs it
CHANGERS = {"write_file", "edit", "delete_file", "memory_write", "memory_forget"}  # shell can change things too, but a shell call is also how a check runs

TOOL_NAME = re.compile(
    r"\b[a-z]+(?:_[a-z]+)+\b|\b[a-z]+(?= tool\b)|(?<=\btool )[a-z][a-z0-9_]*\b",
    re.IGNORECASE)


def named_tools(text: str, offered) -> list[str]:
    """Tools the user asked for by name. A negated name is left out."""
    offered = {name.lower() for name in offered}
    found: list[str] = []
    seen: set[str] = set()

    def take(name: str, start: int) -> None:
        name = name.lower()
        if name not in offered or name in seen:
            return
        if _negated_before(text or "", start):
            return
        seen.add(name)
        found.append(name)

    for hit in TOOL_NAME.finditer(text or ""):
        take(hit.group(0), hit.start())
    if re.search(r"\btools?\b", text or "", re.IGNORECASE):
        for name in offered:
            for match in re.finditer(rf"\b{re.escape(name)}\b", text or "", re.IGNORECASE):
                take(name, match.start())
                break
    return sorted(found)


def skill_requested(text: str, name: str) -> bool:
    """True when the user named this slash command or skill."""
    token = (name or "").strip().split()[0] if (name or "").strip() else ""
    bare = token[1:] if token.startswith("/") else token
    if not bare:
        return False
    if f"/{bare.lower()}" in (text or "").lower():
        return True
    for match in re.finditer(rf"\b{re.escape(bare)}\b", text or "", re.IGNORECASE):
        if not _negated_before(text or "", match.start()):
            return True
    return False


def run_skill_block(user_text: str, skill_name: str, offered) -> str:
    """Why run_skill must not run, or empty when the user asked for that command."""
    named = [name for name in named_tools(user_text, offered) if name != "run_skill"]
    if named:
        return ("The user named the tool " + ", ".join(named) +
                ". Call that tool. run_skill only starts a slash command the user asked for.")
    if not skill_requested(user_text, skill_name):
        return ("run_skill only starts a slash command the user asked for by name. "
                "Do not start one they did not ask for.")
    return ""


@dataclass
class Step:
    """One request to the model, read to its end."""

    chunks: list = field(default_factory=list)  # the text as it came, piece by piece
    calls: list = field(default_factory=list)
    pending: list = field(default_factory=list)  # (call, cache key, task) of reads started mid-stream
    finish: str = ""
    thought_chars: int = 0
    cancelled: bool = False

    @property
    def text(self) -> str:
        return "".join(self.chunks)

    @property
    def tool_names(self) -> set[str]:
        return {(call.get("function") or {}).get("name") or "" for call in self.calls}


@dataclass
class Turn:
    """What the guards may look at."""

    user_text: str
    offered: set[str]
    skill_on: bool = False
    called: set[str] = field(default_factory=set)
    unchecked: bool = False  # a file was changed and nothing has read it back or run it since
    tool_failed: bool = False  # the step before this one called tools, and every one failed
    earlier: tuple = ()  # the bot's earlier answers in this session, oldest first
    prior_user: str = ""  # the user message before this one, when there is one


def call_key(call: dict) -> str:
    """The same call in the same words: tool name plus sorted arguments."""
    name = (call.get("function") or {}).get("name") or ""
    raw = (call.get("function") or {}).get("arguments") or "{}"
    try:
        return json.dumps({"name": name, "args": json.loads(repair_json(raw))}, sort_keys=True)
    except json.JSONDecodeError:
        return raw


class Nudge(NamedTuple):
    code: str  # the guard's name, plus what it named; context.OBLIGATIONS explains the code to the model
    keeps_text: bool = False  # the message it answers is still a message for the user; otherwise a guess or a claim
    tool: str = ""  # the one tool the next request must call, when a single tool is what the guard asked for


class Guard:
    """A check on a step that would end the turn. review() returns the guard's code as a nudge, or None."""

    name = ""
    limit = 1
    strength = 0  # when several guards fire on one step, the strongest vote wins; ties keep the list order

    def review(self, turn: Turn, step: Step) -> Nudge | None:
        raise NotImplementedError


class FailedToolGuard(Guard):
    """The last tools all failed and the closing words do not acknowledge it: no
    past-participle or negation-shaped token in the closing text."""

    name = "failed_tool"

    def review(self, turn, step):
        said = step.text.strip()
        if not turn.tool_failed or not said:
            return None
        if _participle(said) or any("n't" in w or (len(w) <= 4 and (w.endswith("t") or w.endswith("o"))) for w in _words(said)):
            return None  # the model owned up to the failure, in any wording
        return Nudge(self.name)


def _same_question(left: str, right: str) -> bool:
    """The user asked this again, so the same answer is the right one."""
    asked, before = left.strip().lower(), right.strip().lower()
    if not asked or not before:
        return False
    return difflib.SequenceMatcher(None, asked, before).ratio() >= 0.8


class RepeatGuard(Guard):
    """The closing text is a replay of an earlier answer to a different question."""

    name = "repeat"

    def review(self, turn, step):
        said = step.text.strip()
        if len(said) < 25 or step.calls or _same_question(turn.user_text, turn.prior_user):
            return None
        for earlier_text in turn.earlier:
            previous = earlier_text.strip()
            if previous and difflib.SequenceMatcher(None, said, previous).ratio() >= 0.9:
                return Nudge(self.name)
        return None


class NamedToolGuard(Guard):
    """A tool the user asked for by name: only a call of it discharges the ask."""

    name = "named_tool"
    strength = 1  # an obligation: the user asked for this, and only a call discharges it

    def review(self, turn, step):
        if turn.skill_on or step.text.strip().endswith("?"):
            return None
        if turn.user_text.startswith((TOOL_OUTPUT, RESUME_PROMPT)):  # a finished job is not a question
            return None
        hits = [name for name in named_tools(turn.user_text, turn.offered) if name not in turn.called]
        if not hits:
            return None
        return Nudge(f"{self.name}: {', '.join(hits)}", tool=hits[0] if len(hits) == 1 else "")


class ClaimGuard(Guard):
    """A closing message shaped like a promise, a participle claim or a status
    word, with no tool call of the kind that could back it. Shape only: the
    model decides what it means."""

    name = "claim"
    strength = 1
    limit = 3  # one nudge per kind, so a turn always ends

    def __init__(self):
        self.used = Counter()

    def review(self, turn, step):
        if turn.skill_on or step.text.strip().endswith("?"):
            return None
        kind = _claim_kind(step.text)
        if not kind or self.used[kind]:
            return None
        if kind == "participle":
            # A completion claim of any kind is backed by any tool call this
            # turn made (and not by an unchecked change): requiring a writer
            # for every participle nudged read-only turns that already did
            # the work, costing a whole extra model call each.
            met = bool(turn.called) and not turn.unchecked
        elif kind == "status":
            met = bool(turn.called) and not turn.unchecked
        else:  # promise: a closing promise is never discharged by a call already made
            met = False
        if met:
            return None
        self.used[kind] += 1
        return Nudge(self.name)
        return None


# A path or file name in the user text (structure, not wording), and a quoted
# or numbered result in the closing text. Short answers are exempt: brevity is
# an answer, not a paraphrase.
READ_PATH = re.compile(r"[\w.-]+[/\\][\w./\\-]+|[\w.-]+\.\w{1,6}")
QUOTED = re.compile(r'"[^"]*"|\'[^\']*\'|`[^`]*`|\d')


class ReadGuard(Guard):
    """The user asked what is in something, the turn read it, and the closing text quotes none of it."""

    name = "read"
    strength = 1  # an obligation: the answer must use what the read returned

    def review(self, turn, step):
        # A failed read returned nothing to quote; saying it failed closes the turn, and FailedToolGuard owns that.
        if turn.skill_on or turn.tool_failed:
            return None
        if not READ_PATH.search(turn.user_text) or not turn.called & READERS:
            return None
        if len(step.text.strip()) <= 15 or QUOTED.search(step.text):
            return None  # short or quoted: the answer uses what the read returned
        return Nudge(self.name)


# A rendered-effect claim is structural: a second clause after a separator
# carrying a participle/state token ("Fixed — it is centred now.").
# Tools that observe rendered state, not just a server, source or syntax.
OBSERVERS = {"browser_read", "browser_errors", "browser_measure"}


class EffectGuard(Guard):
    """A change was made and the closing text claims a visual effect, but no browser tool measured the
    rendered page in this turn. Syntax checks, tests and restarts are not evidence of where an element landed."""

    name = "effect"
    strength = 1  # an obligation: a visual claim only a measurement discharges

    def review(self, turn, step):
        if turn.skill_on or step.text.strip().endswith("?"):
            return None
        # A rendered-state claim is only possible when a browser tool was in
        # the turn at all; a participle about a process ("exited 1") is not
        # a claim about where an element landed.
        if not turn.called & {"browser_tabs", "browser_read", "browser_act", "browser_errors", "browser_measure"}:
            return None
        if not turn.called & (CHANGERS | {"shell"}):  # shell can change rendered state too
            return None
        clauses = re.split(r"\s+[—\-]\s+|\s+,\s+", step.text.strip())
        if len(clauses) < 2 or not _participle(clauses[-1]):
            return None  # one clause, or no state token in the second: no rendered claim
        return None if turn.called & OBSERVERS else Nudge(self.name)


class ReceiptGuard(Guard):
    """A change was made and nothing has read it back or run it since. The closing step needs a checker
    receipt, not a claim: any wording, Dutch or English, trips this, where ClaimGuard only reads words."""

    name = "receipt"
    strength = 1  # an obligation: a change only a checker call discharges
    limit = 1  # one check per turn: a checker that cannot be satisfied must not hold the turn forever

    def review(self, turn, step):
        if turn.skill_on or step.calls or step.text.strip().endswith("?"):
            return None
        if not turn.unchecked:
            return None
        tool = next((name for name in ("read_file", "search", "find_files", "list_dir", "shell", "shell_background")
                    if name in turn.offered), "")
        return Nudge(self.name, tool=tool)


class SkillGuard(Guard):
    """A skill is over when it says so with a tool: a message that only talks gets sent back."""

    name = "skill"
    limit = 2

    def review(self, turn, step):
        # It asks whether the skill is over; what was said still counts.
        return Nudge(self.name, keeps_text=True) if turn.skill_on else None


class Governor:
    """Runs the guards, each within its own limit. Every guard that fires votes; the strongest wins.

    H8 block 5: an empty reply or a 👍 are valid outcomes — the Governor returns
    None immediately without checking any guard.
    """

    def __init__(self, guards=None):
        self.guards = guards or (FailedToolGuard(), RepeatGuard(), NamedToolGuard(), ClaimGuard(), ReadGuard(),
                                 EffectGuard(), ReceiptGuard(), SkillGuard())
        self.used = Counter()

    def review(self, turn: Turn, step: Step) -> Nudge | None:
        # H8: empty or just 👍 — the user is done, no nudge needed.
        text = step.text.strip()
        if not text or text == "\U0001f44d":
            return None
        winner: tuple[int, Guard, Nudge] | None = None
        for guard in self.guards:
            if self.used[guard.name] >= guard.limit:
                continue
            nudge = guard.review(turn, step)
            if nudge and (winner is None or guard.strength > winner[0]):
                winner = (guard.strength, guard, nudge)
        if winner is None:
            return None
        self.used[winner[1].name] += 1
        return winner[2]

    @property
    def nudged(self) -> bool:
        return bool(sum(self.used.values()))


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
                "try instead.")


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
        if not step.calls or not all(str(result).startswith("The tool failed") for result in results):
            self.kinds.clear()
        else:
            self.kinds.append("|".join(sorted({_kind(call) for call in step.calls})))
            if self.fail_steps > 1 and len(self.kinds) >= self.fail_steps and len(set(self.kinds[-self.fail_steps:])) == 1:
                reasons.append(LoopReason("failed", self.kinds[-1], self.fail_steps))
        only_search = bool(step.calls) and step.tool_names <= SEARCHES
        self.searching = self.searching + 1 if only_search else 0
        if self.search_steps > 0 and self.searching >= self.search_steps:
            reasons.append(LoopReason("search", "search", self.search_steps))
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
