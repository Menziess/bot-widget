"""shell is a tool; run_skill starts a slash command the user named."""

import shutil
import tempfile
import unittest

from harness.agent.agent import LeanAgent
from harness.agent.tools import Tools
from harness.agent.turn import Governor, Step, Turn, named_tools, run_skill_block
from tests.test_harness_direct import Conn, ScriptModel, call

OFFERED = {"shell", "run_skill", "about_me", "read_file"}


class NamedTools(unittest.TestCase):
    def test_tool_then_name_and_name_then_tool_both_count(self):
        self.assertEqual(named_tools("Roep de tool shell aan (niet run_skill)", OFFERED), ["shell"])
        self.assertEqual(named_tools("Use your shell tool", OFFERED), ["shell"])
        self.assertEqual(named_tools("call run_skill", OFFERED), ["run_skill"])

    def test_a_negated_name_is_not_a_request(self):
        self.assertNotIn("run_skill", named_tools("niet run_skill", OFFERED | {"run_skill"}))
        self.assertIsNone(Governor().review(
            Turn(user_text="I do not want to use edit", offered=OFFERED | {"edit"}),
            Step(chunks=["Fine."])))

    def test_the_named_shell_tool_is_nudged_when_it_was_not_called(self):
        nudge = Governor().review(
            Turn(user_text="Roep de tool shell aan (niet run_skill)", offered=OFFERED),
            Step(chunks=["Ik start de demo."]))
        self.assertEqual(nudge.tool, "shell")


class RunSkillBlock(unittest.TestCase):
    def test_a_named_tool_is_never_routed_to_run_skill(self):
        why = run_skill_block("Roep de tool shell aan (niet run_skill)", "/demo", OFFERED)
        self.assertIn("shell", why)
        self.assertIn("run_skill", why)

    def test_run_skill_refuses_a_command_the_user_did_not_ask_for(self):
        why = run_skill_block("Roep de tool shell aan (niet run_skill)", "/demo", OFFERED)
        self.assertTrue(why)
        self.assertEqual(run_skill_block("run /demo please", "/demo", OFFERED), "")
        self.assertTrue(run_skill_block("hello", "/demo", OFFERED))


class UseToolRouting(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.asked = []
        agent = LeanAgent("rt", ScriptModel(), folder=self.folder, tools=Tools("", workspace=self.folder))
        conn = Conn(allow=True)

        async def ext_method(method, params):
            self.asked.append((method, params))
            return {"text": "started"}

        conn.ext_method = ext_method
        agent.on_connect(conn)
        opened = await agent.new_session(self.folder)
        self.session = opened.session_id
        await agent.tools.start()
        agent._tool_session = self.session
        for tool in agent._self_tools():
            agent.tools.add(tool)
        self.agent = agent
        self.store = agent.stores[self.session]

    async def test_named_shell_does_not_start_demo_via_run_skill(self):
        self.store.add("user", "Roep de tool shell aan (niet run_skill)")
        result = await self.agent._use_tool(
            self.session, self.store, call("run_skill", {"name": "/demo"}))
        self.assertIn("shell", result)
        self.assertEqual(self.asked, [])

    async def test_run_skill_starts_a_command_the_user_named(self):
        self.store.add("user", "run /demo")
        result = await self.agent._use_tool(
            self.session, self.store, call("run_skill", {"name": "/demo"}))
        self.assertIn("started", result)
        self.assertEqual(self.asked, [("run", {"name": "/demo"})])

    async def test_shell_description_is_not_run_skill(self):
        shell = self.agent.tools.find("shell")
        skill = self.agent.tools.find("run_skill")
        about = self.agent.tools.find("about_me")
        self.assertIn("not run_skill", shell.description)
        self.assertIn("not the shell tool", skill.description)
        self.assertIn("slash commands, not tools", about.description)
