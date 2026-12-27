"""Should pin the task store, the runner, and /tasks. Fails until those modules exist.

Drop @unittest.expectedFailure on a test in the same change that makes it pass.
Pass notify=[] into TaskRunner so a green run never calls the real wake script.
Once the modules exist, run ruff check --fix on this file: a missing import sorts apart from harness.
"""

import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class _Folder(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)


class Store(_Folder):
    """Should keep tasks in one JSON file and refuse illegal moves."""

    def test_add_assigns_keys_and_reload_keeps_them(self):
        """Should number T-1 then T-2, skip a deleted number, and survive a new store."""
        from harness.agent.tasks import TaskStore

        store = TaskStore(self.folder)
        self.assertEqual(store.list(), [])
        first = store.add("one", "g1")
        second = store.add("two", "g2")
        self.assertEqual(first["key"], "T-1")
        self.assertEqual(second["key"], "T-2")
        self.assertEqual(first["body"]["goal"], "g1")
        self.assertEqual(first["status"], "queued")
        self.assertTrue(_STAMP.match(first["created"]))
        self.assertTrue(_STAMP.match(first["updated"]))
        self.assertEqual(first["heartbeat"], 0.0)
        store.delete("T-2")
        third = store.add("three", "g3")
        self.assertEqual(third["key"], "T-3")
        again = TaskStore(self.folder)
        self.assertEqual([task["key"] for task in again.list()], ["T-1", "T-3"])
        self.assertIsNone(again.get("T-9"))

    def test_status_moves_are_checked_and_stop_fails_the_task(self):
        """Should allow only the legal status moves, and stop stores the reason."""
        from harness.agent.tasks import TaskStore

        store = TaskStore(self.folder)
        store.add("t", "g")
        with self.assertRaises(ValueError):
            store.transition("T-1", "done", result="x")
        store.transition("T-1", "in_progress")
        with self.assertRaises(ValueError):
            store.transition("T-1", "done", result="  ")
        done = store.transition("T-1", "done", result="ok", sha="abc")
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["sha"], "abc")
        self.assertEqual(done["body"]["result"], "ok")
        with self.assertRaises(ValueError):
            store.transition("T-1", "in_progress")
        with self.assertRaises(KeyError):
            store.transition("T-9", "failed")
        store.add("u", "g")
        store.transition("T-2", "in_progress")
        stopped = store.stop("T-2", "nope")
        self.assertEqual(stopped["status"], "failed")
        self.assertEqual(stopped["body"]["result"], "nope")
        with self.assertRaises(KeyError):
            store.delete("T-9")
        with self.assertRaises(KeyError):
            store.stop("T-9", "x")

    def test_a_failed_replace_leaves_the_previous_file(self):
        """Should keep the last good JSON when os.replace raises."""
        from harness.agent import tasks as tasks_mod

        store = tasks_mod.TaskStore(self.folder)
        store.add("keep", "g")
        path = os.path.join(self.folder, "tasks.json")
        with open(path, encoding="utf-8") as fh:
            before = fh.read()

        def boom(_src, _dst):
            raise OSError("disk full")

        with mock.patch.object(tasks_mod.os, "replace", boom):
            with self.assertRaises(OSError):
                store.add("lose", "g")
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual([task["key"] for task in tasks_mod.TaskStore(self.folder).list()], ["T-1"])


