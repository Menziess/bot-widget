"""Baseline for fast responses: the same three short requests, timed the same way.

Chat (no tool), a lookup (read_file), and a computer action (the instant
"scroll down"). Each row reads the agent's usage line, so first_ms is time to the
first visible word and first_action_ms is time to the first tool decision; the
route the small router chose is logged too. Live mode uses the env model; the
tests inject scripted models, so no second model is ever loaded.
"""

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace

from harness.agent.agent import LeanAgent
from harness.agent.tools import Tools


class _Approver:
    """Accepts every approval, as in benchmark_live: the baseline measures the tool, not the wait for Allow."""

    async def request_permission(self, session_id, tool_call, options):
        return SimpleNamespace(outcome=SimpleNamespace(outcome="selected", option_id="allow"))

    async def session_update(self, **_):
        pass

# (id, kind, text, check) — fixed, so a later run is comparable to this one.
REQUESTS = [
    ("chat", "chat", "What is the capital of France?",
     lambda answer: "Paris" in answer),
    ("lookup", "tools", "Read data.txt and tell me the code.",
     lambda answer: "CORAL-TREE-19" in answer),
    ("computer", "computer", "scroll down",
     lambda answer: answer == "Done."),
]


def gpu_free_mib() -> int | None:
    """Free VRAM in MiB from nvidia-smi, or None when there is no GPU to ask."""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5).stdout.strip()
        used, total = out.splitlines()[0].split(",")
        return int(total) - int(used)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def _last_usage(folder: str) -> dict:
    path = os.path.join(folder, "usage.jsonl")
    if not os.path.isfile(path):
        return {}
    with open(path) as fh:
        lines = [line for line in fh if line.strip()]
    try:
        return json.loads(lines[-1]) if lines else {}
    except json.JSONDecodeError:
        return {}


def _cleanup(folder, agent):
    if agent is not None:
        for store in list(getattr(agent, "stores", {}).values()):
            try:
                store.close()
            except Exception:
                pass
    shutil.rmtree(folder, True)


async def measure(make_model) -> dict:
    """Run REQUESTS once each; *make_model(request_id)* supplies the model per request."""
    rows = []
    for request_id, kind, text, check in REQUESTS:
        folder = tempfile.mkdtemp()
        started = time.monotonic()
        agent = None
        try:
            if kind == "tools":
                with open(os.path.join(folder, "data.txt"), "w") as fh:
                    fh.write("CORAL-TREE-19\nSome data.\n")
            # A benchmark, not the widget: tools run without an approval bubble,
            # as in benchmark_live, so the timing is the tool's, not the wait for Allow.
            agent = LeanAgent("Latency", make_model(request_id), folder=folder,
                              tools=Tools("", workspace=folder, permission="allow"))
            agent.conn = _Approver()
            session = (await agent.new_session(".")).session_id
            class Block:
                pass
            block = Block()
            block.text = text
            await agent.prompt(session, [block])
            store = agent.stores[session]
            bot = [m for m in store.messages() if m["role"] == "bot"]
            answer = bot[-1]["text"] if bot else ""
            usage = _last_usage(folder)
            rows.append({"id": request_id, "kind": kind, "route": usage.get("route", "main"),
                         "first_ms": usage.get("first_ms", 0),
                         "first_action_ms": usage.get("first_action_ms", 0),
                         "total_ms": round((time.monotonic() - started) * 1000),
                         "ok": bool(check(answer)), "answer": answer})
        finally:
            _cleanup(folder, agent)
    return {"suite": "latency", "gpu_free_mib": gpu_free_mib(), "requests": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fast-response baseline: chat, lookup, computer action")
    parser.add_argument("--live", action="store_true", help="Run against the env model (opt-in)")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out", metavar="PATH")
    args = parser.parse_args(argv)
    if not args.live:
        parser.error("pass --live to measure against the env model; tests inject scripted models")
    from harness.agent.models import from_environment

    report = asyncio.run(measure(lambda _request_id: from_environment()))
    if args.json:
        print(json.dumps(report, indent=2))
    if args.out:
        with open(args.out, "w") as fh:
            json.dump(report, fh, indent=2)
    return report


if __name__ == "__main__":
    main()
