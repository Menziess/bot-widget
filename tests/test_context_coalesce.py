"""Coalescing consecutive same-role messages in context.build().

A notice before a user line, or two bot lines in one turn, reach build() as
consecutive user/assistant messages. They are merged into one message each, so
the request body alternates and the built list is shorter than the raw store.
A tool result with a call id is its own role=tool message and is not merged.
A tool row from an old session, with no call id, is left out.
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

    def test_a_tool_result_stays_its_own_message(self):
        """Should keep a tool result as role=tool, not merge it into the assistant turn."""
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        store = self._store([("user", "read the file")])
        store.add("bot", "", calls='[{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]')
        store.add("tool", "hi", call_id="c1")
        store.add("bot", "it says hi")
        built = build(store, "Ada", model_window=8192)
        body = [m for m in built if m["role"] != "system"]
        self.assertEqual([m["role"] for m in body], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(body[2]["content"], "hi")
        self.assertEqual(body[2]["tool_call_id"], "c1")
        self.assertNotIn("Tool outcomes:", str(built))

    def test_a_notice_merges_with_the_user_and_the_tool_result_stays(self):
        """Should merge a notice with the next user line, and leave the tool result beside them."""
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        store = self._store([])
        store.add("bot", "", calls='[{"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}]')
        store.add("tool", "The user declined this action. Do not try it another way.", call_id="c1")
        store.add("notice", "job failed: exit 2")
        store.add("user", "try again")
        built = build(store, "Ada", model_window=8192)
        self.assertLess(len(built), len(store.messages()) + 1,
                        "the notice and the user line become one message")
        body = [m for m in built if m["role"] != "system"]
        self.assertEqual([m["role"] for m in body], ["assistant", "tool", "user"])
        self.assertIn("declined", body[1]["content"])
        self.assertIn("job failed: exit 2", body[2]["content"])
        self.assertIn("try again", body[2]["content"])
        self.assertNotIn("Tool outcomes:", body[2]["content"])

    def test_a_call_without_a_stored_result_is_answered_as_interrupted(self):
        """Should end no request on a tool call without a result, and leave the store alone."""
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        store = self._store([("user", "search")])
        store.add("bot", "", calls='[{"id": "c1", "type": "function", "function": {"name": "shell", "arguments": "{}"}},'
                                    ' {"id": "c2", "type": "function", "function": {"name": "shell", "arguments": "{}"}}]')
        store.add("tool", "done", call_id="c2")
        before = store.messages()
        for _ in range(2):
            body = [m for m in build(store, "Ada", model_window=8192) if m["role"] != "system"]
            self.assertEqual([m["role"] for m in body], ["user", "assistant", "tool", "tool"])
            self.assertEqual({m["tool_call_id"] for m in body[2:]}, {"c1", "c2"})
            self.assertIn("did not finish", next(m for m in body if m.get("tool_call_id") == "c1")["content"])
        self.assertEqual(store.messages(), before)


if __name__ == "__main__":
    unittest.main()
