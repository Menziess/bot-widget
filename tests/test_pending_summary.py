"""A pending summary folds into the stored one at the next build, appended, never
replacing it; the condense path appends its line the same way."""

import shutil
import tempfile
import unittest

from harness.agent import context
from harness.agent.agent import LeanAgent
from harness.agent.store import SessionStore
from harness.agent.tools import Tools
from tests.test_harness_direct import ScriptModel


def _blob(messages):
    return "\n".join(m.get("content") or "" for m in messages)


class PendingSummaryBuild(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_a_pending_summary_builds_without_waiting_and_appends(self):
        store = SessionStore(self.folder)
        store.set_summary("Earlier summary.")
        store.set_pending_summary("Late summary.", upto=4)
        built = context.build(store, "Ada", model_window=8192)
        self.assertIn("Earlier summary.\nLate summary.", _blob(built))
        self.assertEqual(store.summary, "Earlier summary.\nLate summary.")
        self.assertEqual(store.pending_summary, "")
        self.assertEqual(store.get("summary_upto"), "4")

    def test_a_late_summary_lands_in_the_next_request(self):
        store = SessionStore(self.folder)
        store.add("user", "hello")
        store.add("bot", "hi")
        store.set_summary("First summary.")
        self.assertNotIn("Late summary.", _blob(context.build(store, "Ada", model_window=8192)))
        store.set_pending_summary("Late summary.", upto=2)
        self.assertIn("Late summary.", _blob(context.build(store, "Ada", model_window=8192)))
        self.assertEqual(store.summary, "First summary.\nLate summary.")


class CondenseAppends(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    async def test_condense_keeps_the_old_summary_and_appends_its_line(self):
        model = ScriptModel([])
        model.complete_result = "Condensed: the boat is blue."
        agent = LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))
        store = SessionStore(self.folder)
        for number in range(6):
            store.add("user" if number % 2 == 0 else "bot", f"line {number}")
        store.set_summary("Earlier summary.")
        store.set("summary_upto", "4")
        self.assertTrue(await agent._condense(store))
        self.assertEqual(store.summary, "Earlier summary.\nCondensed: the boat is blue.")
        self.assertEqual(store.get("summary_upto"), "0")
        self.assertEqual(len(store.messages()), 2)
