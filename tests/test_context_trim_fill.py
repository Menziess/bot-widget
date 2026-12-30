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

    def _store(self) -> SessionStore:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.set("facts", "FACT-KEEP-123")
        store.set_summary("SUMMARY-KEEP-456")
        for _ in range(20):
            store.add("user", "python scripts question " + "word " * 100)
            store.add("bot", "python scripts answer " + "word " * 100)
        return store

    @staticmethod
    def _memory_block(built: list[dict]) -> str:
        return next(m["content"] for m in built
                    if m["content"].startswith("Relevant memories"))

    def test_near_full_window_shortens_memory_block_keeping_facts_and_summary(self):
        """Should keep fewer memories at a small window, with facts and summary whole."""
        wide = context.build(self._store(), "Ada", model_window=32000)
        wide_block = self._memory_block(wide)
        self.assertEqual(wide_block.count("MARKER-"), 10,
                         "under the threshold nothing changes")

        narrow = context.build(self._store(), "Ada", model_window=1024)
        narrow_block = self._memory_block(narrow)
        self.assertLess(narrow_block.count("MARKER-"), 10,
                        "near-full window must shorten the memory block")
        self.assertIn("MARKER-0", narrow_block, "the top-scored memory stays")
        self.assertNotIn("MARKER-9", narrow_block, "the lowest-scored memory goes first")
        text = "\n".join(m["content"] for m in narrow)
        self.assertIn("FACT-KEEP-123", text)
        self.assertIn("SUMMARY-KEEP-456", text)

    def test_env_threshold_controls_trimming(self):
        """Should trim at a lowered HARNESS_TRIM_FILL even at a wide window."""
        os.environ["HARNESS_TRIM_FILL"] = "0.05"
        built = context.build(self._store(), "Ada", model_window=32000)
        self.assertLess(self._memory_block(built).count("MARKER-"), 10,
                        "a lowered threshold must trigger the trim")
