"""Should estimate() count tokens with the model's own encoding, not four characters per token."""

import unittest
from types import SimpleNamespace

from harness.agent import context

try:
    import tiktoken
except ImportError:  # tiktoken is a project dependency; without it only the fallback counts
    tiktoken = None


class TestEstimate(unittest.TestCase):
    @unittest.skipIf(tiktoken is None, "tiktoken is not installed")
    def test_estimate_matches_tiktoken_en(self):
        """Should match tiktoken's count for an English sentence on a known OpenAI model."""
        import tiktoken

        text = "The quick brown fox jumps over the lazy dog. Pack my box with five dozen liquor jugs!"
        expected = len(tiktoken.encoding_for_model("gpt-4o").encode(text))
        self.assertEqual(context.estimate(text, "gpt-4o"), expected)
        self.assertEqual(context.estimate(text, SimpleNamespace(model="gpt-4o")), expected)

    @unittest.skipIf(tiktoken is None, "tiktoken is not installed")
    def test_estimate_matches_cjk(self):
        """Should match tiktoken's count for CJK text, which four-per-token under-counts."""
        import tiktoken

        text = "你好世界，这是一个用于测试的中文句子。"
        expected = len(tiktoken.encoding_for_model("gpt-4o").encode(text))
        self.assertEqual(context.estimate(text, "gpt-4o"), expected)
        self.assertGreater(expected, len(text) // 4)

    def test_estimate_local_model_fallback(self):
        """Should fall back to the CJK-aware character count for a local model with no importable tokenizer."""
        local = SimpleNamespace(model="llama-3.2-3b", reported_model="llama-3.2-3b",
                                base_url="http://127.0.0.1:1234/v1")
        self.assertEqual(context.estimate("你好世界", local), 4)
        self.assertGreaterEqual(context.estimate("hello world, this is a local model", local), 1)
        self.assertEqual(context.estimate(""), 1)


if __name__ == "__main__":
    unittest.main()
