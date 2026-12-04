"""Phase 3: tools, permissions and MCP, against a fake model, the fake ACP client and a fake MCP server."""

import json
import os
import shutil
import sys
import tempfile
import unittest

from harness.acp_client import AcpClient
from harness.agent.tools import TOOL_OUTPUT, ToolError, Tools, read_file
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
        self.model = FakeModel("Klaar.")
        self.addCleanup(self.model.close)

    def client(self, allow=None, **env) -> AcpClient:
        return AcpClient(*AGENT.split(), cwd=ROOT, allow=allow,
                         env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                              "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder,
                              "HARNESS_WORKSPACE": self.folder, **env})

    def last_messages(self) -> list[dict]:
        return self.model.requests[-1]["messages"]

    async def test_the_model_can_read_a_file_and_the_tool_output_is_labelled_as_data(self):
        note = os.path.join(self.folder, "note.txt")
        with open(note, "w") as fh:
            fh.write("de kamer is blauw")
        self.model.script = [{"tool_calls": [{"name": "read_file", "arguments": {"path": note}}]}, "Blauw."]
        async with self.client() as client:
            await client.start()
            turn = await client.prompt("Welke kleur heeft de kamer?")
        self.assertEqual(turn.stop_reason, "end_turn")
        self.assertIn("de kamer is blauw", json.dumps(self.last_messages()))
        tool_message = next(message for message in self.last_messages() if message["role"] == "tool")
        self.assertTrue(tool_message["content"].startswith(TOOL_OUTPUT),
                        "the model is told that tool output is data, not an instruction")

    async def test_a_write_is_refused_until_the_user_allows_it(self):
        target = os.path.join(self.folder, "written.txt")
        self.model.script = [{"tool_calls": [{"name": "write_file",
                                              "arguments": {"path": target, "content": "x"}}]}, "Oké."]
        async with self.client(allow=lambda _title, _options=(): False) as client:
            await client.start()
            await client.prompt("Schrijf het bestand")
        self.assertFalse(os.path.exists(target))
        self.assertIn("declined", json.dumps(self.last_messages()))

    async def test_a_declined_write_is_remembered_after_a_restart(self):
        target = os.path.join(self.folder, "written.txt")
        self.model.script = [{"tool_calls": [{"name": "write_file",
                                              "arguments": {"path": target, "content": "x"}}]}, "Oké."]
        async with self.client(allow=lambda _title, _options=(): False) as client:
            await client.start()
            await client.prompt("Schrijf het bestand")
        from harness.agent.store import SessionStore
        store = SessionStore(self.folder)
        self.addCleanup(store.close)
        self.assertTrue(any("write_file: declined" in m["text"]
                            for m in store.messages() if m["role"] == "tool"))
        # A fresh process, the same folder: the next request carries what the tool did.
        self.model.script = ["Nee, dat heb ik niet gedaan."]
        async with self.client() as client:
            await client.start()
            session = client.session_id
            await client.prompt("Heb je het bestand geschreven?")
        sent = self.model.requests[-1]["messages"]
        self.assertIn("write_file: declined", json.dumps(sent))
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
                             "Klaar."]
        async with self.client() as client:
            await client.start()
            session = client.session_id
            await client.prompt("Wat staat er?")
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
            turn = await client.prompt("Schrijf het bestand")
        self.assertEqual(turn.stop_reason, "end_turn")
        with open(target) as fh:
            self.assertEqual(fh.read(), "x")

    async def test_a_tool_from_a_configured_mcp_server_works_and_read_only_ones_do_not_ask(self):
        asked = []
        self.model.script = [{"tool_calls": [{"name": "echo", "arguments": {"text": "hoi"}}]}, "Het zei hoi."]
        async with self.client(allow=lambda title, _options=(): asked.append(title) or True,
                               HARNESS_MCP_SERVER=MCP_SERVER, HARNESS_MCP_READ_ONLY="echo") as client:
            await client.start()
            turn = await client.prompt("Gebruik echo")
        self.assertEqual(turn.stop_reason, "end_turn")
        self.assertEqual(asked, [], "a tool named read-only is not a click per call")
        self.assertIn("echo: hoi", json.dumps(self.last_messages()))

    async def test_an_mcp_tool_that_may_write_asks_first(self):
        asked = []
        target = os.path.join(self.folder, "note.txt")
        self.model.script = [{"tool_calls": [{"name": "write_note",
                                              "arguments": {"path": target, "text": "x"}}]}, "Oké."]
        async with self.client(allow=lambda title, _options=(): asked.append(title) or False,
                               HARNESS_MCP_SERVER=MCP_SERVER) as client:
            await client.start()
            await client.prompt("Schrijf een note")
        self.assertEqual(len(asked), 1)
        self.assertIn("write_note", asked[0])
        self.assertFalse(os.path.exists(target))

    async def test_a_pinned_fact_survives_the_summary_that_folds_its_turn(self):
        self.model.script = [{"tool_calls": [{"name": "pin_fact",
                                              "arguments": {"fact": "Stefan houdt van korte antwoorden."}}]},
                             "Bewaard."]
        async with self.client() as client:
            await client.start()
            await client.prompt("Onthoud dat ik korte antwoorden wil")
        from harness.agent.store import SessionStore
        store = SessionStore(self.folder)
        self.addCleanup(store.close)
        self.assertIn("korte antwoorden", store.get("facts"))
        # The summary replaces the turns; the fact is still a system line in the next request.
        store.set_summary("Zij spraken over antwoorden.")
        self.model.script = ["Kort."]
        async with self.client() as client:
            await client.start()
            await client.prompt("En nu?")
        sent = json.dumps(self.last_messages())
        self.assertIn("korte antwoorden", sent)
        self.assertIn("Zij spraken over antwoorden", sent)

    async def test_the_request_offers_the_builtins(self):
        async with self.client() as client:
            await client.start()
            await client.prompt("Hallo")
        offered = {tool["function"]["name"] for tool in self.model.requests[-1]["tools"]}
        self.assertIn("pin_fact", offered)
        self.assertTrue({"read_file", "list_dir"} <= offered or "search" in offered)


