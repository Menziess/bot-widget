"""Tests for the Anthropic adapter's request body: cache marks on the tool definitions.

Anthropic caches only what a request marks, and tool definitions are identical on every turn, so
the adapter marks them: one mark on the last tool caches the whole tools array (Anthropic's shape).
"""

import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from io import BytesIO
from unittest import mock

from harness.agent import context
from harness.agent.models import AnthropicMessages, ChatCompletions, _nearest_effort
from harness.agent.store import SessionStore
from tests.fake_anthropic import FakeAnthropic
from tests.fake_model import FakeModel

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


class CacheAwareBuild(unittest.TestCase):
    """build(cached=True) marks the stable prefix; the adapters turn that into a request mark."""

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.store = SessionStore(folder)
        self.addCleanup(self.store.close)
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        self.store.add("user", "hi")
        self.store.add("bot", "hello")
        self.chat = ChatCompletions("http://127.0.0.1:9/v1", "test-model")
        self.anthropic = AnthropicMessages("claude-test", "sk-test")

    def _build(self, cached=True):
        return context.build(self.store, "Ada", model_window=8192, cached=cached)

    def test_two_cached_builds_share_a_byte_identical_prefix_and_mark_the_payloads(self):
        first, second = self._build(), self._build()
        self.assertEqual(first, second, "consecutive builds must be byte-identical")
        self.assertTrue(any(message.get("cache") is True for message in first),
                        "the stable prefix is cache-marked")
        chat_first = json.loads(self.chat._request(first, stream=False).data)
        chat_second = json.loads(self.chat._request(second, stream=False).data)
        self.assertIs(chat_first["prompt_caching"], True, "the OpenAI-compatible payload asks for caching")
        self.assertEqual(chat_first, chat_second, "the two request payloads must be identical")
        body = self.anthropic._body(first, stream=False, tools=None)
        self.assertEqual(body["system"][-1].get("cache_control"), {"type": "ephemeral"},
                         "the Anthropic system block carries the cache mark")

    def test_two_cached_builds_share_a_cache_hit(self):
        """Should read the stable prefix back from cache on the second consecutive turn."""
        server = FakeAnthropic()
        self.addCleanup(server.close)
        model = AnthropicMessages("claude-test", "sk-test", server.base_url)
        hits = []
        for _ in range(2):
            events = list(model.stream(self._build()))
            hits.append(next(dict(value) for kind, value in events if kind == "usage")
                        ["prompt_tokens_details"]["cached_tokens"])
        self.assertEqual(hits[0], 0, "nothing is cached on the first build")
        self.assertGreater(hits[1], 0, "the second build reads the marked prefix back from cache")

    def test_cached_false_marks_nothing(self):
        built = self._build(cached=False)
        self.assertFalse(any(message.get("cache") is True for message in built))
        self.assertNotIn("prompt_caching", json.loads(self.chat._request(built, stream=False).data))
        body = self.anthropic._body(built, stream=False, tools=None)
        self.assertFalse(any(block.get("cache_control") for block in body["system"]),
                         "no system block is marked when cached=False")


class SharedRequestBuilder(unittest.TestCase):
    """One builder, two transports: a fake Chat Completions server and a fake Anthropic
    server capture the same messages, and the payloads must agree on tool order, cache
    marks and tool_choice. Chat coalesces the system messages; Anthropic keeps one
    block per system message, so a volatile block can stay unmarked beside a stable
    one — the builder decides both, each adapter renders its own shape."""

    def _capture(self, messages, tools=TOOLS, tool="read_file"):
        chat_server, anthropic_server = FakeModel(), FakeAnthropic()
        self.addCleanup(chat_server.close)
        self.addCleanup(anthropic_server.close)
        list(ChatCompletions(chat_server.base_url, "fake-model").stream(messages, tools=tools, tool=tool))
        list(AnthropicMessages("claude-test", "sk-test", anthropic_server.base_url).stream(
            messages, tools=tools, tool=tool))
        return chat_server.requests[-1], anthropic_server.requests[-1]

    def test_both_adapters_keep_tool_order_and_mark_the_system(self):
        messages = [{"role": "system", "content": "You are Test.", "cache": True},
                    {"role": "system", "content": "Stable rules.", "cache": True},
                    {"role": "user", "content": "Hello"}]
        chat, anthropic = self._capture(messages)
        self.assertEqual(chat["messages"][0]["content"], "You are Test.\n\nStable rules.",
                         "Chat coalesces the system messages into one leading message")
        self.assertEqual(anthropic["system"],
                         [{"type": "text", "text": "You are Test.", "cache_control": {"type": "ephemeral"}},
                          {"type": "text", "text": "Stable rules.", "cache_control": {"type": "ephemeral"}}],
                         "Anthropic keeps one block per system message, each marked")
        self.assertEqual([spec["function"]["name"] for spec in chat["tools"]],
                         [tool["name"] for tool in anthropic["tools"]], "same tool order on both wires")
        self.assertEqual(chat["tool_choice"], {"type": "function", "function": {"name": "read_file"}})
        self.assertEqual(anthropic["tool_choice"], {"type": "tool", "name": "read_file"})

    def test_a_volatile_system_block_unmarks_only_itself_on_both_wires(self):
        messages = [{"role": "system", "content": "You are Test.", "cache": True},
                    {"role": "system", "content": "Volatile.", "cache": False},
                    {"role": "user", "content": "Hello"}]
        chat, anthropic = self._capture(messages)
        self.assertEqual(chat["messages"][0]["content"], "You are Test.\n\nVolatile.")
        self.assertNotIn("prompt_caching", chat,
                         "Chat's merged message loses the flag when volatile text joins it")
        self.assertEqual(anthropic["system"],
                         [{"type": "text", "text": "You are Test.", "cache_control": {"type": "ephemeral"}},
                          {"type": "text", "text": "Volatile."}],
                         "the stable block stays marked; the volatile one does not")

    def test_a_stable_prefix_marks_on_both_wires(self):
        messages = [{"role": "system", "content": "You are Test.", "cache": True},
                    {"role": "user", "content": "Hello"}]
        chat, anthropic = self._capture(messages)
        self.assertIs(chat["prompt_caching"], True)
        self.assertEqual(anthropic["system"][-1]["cache_control"], {"type": "ephemeral"})

    def test_tool_choice_needs_tools_on_both_wires(self):
        messages = [{"role": "user", "content": "Hello"}]
        chat, anthropic = self._capture(messages, tools=None, tool="read_file")
        self.assertNotIn("tool_choice", chat)
        self.assertNotIn("tool_choice", anthropic)

    def test_tool_choice_none_renders_in_each_wire_shape(self):
        messages = [{"role": "user", "content": "Hello"}]
        chat, anthropic = self._capture(messages, tool="none")
        self.assertEqual(chat["tool_choice"], "none")
        self.assertEqual(anthropic["tool_choice"], {"type": "none"})
        # Chat forbids tools even without a tools array; Anthropic drops it there.
        chat, anthropic = self._capture(messages, tools=None, tool="none")
        self.assertEqual(chat["tool_choice"], "none")
        self.assertNotIn("tool_choice", anthropic)


if __name__ == "__main__":
    unittest.main()
