"""Edit tool: empty new_string means delete old_string."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from harness.agent.tools import ToolError
from harness.agent.workspace import EditStore, workspace_builtins


class EditDelete(unittest.TestCase):
    def setUp(self):
        self.ws = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.ws, True)
        self.tool = {t.name: t for t in workspace_builtins(self.ws, EditStore())}["edit"]

    def test_empty_new_string_deletes_old_string(self):
        path = os.path.join(self.ws, "f.txt")
        Path(path).write_text("one\ntwo\n")
        out = self.tool.run({"path": "f.txt", "old_string": "two\n", "new_string": ""})
        self.assertEqual(Path(path).read_text(), "one\n")
        self.assertIn("-two", out)

    def test_empty_new_string_is_allowed_in_schema(self):
        self.assertIn("new_string", self.tool.parameters["properties"])
        self.assertNotIn("new_string", self.tool.parameters["required"])
        self.assertIn("old_string", self.tool.parameters["required"])
        self.assertIn("path", self.tool.parameters["required"])

    def test_empty_old_string_still_refused(self):
        path = os.path.join(self.ws, "f.txt")
        Path(path).write_text("abc")
        with self.assertRaises(ToolError) as caught:
            self.tool.run({"path": "f.txt", "old_string": "", "new_string": "x"})
        self.assertIn("old_string is empty", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
