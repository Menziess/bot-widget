"""Tests for deferred tool loading (H8 item 8 / H9: tool search).

Replace the always-included tool list with stub entries that the model can
resolve through one ``search_tools`` tool. The initial ``specs()`` list
contains stub entries (name + description, no parameters) for deferred tools.
When the model calls ``search_tools``, it gets the full schema with parameters.

Tests are written first: they fail against the current code, pass after the change.
"""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent.store import SessionStore
from harness.agent.tools import Tools

try:
    from unittest import IsolatedAsyncioTestCase
except ImportError:
    from unittest import TestCase

    class IsolatedAsyncioTestCase(TestCase):
        """Fallback for older Python: just run async tests in a loop."""
        def _callTestMethod(self, method):
            result = method()
            if asyncio.iscoroutine(result) or asyncio.isfuture(result):
                asyncio.get_event_loop().run_until_complete(result)


# ── Test: initial specs() returns stubs, not full schemas ────────────────

class TestInitialSpecsAreStubs(IsolatedAsyncioTestCase):
    """The initial specs() list contains stub entries, not full schemas."""

    async def test_specs_does_not_include_full_browser_schema(self):
        """specs() should not return a full browser_tabs schema with all parameters."""
        tools = Tools()
        specs = tools.specs()
        names = {s.get("function", {}).get("name") for s in specs}
        self.assertIn("browser_tabs", names)
        for s in specs:
            if s.get("function", {}).get("name") == "browser_tabs":
                params = s["function"].get("parameters", {})
                self.assertNotIn("properties", params)
                break

    async def test_specs_contains_search_tools(self):
        """specs() must include the search_tools tool."""
        tools = Tools()
        specs = tools.specs()
        names = {s.get("function", {}).get("name") for s in specs}
        self.assertIn("search_tools", names)


# ── Test: search_tools returns full schema on demand ─────────────────────

class TestSearchToolsReturnsFullSchema(IsolatedAsyncioTestCase):
    """search_tools returns the full schema (with parameters) for a requested tool."""

    async def test_search_tools_returns_full_browser_schema(self):
        """search_tools for 'browser_tabs' returns a schema with parameters."""
        tools = Tools()
        result = tools.search_tools({"query": "browser_tabs"})
        self.assertIn("browser_tabs", result.lower())
        self.assertIn("type", result.lower())

    async def test_search_tools_returns_full_read_file_schema(self):
        """search_tools for 'read_file' returns a schema with path parameter."""
        tools = Tools()
        result = tools.search_tools({"query": "read_file"})
        self.assertIn("read_file", result.lower())
        self.assertIn("path", result.lower())

    async def test_search_tools_no_match(self):
        """search_tools for a non-existent tool returns nothing useful."""
        tools = Tools()
        result = tools.search_tools({"query": "nonexistent_tool_xyz"})
        self.assertIn("no", result.lower())


# ── Test: a first-time tool call gets its schema from search_tools ───────

class TestFirstTimeToolCallGetsSchema(IsolatedAsyncioTestCase):
    """A tool called for the first time gets its schema from the search call, not the initial list."""

    async def test_initial_specs_lacks_full_browser_parameters(self):
        """The initial specs() list does NOT include full browser tool parameters."""
        tools = Tools()
        specs = tools.specs()
        for s in specs:
            if s.get("function", {}).get("name") == "browser_tabs":
                params = s["function"].get("parameters", {})
                self.assertNotIn("properties", params)
                break
        else:
            self.fail("browser_tabs not found in specs")


# ── Test: tool execution still works after deferred loading ──────────────

class TestDeferredToolExecutionWorks(IsolatedAsyncioTestCase):
    """Tools loaded via search_tools can still be executed normally."""

    async def test_read_file_works_after_search(self):
        """read_file can be executed even though it was deferred."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        test_file = os.path.join(folder, "test.txt")
        with open(test_file, "w") as f:
            f.write("hello deferred")

        tools = Tools()
        tools.search_tools({"query": "read_file"})
        result_text = tools.find("read_file").run({"path": test_file})
        self.assertIn("hello deferred", result_text)

    async def test_write_file_works_after_search(self):
        """write_file can be executed even though it was deferred."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)

        tools = Tools()
        tools.search_tools({"query": "write"})

        result_text = tools.find("write_file").run({
            "path": os.path.join(folder, "out.txt"),
            "content": "deferred content\n"
        })
        self.assertIn("out.txt", result_text)
        with open(os.path.join(folder, "out.txt")) as f:
            self.assertEqual(f.read(), "deferred content\n")

    async def test_browser_tabs_works_after_search(self):
        """browser_tabs is still in the tools dict after a search call."""
        tools = Tools()
        tools.search_tools({"query": "browser"})
        self.assertIsNotNone(tools.find("browser_tabs"))


if __name__ == "__main__":
    unittest.main()
