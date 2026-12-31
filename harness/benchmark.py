"""H2 harness benchmark: deterministic, scripted tasks with per-task metrics and a run summary.

Tasks
-----
A  short_answer        – scripted model replies with a known string.
B  tool_read            – scripted tool call reads a file containing a known token.
C  topic_switch_recall  – two user facts in one store, then ask for one back.
D  compact_without_summary – long thread without a summary: the unique fact is in context.
E  compact_with_summary  – same seed but a summary preserves the unique fact.
F  many_tool_calls       – one turn makes twelve tool calls: the spec cache survives every step.
G  tool_specs_trim       – a turn that names one tool pays for that schema only.
H  tool_specs_domain_trim – a file turn after a browser turn pays for neither browser nor
                             desktop schemas, and build() carries no tool specs at all.
I  tool_list_cache_share – the cached share of the prefix stays whole while the tool list
                             is stable and when a tool is hidden, then drops once the new list
                             settles into the prefix.
J  tool_search_defer_loading – deferred tools are names only until ToolSearch loads a full
                             schema, and the same untrimmed set pays fewer tool tokens with deferral on than off.

Run
---
    python -m harness.benchmark --json
    python -m harness.benchmark --out report.json

The default mode is "scripted": no live model, no network, no API keys.
Live mode (``--live``) measures the same tasks against a real model; see
``harness.benchmark_live``. ``--toolcall`` measures tool-call reliability
through the real agent (``harness.benchmark_toolcall``). Both are opt-in
and never run from the test suite.
"""

import argparse
import asyncio
import json
import os
import shutil
import statistics
import sys
import tempfile
import time

from harness.agent.agent import LeanAgent
from harness.agent.context import build, estimate
from harness.agent.store import SessionStore
from harness.agent.tools import Tools

# ── Scripted model ─────────────────────────────────────────────────────

class ScriptModel:
    """Yields scripted stream events. A callable script may inspect a stop event itself."""

    def __init__(self, scripts=(), usage=None):
        self.model = "script"
        self.context_size = 4096
        self.scripts = list(scripts)
        self.usage = usage or {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 2},
        }
        self.ready_calls = 0
        self.reply = None
        self.seen = []  # the messages every request carried, for checks on what the model got
        self.tool_seen = []  # the tool schemas every request carried, for checks on the trim

    def ready(self):
        self.ready_calls += 1

    def stream(self, messages, tools=None, stop=None, opened=None):
        self.seen.append(list(messages))  # fit() mutates in place, so keep a copy of this request
        # Tool definitions ride as system messages now, not a tools field: read the specs
        # the model saw back out of the definition messages, in order.
        seen: list = []
        for message in messages:
            if message.get("tool_defs") and message.get("content"):
                seen.extend(json.loads(message["content"].split("\n", 1)[1]))
        self.tool_seen.append(seen if seen else (tools or []))
        step = self.scripts.pop(0)
        if opened is not None and self.reply is not None:
            opened(self.reply)
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            yield from step(stop)
            return
        for event in step:
            if stop is not None and stop.is_set():
                return
            yield event

    def complete(self, messages):
        # A background summary runs after the turn consumed every script.
        if self.scripts and isinstance(self.scripts[-1], BaseException):
            raise self.scripts.pop()
        return ""


# ── Helpers ────────────────────────────────────────────────────────────

# The measured columns every benchmark row carries, filled from the agent's usage line.
_USAGE_COLUMNS = ("first_ms", "first_action_ms", "input_tokens", "output_tokens", "cached_tokens", "steps")


def _usage_of(folder: str) -> dict:
    """The turn's measured columns from the agent's usage line (one JSON object per turn).

    The agent writes usage.jsonl after every turn, with the cached_tokens the model
    reported. A task that ran no turn has no line, so every column is 0.
    """
    path = os.path.join(folder, "usage.jsonl")
    last = ""
    if os.path.isfile(path):
        with open(path) as fh:
            for line in fh:
                if line.strip():
                    last = line
    try:
        usage = json.loads(last) if last else {}
    except json.JSONDecodeError:
        usage = {}
    return {key: usage.get(key) or 0 for key in _USAGE_COLUMNS}


class _Block:
    """A minimal prompt block: LeanAgent reads ``.text`` from each item."""

    def __init__(self, text=""):
        self.text = text


