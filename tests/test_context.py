"""What `context.build` puts in the request, beyond the per-phase modules."""
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from harness.agent import context, spill
from harness.agent.models import coalesce_system_messages
from harness.agent.store import SessionStore
from harness.agent.workspace import _ws_read


class _LocalModel:
    """Enough of a model for runtime_facts to say something."""

    base_url = "http://127.0.0.1:8081/v1"
    model = "local"
    reported_model = "local"
    model_owned_by = ""


class PromiseEnforcementRule(unittest.TestCase):
    """A promise must name its enforcement in the same message; the rule stays in SYSTEM."""

    def test_system_requires_enforcement_for_promises(self):
        text = context.SYSTEM
        self.assertIn("A promise you state in a message must name, in the same message, how it will be enforced",
                      text)
        self.assertIn("A promise with no enforcement named is not made", text)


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
    """A see/read/open question in any wording is a request to use the matching tool, not to explain."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def test_the_prompt_sends_a_see_or_read_question_to_the_matching_tool(self):
        text = context.build(self.store, "Ada")[0]["content"]
        self.assertIn("in any wording or language", text)
        self.assertIn("call the tool that matches what it names", text)
        self.assertNotIn("kun je", text)
        self.assertNotIn("browser_tabs", text)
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


class VolatileRuntimeBlock(unittest.TestCase):
    """The volatile runtime block (date, host, accessibility) rides after the cacheable prefix,
    unmarked, so a changed probe never moves the byte-identical prefix."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def _cached_prefix(self, built):
        return json.dumps([message for message in built if message.get("cache") is True])

    def _runtime(self, built):
        return next(message for message in built if message["content"].startswith("Current runtime"))

    def test_two_builds_keep_a_byte_identical_cached_prefix_when_accessibility_changes(self):
        """Should keep the marked prefix identical between builds even when the volatile probe changes."""
        self.store.add("user", "hi")
        with mock.patch("botwidget.system.a11y.accessibility",
                        return_value={"available": True, "reason": "AT-SPI", "platform": "linux"}):
            first = context.build(self.store, "Ada", model=_LocalModel())
        with mock.patch("botwidget.system.a11y.accessibility",
                        return_value={"available": False, "reason": "gi missing", "platform": "linux"}):
            second = context.build(self.store, "Ada", model=_LocalModel())
        self.assertEqual(self._cached_prefix(first), self._cached_prefix(second),
                         "a volatile change must not move the marked prefix")
        self.assertIn("AT-SPI", self._runtime(first)["content"])
        self.assertIn("gi missing", self._runtime(second)["content"])
        self.assertIs(self._runtime(first)["cache"], False, "the runtime block is never cache-marked")
        runtime_at = next(i for i, message in enumerate(first)
                          if message["content"].startswith("Current runtime"))
        first_turn = next(i for i, message in enumerate(first) if message["role"] != "system")
        self.assertLess(runtime_at, first_turn, "the runtime block sits after the prefix, before the turns")

    def test_the_stable_facts_do_not_carry_the_volatile_probe(self):
        """Should keep the accessibility probe out of runtime_facts and in the volatile block only."""
        self.assertNotIn("Accessibility", context.runtime_facts(_LocalModel()))
        volatile = context.volatile_runtime_facts()
        self.assertIn("Accessibility", volatile)
        self.assertNotIn("Date:", volatile, "the date rides on the newest user message, not the volatile block")
        self.store.add("user", "hi")
        built = context.build(self.store, "Ada", model=_LocalModel())
        newest_user = next(message for message in built if message["role"] == "user")
        self.assertIn("Date: ", newest_user["content"])


class _RemoteModel:
    """A different model: another name, provider and host, so its facts differ."""

    base_url = "https://openrouter.ai/api/v1"
    model = "anthropic/claude-sonnet-4"
    reported_model = "anthropic/claude-sonnet-4"
    model_owned_by = ""


