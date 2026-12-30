"""Tests for H8 task 2: stable prefix in build().

The stable prefix (system text, workspace rules, summary, facts, skill, kept
conversation) must be byte-identical between two consecutive build() calls when
nothing in the store changed. A reminder still sits at the end. A tool result
is a conversation message where the call happened, not a trailing system blob.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent import context
from harness.agent.context import build
from harness.agent.store import SessionStore


class TestStablePrefix(unittest.TestCase):
    """Two consecutive build() calls share the longest possible prefix."""

    def _make_store(self, messages=None, **meta):
        """Create a temp store and optionally seed it."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        for key, val in meta.items():
            store.set(key, val)
        if messages:
            for role, text in messages:
                store.add(role, text)
        return store

    def _prefixes(self, build_a, build_b):
        """Return the length (in messages) of the shared prefix."""
        shared = 0
        for a, b in zip(build_a, build_b, strict=False):
            if a == b:
                shared += 1
            else:
                break
        return shared

    def test_consecutive_builds_share_prefix_when_store_unchanged(self):
        """When the store is unchanged, two build() calls share the entire prefix."""
        store = self._make_store(
            [("user", "What's 2+2?"), ("bot", "4.")],
            facts="Capital is Paris.",
        )
        # Disable memory to keep things deterministic.
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        a = build(store, "Bot", model_window=8192)
        b = build(store, "Bot", model_window=8192)
        # Every message is identical — the whole prefix is shared.
        self.assertEqual(len(a), len(b))
        self.assertEqual(self._prefixes(a, b), len(a))

    def test_reminder_change_only_affects_tail(self):
        """When only a per-turn reminder changes, the stable prefix is untouched."""
        store = self._make_store(
            [("user", "hi"), ("bot", "hello")],
        )
        # Set a reminder that would be injected per-turn.
        store.set("reminder", "First build.")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        a = build(store, "Bot", model_window=8192)

        store.set("reminder", "Second build.")
        b = build(store, "Bot", model_window=8192)

        # The reminder is at the very end; the shared prefix is everything before it.
        shared = self._prefixes(a, b)
        # There must be at least the system message shared.
        self.assertGreater(shared, 0,
                           "stable prefix must exist even with a reminder change")
        # The last message(s) differ (the reminder is in the tail).
        self.assertNotEqual(a[-1], b[-1],
                            "the tail must differ when the reminder changes")

    def test_a_tool_result_is_a_message_after_its_call(self):
        """A stored tool result is a role=tool message, after the assistant call, not a system blob."""
        store = self._make_store([("user", "hi")])
        store.add("bot", "", calls='[{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]')
        store.add("tool", "file content", call_id="c1")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        context = build(store, "Bot", model_window=8192)
        tool = next(message for message in context if message["role"] == "tool")
        self.assertEqual(tool["content"], "file content")
        self.assertGreater(context.index(tool), 0)
        self.assertNotIn("Earlier tool results", str(context))

    def test_consecutive_builds_with_new_tool_result_change_tail(self):
        """Adding a tool result changes only the tail; the stable prefix is shared."""
        store = self._make_store(
            [("user", "hi"), ("bot", "hello")],
        )
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        a = build(store, "Bot", model_window=8192)

        store.add("bot", "", calls='[{"id": "c1", "type": "function", "function": {"name": "shell", "arguments": "{}"}}]')
        store.add("tool", "exit 0", call_id="c1")
        b = build(store, "Bot", model_window=8192)

        shared = self._prefixes(a, b)
        self.assertGreater(shared, 0,
                           "stable prefix must exist when only tool results change")
        self.assertNotEqual(a[-1], b[-1],
                            "the tail must differ when tool results are added")
        self.assertEqual(b[-1]["role"], "tool")

    def test_pinned_tail_ignores_mid_turn_results(self):
        """Two builds of one turn, with the same frozen tail, are identical even
        when a tool result lands in the store between them: the mid-turn result
        appears only as the caller-appended final role=tool message, never in the
        frozen "Earlier tool results" block."""
        store = self._make_store([("user", "hi"), ("bot", "hello")])
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        store.add_tool_result("read_file", "earlier content", "earlier content")
        tail = context.snapshot_tool_results(store)
        a = build(store, "Bot", model_window=8192, tail=tail)

        # A mid-turn result lands: _note_tool writes it to the store's table.
        store.add_tool_result("shell", "MIDTURN-RESULT", "MIDTURN-RESULT")
        b = build(store, "Bot", model_window=8192, tail=tail)

        self.assertEqual(a, b, "a frozen tail must keep every earlier byte identical")
        self.assertNotIn("MIDTURN-RESULT", "\n".join(m["content"] for m in b),
                         "a mid-turn result must not enter the frozen tail block")
        # The caller appends it at the end instead, and nothing before moves.
        appended = a + [{"role": "tool", "tool_call_id": "c1",
                         "content": "MIDTURN-RESULT"}]
        self.assertEqual(appended[:-1], b)

    def test_tool_results_stubbed_before_summary(self):
        """Old tool results are stubs at every turn's end, before the summary trigger fires:
        the next request carries a stub for them, not the whole result, and the newest
        results stay verbatim."""
        store = self._make_store([("user", "hi"), ("bot", "hello")])
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        # Ten results, each far longer than a stub, with a unique tail marker past the stub head.
        for i in range(10):
            text = "x" * (context.RESULT_STUB * 20) + f"TAIL{i}"
            store.add_tool_result(f"tool{i}", text, text)
        # The pass _record_turn runs at every turn's end.
        trimmed = store.stub_old_results(context.RESULT_KEEP)
        self.assertEqual(trimmed, 10 - context.RESULT_KEEP)

        a = build(store, "Bot", model_window=32000)
        b = build(store, "Bot", model_window=32000)
        text = "\n".join(msg["content"] for msg in b)
        for i in range(10 - context.RESULT_KEEP):
            self.assertIn(f"[tool{i}] (shortened)", text,
                          f"old result {i} must appear in the context as a stub")
            self.assertNotIn(f"TAIL{i}", text,
                             f"old result {i} must not appear verbatim")
        self.assertIn("TAIL9", text, "the newest result must stay verbatim")
        # The stubbing pass and build() do not change the store between turns.
        self.assertEqual(a, b)


