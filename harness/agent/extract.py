"""Pick the lines of older turns worth keeping without a model call.

User lines survive when they carry a CAPS-LIKE identifier, ask to be remembered, or
carry a meaningful number; bot lines survive on identifiers and numbers only. A user
message with no surviving line is kept whole, so a plain request is not dropped. The
regexes live here only, so the rolling summarizer can reuse them instead of restating
the heuristics in its prompt.
"""

import re

_TOKEN_RE = re.compile(r"\b[A-Z][A-Z0-9]+(?:-[A-Z0-9]+)+\b")
_REMEMBER_RE = re.compile(r"\b(remember|keep|note|save)\b", re.IGNORECASE)
_NUMBER_RE = re.compile(r"\b\d{2,}\b|\b\d+\.\d+\b")


def _user_lines(text: str) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for part in text.splitlines():
        part = part.strip()
        if not part or part in seen:
            continue
        if _TOKEN_RE.search(part) or _REMEMBER_RE.search(part) or _NUMBER_RE.search(part):
            lines.append(part)
            seen.add(part)
    return lines or [text]


def _bot_lines(text: str) -> list[str]:
    return [part.strip() for part in text.splitlines()
            if part.strip() and (_TOKEN_RE.search(part) or _NUMBER_RE.search(part))]


def pick_lines(messages, budget: int | None = 4000) -> list[str]:
    """The kept lines of *messages*, in order, within *budget* characters.

    The first kept line always survives, even over budget; later lines stop once the
    kept total would exceed *budget*. *budget* counts kept lines only, not wrappers.
    """
    if budget is None:
        budget = 4000
    kept: list[str] = []
    used = 0
    for message in messages:
        text = message.get("text") or message.get("content") or ""
        if not text.strip():
            continue
        for line in _user_lines(text) if message.get("role") == "user" else _bot_lines(text):
            if kept and used + len(line) > budget:
                break
            kept.append(line)
            used += len(line)
    return kept
