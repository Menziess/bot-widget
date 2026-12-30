"""One short description per tool: spec() sends it, and nothing longer is stored."""

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from harness.agent.memory import memory_tools_for
from harness.agent.tools import Tool, builtins
from harness.agent.workspace import EditStore, workspace_builtins


def _spec_description(tool):
    return tool.spec()["function"]["description"]


class ToolSpecDescription(unittest.TestCase):
    def test_spec_uses_the_single_description(self):
        t = Tool("x", "short", {}, lambda _: "")
        self.assertEqual(_spec_description(t), "short")
        self.assertEqual(t.description, "short")
        self.assertFalse(hasattr(t, "short_description"))


class BuiltinsSpecDescription(unittest.TestCase):
    def test_every_builtin_spec_description_is_at_most_80_chars(self):
        for t in builtins():
            self.assertLessEqual(len(_spec_description(t)), 80,
                                 f"{t.name} spec description ({len(_spec_description(t))}) exceeds 80 chars: "
                                 f"{_spec_description(t)!r}")

    def test_builtins_total_spec_description_under_3k(self):
        total = sum(len(_spec_description(t)) for t in builtins())
        self.assertLess(total, 3000, f"builtins spec description total: {total} chars")


class WorkspaceToolsSpecDescription(unittest.TestCase):
    def test_every_workspace_tool_spec_description_is_at_most_80_chars(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        for t in workspace_builtins(folder, EditStore()):
            self.assertLessEqual(len(_spec_description(t)), 80,
                                 f"{t.name} spec description ({len(_spec_description(t))}) exceeds 80 chars: "
                                 f"{_spec_description(t)!r}")

    def test_workspace_tools_total_spec_description_under_3k(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        total = sum(len(_spec_description(t)) for t in workspace_builtins(folder, EditStore()))
        self.assertLess(total, 3000, f"workspace tools spec description total: {total} chars")


class MemoryToolsSpecDescription(unittest.TestCase):
    def test_every_memory_tool_spec_description_is_at_most_80_chars(self):
        for t in memory_tools_for():
            self.assertLessEqual(len(_spec_description(t)), 80,
                                 f"{t.name} spec description ({len(_spec_description(t))}) exceeds 80 chars: "
                                 f"{_spec_description(t)!r}")


if __name__ == "__main__":
    unittest.main()
