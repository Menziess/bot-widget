"""Slash command /tasks. The bubble and the CLI share it. No toolkit."""

import shlex

from harness.agent.tasks import format_list, format_task


def _add_args(tail: str) -> tuple:
    title, body = "", ""
    parts = shlex.split(tail, posix=True)
    index = 0
    while index < len(parts):
        if parts[index] == "--title" and index + 1 < len(parts):
            title = parts[index + 1]
            index += 2
        elif parts[index] == "--body" and index + 1 < len(parts):
            body = parts[index + 1]
            index += 2
        else:
            index += 1
    return title, body


def tasks_command(text: str, store, *, actor: str):
    """None unless this is /tasks. A person may look, stop, and delete. Only the bot or the CLI may add."""
    raw = (text or "").strip()
    bits = raw.split(" ", 1)
    if not bits or bits[0].lower() != "/tasks":
        return None
    rest = bits[1].strip() if len(bits) > 1 else ""
    if not rest:
        return format_list(store.list())
    head, _, tail = rest.partition(" ")
    head = head.lower()
    tail = tail.strip()
    if head == "show":
        task = store.get(tail)
        return format_task(task) if task is not None else "no such task"
    if head == "stop":
        key, _, reason = tail.partition(" ")
        key = key.strip()
        reason = reason.strip() or "stopped"
        try:
            store.stop(key, reason)
        except KeyError:
            return "no such task"
        return f"{key} failed: {reason}"
    if head == "delete":
        key = tail.split(" ", 1)[0].strip()
        try:
            store.delete(key)
        except KeyError:
            return "no such task"
        return f"deleted {key}"
    if head == "add":
        if actor not in ("bot", "cli"):
            return "only the bot can add a task"
        title, body = _add_args(tail)
        task = store.add(title, body)
        return f"added {task['key']}"
    return "usage: /tasks [show KEY | stop KEY [reason] | delete KEY | add --title TITLE [--body GOAL]]"
