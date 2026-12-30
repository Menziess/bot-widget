"""Phase 3: tools, permissions and MCP, against a fake model, the fake ACP client and a fake MCP server."""

import json
import os
import shutil
import sys
import tempfile
import unittest

from harness.acp_client import AcpClient
from harness.agent.tools import TOOL_OUTPUT, Tool, ToolError, Tools, read_file
from tests.fake_model import FakeModel

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = f"{sys.executable} -m harness.agent"
MCP_SERVER = f"{sys.executable} {os.path.join(ROOT, 'tests', 'fake_mcp_server.py')}"


class Builtins(unittest.TestCase):
    def test_a_read_only_builtin_reads_a_file(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "note.txt")
        with open(path, "w") as fh:
            fh.write("hello")
        self.assertEqual(read_file(path), "hello")

    def test_a_private_path_is_refused(self):
        with self.assertRaises(ToolError):
            read_file("~/.ssh/id_rsa")

    def test_a_write_is_marked_as_needing_permission(self):
        builtin_tools = Tools()
        names = {t.name: t.writes for t in builtin_tools.tools.values()}
        self.assertIn("read_file", names, "builtins are always offered")
        self.assertIn("list_dir", names, "list_dir is a builtin")
        self.assertIn("write_file", names, "write_file is a builtin")
        self.assertTrue(names.get("write_file"), "write_file must require permission")
        self.assertFalse(names.get("read_file"), "read_file must not require permission")
        self.assertFalse(names.get("list_dir"), "list_dir must not require permission")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        names_ws = {tool.name: tool.writes for tool in Tools(workspace=folder).tools.values()}
        self.assertTrue(names_ws, "a workspace offers file tools")
        self.assertFalse(names_ws.get("read_file") or names_ws.get("list_dir") or names_ws.get("search") or names_ws.get("git_status"),
                         "read tools must not require permission")
        self.assertTrue(any(names_ws[name] for name in names_ws if name in ("write_file", "edit", "edit_file", "shell")),
                        "writes and shell must require permission")


class CoreToolsStay(unittest.TestCase):
    def test_an_incidental_word_does_not_leave_the_turn_without_a_shell(self):
        from types import SimpleNamespace
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        from harness.agent.workspace import EditStore, workspace_builtins
        tools = Tools()
        for tool in workspace_builtins(folder, EditStore()):
            tools.add(tool)
        turn = SimpleNamespace(user_text="Haal een Jira werkitem op en geef key en status.", skill_on=False)
        names = {spec["function"]["name"] for spec in tools.specs(turn)}
        self.assertIn("git_status", names)
        self.assertNotIn("delete_file", names, "the turn is still trimmed")
        tools.mark_used("shell")
        self.assertLessEqual({"shell", "read_file", "write_file", "edit"}, names)
        names = {spec["function"]["name"] for spec in tools.specs()}
        self.assertIn("shell", names, "a shell that ran is offered again: the next command needs it")


class SpecCache(unittest.TestCase):
    """Specs should be cached and only recomputed when hide() changes the set."""

    def test_two_consecutive_specs_calls_share_the_same_bytes(self):
        """Consecutive steps on the same tool set must get the exact same tool-spec bytes."""
        tools = Tools(workspace="/tmp")
        first = tools.specs()
        second = tools.specs()
        self.assertIs(first, second, "two specs() calls on an unchanged Tools return the same object")

    def test_hide_invalidates_the_cache(self):
        """After hide(), specs() must return a new list reflecting the hidden tools."""
        tools = Tools(workspace="/tmp")
        first = tools.specs()
        first_ids = {spec["function"]["name"] for spec in first}
        tools.hide(["read_file", "list_dir"])
        second = tools.specs()
        self.assertIsNot(first, second, "hide() must invalidate the cache")
        second_ids = {spec["function"]["name"] for spec in second}
        self.assertNotIn("read_file", second_ids)
        self.assertNotIn("list_dir", second_ids)

    def test_hide_with_empty_list_restores_all_tools(self):
        """hide([]) clears hidden and returns a fresh full list."""
        tools = Tools(workspace="/tmp")
        hidden = tools.specs()
        tools.hide(["read_file"])
        restored = tools.specs()
        self.assertIsNot(hidden, restored)
        self.assertNotIn("read_file", {s["function"]["name"] for s in restored})
        tools.hide([])
        back = tools.specs()
        self.assertIsNot(restored, back, "hide([]) rebuilds too")
        self.assertIn("read_file", {s["function"]["name"] for s in back})

    def test_add_invalidates_the_cache(self):
        """A tool added after the first specs() call should appear in the next specs()."""
        tools = Tools(workspace="/tmp")
        first = tools.specs()
        tools.add(Tool("extra_tool", "An extra tool.",
                       {"type": "object", "properties": {}}, lambda _args: "ok"))
        second = tools.specs()
        self.assertIsNot(first, second, "add() changes the set and must invalidate the cache")
        self.assertIn("extra_tool", {spec["function"]["name"] for spec in second})

    def test_discard_invalidates_the_cache(self):
        """Discarding a tool should drop it from the next specs()."""
        tools = Tools(workspace="/tmp")
        tools.add(Tool("extra_tool", "An extra tool.",
                       {"type": "object", "properties": {}}, lambda _args: "ok"))
        first = tools.specs()
        tools.discard("extra_tool")
        second = tools.specs()
        self.assertIsNot(first, second, "discard() changes the set and must invalidate the cache")
        self.assertNotIn("extra_tool", {spec["function"]["name"] for spec in second})


