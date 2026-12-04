"""Tests for the model adapters, including cache-aware tagging."""

import unittest

from tests.fake_model import FakeModel
from harness.agent.models import ChatCompletions


class CacheKeyTest(unittest.TestCase):
    """Two consecutive requests with an unchanged prefix return the same cache key."""

    def test_two_consecutive_requests_share_cache_key(self):
        """The same prefix gets the same cache key, so providers can hit their cache."""
        fake = FakeModel()
        model = ChatCompletions(fake.base_url, "test-model")
        
        # First request with a stable prefix
        messages1 = [
            {"role": "system", "content": "You are a helpful assistant. Answer briefly."},
            {"role": "user", "content": "What is 2+2?"}
        ]
        list(model.stream(messages1))  # consume the stream
        
        # Second request with the same stable prefix
        messages2 = [
            {"role": "system", "content": "You are a helpful assistant. Answer briefly."},
            {"role": "user", "content": "What is 3+3?"}
        ]
        list(model.stream(messages2))  # consume the stream
        
        # Both requests should have been sent
        self.assertEqual(len(fake.requests), 2)
        
        # Both should include the same cache key in their payload
        req1_body = fake.requests[0]
        req2_body = fake.requests[1]
        
        # The cache key should be present and identical
        self.assertIn("prompt_cache_key", req1_body)
        self.assertIn("prompt_cache_key", req2_body)
        self.assertEqual(req1_body["prompt_cache_key"], req2_body["prompt_cache_key"])
        
        fake.close()

    def test_different_prefixes_get_different_cache_keys(self):
        """When the prefix changes, the cache key changes too."""
        fake = FakeModel()
        model = ChatCompletions(fake.base_url, "test-model")
        
        # First request
        messages1 = [
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user", "content": "What is 2+2?"}
        ]
        list(model.stream(messages1))  # consume the stream
        
        # Second request with a different system message
        messages2 = [
            {"role": "system", "content": "You are a coding expert."},
            {"role": "user", "content": "What is 3+3?"}
        ]
        list(model.stream(messages2))  # consume the stream
        
        # Both requests should have been sent
        self.assertEqual(len(fake.requests), 2)
        
        # The cache keys should be different
        req1_body = fake.requests[0]
        req2_body = fake.requests[1]
        
        self.assertIn("prompt_cache_key", req1_body)
        self.assertIn("prompt_cache_key", req2_body)
        self.assertNotEqual(req1_body["prompt_cache_key"], req2_body["prompt_cache_key"])
        
        fake.close()


if __name__ == "__main__":
    unittest.main()
