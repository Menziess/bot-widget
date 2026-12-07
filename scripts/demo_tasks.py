"""One queued task, a fake agent, a printed list, and one wake. Never the real wake script.

    python scripts/demo_tasks.py
    python scripts/demo_tasks.py --notify-cmd "python -c \"import sys; print(sys.argv[1])\""
"""

import argparse
import os
import shlex
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from harness.agent.tasks import GoalResult, TaskRunner, TaskStore  # noqa: E402


def _botwidget(*args: str, state: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["HARNESS_AGENT_DIR"] = state
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    return subprocess.run(
        [sys.executable, "-m", "botwidget", *args],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=30, check=False)


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one demo task through the store and a fake agent.")
    parser.add_argument("--notify-cmd", default="",
                        help="Wake command. The message is the last argument. Default prints it.")
    args = parser.parse_args(argv)
    if args.notify_cmd.strip():
        notify = shlex.split(args.notify_cmd)
    else:
        notify = [sys.executable, "-c", "import sys; print(sys.argv[1])"]

    state = tempfile.mkdtemp(prefix="demo-tasks-")
    added = _botwidget("task", "add", "--title", "demo: say hello", "--state-dir", state, state=state)
    sys.stdout.write(added.stdout)
    sys.stdout.flush()
    if added.returncode != 0:
        sys.stderr.write(added.stderr)
        return added.returncode

    def run_goal(_task):
        return GoalResult(ok=True, result="hello", sha="demo")

    TaskRunner(TaskStore(state), run_goal, notify=notify).tick(now=1)
    listed = _botwidget("task", "list", "--json", "--state-dir", state, state=state)
    sys.stdout.write(listed.stdout)
    if listed.returncode != 0:
        sys.stderr.write(listed.stderr)
        return listed.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