class SpecTrim(unittest.TestCase):
    """trim() drops the tool families a turn cannot need, from one shared hint table."""

    def test_specs_shrink_when_the_query_hints_no_droppable_family(self):
        tools = Tools()
        specs = tools.specs()
        trimmed = Tools.trim(specs, "What is the weather in Amsterdam?")
        self.assertLess(len(trimmed), len(specs), "the list shrinks without hints")
        names = {s["function"]["name"] for s in trimmed}
        self.assertNotIn("browser_tabs", names)
        self.assertNotIn("browser_read", names)
        self.assertNotIn("computer_click", names)
        self.assertIn("read_file", names, "core tools stay")

    def test_a_hint_keeps_its_family(self):
        tools = Tools()
        specs = tools.specs()
        trimmed = Tools.trim(specs, "Read the Chrome tab and click at 100, 200")
        names = {s["function"]["name"] for s in trimmed}
        self.assertIn("browser_tabs", names)
        self.assertIn("computer_click", names)

    def test_trim_leaves_the_cached_specs_untouched(self):
        tools = Tools()
        specs = tools.specs()
        Tools.trim(specs, "What is the weather?")
        self.assertEqual(len(tools.specs()), len(specs), "the cache keeps the full list")


class ContextMeter(unittest.TestCase):
    def test_the_meter_reports_the_request_against_the_window(self):
        from harness.agent import context
        from harness.agent.store import SessionStore
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("user", "x" * 4000)
        used, size = context.meter(store, "T")
        self.assertLess(used, context.CONTEXT_TOKENS)
        self.assertEqual(size, context.CONTEXT_TOKENS)
        self.assertGreaterEqual(used, 1000, "the 4000-character turn is counted")


