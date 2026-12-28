"""A small, local router in front of the main model: no second model, no GPU.

The classifier is deterministic word cues, so it costs nothing and needs no VRAM. It only
names the expected path ("direct", "tools", "computer") or falls back to "main" when the
request is ambiguous, mixed, or a supplied classifier is unsure. The main model still
does all the work; the route is logged in the usage line, and a tools/computer route
gets one short thought first, so the user sees something before the first token.
"""

import re

ROUTES = ("direct", "tools", "computer", "main")

_COMPUTER = re.compile(
    r"\b(open|start|launch|click|press|type|scroll|drag|window|screenshot|"
    r"openen|klik|druk|typ|venster|scherm|muis|toetsenbord)\b", re.I)
_TOOLS = re.compile(
    r"\b(read|file|search|lookup|grep|shell|command|run|browser|tab|url|list)\b"
    r"|\.(txt|py|md|json|sh|csv)\b|\bhttps?://", re.I)
_GREETING = re.compile(r"^(hi|hello|hey|hoi|hallo|thanks|bedankt|ok|okay)\b", re.I)


def _cues(text: str) -> set[str]:
    found = set()
    if _COMPUTER.search(text):
        found.add("computer")
    if _TOOLS.search(text):
        found.add("tools")
    return found


def _local(text: str) -> str:
    """The deterministic route for *text*, or "main" when cues mix or the text is long."""
    text = " ".join(text.split())
    if not text:
        return "main"
    cues = _cues(text)
    if len(cues) > 1 or len(text.split()) > 14:
        return "main"
    if cues:
        return next(iter(cues))
    return "direct" if _GREETING.match(text) or text.endswith("?") else "main"


def classify(text: str, classifier=None) -> str:
    """Route *text* with *classifier* (a callable returning a route name), else locally.

    A label that contradicts a clear cue, an unknown label, or a classifier that raises
    all fall back to "main": the main model decides, and the route never hides a tool
    or computer request behind a direct answer.
    """
    if classifier is not None:
        try:
            label = classifier(text)
        except Exception:
            return "main"
        if label not in ROUTES:
            return "main"
        cues = _cues(text)
        if label == "direct" and cues:
            return "main"
        if label == "tools" and "computer" in cues and "tools" not in cues:
            return "main"
        if label == "computer" and "tools" in cues and "computer" not in cues:
            return "main"
        return label
    return _local(text)


def first_reply(route: str) -> str:
    """One short thought shown before the first token, for routes that expect work."""
    return {"tools": "Looking that up...", "computer": "Working on the screen..."}.get(route, "")
