"""Failure feedback as a generated description: when a tool fails, the runtime returns a short
description (error kind, tool name, exit code, what to try) instead of echoing the raw output verbatim.
The description must not quote the failed call itself."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from harness.agent.agent import LeanAgent, _failure_description
from harness.agent.tools import ToolError
from tests.test_harness_direct import Block, Conn, ScriptModel


def call(name, **arguments):
    return ("tool_calls", [{"id": name, "function": {"name": name, "arguments": json.dumps(arguments)}}])


class FailureDescription(unittest.TestCase):
    """Test the _failure_description helper directly."""

    def test_shell_failure_reports_tool_exit_code_and_hint_not_the_raw_output(self):
        error = ToolError("shell failed (127): bash: line 1: xyz: command not found")
        result = _failure_description("shell", str(error))
        self.assertIn("The tool failed", result)
        self.assertIn("shell", result)
        self.assertIn("exit code 127", result)
        self.assertIn("not on PATH", result)
        self.assertIn("Install it, or add its folder", result)
        # The raw output (which echoes the command) must not appear
        self.assertNotIn("command not found", result)
        self.assertNotIn("xyz", result)
        self.assertNotIn("check the path or name", result)

    def test_a_missing_file_keeps_the_generic_hint(self):
        """Should not treat every 'not found' as a missing program."""
        result = _failure_description("read_file", "not found")
        self.assertIn("check the path or name", result)
        self.assertNotIn("not on PATH", result)

    def test_git_failure_reports_exit_code_without_the_raw_message(self):
        error = ToolError("git failed (128): fatal: not a git repository")
        result = _failure_description("shell", str(error))
        self.assertIn("The tool failed", result)
        self.assertIn("exit code 128", result)
        self.assertNotIn("fatal: not a git repository", result)

    def test_generic_tool_error_gets_kind_and_name(self):
        error = ToolError("the file does not exist")
        result = _failure_description("read_file", str(error))
        self.assertIn("The tool failed", result)
        self.assertIn("read_file", result)
        self.assertNotIn("exit code", result)  # no exit code for non-shell tools

    def test_shell_timeout_gets_a_hint(self):
        error = ToolError("shell timed out after 30 seconds and was stopped.")
        result = _failure_description("shell", str(error))
        self.assertIn("The tool failed", result)
        self.assertIn("timed out", result)
        self.assertIn("background", result)  # what to try

    def test_description_does_not_quote_the_call_arguments(self):
        error = ToolError("shell failed (1): ls /home/stefan/secret_file.txt")
        result = _failure_description("shell", str(error))
        self.assertIn("The tool failed", result)
        self.assertNotIn("/home/stefan/secret_file.txt", result)
        self.assertNotIn("ls ", result)

    def test_refused_command_does_not_echo_the_command(self):
        error = ToolError("shell command refused: git push origin main")
        result = _failure_description("shell", str(error))
        self.assertIn("refused", result)
        self.assertNotIn("git push", result)

    def test_edit_not_found_gets_the_edit_hint(self):
        error = ToolError("old_string was not found in the file (it must match exactly, including whitespace)")
        result = _failure_description("edit", str(error))
        self.assertIn("the old_string was not found", result)
        self.assertIn("match the file exactly", result)

    def test_private_path_gets_a_hint(self):
        error = ToolError("that path is private and is not read")
        result = _failure_description("read_file", str(error))
        self.assertIn("private", result)
        self.assertIn("another path", result)


class Watch(ScriptModel):
    """ScriptModel that tracks what messages were sent to it."""

    def __init__(self, scripts):
        super().__init__(scripts)
        self.seen = []

    def stream(self, messages, tools=None, stop=None, opened=None):
        self.seen.append(json.dumps(messages))
        return super().stream(messages, tools, stop, opened)


class FailureDescriptionInAgent(unittest.IsolatedAsyncioTestCase):
    """Test that the agent returns generated descriptions on tool failure."""

    async def run_turn(self, scripts, ask="What is in nope.txt?"):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = Watch(scripts)
        conn = Conn()
        agent = LeanAgent("bot", model, folder=os.path.join(folder, "agent"))
        agent.on_connect(conn)
        with mock.patch.dict(os.environ, {"HARNESS_WORKSPACE": folder}):
            session = (await agent.new_session(cwd=folder)).session_id
            await agent.prompt(session, [Block(ask)])
        return model

    async def test_failed_read_returns_generated_description_not_raw_error(self):
        model = await self.run_turn([
            [call("read_file", path="nope.txt"), ("finish", "tool_calls")],
            [("text", "The file was not found."), ("finish", "stop")]])
        self.assertIn("The tool failed", model.seen[-1])
        self.assertIn("read_file", model.seen[-1])

    async def test_failed_shell_returns_generated_description_with_exit_code(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = Watch([
            [call("shell", command="nonexistent_command_xyz"), ("finish", "tool_calls")],
            [("text", "The command was not found."), ("finish", "stop")]])
        conn = Conn()
        agent = LeanAgent("bot", model, folder=os.path.join(folder, "agent"))
        agent.on_connect(conn)
        with mock.patch.dict(os.environ, {"HARNESS_WORKSPACE": folder}):
            session = (await agent.new_session(cwd=folder)).session_id
            await agent.prompt(session, [Block("Run nonexistent_command_xyz")])
        self.assertIn("The tool failed", model.seen[-1])
        self.assertIn("shell", model.seen[-1])
        # The raw stderr that echoes the command must not reach the model
        self.assertNotIn("nonexistent_command_xyz", model.seen[-1].split("Tool output follows")[-1])


if __name__ == "__main__":
    unittest.main()