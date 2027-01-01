"""Re-injecting the last read file after a rolling summary.

After summarise() folds the turns that held a read_file result, build() re-reads
that one file from disk — bounded head/tail, under a marker, right before the tail —
so the verbatim bytes survive the first summary. With no summary, and with a
deleted file, nothing is added.
"""

import json
import os
import shutil
import tempfile
import unittest

from harness.agent.agent import LeanAgent
from harness.agent.context import SUMMARY_AFTER, build
from harness.agent.store import SessionStore
from harness.agent.tools import Tools
from tests.test_harness_direct import ScriptModel


class PostSummaryReinject(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.addCleanup(shutil.rmtree, self.work, True)
        self.target = os.path.join(self.work, "target.txt")
        self.unrelated = os.path.join(self.work, "unrelated.txt")
        with open(self.target, "w") as fh:
            fh.write("HEAD-UNIQUE-12345\nbody line\n")
        with open(self.unrelated, "w") as fh:
            fh.write("UNRELATED-UNIQUE-67890\n")
        self.store = SessionStore(self.folder)
        self.agent = LeanAgent("Ada", ScriptModel(), folder=self.folder,
                               tools=Tools("", workspace=self.work))

    async def _read(self, path):
        return await self.agent._use_tool("session", self.store, {
            "id": "c1",
            "function": {"name": "read_file", "arguments": json.dumps({"path": path})},
        })

    async def test_a_read_survives_summarise_only_under_the_marker(self):
        await self._read(self.target)
        self.assertEqual(self.store.get("last_read"), os.path.realpath(self.target))
        # Push the read row out of the kept conversation, then force a summary.
        for number in range(SUMMARY_AFTER + 4):
            self.store.add("user" if number % 2 == 0 else "bot", f"filler-{number}")
        await self.agent.summarise(self.store)
        self.assertTrue(self.store.summary)

        built = build(self.store, "Ada", model_window=8192)
        blocks = [m for m in built if "Re-injected last read file after summary:" in m["content"]]
        self.assertEqual(len(blocks), 1)
        self.assertIn(self.target, blocks[0]["content"])
        self.assertIn("HEAD-UNIQUE-12345", blocks[0]["content"])
        # The head appears only in the re-injected block, not as a leftover turn.
        self.assertEqual(sum("HEAD-UNIQUE-12345" in m["content"] for m in built), 1)
        self.assertNotIn("UNRELATED-UNIQUE-67890", "\n".join(m["content"] for m in built))

    async def test_search_records_its_first_match(self):
        await self.agent.tools.start()  # workspace tools (search) load at turn start
        await self.agent._use_tool("session", self.store, {
            "id": "c1",
            "function": {"name": "search",
                         "arguments": json.dumps({"pattern": "HEAD-UNIQUE-12345", "path": self.work})},
        })
        self.assertEqual(self.store.get("last_read"), os.path.realpath(self.target))

    def test_no_summary_adds_nothing(self):
        self.store.set("last_read", self.target)
        built = build(self.store, "Ada", model_window=8192)
        self.assertNotIn("Re-injected last read file after summary:",
                         "\n".join(m["content"] for m in built))
        # The no-summary build is unchanged: two builds stay byte-identical.
        self.assertEqual(built, build(self.store, "Ada", model_window=8192))

    def test_summary_with_a_deleted_file_adds_nothing(self):
        self.store.set_summary("notes")
        self.store.set("last_read", os.path.join(self.work, "gone.txt"))
        built = build(self.store, "Ada", model_window=8192)
        self.assertNotIn("Re-injected last read file after summary:",
                          "\n".join(m["content"] for m in built))

    def test_a_long_file_keeps_head_and_tail_but_not_the_middle(self):
        big = os.path.join(self.work, "big.txt")
        with open(big, "w") as fh:
            fh.write("HEAD-START\n" + "x" * 1500 + "\nMIDDLE-UNIQUE\n" + "y" * 1500 + "\nTAIL-END\n")
        self.store.set_summary("notes")
        self.store.set("last_read", big)
        built = "\n".join(m["content"] for m in build(self.store, "Ada", model_window=8192))
        self.assertIn("Re-injected last read file after summary:", built)
        self.assertIn("HEAD-START", built)
        self.assertIn("TAIL-END", built)
        self.assertNotIn("MIDDLE-UNIQUE", built)


if __name__ == "__main__":
    unittest.main()