class TestPrefixOrder(unittest.TestCase):
    """The order of blocks in build() is: system → facts/summary → kept conversation → per-turn tail."""

    def _make_store(self, messages=None, **meta):
        """Create a temp store and optionally seed it."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        for key, val in meta.items():
            store.set(key, val)
        if messages:
            for role, text in messages:
                store.add(role, text)
        return store

    def test_system_messages_come_first(self):
        """All system messages (system prompt, facts, summary, skill) are at the start."""
        store = self._make_store(
            [("user", "hi"), ("bot", "hello")],
            facts="Facts here.",
        )
        store.set_summary("Earlier summary.")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        context = build(store, "Bot", model_window=8192)

        # Find the first non-system message.
        first_conv_idx = None
        for i, msg in enumerate(context):
            if msg["role"] != "system":
                first_conv_idx = i
                break

        self.assertIsNotNone(first_conv_idx,
                             "there should be at least one non-system message")
        # All messages before it are system.
        for i in range(first_conv_idx):
            self.assertEqual(context[i]["role"], "system",
                             f"message {i} should be system")

    def test_a_tool_result_sits_in_the_conversation(self):
        """A tool result stays where the call happened, and a reminder is still the tail."""
        store = self._make_store([("user", "hi"), ("bot", "hello")])
        store.add("bot", "", calls='[{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]')
        store.add("tool", "content here", call_id="c1")
        store.set("reminder", "Stay brief.")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        context = build(store, "Bot", model_window=8192)
        tool_at = next(i for i, msg in enumerate(context) if msg["role"] == "tool")
        self.assertEqual(context[tool_at]["content"], "content here")
        self.assertEqual(context[-1]["role"], "system")
        self.assertIn("Stay brief.", context[-1]["content"])
        self.assertGreater(len(context) - 1, tool_at)


class TestReminderAtEnd(unittest.TestCase):
    """Per-turn reminders are always the very last block in the context."""

    def _make_store(self, messages=None, **meta):
        """Create a temp store and optionally seed it."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        for key, val in meta.items():
            store.set(key, val)
        if messages:
            for role, text in messages:
                store.add(role, text)
        return store

    def test_reminder_is_last_message(self):
        """When a reminder is set, it must be the very last message in the built context."""
        store = self._make_store(
            [("user", "hi"), ("bot", "hello")],
        )
        store.set("reminder", "Remember to check the diff.")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        context = build(store, "Bot", model_window=8192)

        # The last message should contain the reminder text.
        self.assertIn("Remember to check the diff.", context[-1]["content"],
                      "the reminder must be in the last message")

    def test_skill_marker_change_only_moves_the_last_message(self):
        """Should keep everything before the reminder byte-identical when only its
        skill-active marker changes, with earlier tool results riding before it."""
        store = self._make_store([("user", "hi"), ("bot", "hello")])
        store.add_tool_result("read_file", "file content", "file content")
        store.set("reminder", "Skill active: none.")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        a = build(store, "Bot", model_window=8192)
        store.set("reminder", "Skill active: browser-act.")
        b = build(store, "Bot", model_window=8192)
        self.assertEqual(a[:-1], b[:-1],
                         "only the final reminder block may change when only its marker changes")
        self.assertNotEqual(a[-1], b[-1])
        self.assertIn("Skill active: browser-act.", b[-1]["content"])
        # The cache prefix itself: same length, same bytes, and only the final
        # (unmarked) block differs, so a marker change cannot bust the cache.
        cached_a = [m for m in a if m.get("cache") is True]
        cached_b = [m for m in b if m.get("cache") is True]
        self.assertEqual(len(cached_a), len(cached_b),
                         "cache prefix length must be invariant when only the marker changes")
        self.assertEqual(cached_a, cached_b)
        self.assertNotIn("cache", a[-1])
        self.assertNotIn("cache", b[-1])
        # Tool results and the reminder share the single trailing ledger, results first.
        self.assertLess(b[-1]["content"].index("Earlier tool results"),
                        b[-1]["content"].index("Skill active: browser-act."),
                        "the earlier tool results must ride before the reminder")


if __name__ == "__main__":
    unittest.main()
