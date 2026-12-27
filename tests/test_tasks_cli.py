"""Should run `python -m botwidget task` against a temp state dir, with no Qt.

Drop @unittest.expectedFailure on a test in the same change that makes it pass.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TaskCli(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.state)
        block = os.path.join(self.root, "block")
        os.makedirs(block)
        with open(os.path.join(block, "sitecustomize.py"), "w", encoding="utf-8") as fh:
            fh.write(
                "import sys\n"
                "class _BlockQt:\n"
                "    def find_spec(self, name, path, target=None):\n"
                "        if name == 'PySide6' or name.startswith('PySide6.') or "
                "name.startswith('botwidget.qt_ui'):\n"
                "            raise ImportError(name + ' blocked')\n"
                "        return None\n"
                "sys.meta_path.insert(0, _BlockQt())\n"
            )
        self.env = os.environ.copy()
        self.env["PYTHONPATH"] = block + os.pathsep + self.env.get("PYTHONPATH", "")
        self.env["HARNESS_AGENT_DIR"] = self.state
        self.env.pop("GIT_DIR", None)
        self.env.pop("GIT_WORK_TREE", None)

    def invoke(self, args):
        return subprocess.run(
            [sys.executable, "-m", "botwidget", *args],
            cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=30, check=False)

    def test_add_list_and_show_with_json_and_without_qt(self):
        """Should print the key, the list line, and JSON, and fail a missing key."""
        added = self.invoke(["task", "add", "--title", "Fix tests", "--body", "until green",
                          "--state-dir", self.state])
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertEqual(added.stdout.strip(), "T-1")
        listed = self.invoke(["task", "list", "--state-dir", self.state])
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(listed.stdout.strip(), "T-1 queued Fix tests")
        as_json = self.invoke(["task", "list", "--json", "--state-dir", self.state])
        self.assertEqual(as_json.returncode, 0, as_json.stderr)
        payload = json.loads(as_json.stdout)
        self.assertEqual(payload[0]["key"], "T-1")
        self.assertEqual(payload[0]["title"], "Fix tests")
        self.assertEqual(payload[0]["body"]["goal"], "until green")
        shown = self.invoke(["task", "show", "T-1", "--state-dir", self.state])
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual(
            shown.stdout.strip(),
            "T-1 queued\nFix tests\ngoal: until green\nresult: \nsha: \nprogress:")
        raw = self.invoke(["task", "show", "T-1", "--json", "--state-dir", self.state])
        self.assertEqual(json.loads(raw.stdout)["status"], "queued")
        missing = self.invoke(["task", "show", "T-9", "--state-dir", self.state])
        self.assertEqual(missing.returncode, 1)
        self.assertIn("no such task", missing.stderr)

    def test_add_for_a_named_bot_writes_that_bots_folder(self):
        """Should write tasks.json under agent/<bot> when --bot names the target bot and no state dir is given."""
        env = {key: value for key, value in self.env.items() if key != "HARNESS_AGENT_DIR"}
        added = subprocess.run(
            [sys.executable, "-m", "botwidget", "task", "add", "--title", "For Ada",
             "--body", "goal", "--bot", "Ada"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertEqual(added.stdout.strip(), "T-1")
        path = os.path.join(env["HOME"], ".local", "share", "botwidget", "harness", "agent", "Ada",
                            "tasks.json")
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
        self.assertEqual(payload["tasks"][0]["title"], "For Ada")
        self.assertEqual(payload["tasks"][0]["body"]["goal"], "goal")

    def test_a_task_added_by_the_cli_runs_and_wakes_then_the_next(self):
        """Should wake once per done task, in order, taking the next queued task on the next tick."""
        from harness.agent.tasks import GoalResult, TaskRunner, TaskStore

        out = os.path.join(self.root, "wakes.txt")
        script = os.path.join(self.root, "rec.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("import pathlib, sys\n"
                     "pathlib.Path(sys.argv[1]).open('a', encoding='utf-8').write(sys.argv[2] + '\\n')\n")
        for title in ("first", "second"):
            added = self.invoke(["task", "add", "--title", title, "--body", "g", "--state-dir", self.state])
            self.assertEqual(added.returncode, 0, added.stderr)

        def run_goal(task):
            return GoalResult(ok=True, result="ok " + task["key"])

        runner = TaskRunner(TaskStore(self.state), run_goal, notify=[sys.executable, script, out])
        self.assertEqual(runner.tick(now=1), "T-1")
        self.assertEqual(runner.tick(now=2), "T-2")
        self.assertEqual(TaskStore(self.state).get("T-2")["status"], "done")
        with open(out, encoding="utf-8") as fh:
            self.assertEqual(fh.read().splitlines(), ["T-1 done: ok T-1", "T-2 done: ok T-2"])
