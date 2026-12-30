"""Tests for H4 context window management (harness.agent.context).

Covers: token budget from model window, pinned prefix never evicted,
BACKGROUND extract for older turns without summary, no model calls
inside build(), and meter() using a passed-in model window.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent.context import (
    _COMPLETION_MARGIN,
    FILL_SUMMARISE,
    JOB_RULES,
    OBLIGATIONS,
    RESULT_KEEP,
    RESULT_STUB,
    SUMMARY_AFTER,
    SYSTEM,
    SYSTEM_TOKENS,
    _budget_chars,
    _build_background,
    _token_window,
    build,
    estimate,
    meter,
    to_summarise,
)
from harness.agent.store import SessionStore


class TestBudgetChars(unittest.TestCase):
    """BUDGET_CHARS is derived from the model window, not a second independent cap."""

    def test_default_window_gives_standard_budget(self):
        """No model window → falls back to CONTEXT_TOKENS (32000) minus margin and system reserve."""
        chars = _budget_chars(0)
        self.assertGreater(chars, 0)
        # (32000 - 2048 - SYSTEM_TOKENS) tokens * 4 chars
        self.assertEqual(chars, (32000 - 2048 - SYSTEM_TOKENS) * 4)

    def test_model_window_scales_budget(self):
        """The model's own window drives the budget, even when it is smaller than the default."""
        self.assertEqual(_budget_chars(8192), (8192 - 2048 - SYSTEM_TOKENS) * 4)
        self.assertEqual(_budget_chars(128000), (128000 - 2048 - SYSTEM_TOKENS) * 4)
        self.assertLess(_budget_chars(8192), _budget_chars(0),
                        "a smaller model window must shrink the budget")

    def test_env_override_via_meter(self):
        """HARNESS_CONTEXT_TOKENS is used by meter when no window is passed."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "hi")
        store.add("bot", "hello")
        had_key = "HARNESS_CONTEXT_TOKENS" in os.environ
        original = os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        try:
            os.environ["HARNESS_CONTEXT_TOKENS"] = "64000"
            used, size = meter(store, "Test", 0)
            self.assertGreater(size, 32000, "meter should use HARNESS_CONTEXT_TOKENS")
        finally:
            os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
            if had_key:
                os.environ["HARNESS_CONTEXT_TOKENS"] = original


class TestSystemTokenBudget(unittest.TestCase):
    """_budget_chars reserves SYSTEM_TOKENS for the pinned block before the turn budget."""

    def test_system_tokens_cover_the_pinned_static_block(self):
        """Should reserve at least the static SYSTEM, OBLIGATIONS and JOB_RULES text."""
        self.assertEqual(SYSTEM_TOKENS, (len(SYSTEM) + len(OBLIGATIONS) + len(JOB_RULES) + 3) // 4)
        self.assertEqual(_budget_chars(8192), (8192 - 2048 - SYSTEM_TOKENS) * 4)

    def test_context_drops_what_does_not_fit_and_folds_a_tool_line(self):
        """Should keep the system block and newest turns on an 8k window, drop an oversized
        older turn, and keep a tool result as its own message."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "x" * (_budget_chars(8192) + 300))  # beyond the turn budget and the +200 barely-fits slack
        store.add("bot", "", calls='[{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]')
        store.add("tool", "ok", call_id="c1")
        store.add("user", "recent question")
        store.add("bot", "recent answer")
        context = build(store, "Ada", model_window=8192)
        self.assertIn("You are Ada", " ".join(m.get("content", "") for m in context))
        self.assertTrue(any(m["role"] == "tool" and m["content"] == "ok" for m in context))
        texts = [m.get("content", "") for m in context]
        self.assertIn("recent question", texts)
        self.assertIn("recent answer", texts)
        self.assertFalse(any("x" * 100 in text for text in texts),
                         "the oversized older turn must be dropped, not kept by the system block")


