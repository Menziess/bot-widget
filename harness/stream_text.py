"""The one stage every answer passes through before the bubble.

Streamed chunks and a final copy of the answer, from the lean agent and from an ACP
backend, both go through `fold_chunk`. It keeps one copy of text that was sent again,
and it drops a trailing internal tool name. A skill nudge whose only tool is
`not_for_me` drops the whole reply of that step (`silent_nudge`).

`BOTWIDGET_REPLAY_LOG` appends the raw events to a file outside this checkout.
`scripts/replay_capture` turns that log into a fixture.
"""

import difflib
import functools
import json
import os
import re

# A leaked internal name is structural: an underscore-joined fragment that is
# incomplete (ends in `_`) or glued onto the word before it, or a glued suffix
# ending in me/user (waitforuser). No tool name is listed. A complete
# underscore-joined word standing on its own is kept: it may be a file name
# (`wip_tokenizer.py`), and cutting it mid-stream amputates the word.
# One underscore-joined segment: a run is cut one segment at a time by _tail_cut's loop,
# so no nested repetition (which backtracks exponentially on a long run).
_LEAK = re.compile(r"[a-z]+(?:_[a-z]+)*_$", re.I)

# A short ideograph run glued to a lowercase word: "wacht op jouw指令". A name keeps its
# CJK ("Python的", "使用Python", "API接口"), and so does CJK set off by a space or a quote.
# shortcut: a lowercase word longer than the overlap, glued to CJK, is kept; raise the overlap if that shows up.
_CJK_OVERLAP = 64
_STRAY_CJK = re.compile(
    r"(?<![A-Za-z\u00c0-\u024f])([a-z\u00e0-\u00ff]{2,})[\u3400-\u9fff]{1,8}(?![A-Za-z\u00c0-\u024f])"
)


# A run of leaked names is a few dozen characters at most; only the end of a text is ever looked at.
_WINDOW = 256
_EDGE = 32  # longer than any one leaked name


@functools.lru_cache(maxsize=8)
def _glued(endings: tuple) -> re.Pattern:
    # Glued onto the word before it. An underscore run only counts when a
    # sentence punctuation glues it on ("Booked.not_for_me"); a quote or
    # backtick delimits a word instead, so a name inside it stays, and a
    # letter before the run means the run is part of a longer word. Plain
    # ending names and me/user suffixes also count glued onto a letter
    # ("noteddone"), where the ending name itself is the leak.
    names = "|".join(re.escape(name) for name in sorted(endings, key=len, reverse=True))
    letter = r"(?<=[a-z0-9])(?:" + (names + "|" if names else "") + r"[a-z]+(?:me|user))+$"
    punct = r"(?<=[.,;:!?])(?:" + (names + "|" if names else "") + r"[a-z]+(?:_[a-z]+)+)$"
    return re.compile(letter + "|" + punct, re.I)


def _tail_cut(pattern: re.Pattern, text: str) -> str:
    """The text without the run that `pattern` (anchored at the end) finds. Only the end can match, so only the end
    is looked at: the whole text on every piece of a streamed answer made a long answer quadratic."""
    while True:
        start = max(0, len(text) - _WINDOW - 1)  # one character more, for a pattern that looks behind
        # Back the window start up to a word-run boundary, so a run that
        # starts before the window is still matched from its first segment,
        # and keep the one character before it for a lookbehind.
        while start > 0 and (text[start].isalpha() or text[start] == "_") and (text[start - 1].isalpha() or text[start - 1] == "_"):
            start -= 1
        if start > 0:
            start -= 1
        found = pattern.search(text[start:])
        if not found:
            return text
        text = text[:start + found.start()] + text[start + found.end():]  # `$` also matches before a final newline
        if found.start() > _EDGE or start == 0:
            return text  # the run began well inside the window; one that began at its edge goes on in the next round


def _strip_leak(text: str, endings) -> str:
    """The names a running skill ends with (done, ...) are plain words, so they only count as a leak glued to the text
    before them, and only while a skill runs."""
    text = _tail_cut(_LEAK, text)
    return _tail_cut(_glued(tuple(sorted(endings))), text)


def collapse_repeats(text: str, similar: float = 0.85) -> str:
    """The text without a paragraph that the one before it says again (near word for word).

    A small model that calls a tool, then talks, then calls it again, says the same sentence each time; the steps are
    paragraphs of one answer. Only a near copy goes: a paraphrase may be a different step, and a code block is never
    touched."""
    kept: list[str] = []
    for paragraph in text.split("\n\n"):
        words = re.findall(r"\w+", paragraph.lower())
        if kept and len(words) >= 4 and "```" not in paragraph and "```" not in kept[-1]:
            before = re.findall(r"\w+", kept[-1].lower())
            if difflib.SequenceMatcher(None, before, words, autojunk=False).ratio() >= similar:
                kept[-1] = paragraph  # the later one: it may have corrected a word
                continue
        kept.append(paragraph)
    return "\n\n".join(kept)


