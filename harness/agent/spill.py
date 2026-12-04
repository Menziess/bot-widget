"""Large tool output goes to a file, and the model gets the path with the start and the end.

A hard cut at 4000 or 20000 characters hides the part the model needed and gives no way to get it.
Here the whole output is kept in a file under /tmp (read_file and read-only shell commands may read
that folder), and the model sees the head, the tail and where the rest is.

Settings: HARNESS_TOOL_OUTPUT_LIMIT (characters shown before an output spills, default 8000, 0 turns
spilling off), HARNESS_SPILL_DIR (folder), HARNESS_SPILL_KEEP_DAYS (files older than this are removed
when a new one is written, default 7).
"""

import hashlib
import os
import re
import tempfile
import time

DEFAULT_LIMIT = 8000
HEAD_SHARE, TAIL_SHARE = 0.5, 0.3  # of the limit


def limit() -> int:
    try:
        return int(os.environ.get("HARNESS_TOOL_OUTPUT_LIMIT") or DEFAULT_LIMIT)
    except ValueError:
        return DEFAULT_LIMIT


def spill_dir() -> str:
    return os.environ.get("HARNESS_SPILL_DIR") or os.path.join(tempfile.gettempdir(), "botwidget-tool-outputs")


def in_spill_dir(real_path: str) -> bool:
    root = os.path.realpath(spill_dir())
    return real_path == root or real_path.startswith(root + os.sep)


def _prune(folder: str) -> None:
    try:
        days = float(os.environ.get("HARNESS_SPILL_KEEP_DAYS") or 7)
    except ValueError:
        days = 7
    cutoff = time.time() - days * 86400
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if name.endswith(".txt") and os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.remove(path)
    except OSError:
        pass


def spill(text: str, name: str = "tool") -> tuple[str, str]:
    """Return ``(shown, path)``. *shown* is *text* itself when it is small (path is ''), else the head,
    a note with the path and the tail. When the file cannot be written, the head and tail are still shown."""
    cap = limit()
    if cap <= 0 or len(text) <= cap:
        return text, ""
    head, tail = text[:int(cap * HEAD_SHARE)], text[-int(cap * TAIL_SHARE):]
    omitted = len(text) - len(head) - len(tail)
    path = ""
    folder = spill_dir()
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        _prune(folder)
        safe = "".join(ch if ch.isalnum() else "-" for ch in name)[:24] or "tool"
        digest = hashlib.sha256(text.encode(errors="replace")).hexdigest()[:8]
        path = os.path.join(folder, f"{time.strftime('%Y%m%d-%H%M%S')}-{safe}-{digest}.txt")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
    except OSError:
        path = ""
    lines = text.count("\n") + 1
    where = (f"The full output ({len(text)} characters, {lines} lines) is in {path}. Read part of it with "
             f"read_file (offset and limit are line numbers) or search it with rg."
             if path else "The rest could not be saved.")
    return f"{head}\n[... {omitted} characters omitted. {where} ...]\n{tail}", path


# Query words too common to be a relevance signal on their own.
_STOPWORDS = frozenset("""the a an and or but is are was were be been being to of in on at for with from by
as that this these those it its not no yes do does did done have has had having i you he she we they
them his her our your my me us if then than so such can could will would should may might must shall
about into over under between during before after above below out off up down again further once here
there when where why how all any both each few more most other some nor only own same too very just
now also""".split())


def compress(text: str, query: str = "") -> str:
    """Keep only the lines of *text* that are relevant to *query*, by a keyword heuristic.

    Returns *text* unchanged when it is short (5 lines or fewer), when *query* holds no distinctive
    word, or when nothing would be dropped. Otherwise keeps the lines that match a query word, always
    keeps the first and last line (so head and tail survive) and any line that points at the full-output
    file, and adds a note with the number of dropped lines.

    shortcut: substring match, not semantic; upgrade to embedding similarity if relevance is too crude.
    """
    if not isinstance(text, str) or not query:
        return text
    lines = text.split("\n")
    if len(lines) <= 5:
        return text
    words = {w for w in re.split(r"\W+", query.lower()) if len(w) >= 4 and w not in _STOPWORDS}
    if not words:
        return text
    last = len(lines) - 1
    matched = [line for line in lines if any(w in line.lower() for w in words)]
    if not matched:
        return text  # nothing relevant: show everything rather than a filtered version
    kept = []
    for index, line in enumerate(lines):
        lower = line.lower()
        if index == 0 or index == last or "full output" in lower or any(w in lower for w in words):
            kept.append(line)
    if len(kept) == len(lines):
        return text
    omitted = len(lines) - len(kept)
    note = f"[... {omitted} line{'s' if omitted != 1 else ''} omitted as not relevant. Full output: read_file or rg ...]"
    return "\n".join(kept + [note])