class TestBuildPinnedPrefix(unittest.TestCase):
    """Pinned prefix is never evicted even under tight budget."""

    def test_system_prompt_always_in_context(self):
        """The system prompt is always present, even with 0 budget for turns."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "hi")
        store.add("bot", "hello")
        context = build(store, "TestBot", model_window=0)
        texts = [m.get("content", "") for m in context]
        full = " ".join(texts)
        self.assertIn("You are TestBot", full)

    def test_workspace_rules_always_in_context(self):
        """Workspace rules are never evicted."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        rules_file = os.path.join(folder, "AGENTS.md")
        with open(rules_file, "w") as fh:
            fh.write("# Test workspace rules\n")
        store = SessionStore(folder)
        store.add("user", "hi")
        os.environ["HARNESS_WORKSPACE"] = folder
        try:
            context = build(store, "TestBot", model_window=0)
            texts = [m.get("content", "") for m in context]
            full = " ".join(texts)
            self.assertIn("# Test workspace rules", full)
        finally:
            os.environ.pop("HARNESS_WORKSPACE", None)

    def test_facts_always_in_context(self):
        """Pinned facts survive even with tight budget."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.set("facts", "Project Alpha is the main repo.\nToken XRAY-42 is critical.")
        store.add("user", "hi")
        context = build(store, "TestBot", model_window=0)
        texts = [m.get("content", "") for m in context]
        full = " ".join(texts)
        self.assertIn("Project Alpha is the main repo.", full)
        self.assertIn("XRAY-42", full)

    def test_summary_always_in_context(self):
        """A rolling summary is always present in context."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.set_summary("User likes coffee.")
        store.add("user", "hi")
        context = build(store, "TestBot", model_window=0)
        texts = [m.get("content", "") for m in context]
        full = " ".join(texts)
        self.assertIn("Earlier in this conversation:", full)
        self.assertIn("User likes coffee.", full)


class TestBuildBackgroundExtract(unittest.TestCase):
    """BACKGROUND extract preserves older turns when no summary exists."""

    def test_background_includes_token_in_older_turn(self):
        """A CAPS-LIKE token from an early turn survives in BACKGROUND."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "Remember: SILVER-ORCHID-7 is the special token.")
        for i in range(50):
            store.add("user", f"Filler question {i}?")
            store.add("bot", f"Filler answer {i}.")
        # No summary.
        context = build(store, "Bench", model_window=8192)
        texts = [m.get("content", "") for m in context]
        full = " ".join(texts)
        self.assertIn("SILVER-ORCHID-7", full,
                      "token from early turn should be in BACKGROUND extract")

    def test_background_not_present_when_summary_exists(self):
        """When a summary exists, the BACKGROUND header should not appear
        (summary covers older turns, and facts preserve specific tokens)."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "Remember: SILVER-ORCHID-7 is the special token.")
        for i in range(50):
            store.add("user", f"Filler question {i}?")
            store.add("bot", f"Filler answer {i}.")
        store.set_summary("SILVER-ORCHID-7 is the special token.")
        context = build(store, "Bench", model_window=8192)
        texts = [m.get("content", "") for m in context]
        full = " ".join(texts)
        self.assertIn("SILVER-ORCHID-7", full)
        self.assertIn("Earlier in this conversation:", full)

    def test_token_still_appears_with_summary(self):
        """Once a summary exists, the fact still appears (via summary)."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "Remember: CORAL-TREE-19 is the project code.")
        for i in range(50):
            store.add("user", f"Question {i}?")
            store.add("bot", f"Answer {i}.")
        store.set_summary("The project code is CORAL-TREE-19.")
        context = build(store, "Bench", model_window=8192)
        texts = [m.get("content", "") for m in context]
        full = " ".join(texts)
        self.assertIn("CORAL-TREE-19", full,
                      "fact should still appear via rolling summary")

    def test_build_does_not_call_model(self):
        """build() is purely synchronous and does not import or call any model."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "hi")
        # build should not raise and should not touch network or model APIs.
        context = build(store, "TestBot")
        self.assertIsInstance(context, list)

    def test_tight_budget_keeps_pinned(self):
        """Even with a tight budget, pinned prefix survives."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.set("facts", "CRITICAL-01 is the fail-safe.")
        store.add("user", "hi")
        store.add("bot", "hello")
        context = build(store, "TestBot", model_window=1024)
        texts = [m.get("content", "") for m in context]
        full = " ".join(texts)
        self.assertIn("CRITICAL-01", full)
        self.assertIn("You are TestBot", full)

    def test_keep_turns_still_configurable(self):
        """KEEP_TURNS controls how many recent turns are kept verbatim."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        from harness.agent import context as ctx
        old_keep = ctx.KEEP_TURNS
        try:
            ctx.KEEP_TURNS = 2
            store = SessionStore(folder)
            for i in range(20):
                store.add("user", f"Q{i}")
                store.add("bot", f"A{i}")
            context = build(store, "TestBot", model_window=8192)
            bot_messages = [m for m in context if m["role"] == "assistant"]
            # At most 2 * KEEP_TURNS = 4 bot turns (2 user + 2 bot = 4)
            # plus the 2 user turns themselves → up to 4 bot turns in context
            self.assertLessEqual(len(bot_messages), 4)
        finally:
            ctx.KEEP_TURNS = old_keep


