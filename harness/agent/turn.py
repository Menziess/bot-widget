"""A turn of the agent as data: what one model step produced, and the checks that decide whether the turn may end.

The loop in agent.py only moves messages. What a step means is decided here:

- A step with tool calls is progress. Its text is commentary and never the answer.
- A step without tool calls is the end of the turn, unless a guard sends the model back to work.
- A guard reads the facts of the turn and answers with one nudge or nothing. Each guard speaks at most `limit` times
  per turn, so a check that can never be satisfied cannot hold a turn forever.
- A request or a claim is an obligation, and only a call of the right tool discharges it. One table says which.

H8/H9 refactor: Obligation detection moved from regex (PROMISE, DONE_CLAIM, CHANGE_ASK, TOOL_NAME, PATH) to
structured sets on the Turn object (satisfied_writers, satisfied_grounding, satisfied_named_tools). The agent's
execute loop fills these sets as the right tools run, so a closing message with words like "ik ga" or "klaar"
no longer triggers false-positive nudges.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple

from harness import RESUME_PROMPT
from harness.agent.tools import TOOL_OUTPUT

# Words that own up to a failure: a closing message with one of them needs no second round.
FAILURE_WORDS = re.compile(r"\b(fail|failed|error|unable|cannot|can't|could not|couldn't|not found|mislukt|"
                           r"niet gelukt|niet gevonden|kon niet|lukt niet|fout|bestaat niet)\b", re.IGNORECASE)
# Writers that satisfy a change request.
WRITERS = {"write_file", "edit", "shell", "delete_file"}
# A place on this machine: kept for test assertions only.
PATH = re.compile(r"(?<![\w/\\.])(?:~|[A-Za-z]:)?(?:[\\/][\w.\-~]+){2,}|(?<![\w/\\.])~(?:[\\/][\w.\-~]+)+")

SEARCHES = {"search", "find_files"}
CHANGERS = {"write_file", "edit", "delete_file", "memory_write", "memory_forget"}  # shell can change things too

# A snake_case word is a tool name, and so is the word before "tool" ("your accessibility tool"); `edit` or `search`
# alone are also plain words. Kept here for pre-computation in agent.py.
TOOL_NAME = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b|\b[a-z]+(?= tool\b)", re.IGNORECASE)

FAILED_NUDGE = ("A tool call just failed and your last message does not say so. Either call it again with a fix, or "
                "say plainly that it failed. Do not answer from earlier messages as if it had worked.")
GROUNDING_NUDGE = ("The user named {what} on this machine and this turn has not looked at anything. Look with a tool "
                   "before you answer. Do not answer from memory.")
NAMED_NUDGE = ("The user asked you to use {what}, and this turn did not call it. Call it now, before you answer. "
               "Do not answer from memory.")
CHANGE_NUDGE = ("The user asked you to {what} something, and no tool that can change anything ran in this turn. Do it "
                "now with a tool, or say plainly that you did not.")
CLAIM_NUDGE = ("You ended on a promise, or on a claim of work that this turn has no tool call for. Do it now "
               "with a tool call. If no tool can do it, say so plainly and do not invent a result.")
VERIFY_NUDGE = ("You changed something and have not looked at the result since. Check it now with a tool (read the "
                "file or the memories, run its test, or check the status). Then answer once, in one or two short sentences: what you did, "
                "and that the check agreed or what it showed. Do not repeat the file's content.")
SKILL_NUDGE = ("That message ended without a tool call. If the skill still has steps, do the next one now with a tool "
               "call. If you are finished call done, if you wait for the user's answer call wait_for_user, and if the "
               "user's message has nothing to do with this skill call not_for_me.")


@dataclass
class Step:
    """One request to the model, read to its end."""

    chunks: list = field(default_factory=list)  # the text as it came, piece by piece
    calls: list = field(default_factory=list)
    finish: str = ""
    thought_chars: int = 0
    cancelled: bool = False

    @property
    def text(self) -> str:
        return "".join(self.chunks)

    @property
    def tool_names(self) -> set[str]:
        return {(call.get("function") or {}).get("name") or "" for call in self.calls}


# Regex for detecting a "change" request in user text (kept for pre-computation only).
_CHANGE_RE = re.compile(r"\b(write|create|change|fix|repair|delete|remove|schrijf|maak|wijzig|verwijder|repareer)\b",
                        re.IGNORECASE)


@dataclass
class Turn:
    """What the guards may look at."""

    user_text: str
    offered: set[str]
    skill_on: bool = False
    called: set[str] = field(default_factory=set)
    unverified: bool = False  # something was changed and no later step looked at anything
    tool_failed: bool = False  # the step before this one called tools, and every one failed
    # H8/H9 structured obligation tracking (replaces regex-based Obligation guards).
    satisfied_named_tools: set[str] = field(default_factory=set)  # tool names the user asked for
    satisfied_grounding: set[str] = field(default_factory=set)    # paths mentioned by the user
    satisfied_writers: set[str] = field(default_factory=set)      # writer tools that ran this turn
    user_changed: bool = False  # the user asked for a change in this turn


def call_key(call: dict) -> str:
    """The same call in the same words: tool name plus sorted arguments."""
    name = (call.get("function") or {}).get("name") or ""
    raw = (call.get("function") or {}).get("arguments") or "{}"
    try:
        return json.dumps({"name": name, "args": json.loads(raw)}, sort_keys=True)
    except json.JSONDecodeError:
        return raw


class Nudge(NamedTuple):
    text: str  # what the model is told
    keeps_text: bool = False  # the message it answers is still a message for the user; otherwise a guess or a claim
    tool: str = ""  # the one tool the next request must call, when a single tool is what the guard asked for


class Guard:
    """A check on a step that would end the turn. review() returns a nudge for the model, or None."""

    name = ""
    limit = 1

    def review(self, turn: Turn, step: Step) -> Nudge | None:
        raise NotImplementedError


class FailedToolGuard(Guard):
    """The last tools all failed and the closing words do not say so."""

    name = "failed_tool"

    def review(self, turn, step):
        said = step.text.strip()
        return Nudge(FAILED_NUDGE) if turn.tool_failed and said and not FAILURE_WORDS.search(said) else None


# Obligation guard classes — structured checks that read Turn.satisfied_* sets instead of regex.
#
# H8/H9: the old Obligation class scanned user/closing text with regex (PROMISE, DONE_CLAIM,
# CHANGE_ASK, TOOL_NAME, PATH).  The new approach:
#   - Turn.satisfied_named_tools  – tool names the user asked for and the agent called
#   - Turn.satisfied_grounding    – paths the user mentioned, discharged when any tool runs
#   - Turn.satisfied_writers      – writer tools that ran (discharges a "change" request)
# PROMISE, DONE_CLAIM, and WRITE_CLAIM regex guards are removed entirely: closing text like
# "ik ga het doen" or "klaar" no longer triggers false-positive nudges.


class NamedToolGuard(Guard):
    """The user asked for a named tool (snake_case or word-before-'tool') and it was not called."""

    name = "named_tool"

    def review(self, turn, step):
        if turn.skill_on:
            return None
        if turn.user_text.startswith((TOOL_OUTPUT, RESUME_PROMPT)):
            return None
        # satisfied_named_tools: tool names the user asked for that haven't been called yet.
        missing = sorted(
            {name for name in turn.satisfied_named_tools
             if name in turn.offered and name not in turn.called}
        )
        if not missing:
            return None
        return Nudge(NAMED_NUDGE.format(what=", ".join(missing)),
                     tool=missing[0] if len(missing) == 1 else "",
                     keeps_text=False)


class GroundingGuard(Guard):
    """The user named a path on this machine and no tool ran to look at it."""

    name = "grounding"

    def review(self, turn, step):
        if turn.skill_on:
            return None
        if turn.user_text.startswith((TOOL_OUTPUT, RESUME_PROMPT)):
            return None
        # Grounding is satisfied the moment any tool runs after the path was mentioned.
        if turn.satisfied_grounding and turn.called:
            return None
        # Return the first unmatched path.
        unmatched = sorted(turn.satisfied_grounding)
        if unmatched:
            return Nudge(GROUNDING_NUDGE.format(what=unmatched[0]), tool="", keeps_text=False)
        return None


class ChangeGuard(Guard):
    """The user asked for a change but no writer tool ran."""

    name = "change"

    def review(self, turn, step):
        if turn.skill_on or step.text.strip().endswith("?"):
            return None
        if turn.user_text.startswith((TOOL_OUTPUT, RESUME_PROMPT)):
            return None
        # Only care if the user actually asked for a change.
        if not turn.user_changed:
            return None
        # A change is satisfied when at least one writer tool ran.
        if turn.satisfied_writers:
            return None
        # Only nudge when writers are available.
        if not WRITERS & turn.offered:
            return None
        return Nudge(CHANGE_NUDGE, tool="", keeps_text=False)


# The ordered list of obligation guards that the Governor runs.
# PROMISE, DONE_CLAIM, and WRITE_CLAIM regex guards are removed (H8/H9).
OBLIGATIONS = (
    NamedToolGuard(),
    GroundingGuard(),
    ChangeGuard(),
)


class VerifyGuard(Guard):
    """Something was changed and the closing words come before any check of the result."""

    name = "verify"

    def review(self, turn, step):
        return Nudge(VERIFY_NUDGE) if turn.unverified and not turn.skill_on else None


class SkillGuard(Guard):
    """A skill is over when it says so with a tool: a message that only talks gets sent back."""

    name = "skill"
    limit = 2

    def review(self, turn, step):
        # It asks whether the skill is over; what was said still counts.
        return Nudge(SKILL_NUDGE, keeps_text=True) if turn.skill_on else None


class Governor:
    """Runs the guards in order, each within its own limit. The first nudge wins.

    H8 block 5: an empty reply or a 👍 are valid outcomes — the Governor returns
    None immediately without checking any guard.
    """

    def __init__(self, guards=None):
        self.guards = guards or (FailedToolGuard(), *OBLIGATIONS, VerifyGuard(), SkillGuard())
        self.used = Counter()

    def review(self, turn: Turn, step: Step) -> Nudge | None:
        # H8: empty or just 👍 — the user is done, no nudge needed.
        text = step.text.strip()
        if not text or text == "\U0001f44d":
            return None
        for guard in self.guards:
            if self.used[guard.name] >= guard.limit:
                continue
            nudge = guard.review(turn, step)
            if nudge:
                self.used[guard.name] += 1
                return nudge
        return None

    @property
    def nudged(self) -> bool:
        return bool(sum(self.used.values()))


class LoopDetector:
    """The same step, tool calls and arguments alike, this many times in a row. 0 turns it off.

    One entry per step: the same call three times inside one answer is one step, not three in a row.

    The same kind of call failing in a row also counts, with other arguments each time, and so do too many search
    steps in a row. `failed` and `searched` return the tool to stop on, or empty."""

    def __init__(self, repeats: int, search_steps: int = 0):
        self.repeats = repeats
        self.search_steps = search_steps
        self.recent: list[str] = []
        self.kinds: list[str] = []
        self.searching = 0

    def stuck(self, step: Step) -> str:
        """The tool the loop is on, or empty."""
        self.recent.append("|".join(sorted({call_key(call) for call in step.calls})))
        if self.repeats > 1 and len(self.recent) >= self.repeats and len(set(self.recent[-self.repeats:])) == 1:
            return (step.calls[-1].get("function") or {}).get("name") or "a tool"
        return ""

    def failed(self, step: Step, results: list) -> str:
        """Called after the tools ran. A step in which every call failed is one kind of failure: the tool name, and for
        shell the program that ran. Any step with a success starts the count again."""
        if not step.calls or not all(str(result).startswith("The tool failed") for result in results):
            self.kinds.clear()
            return ""
        self.kinds.append("|".join(sorted({_kind(call) for call in step.calls})))
        if self.repeats > 1 and len(self.kinds) >= self.repeats and len(set(self.kinds[-self.repeats:])) == 1:
            return self.kinds[-1]
        return ""

    def searched(self, step: Step) -> bool:
        """A step of only searches, too many in a row: the search is not converging."""
        only_search = bool(step.calls) and step.tool_names <= SEARCHES
        self.searching = self.searching + 1 if only_search else 0
        return self.search_steps > 0 and self.searching >= self.search_steps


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