async def _run_turn(agent, session_id, text):
    """Ask the agent one prompt and return (answer_text, path_steps)."""
    await agent.prompt(session_id, [_Block(text)])
    store = agent.stores[session_id]
    bot_messages = [m for m in store.messages() if m["role"] == "bot"]
    answer = bot_messages[-1]["text"] if bot_messages else ""
    tool_count = sum(1 for m in store.messages() if m["role"] == "tool")
    path_steps = 1 + tool_count  # one model step + tool rounds
    return answer, path_steps


async def _run_async_task(name, runner):
    """Run an async task and return a metric dict."""
    start = time.monotonic()
    try:
        result = await runner()
    except Exception as exc:
        elapsed = (time.monotonic() - start) * 1000
        return _make_result(name, ok=False, answer="", path_steps=0,
                            reason=str(exc)[:200], elapsed=elapsed)
    elapsed = (time.monotonic() - start) * 1000
    ok = result.get("ok", False)
    answer = result.get("answer", "")
    path_steps = result.get("path_steps", 0)
    reason = result.get("reason", "") or ("check did not pass" if not ok else "")
    extra = {k: result[k] for k in _USAGE_COLUMNS if k in result}
    return _make_result(name, ok=ok, answer=answer, path_steps=path_steps,
                        reason=reason, elapsed=elapsed, extra=extra)


def _make_result(name, ok, answer, path_steps, reason, elapsed, extra=None):
    """Build one task's metric dict. *extra* may override measured fields (live mode)."""
    row = {
        "id": name,
        "ok": ok,
        "first_ms": 0,
        "total_ms": round(elapsed),
        "input_tokens": 0,
        "output_tokens": estimate(answer) if answer else 0,
        "cached_tokens": 0,
        "steps": 1 if ok else 0,
        "path_steps": path_steps,
        "reason": reason,
    }
    if extra:
        for key in _USAGE_COLUMNS:
            if key in extra and extra[key] is not None:
                row[key] = extra[key]
    return row


# ── Task runners ───────────────────────────────────────────────────────

async def task_short_answer():
    """A: scripted model returns a known string."""
    folder = tempfile.mkdtemp()
    try:
        model = ScriptModel([
            [("thought", "ok"), ("text", "The capital of France is Paris."),
             ("usage", {"prompt_tokens": 10, "completion_tokens": 8,
                         "prompt_tokens_details": {"cached_tokens": 2}})]
        ])
        agent = LeanAgent("Bench", model, folder=folder, tools=Tools("", workspace=folder))
        session = (await agent.new_session(".")).session_id
        answer, path_steps = await _run_turn(agent, session,
                                              "What is the capital of France?")
        ok = "Paris" in answer
        return {"ok": ok, "answer": answer, "path_steps": path_steps, **_usage_of(folder)}
    finally:
        shutil.rmtree(folder, True)


async def task_tool_read():
    """B: model calls read_file on a temp file containing CORAL-TREE-19."""
    folder = tempfile.mkdtemp()
    try:
        target = os.path.join(folder, 'data.txt')
        with open(target, 'w') as fh:
            fh.write('CORAL-TREE-19\nSome data.\n')

        def tool_step(stop):
            """First agent step: request the read_file tool."""
            yield ("tool_calls", [{"id": "t1", "function": {"name": "read_file",
                             "arguments": json.dumps({"path": target})}}])
            yield ("usage", {"prompt_tokens": 20, "completion_tokens": 5,
                              "prompt_tokens_details": {"cached_tokens": 5}})

        def text_step(stop):
            """Second agent step: the answer after the tool returns."""
            yield ("text", "The file says CORAL-TREE-19.")
            yield ("usage", {"prompt_tokens": 25, "completion_tokens": 8,
                              "prompt_tokens_details": {"cached_tokens": 6}})

        model = ScriptModel([tool_step, text_step])
        model.reply = type("Reply", (), {"close": lambda self: None})()
        agent = LeanAgent("Bench", model, folder=folder, tools=Tools("", workspace=folder))
        session = (await agent.new_session(".")).session_id
        answer, path_steps = await _run_turn(agent, session,
                                              "Read data.txt and tell me the code.")
        ok = "CORAL-TREE-19" in answer
        return {"ok": ok, "answer": answer, "path_steps": path_steps, **_usage_of(folder)}
    finally:
        shutil.rmtree(folder, True)


