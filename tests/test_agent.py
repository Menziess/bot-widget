"""Forced condensation must carry a machine-generated handover, not only the model's text."""

import json
import shutil
import tempfile
import unittest

from harness.agent import context
from harness.agent.agent import LeanAgent
from harness.agent.store import SessionStore
from harness.agent.tools import Tools
from tests.test_harness_direct import ScriptModel


def _call(call_id, name, **arguments):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}


class ForcedCondensationHandover(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    async def test_condense_appends_handover_with_last_command_and_open_obligation(self):
        model = ScriptModel([])
        model.complete_result = "Condensed: the boat is blue."
        agent = LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))
        store = SessionStore(self.folder)
        store.add("user", "first")
        store.add("bot", "", calls=json.dumps([_call("c1", "shell", command="python -m pytest tests/test_agent.py")]))
        store.add("tool", "shell failed (3): 2 failed", call_id="c1")
        store.add("bot", "", calls=json.dumps([_call("c2", "write_file", path="notes.py", content="x")]))
        store.add("tool", "Written.", call_id="c2")
        store.add("user", "second")
        self.assertTrue(await agent._condense(store))
        self.assertIn("Condensed: the boat is blue.", store.summary)
        self.assertIn("python -m pytest tests/test_agent.py", store.summary)
        self.assertIn("Exit code: 3", store.summary)
        self.assertIn("notes.py", store.summary)
        self.assertIn("unchecked change", store.summary)
        self.assertIn("Pending approvals: none recorded at condensation", store.summary)
        # The summary, handover included, is the pinned prefix build() sends.
        self.assertIn("python -m pytest tests/test_agent.py",
                      "\n".join(m.get("content") or m.get("text") or ""
                               for m in context.build(store, "Ada", model_window=8192)))
