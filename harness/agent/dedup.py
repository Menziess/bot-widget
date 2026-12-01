"""Replace repeated tool outputs with a one-line reference.

When the same file is read (or the same shell command returns the same output) twice
in the kept window, the second occurrence is replaced with a short reference such as
"read_file path.py: same content as result 2". This saves context tokens without losing
information — the model can still look at the first result or re-read the file.
"""

import hashlib


def deduplicate_results(results: list[dict]) -> list[dict]:
    """Return a deduplicated copy of *results*.

    *results* is ordered newest-first (as ``context.build()`` passes them).
    When two results have identical ``"shown"`` content, the older one (later in
    the list) is replaced with a one-line reference pointing to the newer one.

    Parameters
    ----------
    results : list[dict]
        Each item is ``{"name": str, "shown": str, "full": str, "path": str}``.

    Returns
    -------
    list[dict]
        Same structure, but duplicates carry a ``"ref"`` key (a one-line reference)
        instead of ``"shown"``.
    """
    seen: dict[str, int] = {}  # hash → index in *results* of the newest match
    out: list[dict] = []

    for idx, item in enumerate(results):
        content_hash = hashlib.sha256(item["shown"].encode(errors="replace")).hexdigest()
        if content_hash in seen:
            orig_idx = seen[content_hash]
            orig = results[orig_idx]
            out.append({
                "name": item["name"],
                "ref": f"{orig['name']}: same content as result {orig_idx + 1}",
            })
        else:
            seen[content_hash] = idx
            out.append(item)

    return out