async def task_topic_switch_recall():
    """C: two user facts, then ask for the first one back.

    The task checks that the mascot name still appears in the built context
    (documenting that short threads keep verbatim turns).
    """
    folder = tempfile.mkdtemp()
    try:
        store = SessionStore(folder)
        store.add("user", "My mascot name is Coral.")
        store.add("user", "How do I make scrambled eggs?")
        model = ScriptModel([
            [("text", "I remember your mascot name is Coral."),
             ("usage", {"prompt_tokens": 15, "completion_tokens": 6,
                         "prompt_tokens_details": {"cached_tokens": 3}})]
        ])
        agent = LeanAgent("Bench", model, folder=folder, tools=Tools("", workspace=folder))
        session = (await agent.new_session(".")).session_id
        agent.stores[session] = store
        answer, path_steps = await _run_turn(agent, session,
                                              "What is my mascot name?")
        context = build(store, "Bench")
        context_text = " ".join(m.get("content", "") for m in context)
        ok = "Coral" in answer and "Coral" in context_text
        return {"ok": ok, "answer": answer, "path_steps": path_steps, **_usage_of(folder)}
    finally:
        shutil.rmtree(folder, True)


async def task_compact_without_summary():
    """D: long thread, no summary, the unique fact should still reach the model.

    H4 fixed this: older turns are now kept as a BACKGROUND extract when no summary
    exists yet, so nothing vanishes between turns. The turn runs through the agent
    loop; ok when the fact is in the messages the model actually received.
    """
    folder = tempfile.mkdtemp()
    try:
        store = SessionStore(folder)
        store.add("user", "Remember: SILVER-ORCHID-7 is the special token.")
        for i in range(50):
            store.add("user", f"Filler question {i}?")
            store.add("bot", f"Filler answer {i}.")
        # No summary is set.
        model = ScriptModel([
            [("text", "SILVER-ORCHID-7."),
             ("usage", {"prompt_tokens": 15, "completion_tokens": 6,
                        "prompt_tokens_details": {"cached_tokens": 3}})]
        ])
        agent = LeanAgent("Bench", model, folder=folder, tools=Tools("", workspace=folder))
        session = (await agent.new_session(".")).session_id
        agent.stores[session] = store
        answer, path_steps = await _run_turn(agent, session,
                                              "What is the special token I asked you to remember?")
        sent = " ".join(m.get("content", "") for msgs in model.seen for m in msgs)
        ok = "SILVER-ORCHID-7" in sent
        return {"ok": ok, "answer": answer, "path_steps": path_steps,
                "reason": "" if ok else "older turns dropped before summary exists",
                **_usage_of(folder)}
    finally:
        store.close()  # the background summary may still hold the store; close before the folder goes
        shutil.rmtree(folder, True)


async def task_compact_with_summary():
    """E: same seed, but a summary preserves the unique fact.

    The turn runs through the agent loop; ok when the fact is in the messages the
    model actually received (in the summary or the kept turns).
    """
    folder = tempfile.mkdtemp()
    try:
        store = SessionStore(folder)
        store.add("user", "Remember: SILVER-ORCHID-7 is the special token.")
        for i in range(50):
            store.add("user", f"Filler question {i}?")
            store.add("bot", f"Filler answer {i}.")
        store.set_summary("The user said SILVER-ORCHID-7 is the special token.")
        model = ScriptModel([
            [("text", "SILVER-ORCHID-7."),
             ("usage", {"prompt_tokens": 15, "completion_tokens": 6,
                        "prompt_tokens_details": {"cached_tokens": 3}})]
        ])
        agent = LeanAgent("Bench", model, folder=folder, tools=Tools("", workspace=folder))
        session = (await agent.new_session(".")).session_id
        agent.stores[session] = store
        answer, path_steps = await _run_turn(agent, session,
                                              "What is the special token I asked you to remember?")
        sent = " ".join(m.get("content", "") for msgs in model.seen for m in msgs)
        ok = "SILVER-ORCHID-7" in sent
        return {"ok": ok, "answer": answer, "path_steps": path_steps,
                "reason": "" if ok else "fact dropped even with summary",
                **_usage_of(folder)}
    finally:
        store.close()  # the background summary may still hold the store; close before the folder goes
        shutil.rmtree(folder, True)


