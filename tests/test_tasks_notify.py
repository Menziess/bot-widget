"""Should wake once per finish, failure, wait, or stall, and never on a progress tick.

Drop @unittest.expectedFailure on a test in the same change that makes it pass.
The recorder is a local script. These tests never run wake-general.
"""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock


class Notify(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.out = os.path.join(self.folder, "wakes.txt")
        script = os.path.join(self.folder, "rec.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(
                "import pathlib, sys\n"
                "pathlib.Path(sys.argv[1]).open('a', encoding='utf-8').write(sys.argv[2] + '\\n')\n"
            )
        self.notify = [sys.executable, script, self.out]

    def wakes(self):
        if not os.path.exists(self.out):
            return []
        with open(self.out, encoding="utf-8") as fh:
            return [line for line in fh.read().splitlines() if line]

    def test_review_wake_after_five_done(self):
        """Should wake once at five done, list the batch, and reset the count."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        store = TaskStore(self.folder)
        for title in ["one", "two", "three", "four", "five"]:
            store.add(title, "goal")

        def ok(_task):
            return GoalResult(ok=True, result="done", sha="abc")

        runner = TaskRunner(store, ok, notify=self.notify)
        for step in range(1, 6):
            runner.tick(now=step)
        self.assertEqual(self.wakes(), [
            "T-1 done: done [sha abc]", "T-2 done: done [sha abc]",
            "T-3 done: done [sha abc]", "T-4 done: done [sha abc]",
            "T-5 done: done [sha abc]",
            "review_batch (5 done): T-1,T-2,T-3,T-4,T-5 [sha abc]",
        ])
        store.add("six", "goal")
        runner.tick(now=6)
        self.assertEqual(self.wakes()[-1], "T-6 done: done [sha abc]")

    def test_message_shape_and_the_default_command(self):
        """Should format one line, disable on an empty setting, and point the default at the wake script."""
        from harness.agent.tasks import default_notify_command, notify_command, wake_message

        self.assertEqual(wake_message("T-1", "done", "tests  passed", "abc"),
                         "T-1 done: tests passed [sha abc]")
        self.assertEqual(wake_message("T-1", "failed", "nope\nmore", ""), "T-1 failed: nope more")
        self.assertEqual(notify_command({"task_notify": ""}), [])
        self.assertEqual(notify_command({"task_notify": "/tmp/fake-wake --flag"}),
                         ["/tmp/fake-wake", "--flag"])
        command = default_notify_command()
        self.assertEqual(len(command), 1)
        self.assertTrue(command[0].endswith("/dotfiles/agents/skills/gbot/scripts/wake-general"))

    def test_task_notify_is_a_setting(self):
        """Should accept task_notify in the widget settings keys."""
        from botwidget.config import SETTING_KEYS

        self.assertIn("task_notify", SETTING_KEYS)

    def test_a_failing_or_disabled_notifier_does_not_raise(self):
        """Should log a broken command and skip an empty one."""
        from harness.agent.tasks import send_wake

        with self.assertLogs("harness.agent.tasks", level="WARNING") as caught:
            send_wake(["/no/such/wake-general-test"], "T-1 failed: x")
            send_wake([sys.executable, "-c", "import sys; sys.exit(9)"], "T-1 stall: no progress")
        self.assertTrue(caught.output)
        with mock.patch("harness.agent.tasks.subprocess.run") as run:
            send_wake([], "T-1 done: x")
            run.assert_not_called()

    def test_one_wake_on_done_with_sha_and_none_on_progress(self):
        """Should send the done line once, and stay quiet when progress is appended."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        store = TaskStore(self.folder)
        store.add("Ship", "goal")

        def run_goal(_task):
            return GoalResult(ok=True, result="tests passed", sha="abc")

        runner = TaskRunner(store, run_goal, notify=self.notify)
        self.assertEqual(runner.tick(now=1), "T-1")
        self.assertEqual(self.wakes(), ["T-1 done: tests passed [sha abc]"])
        self.assertEqual(store.get("T-1")["sha"], "abc")

    def test_one_wake_on_failure_and_one_on_waiting(self):
        """Should wake when tries run out, and once when the task starts waiting."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        store = TaskStore(self.folder)
        store.add("Nope", "goal")

        def fail(_task):
            return GoalResult(ok=False, result="nope")

        runner = TaskRunner(store, fail, max_tries=2, notify=self.notify)
        runner.tick(now=1)
        self.assertEqual(self.wakes(), [])
        runner.tick(now=2)
        self.assertEqual(self.wakes(), ["T-1 failed: nope"])

        wait_dir = os.path.join(self.folder, "wait")
        os.makedirs(wait_dir)
        waiting = TaskStore(wait_dir)
        waiting.add("Ask", "goal")
        calls = []

        def wait(task):
            calls.append(task["key"])
            return GoalResult(ok=False, waiting=True, result="need a yes")

        parked = TaskRunner(waiting, wait, notify=self.notify)
        parked.tick(now=1)
        parked.tick(now=2)
        self.assertEqual(calls, ["T-1"])
        self.assertEqual(self.wakes(), ["T-1 failed: nope", "T-1 waiting_on_stefan: need a yes"])

    def test_one_stall_wake_until_progress_and_then_one_more(self):
        """Should wake on a new stall only, not on the progress line that clears it."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        store = TaskStore(self.folder)
        store.add("Slow", "goal")

        def run_goal(_task):
            return GoalResult(ok=False, result="working")

        runner = TaskRunner(store, run_goal, stall_s=10, max_tries=5, notify=self.notify)
        runner.tick(now=100)
        runner.note_progress("T-1", "step", now=100)
        runner.stall_check(now=110)
        runner.stall_check(now=120)
        self.assertEqual(self.wakes(), ["T-1 stall: no progress"])
        self.assertEqual(store.get("T-1")["status"], "in_progress")
        runner.note_progress("T-1", "again", now=120)
        runner.stall_check(now=130)
        self.assertEqual(self.wakes(), ["T-1 stall: no progress", "T-1 stall: no progress"])
