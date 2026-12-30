"""Pick the lines of older turns worth keeping without a model call.

User lines survive when their scored tokens carry a CAPS-LIKE identifier, a
remember word, or a meaningful number; bot lines survive on identifiers and
numbers only. A user message with no surviving line is kept whole, so a plain
request is not dropped. The scoring itself lives in harness/agent/tokens.py, the
same place memory retrieval scores by, so tuning it changes both at once.
"""

from harness.agent.tokens import _score_tokens

_REMEMBER_WORDS = {"remember", "keep", "note", "save"}


def _salient(tokens: set[str], *, remember: bool) -> bool:
    """Whether a line's scored tokens carry a signal worth keeping.

    CAPS-LIKE tokens are the only scored tokens that are not already lowercase,
    and meaningful numbers are the only scored tokens that are numeric, so the
    signal reads off the token set instead of a second set of regexes.
    """
    if any(token != token.lower() for token in tokens):
        return True
    if any(token.isdigit() or ("." in token and token.replace(".", "").isdigit())
           for token in tokens):
        return True
    return remember and bool(tokens & _REMEMBER_WORDS)


def _user_lines(text: str) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for part in text.splitlines():
        part = part.strip()
        if not part or part in seen:
            continue
        if _salient(_score_tokens(part), remember=True):
            lines.append(part)
            seen.add(part)
    return lines or [text]


def _bot_lines(text: str) -> list[str]:
    return [part.strip() for part in text.splitlines()
            if part.strip() and _salient(_score_tokens(part.strip()), remember=False)]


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
