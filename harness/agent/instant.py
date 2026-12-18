"""A message that is one fixed action ("scroll down", "open Notes", "press cmd+t", "again") runs without a model call.

It goes through the same tool, the same approval and the same refusal list as a call the model makes. Anything
that is not exactly one of these goes to the model, so a sentence is never half-understood.
"""

import re

_SCROLL = re.compile(r"^(?:scroll)\s+(down|up|omlaag|omhoog|naar beneden|naar boven)(?:\s+(\d{1,2}))?$", re.I)
_OPEN = re.compile(r"^(?:open|start)\s+([^\W\d_][\w+\- ]{0,39})$", re.I)
_PRESS = re.compile(r"^(?:press|druk op)\s+((?:[a-z]+\+)*(?:[a-z0-9\[\]]|[a-z]{2,9}))$", re.I)
_AGAIN = re.compile(r"^(?:again|opnieuw|nog een keer)$", re.I)
_DOWN = {"down", "omlaag", "naar beneden"}
_NOT_AN_APP = re.compile(r"^(?:the|a|an|de|het|een|mijn|my|this|dit|that|dat|it|het)\b", re.I)


def parse(text: str, last: tuple | None = None):
    """(tool name, arguments) for a message that is exactly one instant action, else None."""
    text = " ".join(text.split()).rstrip(".!")
    if _AGAIN.match(text):
        return last
    found = _SCROLL.match(text)
    if found:
        steps = int(found.group(2) or 5)
        return "computer_scroll", {"dx": 0, "dy": -steps if found.group(1).lower() in _DOWN else steps}
    found = _PRESS.match(text)
    if found:
        return "computer_key", {"combo": found.group(1).lower()}
    found = _OPEN.match(text)
    if found and not _NOT_AN_APP.match(found.group(1)):
        return "computer_open", {"app": found.group(1).strip()}
    return None
