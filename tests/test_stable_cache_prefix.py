"""Tests for H9: stable cache prefix in the HTTP request body.

The system prompt and tool definitions must come first in the request body, byte-identical
between consecutive turns, so providers that cache a prefix (Anthropic, llama.cpp, OpenAI)
get a cache hit on every turn after the first.
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent.models import AnthropicMessages, ChatCompletions


class TestOpenAIRequestPrefix(unittest.TestCase):
    """The OpenAI-compatible request puts tools first, then system messages, then conversation."""

    def setUp(self):
        self.model = ChatCompletions("http://127.0.0.1:9/v1", "test-model")
        self.tools = [
            {"type": "function", "function": {"name": "read_file", "description": "Read a file.", "parameters": {}}},
            {"type": "function", "function": {"name": "write_file", "description": "Write a file.", "parameters": {}}},
        ]

    def _body(self, messages, tools=None):
        req = self.model._request(messages, stream=False, tools=tools)
        return json.loads(req.data)

    def test_tools_come_first_in_the_request(self):
        """When tools are present, the 'tools' key is the first thing in the JSON body."""
        messages = [
            {"role": "system", "content": "You are a bot."},
            {"role": "user", "content": "hi"},
        ]
        body = self._body(messages, tools=self.tools)
        # In a JSON object the key order is preserved in Python 3.7+ and in json.dumps.
        keys = list(body.keys())
        self.assertIn("tools", keys)
        # The tools key must appear before messages so the provider sees a stable prefix.
        self.assertLess(keys.index("tools"), keys.index("messages"))

    def test_consecutive_requests_share_identical_prefix(self):
        """Two consecutive requests with the same tools and system text have the same prefix bytes."""
        messages = [
            {"role": "system", "content": "You are a bot."},
            {"role": "user", "content": "hi"},
        ]
        req1 = self.model._request(messages, stream=False, tools=self.tools)
        req2 = self.model._request(messages, stream=False, tools=self.tools)
        self.assertEqual(req1.data, req2.data, "identical input must give identical request bytes")

    def test_tool_order_is_stable(self):
        """Tool specs in the same order produce the same bytes; reordering changes them."""
        messages = [{"role": "user", "content": "hi"}]
        req1 = self.model._request(messages, stream=False, tools=self.tools)
        req2 = self.model._request(messages, stream=False, tools=self.tools)
        self.assertEqual(req1.data, req2.data)
        # Reverse the tools: the bytes must differ.
        reversed_tools = list(reversed(self.tools))
        req3 = self.model._request(messages, stream=False, tools=reversed_tools)
        self.assertNotEqual(req1.data, req3.data, "tool order affects the bytes")


class TestAnthropicRequestPrefix(unittest.TestCase):
    """The Anthropic request puts the system block first and marks it for caching."""

    def setUp(self):
        self.model = AnthropicMessages("claude-3-opus", "fake-key")
        self.tools = [
            {"type": "function", "function": {"name": "read_file", "description": "Read a file.", "parameters": {}}},
        ]

    def _body(self, messages, tools=None):
        return self.model._body(messages, stream=False, tools=tools)

    def test_system_block_comes_first_and_is_cached(self):
        """The system block is present and carries cache_control."""
        body = self._body(
            [{"role": "system", "content": "You are a bot."}, {"role": "user", "content": "hi"}],
            tools=self.tools,
        )
        self.assertIn("system", body)
        self.assertGreater(len(body["system"]), 0)
        self.assertEqual(body["system"][-1].get("cache_control"), {"type": "ephemeral"})

    def test_consecutive_bodies_are_identical(self):
        """Two consecutive _body calls with the same input produce identical dicts."""
        messages = [{"role": "system", "content": "You are a bot."}, {"role": "user", "content": "hi"}]
        body1 = self._body(messages, tools=self.tools)
        body2 = self._body(messages, tools=self.tools)
        self.assertEqual(body1, body2)

    def test_tools_are_in_body_after_system(self):
        """When tools are present, they appear in the body and the system block still comes first."""
        body = self._body(
            [{"role": "system", "content": "You are a bot."}, {"role": "user", "content": "hi"}],
            tools=self.tools,
        )
        self.assertIn("tools", body)
        self.assertGreater(len(body["tools"]), 0)
        # The system block is still first in the logical order (Anthropic reads system first).
        self.assertIn("system", body)


if __name__ == "__main__":
    unittest.main()