class TailAnchoredRuntimeFacts(unittest.TestCase):
    """Runtime facts (model, provider, host) ride in the trailing ledger before the
    reminder, so two builds with different model facts share every message before it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)
        self.store.add("user", "hi")
        self.store.add("bot", "hello")
        self.store.set("reminder", "Stay brief.")

    def _before_ledger(self, built):
        return built[:next(i for i, message in enumerate(built)
                          if message["content"].startswith("Facts injected this request:"))]

    def test_prefix_before_facts_is_identical_when_model_facts_change(self):
        """Should keep everything before the ledger byte-identical when only the model changes."""
        first = context.build(self.store, "Ada", model=_LocalModel())
        second = context.build(self.store, "Ada", model=_RemoteModel())
        self.assertEqual(self._before_ledger(first), self._before_ledger(second))
        self.assertIn("Model: local", "\n".join(m["content"] for m in first))
        self.assertIn("Model: anthropic/claude-sonnet-4", "\n".join(m["content"] for m in second))

    def test_runtime_facts_ride_before_the_reminder(self):
        """Should put the facts in the trailing ledger before the reminder, unmarked, never in the prefix."""
        built = context.build(self.store, "Ada", model=_LocalModel())
        ledger = built[-1]
        self.assertTrue(ledger["content"].startswith("Facts injected this request:"))
        self.assertLess(ledger["content"].index("Runtime facts about this session"),
                        ledger["content"].index("Stay brief."))
        self.assertNotIn("cache", ledger)
        self.assertNotIn("Runtime facts", "\n".join(m["content"] for m in built[:-1]))
        self.assertEqual(context.build_prefix(self.store, "Ada", model=_LocalModel()),
                         context.build_prefix(self.store, "Ada", model=_RemoteModel()))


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


class ResultStubTokenBudget(unittest.TestCase):
    """Earlier-result stubs keep short results whole and cut long ones at a token budget."""

    def _item(self, shown: str, name: str = "read_file") -> dict:
        return {"name": name, "shown": shown, "full": shown, "path": ""}

    def test_stub_for_a_300_char_result_keeps_the_full_text(self):
        """Should keep the full text of a 300-char result, under the token budget."""
        shown = ("Short answer. " * 22)[:300]
        self.assertEqual(len(shown), 300)
        self.assertIn(shown, context._short_result(self._item(shown)))

    def test_stub_for_a_5000_char_result_keeps_name_first_sentence_and_count(self):
        """Should keep the tool name, first sentence and character count of a 5000-char result."""
        first = "The first sentence says hello."
        shown = first + " " + ("filler " * 900)[:5000 - len(first) - 1]
        self.assertEqual(len(shown), 5000)
        stub = context._short_result(self._item(shown))
        self.assertIn("[read_file]", stub)
        self.assertIn(first, stub)
        self.assertIn("[5000 chars]", stub)
        self.assertIn("(return: text)", stub)
        self.assertNotIn("filler", stub)

    def test_stub_stays_under_the_token_limit(self):
        """Should stay under RESULT_STUB_TOKENS, cutting a first sentence over budget mid-sentence."""
        shown = ("Long first sentence " * 200) + "." + (" second sentence." * 100)
        stub = context._short_result(self._item(shown))
        self.assertLessEqual(context.estimate(stub), context.RESULT_STUB_TOKENS)
        self.assertNotIn("second sentence", stub)
        self.assertTrue(stub.endswith("…"))


class ResultStubThroughBuild(unittest.TestCase):
    """build() stubs old results through store.stub_old_results, so _short_result
    sees the original text instead of a 160-char pre-cut."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def _build_with_oldest(self, shown: str, name: str = "read_file"):
        self.store.add_tool_result(name, shown, shown)
        # The kept results are padded so the total crosses the RESULT_SHARE
        # pool threshold: only then does the oldest flip to a stub in one batch.
        for i in range(context.RESULT_KEEP):
            body = f"new{i} ok. " + "y" * 6000
            self.store.add_tool_result(f"new{i}", body, body)
        return context.build(self.store, "b", model_window=32000)

    def test_build_keeps_a_300_char_old_result_whole(self):
        """Should keep the full text and true length of a 300-char old result through build()."""
        shown = ("Short answer. " * 22)[:300]
        self.assertEqual(len(shown), 300)
        built = self._build_with_oldest(shown)
        text = "\n".join(message["content"] for message in built)
        self.assertIn("[read_file] (shortened) [300 chars]", text)
        self.assertIn(shown, text)
        self.assertIn(shown, self.store.tool_results(None)[0]["shown"])
        self.assertEqual(built, context.build(self.store, "b", model_window=32000),
                          "a second build must not re-stub the stub")

    def test_build_stubs_a_5000_char_old_result_with_first_sentence(self):
        """Should keep name, first sentence and true length of a 5000-char old result through build()."""
        first = "The first sentence says hello."
        shown = first + " " + ("filler " * 900)[:5000 - len(first) - 1]
        self.assertEqual(len(shown), 5000)
        text = "\n".join(message["content"] for message in self._build_with_oldest(shown))
        self.assertIn("[read_file] (shortened) [5000 chars]", text)
        self.assertIn(first, text)
        self.assertNotIn("filler", text)
        stub = self.store.tool_results(None)[0]["shown"]
        self.assertIn(first, stub)
        self.assertLessEqual(context.estimate(stub), context.RESULT_STUB_TOKENS)


