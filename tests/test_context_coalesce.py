"""Coalescing consecutive same-role messages in context.build().

A notice before a user line, or two bot lines in one turn, reach build() as
consecutive user/assistant messages. They are merged into one message each, so
the request body alternates and the built list is shorter than the raw store.
Tool results are never standalone conversation messages in the build (they are
folded into a user turn or sit in the tail system block), so they stay out of
the merge.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent.context import build
from harness.agent.store import SessionStore


class TestCoalesceTurns(unittest.TestCase):
    def _store(self, pairs):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        for role, text in pairs:
            store.add(role, text)
        return store

    def test_consecutive_user_and_bot_turns_merge_into_fewer_messages(self):
        """Should merge a notice with the next user line and two bot lines into one each,
        leaving fewer entries in the built list than the raw store holds."""
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        store = self._store([("user", "first question"),
                             ("notice", "the background job failed: exit 2"),
                             ("bot", "I will check it."),
                             ("bot", "Fixed, running again."),
                             ("user", "thanks")])
        built = build(store, "Ada", model_window=8192)
        self.assertLess(len(built), len(store.messages()),
                        "coalescing must make the built list shorter than the raw store")
        conversation = [m for m in built if m["role"] in ("user", "assistant")]
        self.assertEqual([m["role"] for m in conversation], ["user", "assistant", "user"],
                         "the body must alternate after coalescing")
        self.assertIn("first question", conversation[0]["content"])
        self.assertIn("exit 2", conversation[0]["content"])
        self.assertIn("I will check it.", conversation[1]["content"])
        self.assertIn("Fixed, running again.", conversation[1]["content"])

    def test_alternating_turns_are_left_alone(self):
        """Should keep one message per turn when user and assistant already alternate."""
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        store = self._store([("user", "a"), ("bot", "b"), ("user", "c"), ("bot", "d")])
        built = build(store, "Ada", model_window=8192)
        conversation = [m for m in built if m["role"] in ("user", "assistant")]
        self.assertEqual([m["role"] for m in conversation], ["user", "assistant", "user", "assistant"])
        self.assertEqual([m["content"] for m in conversation], ["a", "b", "c", "d"])

    def test_a_trailing_tool_line_stays_its_own_user_message(self):
        """Should leave a tool line that follows the last user turn as its own user
        message, never merged into the assistant turn before it."""
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        store = self._store([("user", "read the file"), ("tool", "read_file: hi"),
                             ("bot", "it says hi")])
        built = build(store, "Ada", model_window=8192)
        conversation = [m for m in built if m["role"] in ("user", "assistant")]
        self.assertEqual([m["role"] for m in conversation], ["user", "assistant", "user"])
        self.assertIn("Tool outcomes:", conversation[2]["content"])
        self.assertIn("read_file: hi", conversation[2]["content"])

    def test_a_folded_tool_outcome_survives_the_merge(self):
        """Should merge a notice with the next user line while the tool outcome folded
        into the notice stays inside the merged message."""
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        store = self._store([("tool", "write_file: declined"), ("notice", "job failed: exit 2"),
                             ("user", "try again")])
        built = build(store, "Ada", model_window=8192)
        self.assertLess(len(built), len(store.messages()),
                        "coalescing must make the built list shorter than the raw store")
        conversation = [m for m in built if m["role"] in ("user", "assistant")]
        self.assertEqual([m["role"] for m in conversation], ["user"])
        self.assertIn("Tool outcomes:", conversation[0]["content"])
        self.assertIn("write_file: declined", conversation[0]["content"])
        self.assertIn("job failed: exit 2", conversation[0]["content"])
        self.assertIn("try again", conversation[0]["content"])


if __name__ == "__main__":
    unittest.main()
