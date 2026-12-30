"""Usage-aware prefix trim: near-full windows drop the lowest-scored memories first."""

import os
import shutil
import tempfile
import unittest

from harness.agent import context
from harness.agent.memory import write_memory
from harness.agent.store import SessionStore


class TrimFill(unittest.TestCase):
    def setUp(self):
        self.memory_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.memory_dir, True)
        self._saved = {name: os.environ.get(name)
                       for name in ("HARNESS_MEMORY_DIR", "HARNESS_TRIM_FILL",
                                    "HARNESS_CONTEXT_TOKENS")}
        os.environ["HARNESS_MEMORY_DIR"] = self.memory_dir
        os.environ.pop("HARNESS_TRIM_FILL", None)
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        for i in range(10):
            write_memory(f"python scripts MARKER-{i} " + "detail " * 12, "user")

    def tearDown(self):
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def _small_store(self) -> SessionStore:
        """One short turn: base alone sits under 0.9 at 1400, the full block tips it over."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.set("facts", "FACT-KEEP-123")
        store.set_summary("SUMMARY-KEEP-456")
        store.add("user", "python scripts question")
        store.add("bot", "python scripts answer")
        return store

    @staticmethod
    def _memory_block(built: list[dict]) -> str:
        return next(m["content"] for m in built
                    if m["content"].startswith("Relevant memories"))

    def test_memory_block_tipping_over_threshold_trims_to_intermediate_top_k(self):
        """Should drop the lowest-scored memories until the prefix fits, keeping facts and summary whole."""
        store = self._small_store()
        wide = context.build(store, "Ada", model_window=32000)
        self.assertEqual(self._memory_block(wide).count("MARKER-"), 10,
                         "under the threshold nothing changes")

        # Same store: the wide build cached the full block, the narrow one must re-check it.
        narrow = context.build(store, "Ada", model_window=1400)
        narrow_block = self._memory_block(narrow)
        kept = narrow_block.count("MARKER-")
        self.assertGreater(kept, 1, "trimming stops as soon as the prefix fits, not at one memory")
        self.assertLess(kept, 10, "base alone under the threshold, the memory block tips it over")
        self.assertIn("MARKER-0", narrow_block, "the top-scored memory stays")
        self.assertNotIn("MARKER-9", narrow_block, "the lowest-scored memory goes first")
        text = "\n".join(m["content"] for m in narrow)
        self.assertIn("FACT-KEEP-123", text)
        self.assertIn("SUMMARY-KEEP-456", text)

    def test_env_threshold_controls_trimming(self):
        """Should trim at a lowered HARNESS_TRIM_FILL even at a wide window."""
        os.environ["HARNESS_TRIM_FILL"] = "0.04"
        built = context.build(self._small_store(), "Ada", model_window=32000)
        block = self._memory_block(built)
        kept = block.count("MARKER-")
        self.assertGreater(kept, 1, "a lowered threshold trims to a top-k, not one memory")
        self.assertLess(kept, 10, "a lowered threshold must trigger the trim")
        self.assertIn("MARKER-0", block)
        self.assertNotIn("MARKER-9", block)
