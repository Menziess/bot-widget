"""What the bot may draw on the screen: a short note or a circle at a place. No Qt here, so it can be tested without a display."""

KINDS = ("note", "circle", "clear")


def parse_mark(params: dict) -> dict:
    """A mark as plain data, or ValueError with what is wrong. `clear` takes nothing else."""
    kind = str(params.get("kind") or "")
    if kind not in KINDS:
        raise ValueError("kind is note, circle or clear")
    if kind == "clear":
        return {"kind": "clear"}
    try:
        x, y = int(params["x"]), int(params["y"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("a note or circle needs a screen position: x and y") from None
    text = " ".join(str(params.get("text") or "").split())[:120]
    if kind == "note" and not text:
        raise ValueError("a note needs text")
    try:
        radius = min(400, max(10, int(params.get("radius") or 40)))
        seconds = min(60, max(1, int(params.get("seconds") or 8)))
    except (TypeError, ValueError):
        raise ValueError("radius and seconds are whole numbers") from None
    return {"kind": kind, "x": x, "y": y, "text": text, "radius": radius, "seconds": seconds}