class KeptSpillStub(unittest.TestCase):
    """A kept tool result past the threshold rides as a one-line stub when a spill
    path exists; without one it stays whole, and the store is never rewritten."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def _spilled_tool(self):
        os.environ["HARNESS_TOOL_OUTPUT_LIMIT"] = "4000"
        self.addCleanup(os.environ.pop, "HARNESS_TOOL_OUTPUT_LIMIT", None)
        shown, path = spill.spill("HEAD" + "x" * 5000 + "TAIL", "read_file")
        self.assertTrue(path)
        self.assertGreater(len(shown), context.KEEP_SPILL_THRESHOLD)
        self.store.add("bot", "", calls='[{"id": "c1", "type": "function", '
                                       '"function": {"name": "read_file", "arguments": "{}"}}]')
        self.store.add("tool", shown, call_id="c1")
        return shown, path

    def _tool_content(self, built):
        tools = [message for message in built if message["role"] == "tool"]
        self.assertEqual(len(tools), 1)
        return tools[0]["content"]

    def test_a_kept_message_with_a_spill_path_becomes_a_short_stub(self):
        """Should replace a kept spilled result with a stub shorter than the threshold."""
        shown, path = self._spilled_tool()
        content = self._tool_content(context.build(self.store, "b"))
        self.assertLess(len(content), context.KEEP_SPILL_THRESHOLD)
        self.assertTrue(content.startswith("[read_file] HEAD"))
        self.assertIn(path, content)
        self.assertNotIn("TAIL", content, "only the head rides in the kept conversation")
        self.assertEqual(self.store.messages()[-1]["text"], shown, "build() presents only")

    def test_the_stub_says_the_full_output_can_be_read_with_read_file(self):
        """Should let the model know the full output is readable from the path."""
        _shown, path = self._spilled_tool()
        content = self._tool_content(context.build(self.store, "b"))
        self.assertIn(path, content)
        self.assertIn("read_file", content)
        self.assertNotIn("\n", content, "the stub is one line")

    def test_a_kept_message_without_a_spill_path_is_unchanged(self):
        """Should keep a large result whole when no spill path exists."""
        self.store.add("bot", "", calls='[{"id": "c1", "type": "function", '
                                       '"function": {"name": "shell", "arguments": "{}"}}]')
        self.store.add("tool", "y" * 3000, call_id="c1")
        self.assertEqual(self._tool_content(context.build(self.store, "b")), "y" * 3000)

    def test_a_spill_path_from_a_matching_tool_result_row_also_stubs(self):
        """Should stub from a tool_results row whose shown text matches the kept message."""
        big = "z" * 3000
        self.store.add("bot", "", calls='[{"id": "c1", "type": "function", '
                                       '"function": {"name": "shell", "arguments": "{}"}}]')
        self.store.add("tool", big, call_id="c1")
        self.store.add_tool_result("shell", big, big, "/tmp/spill/xyz.txt")
        content = self._tool_content(context.build(self.store, "b"))
        self.assertLess(len(content), context.KEEP_SPILL_THRESHOLD)
        self.assertTrue(content.startswith("[shell]"))
        self.assertIn("/tmp/spill/xyz.txt", content)


class StaleToolResultsDropped(unittest.TestCase):
    """build() deletes tool_results rows older than the oldest message of the kept
    conversation, so a result rides only while its turn is in view. The spill file
    stays as the fallback for a dropped row's full output."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def _turn(self, n):
        # A turn as the agent stores it: the user message, then the tool result, then the answer.
        self.store.add("user", f"question {n}")
        self.store.add_tool_result(f"tool{n}", f"RESULT-{n}", f"RESULT-{n}")
        self.store.add("bot", f"answer {n}")

    def test_oldest_result_is_gone_after_the_third_turn(self):
        """Should drop turn 1's result once the kept window (2 turns at this window)
        no longer holds turn 1, and keep the results of turns still in view."""
        for n in (1, 2, 3):
            self._turn(n)
        built = context.build(self.store, "Ada", model_window=1024)
        text = "\n".join(message["content"] for message in built)
        self.assertNotIn("RESULT-1", text)
        self.assertEqual([row["name"] for row in self.store.tool_results(None)],
                          ["tool2", "tool3"], "the row itself is deleted, not only hidden")

    def test_a_dropped_rows_spill_file_still_resolves_with_read_file(self):
        """Should keep the spill file on disk when its tool_results row is dropped."""
        os.environ["HARNESS_SPILL_DIR"] = self.dir
        self.addCleanup(os.environ.pop, "HARNESS_SPILL_DIR", None)
        os.environ["HARNESS_TOOL_OUTPUT_LIMIT"] = "1000"
        self.addCleanup(os.environ.pop, "HARNESS_TOOL_OUTPUT_LIMIT", None)
        ws = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, ws, True)
        shown, path = spill.spill("\n".join(f"line {i}" for i in range(1, 200)), "shell")
        self.assertTrue(path)
        self.store.add("user", "question 1")
        self.store.add_tool_result("shell", shown, shown, path)
        self.store.add("bot", "answer 1")
        self._turn(2)
        self._turn(3)
        context.build(self.store, "Ada", model_window=1024)
        self.assertNotIn("shell", [row["name"] for row in self.store.tool_results(None)])
        self.assertTrue(os.path.exists(path), "dropping the row must not delete the spill file")
        self.assertEqual(_ws_read(ws, path, 5, 2), "5: line 5\n6: line 6\n")


