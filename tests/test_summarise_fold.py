"""Deterministic fold when the summariser fails: the folded turns are spilled and
replaced by a one-line marker, so build() shows the marker and not the raw turns."""

import os
import shutil
import tempfile
import unittest

from harness.agent.agent import LeanAgent
from harness.agent.context import SUMMARY_AFTER, build
from harness.agent.models import ModelError
from harness.agent.store import SessionStore
from harness.agent.tools import Tools
from tests.test_harness_direct import ScriptModel


class DeterministicFold(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.spills = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.addCleanup(shutil.rmtree, self.spills, True)
        for key, value in (("HARNESS_SPILL_DIR", self.spills),):
            os.environ[key] = value
            self.addCleanup(os.environ.pop, key, None)

    def _seed(self, count=SUMMARY_AFTER + 4):
        store = SessionStore(self.folder)
        for number in range(count):
            store.add("user" if number % 2 == 0 else "bot", f"fact-{number} SECRET{number}")
        return store

    def _agent(self, model):
        return LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))

    async def test_a_failed_summarise_folds_to_a_marker_and_a_spill_file(self):
        store = self._seed()
        model = ScriptModel()
        model.complete_result = ModelError("boom")
        agent = self._agent(model)
        await agent.summarise(store)

        folded = store.get("folded")
        self.assertIn("turns 1–20 folded, full text in ", folded)
        path = folded.rsplit(" in ", 1)[-1].strip()
        self.assertTrue(os.path.isfile(path), path)
        with open(path) as fh:
            spilled = fh.read()
        self.assertIn("SECRET0", spilled)
        self.assertIn("SECRET19", spilled)
        self.assertNotIn("SECRET20", spilled, "the first kept turn is not folded")
        self.assertEqual(store.get("summary_upto"), "20")
        self.assertEqual(store.summary, "", "a failed summarise writes no summary")

        built = "\n".join(message["content"] for message in build(store, "Ada"))
        self.assertIn(folded, built)
        self.assertNotIn("SECRET0", built)
        self.assertNotIn("SECRET19", built)

        # The batch is not retried: the mark has moved past it.
        await agent.summarise(store)
        self.assertEqual(len(model.completed), 1)
        self.assertEqual(store.get("folded"), folded)

    async def test_a_successful_summarise_is_unchanged(self):
        store = self._seed()
        model = ScriptModel()  # complete_result defaults to "notes"
        await self._agent(model).summarise(store)
        self.assertEqual(store.summary, "notes")
        self.assertEqual(store.get("summary_upto"), "20")
        self.assertEqual(store.get("folded"), "")
        built = "\n".join(message["content"] for message in build(store, "Ada"))
        self.assertIn("notes", built)
        self.assertNotIn("folded, full text in", built)


if __name__ == "__main__":
    unittest.main()
