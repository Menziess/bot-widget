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

    async def test_successful_shell_reports_exit_zero(self):
        model = ScriptModel([])
        model.complete_result = "Condensed: all green."
        agent = LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))
        store = SessionStore(self.folder)
        store.add("user", "first")
        store.add("bot", "", calls=json.dumps([_call("c1", "shell", command="python -m pytest")]))
        store.add("tool", "42 passed", call_id="c1")
        store.add("bot", "", calls=json.dumps([_call("c2", "write_file", path="notes.py", content="x")]))
        store.add("tool", "Written.", call_id="c2")
        store.add("user", "second")
        self.assertTrue(await agent._condense(store))
        self.assertIn("Exit code: 0", store.summary)
        self.assertNotIn("not recorded", store.summary)

    async def test_multi_call_step_matches_shell_exit_by_call_id(self):
        model = ScriptModel([])
        model.complete_result = "Condensed: multi."
        agent = LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))
        store = SessionStore(self.folder)
        store.add("user", "first")
        # One step, two calls; the read result lands before the shell result.
        store.add("bot", "", calls=json.dumps([
            _call("c1", "shell", command="python -m pytest"),
            _call("c2", "read_file", path="notes.py"),
        ]))
        store.add("tool", "file contents", call_id="c2")
        store.add("tool", "The tool failed (shell): exit code 3.", call_id="c1")
        store.add("user", "second")
        self.assertTrue(await agent._condense(store))
        self.assertIn("python -m pytest", store.summary)
        self.assertIn("Exit code: 3", store.summary)

    async def test_condense_handover_only_from_the_four_condensed(self):
        model = ScriptModel([])
        model.complete_result = "Condensed: kept state stays out."
        agent = LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))
        store = SessionStore(self.folder)
        store.add("user", "first")
        store.add("bot", "", calls=json.dumps([_call("c1", "shell", command="batch-command")]))
        store.add("tool", "batch ok", call_id="c1")
        store.add("bot", "", calls=json.dumps([_call("c2", "write_file", path="batch.py", content="x")]))
        # Kept: a later shell whose result must not leak into the handover.
        store.add("bot", "", calls=json.dumps([_call("k1", "shell", command="kept-command")]))
        store.add("tool", "kept ok", call_id="k1")
        store.add("user", "second")
        self.assertTrue(await agent._condense(store))
        self.assertIn("batch-command", store.summary)
        self.assertIn("Exit code: 0", store.summary)
        self.assertNotIn("kept-command", store.summary)

    async def test_summarise_handover_only_from_the_summarised_batch(self):
        model = ScriptModel([])
        model.complete_result = "Summarised: batch only."
        agent = LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))
        store = SessionStore(self.folder)
        store.add("user", "first")
        store.add("bot", "", calls=json.dumps([_call("b1", "shell", command="batch-cmd")]))
        store.add("tool", "batch ok", call_id="b1")
        store.add("bot", "", calls=json.dumps([_call("b2", "write_file", path="batch.py", content="x")]))
        for number in range(23):
            store.add("user" if number % 2 == 0 else "bot", f"filler {number}")
        # 28 messages in all: to_summarise(filled=True) folds the first 4, keeps the last 24.
        store.add("bot", "", calls=json.dumps([_call("k1", "shell", command="kept-cmd")]))
        await agent.summarise(store, filled=True)
        self.assertIn("batch-cmd", store.summary)
        self.assertIn("batch.py", store.summary)
        self.assertIn("Exit code: 0", store.summary)
        self.assertNotIn("kept-cmd", store.summary)
