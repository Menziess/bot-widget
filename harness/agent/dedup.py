"""Collapse repeated tool outputs by content hash.

When the same file is read twice, or a grep / shell command is run with the
same args and produces the same output, the second result is replaced with
a one-line reference instead of being sent again.  The model still has
access to the full output through the path recorded on the first result.

Settings: HARNESS_DEDUP_WINDOW (tool results from this many turns ago are
checked; default 6, the same as RESULT_KEEP).
"""

import hashlib
import os


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode(errors="replace")).hexdigest()[:12]


def dedup_results(
    results: list[dict],
    window: int | None = None,
) -> list[dict]:
    """Return *results* (newest first) with repeated contents collapsed.

    Each item is ``{"name": str, "shown": str, "full": str, "path": str}``.
    Duplicates are detected by hashing the *shown* text.  When a later item
    (older turn) has the same hash as an earlier item (newer turn), it is
    replaced with a dict that has ``"_dedup": True`` and the ``"shown"``
    text is a one-line reference like::

        [read_file path.py: same as turn 1, line 1]

    ``window`` limits how far back to look; ``None`` checks all previous
    results.
    """
    if window is None:
        window = int(os.environ.get("HARNESS_DEDUP_WINDOW") or 6)

    seen: dict[str, int] = {}  # hash -> index in results
    out: list[dict] = []

    for idx, item in enumerate(results):
        h = _hash(item["shown"])
        if idx < window and h in seen:
            slot = seen[h]
            ref = f"[{item['name']}: same as result {slot + 1}]"
            out.append({"_dedup": True, "name": item["name"], "shown": ref})
        elif idx < window:
            seen[h] = idx
            out.append(item)
        else:
            # Beyond the window: keep as-is (no dedup check needed)
            out.append(item)

    return out
