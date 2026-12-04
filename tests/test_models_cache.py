"""Cache-aware turn tagging for the Chat Completions adapter.

The ChatCompletions adapter adds a ``continuous_prompt_cache_key`` to every request
when there is a system message.  The key is a stable SHA-256 hash of the coalesced
system content (the bot identity, runtime facts, workspace rules — everything that
stays byte-identical between turns).  Two consecutive requests with the same prefix
return the same key and the mock server reports cache reads when it sees the same
key again.
"""

import hashlib
import json
import unittest

from harness.agent.models import ChatCompletions
from tests.fake_chat_cache import FakeChatCache


class CacheKeyConsistency(unittest.TestCase):
    """Two consecutive requests with an unchanged prefix return the same cache key."""

    def setUp(self):
        self.server = FakeChatCache()
        self.addCleanup(self.server.close)

    def test_same_system_content_yields_the_same_cache_key(self):
        model = ChatCompletions(self.server.base_url, "fake-model")
        messages = [{"role": "system", "content": "You are a bot."},
                    {"role": "user", "content": "hello"}]
        req1 = model._request(messages, stream=False)
        body1 = json.loads(req1.data)
        messages.append({"role": "assistant", "content": "hi"})
        messages.append({"role": "user", "content": "again"})
        req2 = model._request(messages, stream=False)
        body2 = json.loads(req2.data)
        self.assertIsNotNone(body1.get("continuous_prompt_cache_key"),
                             "a request with a system message carries a cache key")
        self.assertEqual(body1.get("continuous_prompt_cache_key"),
                         body2.get("continuous_prompt_cache_key"),
                         "same prefix -> same cache key")

    def test_different_system_content_yields_a_different_cache_key(self):
        model1 = ChatCompletions(self.server.base_url, "fake-model")
        model2 = ChatCompletions(self.server.base_url, "fake-model")
        messages_a = [{"role": "system", "content": "You are Bot A."},
                      {"role": "user", "content": "hello"}]
        messages_b = [{"role": "system", "content": "You are Bot B."},
                      {"role": "user", "content": "hello"}]
        body_a = json.loads(model1._request(messages_a, stream=False).data)
        body_b = json.loads(model2._request(messages_b, stream=False).data)
        self.assertIsNotNone(body_a.get("continuous_prompt_cache_key"))
        self.assertIsNotNone(body_b.get("continuous_prompt_cache_key"))
        self.assertNotEqual(body_a.get("continuous_prompt_cache_key"),
                            body_b.get("continuous_prompt_cache_key"),
                            "different prefix -> different cache key")

    def test_request_without_system_message_has_no_cache_key(self):
        model = ChatCompletions(self.server.base_url, "fake-model")
        messages = [{"role": "user", "content": "hello"}]
        req = model._request(messages, stream=False)
        body = json.loads(req.data)
        self.assertNotIn("continuous_prompt_cache_key", body,
                          "no system message -> no cache key")


class MockServerCacheReads(unittest.TestCase):
    """The mock server reports cache reads > 0 when a cache key matches."""

    def setUp(self):
        self.server = FakeChatCache()
        self.addCleanup(self.server.close)

    def test_first_request_has_no_cache_read(self):
        model = ChatCompletions(self.server.base_url, "fake-model")
        messages = [{"role": "system", "content": "You are a bot."},
                    {"role": "user", "content": "hello"}]
        events = list(model.stream(messages))
        usage = next(dict(value) for kind, value in events if kind == "usage")
        self.assertEqual(usage.get("cached_prompt_tokens", 0), 0,
                         "the first request has no cache read")

    def test_second_request_with_same_key_reports_cache_reads(self):
        model = ChatCompletions(self.server.base_url, "fake-model")
        messages = [{"role": "system", "content": "You are a bot."},
                    {"role": "user", "content": "hello"}]
        # First request: prime the cache.
        list(model.stream(messages))
        messages.append({"role": "assistant", "content": "hi"})
        messages.append({"role": "user", "content": "again"})
        # Second request: same prefix -> same key -> cache hit.
        events = list(model.stream(messages))
        usage = next(dict(value) for kind, value in events if kind == "usage")
        self.assertGreater(usage.get("cached_prompt_tokens", 0), 0,
                           "the second request reads from cache")


class AnthropicAdapterAlsoGetsCacheKey(unittest.TestCase):
    """The ChatCompletions path includes a cache_key derived from the system message."""

    def setUp(self):
        self.server = FakeChatCache()
        self.addCleanup(self.server.close)

    def test_chat_completions_path_includes_cache_key(self):
        model = ChatCompletions(self.server.base_url, "fake-model")
        messages = [{"role": "system", "content": "You are a bot."},
                    {"role": "user", "content": "hello"}]
        req = model._request(messages, stream=False)
        body = json.loads(req.data)
        self.assertIn("continuous_prompt_cache_key", body)
        # The key is a deterministic hash of the system content.
        expected_key = hashlib.sha256(b"You are a bot.").hexdigest()
        self.assertEqual(body["continuous_prompt_cache_key"], expected_key)


if __name__ == "__main__":
    unittest.main()
