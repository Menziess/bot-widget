"""Usage-growth detection: a flat input series stays quiet, a spike forces a summary.

The pure check reads only the session's usage.jsonl, the same file store.usage()
already writes every turn. The agent test drives one scripted turn whose usage
line spikes against five flat prior lines, on a thread long enough to fold.
"""

import os
import shutil
import tempfile
import unittest

from harness.agent import context
from harness.agent.agent import LeanAgent
from harness.agent.context import KEEP_TURNS
from harness.agent.store import SessionStore
from harness.agent.tools import Tools


class UsageGrowth(unittest.TestCase):
    def _make_store(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        return SessionStore(folder)

    def _write(self, store, *input_tokens):
        for tokens in input_tokens:
            store.usage({"bot": "Ada", "input_tokens": tokens})

    def test_flat_series_stays_false(self):
        """Should stay False on a flat input series, and with no log at all."""
        store = self._make_store()
        self.assertFalse(context.usage_growth(store))
        self._write(store, 100, 100, 100, 100, 100)
        self.assertFalse(context.usage_growth(store))

    def test_spike_flips_true(self):
        """Should flip True when the newest turn exceeds 1.5x the median of the prior turns."""
        store = self._make_store()
        self._write(store, 100, 100, 100, 100, 100)
        self.assertFalse(context.usage_growth(store))
        self._write(store, 150)
        self.assertFalse(context.usage_growth(store), "exactly at the ratio is not above it")
        self._write(store, 151)
        self.assertTrue(context.usage_growth(store))

    def test_malformed_and_tokenless_lines_do_not_move_the_median(self):
        """Should ignore malformed lines and error lines without input_tokens."""
        store = self._make_store()
        self._write(store, 100, 100, 100)
        with open(os.path.join(store.folder, "usage.jsonl"), "a") as fh:
            fh.write("not json\n")
            fh.write('{"error": "HTTP 500: boom"}\n')
        self.assertFalse(context.usage_growth(store))
        self._write(store, 300)
        self.assertTrue(context.usage_growth(store))


class ScriptModel:
    """Yields one scripted stream, then answers a summary call with 'notes'."""

    def __init__(self, prompt_tokens):
        self.model = "script"
        self.context_size = 32768
        self.prompt_tokens = prompt_tokens
        self.completed = []
        self.ready_calls = 0

    def ready(self):
        self.ready_calls += 1

    def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
        yield ("text", "ok")
        yield ("usage", {"prompt_tokens": self.prompt_tokens, "completion_tokens": 1})

    def complete(self, messages):
        self.completed.append(messages)
        return "notes"


class Conn:
    def __init__(self):
        self.updates = []

    async def session_update(self, session_id, update):
        self.updates.append((session_id, update))

    async def request_permission(self, **kwargs):
        raise AssertionError("a plain-text turn must not ask permission")


class Block:
    def __init__(self, text=None):
        if text is not None:
            self.text = text


class AgentUsageGrowth(unittest.IsolatedAsyncioTestCase):
    async def _run(self, prompt_tokens):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = ScriptModel(prompt_tokens)
        agent = LeanAgent("Ada", model, folder=folder, tools=Tools("", workspace=folder))
        agent.conn = Conn()
        session = (await agent.new_session(".")).session_id
        store = agent.stores[session]
        for number in range(KEEP_TURNS * 2 + 2):
            store.add("user" if number % 2 == 0 else "bot", f"line {number} " + "x" * 20)
        for _ in range(5):
            store.usage({"bot": "Ada", "input_tokens": 100})
        await agent.prompt(session, [Block("question")])
        await agent._summary_task
        return agent, store

    async def test_a_spike_stores_a_summary_and_says_so(self):
        """Should force a summary on a spiking turn, well below the fill ratio, and say so."""
        agent, store = await self._run(1000)
        self.assertEqual(len(agent.model.completed), 1)
        self.assertEqual(store.summary, "notes")
        texts = [update.content.text for _sid, update in agent.conn.updates if hasattr(update, "content")]
        self.assertIn("Context is growing fast — summarising now.", texts)

    async def test_a_flat_turn_stores_no_summary(self):
        """Should not summarise, or say so, when the turn matches the flat prior series."""
        agent, store = await self._run(100)
        self.assertEqual(agent.model.completed, [])
        self.assertEqual(store.summary, "")
        texts = [update.content.text for _sid, update in agent.conn.updates if hasattr(update, "content")]
        self.assertNotIn("Context is growing fast — summarising now.", texts)


if __name__ == "__main__":
    unittest.main()
