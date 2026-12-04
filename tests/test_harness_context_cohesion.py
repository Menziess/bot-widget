"""System messages must be coalesced into one before sending.

H8 item 2: the system prefix is a single message, so prompt-cache sees one stable
block instead of a cascade of small system messages that defeats the cache.

Every test uses a temporary home (tests/__init__.py) and a temp folder. No network,
no live model, no Chrome.
"""

import os
import shutil
import tempfile
import unittest

from harness.agent.context import build
from harness.agent.models import coalesce_system_messages
from harness.agent.store import SessionStore


class CoalesceSystemMessages(unittest.TestCase):
    """Unit tests for the coalesce_system_messages helper."""

    def test_empty_list_returns_empty(self):
        self.assertEqual(coalesce_system_messages([]), [])

    def test_only_system_messages_collapses_to_one(self):
        msgs = [
            {"role": "system", "content": "first"},
            {"role": "system", "content": "second"},
            {"role": "system", "content": "third"},
        ]
        result = coalesce_system_messages(msgs)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["role"], "system")
        self.assertEqual(result[0]["content"], "first\n\nsecond\n\nthird")

    def test_system_messages_are_removed_when_converted(self):
        msgs = [
            {"role": "system", "content": "prefix"},
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ]
        result = coalesce_system_messages(msgs)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[0]["role"], "system")
        self.assertEqual(result[1]["role"], "user")
        self.assertEqual(result[2]["role"], "assistant")

    def test_non_system_messages_are_unmodified(self):
        msgs = [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "second"},
            {"role": "tool", "content": "third", "tool_call_id": "x"},
        ]
        result = coalesce_system_messages(msgs)
        self.assertEqual(result, msgs)

    def test_empty_system_content_is_dropped(self):
        msgs = [
            {"role": "system", "content": ""},
            {"role": "system", "content": "keep"},
            {"role": "user", "content": "hi"},
        ]
        result = coalesce_system_messages(msgs)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["content"], "keep")

    def test_input_list_is_not_mutated(self):
        msgs = [
            {"role": "system", "content": "a"},
            {"role": "system", "content": "b"},
            {"role": "user", "content": "c"},
        ]
        original = [dict(m) for m in msgs]
        coalesce_system_messages(msgs)
        self.assertEqual(msgs, original)


class BuildCoalescesSystemMessages(unittest.TestCase):
    """build() must emit exactly one system message at the start of the list."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_one_system_message_at_start(self):
        store = SessionStore(self.folder)
        store.add("user", "hello")
        store.add("bot", "hi back")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        messages = build(store, "Ada")
        system_count = sum(1 for m in messages if m["role"] == "system")
        self.assertEqual(system_count, 1)
        # The single system message must contain the base system text.
        self.assertIn("You are Ada", messages[0]["content"])

    def test_two_consecutive_builds_share_one_system_prefix(self):
        """H8 item 2: two consecutive builds of the same store produce identical system prefix."""
        store = SessionStore(self.folder)
        store.add("user", "hello")
        store.add("bot", "hi back")
        os.environ.pop("HARNESS_MEMORY_DIR", None)

        first = build(store, "Ada")
        second = build(store, "Ada")

        # Both must have exactly one system message.
        self.assertEqual(sum(1 for m in first if m["role"] == "system"), 1)
        self.assertEqual(sum(1 for m in second if m["role"] == "system"), 1)

        # The system prefix (first message content) must be byte-identical.
        self.assertEqual(first[0]["content"], second[0]["content"])

        # The conversation tail should also be identical (no store change).
        self.assertEqual(first[1:], second[1:])


class BuildCoalescesWithExtras(unittest.TestCase):
    """Coalescing with workspace rules, facts, memories, reminders etc."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        # Set a workspace so workspace rules get loaded (and JOB_RULES appended).
        self.ws_folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.ws_folder, True)
        self._orig_workspace = os.environ.get("HARNESS_WORKSPACE")
        os.environ["HARNESS_WORKSPACE"] = self.ws_folder

    def tearDown(self):
        if self._orig_workspace is not None:
            os.environ["HARNESS_WORKSPACE"] = self._orig_workspace
        else:
            os.environ.pop("HARNESS_WORKSPACE", None)

    def test_one_system_with_workspace_rules(self):
        store = SessionStore(self.folder)
        store.add("user", "hello")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        messages = build(store, "Ada", workspace=self.ws_folder)
        system_count = sum(1 for m in messages if m["role"] == "system")
        self.assertEqual(system_count, 1)
        self.assertIn("You are Ada", messages[0]["content"])

    def test_one_system_with_facts(self):
        store = SessionStore(self.folder)
        store.set("facts", "user likes tea")
        store.add("user", "hello")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        messages = build(store, "Ada")
        system_count = sum(1 for m in messages if m["role"] == "system")
        self.assertEqual(system_count, 1)
        self.assertIn("user likes tea", messages[0]["content"])

    def test_one_system_with_summary(self):
        store = SessionStore(self.folder)
        store.set_summary("Earlier: discussed a project.")
        store.add("user", "hello")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        messages = build(store, "Ada")
        system_count = sum(1 for m in messages if m["role"] == "system")
        self.assertEqual(system_count, 1)
        self.assertIn("Earlier: discussed a project.", messages[0]["content"])

    def test_two_consecutive_builds_with_workspace_share_prefix(self):
        """Even with workspace rules loaded, prefix is stable."""
        store = SessionStore(self.folder)
        store.add("user", "hello")
        store.add("bot", "hi")
        os.environ.pop("HARNESS_MEMORY_DIR", None)

        first = build(store, "Ada", workspace=self.ws_folder)
        second = build(store, "Ada", workspace=self.ws_folder)

        self.assertEqual(first[0]["content"], second[0]["content"])


class TopicSwitchRecallStillWorks(unittest.TestCase):
    """H8: the topic_switch_recall benchmark path must still pass after coalescing."""

    def test_coral_still_in_context(self):
        """topic_switch_recall: mascot name Coral must still appear in the built context."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "My mascot name is Coral.")
        store.add("user", "How do I make scrambled eggs?")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        messages = build(store, "Bench")
        context_text = " ".join(m.get("content", "") for m in messages)
        self.assertIn("Coral", context_text)


if __name__ == "__main__":
    unittest.main()
