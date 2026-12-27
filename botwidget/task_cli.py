"""python -m botwidget task. Talks only to the task store. No Qt."""

import argparse
import json
import os
import sys

from harness.agent.tasks import TaskStore, format_list, format_task


def _state_dir(explicit: str, bot: str = "") -> str:
    if explicit:
        return os.path.expanduser(explicit)
    env = (os.environ.get("HARNESS_AGENT_DIR") or "").strip()
    if env:
        return os.path.expanduser(env)
    from harness.agent.store import agent_dir
    return agent_dir(bot or os.environ.get("HARNESS_BOT") or "bot")


def main(argv: list | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state-dir", default="")
    common.add_argument("--bot", default="")
    parser = argparse.ArgumentParser(prog="botwidget task")
    sub = parser.add_subparsers(dest="cmd", required=True)

    add = sub.add_parser("add", parents=[common])
    add.add_argument("--title", required=True)
    add.add_argument("--body", default="")

    listing = sub.add_parser("list", parents=[common])
    listing.add_argument("--json", action="store_true")

    show = sub.add_parser("show", parents=[common])
    show.add_argument("key")
    show.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    store = TaskStore(_state_dir(args.state_dir, args.bot))
    if args.cmd == "add":
        print(store.add(args.title, args.body)["key"])
        return 0
    if args.cmd == "list":
        tasks = store.list()
        print(json.dumps(tasks, ensure_ascii=False) if args.json else format_list(tasks))
        return 0
    task = store.get(args.key)
    if task is None:
        print("no such task", file=sys.stderr)
        return 1
    print(json.dumps(task, ensure_ascii=False) if args.json else format_task(task))
    return 0
