"""A turn of the agent as data: what one model step produced, and the checks that decide whether the turn may end.

The loop in agent.py only moves messages. What a step means is decided here:

- A step with tool calls is progress. Its text is commentary and never the answer.
- A step without tool calls is the end of the turn, unless a guard sends the model back to work.
- A guard reads the facts of the turn and answers with one nudge or nothing. Each guard speaks at most `limit` times
  per turn, so a check that can never be satisfied cannot hold a turn forever.
- A request or a claim is an obligation, and only a call of the right tool discharges it. One table says which.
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
# Closing words that promise work, or claim it was done. One list for every tool.
PROMISE = re.compile(r"\b(ik ga|ik zal|ik probeer|ik kan het (wel )?proberen|laat me|laat mij|even kijken|let me|let's|"
                     r"i'll|i will|i'm going to|i am going to)\b")
DONE_CLAIM = re.compile(r"\b(done|klaar|gedaan|geschreven|uitgevoerd|aangemaakt|written|created|executed|ran)\b")
# A claim that something was written needs a tool in this turn that can write; the others need any tool.
WRITE_CLAIM = re.compile(r"\b(wrote|written|saved|created|now contains|geschreven|opgeslagen|aangemaakt|bevat nu)\b")
WRITERS = {"write_file", "edit", "shell", "delete_file"}
# A place on this machine: a home path, a drive path, or an absolute path with at least two parts (`/demo` is a command).
PATH = re.compile(r"(?<![\w/\\.])(?:~|[A-Za-z]:)?(?:[\\/][\w.\-~]+){2,}|(?<![\w/\\.])~(?:[\\/][\w.\-~]+)+")

SEARCHES = {"search", "find_files"}
CHANGERS = {"write_file", "edit", "delete_file", "memory_write", "memory_forget"}  # shell can change things too, but a shell call is also how a check runs

# The user asking for something to be changed.
CHANGE_ASK = re.compile(r"\b(write|create|change|fix|repair|delete|remove|schrijf|maak|wijzig|verwijder|repareer)\b",
                        re.IGNORECASE)
# A snake_case word is a tool name, and so is the word before "tool" ("your accessibility tool"); `edit` or `search`
# alone are also plain words.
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


# Tools that only read — no file change, no system call.
READ_ONLY = frozenset({
    "read_file", "list_dir", "vault_list", "accessibility", "browser_tabs", "browser_read",
    "search", "find_files", "git_status", "git_log", "git_diff", "diff",
    "memory_read", "memory_forget",
})
# Tools that modify files.
FILE_WRITERS = frozenset({"write_file", "edit", "delete_file"})
# Tools that call the OS.
OS_TOOLS = frozenset({"shell"})
# Tools that talk to the browser.
BROWSER_TOOLS = frozenset({"browser_tabs", "browser_read"})
# Tools that drive the desktop GUI.
GUI_TOOLS = frozenset({"computer_click", "computer_scroll", "computer_type", "computer_key", "computer_drag",
                       "computer_window"})


@dataclass
class Turn:
    """What the guards may look at."""

    user_text: str
    offered: set[str]
    skill_on: bool = False
    called: set[str] = field(default_factory=set)
    unverified: bool = False  # something was changed and no later step looked at anything
    tool_failed: bool = False  # the step before this one called tools, and every one failed

    def turn_needed(self) -> list[str]:
        """Return tool names this turn cannot possibly need.

        The heuristic looks at what the user asked for and which tools were already called.
        A turn that only reads cannot need ``write_file``, ``edit``, ``delete_file``,
        ``shell``, or any desktop-GUI tool.  A turn with no coding hints doesn't need
        ``edit`` or ``delete_file``.  A turn that did not mention a browser doesn't need
        ``browser_tabs`` / ``browser_read``.

        Skill turns are excluded — the skill's ``deny-tools`` front-matter handles that.

        Returns a list of tool names to hide for the duration of this turn.
        """
        # Skill turns: the skill's own deny-tools handle precision hiding.
        if self.skill_on:
            return []

        text = self.user_text.lower()
        hide = []

        # The turn has already called something that writes or shells: a coding turn — do not hide.
        if self.called & FILE_WRITERS or self.called & OS_TOOLS:
            return hide

        # Words that signal a coding / file-writing need.
        coding_words = {"code", "script", "edit", "write", "create", "fix", "bug", "error",
                        "programm", "function", "class", "import", "package", "codeer",
                        "schrijf", "maak", "wijzig", "verwijder"}
        has_coding = bool(coding_words & set(text.split()))

        # No coding hint and no writer called: hide file writers and shell.
        if not has_coding:
            hide.extend(t for t in FILE_WRITERS if t in self.offered)
            if "shell" in self.offered:
                hide.append("shell")

        # The user did not mention a browser: hide browser tools.
        browser_words = {"browser", "chrome", "web", "url", "tab", "pagina", "website"}
        if not (browser_words & set(text.split())):
            hide.extend(t for t in BROWSER_TOOLS if t in self.offered)

        # The user did not ask for desktop automation: hide GUI tools.
        gui_words = {"click", "type", "press", "drag", "window", "app", "desktop",
                     "venster", "klik", "typ", "slepen", "scherm"}
        if not (gui_words & set(text.split())):
            hide.extend(t for t in GUI_TOOLS if t in self.offered)

        return hide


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


class Obligation(Guard):
    """Something asked or claimed that only a tool call can back.

    `where` is the text it reads: what the user wrote, or how the step closes. `needs` is the tools that discharge it:
    a set (any of them), None (any tool at all), an empty set (a call right now, a past one does not count), or
    "match" (the tool the pattern matched). Never in a skill, and never on a closing question."""

    def __init__(self, name, where, pattern, needs, nudge):
        self.name, self.where, self.pattern, self.needs, self.nudge = name, where, pattern, needs, nudge

    def review(self, turn, step):
        said = step.text.strip()
        if turn.skill_on or said.endswith("?"):
            return None
        if self.where == "user":
            if turn.user_text.startswith((TOOL_OUTPUT, RESUME_PROMPT)):  # a finished job is not a question
                return None
            text = turn.user_text
        else:
            text = said[-200:].lower()
        hits = [hit.group(0) for hit in self.pattern.finditer(text)]
        if self.needs == "match":
            hits = sorted({hit for hit in hits if hit in turn.offered and hit not in turn.called})
            if not hits:
                return None
            return Nudge(self.nudge.format(what=", ".join(hits)), tool=hits[0] if len(hits) == 1 else "")
        if not hits:
            return None
        if self.needs is None:
            met = bool(turn.called)
        elif self.needs and not self.needs & turn.offered:
            return None  # the tool is not there to ask for
        else:
            met = bool(turn.called & self.needs)
        if met:
            return None
        return Nudge(self.nudge.format(what=hits[0]), tool=next(iter(self.needs)) if self.needs and len(self.needs) == 1 else "")


OBLIGATIONS = (
    Obligation("named_tool", "user", TOOL_NAME, "match", NAMED_NUDGE),
    Obligation("grounding", "user", PATH, None, GROUNDING_NUDGE),
    Obligation("change", "user", CHANGE_ASK, WRITERS, CHANGE_NUDGE),
    Obligation("promise", "closing", PROMISE, frozenset(), CLAIM_NUDGE),
    Obligation("done", "closing", DONE_CLAIM, None, CLAIM_NUDGE),
    Obligation("write", "closing", WRITE_CLAIM, WRITERS, CLAIM_NUDGE),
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
