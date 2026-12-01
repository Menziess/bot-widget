"""Phase 4: the Anthropic adapter and its cache marks, against a fake Messages API."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from harness.acp_client import AcpClient
from harness.agent.models import AnthropicMessages, from_environment
from tests.fake_anthropic import FakeAnthropic

TOOLS = [{"type": "function", "function": {"name": "read_file", "description": "Read a file.",
                                           "parameters": {"type": "object",
                                                          "properties": {"path": {"type": "string"}}}}}]


class CacheMarks(unittest.TestCase):
    def setUp(self):
        self.server = FakeAnthropic()
        self.addCleanup(self.server.close)
        self.model = AnthropicMessages("claude-test", "sk-test", self.server.base_url)

    def test_the_stable_prefix_carries_a_cache_mark_and_the_newest_turn_does_too(self):
        messages = [{"role": "system", "content": "You are Test."},
                    {"role": "user", "content": "Hallo"}]
        list(self.model.stream(messages, tools=TOOLS))
        body = self.server.requests[-1]
        self.assertEqual(body["system"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["messages"][-1]["content"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["tools"][0]["name"], "read_file", "tools go out in Anthropic's shape")
        self.assertEqual(body["tools"][0]["input_schema"]["type"], "object")

    def test_a_twenty_turn_replay_is_mostly_cached_after_the_first_turn(self):
        """The done-criterion for phase 4: the prefix is stable, so later turns read from cache."""
        messages = [{"role": "system", "content": "You are Test. Answer briefly."}]
        shares = []
        for turn in range(20):
            messages.append({"role": "user", "content": f"vraag {turn} " + "x" * 200})
            events = list(self.model.stream(messages))
            reply = "".join(value for kind, value in events if kind == "text")
            usage = next(dict(value) for kind, value in events if kind == "usage")
            messages.append({"role": "assistant", "content": reply.strip()})
            shares.append(usage["prompt_tokens_details"]["cached_tokens"] / usage["prompt_tokens"])
        self.assertEqual(shares[0], 0.0, "nothing is cached on the first turn")
        # From the third turn the history outweighs the new question and most of it is a cache read.
        self.assertTrue(all(share > 0.5 for share in shares[2:]),
                        f"the history is mostly cached: {shares}")
        self.assertGreater(shares[-1], 0.9, "by turn twenty only the new question is fresh")

    def test_a_tool_use_block_becomes_a_tool_call_event(self):
        self.server.replies = [{"text": "Even lezen. ",
                                "tool": {"name": "read_file", "input": {"path": "/tmp/x"}}}, {"text": "Klaar."}]
        events = list(self.model.stream([{"role": "user", "content": "Lees het"}]))
        calls = next(value for kind, value in events if kind == "tool_calls")
        self.assertEqual(calls[0]["function"]["name"], "read_file")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"path": "/tmp/x"})
        self.assertEqual("".join(value for kind, value in events if kind == "text"), "Even lezen. ")

    def test_a_tool_result_goes_back_as_a_tool_result_block(self):
        messages = [{"role": "user", "content": "Lees het"},
                    {"role": "assistant", "content": "",
                     "tool_calls": [{"id": "call-1", "type": "function",
                                     "function": {"name": "read_file", "arguments": "{\"path\": \"/tmp/x\"}"}}]},
                    {"role": "tool", "tool_call_id": "call-1", "content": "blauw"}]
        list(self.model.stream(messages))
        sent = self.server.requests[-1]["messages"]
        result = sent[-1]["content"][-1]
        self.assertEqual((result["type"], result["tool_use_id"], result["content"]),
                         ("tool_result", "call-1", "blauw"))
        self.assertIn("cache_control", result, "the newest block is the cache breakpoint")

    def test_the_environment_picks_the_anthropic_adapter(self):
        model = from_environment({"HARNESS_MODEL_PROVIDER": "anthropic", "HARNESS_MODEL_API_KEY": "sk-test",
                                  "HARNESS_MODEL_BASE_URL": self.server.base_url, "HARNESS_MODEL": "claude-test"})
        self.assertIsInstance(model, AnthropicMessages)
        self.assertEqual(model.model, "claude-test")


class PathScopedCacheControl(unittest.TestCase):
    """H9: context path-scoped cache control markers for the Anthropic adapter.

    The system block from build() is split into invariant and volatile parts.
    Only the invariant prefix (SYSTEM constant + runtime facts) carries
    cache_control; volatile blocks (workspace rules, summary, facts, skill,
    background extract, memories, tool results, reminders) must not, so a
    workspace rule change only evicts a small tail from the cache.
    """

    def setUp(self):
        self.server = FakeAnthropic()
        self.addCleanup(self.server.close)
        self.model = AnthropicMessages("claude-test", "sk-test", self.server.base_url)

    def _make_messages(self, *system_texts, user="Hallo"):
        """Helper: one invariant system block + zero or more volatile blocks."""
        messages = [{"role": "system", "content": "You are Test. Answer briefly."}]
        messages.extend({"role": "system", "content": t} for t in system_texts)
        messages.append({"role": "user", "content": user})
        return messages

    def test_only_first_system_block_has_cache_mark(self):
        """Only the first system block (the invariant SYSTEM constant) carries
        cache_control. Every subsequent system block is volatile and must not."""
        messages = self._make_messages(
            "# AGENTS.md\nWorkspace rules here.",
            "Earlier in this conversation:\nA summary.",
            "Facts to keep:\nCapital is Paris.",
        )
        list(self.model.stream(messages, tools=TOOLS))
        body = self.server.requests[-1]
        # First system block is the invariant prefix — must have cache_control.
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        # All other system blocks must NOT have cache_control.
        for i in range(1, len(body["system"])):
            self.assertNotIn("cache_control", body["system"][i],
                              f"system block {i} must not carry cache_control")
        # The last conversation message must still get cache_control.
        self.assertEqual(body["messages"][-1]["content"][-1]["cache_control"],
                         {"type": "ephemeral"})

    def test_single_volatile_block_has_no_cache_mark(self):
        """A single volatile system block (e.g. workspace rules) must not carry
        cache_control."""
        messages = self._make_messages("# AGENTS.md\nRules here.")
        list(self.model.stream(messages, tools=TOOLS))
        body = self.server.requests[-1]
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", body["system"][1])

    def test_two_builds_with_different_workspace_rules_share_cached_prefix(self):
        """Two requests with different workspace rules but the same SYSTEM:
        the first system block is identical and cacheable; the volatile block
        differs and must not carry cache_control."""
        messages_a = self._make_messages("# AGENTS.md\nRules set A.")
        messages_b = self._make_messages("# AGENTS.md\nRules set B — different text.")
        list(self.model.stream(messages_a, tools=TOOLS))
        body_a = self.server.requests[-1]
        list(self.model.stream(messages_b, tools=TOOLS))
        body_b = self.server.requests[-1]
        # First system block is identical → cacheable.
        self.assertEqual(body_a["system"][0], body_b["system"][0])
        # Volatile blocks differ → no cache_control on them.
        self.assertNotEqual(body_a["system"][1], body_b["system"][1])
        self.assertNotIn("cache_control", body_a["system"][1])
        self.assertNotIn("cache_control", body_b["system"][1])

    def test_summary_block_has_no_cache_mark(self):
        """Rolling summary is volatile and must not carry cache_control."""
        messages = self._make_messages("Earlier in this conversation:\nA summary text.")
        list(self.model.stream(messages, tools=TOOLS))
        body = self.server.requests[-1]
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", body["system"][1])

    def test_facts_block_has_no_cache_mark(self):
        """Stored facts go into a separate system block and must not be cached."""
        messages = self._make_messages("Facts to keep:\nCapital is Paris.")
        list(self.model.stream(messages, tools=TOOLS))
        body = self.server.requests[-1]
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", body["system"][1])

    def test_skill_block_has_no_cache_mark(self):
        """Skill text is volatile and must not carry cache_control."""
        messages = self._make_messages("Skill: run tests with pytest.")
        list(self.model.stream(messages, tools=TOOLS))
        body = self.server.requests[-1]
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", body["system"][1])

    def test_background_extract_has_no_cache_mark(self):
        """Background extract for older turns must not carry cache_control."""
        messages = self._make_messages("[BACKGROUND — earlier turns awaiting a rolling summary:\nold stuff\n]")
        list(self.model.stream(messages, tools=TOOLS))
        body = self.server.requests[-1]
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", body["system"][1])


class AgentTurn(unittest.IsolatedAsyncioTestCase):
    """The whole agent, not only the adapter: a turn through the Anthropic shape lands in usage.jsonl."""

    async def test_two_turns_log_the_cache_read_the_provider_reported(self):
        server = FakeAnthropic()
        self.addCleanup(server.close)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        client = AcpClient(sys.executable, "-m", "harness.agent", cwd=os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))),
            env={"HARNESS_BOT": "T", "HARNESS_MODEL_PROVIDER": "anthropic", "HARNESS_MODEL": "claude-test",
                 "HARNESS_MODEL_API_KEY": "sk-test", "HARNESS_MODEL_BASE_URL": server.base_url,
                 "HARNESS_AGENT_DIR": folder})
        async with client:
            await client.start()
            await client.prompt("Hallo")
            turn = await client.prompt("En nog eens, met wat meer woorden erbij")
        self.assertEqual(turn.stop_reason, "end_turn")
        usage = [json.loads(line) for line in Path(os.path.join(folder, "usage.jsonl")).read_text().splitlines()]
        self.assertEqual(len(usage), 2)
        self.assertGreater(usage[-1]["cached_tokens"], 0, "the second turn reads the cached prefix")
        self.assertGreater(usage[-1]["input_tokens"], usage[-1]["cached_tokens"])


if __name__ == "__main__":
    unittest.main()