class Runner(_Folder):
    """Should run one queued task at a time and only finish it after a real pass."""

    def test_tick_takes_the_oldest_then_the_next(self):
        """Should finish T-1 before it starts T-2."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        store = TaskStore(self.folder)
        store.add("first", "g")
        store.add("second", "g")
        seen = []

        def run_goal(task):
            seen.append(task["key"])
            return GoalResult(ok=True, result="ok " + task["key"])

        runner = TaskRunner(store, run_goal, notify=[])
        self.assertEqual(runner.tick(now=1), "T-1")
        self.assertEqual(store.get("T-1")["status"], "done")
        self.assertEqual(runner.tick(now=2), "T-2")
        self.assertEqual(seen, ["T-1", "T-2"])

    def test_one_task_at_a_time_and_done_only_after_a_check(self):
        """Should keep working T-1 until a non-blank pass, and leave T-2 queued."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        store = TaskStore(self.folder)
        store.add("first", "g")
        store.add("second", "g")
        calls = []

        def run_goal(task):
            calls.append(task["key"])
            if len(calls) == 1:
                return GoalResult(ok=True, result="  ")
            return GoalResult(ok=True, result="ready")

        runner = TaskRunner(store, run_goal, notify=[])
        self.assertEqual(runner.tick(now=1), "T-1")
        self.assertEqual(store.get("T-1")["status"], "in_progress")
        self.assertEqual(store.get("T-1")["tries"], 1)
        self.assertEqual(runner.tick(now=2), "T-1")
        self.assertEqual(calls, ["T-1", "T-1"])
        self.assertEqual(store.get("T-1")["status"], "done")
        self.assertEqual(store.get("T-1")["body"]["result"], "ready")
        self.assertEqual(store.get("T-2")["status"], "queued")

    def test_failed_after_n_checks_then_the_next_task_starts(self):
        """Should mark the task failed on the Nth bad check and then take the next one."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        store = TaskStore(self.folder)
        store.add("first", "g")
        store.add("second", "g")

        def run_goal(_task):
            return GoalResult(ok=False, result="nope")

        runner = TaskRunner(store, run_goal, max_tries=2, notify=[])
        runner.tick(now=1)
        self.assertEqual(store.get("T-1")["status"], "in_progress")
        self.assertEqual(store.get("T-1")["tries"], 1)
        runner.tick(now=2)
        self.assertEqual(store.get("T-1")["status"], "failed")
        self.assertEqual(store.get("T-1")["body"]["result"], "nope")
        self.assertEqual(runner.tick(now=3), "T-2")
        self.assertEqual(store.get("T-2")["status"], "in_progress")

    def test_waiting_blocks_the_queue(self):
        """Should park the running task on Stefan and not start another."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        store = TaskStore(self.folder)
        store.add("first", "g")
        store.add("second", "g")
        calls = []

        def run_goal(task):
            calls.append(task["key"])
            return GoalResult(ok=False, waiting=True, result="need a yes")

        runner = TaskRunner(store, run_goal, notify=[])
        self.assertEqual(runner.tick(now=1), "T-1")
        self.assertEqual(store.get("T-1")["status"], "waiting_on_stefan")
        self.assertEqual(store.get("T-1")["tries"], 0)
        self.assertIsNone(runner.tick(now=2))
        self.assertEqual(calls, ["T-1"])
        self.assertEqual(store.get("T-2")["status"], "queued")

    def test_a_frozen_heartbeat_stalls_once_and_progress_clears_it(self):
        """Should emit one stall, ignore repeats, and arm again after progress."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore, format_task

        store = TaskStore(self.folder)
        store.add("first", "g")

        def run_goal(_task):
            return GoalResult(ok=False, result="working")

        runner = TaskRunner(store, run_goal, stall_s=10, max_tries=5, notify=[])
        runner.tick(now=100)
        self.assertIsNone(runner.stall_check(now=109))
        self.assertEqual(runner.stall_check(now=110), "T-1")
        self.assertIsNone(runner.stall_check(now=150))
        self.assertTrue(store.get("T-1")["stalled"])
        self.assertEqual(store.get("T-1")["status"], "in_progress")
        store.heartbeat("T-1", now=150)
        self.assertFalse(store.get("T-1")["stalled"])
        self.assertEqual(store.get("T-1")["body"]["progress"], [])
        self.assertEqual(runner.stall_check(now=160), "T-1")
        runner.note_progress("T-1", "moved", now=160)
        self.assertEqual(store.get("T-1")["body"]["progress"], ["moved"])
        self.assertFalse(store.get("T-1")["stalled"])
        self.assertIn("\n- moved\n", format_task(store.get("T-1")) + "\n")
        self.assertIsNone(runner.stall_check(now=169))
        self.assertEqual(runner.stall_check(now=170), "T-1")

    def test_restart_adopts_the_same_in_progress_task(self):
        """Should resume the running key and not insert a second copy."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        store = TaskStore(self.folder)
        store.add("first", "g")
        calls = []

        def run_goal(task):
            calls.append(task["key"])
            return GoalResult(ok=False, result="working")

        TaskRunner(store, run_goal, max_tries=5, notify=[]).tick(now=1)
        later_calls = []

        def later(_task):
            later_calls.append("x")
            return GoalResult(ok=False, result="working")

        adopted = TaskRunner(TaskStore(self.folder), later, notify=[]).adopt()
        self.assertEqual(adopted["key"], "T-1")
        self.assertEqual(adopted["status"], "in_progress")
        self.assertEqual(later_calls, [])
        again = TaskRunner(TaskStore(self.folder), later, notify=[]).adopt()
        self.assertEqual(again["key"], "T-1")
        self.assertEqual([task["key"] for task in TaskStore(self.folder).list()], ["T-1"])
        self.assertEqual(calls, ["T-1"])


