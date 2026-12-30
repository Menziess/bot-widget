"""The rolling summary extends the request just sent instead of re-prefilling it."""

import copy
import json
import shutil
import tempfile
import unittest

from harness.agent.agent import LeanAgent
from harness.agent.context import SUMMARY_AFTER, SUMMARY_PROMPT, summary_request
from harness.agent.tools import Tools
from tests.test_harness_direct import Block, Conn, ScriptModel


class RecordingModel(ScriptModel):
    def __init__(self, scripts=()):
        super().__init__(scripts)
        self.sent = []

    def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
        self.sent.append(copy.deepcopy(messages))
        yield from super().stream(messages, tools=tools, stop=stop, opened=opened, tool=tool)


class SummaryPrefix(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    async def test_summary_request_shares_the_previous_prompt_as_a_byte_prefix(self):
        model = RecordingModel([[("text", "hi")]])
        agent = LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))
        agent.conn = Conn()
        session = (await agent.new_session(".")).session_id
        store = agent.stores[session]
        for number in range(SUMMARY_AFTER - 1):
            store.add("user" if number % 2 == 0 else "bot", f"line {number}")
        await agent.prompt(session, [Block("question")])
        await agent._summary_task

        self.assertEqual(len(model.sent), 1)
        self.assertEqual(len(model.completed), 1)
        summary = model.completed[-1]
        # Every message of the request just sent comes first, byte for byte.
        self.assertEqual(summary[:-1], model.sent[-1])
        prefix = b"".join(json.dumps(m, sort_keys=True).encode() for m in model.sent[-1])
        whole = b"".join(json.dumps(m, sort_keys=True).encode() for m in summary)
        self.assertTrue(whole.startswith(prefix))
        final = summary[-1]
        self.assertEqual(final["role"], "user")
        self.assertIn(SUMMARY_PROMPT, final["content"])
        self.assertIn("line 0", final["content"])  # the older turns the summary covers
        self.assertEqual(store.summary, "notes")

    def test_no_live_request_keeps_the_fresh_two_message_form(self):
        older = [{"role": "user", "text": "hello"}, {"role": "bot", "text": "hi"}]
        request = summary_request(None, older, "previous")
        self.assertEqual(len(request), 2)
        self.assertEqual(request[0], {"role": "system", "content": SUMMARY_PROMPT})
        self.assertIn("<previous-summary>\nprevious\n</previous-summary>\n", request[1]["content"])


if __name__ == "__main__":
    unittest.main()
