"""The guards that decide whether a closing step may end the turn.

A request or a claim is an obligation, and only a call of the right tool discharges it.
Each guard reads the structured facts of the turn — which tools ran, in which order, and
whether a checker ran after the last change — and returns its code or nothing. Claim words
in the closing text are still detected with patterns (that is what the words are), but
whether an obligation is met never depends on them: a claim is discharged by the tools
that ran, and a claim buried before the last 200 characters is caught like any other.
Each guard speaks at most `limit` times per turn, so a check that can never be satisfied
cannot hold a turn forever.
"""

import difflib
import re
from collections import Counter
from typing import NamedTuple

from harness import RESUME_PROMPT
from harness.agent.tools import TOOL_OUTPUT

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


class Nudge(NamedTuple):
    code: str  # the guard's name, plus what it named; context.OBLIGATIONS explains the code to the model
    keeps_text: bool = False  # the message it answers is still a message for the user; otherwise a guess or a claim
    tool: str = ""  # the one tool the next request must call, when a single tool is what the guard asked for


class Guard:
    """A check on a step that would end the turn. review() returns the guard's code as a nudge, or None."""

    name = ""
    limit = 1
    strength = 0  # when several guards fire on one step, the strongest vote wins; ties keep the list order

    def review(self, turn, step) -> Nudge | None:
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
# frozenset() is never met, None is any tool (checked), a set is those tools.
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
        groups = {name for hit in CLOSING.finditer(said.lower()) for name, _ in CLAIMS if hit.group(name)}
        for name, needs in CLAIMS:
            if name not in groups or self.used[name]:
                continue
            if needs is None:
                met = bool(turn.called) and turn.checked_since_change()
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
    rendered page since that change. Syntax checks, tests and restarts are not evidence of where an
    element landed, and a measurement before a later change says nothing about the current state."""

    name = "effect"
    strength = 1  # an obligation: a visual claim only a measurement after the last change discharges

    def review(self, turn, step):
        if turn.skill_on or step.text.strip().endswith("?"):
            return None
        if not turn.called & (CHANGERS | {"shell"}):  # shell can change rendered state too
            return None
        if not VISUAL_CLAIM.search(step.text):
            return None
        # The latest decisive tool in order decides: an observer after the last change
        # discharges, a change after the last observer does not. With no recorded order,
        # fall back to whether an observer ran at all.
        for name in reversed(turn.history):
            if name in OBSERVERS:
                return None
            if name in CHANGERS or name == "shell":
                return Nudge(self.name)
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
        if not turn.needs_check and not turn.has_risky_output:
            return None
        if turn.tool_failed:  # FailedToolGuard owns a step where every tool failed
            return None
        if not turn.needs_check:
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

    `needs_check` is False only when a checker has seen the change since it was made, so ReceiptGuard
    and ClaimGuard have nothing left to send back. The confirmation asks the model to state what
    changed and what it checked. Weakest guard, and only once: a confirmation that repeats the
    claim still ends the turn. Shell is left out of the change test — a shell call is also how a
    check runs."""

    name = "review"
    limit = 1

    def review(self, turn, step):
        if turn.skill_on or turn.tool_failed or step.calls:
            return None
        said = step.text.strip()
        if not said or said.endswith("?") or turn.needs_check:
            return None
        if not turn.changed():
            return None
        return Nudge(REVIEW_NUDGE) if re.search(DONE_CLAIM, said, re.IGNORECASE) else None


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

    def reset(self) -> None:
        """Clear the per-turn usage, so guards that hit their limit fire again on the next turn."""
        self.used.clear()

    def review(self, turn, step):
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