class Slash(_Folder):
    """Should let a person look, stop, and delete, and only the bot add."""

    def test_list_show_stop_and_delete(self):
        """Should print key, status, and title, and stop or delete one key."""
        from botwidget.tasks_cmd import tasks_command
        from harness.agent.tasks import TaskStore

        store = TaskStore(self.folder)
        store.add("Alpha", "goal a")
        store.add("Beta", "goal b")
        self.assertEqual(tasks_command("/tasks", store, actor="user"), "T-1 queued Alpha\nT-2 queued Beta")
        shown = "T-1 queued\nAlpha\ngoal: goal a\nresult: \nsha: \nprogress:"
        self.assertEqual(tasks_command("/tasks show T-1", store, actor="user"), shown)
        self.assertEqual(tasks_command("/tasks stop T-1 too long", store, actor="user"), "T-1 failed: too long")
        self.assertEqual(store.get("T-1")["status"], "failed")
        self.assertEqual(store.get("T-1")["body"]["result"], "too long")
        self.assertEqual(tasks_command("/tasks stop T-2", store, actor="user"), "T-2 failed: stopped")
        self.assertEqual(store.get("T-2")["body"]["result"], "stopped")
        self.assertEqual(tasks_command("/tasks delete T-2", store, actor="user"), "deleted T-2")
        self.assertIsNone(store.get("T-2"))
        self.assertIsNone(tasks_command("hello", store, actor="user"))
        self.assertEqual(tasks_command("/tasks", store, actor="user"), "T-1 failed Alpha")

    def test_only_the_bot_or_the_cli_can_add(self):
        """Should refuse a user add and accept the same line from the bot or the cli."""
        from botwidget.tasks_cmd import tasks_command
        from harness.agent.tasks import TaskStore

        store = TaskStore(self.folder)
        refused = tasks_command("/tasks add --title Hello --body G", store, actor="user")
        self.assertEqual(refused, "only the bot can add a task")
        self.assertEqual(store.list(), [])
        self.assertEqual(tasks_command("/tasks add --title Hello --body G", store, actor="bot"), "added T-1")
        self.assertEqual(store.get("T-1")["body"]["goal"], "G")
        self.assertEqual(tasks_command("/tasks add --title Next", store, actor="cli"), "added T-2")
        self.assertEqual(store.get("T-2")["title"], "Next")
        self.assertEqual(store.get("T-2")["body"]["goal"], "")


