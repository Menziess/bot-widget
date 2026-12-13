"""After a tool failed, a closing message that does not say so is nudged once, and nothing guessed shows first."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from harness.agent.agent import LeanAgent
from tests.test_harness_direct import Block, Conn, ScriptModel


class Watch(ScriptModel):
    def __init__(self, scripts):
        super().__init__(scripts)
        self.seen = []

    def stream(self, messages, tools=None, stop=None, opened=None):
        self.seen.append(json.dumps(messages))
        return super().stream(messages, tools, stop, opened)


def call(name, **arguments):
    return ("tool_calls", [{"id": name, "function": {"name": name, "arguments": json.dumps(arguments)}}])


class FailedTool(unittest.IsolatedAsyncioTestCase):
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
        shown = "".join(update.content.text for _s, update in conn.updates
                        if getattr(update, "session_update", "") == "agent_message_chunk")
        return model, shown

    async def test_an_answer_from_memory_after_a_failed_read_is_nudged_and_never_shown(self):
        model, shown = await self.run_turn([
            [call("read_file", path="nope.txt"), ("finish", "tool_calls")],
            [("text", "The file contains: hello."), ("finish", "stop")],
            [("text", "Reading failed: the file does not exist."), ("finish", "stop")]])
        sent = json.loads(model.seen[-1])
        self.assertEqual(sent[-1]["content"], "failed_tool", "the nudge is the guard's code, not prose")
        self.assertIn("Recent obligations", sent[0]["content"], "the system prompt explains the code")
        self.assertEqual(shown, "Reading failed: the file does not exist.")

    async def test_an_answer_that_owns_up_to_the_failure_needs_no_second_round(self):
        model, shown = await self.run_turn([
            [call("read_file", path="nope.txt"), ("finish", "tool_calls")],
            [("text", "That file was not found."), ("finish", "stop")]])
        self.assertEqual(len(model.seen), 2)
        self.assertEqual(shown, "That file was not found.")

    async def test_nothing_failed_nothing_nudged(self):
        model, shown = await self.run_turn([[("text", "Hello."), ("finish", "stop")]])
        self.assertEqual(len(model.seen), 1)
        self.assertEqual(shown, "Hello.")
