"""Tool description compression: specs use short_description, cutting tool-list tokens."""

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from harness.agent.tools import Tool, builtins
from harness.agent.workspace import EditStore, workspace_builtins


class ShortDescription(unittest.TestCase):
    def test_tool_spec_uses_short_description(self):
        """Tool.spec() puts short_description (not description) into the spec dict."""
        t = Tool("x", "long description", {}, lambda _: "", short_description="short")
        spec = t.spec()["function"]
        self.assertEqual(spec["description"], "short")
        self.assertEqual(t.description, "long description")  # description is preserved

    def test_tool_spec_falls_back_to_description(self):
        """When short_description is not set, spec uses description."""
        t = Tool("y", "fallback desc", {}, lambda _: "")
        spec = t.spec()["function"]
        self.assertEqual(spec["description"], "fallback desc")


class BuiltinsShortDescription(unittest.TestCase):
    def test_all_builtins_have_short_description(self):
        """Every builtin has a short_description that is at most as long as description."""
        for t in builtins():
            self.assertIsNotNone(t.short_description, f"{t.name} has no short_description")
            self.assertLessEqual(len(t.short_description), len(t.description),
                                 f"{t.name} short desc ({len(t.short_description)}) must be ≤ description ({len(t.description)})")

    def test_builtins_total_short_description_under_3k(self):
        """All builtin short descriptions combined are under 3 000 chars."""
        total = sum(len(t.short_description) for t in builtins())
        self.assertLess(total, 3000, f"builtins short desc total: {total} chars")

    def test_builtins_descriptions_cut_by_at_least_half(self):
        """Short descriptions are at least half the size of full descriptions combined."""
        full = sum(len(t.description) for t in builtins())
        short = sum(len(t.short_description) for t in builtins())
        self.assertLess(short, full / 2, f"short ({short}) must be < half of full ({full})")


class WorkspaceToolsShortDescription(unittest.TestCase):
    def test_all_workspace_tools_have_short_description(self):
        """Every workspace builtin has a short_description."""
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, True))
        edit = EditStore()
        for t in workspace_builtins(folder, edit):
            self.assertIsNotNone(t.short_description, f"{t.name} has no short_description")

    def test_workspace_tools_short_description_under_3k(self):
        """All workspace builtin short descriptions combined are under 3 000 chars."""
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, True))
        edit = EditStore()
        total = sum(len(t.short_description) for t in workspace_builtins(folder, edit))
        self.assertLess(total, 3000, f"workspace tools short desc total: {total} chars")

    def test_workspace_tools_descriptions_cut_by_at_least_half(self):
        """Workspace short descriptions are at least half the size of full descriptions combined."""
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, True))
        edit = EditStore()
        tools = workspace_builtins(folder, edit)
        full = sum(len(t.description) for t in tools)
        short = sum(len(t.short_description) for t in tools)
        self.assertLess(short, full / 2, f"short ({short}) must be < half of full ({full})")


class ToolListSize(unittest.TestCase):
    def test_all_tool_descriptions_under_6k_chars(self):
        """Combined descriptions (full) for builtins + workspace are >4000; short versions are <3000."""
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, True))
        edit = EditStore()
        tools = [*builtins(), *workspace_builtins(folder, edit)]
        full = sum(len(t.description) for t in tools)
        short = sum(len(t.short_description) for t in tools)
        self.assertGreater(full, 3500, f"full descriptions should be large ({full})")
        self.assertLess(short, 3000, f"short descriptions should be small ({short})")

    def test_tool_spec_json_size_reduction(self):
        """The spec JSON for 20 tools is smaller with short descriptions than with full descriptions."""
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, True))
        edit = EditStore()
        tools = [*builtins(), *workspace_builtins(folder, edit)]
        subset = tools[:20]

        # Build specs with short descriptions (current behavior).
        short_json = json.dumps([t.spec() for t in subset])
        # Build specs with full descriptions (what it would be without short_description).
        full_specs = []
        for t in subset:
            s = t.spec()
            # Replace the short description back with the full one to simulate the old behavior.
            s["function"]["description"] = t.description
            full_specs.append(s)
        full_json = json.dumps(full_specs)

        # Short should be at least 20% smaller.
        reduction = 1 - len(short_json) / len(full_json)
        self.assertGreater(reduction, 0.20,
                           f"reduction {reduction:.1%} ({full_json[:80]}→{short_json[:80]}) must be >20%")


if __name__ == "__main__":
    unittest.main()
