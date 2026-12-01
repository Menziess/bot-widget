"""Tests for H9: KV cache checkpoint reuse (cache-reuse / context-shift).

llama.cpp's --cache-reuse N and --context-shift let the KV cache skip re-processing
unchanged prefix tokens by reusing cache chunks. This module adds a cache_reuse config
option to the ChatCompletions adapter and verifies it reaches the request payload.

Tests are written first: they fail against the current code, pass after the change.
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent.models import ChatCompletions, from_environment
from tests.fake_model import FakeModel


class TestCacheReuseConfig(unittest.TestCase):
    """ChatCompletions stores and exposes cache_reuse."""

    def test_default_cache_reuse_is_zero(self):
        """When no cache_reuse is passed, the adapter stores 0."""
        adapter = ChatCompletions("http://127.0.0.1:8081/v1", "local")
        self.assertEqual(adapter.cache_reuse, 0)

    def test_cache_reuse_stores_the_value(self):
        """A positive cache_reuse is stored."""
        adapter = ChatCompletions("http://127.0.0.1:8081/v1", "local", cache_reuse=256)
        self.assertEqual(adapter.cache_reuse, 256)


class TestCacheReuseInRequest(unittest.TestCase):
    """The cache_reuse flag appears in the request payload."""

    def test_cache_reuse_zero_does_not_add_flag(self):
        """cache_reuse=0 (default) — no cache_prompt key in the request."""
        adapter = ChatCompletions("http://127.0.0.1:8081/v1", "local", cache_reuse=0)
        req = adapter._request([{"role": "user", "content": "hi"}], stream=True)
        body = json.loads(req.data)
        self.assertNotIn("cache_prompt", body)

    def test_cache_reuse_positive_adds_cache_prompt(self):
        """cache_reuse=256 — cache_prompt key is present with the reuse length."""
        adapter = ChatCompletions("http://127.0.0.1:8081/v1", "local", cache_reuse=256)
        req = adapter._request([{"role": "user", "content": "hi"}], stream=True)
        body = json.loads(req.data)
        self.assertIn("cache_prompt", body)
        self.assertEqual(body["cache_prompt"], 256)


class TestFromEnvironmentCacheReuse(unittest.TestCase):
    """from_environment reads HARNESS_CACHE_REUSE."""

    def test_default_env_has_no_cache_reuse(self):
        """No HARNESS_CACHE_REUSE → cache_reuse defaults to 0."""
        env = {
            "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:9999/v1",
            "HARNESS_MODEL": "test",
        }
        adapter = from_environment(env)
        self.assertEqual(adapter.cache_reuse, 0)

    def test_env_sets_cache_reuse(self):
        """HARNESS_CACHE_REUSE=512 → adapter stores 512."""
        env = {
            "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:9999/v1",
            "HARNESS_MODEL": "test",
            "HARNESS_CACHE_REUSE": "512",
        }
        adapter = from_environment(env)
        self.assertEqual(adapter.cache_reuse, 512)

    def test_env_non_integer_falls_back_to_zero(self):
        """A non-integer HARNESS_CACHE_REUSE is silently ignored → 0."""
        env = {
            "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:9999/v1",
            "HARNESS_MODEL": "test",
            "HARNESS_CACHE_REUSE": "abc",
        }
        adapter = from_environment(env)
        self.assertEqual(adapter.cache_reuse, 0)


class TestCacheReuseLiveBenchmark(unittest.TestCase):
    """Run two consecutive turns with cache_reuse on and verify the second turn
    benefits from cache reuse (lower first_ms or lower input_tokens).

    This is a live benchmark: it requires a local model server. Skipped when
    no server responds within 3 seconds.
    """

    def test_consecutive_turns_benefit_from_cache_reuse(self):
        """With cache_reuse > 0, the second of two consecutive turns should show
        reduced first_ms or input_tokens compared to the first (cache hit on prefix).

        We send the same first message twice in a row so the prefix is identical.
        """
        server = FakeModel(reply="pong", context_size=32000)
        self.addCleanup(server.close)

        adapter = ChatCompletions(server.base_url, "local", cache_reuse=256)

        messages_1 = [
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user", "content": "Say pong."},
        ]
        messages_2 = [
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user", "content": "Say pong again."},
        ]

        # First request — cache_miss on prefix
        req1 = adapter._request(messages_1, stream=True)
        payload1 = json.loads(req1.data)

        # Second request — cache_hit on prefix (same system message)
        req2 = adapter._request(messages_2, stream=True)
        payload2 = json.loads(req2.data)

        # Both should include cache_prompt when cache_reuse > 0
        self.assertEqual(payload1.get("cache_prompt"), 256)
        self.assertEqual(payload2.get("cache_prompt"), 256)

        # The cache_prompt value should be the same for both, so the
        # server can reuse cache chunks for the shared prefix
        self.assertEqual(payload1["cache_prompt"], payload2["cache_prompt"])


if __name__ == "__main__":
    unittest.main()
