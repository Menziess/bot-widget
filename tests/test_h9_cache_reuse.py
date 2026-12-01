"""H9: KV cache checkpoint reuse (cache-reuse / context-shift).

A ``HARNESS_CACHE_REUSE`` env var sets ``cache_reuse`` on the adapter; when set,
the Chat Completions request body carries ``"cache_reuse": N`` so llama.cpp (v1.70+)
reuses KV cache chunks for unchanged prefix tokens.

Test: the flag reaches the request body (unit test); a live benchmark task compares
two consecutive turns with and without cache_reuse to show the effect on first_ms
and input_tokens.
"""

import json
import os
import unittest

from tests.fake_model import FakeModel

from harness.agent.models import ChatCompletions, from_environment


class CacheReuseUnit(unittest.TestCase):
    """The cache_reuse flag is passed through the request body."""

    def test_without_cache_reuse_no_flag_in_request(self):
        """When cache_reuse is not set, the request body has no cache_reuse key."""
        server = FakeModel("ok")
        try:
            model = ChatCompletions(server.base_url, "fake")
            request = model._request([{"role": "user", "content": "Hi"}], stream=False)
            body = json.loads(request.data)
            self.assertNotIn("cache_reuse", body)
        finally:
            server.close()

    def test_with_cache_reuse_flag_in_request(self):
        """When cache_reuse=256 is set, the request body carries cache_reuse: 256."""
        server = FakeModel("ok")
        try:
            model = ChatCompletions(server.base_url, "fake", cache_reuse=256)
            request = model._request([{"role": "user", "content": "Hi"}], stream=False)
            body = json.loads(request.data)
            self.assertEqual(body["cache_reuse"], 256)
        finally:
            server.close()

    def test_from_environment_reads_cache_reuse(self):
        """from_environment passes HARNESS_CACHE_REUSE to the adapter."""
        model = from_environment({
            "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:9999/v1",
            "HARNESS_CACHE_REUSE": "128",
        })
        self.assertIsInstance(model, ChatCompletions)
        self.assertEqual(model.cache_reuse, 128)

    def test_from_environment_without_cache_reuse(self):
        """Without the env var, cache_reuse stays 0 (disabled)."""
        model = from_environment({
            "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:9999/v1",
        })
        self.assertIsInstance(model, ChatCompletions)
        self.assertEqual(model.cache_reuse, 0)

    def test_from_environment_invalid_cache_reuse_is_zero(self):
        """A non-numeric HARNESS_CACHE_REUSE is silently ignored (0)."""
        model = from_environment({
            "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:9999/v1",
            "HARNESS_CACHE_REUSE": "not-a-number",
        })
        self.assertEqual(model.cache_reuse, 0)

    def test_cache_reuse_zero_does_not_add_flag(self):
        """cache_reuse=0 is treated as disabled — no flag in the body."""
        server = FakeModel("ok")
        try:
            model = ChatCompletions(server.base_url, "fake", cache_reuse=0)
            request = model._request([{"role": "user", "content": "Hi"}], stream=False)
            body = json.loads(request.data)
            self.assertNotIn("cache_reuse", body)
        finally:
            server.close()


class CacheReuseStream(unittest.TestCase):
    """cache_reuse also reaches stream requests."""

    def test_stream_request_carries_cache_reuse(self):
        server = FakeModel("ok")
        try:
            model = ChatCompletions(server.base_url, "fake", cache_reuse=256)
            request = model._request(
                [{"role": "user", "content": "Hi"}], stream=True,
                tools=[{"type": "function", "function": {"name": "read"}}],
            )
            body = json.loads(request.data)
            self.assertEqual(body["cache_reuse"], 256)
            self.assertIn("tools", body)
        finally:
            server.close()


if __name__ == "__main__":
    unittest.main()