class CacheGatedStubbing(unittest.TestCase):
    """Stubbing older tool results waits for the prompt cache to be cold: idle past
    CACHE_IDLE_SECONDS, or a cache miss on the previous request. While the cache
    is warm the results stay verbatim, so the cached bytes do not move."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)

    def _seed(self, count=context.RESULT_KEEP + 3):
        for i in range(count):
            text = f"head{i} " + "x" * 4000 + f" TAIL{i}"
            self.store.add_tool_result(f"tool{i}", text, text)

    def _block(self, built):
        return [m["content"] for m in built if "Earlier tool results" in m["content"]]

    def test_warm_cache_keeps_results_verbatim_and_stable(self):
        self._seed()
        self.store.usage({"at": time.time(), "bot": "b", "model": "m",
                          "prompt_tokens": 1000, "cached_tokens": 900})
        before = self.store.tool_results(None)
        first = self._block(context.build(self.store, "b", model_window=32000))
        second = self._block(context.build(self.store, "b", model_window=32000))
        self.assertEqual(first, second)
        self.assertTrue(first)
        self.assertIn("TAIL0", first[0], "oldest result stays verbatim while the cache is warm")
        self.assertNotIn("(shortened)", first[0])
        self.assertEqual(self.store.tool_results(None), before,
                         "no row may be stubbed while the cache is warm")

    def test_idle_past_cache_lifetime_stubs_old_results(self):
        self._seed()
        self.store.usage({"at": time.time(), "bot": "b", "model": "m",
                          "prompt_tokens": 1000, "cached_tokens": 900})
        old = time.time() - context.CACHE_IDLE_SECONDS - 1
        self.store.db.execute("update tool_results set ts = ?", (old,))
        self.store.db.commit()
        first = self._block(context.build(self.store, "b", model_window=32000))
        self.assertTrue(first)
        self.assertNotIn("TAIL0", first[0])
        self.assertIn("(shortened)", first[0])
        rows = self.store.tool_results(None)
        self.assertIn("(shortened)", rows[0]["shown"])
        self.assertIn("TAIL8", rows[-1]["shown"], "the newest result stays verbatim")

    def test_previous_cache_miss_stubs_old_results(self):
        self._seed()
        self.store.usage({"at": time.time(), "bot": "b", "model": "m",
                          "prompt_tokens": 1000, "cached_tokens": 0})
        first = self._block(context.build(self.store, "b", model_window=32000))
        self.assertTrue(first)
        self.assertNotIn("TAIL0", first[0])
        self.assertIn("(shortened)", first[0])
        self.assertIn("(shortened)", self.store.tool_results(None)[0]["shown"])


if __name__ == "__main__":
    unittest.main()
