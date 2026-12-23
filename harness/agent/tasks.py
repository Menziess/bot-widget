"""The task list the lean agent works through when it is idle.

One tasks.json next to session.sqlite. A wake is a configured command, one per
finish, failure, wait, or stall. Progress does not wake. A broken notifier is logged.
"""

import json
import logging
import os
import shlex
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from typing import NamedTuple

log = logging.getLogger("harness.agent.tasks")

_MOVES = {
    "queued": ("in_progress", "failed"),
    "in_progress": ("waiting_on_stefan", "done", "failed"),
    "waiting_on_stefan": ("in_progress", "done", "failed"),
}

REVIEW_BATCH = 5  # done tasks since the last review wake


def review_message(batch: list) -> str:
    """One line for the review wake: the batch keys and the newest sha."""
    keys = ",".join(task["key"] for task in batch)
    line = f"review_batch ({len(batch)} done): {keys}"
    sha = next((task.get("sha") for task in reversed(batch) if task.get("sha")), "")
    if sha:
        line += f" [sha {sha}]"
    return line


class GoalResult(NamedTuple):
    ok: bool
    result: str = ""
    sha: str = ""
    waiting: bool = False


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def wake_message(key: str, status: str, result: str, sha: str = "") -> str:
    """One line for the wake command. Blank sha leaves the bracket off."""
    text = " ".join((result or "").split())
    line = f"{key} {status}: {text}"
    if sha:
        line += f" [sha {sha}]"
    return line


