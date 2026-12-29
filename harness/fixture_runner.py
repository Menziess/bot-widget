"""Run one scripted benchmark task from a single JSON fixture.

A fixture names the user prompt, the model steps (text, tool calls, usage),
any seeded files / history / summary, and what must be true of the answer,
of the context built for the next request, and of what the model was sent.
``FixtureRunner`` builds the ``ScriptModel`` and the ``LeanAgent`` from
that one file and returns a benchmark-shaped result row, so a task is one
data file and the test suite can run the same files as regression tests.

Fixture shape::

    {
      "id": "short_answer",
      "metadata": {"expect": "pass"},
      "user": "What is the capital of France?",
      "seed": {"files": {}, "history": [], "summary": ""},
      "steps": [[{"kind": "text", "text": "..."}]],
      "expect_answer_contains": ["Paris"],
      "expect_context_contains": [],
      "expect_sent_contains": [],
      "expect_tool_count_min": 0,
      "expect_tool_offered": [],
      "expect_tool_not_offered": [],
      "expect_tool_trimmed": false
    }

Tool-call arguments may use ``{folder}`` for the task folder. A step entry
``{"repeat": {"count": 12, "step": [...]}}`` repeats one step, rendering
``{index}`` in its ids and arguments; ``seed.history_repeat`` and
``seed.files_repeat`` do the same for seeded history and files.
"""

import glob
import json
import os
import shutil
import tempfile
import time

from harness.agent.agent import LeanAgent
from harness.agent.context import build, estimate
from harness.agent.store import SessionStore
from harness.agent.tools import Tools
from harness.benchmark import ScriptModel, _make_result, _run_turn, _summary, _usage_of


def expected_ok(data):
    """The pass/fail a fixture declares, from its ``metadata`` key."""
    metadata = data.get("metadata") or {}
    if "expect_pass" in metadata:
        return bool(metadata["expect_pass"])
    expect = str(metadata.get("expect", "pass")).lower()
    if expect in ("pass", "true", "ok"):
        return True
    if expect in ("fail", "false", "fail_expected"):
        return False
    raise ValueError(f"unknown metadata.expect: {expect!r}")


def _render(value, mapping):
    """Replace ``{key}`` tokens in every string inside *value*."""
    if isinstance(value, str):
        for key, replacement in mapping.items():
            value = value.replace("{" + key + "}", str(replacement))
        return value
    if isinstance(value, list):
        return [_render(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: _render(item, mapping) for key, item in value.items()}
    return value


def _expand_steps(steps):
    """Expand ``{"repeat": ...}`` step entries into concrete steps."""
    expanded = []
    for entry in steps or []:
        if isinstance(entry, dict) and "repeat" in entry:
            spec = entry["repeat"]
            for index in range(int(spec.get("count", 1))):
                expanded.append(_render(spec["step"], {"index": index}))
        else:
            expanded.append(entry)
    return expanded


def _script_step(events, folder, counter):
    """Turn one fixture step (a list of event dicts) into ScriptModel events."""
    script = []
    for event in events:
        kind = event.get("kind", "")
        if kind in ("text", "thought"):
            script.append((kind, event.get("text") or ""))
        elif kind == "usage":
            script.append(("usage", event.get("usage") or {}))
        elif kind == "finish":
            script.append(("finish", event.get("reason") or "stop"))
        elif kind in ("tool_call", "tool"):
            counter[0] += 1
            arguments = _render(event.get("arguments") or {}, {"folder": folder})
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments)
            script.append(("tool_calls", [{"id": event.get("id") or f"t{counter[0]}",
                                           "function": {"name": event.get("name") or "",
                                                         "arguments": arguments}}]))
        else:
            raise ValueError(f"unknown fixture event kind: {kind!r}")
    return script


