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

    @unittest.expectedFailure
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