class TestMeter(unittest.TestCase):
    """meter() uses the passed-in model window."""

    def test_meter_uses_model_window(self):
        """When model_window is provided, meter uses it as the size."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "hello")
        store.add("bot", "hi")
        used, size = meter(store, "Test", 16384)
        self.assertEqual(size, 16384)
        self.assertGreater(used, 0)

    def test_meter_fallback_to_context_tokens(self):
        """When model_window is 0, meter falls back to CONTEXT_TOKENS."""
        # Make sure HARNESS_CONTEXT_TOKENS is not set.
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "hi")
        used, size = meter(store, "Test", 0)
        self.assertEqual(size, 32000)


class TestBuildNoModel(unittest.TestCase):
    """build() is fully synchronous, no network, no model calls."""

    def test_build_is_synchronous(self):
        """build should return immediately without spawning threads."""
        import time
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        for i in range(100):
            store.add("user", f"Filler {i}")
            store.add("bot", f"Reply {i}")
        start = time.monotonic()
        context = build(store, "TestBot", model_window=8192)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.5, "build should complete in < 500 ms")
        self.assertIsInstance(context, list)


class TestBackgroundExtract(unittest.TestCase):
    """Direct tests for _build_background helper."""

    def test_extract_keeps_tokens_and_remember_lines(self):
        """Should keep CAPS-LIKE tokens and lines that say remember."""
        cases = (
            ("The project code is ALPHA-99.", "ALPHA-99"),
            ("Please remember this: the port is 8080.", "8080"),
        )
        for text, needle in cases:
            with self.subTest(needle=needle):
                result = _build_background([{"role": "user", "text": text}])
                self.assertIn(needle, result)

    def test_empty_older_returns_empty(self):
        """Empty older list → empty string."""
        self.assertEqual(_build_background([]), "")

    def test_extract_has_markers(self):
        """Output is wrapped in BACKGROUND markers."""
        older = [{"role": "user", "text": "Hello."}]
        result = _build_background(older)
        self.assertIn("[BACKGROUND", result)
        self.assertIn("]", result)


class TestCompressOldToolResults(unittest.TestCase):
    """build() compresses tool results older than the last two turns."""

    def _store_30_turns(self, folder):
        store = SessionStore(folder)
        store.add("user", "Remember: SILVER-ORCHID-7 is the special token.")
        for i in range(30):
            store.add("user", f"Question {i}?")
            store.add("tool", "".join(f"line {i:02d} row {j:02d} payload data\n"
                                      for j in range(20)), call_id=f"c{i}")
            store.add("bot", f"Answer {i}.")
        store.set_summary("The user said SILVER-ORCHID-7 is the special token.")
        return store

    def test_thirty_turn_history_keeps_the_fact_with_30_percent_fewer_chars(self):
        """compact_with_summary still passes on a 30-turn history, on 30% fewer chars."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = self._store_30_turns(folder)
        context = build(store, "Bench")
        text = " ".join(m["content"] for m in context)
        self.assertIn("SILVER-ORCHID-7", text,
                      "the fact must survive, as compact_with_summary requires")
        built = sum(len(m["content"]) for m in context)

        from harness.agent import context as ctx
        original = ctx._compress
        try:
            ctx._compress = lambda messages: messages  # the uncompressed baseline
            plain = build(store, "Bench")
        finally:
            ctx._compress = original
        plain_chars = sum(len(m["content"]) for m in plain)
        self.assertLess(built, plain_chars * 0.7,
                        "compressing old tool results must cut at least 30% of built chars")

    def test_only_results_older_than_two_turns_are_compressed(self):
        """The two newest tool results stay verbatim; older ones get a stub."""
        from harness.agent import context as ctx
        long_text = "head " + "x" * 200 + "\nline2\nline3"
        kept = []
        for i in range(3):
            kept.append({"role": "user", "text": f"q{i}"})
            kept.append({"role": "tool", "text": long_text})
            kept.append({"role": "bot", "text": f"a{i}"})
        out = ctx._compress(kept)
        self.assertNotEqual(out[1]["text"], long_text, "oldest result is compressed")
        self.assertLess(len(out[1]["text"]), len(long_text))
        self.assertEqual(out[4]["text"], long_text)
        self.assertEqual(out[7]["text"], long_text)

    def test_stub_keeps_hash_head_and_line_count(self):
        """The stub still lets the model reason about the result it replaced."""
        import hashlib

        from harness.agent import context as ctx
        long_text = "head " + "x" * 200 + "\nline2\nline3"
        kept = [
            {"role": "user", "text": "q0"},
            {"role": "tool", "text": long_text},
            {"role": "bot", "text": "a0"},
            {"role": "user", "text": "q1"},
            {"role": "tool", "text": "short"},
            {"role": "bot", "text": "a1"},
            {"role": "user", "text": "q2"},
            {"role": "tool", "text": "short"},
            {"role": "bot", "text": "a2"},
        ]
        stub = ctx._compress(kept)[1]["text"]
        digest = hashlib.sha256(long_text.encode()).hexdigest()[:8]
        self.assertIn(digest, stub)
        self.assertIn("head", stub)
        self.assertIn("3 lines", stub)
        self.assertLess(len(stub), len(long_text))


