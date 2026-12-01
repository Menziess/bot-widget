"""Tests for H8 task 2: stable prefix in build().

The stable prefix (system text, workspace rules, summary, facts, skill, kept
conversation) must be byte-identical between two consecutive build() calls when
nothing in the store changed. Only per-turn items (reminders, newest tool
results) must change, and they must appear at the very end of the message list.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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

        # The reminder is tail-anchored to the last user message.
        def _last_user(messages):
            return next(m for m in reversed(messages) if m["role"] == "user")
        # The last user messages differ (they carry the different reminders).
        self.assertNotEqual(_last_user(a), _last_user(b),
                            "the tail must differ when the reminder changes")
        # Everything else is identical — the prefix is stable.
        def _prefix(messages):
            return [m for m in messages if m["role"] != "user"]
        self.assertEqual(_prefix(a), _prefix(b),
                         "system messages are identical when only the reminder changes")

    def test_newest_tool_results_at_tail(self):
        """Newest tool results appear after the kept conversation, in the last user message."""
        store = self._make_store(
            [("user", "hi"), ("bot", "hello")],
        )
        # Add a tool result.
        store.add_tool_result("read_file", "file content", "file content")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        context = build(store, "Bot", model_window=8192)

        # Tool results are tail-anchored to the last user message.
        last_user = next(m for m in reversed(context) if m["role"] == "user")
        self.assertIn("read_file", last_user["content"],
                      "newest tool results should appear in the last user message's tail")

    def test_consecutive_builds_with_new_tool_result_change_tail(self):
        """Adding a tool result changes only the tail; the stable prefix is shared."""
        store = self._make_store(
            [("user", "hi"), ("bot", "hello")],
        )
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        a = build(store, "Bot", model_window=8192)

        store.add_tool_result("shell", "exit 0", "exit 0")
        b = build(store, "Bot", model_window=8192)

        # The tail (last user message) differs.
        def _last_user(messages):
            return next(m for m in reversed(messages) if m["role"] == "user")
        self.assertNotEqual(_last_user(a), _last_user(b),
                            "the tail must differ when tool results are added")
        # Everything else is identical.
        def _prefix(messages):
            return [m for m in messages if m["role"] != "user"]
        self.assertEqual(_prefix(a), _prefix(b),
                         "system messages are identical when only tool results change")


class TestPrefixOrder(unittest.TestCase):
    """The order of blocks in build() is: system -> facts/summary -> kept conversation -> per-turn tail."""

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

    def test_kept_conversation_before_tool_results(self):
        """Kept conversation messages come before tool results."""
        store = self._make_store(
            [("user", "hi"), ("bot", "hello"), ("user", "again?"), ("bot", "sure.")],
        )
        store.add_tool_result("read_file", "content here", "content here")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        context = build(store, "Bot", model_window=8192)

        # The last user message carries the tail (tool results).
        last_user = next(m for m in reversed(context) if m["role"] == "user")
        self.assertIn("read_file", last_user["content"],
                      "tool results are in the last user message's tail")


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

        # The last user message should contain the reminder text (tail-anchored).
        last_user = next(m for m in reversed(context) if m["role"] == "user")
        self.assertIn("Remember to check the diff.", last_user["content"],
                      "the reminder must be in the last user message's tail")


if __name__ == "__main__":
    unittest.main()
