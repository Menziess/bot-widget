"""Decision graph: repeated tool-result -> next-call patterns, replayed without a model call.

Learned only from stored session messages (bot calls followed by tool results), the loop log.
A transition counts when the predecessor's result was a success and the next call is the first
call of the next model step, so replaying it replaces exactly one model decision. An edge is
keyed by the predecessor's result text as well, so a changed result does not replay the old
next call. An edge is replayed only after it was seen twice, its arguments are fully literal,
the next tool does not write, and its check passes: a ``path`` argument must still name an
existing file (``read_file``, ``diff``) or directory (``list_dir``, ``search``, ``find_files``,
``git_*``) in the workspace. A failed predecessor, including a shell command whose tests
failed (stored as a failure), never passes. Anything else goes back to the model. Replay goes
through the normal tool path, so permissions and approvals still apply.
"""

import hashlib
import json
import os
import re
import uuid

MIN_COUNT = 2  # prior sightings before an edge may replace a model call
_FAILED = ("The tool failed", "The user declined", "The user did not answer",
           "There is no tool", "Skipping", "Already done earlier")
_PLACEHOLDER = re.compile(r"\{\{|\$\{|<[^>]+>|\bTODO\b|\bPLACEHOLDER\b", re.IGNORECASE)


def _canonical(call: dict):
    """(name, args) for a call, or None when its arguments are not a JSON object."""
    function = call.get("function") or {}
    try:
        args = json.loads(function.get("arguments") or "{}")
    except (json.JSONDecodeError, TypeError):
        return None
    return function.get("name") or "", args if isinstance(args, dict) else None


def _key(name, args):
    return name, json.dumps(args, sort_keys=True)


def _result_key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _ok(text: str) -> bool:
    return bool((text or "").strip()) and not text.startswith(_FAILED)


_FILE_PATH_TOOLS = {"read_file", "diff"}  # `path` must still name an existing file
_DIR_PATH_TOOLS = {"list_dir", "search", "find_files", "git_status", "git_log", "git_diff"}


def _check(next_name: str, args: dict, workspace: str) -> bool:
    """The compiled check for a replayed call: its `path` still exists. A path tool with
    no workspace to resolve against cannot pass the check, so it goes back to the model."""
    if next_name not in _FILE_PATH_TOOLS | _DIR_PATH_TOOLS:
        return True
    if not workspace:
        return False
    path = args.get("path")
    if not isinstance(path, str) or not path:
        return next_name in _DIR_PATH_TOOLS  # a directory tool defaults to the workspace itself
    target = os.path.expanduser(path)
    if not os.path.isabs(target):
        target = os.path.join(workspace, target)
    return os.path.isfile(target) if next_name in _FILE_PATH_TOOLS else os.path.isdir(target)


def _literal(args: dict) -> bool:
    stack = list(args.values())
    while stack:
        value = stack.pop()
        if isinstance(value, str) and _PLACEHOLDER.search(value):
            return False
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return True


def _steps(messages: list[dict]) -> list[tuple[list[dict], dict[str, str]]]:
    """Each bot step's calls with the tool results by call id that followed it."""
    steps = []
    current = None
    for message in messages:
        if message.get("role") == "bot" and message.get("calls"):
            try:
                calls = json.loads(message["calls"])
            except (json.JSONDecodeError, TypeError):
                calls = []
            if current is not None:
                steps.append(current)
            current = (calls, {})
        elif current is not None and message.get("role") == "tool" and message.get("call_id"):
            current[1][message["call_id"]] = message.get("text") or ""
    if current is not None:
        steps.append(current)
    return steps


class DecisionGraph:
    def __init__(self):
        self.counts: dict[tuple, int] = {}
        self.seen = 0  # messages already learned by learn_new(), so re-learning history cannot double-count

    def learn(self, messages: list[dict]) -> None:
        steps = _steps(messages)
        for (prev_calls, results), (next_calls, _next_results) in zip(steps, steps[1:], strict=False):
            if not prev_calls or not next_calls:
                continue
            prev, nxt = _canonical(prev_calls[-1]), _canonical(next_calls[0])
            if not prev or not nxt or prev[1] is None or nxt[1] is None:
                continue
            result = results.get(prev_calls[-1].get("id") or "", "")
            if not _ok(result):
                continue
            key = (*_key(*prev), _result_key(result), *_key(*nxt))
            self.counts[key] = self.counts.get(key, 0) + 1

    def learn_new(self, messages: list[dict]) -> None:
        """Learn only messages after `seen`, keeping the last already-learned step as predecessor."""
        if len(messages) <= self.seen:
            return
        start = 0
        for index in range(self.seen - 1, -1, -1):
            if messages[index].get("role") == "bot" and messages[index].get("calls"):
                start = index
                break
        self.learn(messages[start:])
        self.seen = len(messages)

    def lookup(self, prev_call: dict, result: str, allowed: set[str], workspace: str = "") -> dict | None:
        """A fresh call for the recorded next step, or None when the guard does not pass.

        Among valid edges for this predecessor and exact result, the most frequent successor wins.
        """
        prev = _canonical(prev_call)
        if not prev or prev[1] is None or not _ok(result):
            return None
        best = None
        for (prev_name, prev_args, result_key, next_name, next_args), count in self.counts.items():
            if count < MIN_COUNT or (prev_name, prev_args) != _key(*prev) or result_key != _result_key(result):
                continue
            args = json.loads(next_args)
            if next_name not in allowed or not _literal(args) or not _check(next_name, args, workspace) \
                    or (next_name, next_args) == _key(*prev):
                continue
            if best is None or count > best[0]:
                best = (count, next_name, args)
        if best is None:
            return None
        return {"id": uuid.uuid4().hex,
                "function": {"name": best[1], "arguments": json.dumps(best[2], sort_keys=True)}}

    def to_json(self) -> str:
        return json.dumps({"seen": self.seen, "edges": [
            {"prev": [k[0], json.loads(k[1])], "result": k[2], "next": [k[3], json.loads(k[4])],
             "count": count} for k, count in sorted(self.counts.items())]})

    @classmethod
    def from_json(cls, text: str) -> "DecisionGraph":
        graph = cls()
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return graph
        try:
            graph.seen = int(data.get("seen") or 0)
        except (TypeError, ValueError):
            graph.seen = 0
        for edge in data.get("edges") or []:
            try:
                key = (*_key(edge["prev"][0], edge["prev"][1]), edge.get("result") or "",
                       *_key(edge["next"][0], edge["next"][1]))
            except (KeyError, IndexError, TypeError):
                continue
            graph.counts[key] = max(graph.counts.get(key, 0), int(edge.get("count") or 0))
        return graph

    @classmethod
    def load(cls, path: str) -> "DecisionGraph":
        try:
            with open(path) as fh:
                return cls.from_json(fh.read())
        except OSError:
            return cls()

    def save(self, path: str) -> None:
        try:
            with open(path, "w") as fh:
                fh.write(self.to_json())
        except OSError:
            pass  # learning is an optimisation; a read-only folder must not fail a turn


def graph_path(folder: str) -> str:
    return os.path.join(folder, "decision-graph.json")