async def task_many_tool_calls():
    """F: one turn makes twelve read_file calls, so the turn crosses many model steps.

    Each step rebuilds the tool specs (a used tool drops its schema), so the cached
    list must stay correct while the tool set changes mid-turn. ok when every call ran.
    """
    folder = tempfile.mkdtemp()
    try:
        for i in range(12):
            with open(os.path.join(folder, f"note{i}.txt"), "w") as fh:
                fh.write(f"TOKEN-{i}\n")

        def read_step(index):
            def step(stop):
                yield ("tool_calls", [{"id": f"t{index}", "function": {"name": "read_file",
                                 "arguments": json.dumps({"path": os.path.join(folder, f"note{index}.txt")})}}])
                yield ("usage", {"prompt_tokens": 20, "completion_tokens": 5,
                                 "prompt_tokens_details": {"cached_tokens": 5}})
            return step

        scripts = [read_step(i) for i in range(12)]
        scripts.append([("text", "All twelve notes read: TOKEN-0 through TOKEN-11."),
                        ("usage", {"prompt_tokens": 25, "completion_tokens": 8,
                                   "prompt_tokens_details": {"cached_tokens": 6}})])
        model = ScriptModel(scripts)
        model.reply = type("Reply", (), {"close": lambda self: None})()
        agent = LeanAgent("Bench", model, folder=folder, tools=Tools("", workspace=folder))
        session = (await agent.new_session(".")).session_id
        answer, path_steps = await _run_turn(agent, session, "Read all twelve notes.")
        store = agent.stores[session]
        tool_count = sum(1 for m in store.messages() if m["role"] == "tool")
        ok = tool_count >= 12
        return {"ok": ok, "answer": answer, "path_steps": path_steps,
                "reason": "" if ok else f"only {tool_count} tool calls landed in the turn",
                **_usage_of(folder)}
    finally:
        shutil.rmtree(folder, True)


async def task_tool_specs_trim():
    """G: a turn that names one tool pays for that tool's schema only.

    The request's tool list is trimmed to the tools the turn's words name, so a
    read turn carries read_file and not the browser or desktop tools. The task
    measures the saving: the estimated tokens of the request's tool definitions
    against every builtin's definitions. ok when the named tool is offered, an
    unrelated one is not, and the schemas are smaller than the baseline.
    """
    folder = tempfile.mkdtemp()
    try:
        model = ScriptModel([
            [("text", "The note says hello."),
             ("usage", {"prompt_tokens": 10, "completion_tokens": 5,
                        "prompt_tokens_details": {"cached_tokens": 2}})]
        ])
        tools = Tools("", workspace=folder)
        agent = LeanAgent("Bench", model, folder=folder, tools=tools)
        session = (await agent.new_session(".")).session_id
        baseline = estimate(json.dumps(tools.specs()))  # every builtin, before the turn trims
        answer, path_steps = await _run_turn(agent, session, "Read note.txt and tell me what is in it")
        requested = model.tool_seen[0] if model.tool_seen else []
        offered = {spec["function"]["name"] for spec in requested}
        saved = baseline - estimate(json.dumps(requested))
        ok = "read_file" in offered and "browser_tabs" not in offered and saved > 0
        return {"ok": ok, "answer": answer, "path_steps": path_steps,
                "reason": "" if ok else f"tool schemas not trimmed (saved {saved} tokens)",
                **_usage_of(folder)}
    finally:
        shutil.rmtree(folder, True)


async def task_tool_specs_domain_trim():
    """H: a file turn after a browser turn adds the file tools without moving the frozen list.

    The tool list is frozen at the first turn and sent as system messages, so the second
    request keeps the first turn's definitions byte-identical and adds the file tools as
    a deferred definition message. The built context itself holds no tool specs at all.
    """
    folder = tempfile.mkdtemp()
    try:
        model = ScriptModel([
            [("text", "The tab is open."),
             ("usage", {"prompt_tokens": 10, "completion_tokens": 5,
                        "prompt_tokens_details": {"cached_tokens": 2}})],
            [("text", "The file says hello."),
             ("usage", {"prompt_tokens": 10, "completion_tokens": 5,
                        "prompt_tokens_details": {"cached_tokens": 2}})],
        ])
        tools = Tools("", workspace=folder)
        agent = LeanAgent("Bench", model, folder=folder, tools=tools)
        session = (await agent.new_session(".")).session_id
        await _run_turn(agent, session, "Read the Chrome tab and tell me its title")
        answer, path_steps = await _run_turn(agent, session, "What is in the file?")
        first = {spec["function"]["name"] for spec in model.tool_seen[0]}
        second = {spec["function"]["name"] for spec in model.tool_seen[-1]}
        built = build(agent.stores[session], "Bench", tools=tools.specs())
        spec_text = json.dumps(built)
        ok = "browser_tabs" in first and "read_file" in second and first <= second and all(
            spec["function"]["description"] not in spec_text for spec in tools.specs())
        return {"ok": ok, "answer": answer, "path_steps": path_steps,
                "reason": "" if ok else f"domain trim failed: first={sorted(first)} second={sorted(second)}",
                **_usage_of(folder)}
    finally:
        shutil.rmtree(folder, True)


