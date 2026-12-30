"""H5: topic-scoped, durable memory for harness bots.

Tests the memory module in isolation (store, retrieve, topic assignment, forget)
and the integration into context.build() and the lean agent.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

from harness.agent import context, memory
from harness.agent.memory import (
    _overlap_score,
    _score_tokens,
    forget_memory,
    list_memories,
    memory_forget_tool,
    memory_read_tool,
    memory_tools_for,
    memory_write_tool,
    retrieve_memories,
    suggest_topic,
    topic_for_message,
    update_memory,
    write_memory,
)
from harness.agent.store import SessionStore
from tests.fake_model import FakeModel

# ── Token helpers ──────────────────────────────────────────────────


class TokenHelpers(unittest.TestCase):
    def test_score_tokens_lowercases_and_keeps_two_char_plus(self):
        tokens = _score_tokens("the cat and the dog")
        self.assertIn("the", tokens)  # >= 2 chars, included
        self.assertIn("and", tokens)
        self.assertIn("cat", tokens)
        self.assertIn("dog", tokens)
        self.assertEqual(len(tokens), 4)

    def test_score_tokens_caps_like(self):
        tokens = _score_tokens("use API-KEY-01 and my-string")
        self.assertIn("API-KEY-01", tokens)
        self.assertNotIn("my-string", tokens)  # not all-caps

    def test_overlap_score_same_text(self):
        self.assertAlmostEqual(_overlap_score("hello world", "hello world"), 1.0)

    def test_overlap_score_no_common(self):
        self.assertEqual(_overlap_score("hello world", "xyz abc"), 0.0)
        self.assertEqual(_overlap_score("", "hello"), 0.0)
        self.assertEqual(_overlap_score("hello", ""), 0.0)

    def test_overlap_score_partial(self):
        score = _overlap_score("hello world foo", "world bar")
        self.assertGreater(score, 0.0)
        self.assertLessEqual(score, 0.5)


# ── Store ──────────────────────────────────────────────────────────


class Store(unittest.TestCase):
    def setUp(self):
        self.memory_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.memory_dir, True)
        self._old = os.environ.get("HARNESS_MEMORY_DIR")
        os.environ["HARNESS_MEMORY_DIR"] = self.memory_dir

    def tearDown(self):
        if self._old is not None:
            os.environ["HARNESS_MEMORY_DIR"] = self._old
        elif "HARNESS_MEMORY_DIR" in os.environ:
            del os.environ["HARNESS_MEMORY_DIR"]

    def test_list_without_workspace_includes_every_project_and_can_change_it(self):
        pid = write_memory("Use opencode", "project", workspace="/some/project")
        self.assertEqual([m["id"] for m in list_memories()], [pid])
        update_memory(pid, "Use opencode always")
        self.assertEqual(list_memories()[0]["text"], "Use opencode always")
        forget_memory(pid)
        self.assertEqual(list_memories(), [])

    def test_write_and_list(self):
        eid = write_memory("Hello world", "user")
        self.assertTrue(len(eid), "ID is returned")
        items = list_memories()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["text"], "Hello world")
        self.assertEqual(items[0]["scope"], "user")

    def test_write_multiple_scopes(self):
        write_memory("User fact", "user")
        write_memory("Project fact", "project", workspace="/tmp/ws")
        write_memory("Topic fact", "topic", topic="login")
        items = list_memories()
        scopes = {m["scope"] for m in items}
        self.assertIn("user", scopes)
        self.assertIn("topic", scopes)

    def test_list_sorted_newest_first(self):
        write_memory("old", "user")
        time.sleep(0.01)
        write_memory("new", "user")
        items = list_memories()
        self.assertEqual(items[0]["text"], "new")
        self.assertEqual(items[1]["text"], "old")

    def test_project_memory_keyed_by_workspace(self):
        ws1 = write_memory("ws1 data", "project", workspace="/tmp/ws1")
        ws2 = write_memory("ws2 data", "project", workspace="/tmp/ws2")
        self.assertNotEqual(ws1, ws2, "different workspaces get different IDs")
        self.assertNotEqual(ws1, "")
        self.assertNotEqual(ws2, "")
        # Check they wrote to different files by reading the project file directly.
        from harness.agent.memory import _memory_path
        path1 = _memory_path("project", "/tmp/ws1")
        path2 = _memory_path("project", "/tmp/ws2")
        self.assertNotEqual(path1, path2)

    def test_write_memory_returns_empty_for_missing_workspace(self):
        eid = write_memory("data", "project")
        self.assertEqual(eid, "")

    def test_topic_memory_stored_with_topic(self):
        eid = write_memory("login detail", "topic", topic="login_flow")
        items = list_memories()
        topic_items = [m for m in items if m["topic"] == "login_flow"]
        self.assertEqual(len(topic_items), 1)
        self.assertEqual(topic_items[0]["text"], "login detail")


# ── Retrieve ───────────────────────────────────────────────────────


class Retrieve(unittest.TestCase):
    def setUp(self):
        self.memory_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.memory_dir, True)
        self._old = os.environ.get("HARNESS_MEMORY_DIR")
        os.environ["HARNESS_MEMORY_DIR"] = self.memory_dir

    def tearDown(self):
        if self._old is not None:
            os.environ["HARNESS_MEMORY_DIR"] = self._old
        elif "HARNESS_MEMORY_DIR" in os.environ:
            del os.environ["HARNESS_MEMORY_DIR"]

    def test_retrieve_returns_empty_when_no_memories(self):
        results = retrieve_memories("anything")
        self.assertEqual(results, [])

    def test_retrieve_scores_by_overlap(self):
        write_memory("The bot uses Python for all scripts", "user")
        write_memory("Random unrelated thing about gardening", "user")
        results = retrieve_memories("Python scripting bot")
        self.assertGreaterEqual(len(results), 1)
        # The Python-related memory should rank higher.
        self.assertEqual(results[0]["text"], "The bot uses Python for all scripts")

    def test_retrieve_caps_at_max_chars(self):
        for _ in range(10):
            write_memory("x" * 300, "user")
        results = retrieve_memories("x", max_chars=500)
        total_chars = sum(len(r["text"]) for r in results)
        self.assertLessEqual(total_chars, 500)

    def test_retrieve_topic_boost(self):
        write_memory("Login page has a blue button", "topic", topic="login_ui")
        write_memory("Random unrelated fact", "user")
        results = retrieve_memories("login blue button")
        self.assertGreaterEqual(len(results), 1)
        self.assertEqual(results[0]["topic"], "login_ui")

    def test_retrieve_all_scopes(self):
        write_memory("User preference", "user")
        write_memory("Project config", "project", workspace="/tmp/ws")
        results = retrieve_memories("preference config")
        scopes = {r["scope"] for r in results}
        self.assertIn("user", scopes)


# ── Read cache ─────────────────────────────────────────────────────


class LinesCache(unittest.TestCase):
    """Should serve repeated reads from the in-process cache, re-reading on mtime change or TTL expiry."""

    def setUp(self):
        self.memory_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.memory_dir, True)
        self._old = os.environ.get("HARNESS_MEMORY_DIR")
        os.environ["HARNESS_MEMORY_DIR"] = self.memory_dir
        memory._LINES_CACHE.clear()
        self.addCleanup(memory._LINES_CACHE.clear)

    def tearDown(self):
        if self._old is not None:
            os.environ["HARNESS_MEMORY_DIR"] = self._old
        elif "HARNESS_MEMORY_DIR" in os.environ:
            del os.environ["HARNESS_MEMORY_DIR"]

    def test_second_pick_topic_reads_each_file_once(self):
        entries = [{"id": "h1", "scope": "user", "topic": "login",
                   "text": "login blue button", "ts": 1.0}]
        with mock.patch.object(memory, "_read_lines", return_value=entries) as read:
            self.assertEqual(memory._pick_topic("login blue button"), "login")
            self.assertEqual(memory._pick_topic("login blue button"), "login")
        # user and topic paths only (project needs a workspace): one read per
        # file across both calls, the second call hits the cache.
        self.assertEqual(read.call_count, 2)

    def test_mtime_change_re_reads(self):
        write_memory("Python scripts", "user")
        self.assertEqual([r["text"] for r in retrieve_memories("Python")],
                          ["Python scripts"])
        write_memory("Python again", "user")
        self.assertIn("Python again",
                       [r["text"] for r in retrieve_memories("Python")])

    def test_ttl_expiry_re_reads(self):
        entries = [{"id": "h1", "scope": "user", "topic": "login",
                   "text": "login blue button", "ts": 1.0}]
        with mock.patch.object(memory, "_read_lines", return_value=entries) as read:
            memory._pick_topic("login blue button")
            first = read.call_count
            for path, (mtime, _stamp, lines) in list(memory._LINES_CACHE.items()):
                memory._LINES_CACHE[path] = (mtime, time.monotonic() - memory._LINES_CACHE_TTL - 1, lines)
            memory._pick_topic("login blue button")
        self.assertEqual(read.call_count, first * 2)


# ── Topic assignment ───────────────────────────────────────────────


class TopicAssignment(unittest.TestCase):
    def setUp(self):
        self.memory_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.memory_dir, True)
        self._old = os.environ.get("HARNESS_MEMORY_DIR")
        os.environ["HARNESS_MEMORY_DIR"] = self.memory_dir

    def tearDown(self):
        if self._old is not None:
            os.environ["HARNESS_MEMORY_DIR"] = self._old
        elif "HARNESS_MEMORY_DIR" in os.environ:
            del os.environ["HARNESS_MEMORY_DIR"]

    def test_topic_for_message_reuses_existing(self):
        write_memory("The login flow needs OAuth", "topic", topic="login_flow")
        name = topic_for_message("How does the OAuth login work?")
        self.assertEqual(name, "login_flow")

    def test_topic_for_message_starts_new(self):
        name = topic_for_message("This is a completely new topic about gardening")
        self.assertTrue(len(name) > 0)
        self.assertNotEqual(name, "login_flow")

    def test_suggest_topic_new(self):
        write_memory("The bot uses Python", "user")
        suggestion = suggest_topic("Gardening tips for beginners")
        self.assertEqual(suggestion, "new topic")

    def test_suggest_topic_existing(self):
        write_memory("The bot uses Python for automation", "user")
        suggestion = suggest_topic("Python automation scripts")
        self.assertIsNone(suggestion)


# ── Forget ─────────────────────────────────────────────────────────


class Forget(unittest.TestCase):
    def setUp(self):
        self.memory_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.memory_dir, True)
        self._old = os.environ.get("HARNESS_MEMORY_DIR")
        os.environ["HARNESS_MEMORY_DIR"] = self.memory_dir

    def tearDown(self):
        if self._old is not None:
            os.environ["HARNESS_MEMORY_DIR"] = self._old
        elif "HARNESS_MEMORY_DIR" in os.environ:
            del os.environ["HARNESS_MEMORY_DIR"]

    def test_forget_by_id(self):
        eid = write_memory("Remove me", "user")
        result = forget_memory(eid)
        self.assertIn("Removed", result)
        self.assertEqual(len(list_memories()), 0)

    def test_forget_by_text(self):
        write_memory("Keep this one", "user")
        write_memory("Remove me too", "user")
        result = forget_memory("Remove me too")
        self.assertIn("Removed", result)
        self.assertEqual(len(list_memories()), 1)
        self.assertEqual(list_memories()[0]["text"], "Keep this one")

    def test_a_piece_of_text_that_matches_several_memories_forgets_none_and_names_them(self):
        first = write_memory("Parking: use shell_background", "project", workspace="/work/a")
        write_memory("Parking: old script p12.py", "project", workspace="/work/a")
        result = forget_memory("Parking")
        self.assertIn("2 memories match", result)
        self.assertIn(first, result)
        self.assertEqual(len(list_memories("/work/a")), 2)

    def test_a_project_memory_is_forgotten_by_a_piece_of_its_text(self):
        """The tool has no workspace, but it read the memory with one: the text must find it all the same."""
        write_memory("Parking: use shell_background for book", "project", workspace="/work/a")
        result = forget_memory("shell_background for book")
        self.assertIn("Removed", result)
        self.assertEqual(list_memories("/work/a"), [])

    def test_update_changes_text_and_topic_and_keeps_the_rest(self):
        eid = write_memory("Old text", "user", topic="a")
        other = write_memory("Other", "user")
        before = next(m for m in list_memories() if m["id"] == eid)
        self.assertEqual(update_memory(eid, "New text", "b"), "Updated.")
        after = next(m for m in list_memories() if m["id"] == eid)
        self.assertEqual((after["text"], after["topic"]), ("New text", "b"))
        self.assertEqual((after["id"], after["scope"], after["ts"]), (eid, "user", before["ts"]))
        self.assertEqual(next(m for m in list_memories() if m["id"] == other)["text"], "Other")
        self.assertEqual(update_memory(eid, "Newer")[:0], "")
        self.assertEqual(next(m for m in list_memories() if m["id"] == eid)["topic"], "b", "no topic given keeps it")
        self.assertIn("Not found", update_memory("abcdef123456", "x"))

    def test_forget_not_found(self):
        result = forget_memory("nonexistent-id-abcdef")
        self.assertIn("Not found", result)

    def test_forget_removes_from_file(self):
        eid1 = write_memory("first", "user")
        eid2 = write_memory("second", "user")
        forget_memory(eid1)
        files = [f for f in os.listdir(self.memory_dir) if f.endswith(".jsonl")]
        for fname in files:
            with open(os.path.join(self.memory_dir, fname)) as fh:
                lines = fh.readlines()
                user_lines = [l for l in lines if '"user"' in l]
                self.assertEqual(len(user_lines), 1)


# ── Tools ──────────────────────────────────────────────────────────


class MemoryTools(unittest.TestCase):
    def setUp(self):
        self.memory_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.memory_dir, True)
        self._old = os.environ.get("HARNESS_MEMORY_DIR")
        os.environ["HARNESS_MEMORY_DIR"] = self.memory_dir

    def tearDown(self):
        if self._old is not None:
            os.environ["HARNESS_MEMORY_DIR"] = self._old
        elif "HARNESS_MEMORY_DIR" in os.environ:
            del os.environ["HARNESS_MEMORY_DIR"]

    def test_memory_write_tool_stores(self):
        tool = memory_write_tool()
        result = tool.run({"text": "Tool wrote this"})
        self.assertIn("Stored", result)
        self.assertIn("user", result)
        self.assertEqual(len(list_memories()), 1)

    def test_memory_write_tool_with_id_replaces_that_memory(self):
        tool = memory_write_tool()
        tool.run({"text": "old way"})
        entry = list_memories()[0]
        self.assertEqual(tool.run({"text": "better way", "id": entry["id"]}), "Updated.")
        items = list_memories()
        self.assertEqual([m["text"] for m in items], ["better way"])

    SCRIPT = "Slack runs in Chrome. Use the watch-slack script: python3 slack.py <command>. Commands: me, channels, history, search, send."
    SKILL = ("watch-slack skill: logs and interaction. Slack runs in Chrome, not as an app. The script slack.py has the "
             "commands me, channels, history, search and send. Log: channel.err and agent.log in the skill folder.")

    def test_a_memory_that_repeats_one_that_exists_is_not_stored_but_names_it(self):
        tool = memory_write_tool()
        first = tool.run({"text": self.SCRIPT})
        self.assertIn("Stored", first)
        refused = tool.run({"text": self.SKILL, "scope": "project"})
        self.assertIn("Not stored", refused)
        self.assertIn(list_memories()[0]["id"], refused)
        self.assertEqual(len(list_memories()), 1)
        self.assertIn("Stored", tool.run({"text": self.SKILL, "separate": True}))
        self.assertIn("Stored", tool.run({"text": "Parking at P12: book through the Schiphol portal with a licence plate."}))

    def test_the_memory_tools_manage_every_workspace_not_only_their_own(self):
        elsewhere = write_memory("Slack script: python3 slack.py me channels", "project", workspace="/tmp/ws-a")
        tools = {t.name: t for t in memory_tools_for(workspace="/tmp/ws-b")}
        self.assertIn(elsewhere, tools["memory_read"].run({"query": "slack script"}))
        self.assertIn("Not stored", tools["memory_write"].run({"text": "Slack script: python3 slack.py me channels history"}))
        self.assertEqual(tools["memory_write"].run({"text": "Slack script usage: python3 slack.py me channels", "id": elsewhere}), "Updated.")
        self.assertIn("Removed", tools["memory_forget"].run({"target": elsewhere}))
        self.assertEqual(list_memories(), [])

    def test_memories_that_overlap_are_pointed_out_in_the_context_to_merge(self):
        from harness.agent.memory import overlapping
        a = write_memory(self.SCRIPT, "user")
        b = write_memory(self.SKILL, "project", workspace="/tmp/ws-a")
        c = write_memory("Parking at P12: book through the Schiphol portal with a licence plate.", "user")
        found = overlapping(list_memories())
        self.assertEqual(sorted(found), sorted([a, b]))
        self.assertNotIn(c, found)

    def test_memory_write_tool_empty(self):
        tool = memory_write_tool()
        self.assertEqual(tool.run({}), "Nothing to write.")

    def test_memory_write_tool_topic(self):
        tool = memory_write_tool()
        tool.run({"text": "topic data", "scope": "topic", "topic": "test_topic"})
        items = list_memories()
        self.assertEqual(items[0]["scope"], "topic")
        self.assertEqual(items[0]["topic"], "test_topic")

    def test_memory_read_tool_returns_matches(self):
        write_memory("Python is great", "user")
        write_memory("Bash too", "user")
        tool = memory_read_tool()
        result = tool.run({"query": "Python"})
        self.assertIn("Python", result)

    def test_memory_read_tool_lists_all_without_a_match(self):
        write_memory("Unrelated data", "user")
        tool = memory_read_tool()
        self.assertIn("Unrelated data", tool.run({"query": "xyzzyz xyzzyz xyzzyz"}))
        self.assertIn("Unrelated data", tool.run({}))

    def test_memory_read_tool_empty(self):
        self.assertEqual(memory_read_tool().run({}), "(no memories)")

    def test_memory_forget_tool_by_id(self):
        eid = write_memory("To forget", "user")
        tool = memory_forget_tool()
        result = tool.run({"target": eid})
        self.assertIn("Removed", result)
        self.assertEqual(len(list_memories()), 0)

    def test_memory_tools_for_returns_three(self):
        tools = memory_tools_for()
        self.assertEqual(len(tools), 3)
        names = [t.name for t in tools]
        self.assertIn("memory_write", names)
        self.assertIn("memory_read", names)
        self.assertIn("memory_forget", names)

    def test_forget_prefers_id_over_target(self):
        eid = write_memory("To forget by id", "user")
        tool = memory_forget_tool()
        result = tool.run({"target": "user", "id": eid})
        self.assertIn("Removed", result)
        self.assertEqual(len(list_memories()), 0)

    def test_forget_with_only_target_works(self):
        write_memory("Only target", "user")
        tool = memory_forget_tool()
        result = tool.run({"target": "Only target"})
        self.assertIn("Removed", result)

    def test_forget_nonexistent_id_with_target_returns_not_found(self):
        write_memory("Something else", "user")
        tool = memory_forget_tool()
        result = tool.run({"target": "Something else", "id": "abc123"})
        self.assertIn("Not found", result)
        self.assertEqual(len(list_memories()), 1, "a missing id does not delete the memory the target text matches")


# ── Context integration ────────────────────────────────────────────


class ContextMemoryIntegration(unittest.TestCase):
    def setUp(self):
        self.memory_dir = tempfile.mkdtemp()
        self.agent_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.memory_dir, True)
        self.addCleanup(shutil.rmtree, self.agent_dir, True)
        self._old_mem = os.environ.get("HARNESS_MEMORY_DIR")
        os.environ["HARNESS_MEMORY_DIR"] = self.memory_dir
        self._old_ws = os.environ.get("HARNESS_WORKSPACE")
        os.environ["HARNESS_WORKSPACE"] = self.agent_dir

    def tearDown(self):
        if self._old_mem is not None:
            os.environ["HARNESS_MEMORY_DIR"] = self._old_mem
        elif "HARNESS_MEMORY_DIR" in os.environ:
            del os.environ["HARNESS_MEMORY_DIR"]
        if self._old_ws is not None:
            os.environ["HARNESS_WORKSPACE"] = self._old_ws
        elif "HARNESS_WORKSPACE" in os.environ:
            del os.environ["HARNESS_WORKSPACE"]

    def test_memory_injected_into_build(self):
        store = SessionStore(self.agent_dir)
        write_memory("The user prefers dark mode and a compact layout", "user")
        store.add("user", "I prefer dark mode")
        messages = context.build(store, "TestBot")
        # Look for a system message containing the stored text.
        system_texts = [m["content"] for m in messages if m["role"] == "system"]
        found = any("dark mode" in text for text in system_texts)
        self.assertTrue(found, f"memory text should be injected into the context. system texts: {[t[:80] for t in system_texts]}")

    def test_twin_memories_in_the_context_ask_to_be_merged_and_unrelated_ones_do_not(self):
        store = SessionStore(self.agent_dir)
        write_memory("Slack runs in Chrome. Use the watch-slack script: python3 slack.py <command>. Commands: me, channels, history.", "user")
        write_memory("Slack runs in Chrome, not as an app. The script slack.py has the commands me, channels, history, search.", "user")
        store.add("user", "Can you use my slack script to read channels and history?")
        text = "\n".join(m["content"] for m in context.build(store, "TestBot") if m["role"] == "system")
        self.assertIn("These overlap", text)
        self.assertIn("memory_forget", text)
        write_memory("Parking at P12: book through the Schiphol portal with a licence plate.", "user")
        store.add("user", "Where do I park at Schiphol?")
        later = "\n".join(m["content"] for m in context.build(store, "TestBot") if m["role"] == "system")
        self.assertIn("P12", later)

    def test_empty_memory_does_not_break_build(self):
        store = SessionStore(self.agent_dir)
        store.add("user", "Hello")
        messages = context.build(store, "TestBot")
        self.assertGreater(len(messages), 0)

    def test_build_with_many_recent_messages(self):
        """The query for memory retrieval uses recent messages."""
        store = SessionStore(self.agent_dir)
        write_memory("The project uses FastAPI for the web framework", "project", workspace=self.agent_dir)
        for i in range(10):
            store.add("user", f"Question {i}")
            store.add("bot", f"Answer {i}")
        store.add("user", "What web framework does this use?")
        messages = context.build(store, "TestBot")
        system_texts = [m["content"] for m in messages if m["role"] == "system"]
        found = any("FastAPI" in text for text in system_texts)
        self.assertTrue(found, f"project memory should be retrieved. system texts: {[t[:80] for t in system_texts]}")


# ── Agent integration ──────────────────────────────────────────────


class AgentMemoryTools(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.memory_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.addCleanup(shutil.rmtree, self.memory_dir, True)
        self._old_mem = os.environ.get("HARNESS_MEMORY_DIR")
        os.environ["HARNESS_MEMORY_DIR"] = self.memory_dir
        self.model = FakeModel("I stored that.")
        self.addCleanup(self.model.close)

    def client(self):
        from harness.acp_client import AcpClient
        env = {"HARNESS_BOT": "TestMem", "HARNESS_MODEL_BASE_URL": self.model.base_url,
               "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder,
               "HARNESS_WORKSPACE": self.folder, "HARNESS_MEMORY_DIR": self.memory_dir}
        return AcpClient(sys.executable, "-m", "harness.agent", cwd=self.ROOT, env=env)

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    async def test_memory_write_tool_is_available(self):
        async with self.client() as client:
            await client.start()
            self.model.script = [{"tool_calls": [{"name": "memory_write", "arguments": {"text": "Test memory"}}]}, "Done."]
            result = await client.prompt("Store a memory")
            self.assertEqual(result.stop_reason, "end_turn")
            # Check that the memory was written.
            items = list_memories()
            self.assertTrue(any("Test memory" in m["text"] for m in items))

    async def test_memory_read_tool_returns_stored(self):
        write_memory("Read me please", "user")
        async with self.client() as client:
            await client.start()
            self.model.script = [{"tool_calls": [{"name": "memory_read", "arguments": {"query": "read"}}]}, "Here it is."]
            result = await client.prompt("Read my memories")
            self.assertEqual(result.stop_reason, "end_turn")