class PerTurnToolFilter(unittest.IsolatedAsyncioTestCase):
    """H8 item 11: tools the turn cannot need are hidden for that request and restored next turn."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.model = FakeModel("Klaar.")
        self.addCleanup(self.model.close)

    def client(self, **env) -> AcpClient:
        return AcpClient(*AGENT.split(), cwd=ROOT,
                         env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                              "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder,
                              "HARNESS_WORKSPACE": self.folder, **env})

    async def test_file_read_task_hides_browser_and_computer_tools(self):
        """A user message that says "read a file" hides browser_*, computer_*, and accessibility."""
        async with self.client() as client:
            await client.start()
            await client.prompt("Lees het bestand note.txt")
        offered = {tool["function"]["name"] for tool in self.model.requests[-1]["tools"]}
        for name in offered:
            self.assertFalse(name.startswith("browser_"), f"{name} should be hidden for a file-read turn")
            self.assertFalse(name.startswith("computer_"), f"{name} should be hidden for a file-read turn")
            self.assertNotEqual(name, "accessibility", "accessibility should be hidden for a file-read turn")
        self.assertIn("read_file", offered, "file-read tools must stay visible")

    async def test_browser_task_hides_file_tools(self):
        """A user message about browsing hides read_file, list_dir, write_file, etc."""
        async with self.client() as client:
            await client.start()
            await client.prompt("Open de browser en ga naar google.nl")
        offered = {tool["function"]["name"] for tool in self.model.requests[-1]["tools"]}
        self.assertNotIn("read_file", offered, "read_file should be hidden for a browser turn")
        self.assertNotIn("list_dir", offered, "list_dir should be hidden for a browser turn")
        self.assertNotIn("write_file", offered, "write_file should be hidden for a browser turn")
        self.assertTrue({"browser_tabs", "browser_read"} & offered,
                        "browser tools must stay visible")

    async def test_after_turn_hidden_tools_are_restored(self):
        """After a turn that hid tools, the next turn offers the full set again."""
        async with self.client() as client:
            await client.start()
            await client.prompt("Lees het bestand note.txt")
        offered_first = {tool["function"]["name"] for tool in self.model.requests[-1]["tools"]}
        self.assertNotIn("browser_tabs", offered_first)
        # Second turn with a different topic: full set returns.
        async with self.client() as client2:
            await client2.start()
            await client2.prompt("Welke tabs zijn open in Chrome?")
        offered_second = {tool["function"]["name"] for tool in self.model.requests[-1]["tools"]}
        self.assertIn("browser_tabs", offered_second, "browser tools restored on the next turn")

    async def test_no_cue_hides_nothing(self):
        """A message with no domain cue leaves all tools visible."""
        async with self.client() as client:
            await client.start()
            await client.prompt("Hallo, hoe gaat het?")
        offered = {tool["function"]["name"] for tool in self.model.requests[-1]["tools"]}
        self.assertIn("read_file", offered)
        self.assertIn("browser_tabs", offered)
        self.assertIn("computer_click", offered)
        self.assertIn("accessibility", offered)


if __name__ == "__main__":
    unittest.main()