def send_wake(command: list, message: str) -> None:
    """Run command + message. An empty command, a missing program, or a bad exit is not an error."""
    if not command:
        return
    try:
        completed = subprocess.run([*command, message], check=False, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        log.warning("task notify failed: %s", error)
        return
    if completed.returncode:
        log.warning("task notify exited %s", completed.returncode)


def default_notify_command() -> list:
    """The wake script. A deployment points task_notify somewhere else."""
    return [os.path.expanduser("~/dotfiles/agents/skills/gbot/scripts/wake-general")]


def notify_command(settings: dict | None = None) -> list:
    """The command from task_notify. Missing key: the default script. Empty value: off."""
    if settings is None:
        try:
            from botwidget.config import widget_config
            settings = widget_config()
        except Exception:
            settings = {}
    if "task_notify" not in settings:
        return default_notify_command()
    raw = str(settings.get("task_notify") or "").strip()
    if not raw:
        return []
    return shlex.split(raw, posix=(os.name != "nt"))


def format_task(task: dict) -> str:
    """Key, title, goal, result, sha, and one progress line each. No trailing newline."""
    body = task.get("body") or {}
    lines = [
        f"{task['key']} {task['status']}",
        task.get("title") or "",
        f"goal: {body.get('goal') or ''}",
        f"result: {body.get('result') or ''}",
        f"sha: {task.get('sha') or ''}",
        "progress:",
    ]
    lines.extend(f"- {line}" for line in body.get("progress") or [])
    return "\n".join(lines)


def format_list(tasks: list) -> str:
    """One `key status title` line, or `(no tasks)`."""
    if not tasks:
        return "(no tasks)"
    return "\n".join(f"{task['key']} {task['status']} {task['title']}" for task in tasks)


class TaskStore:
    """tasks.json in the agent state directory. Each call reads the file again."""

    def __init__(self, state_dir: str):
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)
        self.path = os.path.join(state_dir, "tasks.json")

    def _load(self) -> dict:
        if not os.path.exists(self.path):
            return {"next": 1, "tasks": [], "reviewed_keys": []}
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data.setdefault("next", 1)
        data.setdefault("tasks", [])
        data.setdefault("reviewed_keys", [])
        return data

    def mark_reviewed(self, keys: list) -> None:
        """Mark batch keys reviewed, so the next batch only counts the new done tasks."""
        data = self._load()
        data["reviewed_keys"] = sorted(set(data.get("reviewed_keys", [])) | set(keys))
        self._save(data)

    def review_batch(self) -> list:
        """Done tasks since the last review wake, in order."""
        data = self._load()
        reviewed = set(data.get("reviewed_keys", []))
        return [task for task in data["tasks"] if task["status"] == "done" and task["key"] not in reviewed]

    def _save(self, data: dict) -> None:
        fd, tmp = tempfile.mkstemp(prefix="tasks-", suffix=".json", dir=self.state_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp, self.path)
        except Exception:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            raise

    def _find(self, data: dict, key: str) -> dict:
        for task in data["tasks"]:
            if task["key"] == key:
                return task
        raise KeyError(key)

    def _mutate(self, key: str, change) -> dict:
        data = self._load()
        task = self._find(data, key)
        change(task)
        self._save(data)
        return task

    def add(self, title: str, body: str = "") -> dict:
        data = self._load()
        number = int(data.get("next") or 1)
        now = _stamp()
        task = {
            "key": f"T-{number}",
            "title": title,
            "status": "queued",
            "body": {"goal": body, "progress": [], "result": ""},
            "created": now,
            "updated": now,
            "sha": "",
            "heartbeat": 0.0,
            "tries": 0,
            "stalled": False,
        }
        data["tasks"].append(task)
        data["next"] = number + 1
        self._save(data)
        return task

    def get(self, key: str) -> dict | None:
        for task in self._load()["tasks"]:
            if task["key"] == key:
                return task
        return None

    def list(self) -> list:
        return list(self._load()["tasks"])

    def transition(self, key: str, status: str, *, result: str = "", sha: str = "") -> dict:
        data = self._load()
        task = self._find(data, key)
        if status not in _MOVES.get(task["status"], ()):
            raise ValueError(f"{task['status']} -> {status}")
        if status == "done" and not str(result).strip():
            raise ValueError("done needs a result")
        task["status"] = status
        task["updated"] = _stamp()
        if result:
            task["body"]["result"] = result
        if sha:
            task["sha"] = sha
        self._save(data)
        return task

    def append_progress(self, key: str, line: str) -> dict:
        def change(task: dict) -> None:
            task["body"].setdefault("progress", []).append(line)
            task["updated"] = _stamp()

        return self._mutate(key, change)

    def heartbeat(self, key: str, now: float | None = None) -> dict:
        when = time.time() if now is None else float(now)

        def change(task: dict) -> None:
            task["heartbeat"] = when
            task["stalled"] = False
            task["updated"] = _stamp()

        return self._mutate(key, change)

    def set_tries(self, key: str, tries: int) -> dict:
        def change(task: dict) -> None:
            task["tries"] = int(tries)
            task["updated"] = _stamp()

        return self._mutate(key, change)

    def set_result(self, key: str, result: str) -> dict:
        def change(task: dict) -> None:
            task["body"]["result"] = result
            task["updated"] = _stamp()

        return self._mutate(key, change)

    def set_sha(self, key: str, sha: str) -> dict:
        def change(task: dict) -> None:
            task["sha"] = sha
            task["updated"] = _stamp()

        return self._mutate(key, change)

    def set_stalled(self, key: str, stalled: bool) -> dict:
        def change(task: dict) -> None:
            task["stalled"] = bool(stalled)
            task["updated"] = _stamp()

        return self._mutate(key, change)

    def delete(self, key: str) -> None:
        data = self._load()
        if not any(task["key"] == key for task in data["tasks"]):
            raise KeyError(key)
        data["tasks"] = [task for task in data["tasks"] if task["key"] != key]
        self._save(data)

    def stop(self, key: str, reason: str) -> dict:
        return self.transition(key, "failed", result=reason)


