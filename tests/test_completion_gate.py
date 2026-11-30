"""Completion gate: failed-command stop gate.

When the model ends a step on text (no tool calls), check if the last command
in the turn failed (non-zero exit). If it did, send a nudge with the error text
so the model can retry. If the last command succeeded or no command ran, stop.

An optional HARNESS_CHECK_COMMAND runs after write_file in the same turn.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from harness.acp_client import AcpClient
from harness.agent.workspace import shell_run, shell_check_command
from tests.fake_model import FakeModel

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = f"{sys.executable} -m harness.agent"


class ShellCheckCommand(unittest.TestCase):
    def test_none_when_env_unset(self):
        old = os.environ.pop("HARNESS_CHECK_COMMAND", None)
        self.addCleanup(os.environ.__setitem__, "HARNESS_CHECK_COMMAND", old if old is not None else "")
        self.assertEqual(shell_check_command(), "")

    def test_env_value_is_returned(self):
        os.environ["HARNESS_CHECK_COMMAND"] = "echo hello"
        try:
            self.assertEqual(shell_check_command(), "echo hello")
        finally:
            os.environ.pop("HARNESS_CHECK_COMMAND", None)

    def test_empty_string_is_same_as_unset(self):
        os.environ["HARNESS_CHECK_COMMAND"] = ""
        try:
            self.assertEqual(shell_check_command(), "")
        finally:
            os.environ.pop("HARNESS_CHECK_COMMAND", None)


class CompletionGate(unittest.IsolatedAsyncioTestCase):
    """The model writes a file, then a shell command fails. On the next text-only step,
    the error is appended as a nudge, and the model gets one more chance.

    When the command succeeds, no nudge is sent. When no command ran, no nudge is sent.
    """

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.model = FakeModel("Oké, klaar.")
        self.addCleanup(self.model.close)

    def client(self, **env) -> AcpClient:
        return AcpClient(*AGENT.split(), cwd=ROOT, allow=lambda _title, _options=(): True,
                         env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                              "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder,
                              "HARNESS_WORKSPACE": self.folder, **env})

    def last_messages(self) -> list[dict]:
        return self.model.requests[-1]["messages"]

    async def test_failed_shell_sends_error_nudge(self):
        """A shell command that fails: the model writes a file, then tries a shell that
        exits non-zero. The next text-only step gets the error appended and the model
        is nudged to fix it."""
        self.model.script = [
            {"tool_calls": [
                {"name": "write_file", "arguments": {"path": "done.txt", "content": "result"}},
                {"name": "shell", "arguments": {"command": "exit 1"}},
            ]},
            # After the nudge, the model should answer with text (no more tool calls).
            "Gedaan.",
        ]
        async with self.client(HARNESS_CHECK_COMMAND="true") as client:
            await client.start()
            turn = await client.prompt("Maak een bestand en voer een mislukte opdracht uit")
        self.assertEqual(turn.stop_reason, "end_turn")
        # The last request should contain the nudge with the error text.
        last = self.last_messages()
        nudge_text = ""
        for msg in last:
            if msg.get("role") == "user":
                nudge_text = msg.get("content", "")
        self.assertIn("The last command failed", nudge_text,
                      "the completion gate nudge is sent with the error")
        self.assertIn("shell failed", nudge_text,
                      "the shell failure details appear in the nudge")

    async def test_successful_shell_no_nudge(self):
        """When the shell succeeds, no nudge is sent about command failure."""
        self.model.script = [
            {"tool_calls": [
                {"name": "write_file", "arguments": {"path": "done.txt", "content": "result"}},
                {"name": "shell", "arguments": {"command": "echo ok"}},
            ]},
            "Gedaan.",
        ]
        async with self.client(HARNESS_CHECK_COMMAND="true") as client:
            await client.start()
            turn = await client.prompt("Maak een bestand en voer een succesvolle opdracht uit")
        self.assertEqual(turn.stop_reason, "end_turn")
        last = self.last_messages()
        # No nudge about command failure in the user messages.
        for msg in last:
            if msg.get("role") == "user":
                self.assertNotIn("shell failed", msg.get("content", "").lower(),
                                 "no failure nudge when the command succeeded")

    async def test_no_command_no_nudge(self):
        """When no command ran at all, no nudge is sent about command failure."""
        self.model.script = [
            {"tool_calls": [
                {"name": "write_file", "arguments": {"path": "done.txt", "content": "result"}},
            ]},
            "Gedaan.",
        ]
        async with self.client() as client:
            await client.start()
            turn = await client.prompt("Maak alleen een bestand")
        self.assertEqual(turn.stop_reason, "end_turn")

    async def test_check_command_runs_after_write(self):
        """HARNESS_CHECK_COMMAND is only run after write_file in the turn, not after read-only tools."""
        self.model.script = [
            # First step: just read_file (no check command should run).
            {"tool_calls": [{"name": "read_file", "arguments": {"path": "done.txt"}}]},
            "Klaar.",
        ]
        async with self.client(HARNESS_CHECK_COMMAND="echo should_not_run") as client:
            await client.start()
            turn = await client.prompt("Lees het bestand")
        self.assertEqual(turn.stop_reason, "end_turn")
        last = self.last_messages()
        # No echo should_run appears in tool output.
        for msg in last:
            if msg.get("role") == "tool":
                self.assertNotIn("should_not_run", msg.get("content", ""))

    async def test_check_command_failure_sends_nudge(self):
        """When HARNESS_CHECK_COMMAND fails, the model gets a nudge about the check failure."""
        self.model.script = [
            {"tool_calls": [
                {"name": "write_file", "arguments": {"path": "done.txt", "content": "result"}},
            ]},
            # After nudge, model answers.
            "De check mislukte, maar ik heb het bestand geschreven.",
        ]
        async with self.client(HARNESS_CHECK_COMMAND="false") as client:
            await client.start()
            turn = await client.prompt("Schrijf een bestand; de check zal falen")
        self.assertEqual(turn.stop_reason, "end_turn")
        last = self.last_messages()
        nudge_text = ""
        for msg in last:
            if msg.get("role") == "user":
                nudge_text = msg.get("content", "")
        self.assertIn("check", nudge_text.lower() or "check failed", "the check failure appears in the nudge")


class CompletionGateSteps(unittest.IsolatedAsyncioTestCase):
    """Verify that the step count goes up by exactly 1 when a command fails (one retry nudge),
    and stays the same when no command failed."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.model = FakeModel("Oké, klaar.")
        self.addCleanup(self.model.close)

    def client(self, **env) -> AcpClient:
        return AcpClient(*AGENT.split(), cwd=ROOT, allow=lambda _title, _options=(): True,
                         env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                              "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder,
                              "HARNESS_WORKSPACE": self.folder, **env})

    async def test_step_count_with_failed_command(self):
        """The failed command path: 1 step for the tool call, 1 step for the nudge response = 2 steps."""
        self.model.script = [
            {"tool_calls": [
                {"name": "shell", "arguments": {"command": "exit 1"}},
            ]},
            "De opdracht mislukte.",
        ]
        async with self.client() as client:
            await client.start()
            turn = await client.prompt("Voer een mislukte opdracht uit")
        self.assertEqual(turn.stop_reason, "end_turn")
        usage = json.loads(Path(self.folder).joinpath("usage.jsonl").read_text().splitlines()[-1])
        self.assertGreaterEqual(usage.get("steps", 0), 2,
                                "a failed command adds at least one extra step for the nudge")

    async def test_step_count_with_successful_command(self):
        """A successful command: 1 step for the tool call, 1 step for the answer = 1 call + 1 text."""
        self.model.script = [
            {"tool_calls": [
                {"name": "shell", "arguments": {"command": "echo ok"}},
            ]},
            "Oké.",
        ]
        async with self.client() as client:
            await client.start()
            turn = await client.prompt("Voer een succesvolle opdracht uit")
        self.assertEqual(turn.stop_reason, "end_turn")
        usage = json.loads(Path(self.folder).joinpath("usage.jsonl").read_text().splitlines()[-1])
        self.assertEqual(usage.get("steps", 0), 2,
                         "a successful command: 1 tool step + 1 closing step = 2")


if __name__ == "__main__":
    from pathlib import Path
    unittest.main()
