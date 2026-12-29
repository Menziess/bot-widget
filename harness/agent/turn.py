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

# Words that own up to a failure: a closing message with one of them needs no second round.
FAILURE_WORDS = re.compile(r"\b(fail|failed|error|unable|cannot|can't|could not|couldn't|not found)\b", re.IGNORECASE)
# Closing words that promise work, or claim it was done. One list for every tool.
# "ik ga" is also "I'm going" (naar huis) and "I agree" (akkoord). Those are not a promise to use a tool.
PROMISE = (r"\b(let me|let's|i'll|i will|i'm going to|i am going to|ik zal|laat me|laten we|ik doe het|"
           r"ik ga(?!\s+(?:naar|akkoord|ervan|weg|uit|mee|terug|samen|niet)\b))\b")
DONE_CLAIM = r"\b(done|written|created|executed|ran|gedaan|uitgevoerd|geïmplementeerd|geslaagd|slagen|gelukt|verwijderd|toegevoegd)\b"
WRITE_CLAIM = r"\b(wrote|written|saved|created|now contains|geschreven|opgeslagen|aangemaakt|aangepast|gewijzigd|toegevoegd|bevat nu)\b"
# One scan reads every closing claim: each claim is an optional named-group lookahead, so every position is
# checked for all claims and a word two claims share ("written", "toegevoegd") still counts for both.
CLOSING = re.compile(
    rf"(?=(?P<promise>{PROMISE}))?(?=(?P<done>{DONE_CLAIM}))?(?=(?P<write>{WRITE_CLAIM}))?")
WRITERS = {"write_file", "edit", "shell", "delete_file"}
SEARCHES = {"search", "find_files"}
READERS = SEARCHES | {"read_file", "list_dir"}
FILE_WRITERS = {"write_file", "edit", "delete_file"}
CHECKERS = READERS | {"shell", "shell_background"}  # what reads a change back or runs it
CHANGERS = {"write_file", "edit", "delete_file", "memory_write", "memory_forget"}  # shell can change things too, but a shell call is also how a check runs

TOOL_NAME = re.compile(
    r"\b[a-z]+(?:_[a-z]+)+\b|\b[a-z]+(?= tool\b)|(?<=\btool )[a-z][a-z0-9_]*\b",
    re.IGNORECASE)
# A name the user turned down is not a request: "niet run_skill", "not the shell tool".
_NEGATED = re.compile(r"\b(?:niet|not|never|no|don't|do not)\b(?:\s+\S+){0,3}\s*$", re.IGNORECASE)


def named_tools(text: str, offered) -> list[str]:
    """Tools the user asked for by name. A negated name is left out."""
    offered = {name.lower() for name in offered}
    found: list[str] = []
    seen: set[str] = set()

    def take(name: str, start: int) -> None:
        name = name.lower()
        if name not in offered or name in seen:
            return
        if _NEGATED.search((text or "")[:start]):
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
        if not _NEGATED.search((text or "")[:match.start()]):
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
    referenced: set[str] = field(default_factory=set)  # ids of prior tool results this step quotes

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
    has_risky_output: bool = False  # a tool result reported an error, a missing thing, or a non-zero exit
    tool_failed: bool = False  # the step before this one called tools, and every one failed
    earlier: tuple = ()  # the bot's earlier answers in this session, oldest first
    prior_user: str = ""  # the user message before this one, when there is one
    budget_warning: str = ""  # store warning when build trimmed to fit; trimming is not an obligation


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
    """The last tools all failed and the closing words do not say so."""

    name = "failed_tool"

    def review(self, turn, step):
        said = step.text.strip()
        return Nudge(self.name) if turn.tool_failed and said and not FAILURE_WORDS.search(said) else None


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


# The claims a closing message can make, in the order they are read, and what discharges each:
# frozenset() is never met, None is any tool, a set is those tools.
CLAIMS = (("promise", frozenset()), ("done", None), ("write", WRITERS))