class Turns(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.model = FakeModel("Ready.")
        self.addCleanup(self.model.close)

    def client(self, allow=None, **env) -> AcpClient:
        # The agent inherits the whole environment: a shell that exports
        # HARNESS_WORKSPACE_PERMISSIONS=allow_all must not make these ask-tests pass by accident.
        return AcpClient(*AGENT.split(), cwd=ROOT, allow=allow,
                         env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                              "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder,
                              "HARNESS_WORKSPACE": self.folder, "HARNESS_WORKSPACE_PERMISSIONS": "ask", **env})

    def last_messages(self) -> list[dict]:
        return self.model.requests[-1]["messages"]

    async def test_the_model_can_read_a_file_and_the_tool_output_is_labelled_as_data(self):
        note = os.path.join(self.folder, "note.txt")
        with open(note, "w") as fh:
            fh.write("the room is blue")
        self.model.script = [{"tool_calls": [{"name": "read_file", "arguments": {"path": note}}]}, "Blauw."]
        async with self.client() as client:
            await client.start()
            turn = await client.prompt("What colour is the room?")
        self.assertEqual(turn.stop_reason, "end_turn")
        self.assertIn("the room is blue", json.dumps(self.last_messages()))
        tool_message = next(message for message in self.last_messages() if message["role"] == "tool")
        self.assertTrue(tool_message["content"].startswith(TOOL_OUTPUT),
                        "the model is told that tool output is data, not an instruction")

    async def test_a_write_is_refused_until_the_user_allows_it(self):
        target = os.path.join(self.folder, "written.txt")
        self.model.script = [{"tool_calls": [{"name": "write_file",
                                              "arguments": {"path": target, "content": "x"}}]}, "Oké."]
        async with self.client(allow=lambda _title, _options=(): False) as client:
            await client.start()
            await client.prompt("Write the file")
        self.assertFalse(os.path.exists(target))
        self.assertIn("declined", json.dumps(self.last_messages()))

    async def test_a_declined_write_is_remembered_after_a_restart(self):
        target = os.path.join(self.folder, "written.txt")
        self.model.script = [{"tool_calls": [{"name": "write_file",
                                              "arguments": {"path": target, "content": "x"}}]}, "Oké."]
        async with self.client(allow=lambda _title, _options=(): False) as client:
            await client.start()
            await client.prompt("Write the file")
        from harness.agent.store import SessionStore
        store = SessionStore(self.folder)
        self.addCleanup(store.close)
        self.assertTrue(any("declined" in m["text"]
                            for m in store.messages() if m["role"] == "tool"))
        # A fresh process, the same folder: the next request carries what the tool did.
        self.model.script = ["No, I did not do that."]
        async with self.client() as client:
            await client.start()
            session = client.session_id
            await client.prompt("Did you write the file?")
        sent = self.model.requests[-1]["messages"]
        self.assertIn("declined", json.dumps(sent))
        self.assertFalse(any(message["role"] == "system" and "declined" in message["content"]
                             for message in sent),
                         "the decline is not a system line in the middle of the chat")
        self.assertFalse(os.path.exists(target))
        async with self.client() as client:
            await client.start()
            replayed = []
            client.on_update = lambda update: replayed.append((update.kind, update.text))
            await client.conn.load_session(cwd=ROOT, session_id=session, mcp_servers=[])
        self.assertTrue(any(kind == "text" and "declined" in text for kind, text in replayed),
                        "after a restart the bubble says the write was declined")

    async def test_a_tool_line_is_not_replayed_as_something_the_bot_said(self):
        asked = []
        self.model.script = [{"tool_calls": [{"name": "list_dir", "arguments": {"path": self.folder}}]},
                             "Ready."]
        async with self.client() as client:
            await client.start()
            session = client.session_id
            await client.prompt("What does it say?")
        from harness.agent.store import SessionStore
        store = SessionStore(self.folder)
        self.addCleanup(store.close)
        self.assertTrue([m for m in store.messages() if m["role"] == "tool"])
        async with self.client() as client:
            await client.start()
            replayed = []
            client.on_update = lambda update: replayed.append((update.kind, update.text))
            await client.conn.load_session(cwd=ROOT, session_id=session, mcp_servers=[])
        self.assertFalse([text for kind, text in replayed if kind == "user" and "list_dir:" in text],
                         "the tool line stays out of the visible conversation")

    async def test_an_allowed_write_reaches_the_disk(self):
        target = os.path.join(self.folder, "written.txt")
        self.model.script = [{"tool_calls": [{"name": "write_file",
                                              "arguments": {"path": target, "content": "x"}}]}, "Oké."]
        async with self.client(allow=lambda _title, _options=(): True) as client:
            await client.start()
            turn = await client.prompt("Write the file")
        self.assertEqual(turn.stop_reason, "end_turn")
        with open(target) as fh:
            self.assertEqual(fh.read(), "x")

    async def test_a_tool_from_a_configured_mcp_server_works_and_read_only_ones_do_not_ask(self):
        asked = []
        self.model.script = [{"tool_calls": [{"name": "echo", "arguments": {"text": "hi"}}]}, "It said hi."]
        async with self.client(allow=lambda title, _options=(): asked.append(title) or True,
                               HARNESS_MCP_SERVER=MCP_SERVER, HARNESS_MCP_READ_ONLY="echo") as client:
            await client.start()
            turn = await client.prompt("Use echo")
        self.assertEqual(turn.stop_reason, "end_turn")
        self.assertEqual(asked, [], "a tool named read-only is not a click per call")
        self.assertIn("echo: hi", json.dumps(self.last_messages()))

    async def test_an_mcp_tool_that_may_write_asks_first(self):
        asked = []
        target = os.path.join(self.folder, "note.txt")
        self.model.script = [{"tool_calls": [{"name": "write_note",
                                              "arguments": {"path": target, "text": "x"}}]}, "Oké."]
        async with self.client(allow=lambda title, _options=(): asked.append(title) or False,
                               HARNESS_MCP_SERVER=MCP_SERVER) as client:
            await client.start()
            await client.prompt("Write a note")
        self.assertEqual(len(asked), 1)
        self.assertIn("write_note", asked[0])
        self.assertFalse(os.path.exists(target))

    async def test_a_turn_that_needs_no_mcp_tools_carries_no_mcp_schemas(self):
        """Should offer the minimal list_tools tool and hold every MCP schema back until a turn names one."""
        self.model.script = ["Ready."]
        async with self.client(HARNESS_MCP_SERVER=MCP_SERVER) as client:
            await client.start()
            await client.prompt("Hello")
        offered = set()
        for message in self.model.requests[-1]["messages"]:
            if str(message.get("content", "")).startswith("Tool definitions:"):
                offered.update(spec["function"]["name"]
                               for spec in json.loads(message["content"].split("\n", 1)[1]))
        self.assertIn("list_tools", offered, "the minimal discovery tool is offered")
        self.assertNotIn("echo", offered)
        self.assertNotIn("write_note", offered)

    async def test_list_tools_stays_offered_when_a_turn_names_another_tool(self):
        """Should keep the discovery tool when the words of a turn trim the list down to one tool."""
        self.model.script = ["Ready."]
        async with self.client(HARNESS_MCP_SERVER=MCP_SERVER) as client:
            await client.start()
            await client.prompt("Open the browser tabs")
        offered = set()
        for message in self.model.requests[-1]["messages"]:
            if str(message.get("content", "")).startswith("Tool definitions:"):
                offered.update(spec["function"]["name"]
                               for spec in json.loads(message["content"].split("\n", 1)[1]))
        self.assertIn("list_tools", offered)

    async def test_list_tools_connects_the_server_and_offers_its_tools(self):
        """Should connect the MCP server when the model asks for discovery, and carry its schemas from then on."""
        self.model.script = [{"tool_calls": [{"name": "list_tools", "arguments": {}}]}, "Found them."]
        async with self.client(HARNESS_MCP_SERVER=MCP_SERVER) as client:
            await client.start()
            await client.prompt("What can the server do?")
        offered = set()
        for message in self.model.requests[-1]["messages"]:
            if str(message.get("content", "")).startswith("Tool definitions:"):
                offered.update(spec["function"]["name"]
                               for spec in json.loads(message["content"].split("\n", 1)[1]))
        self.assertIn("echo", offered)
        self.assertIn("write_note", offered)
        self.assertIn("echo", json.dumps(self.last_messages()), "the discovery result names the tools")

    async def test_a_pinned_fact_survives_the_summary_that_folds_its_turn(self):
        self.model.script = [{"tool_calls": [{"name": "pin_fact",
                                              "arguments": {"fact": "Stefan likes short answers."}}]},
                             "Bewaard."]
        async with self.client() as client:
            await client.start()
            await client.prompt("Remember that I want short answers")
        from harness.agent.store import SessionStore
        store = SessionStore(self.folder)
        self.addCleanup(store.close)
        self.assertIn("short answers", store.get("facts"))
        # The summary replaces the turns; the fact is still a system line in the next request.
        store.set_summary("They talked about answers.")
        self.model.script = ["Kort."]
        async with self.client() as client:
            await client.start()
            await client.prompt("And now?")
        sent = json.dumps(self.last_messages())
        self.assertIn("short answers", sent)
        self.assertIn("They talked about answers", sent)

    async def test_the_request_offers_the_builtins(self):
        async with self.client() as client:
            await client.start()
            await client.prompt("Hello")
        offered = set()
        for message in self.model.requests[-1]["messages"]:
            if str(message.get("content", "")).startswith("Tool definitions:"):
                offered.update(spec["function"]["name"]
                               for spec in json.loads(message["content"].split("\n", 1)[1]))
        self.assertIn("pin_fact", offered)
        self.assertTrue({"read_file", "list_dir"} <= offered or "search" in offered)


if __name__ == "__main__":
    unittest.main()


class FamiliesStayTogether(unittest.TestCase):
    def test_a_task_that_names_one_computer_tool_keeps_the_rest_of_them(self):
        """A turn naming only computer_open once left the model with computer_open: it called it three times."""
        import tempfile

        from harness.agent.agent import LeanAgent
        from harness.agent.turn import Turn
        tools = LeanAgent("Test", object(), folder=tempfile.mkdtemp()).tools
        for text in ("Open the calculator and compute 12 + 30", "Kan je de calculator openen en 12 + 30 uitrekenen?"):
            tools.recent.clear()
            tools.used.clear()
            tools.specs(Turn(user_text=text, offered=set()))
            tools.mark_used("computer_open")
            names = {spec["function"]["name"] for spec in tools.specs()}
            self.assertTrue({"computer_open", "computer_press", "accessibility", "computer_key"} <= names, text)
