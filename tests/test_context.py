"""What `context.build` puts in the request, beyond the per-phase modules."""
import os
import shutil
import tempfile
import unittest

from harness.agent import context
from harness.agent.store import SessionStore


class ResultStubHeader(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def test_stubbed_result_carries_a_structured_header(self):
        os.environ["HARNESS_CONTEXT_TOKENS"] = "32000"
        self.addCleanup(os.environ.pop, "HARNESS_CONTEXT_TOKENS", None)
        shown0 = "R0" + "." * 40000
        for i in range(6):
            self.store.add_tool_result(f"read_file{i}", f"R{i}" + "." * 40000, f"full{i}", "")
        text = "\n".join(m["content"] for m in context.build(self.store, "b"))
        # Tool name, the whole length of the result, and the first RESULT_STUB characters.
        self.assertIn(f"[read_file0] (shortened) [{len(shown0)} chars]", text)
        self.assertIn("R0" + "." * (context.RESULT_STUB - 2), text)

    def test_full_output_stays_reachable_via_the_store(self):
        os.environ["HARNESS_CONTEXT_TOKENS"] = "32000"
        self.addCleanup(os.environ.pop, "HARNESS_CONTEXT_TOKENS", None)
        self.store.add_tool_result("shell", "s" * 40000, "full-shell", "/tmp/opencode/spill.txt")
        for i in range(5):
            self.store.add_tool_result(f"read_file{i}", f"R{i}" + "." * 40000, f"full{i}", "")
        text = "\n".join(m["content"] for m in context.build(self.store, "b"))
        self.assertIn("Full output: /tmp/opencode/spill.txt", text)
        # build() only presents; the store still holds the complete answers.
        kept = {r["name"]: r for r in self.store.tool_results()}
        self.assertEqual(kept["shell"]["full"], "full-shell")
        self.assertEqual(len(kept["shell"]["shown"]), 40000)


if __name__ == "__main__":
    unittest.main()