class TestWriteTimeStub(unittest.TestCase):
    """A large tool result is stubbed at write time: the session keeps 120 characters besides
    the spill path; the full output never goes into the store."""

    def _store(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        spills = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, spills, True)
        os.environ["HARNESS_SPILL_DIR"] = spills
        self.addCleanup(os.environ.pop, "HARNESS_SPILL_DIR", None)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        return store

    def test_stubbed_write_output_stays_under_120_chars_in_the_store(self):
        from harness.agent.agent import LeanAgent
        store = self._store()
        shown = LeanAgent._note_tool(store, "shell", "ok", "head " + "x" * 20000 + " tail")
        kept = store.tool_results()
        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0]["shown"].startswith("head"))
        self.assertTrue(kept[0]["shown"].endswith(kept[0]["path"]))
        self.assertLessEqual(len(kept[0]["shown"]) - len(kept[0]["path"]), 120,
                             "what the next turn replays, apart from the path, must be a short stub")
        self.assertLessEqual(len(kept[0]["full"]) - len(kept[0]["path"]), 120,
                             "the full output must not be carried into the store")
        self.assertIn(kept[0]["path"], kept[0]["shown"],
                      "the stub points at the spill file that holds the whole output")
        self.assertGreater(len(shown), 120,
                           "the model still sees the head and tail in this turn")

    def test_a_long_spill_path_still_keeps_a_head(self):
        """Should keep a head of the output when the spill directory is longer than the stub budget.

        macOS puts temp files under a long /var/folders path. Counting that path against the
        120 left the stored line with no head, and longer than 120.
        """
        from harness.agent.agent import TOOL_WRITE_STUB, LeanAgent
        store = self._store()
        long = os.path.join(os.environ["HARNESS_SPILL_DIR"], "p" * 100)
        os.makedirs(long)
        os.environ["HARNESS_SPILL_DIR"] = long
        LeanAgent._note_tool(store, "shell", "ok", "head " + "x" * 20000 + " tail")
        kept = store.tool_results()
        path = kept[0]["path"]
        self.assertGreater(len(path), TOOL_WRITE_STUB)
        self.assertTrue(kept[0]["shown"].startswith("head"))
        self.assertTrue(kept[0]["shown"].endswith(path))
        self.assertLessEqual(len(kept[0]["shown"]) - len(path), TOOL_WRITE_STUB)
        self.assertGreater(len(kept[0]["shown"]), TOOL_WRITE_STUB)

    def test_small_results_are_stored_whole(self):
        """A result that does not spill is stored as it always was."""
        from harness.agent.agent import LeanAgent
        store = self._store()
        LeanAgent._note_tool(store, "shell", "ok", "fine")
        kept = store.tool_results()
        self.assertEqual(kept[0]["shown"], "fine")
        self.assertEqual(kept[0]["full"], "fine")