async def task_tool_list_cache_share():
    """I: the cached share stays whole while the tool list is stable, and a change only drops it
    once the new list settles into the prefix.

    Two builds with the same tool set share the whole cacheable prefix, tool-name line included,
    and the actual Chat Completions and Anthropic requests built from them are byte-identical.
    Hiding one tool keeps the old line in the prefix and puts the new line in the tail, so the
    cached share and the system blocks are still whole; the next build with the hidden set moves
    the new line into the prefix and the cached share against the first build drops. The cached
    share is the common prefix of the cache-marked text, over its length.
    """
    folder = tempfile.mkdtemp()
    try:
        store = SessionStore(folder)
        store.add("user", "What is 2+2?")
        store.add("bot", "4.")

        def cached_text(messages):
            return "\n".join(m.get("content", "") for m in messages if m.get("cache"))

        def share(first, second):
            common = 0
            for a, b in zip(first, second, strict=False):
                if a != b:
                    break
                common += 1
            return common / len(first) if first else 0.0

        from harness.agent.models import AnthropicMessages, ChatCompletions

        specs = Tools().specs()
        first = build(store, "Bench", model_window=8192, tools=specs)
        second = build(store, "Bench", model_window=8192, tools=Tools().specs())
        stable = share(cached_text(first), cached_text(second))
        chat = ChatCompletions("http://127.0.0.1:9/v1", "test-model")
        anthropic = AnthropicMessages("test-model", "fake-key")
        stable_request = (
            chat._request(first, stream=False, tools=Tools().specs()).data
            == chat._request(second, stream=False, tools=Tools().specs()).data
            and json.dumps(anthropic._body(first, stream=False, tools=Tools().specs()))
            == json.dumps(anthropic._body(second, stream=False, tools=Tools().specs())))
        tools = Tools()
        tools.hide(["browser_tabs"])
        changed_build = build(store, "Bench", model_window=8192, tools=tools.specs())
        changed = share(cached_text(first), cached_text(changed_build))
        system_stable = (
            json.loads(chat._request(first, stream=False, tools=Tools().specs()).data)["messages"][0]
            == json.loads(chat._request(changed_build, stream=False, tools=tools.specs()).data)["messages"][0]
            and json.dumps(anthropic._body(first, stream=False, tools=Tools().specs())["system"])
            == json.dumps(anthropic._body(changed_build, stream=False, tools=tools.specs())["system"]))
        new_line = "Available tools: " + ", ".join(
            sorted(s["function"]["name"] for s in tools.specs()))
        tail_text = "\n".join(m.get("content", "") for m in changed_build if not m.get("cache"))
        settled = build(store, "Bench", model_window=8192, tools=tools.specs())
        settled_share = share(cached_text(first), cached_text(settled))
        ok = stable == 1.0 and changed == 1.0 and settled_share < 1.0 and stable_request \
            and system_stable and "Available tools:" in cached_text(second) and new_line in tail_text \
            and new_line not in cached_text(changed_build) and new_line in cached_text(settled)
        return {"ok": ok,
                "answer": f"stable cached share {stable:.2f}, changed {changed:.2f}, "
                          f"settled {settled_share:.2f}",
                "path_steps": 1,
                "reason": "" if ok else f"stable {stable}, changed {changed}, settled {settled_share}"}
    finally:
        shutil.rmtree(folder, True)


