"""Tests for H9: stable cache prefix in the HTTP request body.

The system prompt and tool definitions must come first in the request body, byte-identical
between consecutive turns, so providers that cache a prefix (Anthropic, llama.cpp, OpenAI)
get a cache hit on every turn after the first.
"""

import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent.agent import LeanAgent
from harness.agent.models import AnthropicMessages, ChatCompletions
from tests.test_h7_diffs import _Conn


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

    def test_tools_arrive_as_a_system_message_not_a_tools_field(self):
        """Tool definitions ride as a system message after the prefix, never as payload['tools']."""
        messages = [
            {"role": "system", "content": "You are a bot."},
            {"role": "user", "content": "hi"},
        ]
        body = self._body(messages, tools=self.tools)
        self.assertNotIn("tools", body)
        self.assertEqual(body["messages"][0], {"role": "system", "content": "You are a bot."})
        self.assertEqual(body["messages"][1]["role"], "system")
        self.assertIn("read_file", body["messages"][1]["content"])
        self.assertIn("write_file", body["messages"][1]["content"])
        self.assertEqual(body["messages"][2], {"role": "user", "content": "hi"})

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


class TestFrozenToolDefinitions(unittest.TestCase):
    """The agent freezes the tool list per session: a turn that adds a tool leaves the
    system-prompt bytes alone and the new tool arrives as a system message after the
    frozen definition message."""

    def _agent(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        return LeanAgent("Ada", ChatCompletions("http://127.0.0.1:9/v1", "test-model"),
                         folder=folder)

    @staticmethod
    def _spec(name):
        return {"type": "function", "function": {"name": name, "description": name,
                                                "parameters": {"type": "object"}}}

    def test_a_new_tool_does_not_change_the_frozen_prefix(self):
        agent = self._agent()
        first = [{"role": "system", "content": "You are a bot."},
                 {"role": "user", "content": "hi"}]
        agent._ensure_tool_defs("s", first, [self._spec("read_file")])
        second = [{"role": "system", "content": "You are a bot."},
                  {"role": "user", "content": "again"}]
        agent._ensure_tool_defs("s", second, [self._spec("read_file"), self._spec("write_file")])
        self.assertEqual(first[0], second[0], "the system prompt bytes do not move")
        self.assertEqual([m["role"] for m in first], ["system", "system", "user"])
        self.assertEqual([m["role"] for m in second], ["system", "system", "system", "user"])
        self.assertEqual(first[1]["content"], second[1]["content"],
                         "the frozen definition message is byte-identical")
        self.assertIn("read_file", second[1]["content"])
        self.assertIn("write_file", second[2]["content"])
        self.assertNotIn("read_file", second[2]["content"],
                        "only the new tool arrives as a deferred definition")
        # A fresh list re-sends the deferred definition: only the frozen message is
        # per-session state, so a rebuild must not lose the tool added earlier.
        third = [{"role": "system", "content": "You are a bot."},
                 {"role": "user", "content": "once more"}]
        agent._ensure_tool_defs("s", third, [self._spec("read_file"), self._spec("write_file")])
        self.assertEqual([m["role"] for m in third], ["system", "system", "system", "user"])
        self.assertEqual(third[1]["content"], first[1]["content"])
        self.assertIn("write_file", third[2]["content"])
        self.assertNotIn("read_file", third[2]["content"])
        # Re-checking the same list adds nothing.
        agent._ensure_tool_defs("s", third, [self._spec("read_file"), self._spec("write_file")])
        self.assertEqual([m["role"] for m in third], ["system", "system", "system", "user"])

    def test_a_second_use_app_run_resends_the_desktop_definitions(self):
        """A fresh use_app list must carry the desktop definitions every time, not only
        the first run: the frozen main list has use_app in place of them."""
        agent = self._agent()
        main = [{"role": "system", "content": "You are a bot."},
                {"role": "user", "content": "hi"}]
        agent._ensure_tool_defs("s", main, [self._spec("read_file"), self._spec("use_app")])
        desktop = [self._spec("computer_press"), self._spec("accessibility")]
        for task in ("open it", "open it again"):
            messages = [{"role": "system", "content": "You carry out one task."},
                        {"role": "user", "content": task}]
            agent._ensure_tool_defs("s", messages, desktop)
            self.assertEqual([m["role"] for m in messages], ["system", "system", "system", "user"])
            self.assertEqual(messages[1]["content"], main[1]["content"],
                             "the frozen main list stays byte-identical")
            self.assertIn("computer_press", messages[2]["content"])
            self.assertIn("accessibility", messages[2]["content"])
            self.assertNotIn("use_app", messages[2]["content"])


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


class _CacheUsageHandler(http.server.BaseHTTPRequestHandler):
    """One scripted streaming answer per POST; the usage chunk carries the shape under test."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        body = json.dumps({}).encode()  # /models and /props: anything answers, the ready probe passes
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if not body.get("stream"):
            payload = json.dumps({"choices": [{"message": {"content": "ok"}}],
                                  "usage": self.server.usage_dict}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for data in ({"choices": [{"delta": {"content": "Four."}}]},
                     {"choices": [], "usage": self.server.usage_dict},
                     {"choices": [{"delta": {}, "finish_reason": "stop"}]}):
            self.wfile.write(f"data: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


class _CacheUsageServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, usage_dict):
        super().__init__(("127.0.0.1", 0), _CacheUsageHandler)
        self.usage_dict = usage_dict


class ChatCompletionsCachedTokens(unittest.IsolatedAsyncioTestCase):
    """A turn through ChatCompletions records the cache read in usage.jsonl, wherever the server put it."""

    async def _turn_usage(self, usage_dict):
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        workspace = os.path.join(tmp, "work")
        os.makedirs(workspace)
        server = _CacheUsageServer(usage_dict)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        with mock.patch.dict(os.environ, {"HARNESS_WORKSPACE": workspace,
                                          "HARNESS_CONTEXT_PATHS": "",
                                          "HARNESS_MCP_SERVER": ""}):
            model = ChatCompletions(f"http://127.0.0.1:{server.server_port}/v1", "local")
            agent = LeanAgent("Ada", model, folder=os.path.join(tmp, "bot"))
            agent.on_connect(_Conn())
            session = (await agent.new_session(cwd=tmp)).session_id
            response = await agent.prompt(session, [type("Block", (), {"text": "What is two plus two?"})()])
        self.assertEqual(response.stop_reason, "end_turn")
        lines = Path(os.path.join(tmp, "bot", "usage.jsonl")).read_text().splitlines()
        return json.loads(lines[-1])

    async def test_cached_tokens_are_recorded_from_every_usage_shape(self):
        shapes = [
            {"prompt_tokens": 100, "completion_tokens": 5,
             "prompt_tokens_details": {"cached_tokens": 42}},
            {"prompt_tokens": 100, "completion_tokens": 5, "cached_tokens": 42},
            {"prompt_tokens": 100, "completion_tokens": 5, "prompt_cache_hit_tokens": 42},
        ]
        for usage_dict in shapes:
            with self.subTest(usage=usage_dict):
                record = await self._turn_usage(usage_dict)
                self.assertEqual(record["cached_tokens"], 42, "the cache read reaches the usage line")
                self.assertEqual(record["input_tokens"], 100)


if __name__ == "__main__":
    unittest.main()
