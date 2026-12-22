"""Tests for the Anthropic adapter's request body: cache marks on the tool definitions.

Anthropic caches only what a request marks, and tool definitions are identical on every turn, so
the adapter marks them: one mark on the last tool caches the whole tools array (Anthropic's shape).
"""

import json
import unittest
import urllib.error
from io import BytesIO
from unittest import mock

from harness.agent.models import AnthropicMessages, ChatCompletions, _nearest_effort
from tests.fake_anthropic import FakeAnthropic

# Tool definitions like the agent sends: identical across turns, worth caching.
TOOLS = [{"type": "function",
          "function": {"name": name, "description": description,
                       "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}
          for name, description in (("read_file", "Read a file from the workspace."),
                                    ("write_file", "Write a file in the workspace, after asking."),
                                    ("search", "Search the workspace for a pattern."))]


class ReasoningEffort(unittest.TestCase):
    def test_should_ask_for_the_nearest_level_the_server_takes(self):
        refusal = '{"message":"reasoning_effort \\"medium\\" is not supported, supported levels: low, high, xhigh","type":"x"}'
        for wanted, taken in (("medium", "low"), ("max", "xhigh"), ("minimal", "low")):
            with self.subTest(wanted=wanted):
                self.assertEqual(_nearest_effort(wanted, refusal), taken)
        self.assertEqual(_nearest_effort("medium", "reasoning_effort is unknown"), "")


class ModelLoading(unittest.TestCase):
    def test_should_tell_a_loading_model_from_a_loaded_one(self):
        def refused(code, body):
            return urllib.error.HTTPError("u", code, "no", {}, BytesIO(body))

        model = ChatCompletions("http://127.0.0.1:1/v1", "local")
        for answer, loading in ((BytesIO(b'{"is_sleeping": true}'), True), (BytesIO(b'{"is_sleeping": false}'), False),
                                (BytesIO(b"<html>"), False), (TimeoutError(), True),
                                (urllib.error.URLError(ConnectionRefusedError()), False),
                                (refused(503, b"Loading model"), True), (refused(400, b"model is not loaded"), True),
                                (refused(404, b"Not Found"), False)):
            with self.subTest(answer=answer), mock.patch("harness.agent.models.open_url", side_effect=[answer]):
                self.assertIs(model.loading(), loading)


class ToolCacheMarks(unittest.TestCase):
    def test_the_tools_carry_a_cache_mark(self):
        """Should mark the tool definitions for caching, in Anthropic's shape."""
        model = AnthropicMessages("claude-test", "sk-test")
        body = model._body([{"role": "system", "content": "You are Test."},
                            {"role": "user", "content": "Hello"}], stream=False, tools=TOOLS)
        self.assertEqual(body["tools"][-1]["cache_control"], {"type": "ephemeral"},
                         "one mark on the last tool caches the whole tools array")
        self.assertEqual(body["tools"][0]["name"], "read_file", "the tool shape is unchanged")
        self.assertEqual(body["tools"][0]["input_schema"]["type"], "object")

    def test_the_second_turn_reads_the_tools_from_cache(self):
        """Should read the tool definitions back from cache on the second consecutive turn."""
        server = FakeAnthropic()
        self.addCleanup(server.close)
        model = AnthropicMessages("claude-test", "sk-test", server.base_url)
        messages = [{"role": "system", "content": "You are Test. Answer briefly."}]
        cached = []
        for turn in range(2):
            messages.append({"role": "user", "content": f"question {turn}"})
            events = list(model.stream(messages, tools=TOOLS))
            usage = next(dict(value) for kind, value in events if kind == "usage")
            cached.append(usage["prompt_tokens_details"]["cached_tokens"])
            messages.append({"role": "assistant", "content": "Hello."})
        self.assertEqual(cached[0], 0, "nothing is cached on the first turn")
        tools_chars = len(json.dumps(server.requests[1]["tools"], sort_keys=True))
        self.assertGreater(cached[1], tools_chars // 4,
                           "the second turn reads the tool definitions back from cache")


if __name__ == "__main__":
    unittest.main()