async def task_tool_search_defer_loading():
    """J: deferred tools cost a name only until ToolSearch loads their full schema.

    The token check compares the same untrimmed set with deferral on and off: both call
    specs() with no turn, so neither is trimmed or delegated, and the only difference is
    stubs for deferred tools plus the ToolSearch spec. The agent turn then checks the
    promotion: a scripted ToolSearch for browser promotes browser_read, so the next request
    carries its full schema, with defer_loading cleared, while the first one did not.
    """
    folder = tempfile.mkdtemp()
    try:
        plain = Tools("", workspace=folder)
        await plain.start()
        deferred_tools = Tools("", workspace=folder, defer_tools=True)
        await deferred_tools.start()
        plain_specs = plain.specs()
        deferred_specs = deferred_tools.specs()
        plain_tokens = estimate(json.dumps(plain_specs))
        deferred_tokens = estimate(json.dumps(deferred_specs))
        # Same tool set, apart from ToolSearch itself.
        same_set = {spec["function"]["name"] for spec in deferred_specs} \
            == {spec["function"]["name"] for spec in plain_specs} | {"ToolSearch"}

        def search_step(stop):
            yield ("tool_calls", [{"id": "s1", "function": {"name": "ToolSearch",
                              "arguments": json.dumps({"query": "browser"})}}])
            yield ("usage", {"prompt_tokens": 20, "completion_tokens": 5,
                             "prompt_tokens_details": {"cached_tokens": 5}})

        model = ScriptModel([
            search_step,
            [("text", "Found the browser tools."),
             ("usage", {"prompt_tokens": 25, "completion_tokens": 8,
                        "prompt_tokens_details": {"cached_tokens": 6}})],
        ])
        agent = LeanAgent("Bench", model, folder=folder,
                          tools=Tools("", workspace=folder, defer_tools=True))
        session = (await agent.new_session(".")).session_id
        answer, path_steps = await _run_turn(agent, session, "Show the browser tabs")
        first = {spec["function"]["name"]: spec for spec in model.tool_seen[0]}
        second = {spec["function"]["name"]: spec for spec in model.tool_seen[1]}
        ok = ("ToolSearch" in first and "read_file" in first
              and first["browser_read"]["function"].get("defer_loading") is True
              and not first["browser_read"]["function"]["parameters"].get("properties")
              and "defer_loading" not in first["read_file"]["function"]
              and "ToolSearch" in second
              and bool(second["browser_read"]["function"]["parameters"].get("properties"))
              and "defer_loading" not in second["browser_read"]["function"]
              and same_set and deferred_tokens < plain_tokens)
        return {"ok": ok, "answer": answer, "path_steps": path_steps,
                "reason": "" if ok else f"deferral failed: first={sorted(first)} second={sorted(second)} "
                                        f"deferred {deferred_tokens} vs plain {plain_tokens} same_set={same_set}",
                **_usage_of(folder)}
    finally:
        shutil.rmtree(folder, True)


# ── Summary computation ────────────────────────────────────────────────

def _median(values):
    """Return the median of a list of numbers, or 0 when empty."""
    try:
        return round(statistics.median(values))
    except statistics.StatisticsError:
        return 0


def _summary(tasks):
    """Build a run summary from the task results."""
    passed = [t for t in tasks if t["ok"]]
    failed = [t for t in tasks if not t["ok"]]
    return {
        "n": len(tasks),
        "passed": len(passed),
        "failed": len(failed),
        "median_first_ms": _median(t["first_ms"] for t in tasks),
        "median_total_ms": _median(t["total_ms"] for t in tasks),
        "median_input_tokens": _median(t["input_tokens"] for t in tasks),
        "median_output_tokens": _median(t["output_tokens"] for t in tasks),
        "median_path_steps": _median(t["path_steps"] for t in tasks),
        "cost": 0,
    }


# ── Task registry ──────────────────────────────────────────────────────

# Each entry is (name, runner).
TASKS = [
    ("short_answer", task_short_answer),
    ("tool_read", task_tool_read),
    ("topic_switch_recall", task_topic_switch_recall),
    ("compact_without_summary", task_compact_without_summary),
    ("compact_with_summary", task_compact_with_summary),
    ("many_tool_calls", task_many_tool_calls),
    ("tool_specs_trim", task_tool_specs_trim),
    ("tool_specs_domain_trim", task_tool_specs_domain_trim),
    ("tool_list_cache_share", task_tool_list_cache_share),
    ("tool_search_defer_loading", task_tool_search_defer_loading),
]


async def run_all():
    """Run every task in the suite and return the full report dict."""
    results = []
    for name, runner in TASKS:
        results.append(await _run_async_task(name, runner))
    return {"suite": "h2", "mode": "scripted", "tasks": results, "summary": _summary(results)}