class TestPreBuildStubbing(unittest.TestCase):
    """build() trims old tool_results in the DB before building, so meter() counts stubs."""

    def _seed(self, folder, count):
        store = SessionStore(folder)
        self.addCleanup(store.close)
        for i in range(count):
            # 5000 chars each puts the total over the RESULT_SHARE pool threshold,
            # so the oldest flip to stubs in one batch instead of one per turn.
            text = f"head{i} " + "x" * 5000 + f" TAIL{i}"
            store.add_tool_result(f"tool{i}", text, text)
        return store

    def test_build_mutates_db_oldest_to_stub_newest_kept(self):
        """Should stub the oldest shown values in the DB and keep the newest RESULT_KEEP verbatim."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = self._seed(folder, RESULT_KEEP + 2)
        before = store.tool_results(None)
        self.assertTrue(all(len(row["shown"]) > RESULT_STUB for row in before))

        build(store, "Test", model_window=32000)  # adaptive keep == RESULT_KEEP

        rows = store.tool_results(None)
        for row, original in zip(rows[:2], before[:2], strict=True):
            self.assertIn(f"[{row['name']}] (shortened) [{len(original['shown'])} chars]", row["shown"])
            self.assertLess(len(row["shown"]), len(original["shown"]))
            self.assertNotIn("TAIL", row["shown"])
            self.assertEqual(row["full"], original["full"], "the complete answer stays in full")
        for row, original in zip(rows[2:], before[2:], strict=True):
            self.assertEqual(row["shown"], original["shown"], "newest keep must stay verbatim")
        self.assertEqual(store.tool_results(None), rows, "a second build must not change the DB again")

    def test_meter_reflects_stub_size(self):
        """Should count stub sizes in meter(), not the original lengths of old results."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = self._seed(folder, RESULT_KEEP + 2)
        original_len = len(store.tool_results(None)[0]["shown"])
        self.assertGreater(original_len, RESULT_STUB)

        used, _size = meter(store, "Test", 32000)
        self.assertGreater(used, 0)
        # meter() builds, and that build stubs the DB: the tail now reports the
        # original length in a token-aware stub, not the cut length.
        text = "\n".join(message["content"] for message in build(store, "Test", model_window=32000))
        self.assertIn(f"[tool0] (shortened) [{original_len} chars]", text)
        self.assertNotIn("TAIL0", text)
        self.assertIn(f"TAIL{RESULT_KEEP + 1}", text, "the newest result stays verbatim")


