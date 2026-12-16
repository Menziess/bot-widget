"""Approval rules: what an accepted call leaves behind per permission mode, and Copilot-style keys in widget.json."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness.agent import tools as agent_tools
from harness.agent.agent import LeanAgent
from harness.agent.tools import Tools
from harness.agent.workspace import (
    ApproveRules,
    EditStore,
    check_approvals,
    check_rules,
    load_approvals,
    migrate_approved,
    rule_matches,
    save_approvals,
    shell_texts,
    workspace_builtins,
)
from tests.test_h7_diffs import ScriptModel, _Conn


class FolderKeys(unittest.TestCase):
    RULE = "shell python3 @ /w/scripts/"

    def covers(self, command, workspace="/home"):
        return all(rule_matches(self.RULE, text) for text in shell_texts(command, workspace) if not text.startswith("shell cd"))

    def test_a_script_in_the_folder_or_below_is_covered(self):
        self.assertTrue(self.covers("python3 /w/scripts/a.py"))
        self.assertTrue(self.covers("python3 /w/scripts/sub/dir/a.py --x 1"))
        self.assertFalse(self.covers("python3 /w/scriptsX/a.py"))
        self.assertFalse(self.covers("python3 /tmp/a.py /w/scripts/b"))

    def test_a_part_after_cd_runs_in_that_folder(self):
        self.assertTrue(self.covers("cd /w/scripts/sub && python3 -m unittest t"))
        self.assertTrue(self.covers("cd /w/scripts && python3 sub/a.py"))
        self.assertFalse(self.covers("cd /w/scripts/../other && python3 a.py"))
        self.assertFalse(self.covers("python3 -m unittest t"))
        self.assertTrue(self.covers("python3 -m unittest t", workspace="/w/scripts"))

    def test_c_code_is_covered_only_when_every_path_it_names_is_in_the_folder(self):
        self.assertTrue(self.covers("python3 -c \"open('/w/scripts/a.py')\""))
        self.assertFalse(self.covers("python3 -c \"open('/etc/x'); open('/w/scripts/a.py')\""))
        self.assertFalse(self.covers("python3 -c \"import os; os.system('x')\""))

    def test_windows_paths_compare_the_same_way(self):
        rule = "shell python3 @ C:/w/scripts/"
        covers = lambda command, workspace="C:\\home": all(  # noqa: E731
            rule_matches(rule, text) for text in shell_texts(command, workspace))
        self.assertTrue(covers("python3 C:/w/scripts/a.py"))
        self.assertTrue(covers("python3 -m unittest t", workspace="C:\\w\\scripts\\sub"))
        self.assertFalse(covers("python3 C:/other/a.py"))

    def test_the_program_is_still_matched_by_word(self):
        self.assertFalse(rule_matches(self.RULE, "shell python3.12 /w/scripts/a.py\x00/home"))
        self.assertFalse(rule_matches(self.RULE, "shell node /w/scripts/a.js"))

    def test_the_folder_is_not_part_of_what_a_regex_or_plain_key_sees(self):
        text = shell_texts("git status", "/w")[0]
        self.assertTrue(rule_matches("shell git status", text))
        self.assertTrue(rule_matches("/^shell git status$/", text))


class Keys(unittest.TestCase):
    def test_a_plain_key_matches_the_start_up_to_a_word_end(self):
        self.assertTrue(rule_matches("shell git status", "shell git status -s"))
        self.assertTrue(rule_matches("mkdir", "mkdir"))
        self.assertFalse(rule_matches("mkdir", "mkdirx"))
        self.assertTrue(rule_matches("write_file /a/b/", "write_file /a/b/sub/c.py"))
        self.assertFalse(rule_matches("write_file /a/b/", "write_file /a/bc/c.py"))
        self.assertTrue(rule_matches("delete_file C:/proj/", "delete_file C:\\proj\\a.txt"))
        self.assertFalse(rule_matches("delete_file /", "delete_file C:/proj/a.txt"))

    def test_a_key_in_slashes_is_a_regex_and_i_ignores_case(self):
        self.assertTrue(rule_matches("/^shell git (status|diff)\\b/", "shell git diff HEAD"))
        self.assertFalse(rule_matches("/^shell git (status|diff)\\b/", "shell git push"))
        self.assertTrue(rule_matches("/DANGEROUS/i", "shell run dangerous thing"))
        self.assertFalse(rule_matches("/DANGEROUS/", "shell run dangerous thing"))

    def test_bad_rules_are_named(self):
        self.assertEqual(check_rules({"/^ok/": True, "x": False}), "")
        self.assertIn("true or false", check_rules({"x": "yes"}))
        self.assertIn("regular expression", check_rules({"/(/": True}))
        self.assertIn("object", check_rules(["x"]))


class Decide(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "approvals.json")

    def test_false_wins_and_every_part_must_be_covered(self):
        rules = ApproveRules(self.path, {"shell git": True, "shell git push": False, "/rm/": False})
        decide = lambda *texts: rules.decide(list(texts), session=True)
        self.assertIs(decide("shell git status"), True)
        self.assertIs(decide("shell git push origin"), False)
        self.assertIs(decide("shell git status", "shell rm -rf x"), False)
        self.assertIsNone(decide("shell git status", "shell npm test"))
        self.assertIsNone(decide())

    def test_a_remembered_prefix_lives_for_the_session_or_in_the_file(self):
        rules = ApproveRules(self.path, bot="a")
        rules.remember("shell npm test", persist=False)
        self.assertIs(rules.decide(["shell npm test"], session=True), True)
        self.assertIsNone(rules.decide(["shell npm test"], session=False))
        self.assertIsNone(ApproveRules(self.path, bot="a").decide(["shell npm test"], session=True))
        rules.remember("shell make", persist=True)
        self.assertIs(ApproveRules(self.path, bot="a").decide(["shell make all"], session=False), True)
        self.assertIsNone(ApproveRules(self.path, bot="b").decide(["shell make all"], session=False))

    def test_star_counts_for_every_bot_and_a_false_anywhere_wins(self):
        with open(self.path, "w") as fh:
            json.dump({"*": {"shell git": True, "shell git push": False}, "a": {"shell ls": True, "shell git log": False}}, fh)
        a, b = ApproveRules(self.path, bot="a"), ApproveRules(self.path, bot="b")
        self.assertIs(b.decide(["shell git status"], session=False), True)
        self.assertIs(a.decide(["shell git push"], session=False), False)
        self.assertIs(a.decide(["shell git log"], session=False), False)
        self.assertIs(b.decide(["shell git log"], session=False), True)
        self.assertIs(a.decide(["shell ls"], session=False), True)
        self.assertIsNone(b.decide(["shell ls"], session=False))

    def test_the_old_approved_json_of_each_bot_moves_into_the_file(self):
        os.makedirs(os.path.join(self.dir, "agent", "a"))
        old = os.path.join(self.dir, "agent", "a", "approved.json")
        with open(old, "w") as fh:
            json.dump(["shell make"], fh)
        migrate_approved(self.path)
        self.assertEqual(load_approvals(self.path), {"a": {"shell make": True}})
        self.assertFalse(os.path.exists(old))
        migrate_approved(self.path)
        self.assertEqual(load_approvals(self.path), {"a": {"shell make": True}})

    def test_bad_approvals_are_named_and_a_save_keeps_a_backup(self):
        self.assertEqual(check_approvals({"*": {"x": True}, "a": {}}), "")
        self.assertIn("object", check_approvals([]))
        self.assertIn("a:", check_approvals({"a": {"x": "yes"}}))
        self.assertEqual(save_approvals(self.path, {"a": {"x": True}}), "")
        self.assertEqual(save_approvals(self.path, {"a": {"y": True}}), "")
        self.assertEqual(json.loads(Path(self.path + ".bak").read_text()), {"a": {"x": True}})


class ThroughAgent(unittest.IsolatedAsyncioTestCase):
    async def _agent(self, conn, folder=None, mode="ask", approve=None):
        self.folder = folder or tempfile.mkdtemp()
        self.ws = getattr(self, "ws", None) or os.path.realpath(tempfile.mkdtemp())
        self.trash = getattr(self, "trash", None) or tempfile.mkdtemp()
        for path in (self.folder, self.ws, self.trash):
            self.addCleanup(shutil.rmtree, path, True)
        patched = mock.patch.dict(os.environ, {"HARNESS_WORKSPACE_PERMISSIONS": mode,
                                               "HARNESS_APPROVE": json.dumps(approve or {})})
        patched.start()
        self.addCleanup(patched.stop)
        trashed = mock.patch.object(agent_tools, "TRASH", self.trash)
        trashed.start()
        self.addCleanup(trashed.stop)
        agent = LeanAgent("ap", ScriptModel(), folder=self.folder)
        agent.on_connect(conn)
        agent.tools = Tools("", set(), workspace=self.ws, permission=mode)
        for tool in workspace_builtins(self.ws, EditStore()):
            agent.tools.add(tool)
        opened = await agent.new_session(cwd=self.ws)
        return agent, opened.session_id, agent.stores[opened.session_id]

    def delete(self, name):
        path = os.path.join(self.ws, name)
        open(path, "w").close()
        return {"id": "d", "function": {"name": "delete_file", "arguments": json.dumps({"path": path})}}

    async def asked(self, mode, approve=None):
        """How many questions two deletes in one folder asked, then one more in a restarted agent."""
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn, mode=mode, approve=approve)
        await agent._use_tool(sid, store, self.delete("a.txt"))
        await agent._use_tool(sid, store, self.delete("b.txt"))
        first = len(conn.permission_requests)
        conn2 = _Conn(auto_allow=True)
        agent2, sid2, store2 = await self._agent(conn2, folder=self.folder, mode=mode, approve=approve)
        await agent2._use_tool(sid2, store2, self.delete("c.txt"))
        return first, len(conn2.permission_requests)

    async def test_the_modes_differ_in_how_far_an_accept_reaches(self):
        self.assertEqual(await self.asked("ask"), (2, 1))
        self.assertEqual(await self.asked("allow_session"), (1, 1))
        self.assertEqual(await self.asked("allow"), (1, 0))

    async def test_allow_all_asks_nothing_and_not_even_after_a_restart(self):
        self.assertEqual(await self.asked("allow_all"), (0, 0))

    async def test_an_accept_covers_the_tool_in_that_folder_and_below(self):
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn, mode="allow_session")
        await agent._use_tool(sid, store, self.delete("a.txt"))
        os.mkdir(os.path.join(self.ws, "sub"))
        await agent._use_tool(sid, store, self.delete("sub/x.txt"))
        self.assertEqual(len(conn.permission_requests), 1)
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere, True)
        open(os.path.join(elsewhere, "y.txt"), "w").close()
        other = {"id": "d", "function": {"name": "delete_file",
                                         "arguments": json.dumps({"path": os.path.join(elsewhere, "y.txt")})}}
        await agent._use_tool(sid, store, other)
        self.assertEqual(len(conn.permission_requests), 2)

    async def test_a_key_in_the_config_approves_and_a_false_one_asks_even_after_an_accept(self):
        approve = {"/^delete_file .*\\.tmp$/": True, "delete_file /nope/": False}
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn, mode="ask", approve=approve)
        await agent._use_tool(sid, store, self.delete("x.tmp"))
        self.assertEqual(conn.permission_requests, [])
        await agent._use_tool(sid, store, self.delete("x.txt"))
        self.assertEqual(len(conn.permission_requests), 1)

        conn = _Conn(auto_allow=True)
        drive = os.path.splitdrive(self.ws)[0]
        deny = "delete_file " + (drive + "/" if drive else "/")
        agent, sid, store = await self._agent(conn, mode="allow_session", approve={deny: False})
        await agent._use_tool(sid, store, self.delete("a.txt"))
        await agent._use_tool(sid, store, self.delete("b.txt"))
        self.assertEqual(len(conn.permission_requests), 2, "a deny rule is never skipped by what was accepted")

    async def test_shell_keeps_its_command_prefix(self):
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn, mode="allow_session")
        run = lambda command: {"id": "s", "function": {"name": "shell", "arguments": json.dumps({"command": command})}}
        await agent._use_tool(sid, store, run("touch one.txt"))
        await agent._use_tool(sid, store, run("touch one.txt"))
        self.assertEqual(len(conn.permission_requests), 1)
        await agent._use_tool(sid, store, run("mkdir d"))
        self.assertEqual(len(conn.permission_requests), 2)

    def _write_rules(self, agent, data):
        os.makedirs(os.path.dirname(agent.rules.path), exist_ok=True)
        with open(agent.rules.path, "w") as fh:
            json.dump(data, fh)

    @staticmethod
    def _shell(command, call_id="s"):
        return {"id": call_id, "function": {"name": "shell", "arguments": json.dumps({"command": command})}}

    async def test_a_star_rule_covers_each_part_of_a_chain(self):
        """Should allow a chain when every part matches the global * rule, including a read-only part."""
        conn = _Conn(auto_allow=False)
        agent, sid, store = await self._agent(conn, mode="ask")
        self._write_rules(agent, {"*": {"shell acli jira": True}})
        commands = ("acli jira x && acli jira y", "acli jira x | acli jira y", "acli jira x ; acli jira y",
                    "acli jira x && ls", "acli jira x | wc -l", "acli jira x ; pwd")
        with mock.patch("harness.agent.workspace.shell_run", return_value="ok") as ran:
            for command in commands:
                await agent._use_tool(sid, store, self._shell(command))
        self.assertEqual(conn.permission_requests, [])
        self.assertEqual(ran.call_count, len(commands))

    async def test_a_chain_asks_only_for_the_part_a_star_rule_does_not_cover(self):
        """Should ask for the uncovered prefix and save it once, not again under * or the bot."""
        conn = _Conn()
        conn._responses.append(("selected", "allow_always"))
        agent, sid, store = await self._agent(conn, mode="allow")
        self._write_rules(agent, {"*": {"shell acli jira": True}})
        with mock.patch("harness.agent.workspace.shell_run", return_value="ok"):
            await agent._use_tool(sid, store, self._shell("acli jira x && touch z.txt"))
        self.assertEqual(len(conn.permission_requests), 1)
        always = [option for option in conn.permission_requests[0]["options"] if option.option_id == "allow_always"]
        self.assertEqual([option.name for option in always], ["Always allow `touch z.txt`"])
        data = json.loads(Path(agent.rules.path).read_text())
        self.assertEqual(data.get("*"), {"shell acli jira": True})
        self.assertFalse(data.get(agent.rules.bot))
        self.assertEqual(agent.shell_allow.prefixes(agent.tools.workspace), ["touch z.txt"])
        before = len(conn.permission_requests)
        with mock.patch("harness.agent.workspace.shell_run", return_value="ok"):
            await agent._use_tool(sid, store, self._shell("acli jira y && touch z.txt", "s2"))
        self.assertEqual(len(conn.permission_requests), before)

    async def test_always_saves_each_new_chain_prefix_in_one_scope(self):
        """Should keep a new prefix from Always in the shell list and out of approvals.json."""
        conn = _Conn()
        conn._responses.append(("selected", "allow_always"))
        agent, sid, store = await self._agent(conn, mode="allow")
        with mock.patch("harness.agent.workspace.shell_run", return_value="ok"):
            await agent._use_tool(sid, store, self._shell("touch a.txt && mkdir nest"))
        self.assertEqual(agent.shell_allow.prefixes(agent.tools.workspace), ["touch a.txt", "mkdir nest"])
        data = json.loads(Path(agent.rules.path).read_text()) if os.path.exists(agent.rules.path) else {}
        self.assertFalse(data.get(agent.rules.bot))
        self.assertNotIn("*", data)

    async def test_a_prefix_stored_under_star_and_the_bot_still_allows_the_chain(self):
        """Should keep working when a prefix was already saved under both * and the bot."""
        conn = _Conn()
        agent, sid, store = await self._agent(conn, mode="allow")
        bot = agent.rules.bot
        self._write_rules(agent, {"*": {"shell acli jira": True}, bot: {"shell acli jira": True}})
        with mock.patch("harness.agent.workspace.shell_run", return_value="ok"):
            await agent._use_tool(sid, store, self._shell("acli jira x && acli jira y"))
        self.assertEqual(conn.permission_requests, [])
        conn._responses.append(("selected", "allow_always"))
        with mock.patch("harness.agent.workspace.shell_run", return_value="ok"):
            await agent._use_tool(sid, store, self._shell("acli jira x && touch z.txt", "s2"))
        data = json.loads(Path(agent.rules.path).read_text())
        self.assertEqual(data["*"], {"shell acli jira": True})
        self.assertEqual(data[bot], {"shell acli jira": True})
        self.assertEqual(agent.shell_allow.prefixes(agent.tools.workspace), ["touch z.txt"])


class VaultInCommands(unittest.IsolatedAsyncioTestCase):
    SECRET = "s3cr3t-value"

    def setUp(self):
        from botwidget import vault
        vault._activate_fake()
        self.addCleanup(vault._fake.clear)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        ids = mock.patch.object(vault, "_SECRET_IDS_PATH", os.path.join(folder, "ids.json"))
        ids.start()
        self.addCleanup(ids.stop)
        vault.set_secret("my-token", self.SECRET)

    async def _agent(self, conn, mode="allow_session"):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        agent = LeanAgent("ap", ScriptModel(), folder=folder)
        agent.on_connect(conn)
        agent.tools = Tools("", set(), workspace=folder, permission=mode)
        for tool in workspace_builtins(folder, EditStore()):
            agent.tools.add(tool)
        opened = await agent.new_session(cwd=folder)
        return agent, opened.session_id, agent.stores[opened.session_id]

    @staticmethod
    def shell(command, **extra):
        return {"id": "s", "function": {"name": "shell", "arguments": json.dumps({"command": command, **extra})}}

    @unittest.skipIf(os.name == "nt", "the commands use $VAR and sh quoting")
    async def test_the_command_gets_the_value_and_the_model_gets_none_of_it(self):
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn)
        result = await agent._use_tool(sid, store, self.shell('echo "key=$VAULT_MY_TOKEN"'))
        self.assertNotIn(self.SECRET, result)
        self.assertIn("$VAULT_MY_TOKEN", result)
        self.assertNotIn(self.SECRET, json.dumps(store.messages()))
        failed = await agent._use_tool(sid, store, self.shell("echo $VAULT_MY_TOKEN >&2; exit 3"))
        self.assertNotIn(self.SECRET, failed)

    async def test_it_asks_every_time_with_no_always_allow_even_for_a_read_only_command(self):
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn)
        for _ in range(2):
            await agent._use_tool(sid, store, self.shell("echo $VAULT_MY_TOKEN"))
        self.assertEqual(len(conn.permission_requests), 2)
        for request in conn.permission_requests:
            self.assertIn("uses secret my-token", request["tool_call"].title)
            self.assertNotIn("allow_always", [option.option_id for option in request["options"]])

    @unittest.skipIf(os.name == "nt", "the commands use $VAR and sh quoting")
    async def test_allow_all_still_asks_for_a_secret_but_not_for_a_plain_command(self):
        secret = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(secret, mode="allow_all")
        await agent._use_tool(sid, store, self.shell("echo $VAULT_MY_TOKEN"))
        self.assertEqual(len(secret.permission_requests), 1, "a secret is asked for even in allow-all")
        plain = _Conn(auto_allow=True)
        agent2, sid2, store2 = await self._agent(plain, mode="allow_all")
        await agent2._use_tool(sid2, store2, self.shell("touch allowall-made-this"))
        self.assertEqual(len(plain.permission_requests), 0, "a plain command asks nothing in allow-all")

    async def test_a_decline_runs_nothing(self):
        conn = _Conn()
        conn._responses = [("selected", "decline")]
        agent, sid, store = await self._agent(conn)
        result = await agent._use_tool(sid, store, self.shell("echo $VAULT_MY_TOKEN > out.txt"))
        self.assertIn("declined", result)
        self.assertFalse(os.path.exists(os.path.join(agent.tools.workspace, "out.txt")))

    @unittest.skipIf(os.name == "nt", "the commands use $VAR and sh quoting")
    async def test_the_model_cannot_pass_an_environment_of_its_own(self):
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn)
        result = await agent._use_tool(sid, store, self.shell('echo "[$EVIL]"', _env={"EVIL": "x"}))
        self.assertEqual(result, "[]")

    def test_a_variable_is_written_the_way_the_shell_reads_it(self):
        from harness.agent.tools import variable
        self.assertEqual(variable("VAULT_X", windows=False), "$VAULT_X")
        self.assertEqual(variable("VAULT_X", windows=True), "%VAULT_X%")

    async def test_a_vault_that_cannot_load_does_not_stop_a_plain_command(self):
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn)
        with mock.patch("botwidget.vault.refs_in", side_effect=ModuleNotFoundError("keyring")):
            result = await agent._use_tool(sid, store, self.shell("echo hi"))
        self.assertEqual(result, "hi")

    async def test_a_missing_keychain_fails_the_call_instead_of_the_turn(self):
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn)
        with mock.patch("botwidget.vault.env_for", side_effect=RuntimeError("no backend")):
            result = await agent._use_tool(sid, store, self.shell("echo $VAULT_MY_TOKEN"))
        self.assertIn("keychain is not available", result)

    async def test_a_command_without_a_secret_asks_nothing_when_read_only(self):
        conn = _Conn(auto_allow=True)
        agent, sid, store = await self._agent(conn)
        await agent._use_tool(sid, store, self.shell("echo hi"))
        self.assertEqual(len(conn.permission_requests), 0)


if __name__ == "__main__":
    unittest.main()