def compare_before_after(before_reports, after_reports, bootstrap_seed=12345, n_bootstrap=10000):
    """Compare multiple before/after benchmark runs, pairing run i with run i per task.

    Args:
        before_reports: List of report dicts (before runs).
        after_reports: List of report dicts (after runs).
        bootstrap_seed: Fixed seed for bootstrap resampling (for reproducibility).
        n_bootstrap: Number of bootstrap samples.

    Returns:
        Dict with:
        - n_runs: Number of paired runs.
        - pairs: List of (before_tasks_by_id, after_tasks_by_id) for each pair.
        - flips: {"to_pass": int, "to_fail": int} counts of pass status changes.
        - mean_delta: {"steps": float, "input_tokens": float} mean differences.
        - ci_low, ci_high: Bootstrap 95% CI for mean input_tokens delta.
        - per_task: Dict mapping task_id -> {"delta_steps": int, "delta_input_tokens": int}.
    """
    if not before_reports or not after_reports:
        return {
            "n_runs": 0,
            "pairs": [],
            "flips": {"to_pass": 0, "to_fail": 0},
            "mean_delta": {"steps": 0.0, "input_tokens": 0.0},
            "ci_low": 0.0,
            "ci_high": 0.0,
            "per_task": {},
        }

    n_runs = min(len(before_reports), len(after_reports))
    pairs = []
    to_pass_count = 0
    to_fail_count = 0
    steps_deltas = []
    input_tokens_deltas = []
    per_task_stats = {}

    for i in range(n_runs):
        before_tasks = {t["id"]: t for t in before_reports[i]["tasks"]}
        after_tasks = {t["id"]: t for t in after_reports[i]["tasks"]}

        pairs.append((before_tasks, after_tasks))

        for task_id in before_tasks:
            if task_id not in after_tasks:
                continue

            before_task = before_tasks[task_id]
            after_task = after_tasks[task_id]

            before_ok = before_task.get("ok", False)
            after_ok = after_task.get("ok", False)

            # Detect flips.
            if not before_ok and after_ok:
                to_pass_count += 1
            elif before_ok and not after_ok:
                to_fail_count += 1

            # Compute deltas.
            before_steps = before_task.get("steps", 0)
            after_steps = after_task.get("steps", 0)
            before_tokens = before_task.get("input_tokens", 0)
            after_tokens = after_task.get("input_tokens", 0)

            steps_delta = after_steps - before_steps
            tokens_delta = after_tokens - before_tokens

            steps_deltas.append(steps_delta)
            input_tokens_deltas.append(tokens_delta)

            # Accumulate per-task stats.
            if task_id not in per_task_stats:
                per_task_stats[task_id] = {"steps_deltas": [], "input_tokens_deltas": []}
            per_task_stats[task_id]["steps_deltas"].append(steps_delta)
            per_task_stats[task_id]["input_tokens_deltas"].append(tokens_delta)

    # Compute means.
    mean_steps = sum(steps_deltas) / len(steps_deltas) if steps_deltas else 0.0
    mean_tokens = sum(input_tokens_deltas) / len(input_tokens_deltas) if input_tokens_deltas else 0.0

    # Bootstrap CI for mean input_tokens delta.
    import random
    rng = random.Random(bootstrap_seed)
    bootstrap_means = []
    for _ in range(n_bootstrap):
        sample = [input_tokens_deltas[rng.randrange(len(input_tokens_deltas))] for _ in range(len(input_tokens_deltas))]
        bootstrap_means.append(sum(sample) / len(sample))

    bootstrap_means.sort()
    ci_low_idx = int(0.025 * len(bootstrap_means))
    ci_high_idx = int(0.975 * len(bootstrap_means))
    ci_low = bootstrap_means[ci_low_idx] if bootstrap_means else 0.0
    ci_high = bootstrap_means[ci_high_idx] if bootstrap_means else 0.0

    # Build per-task summary.
    per_task_summary = {}
    for task_id, stats in per_task_stats.items():
        mean_task_steps = sum(stats["steps_deltas"]) / len(stats["steps_deltas"]) if stats["steps_deltas"] else 0
        mean_task_tokens = sum(stats["input_tokens_deltas"]) / len(stats["input_tokens_deltas"]) if stats["input_tokens_deltas"] else 0
        per_task_summary[task_id] = {
            "delta_steps": mean_task_steps,
            "delta_input_tokens": mean_task_tokens,
        }

    return {
        "n_runs": n_runs,
        "pairs": [],  # Don't include full task dicts in output, just the count.
        "flips": {"to_pass": to_pass_count, "to_fail": to_fail_count},
        "mean_delta": {"steps": mean_steps, "input_tokens": mean_tokens},
        "ci_low": ci_low,
        "ci_high": ci_high,
        "per_task": per_task_summary,
    }


