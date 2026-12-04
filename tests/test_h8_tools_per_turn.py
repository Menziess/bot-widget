"""H8 item 11: Per-turn tool relevance filter.

Tools that the current turn cannot need are hidden for that request and come back the next turn.
"""

import os
import sys
import tempfile
import unittest

from harness.acp_client import AcpClient
from tests.fake_model import FakeModel

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = f"{sys.executable} -m harness.agent"


class ToolRelevanceFilter(unittest.IsolatedAsyncioTestCase):
    """A file-read task hides browser/computer/accessibility tools for that turn only."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(self._cleanup_folder)
        self.model = FakeModel("Klaar.")
        self.addCleanup(self.model.close)

    def _cleanup_folder(self):
        import shutil
        shutil.rmtree(self.folder, True)

    def client(self, **env) -> AcpClient:
        return AcpClient(*AGENT.split(), cwd=ROOT, allow=lambda *_args, **_kwargs: True,
                         env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                              "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder,
                              "HARNESS_WORKSPACE": self.folder, **env})

    def last_tool_names(self) -> set[str]:
        """Extract tool names from the last model request."""
        tools = self.model.requests[-1].get("tools", [])
        return {tool["function"]["name"] for tool in tools}

    async def test_file_read_hides_browser_computer_accessibility(self):
        """A file-read task hides browser, computer, and accessibility tools for that turn."""
        # Create a file to read
        note = os.path.join(self.folder, "test.txt")
        with open(note, "w") as fh:
            fh.write("test content")
        
        # Script a file read task
        self.model.script = [{"tool_calls": [{"name": "read_file", "arguments": {"path": note}}]}, "Done."]
        
        async with self.client() as client:
            await client.start()
            await client.prompt("Read the file test.txt")
        
        tool_names = self.last_tool_names()
        
        # Browser tools should be hidden
        self.assertFalse(
            any("browser_" in name for name in tool_names),
            f"browser tools should be hidden for file-read task, but found: {[n for n in tool_names if 'browser' in n]}"
        )
        
        # Computer control tools should be hidden
        self.assertFalse(
            any("computer_" in name for name in tool_names),
            f"computer control tools should be hidden for file-read task, but found: {[n for n in tool_names if 'computer' in n]}"
        )
        
        # Accessibility tool should be hidden
        self.assertNotIn(
            "accessibility", tool_names,
            "accessibility tool should be hidden for file-read task"
        )
        
        # File tools should still be available
        self.assertTrue(
            "read_file" in tool_names or "search" in tool_names,
            "file reading tools should be available for file-read task"
        )

    async def test_next_turn_restores_all_tools(self):
        """After a filtered turn, the next turn has the full tool list."""
        note = os.path.join(self.folder, "test.txt")
        with open(note, "w") as fh:
            fh.write("test content")
        
        # First turn: file read (should hide browser/computer/accessibility)
        self.model.script = [{"tool_calls": [{"name": "read_file", "arguments": {"path": note}}]}, "First done."]
        
        async with self.client() as client:
            await client.start()
            await client.prompt("Read the file")
        
        first_turn_tools = self.last_tool_names()
        self.assertFalse(any("browser_" in name for name in first_turn_tools))
        
        # Second turn: general question (should have full tool list)
        self.model.script = ["Second done."]
        
        async with self.client() as client:
            await client.start()
            await client.prompt("What can you do?")
        
        second_turn_tools = self.last_tool_names()
        
        # Browser tools should be available again
        self.assertTrue(
            any("browser_" in name for name in second_turn_tools),
            "browser tools should be available in next turn"
        )
        
        # Computer control tools should be available again
        self.assertTrue(
            any("computer_" in name for name in second_turn_tools),
            "computer control tools should be available in next turn"
        )

    async def test_browser_task_keeps_browser_tools(self):
        """A browser-related task should not hide browser tools."""
        self.model.script = ["Browser task done."]
        
        async with self.client() as client:
            await client.start()
            await client.prompt("What tabs are open in Chrome?")
        
        tool_names = self.last_tool_names()
        
        # Browser tools should still be available
        self.assertTrue(
            any("browser_" in name for name in tool_names),
            "browser tools should be available for browser task"
        )


if __name__ == "__main__":
    unittest.main()