class KickTasks(unittest.IsolatedAsyncioTestCase):
    """Should drain the queue one kick at a time, waking once per done task, with no `ask` involved."""

    async def test_kick_runs_the_oldest_then_the_next_and_wakes_each(self):
        """Should complete T-1 on the first kick, T-2 on the second, and wake once per done task."""
        from harness.agent.agent import LeanAgent
        from harness.agent.tasks import GoalResult, TaskStore
        from harness.agent.tools import Tools
        from tests.test_harness_direct import ScriptModel

        folder = tempfile.mkdtemp()
        workspace = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, workspace, True)
        out = os.path.join(folder, "wakes.txt")
        script = os.path.join(folder, "rec.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("import pathlib, sys\n"
                     "pathlib.Path(sys.argv[1]).open('a', encoding='utf-8').write(sys.argv[2] + '\\n')\n")
        agent = LeanAgent("Ada", ScriptModel([]), folder=folder,
                          tools=Tools("", workspace=workspace, permission="ask"))
        self.addCleanup(agent.shutdown)
        await agent.new_session(workspace)
        store = TaskStore(folder)
        store.add("first", "goal one")
        store.add("second", "goal two")
        results = iter([GoalResult(ok=True, result="first ok"), GoalResult(ok=True, result="second ok")])

        async def fake_turn(_agent, task, _session_id):
            return next(results)

        with mock.patch("harness.agent.tasks.notify_command",
                        return_value=[sys.executable, script, out]), \
                mock.patch("harness.agent.tasks.run_task_turn", fake_turn):
            await agent.kick_tasks()
            self.assertEqual(store.get("T-1")["status"], "done")
            self.assertEqual(store.get("T-2")["status"], "queued")
            await agent.kick_tasks()
            self.assertEqual(store.get("T-2")["status"], "done")
        with open(out, encoding="utf-8") as fh:
            self.assertEqual(fh.read().splitlines(),
                             ["T-1 done: first ok", "T-2 done: second ok"])


class GoalTurn(unittest.IsolatedAsyncioTestCase):
    """Should run a goal through the normal approval path."""

    async def test_a_write_still_asks_and_allow_all_stays_off(self):
        """Should ask before write_file, leave permission ask, and not mark the goal done."""
        from harness.agent.agent import LeanAgent
        from harness.agent.tasks import TaskStore, run_task_turn
        from harness.agent.tools import Tools
        from tests.test_harness_direct import ScriptModel, call

        folder = tempfile.mkdtemp()
        workspace = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, workspace, True)
        held = {key: os.environ.get(key) for key in
                ("HARNESS_WORKSPACE", "HARNESS_WORKSPACE_PERMISSIONS", "HARNESS_DIFF_PERMISSIONS")}

        def restore():
            for key, value in held.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore)
        os.environ["HARNESS_WORKSPACE"] = workspace
        os.environ["HARNESS_WORKSPACE_PERMISSIONS"] = "ask"
        os.environ["HARNESS_DIFF_PERMISSIONS"] = "ask"

        class Conn:
            def __init__(self):
                self.asks = []

            async def session_update(self, session_id, update):
                return None

            async def request_permission(self, **kwargs):
                self.asks.append(getattr(kwargs.get("tool_call"), "title", ""))

                class Outcome:
                    outcome = "cancelled"
                    option_id = ""

                class Response:
                    outcome = Outcome()

                return Response()

        tool_call = call("write_file", {"path": "a.txt", "content": "x\n"})
        agent = LeanAgent("Ada", ScriptModel([[("tool_calls", [tool_call])]]), folder=folder,
                          tools=Tools("", workspace=workspace, permission="ask"))
        agent.conn = Conn()
        self.addCleanup(agent.shutdown)
        session_id = (await agent.new_session(workspace)).session_id
        store = TaskStore(folder)
        task = store.add("Write a", "create a.txt")
        result = await run_task_turn(agent, task, session_id)
        self.assertEqual(agent.tools.permission, "ask")
        self.assertTrue(agent.conn.asks)
        self.assertFalse(os.path.exists(os.path.join(workspace, "a.txt")))
        self.assertFalse(result.ok)
        texts = [message["text"] for message in agent.stores[session_id].messages() if message["role"] == "user"]
        self.assertIn("create a.txt", texts)
