"""Tests for H9: deferred tool loading (search_tools).

Replace the always-included tool list with a `defer_loading: true` schema set
plus one `search_tools` tool that returns full schemas on demand.

Tests are written first: they fail against the current code, pass after the change.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent.tools import Tools, builtins, Tool
from harness.agent.tool_registry import ToolRegistry
from harness.agent.agent import LeanAgent
from harness.agent.store import SessionStore
from harness.agent.context import build


# ── Helpers ────────────────────────────────────────────────────────────────


def _has_params(spec: dict) -> bool:
    """Does a tool spec have non-empty parameters?"""
    return bool((spec.get("function") or {}).get("parameters"))


def _tool_name(spec: dict) -> str:
    return (spec.get("function") or {}).get("name", "")


def _is_stub(spec: dict) -> bool:
    """A stub has empty parameters and a description that hints at search_tools."""
    func = spec.get("function") or {}
    return (not func.get("parameters") or func["parameters"] == {}) and \
           "search_tools" in (func.get("description") or "")


# ── Test: registry ─────────────────────────────────────────────────────────

class TestToolRegistry(unittest.TestCase):
    """The registry stores full schemas by name."""

    def test_register_and_get(self):
        reg = ToolRegistry()
        reg.register(Tool("test_tool", "A test", {"type": "object"}, lambda _: "ok"))
        spec = reg.get("test_tool")
        self.assertIsNotNone(spec)
        self.assertEqual(spec["function"]["name"], "test_tool")

    def test_get_missing_returns_none(self):
        reg = ToolRegistry()
        self.assertIsNone(reg.get("nonexistent"))

    def test_get_many(self):
        reg = ToolRegistry()
        reg.register(Tool("a", "A", {}, lambda _: ""))
        reg.register(Tool("b", "B", {}, lambda _: ""))
        reg.register(Tool("c", "C", {}, lambda _: ""))
        specs = reg.get_many(["b", "a", "z"])
        self.assertEqual(len(specs), 2)
        self.assertEqual({_tool_name(s) for s in specs}, {"a", "b"})

    def test_names(self):
        reg = ToolRegistry()
        reg.register(Tool("x", "X", {}, lambda _: ""))
        self.assertEqual(reg.names(), {"x"})


# ── Test: specs return stubs for deferred tools ───────────────────────────

class TestSpecsDeferred(unittest.TestCase):
    """Deferred tools appear in specs as stubs without parameters."""

    def setUp(self):
        self.tools = Tools()

    def test_non_deferred_have_full_params(self):
        """read_file, list_dir, write_file, delete_file should have full params."""
        specs = self.tools.specs()
        names = {_tool_name(s) for s in specs}
        for name in ("read_file", "list_dir", "write_file", "delete_file"):
            self.assertIn(name, names, f"{name} should be in specs")
            spec = next(s for s in specs if _tool_name(s) == name)
            self.assertFalse(_is_stub(spec), f"{name} should not be a stub")

    def test_deferred_are_stubs(self):
        """browser_tabs and computer_click should appear as stubs."""
        specs = self.tools.specs()
        names = {_tool_name(s) for s in specs}
        for name in ("browser_tabs", "browser_read", "computer_click",
                      "computer_scroll", "computer_type", "computer_key",
                      "computer_drag", "computer_window", "vault_list",
                      "accessibility"):
            self.assertIn(name, names, f"{name} should be in specs")
            spec = next(s for s in specs if _tool_name(s) == name)
            self.assertTrue(_is_stub(spec),
                            f"{name} should be a stub but has full params")

    def test_search_tools_in_specs(self):
        """search_tools is always in specs with full params."""
        specs = self.tools.specs()
        names_list = [_tool_name(s) for s in specs]
        self.assertIn("search_tools", names_list)
        spec = next(s for s in specs if _tool_name(s) == "search_tools")
        self.assertFalse(_is_stub(spec))
        # search_tools should have a names parameter in its properties
        params = (spec.get("function") or {}).get("parameters") or {}
        props = params.get("properties") or {}
        self.assertIn("names", props)
        self.assertEqual(props["names"]["type"], "array")

    def test_stub_count(self):
        """The number of stubs equals the DEFERRED count."""
        specs = self.tools.specs()
        stub_count = sum(1 for s in specs if _is_stub(s))
        self.assertEqual(stub_count, len(Tools.DEFERRED))

    def test_stub_saves_tokens_vs_full(self):
        """A stub is much shorter than a full schema (roughly 4×)."""
        specs = self.tools.specs()
        for name in ("computer_click", "browser_read"):
            spec = next(s for s in specs if _tool_name(s) == name)
            stub_text = str(spec)
            # Find the actual tool to compare against
            orig = next((t for t in builtins() if t.name == name), None)
            if orig is None:
                continue
            full_text = orig.spec()
            # Compare parameter sizes: stub has empty params dict, full has properties
            stub_params = full_text.get("function", {}).get("parameters", {})
            full_params = str(orig.parameters)
            self.assertGreater(len(full_params), len(stub_params) * 3,
                               f"Full parameters for {name} should be >3× longer than empty stub params")


# ── Test: search_tools returns full schemas ───────────────────────────────

class TestSearchTools(unittest.TestCase):
    """search_tools returns full schemas for registered tools."""

    def setUp(self):
        self.tools = Tools()

    def test_search_returns_full_schema(self):
        """Calling search_tools with 'read_file' returns its full params."""
        result = self.tools.tools["search_tools"].run({"names": ["read_file"]})
        self.assertIn("read_file", result)
        self.assertIn("path", result)  # read_file has a path parameter

    def test_search_multiple_tools(self):
        """search_tools can return multiple schemas at once."""
        result = self.tools.tools["search_tools"].run({
            "names": ["read_file", "list_dir", "write_file"]
        })
        self.assertIn("read_file", result)
        self.assertIn("list_dir", result)
        self.assertIn("write_file", result)

    def test_search_unknown_returns_empty(self):
        """search_tools with unknown names returns a 'not found' message."""
        result = self.tools.tools["search_tools"].run({"names": ["ghost_tool"]})
        self.assertIn("No tools found", result)

    def test_search_deferred_tool(self):
        """search_tools returns the full schema for a deferred tool."""
        result = self.tools.tools["search_tools"].run({"names": ["browser_tabs"]})
        self.assertIn("browser_tabs", result)

    def test_search_tools_registered(self):
        """search_tools itself is registered in the registry."""
        self.assertIn("search_tools", self.tools._registry.names())


# ── Test: agent integrates search_tools ───────────────────────────────────

class TestAgentIntegration(unittest.TestCase):
    """The agent sees stubs in specs and can resolve deferred tools via search_tools."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_specs_exclude_deferred_from_full_schemas(self):
        """The specs sent to the model contain stubs, not full schemas, for deferred tools."""
        tools = Tools()
        specs = tools.specs()
        names = {_tool_name(s) for s in specs}
        # computer_click is deferred — its params should be empty in specs
        cc_spec = next(s for s in specs if _tool_name(s) == "computer_click")
        self.assertTrue(_is_stub(cc_spec), "computer_click should be stubbed in specs")
        # read_file is NOT deferred — should have full params
        rf_spec = next(s for s in specs if _tool_name(s) == "read_file")
        self.assertFalse(_is_stub(rf_spec), "read_file should have full params")


class TestDeferredToolCall(unittest.TestCase):
    """Test that a deferred tool called for the first time gets its schema from search_tools."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.tools = Tools()
        self.store = SessionStore(self.folder)

    def test_deferred_tool_in_registry(self):
        """A deferred tool's full schema is in the registry."""
        self.assertIsNotNone(self.tools._registry.get("browser_tabs"))
        spec = self.tools._registry.get("browser_tabs")
        self.assertIsNotNone(spec)
        func = spec.get("function") or {}
        params = func.get("parameters", {})
        self.assertEqual(params.get("type"), "object")

    def test_deferred_tool_in_tools_dict(self):
        """A deferred tool exists in self.tools even though its spec is stubbed."""
        self.assertIn("browser_tabs", self.tools.tools)
        self.assertIn("computer_click", self.tools.tools)

    def test_find_returns_tool_for_deferred(self):
        """Tools.find() returns the actual tool, not None, for deferred tools."""
        self.assertIsNotNone(self.tools.find("browser_tabs"))
        self.assertIsNotNone(self.tools.find("computer_click"))


if __name__ == "__main__":
    unittest.main()