# ── CLI ────────────────────────────────────────────────────────────────

def main(argv=None):
    parser = argparse.ArgumentParser(description="H2 harness benchmark")
    parser.add_argument("--out", metavar="PATH", help="Write JSON report to file")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout")
    parser.add_argument("--live", action="store_true",
                        help="Measure the live tasks plus the coding-fix suite against a real model (opt-in; not used by tests)")
    parser.add_argument("--seed", type=int, metavar="N",
                        help="Fixed seed sent to the model for reproducible A/B pairs (live mode only)")
    parser.add_argument("--compare", nargs="+", metavar="BEFORE.json",
                        help="Compare before runs (one or more JSON report files)")
    parser.add_argument("--vs", nargs="+", metavar="AFTER.json",
                        help="After runs to compare against before (same count as --compare)")
    parser.add_argument("--toolcall", action="store_true",
                        help="Tool-call reliability through the real agent (opt-in; needs a model)")
    parser.add_argument("--reps", type=int, default=1, help="Repeats per task, with --toolcall")
    parser.add_argument("--pi", action="store_true", help="Also score Pi, with --toolcall, when it is installed")
    parser.add_argument("--agent-python", default="", help="Python that runs harness.agent, with --toolcall")
    parser.add_argument("--pythonpath", default="", help="PYTHONPATH for that agent, with --toolcall")
    parser.add_argument("--base-url", default="", help="Model URL, with --toolcall")
    parser.add_argument("--external", action="store_true",
                        help="External pilot (SWE-bench Lite / Terminal-Bench); gated by HARNESS_EXTERNAL_PILOT=1")
    args = parser.parse_args(argv)

    if args.compare and args.vs:
        # Compare mode: read reports and compute statistics.
        if len(args.compare) != len(args.vs):
            print("Error: --compare and --vs must have the same number of files", file=sys.stderr)
            return {"error": "mismatched file counts"}

        before_reports = []
        for path in args.compare:
            try:
                with open(path) as fh:
                    before_reports.append(json.load(fh))
            except (OSError, json.JSONDecodeError) as exc:
                print(f"Error reading {path}: {exc}", file=sys.stderr)
                return {"error": str(exc)}

        after_reports = []
        for path in args.vs:
            try:
                with open(path) as fh:
                    after_reports.append(json.load(fh))
            except (OSError, json.JSONDecodeError) as exc:
                print(f"Error reading {path}: {exc}", file=sys.stderr)
                return {"error": str(exc)}

        result = compare_before_after(before_reports, after_reports)
        if args.json:
            print(json.dumps(result, indent=2))
        return result

    if args.external:
        from harness.benchmark_external import main as _external_main
        return _external_main(["--json"] if args.json else [])

    # Normal run mode.
    if args.toolcall:
        from harness.benchmark_toolcall import run_toolcall
        report = asyncio.run(run_toolcall(
            reps=args.reps, with_pi=args.pi, agent_python=args.agent_python or None,
            pythonpath=args.pythonpath or None, **({"base_url": args.base_url} if args.base_url else {})))
    elif args.live:
        from harness.benchmark_live import run_all_coding_fix, run_all_live
        live_report = asyncio.run(run_all_live(seed=args.seed))
        coding_report = asyncio.run(run_all_coding_fix(seed=args.seed))
        tasks = live_report["tasks"] + coding_report["tasks"]
        report = {"suite": "h2", "mode": "live", "model": live_report.get("model"),
                  "tasks": tasks, "summary": _summary(tasks),
                  "live": live_report["summary"], "coding_fix": coding_report["summary"]}
        if args.seed is not None:
            report["seed"] = args.seed
    else:
        report = asyncio.run(run_all())

    if args.json:
        print(json.dumps(report, indent=2))

    if args.out:
        with open(args.out, "w") as fh:
            json.dump(report, fh, indent=2)
        print(f"Report written to {args.out}", file=sys.stderr)

    return report


if __name__ == "__main__":
    main()
