"""Unchanged-read stub (H9): a repeat read_file of an unchanged region costs one short line.

Every read is keyed on (tool, path, offset, limit, mtime, size, ctime, content hash). A repeat with
the same key returns "unchanged since step N" only while the earlier result is still verbatim in
the context (kept in the store, not yet stubbed by context.build); otherwise the file is read again.
Identical reads are also capped within one turn: the third and later get a hint to use the text
already above.
"""

import hashlib
import os

META_KEY = "read_stub"
REPEAT_LIMIT = 3  # the third identical read in a turn is refused; 0 turns the cap off


def _content_digest(path: str) -> str:
    """A short hash of the file bytes. Timestamps alone miss a same-size rewrite: Windows ctime is
    birth time, and a coarse clock can keep mtime and ctime still across the rewrite."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()[:16]


def read_key(name: str, arguments: dict) -> str:
    """The identity of one read: tool name, real path, line window, and the file's mtime, size, ctime
    and content hash. The hash catches a same-size rewrite that leaves the timestamps unchanged."""
    path = os.path.realpath(os.path.expanduser(str(arguments.get("path") or "")))
    try:
        stat = os.stat(path)
        digest = _content_digest(path) if os.path.isfile(path) else "-"
        stamp = f"{stat.st_mtime_ns:x}:{stat.st_size:x}:{stat.st_ctime_ns:x}:{digest}"
    except OSError:
        stamp = "0"
    offset = int(arguments.get("offset") or 0)
    limit = int(arguments.get("limit") or 0)
    parts = [name, path, stamp]
    if offset:
        parts.append(str(offset))
    if limit:
        parts.append(str(limit))
    return "|".join(parts)


def unchanged(store, key: str) -> str | None:
    """The stub text when this read repeats the last one the model still sees, else None."""
    recorded = store.get(META_KEY)
    if not recorded:
        return None
    # The format is "{key}|{text}" where key contains "|" itself, so split on the last one.
    earlier_key, _, earlier_text = recorded.rpartition("|")
    if earlier_key != key:
        return None
    return ("unchanged since step %d: the same text is already above you in this conversation. "
            "Use it, do not read the file again." % (store.count() // 2))


def remember(store, key: str, text: str) -> None:
    """Record this read as the one the next identical read may stub to."""
    store.set(META_KEY, f"{key}|{text}")


def reset(agent) -> None:
    """A new turn: the per-turn repeat counter starts at zero."""
    agent._read_counts = {}


def note(agent, key: str) -> int:
    """Count one read of this key this turn; return how many identical reads came before it."""
    counts = getattr(agent, "_read_counts", None)
    if counts is None:
        counts = agent._read_counts = {}
    counts[key] = counts.get(key, 0) + 1
    return counts[key]


def repeat_hint() -> str:
    return ("You already read this file unchanged in this turn: use the result that is above you. "
            "Reading it again sends the same text twice.")