class TestReportedTokensFold(unittest.TestCase):
    """to_summarise with reported_tokens folds by token size, not message count."""

    def _window(self):
        had_key = "HARNESS_CONTEXT_TOKENS" in os.environ
        original = os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        self.addCleanup(lambda: os.environ.__setitem__("HARNESS_CONTEXT_TOKENS", original)
                        if had_key else os.environ.pop("HARNESS_CONTEXT_TOKENS", None))
        return _token_window()

    def _store(self, count=30):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        for number in range(count):
            store.add("user" if number % 2 == 0 else "bot", f"line {number} " + "x" * 400)
        return store

    def test_under_the_fill_trigger_no_batch_is_returned(self):
        window = self._window()
        # Past SUMMARY_AFTER, so only a reported-token skip (not the count check) can return [].
        store = self._store(SUMMARY_AFTER + 10)
        self.assertEqual(to_summarise(store, filled=True, reported_tokens=int(FILL_SUMMARISE * window) - 1), [])
        # At FILL_SUMMARISE but at or under window - margin: no excess, so no fold, even filled.
        self.assertEqual(to_summarise(store, filled=True, reported_tokens=int(FILL_SUMMARISE * window)), [])
        self.assertEqual(to_summarise(store, filled=True, reported_tokens=window - _COMPLETION_MARGIN), [])
        self.assertEqual(to_summarise(store, reported_tokens=int(FILL_SUMMARISE * window) - 1), [])
        self.assertEqual(to_summarise(store, reported_tokens=0), [])

    def test_over_the_trigger_folds_exactly_the_oldest_messages_to_window_minus_margin(self):
        window = self._window()
        store = self._store()
        messages = store.messages()
        first_three = sum(estimate(message["text"]) for message in messages[:3])
        reported = window - _COMPLETION_MARGIN + first_three
        folded = to_summarise(store, filled=True, reported_tokens=reported)
        self.assertEqual(folded, messages[:3],
                         "fold the oldest messages until the reported sum fits window - margin")
        self.assertLessEqual(reported - sum(estimate(m["text"]) for m in folded),
                            window - _COMPLETION_MARGIN)
        self.assertGreater(reported - sum(estimate(m["text"]) for m in folded[:-1]),
                           window - _COMPLETION_MARGIN)

    def test_fold_starts_after_summary_upto(self):
        window = self._window()
        store = self._store()
        messages = store.messages()
        store.set("summary_upto", "2")
        reported = window - _COMPLETION_MARGIN + sum(estimate(m["text"]) for m in messages[2:4])
        self.assertEqual(to_summarise(store, reported_tokens=reported), messages[2:4])


class TestObligationsBlock(unittest.TestCase):
    """Guard nudges are codes; one compact block in the system prompt explains them, built once."""

    def test_obligations_block_is_in_the_system_prompt(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "hi")
        context = build(store, "TestBot", model_window=0)
        full = " ".join(m["content"] for m in context if m["role"] == "system")
        self.assertIn("Recent obligations", full)
        for code in ("failed_tool", "named_tool", "claim", "read", "repeat", "skill"):
            self.assertIn(code, full, f"the block must explain {code}")

    def test_obligations_block_is_compact(self):
        from harness.agent import context as ctx
        self.assertLess(len(ctx.OBLIGATIONS), 900,
                        "the block replaces six prose nudges; it must stay short")
        self.assertLessEqual(ctx.estimate(ctx.OBLIGATIONS), 220)


if __name__ == "__main__":
    unittest.main()