class FixtureRunner:
    """Build a scripted model and agent from one fixture file, then run it."""

    def __init__(self, path):
        self.path = os.fspath(path)
        with open(self.path, encoding="utf-8") as fh:
            self.data = json.load(fh)
        self.id = self.data.get("id") or os.path.basename(self.path)
        if self.id.startswith("fixture_"):
            self.id = self.id[len("fixture_"):-len(".json")]

    @classmethod
    def paths(cls, directory):
        return sorted(glob.glob(os.path.join(directory, "fixture_*.json")))

    @classmethod
    async def run_all(cls, directory):
        """Run every fixture in *directory* and return a benchmark-shaped report."""
        results = []
        for path in cls.paths(directory):
            results.append(await cls(path).run())
        return {"suite": "fixtures", "mode": "scripted", "tasks": results,
                "summary": _summary(results)}

    async def run(self):
        """Run the fixture and return one result row.

        ``ok`` is True only when every declared expectation holds, so a
        fixture whose ``metadata`` expects a failure must fail its checks.
        """
        start = time.monotonic()
        folder = tempfile.mkdtemp()
        try:
            return await self._run(folder, start)
        except Exception as exc:
            elapsed = (time.monotonic() - start) * 1000
            return _make_result(self.id, ok=False, answer="", path_steps=0,
                                reason=str(exc)[:200], elapsed=elapsed)
        finally:
            shutil.rmtree(folder, True)

    async def _run(self, folder, start):
        seed = self.data.get("seed") or {}
        for name, content in (seed.get("files") or {}).items():
            target = os.path.join(folder, name)
            os.makedirs(os.path.dirname(target) or folder, exist_ok=True)
            with open(target, "w", encoding="utf-8") as fh:
                fh.write(content)
        files_repeat = seed.get("files_repeat")
        if files_repeat:
            for index in range(int(files_repeat.get("count", 0))):
                rendered = _render(files_repeat, {"index": index})
                target = os.path.join(folder, rendered["name"])
                os.makedirs(os.path.dirname(target) or folder, exist_ok=True)
                with open(target, "w", encoding="utf-8") as fh:
                    fh.write(rendered.get("content") or "")

        counter = [0]
        scripts = [_script_step(step, folder, counter)
                   for step in _expand_steps(self.data.get("steps"))]
        model = ScriptModel(scripts)
        model.reply = type("Reply", (), {"close": lambda self: None})()
        tools = Tools("", workspace=folder)
        baseline = estimate(json.dumps(tools.specs()))
        bot = self.data.get("bot") or "Bench"
        agent = LeanAgent(bot, model, folder=folder, tools=tools)
        session = (await agent.new_session(".")).session_id

        store = None
        if seed.get("history") or seed.get("summary") or seed.get("history_repeat"):
            store = SessionStore(folder)
            for entry in seed.get("history") or []:
                store.add(entry.get("role") or "user", entry.get("text") or "")
            repeat = seed.get("history_repeat")
            if repeat:
                for index in range(int(repeat.get("count", 0))):
                    rendered = _render(repeat, {"index": index})
                    if rendered.get("user"):
                        store.add("user", rendered["user"])
                    if rendered.get("bot"):
                        store.add("bot", rendered["bot"])
            if seed.get("summary"):
                store.set_summary(seed["summary"])
            agent.stores[session] = store

        answer, path_steps = await _run_turn(agent, session, self.data.get("user") or "")

        failures = []
        for needle in self.data.get("expect_answer_contains") or []:
            if needle not in answer:
                failures.append(f"answer does not contain {needle!r}")
        if self.data.get("expect_context_contains"):
            active = agent.stores[session]
            context_text = " ".join(m.get("content", "") for m in build(active, bot))
            for needle in self.data["expect_context_contains"]:
                if needle not in context_text:
                    failures.append(f"built context does not contain {needle!r}")
        sent = " ".join(m.get("content", "") for msgs in model.seen for m in msgs)
        for needle in self.data.get("expect_sent_contains") or []:
            if needle not in sent:
                failures.append(f"model was not sent {needle!r}")
        if self.data.get("expect_tool_count_min"):
            tool_count = sum(1 for m in agent.stores[session].messages() if m["role"] == "tool")
            if tool_count < self.data["expect_tool_count_min"]:
                failures.append(f"only {tool_count} tool calls, expected "
                                f"{self.data['expect_tool_count_min']}")
        if model.tool_seen:
            offered = {spec["function"]["name"] for spec in model.tool_seen[0]}
            for name in self.data.get("expect_tool_offered") or []:
                if name not in offered:
                    failures.append(f"tool {name} not offered")
            for name in self.data.get("expect_tool_not_offered") or []:
                if name in offered:
                    failures.append(f"tool {name} unexpectedly offered")
            if self.data.get("expect_tool_trimmed"):
                saved = baseline - estimate(json.dumps(model.tool_seen[0]))
                if saved <= 0:
                    failures.append("tool schemas not trimmed")
        if store is not None:
            store.close()
        elapsed = (time.monotonic() - start) * 1000
        return _make_result(self.id, ok=not failures, answer=answer,
                            path_steps=path_steps,
                            reason="" if not failures else "; ".join(failures)[:200],
                            elapsed=elapsed, extra=_usage_of(folder))