def silent_nudge(tool_names: set[str] | None, endings=()) -> bool:
    """A nudge whose only calls are internal, underscore-joined ending names
    (not a plain-word ending such as done) has nothing to show."""
    return bool(tool_names) and all("_" in name and name in endings for name in tool_names)


def _drop_stray_cjk(text: str) -> str:
    return _STRAY_CJK.sub(r"\1", text)


def _clean_cjk(already: str, merged: str) -> str:
    """Drop stray CJK on the new end. `already` is the clean prefix, so a long answer is not rescanned."""
    if already and merged.startswith(already):
        start = max(0, len(already) - _CJK_OVERLAP)
        return merged[:start] + _drop_stray_cjk(merged[start:])
    return _drop_stray_cjk(merged)


def fold_chunk(current: str, chunk: str, tool_names: set[str] | None = None, endings=(),
               new_step: bool = False) -> str:
    """The bubble text after one more piece.

    A piece that already starts with the answer is a longer copy and replaces it.
    A piece equal to the answer was sent again and is ignored.
    A trailing tool-name echo is not part of the answer; `endings` are the tools a running skill ends with.
    `new_step` marks the first piece of another model call, which starts a new paragraph.
    A silent skill nudge (`tool_names` is exactly not_for_me) leaves the answer as it was.
    """
    if silent_nudge(tool_names, endings) or not chunk:
        return current
    if not current or chunk.startswith(current):
        merged = chunk
        already = current if current and chunk.startswith(current) else ""
    else:
        # The first words of another model call are another paragraph: "Ok.Next" is two sentences glued. Inside one
        # call the pieces are the model's own text: "Details" + "Step" is a file name, not two words.
        glue = "\n\n" if new_step and not current[-1].isspace() and not chunk[0].isspace() else ""
        merged = current + glue + chunk
        already = current
    cleaned = _strip_leak(_clean_cjk(already, merged), endings)
    # A step that was only a leaked name leaves no paragraph break behind.
    return cleaned.rstrip() if cleaned != merged else cleaned


def play(steps: list, endings=()) -> str:
    """Bubble text for one captured turn. `steps` is the raw events each model call emitted.

    A step that contains a `nudge` event is a skill nudge. Its text is kept only when
    that step called something other than not_for_me. `final` is the whole answer sent
    again after the chunks, and is folded like any other piece.
    """
    shown = ""
    for step in steps:
        names = {event["name"] for event in step if event.get("kind") == "tool" and event.get("name")}
        nudge = any(event.get("kind") == "nudge" for event in step)
        opened = False
        for event in step:
            if event.get("kind") not in ("text", "final"):
                continue
            shown = fold_chunk(shown, event.get("text") or "", names if nudge else None, endings,
                               new_step=not opened and event.get("kind") == "text")
            opened = opened or event.get("kind") == "text"
    return shown


def _checkout() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def outside_checkout(path: str) -> bool:
    """A real transcript is not written inside the checkout, so it cannot be committed by mistake."""
    abs_path = os.path.abspath(os.path.expanduser(path))
    root = _checkout()
    return abs_path != root and not abs_path.startswith(root + os.sep)


def note_raw(event: dict) -> None:
    """Append one raw backend event when BOTWIDGET_REPLAY_LOG points outside the checkout."""
    path = os.environ.get("BOTWIDGET_REPLAY_LOG", "").strip()
    if not path or not outside_checkout(path):
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(os.path.expanduser(path))), exist_ok=True)
        with open(os.path.expanduser(path), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        return  # the answer is worth more than a debug line


def steps_from_log(text: str) -> list:
    """Events from a replay log, a fixture, or a JSON list.

    Lines tagged source=model win when both the agent and the widget wrote the same file.
    A `step` line starts a new model call.
    """
    stripped = text.strip()
    if not stripped:
        return []
    if stripped[0] in "{[":
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            if isinstance(data.get("steps"), list):
                return data["steps"]
            events = data.get("events")
            return [events] if isinstance(events, list) else []
        if isinstance(data, list):
            return [data]
    rows = []
    for line in stripped.splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    sources = {row.get("source") for row in rows if row.get("source")}
    prefer = "model" if "model" in sources else None
    steps, current = [], []
    for row in rows:
        if prefer and row.get("source") not in (None, prefer):
            continue
        if row.get("kind") == "step":
            if current:
                steps.append(current)
            current = []
            continue
        event = {"kind": row.get("kind")}
        if "text" in row:
            event["text"] = row["text"]
        if "name" in row:
            event["name"] = row["name"]
        current.append(event)
    if current:
        steps.append(current)
    return steps