class TaskRunner:
    """One task at a time. Tick runs it; stall_check only notices a quiet heartbeat."""

    def __init__(self, store, run_goal, *, stall_s: float = 600, max_tries: int = 3,
                 notify: list | None = None, clock=None, review_batch: int = REVIEW_BATCH):
        self.store = store
        self.run_goal = run_goal
        self.stall_s = stall_s
        self.max_tries = max_tries
        self.notify = list(notify) if notify is not None else notify_command()
        self.clock = clock or time.time
        self.review_batch = review_batch

    def _now(self, now):
        return self.clock() if now is None else now

    def _wake(self, key: str, status: str, result: str, sha: str = "") -> None:
        send_wake(self.notify, wake_message(key, status, result, sha))

    def _review_wake(self) -> None:
        batch = self.store.review_batch()
        if len(batch) < self.review_batch:
            return
        send_wake(self.notify, review_message(batch))
        self.store.mark_reviewed([task["key"] for task in batch])

    def prepare(self, now: float | None = None) -> dict | None:
        """The task to run now, already in progress, or None when the queue is held."""
        now = self._now(now)
        tasks = self.store.list()
        active = [task for task in tasks if task["status"] == "in_progress"]
        if active:
            self.store.heartbeat(active[0]["key"], now)
            return self.store.get(active[0]["key"])
        if any(task["status"] == "waiting_on_stefan" for task in tasks):
            return None
        queued = [task for task in tasks if task["status"] == "queued"]
        if not queued:
            return None
        key = queued[0]["key"]
        self.store.transition(key, "in_progress")
        self.store.heartbeat(key, now)
        return self.store.get(key)

    def complete(self, key: str, result: GoalResult) -> None:
        """Record one check. A pass needs text after strip. Waiting does not spend a try."""
        if result.sha:
            self.store.set_sha(key, result.sha)
        if result.waiting:
            self.store.transition(key, "waiting_on_stefan", result=result.result)
            self._wake(key, "waiting_on_stefan", result.result, result.sha)
            return
        if result.ok and result.result.strip():
            text = result.result.strip()
            self.store.transition(key, "done", result=text, sha=result.sha)
            self._wake(key, "done", text, result.sha)
            self._review_wake()
            return
        tries = int(self.store.get(key)["tries"]) + 1
        self.store.set_tries(key, tries)
        if tries >= self.max_tries:
            self.store.transition(key, "failed", result=result.result)
            self._wake(key, "failed", result.result, result.sha)
            return
        if result.result:
            self.store.set_result(key, result.result)

    def tick(self, now: float | None = None) -> str | None:
        task = self.prepare(now)
        if task is None:
            return None
        self.complete(task["key"], self.run_goal(task))
        return task["key"]

    def note_progress(self, key: str, line: str, *, now: float | None = None) -> None:
        self.store.append_progress(key, line)
        self.store.heartbeat(key, self._now(now))

    def stall_check(self, now: float | None = None) -> str | None:
        """One wake when the running task's heartbeat goes quiet. A repeat is silence."""
        now = self._now(now)
        active = [task for task in self.store.list() if task["status"] == "in_progress"]
        if not active:
            return None
        task = active[0]
        if task.get("stalled"):
            return None
        if now - float(task.get("heartbeat") or 0) < self.stall_s:
            return None
        self.store.set_stalled(task["key"], True)
        self._wake(task["key"], "stall", "no progress")
        return task["key"]

    def adopt(self) -> dict | None:
        """The in-progress task after a restart. Does not run it and does not insert a row."""
        active = [task for task in self.store.list() if task["status"] == "in_progress"]
        return active[0] if active else None


async def run_task_turn(agent, task: dict, session_id: str) -> GoalResult:
    """One goal through agent.prompt. Permission is unchanged. Ok only on `done: `."""
    from acp.schema import TextContentBlock

    goal = ((task.get("body") or {}).get("goal") or "").strip() or (task.get("title") or "")
    try:
        response = await agent.prompt(session_id, [TextContentBlock(type="text", text=goal)])
    except Exception as error:
        return GoalResult(ok=False, result=f"{type(error).__name__}: {error}")
    stop = getattr(response, "stop_reason", "") or ""
    store = agent.stores.get(session_id)
    messages = store.messages() if store is not None else []
    declined = any(item.get("role") == "tool" and "declined" in (item.get("text") or "") for item in messages)
    answer = ""
    for item in reversed(messages):
        if item.get("role") == "bot":
            answer = item.get("text") or ""
            break
    if stop == "refusal" or declined or stop != "end_turn":
        return GoalResult(ok=False, result=" ".join(answer.split()))
    body = answer.strip()
    prefix = "done: "
    if body.startswith(prefix) and body[len(prefix):].strip():
        return GoalResult(ok=True, result=body[len(prefix):].strip())
    return GoalResult(ok=False, result=body)
