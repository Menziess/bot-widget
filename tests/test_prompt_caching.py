"""Tests for the per-message cache flag on the OpenAI-compatible path.

context.build() marks the stable prefix (system text, facts, kept conversation) with
``cache: True``; the per-turn tail (reminder, newest tool results) carries no flag, so a
reminder change only touches the unmarked tail. The adapter coalesces the system messages
on the wire and carries the flag on the merged message only when every merged system text
was a stable prefix.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent import context
from harness.agent.models import ChatCompletions
from harness.agent.store import SessionStore


class CacheFlag(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.store = SessionStore(folder)
        self.addCleanup(self.store.close)
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        self.model = ChatCompletions("http://127.0.0.1:9/v1", "test-model")

    def _build(self):
        return context.build(self.store, "Ada", model_window=8192)

    def _body(self, built):
        return json.loads(self.model._request(built, stream=False).data)

    def test_the_first_n_messages_carry_the_flag_and_the_tail_does_not(self):
        """Should mark every message of the stable prefix and leave the per-turn tail unmarked."""
        self.store.add("user", "hi")
        self.store.add("bot", "hello")
        self.store.set("reminder", "Stay in the workspace.")
        built = self._build()
        # The reminder is the per-turn tail; everything before it is the stable prefix.
        tail = [index for index, message in enumerate(built)
                if "Stay in the workspace." in message["content"]]
        self.assertEqual(len(tail), 1, "the reminder is one message in the tail")
        n = tail[0]
        self.assertGreater(n, 0, "there must be a stable prefix to mark")
        for index, message in enumerate(built):
            self.assertEqual(bool(message.get("cache")), index < n,
                             f"message {index} carries the wrong cache flag")

    def test_a_reminder_change_only_touches_the_tail(self):
        """Should keep the marked prefix identical between turns when only the reminder changes."""
        self.store.add("user", "hi")
        self.store.add("bot", "hello")
        self.store.set("reminder", "First.")
        a = self._build()
        self.store.set("reminder", "Second.")
        b = self._build()
        n = len(a) - 1  # the reminder is the last message
        self.assertGreater(n, 0)
        self.assertEqual(a[:n], b[:n], "the marked prefix must be identical between turns")
        self.assertNotEqual(a[-1], b[-1], "only the tail may change")
        self.assertNotIn("cache", a[-1], "the per-turn tail is not cacheable")

    def test_the_wire_keeps_the_flag_on_a_clean_prefix(self):
        """Should carry the flag through the request body when the turn has no per-turn tail."""
        self.store.add("user", "hi")
        self.store.add("bot", "hello")
        body = self._body(self._build())
        self.assertTrue(all(message.get("cache") is True for message in body["messages"]),
                        "every message of a turn without a per-turn tail is a cacheable prefix")

    def test_the_wire_merges_system_and_drops_the_flag_when_the_tail_is_present(self):
        """Should not mark the merged system message once per-turn system text joins it."""
        self.store.add("user", "hi")
        self.store.add("bot", "hello")
        self.store.set("reminder", "Stay in the workspace.")
        body = self._body(self._build())
        self.assertIn("Stay in the workspace.", body["messages"][0]["content"])
        self.assertNotIn("cache", body["messages"][0],
                         "the merged system message carries per-turn text: not cacheable")
        self.assertTrue(all(message.get("cache") is True for message in body["messages"][1:]),
                        "the conversation stays marked")


if __name__ == "__main__":
    unittest.main()
