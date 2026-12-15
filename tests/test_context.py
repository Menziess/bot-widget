"""What `context.build` puts in the request, beyond the per-phase modules."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from harness.agent import context
from harness.agent.models import coalesce_system_messages
from harness.agent.store import SessionStore


class _LocalModel:
    """Enough of a model for runtime_facts to say something."""

    base_url = "http://127.0.0.1:8081/v1"
    model = "local"
    reported_model = "local"
    model_owned_by = ""


class StaticSystemPrefix(unittest.TestCase):
    """The first system message is static text only, so the cached prefix stays byte-identical
    between turns even when runtime facts or the workspace differ."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def _systems(self, built):
        return [message["content"] for message in built if message["role"] == "system"]

    def test_the_first_message_is_static_text_when_facts_exist(self):
        built = context.build(self.store, "Ada", model=_LocalModel())
        self.assertEqual(built[0]["content"],
                         context.SYSTEM.format(bot="Ada") + "\n\n" + context.OBLIGATIONS)
        self.assertTrue(any("Runtime facts" in text for text in self._systems(built)[1:]),
                        "runtime facts ride in a later system message, never in the first")

    def test_the_first_message_is_static_when_a_workspace_exists(self):
        built = context.build(self.store, "Ada", workspace=self.dir)
        self.assertEqual(built[0]["content"],
                         context.SYSTEM.format(bot="Ada") + "\n\n" + context.OBLIGATIONS)
        self.assertTrue(any("Background shell" in text for text in self._systems(built)[1:]),
                        "JOB_RULES ride in a later system message, never in the first")

    def test_the_ask_line_names_real_targets_and_is_absent_without_them(self):
        built = context.build(self.store, "Ada")
        self.assertNotIn("ask_bot", built[0]["content"])
        others = [{"id": "acp:bea", "name": "Bea"}]
        with mock.patch("botwidget.gbot_reply.split_roster", return_value=(others, ["Nia"], None)):
            named = context.build(self.store, "Ada")
        text = named[0]["content"]
        self.assertIn("bots of this widget: Bea", text)
        self.assertIn("outside bots: Nia", text)
        self.assertNotIn("General", text)

    def test_the_first_message_is_identical_with_and_without_model_and_workspace(self):
        plain = context.build(self.store, "Ada")
        full = context.build(self.store, "Ada", model=_LocalModel(), workspace=self.dir)
        self.assertEqual(plain[0], full[0], "the cached prefix must not depend on model or workspace")

    def test_coalescing_still_yields_one_leading_system_message(self):
        built = context.build(self.store, "Ada", model=_LocalModel(), workspace=self.dir)
        sent = coalesce_system_messages(built)
        self.assertEqual(sent[0]["role"], "system")
        self.assertEqual(sent[0]["content"], "\n\n".join(self._systems(built)))


class SeeReadQuestionMeansTool(unittest.TestCase):
    """'Kun je X zien/lezen' is a request to use the tool, not to explain or search the folder."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def test_the_prompt_sends_a_see_or_read_question_to_the_matching_tool(self):
        text = context.build(self.store, "Ada")[0]["content"]
        self.assertIn("kun je X zien/lezen", text)
        self.assertIn("call the matching tool now", text)
        self.assertIn("browser_tabs", text)
        self.assertIn("browser_read", text)
        self.assertIn("accessibility", text)
        self.assertIn("read_file", text)
        self.assertNotIn("look in the working folder first", text)


class PrefixCacheable(unittest.TestCase):
    """build_prefix() is the cacheable part of the request."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def test_build_prefix_called_twice_is_byte_identical(self):
        """Should give byte-identical messages when called twice on the same store."""
        self.store.add("user", "remember PROJECT-XY and decide the budget is 42")
        self.store.set("facts", "PROJECT-XY stays")
        first = context.build_prefix(self.store, "Ada", model=_LocalModel())
        second = context.build_prefix(self.store, "Ada", model=_LocalModel())
        self.assertTrue(first, "an empty prefix would prove nothing")
        self.assertEqual(json.dumps(first), json.dumps(second))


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
