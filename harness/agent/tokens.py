"""The one token heuristic behind memory overlap and the background extract.

Lowercase words of two characters or more, CAPS-LIKE identifiers kept as-is, and
meaningful numbers (two digits or more, or a decimal). Memory retrieval scores
two texts by how much their scored tokens overlap; the background extract keeps
a line when its scored tokens carry a CAPS-LIKE identifier, a remember word, or
a meaningful number. Replacing this one function replaces the heuristic for both.
"""

import re

_CAPS_RE = re.compile(r"\b[A-Z][A-Z0-9]+(?:-[A-Z0-9]+)+\b")
_NUMBER_RE = re.compile(r"\b\d{2,}\b|\b\d+\.\d+\b")


def _score_tokens(text: str) -> set[str]:
    """The scored tokens of *text*: lowercase words, CAPS-LIKE tokens, numbers."""
    tokens: set[str] = set()
    for word in re.findall(r"\b\w+\b", text.lower()):
        if len(word) >= 2:
            tokens.add(word)
    tokens.update(_CAPS_RE.findall(text))
    tokens.update(_NUMBER_RE.findall(text))
    return tokens