class ClaimGuard(Guard):
    """A closing promise or claim of work that this turn has no tool call for. One scan reads every claim."""

    name = "claim"
    strength = 1  # an obligation: a promise or claim of work only a call discharges
    limit = len(CLAIMS)  # one nudge per claim, so a turn always ends

    def __init__(self):
        self.used = Counter()

    def review(self, turn, step):
        if turn.skill_on:
            return None
        said = step.text.strip()
        if said.endswith("?"):
            return None
        groups = {name for hit in CLOSING.finditer(said[-200:].lower()) for name, _ in CLAIMS if hit.group(name)}
        for name, needs in CLAIMS:
            if name not in groups or self.used[name]:
                continue
            if needs is None:
                met = bool(turn.called) and not turn.unchecked
            elif needs and not needs & turn.offered:
                continue  # the tool is not there to ask for
            else:
                met = bool(turn.called & needs)
            if met:
                continue
            self.used[name] += 1
            return Nudge(self.name)
        return None


# The ask for content about something, and the path or file name it names: READ_ASK reads off the user, where
# WRITE_CLAIM reads the claim off the model. The closing text used the result when it quotes it.
READ_ASK = re.compile(r"\b(what'?s in|what is in|which|welke|find|zoek|tell me|vertel|how many|hoeveel|"
                      r"wat (?:staat|zit|steekt|ligt) er in)\b", re.IGNORECASE)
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
        if not (READ_ASK.search(turn.user_text) and READ_PATH.search(turn.user_text)):
            return None
        if not turn.called & READERS:
            return None
        return Nudge(self.name) if not QUOTED.search(step.text) else None


# Words that claim a rendered effect: position, visibility or layout of what the user sees.
VISUAL_CLAIM = re.compile(
    r"\b(centred|centered|visible|appears|position|layout|looks|on screen|in the middle|in het midden|"
    r"buiten beeld|pop-?over|midden)\b", re.IGNORECASE)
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
        if not turn.called & (CHANGERS | {"shell"}):  # shell can change rendered state too
            return None
        if not VISUAL_CLAIM.search(step.text):
            return None
        return None if turn.called & OBSERVERS else Nudge(self.name)


class ReceiptGuard(Guard):
    """A change was made and nothing has read it back or run it since, or a tool result was risky
    and the closing text claims success. The closing step needs a checker receipt, not a claim:
    for a change any wording trips this, where ClaimGuard only reads words."""

    name = "receipt"
    strength = 1  # an obligation: a change only a checker call discharges
    limit = 1  # one check per turn: a checker that cannot be satisfied must not hold the turn forever

    def review(self, turn, step):
        if turn.skill_on or step.calls or step.text.strip().endswith("?"):
            return None
        if not turn.unchecked and not turn.has_risky_output:
            return None
        if turn.tool_failed:  # FailedToolGuard owns a step where every tool failed
            return None
        if not turn.unchecked:
            # A risky result only needs a check when the closing text claims success; owning
            # the failure, or saying nothing about it, is already the answer.
            if FAILURE_WORDS.search(step.text) or not re.search(rf"(?:{DONE_CLAIM}|{WRITE_CLAIM})",
                                                                step.text, re.IGNORECASE):
                return None
        tool = next((name for name in ("read_file", "search", "find_files", "list_dir", "shell", "shell_background")
                    if name in turn.offered), "")
        return Nudge(self.name, tool=tool)


# Kept out of context.OBLIGATIONS, like LOOP_NUDGE: that block is at its size budget, and this nudge is
# a sentence the model reads on its own, not a code it has to look up.
REVIEW_NUDGE = "Before ending, confirm the result: say what changed and what you checked, then end."


class ReviewGuard(Guard):
    """A change that was already read back or run, claimed done, gets one confirmation round.

    `unchecked` is this turn's `unverified`: False means a checker has seen the change since it was
    made, so ReceiptGuard and ClaimGuard have nothing left to send back. The confirmation asks the
    model to state what changed and what it checked. Weakest guard, and only once: a confirmation
    that repeats the claim still ends the turn. Shell is left out of the change test — a shell call
    is also how a check runs."""

    name = "review"
    limit = 1

    def review(self, turn, step):
        if turn.skill_on or turn.tool_failed or step.calls:
            return None
        said = step.text.strip()
        if not said or said.endswith("?") or turn.unchecked:
            return None
        if not turn.called & CHANGERS:
            return None
        return Nudge(REVIEW_NUDGE) if re.search(DONE_CLAIM, said[-200:], re.IGNORECASE) else None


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
                                 EffectGuard(), ReceiptGuard(), SkillGuard(), ReviewGuard())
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
        if not step.calls or not all(risky_output(result) for result in results):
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
