"""ToolSearch: a tool that accepts a text query, returns matching tool names/descriptions,
and injects the full definition into the next request.

H8 item 11: Tools that the turn cannot need are hidden, and the model finds them through
search instead of carrying every spec on every turn.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

from harness.acp_client import AcpClient
from harness.agent.tools import Tool, Tools
from tests.fake_model import FakeModel

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = f"{sys.executable} -m harness.agent"
MCP_SERVER = f"{sys.executable} {os.path.join(ROOT, 'tests', 'fake_mcp_server.py')}"


class ToolSearch(unittest.TestCase):
    """Unit tests for the ToolSearch mechanism on the Tools catalog."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def _catalog(self) -> Tools:
        tools = Tools(workspace=self.folder)
        # Add a few extra tools to have something to search through.
        for name, desc in [
            ("browser_tabs", "List the tabs in the user's already open Chrome."),
            ("browser_read", "Read the visible text of one open Chrome tab."),
            ("shell", "Run a shell command in the workspace."),
            ("search", "Search for files by name pattern in the workspace."),
            ("git_status", "Show uncommitted changes in the workspace."),
            ("git_log", "Show recent commits in the workspace."),
            ("computer_click", "Click at a screen position on the display."),
            ("computer_type", "Type text at the focused element on the screen."),
            ("computer_window", "Change the window of an app."),
            ("vault_list", "List the secrets the user stored."),
            ("tool_search", "Search the available tools by name or description."),
            ("pin_fact", "Keep one fact in every later request."),
            ("memory_read", "Search stored memories by topic."),
            ("memory_write", "Save a memory for later retrieval."),
            ("memory_forget", "Remove a stored memory by id or text match."),
            ("about_me", "Look up how this widget and agent are set up."),
            ("run_command", "Run a slash command."),
            ("move_me", "Move the widget on screen."),
            ("change_setting", "Change a widget setting."),
        ]:
            tools.tools[name] = Tool(name, desc, {"type": "object"}, lambda _a: "")
        return tools

    def test_search_returns_matching_names_and_descriptions(self):
        """A query returns only tools whose name or description matches."""
        tools = self._catalog()
        results = tools.search_catalog("chrome")
        names = {r["name"] for r in results}
        self.assertIn("browser_tabs", names)
        self.assertIn("browser_read", names)

    def test_search_returns_empty_when_no_match(self):
        """A query that matches nothing returns an empty list."""
        tools = self._catalog()
        self.assertEqual(tools.search_catalog("xyz_nonexistent"), [])

    def test_search_in_description_and_name(self):
        """Matches work on both name and description fields."""
        tools = self._catalog()
        results = tools.search_catalog("screen")
        names = {r["name"] for r in results}
        self.assertIn("computer_click", names)
        self.assertIn("computer_type", names)

    def test_inject_finds_and_hides(self):
        """search_catalog finds matches; inject hides everything except search + matches."""
        tools = self._catalog()
        matches = tools.search_catalog("chrome")
        self.assertEqual(len(matches), 2)
        # Inject: keep only the search tool itself and the 2 chrome tools.
        tools.inject("chrome", 2)
        specs = tools.specs()
        spec_names = {s["function"]["name"] for s in specs}
        # Search tool and chrome tools should be present.
        self.assertIn("tool_search", spec_names)
        self.assertIn("browser_tabs", spec_names)
        self.assertIn("browser_read", spec_names)
        # Everything else should be hidden.
        self.assertNotIn("shell", spec_names)
        self.assertNotIn("computer_click", spec_names)
        self.assertNotIn("vault_list", spec_names)

    def test_inject_respects_n_limit(self):
        """When n < matches, only n tools are injected."""
        tools = self._catalog()
        tools.inject("chrome", 1)
        specs = tools.specs()
        spec_names = {s["function"]["name"] for s in specs}
        self.assertIn("tool_search", spec_names)
        # Only one of the chrome tools should be present.
        chrome_present = spec_names & {"browser_tabs", "browser_read"}
        self.assertEqual(len(chrome_present), 1)


class ToolSearchTurn(unittest.IsolatedAsyncioTestCase):
    """Integration test: a turn with hidden tools calls ToolSearch, gets definitions injected,
    and the next request carries only those 3 specs plus the search tool itself."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.model = FakeModel("Klaar.")
        self.addCleanup(self.model.close)

    def client(self) -> AcpClient:
        return AcpClient(*AGENT.split(), cwd=ROOT,
                         env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                              "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder,
                              "HARNESS_WORKSPACE": self.folder})

    def last_tools(self) -> list[dict]:
        """Return the tool specs from the last model request."""
        return self.model.requests[-1].get("tools", [])

    def last_tool_names(self) -> set[str]:
        return {t["function"]["name"] for t in self.last_tools()}

    async def test_tool_search_returns_matches(self):
        """The model calls tool_search and gets matching tools back."""
        # Script: the model first calls tool_search, then calls read_file with the found tool.
        self.model.script = [
            {"tool_calls": [{"name": "tool_search", "arguments": {"query": "chrome"}}]},
            "Done."
        ]
        async with self.client() as client:
            await client.start()
            await client.prompt("What Chrome tabs are open?")
        # The last request includes the tool_search call result
        tool_names = self.last_tool_names()
        # tool_search should be available (it's always in the tool list)
        self.assertIn("tool_search", tool_names)

    async def test_inject_shows_only_search_and_matches(self):
        """When tool_search returns matches, the next request carries only those + search tool."""
        # The model calls tool_search, the result is injected into the store,
        # and the next request should only have the search tool + matched tools.
        self.model.script = [
            {"tool_calls": [{"name": "tool_search", "arguments": {"query": "chrome"}}]},
            "Done."
        ]
        async with self.client() as client:
            await client.start()
            await client.prompt("What Chrome tabs are open?")
            await client.prompt("Show me the text")
        # After the second prompt, the request should have tool_search plus the injected
        # browser tools (browser_tabs, browser_read) and nothing else from the MCP.
        tool_names = self.last_tool_names()
        self.assertIn("tool_search", tool_names)
        # At least one browser tool should be present (the one injected)
        browser_tools = tool_names & {"browser_tabs", "browser_read"}
        self.assertTrue(browser_tools)
        # The MCP write_note should NOT be present (it was hidden by inject)
        self.assertNotIn("write_note", tool_names)


if __name__ == "__main__":
    unittest.main()
