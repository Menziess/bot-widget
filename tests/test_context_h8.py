"""Tests for H8: adaptive window scaling of KEEP_TURNS, RESULT_KEEP and CONTEXT_TOKENS.

Three constants that used to be fixed (12 / 6 / 32000) now scale with the context
window the model reports.  Unknown window falls back to today's numbers.

Tests are written first: they fail against the current code, pass after the change.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from acp.schema import TextContentBlock

from harness.agent import context as context_module
from harness.agent.agent import LeanAgent
from harness.agent.context import (
    BUDGET_CHARS,
    CONTEXT_TOKENS,
    RESULT_STUB,
    _adaptive_result_keep,
    _adaptive_result_share,
    _adaptive_schema_budget,
    _token_window,
    build,
    cap_schemas,
    fill_ratio,
    reset_tool_names,
    result_share,
)
from harness.agent.context import (
    KEEP_TURNS as ORIG_KEEP_TURNS,
)
from harness.agent.store import SessionStore
from harness.agent.tools import Tools
from tests.test_h7_diffs import ScriptModel, _Conn

# ── Helper ────────────────────────────────────────────────────────────────

def _count_assistant_turns(context: list[dict]) -> int:
    """How many assistant (bot) turns appear in a built context."""
    return sum(1 for m in context if m["role"] == "assistant")


def _count_user_turns(context: list[dict]) -> int:
    return sum(1 for m in context if m["role"] == "user")


def _seed_store(store: SessionStore, n: int) -> None:
    """Add n user/bot pairs without summary."""
    for i in range(n):
        store.add("user", f"User message number {i}, filler text to make the context larger.")
        store.add("bot", f"Bot response number {i}, also filler to grow the prompt text volume.")


# ── Test: fallback for unknown window ────────────────────────────────────

class TestFallbackUnknownWindow(unittest.TestCase):
    """When the model reports no context window, values fall back to today's numbers."""

    def test_keep_turns_fallback(self):
        """model_window=0 → KEEP_TURNS stays 12."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        _seed_store(store, 100)
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        context = build(store, "Bench", model_window=0)
        # With window=0 the fallback is 32000, KEEP_TURNS=12 → keeps 12*2=24 recent turns.
        self.assertGreaterEqual(_count_assistant_turns(context), 10)

    def test_result_keep_fallback(self):
        """model_window=0 → RESULT_KEEP stays 6 (tool results from recent turns)."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "hi")
        store.add("bot", "hello")
        for i in range(10):
            store.add("bot", "", calls='[{"id": "c%d", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]' % i)
            store.add("tool", f"Result {i}" * 20, call_id=f"c{i}")
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        context = build(store, "Bench", model_window=0)
        full = " ".join(m.get("content", "") for m in context)
        self.assertIn("Result 9", full)
        self.assertNotIn("Earlier tool results", full)

    def test_budget_fallback(self):
        """No model window → BUDGET_CHARS is derived from CONTEXT_TOKENS (32000)."""
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        from harness.agent.context import SYSTEM_TOKENS
        self.assertEqual(BUDGET_CHARS, (32000 - 2048 - SYSTEM_TOKENS) * 4)


# ── Test: small window gives smaller limits ──────────────────────────────

class TestSmallWindow(unittest.TestCase):
    """A small context window scales down KEEP_TURNS and RESULT_KEEP."""

    def test_small_window_fewer_turns(self):
        """8192 window → fewer recent turns than the default 32000 window."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        _seed_store(store, 100)
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        small = build(store, "Bench", model_window=8192)
        large = build(store, "Bench", model_window=128000)
        small_count = _count_assistant_turns(small) + _count_user_turns(small)
        large_count = _count_assistant_turns(large) + _count_user_turns(large)
        self.assertGreater(large_count, small_count,
                           "a larger window must keep more turns than a small one")

    def test_small_window_still_has_turns(self):
        """Even 8192 window should keep at least a few turns (monotonic, not zero)."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        _seed_store(store, 30)
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        context = build(store, "Bench", model_window=8192)
        self.assertGreater(_count_assistant_turns(context), 0,
                           "8192 window must keep at least one assistant turn")


# ── Test: large window gives more room ───────────────────────────────────

class TestLargeWindow(unittest.TestCase):
    """A large context window keeps more recent turns than a small one."""

    def test_large_window_keeps_more(self):
        """128000 window → more turns than 32000 default."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        _seed_store(store, 200)
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        medium = build(store, "Bench", model_window=32000)
        large = build(store, "Bench", model_window=128000)
        medium_count = _count_assistant_turns(medium) + _count_user_turns(medium)
        large_count = _count_assistant_turns(large) + _count_user_turns(large)
        self.assertGreater(large_count, medium_count,
                           "128k window must keep more turns than 32k")


# ── Test: monotonic scaling ──────────────────────────────────────────────

class TestMonotonicScaling(unittest.TestCase):
    """Larger window → more turns, always non-decreasing."""

    def test_monotonic_three_windows(self):
        """Three window sizes: 4k < 32k < 128k, turn counts must be non-decreasing."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        _seed_store(store, 300)
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        counts = []
        for w in (4096, 32000, 128000):
            ctx = build(store, "Bench", model_window=w)
            counts.append(_count_assistant_turns(ctx) + _count_user_turns(ctx))
        self.assertTrue(
            counts[0] <= counts[1] <= counts[2],
            f"turn counts must be monotonic across [4k, 32k, 128k]: {counts}",
        )

    def test_monotonic_token_window(self):
        """_token_window returns model value when > 0, fallback when 0."""
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        self.assertEqual(_token_window(8192), 8192)
        self.assertEqual(_token_window(0), CONTEXT_TOKENS)


# ── Test: environment override still works ───────────────────────────────

class TestEnvOverride(unittest.TestCase):
    """HARNESS_CONTEXT_TOKENS still overrides the fallback."""

    def test_env_sets_fallback_window(self):
        """HARNESS_CONTEXT_TOKENS=64000 → budget and meter use 64000."""
        os.environ["HARNESS_CONTEXT_TOKENS"] = "64000"
        try:
            folder = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, folder, True)
            store = SessionStore(folder)
            _seed_store(store, 200)
            # No model window → env takes over
            medium = build(store, "Bench", model_window=0)
            # 32000 window as comparison
            default = build(store, "Bench", model_window=32000)
            medium_count = _count_assistant_turns(medium) + _count_user_turns(medium)
            default_count = _count_assistant_turns(default) + _count_user_turns(default)
            # 64k env > 32k default → more turns
            self.assertGreaterEqual(medium_count, default_count)
        finally:
            os.environ.pop("HARNESS_CONTEXT_TOKENS", None)


# ── Test: constants unchanged at module level ────────────────────────────

class TestModuleConstants(unittest.TestCase):
    """The module-level constants themselves stay at their original defaults."""

    def test_keep_turns_default(self):
        self.assertEqual(ORIG_KEEP_TURNS, 12)

    def test_result_keep_default(self):
        from harness.agent.context import RESULT_KEEP
        self.assertEqual(RESULT_KEEP, 6)

    def test_context_tokens_default(self):
        self.assertEqual(CONTEXT_TOKENS, 32000)

    def test_stub_unchanged(self):
        self.assertEqual(RESULT_STUB, 160)

    def test_schema_budget_default(self):
        from harness.agent.context import SCHEMA_TOKEN_BUDGET
        self.assertEqual(SCHEMA_TOKEN_BUDGET, 1500)


# ── Test: per-turn tool schema budget ─────────────────────────────────────

def _fat_tools(count: int = 4, desc_chars: int = 2000) -> list[dict]:
    """Tools with long parameter descriptions — the shape MCP servers publish, and what
    the schema budget exists for: built-in schemas carry none. Four tools so the stripped
    structure stays under the 800-character budget a 4096 window gives."""
    return [{"type": "function", "function": {
        "name": f"fat_{i}", "description": "Does a thing.",
        "parameters": {"type": "object",
                       "properties": {"arg": {"type": "string", "description": "y" * desc_chars}},
                       "required": ["arg"]}}}
        for i in range(count)]


class TestSchemaBudget(unittest.TestCase):
    """SCHEMA_TOKEN_BUDGET caps the schema share of the window, so the pinned prefix
    plus the schemas cannot eat the turns' room and force earlier compaction."""

    def test_schema_chars_never_exceed_budget(self):
        """50 turns at a 4096 window: the capped schemas stay within the budget,
        and build() still fills recent turns."""
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        _seed_store(store, 50)
        tools = _fat_tools()
        budget = _adaptive_schema_budget(4096) * 4
        self.assertGreater(len(json.dumps(tools)), budget,
                           "the fixture must start over budget, or the cap is not tested")
        capped = cap_schemas(tools, 4096)
        self.assertLessEqual(len(json.dumps(capped)), budget,
                             "schema characters must never exceed the budget")
        built = build(store, "Bench", model_window=4096, tools=tools)
        self.assertGreater(_count_assistant_turns(built), 0,
                           "the schema share must not starve the turns")

    def test_names_and_required_stay_when_descriptions_shrink(self):
        """Over budget the parameter descriptions go first; names, types and required
        stay, so the model can still call the tools."""
        capped = cap_schemas(_fat_tools(), 4096)
        self.assertEqual({s["function"]["name"] for s in capped}, {f"fat_{i}" for i in range(4)})
        for spec in capped:
            params = spec["function"]["parameters"]
            self.assertIn("arg", params["required"])
            self.assertEqual(params["properties"]["arg"]["type"], "string")
            self.assertLess(len(params["properties"]["arg"].get("description", "")), 2000,
                            "the long description must be cut or dropped")

    def test_turn_count_monotonic_with_schema_budget(self):
        """A larger schema budget lets the schemas keep more room, so the kept turns
        never grow with it."""
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        for i in range(30):
            store.add("user", f"u{i} " + "u" * 8000)
            store.add("bot", f"b{i} " + "b" * 8000)
        counts = []
        original = context_module.SCHEMA_TOKEN_BUDGET
        try:
            context_module.SCHEMA_TOKEN_BUDGET = 500  # small share: schemas trimmed hard
            built = build(store, "Bench", model_window=32000, tools=_fat_tools(6, 20000))
            counts.append(_count_assistant_turns(built) + _count_user_turns(built))
            context_module.SCHEMA_TOKEN_BUDGET = 100000  # large share: schemas kept whole
            built = build(store, "Bench", model_window=32000, tools=_fat_tools(6, 20000))
            counts.append(_count_assistant_turns(built) + _count_user_turns(built))
        finally:
            context_module.SCHEMA_TOKEN_BUDGET = original
        self.assertGreater(counts[0], counts[1],
                           f"turn counts must not grow with the schema budget: {counts}")


# ── Test: a tool that ran drops its schema for the rest of the turn ──────

class RecordingModel(ScriptModel):
    """ScriptModel that records the tool names offered in every request."""

    def __init__(self, scripts=()):
        super().__init__(scripts)
        self.tool_sets: list[set[str]] = []

    def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
        # Definitions ride as system messages now: read the offered names from them.
        offered = []
        for message in messages:
            if message.get("tool_defs") and message.get("content"):
                offered.extend(json.loads(message["content"].split("\n", 1)[1]))
        self.tool_sets.append({spec["function"]["name"]
                               for spec in (offered or list(tools or []))})
        yield from super().stream(messages, tools=tools, stop=stop, opened=opened, tool=tool)


class TestUsedToolSchemaDropped(unittest.IsolatedAsyncioTestCase):
    """A tool that ran correctly in a turn is not re-sent with its schema in that turn."""

    async def test_core_tools_stay_offered_after_they_ran(self):
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(folder, "note.txt"), "w") as fh:
            fh.write("hello")
        calls = [
            {"id": "c1", "type": "function", "function": {
                "name": "read_file", "arguments": json.dumps({"path": os.path.join(folder, "note.txt")})}},
            {"id": "c2", "type": "function", "function": {
                "name": "list_dir", "arguments": json.dumps({"path": folder})}},
        ]
        scripts = [[("tool_calls", calls), ("finish", "tool_calls")],
                   [("text", "Done."), ("finish", "stop")]]
        model = RecordingModel(scripts)
        agent = LeanAgent("st", model, folder=folder)
        agent.on_connect(_Conn())
        opened = await agent.new_session(cwd=folder)
        await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="Read note.txt and list the folder.")])
        self.assertEqual(len(model.tool_sets), 2, "one request per step, two steps")
        first, second = model.tool_sets
        self.assertIn("read_file", first)
        self.assertIn("list_dir", first)
        self.assertIn("read_file", second, "a core tool stays offered: the next step may need it again")
        self.assertIn("list_dir", second)
        self.assertIn("memory_read", second, "a tool the turn's words name stays offered though it did not run")

    async def test_a_failed_tool_keeps_its_schema(self):
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        calls = [{"id": "c1", "type": "function", "function": {
            "name": "read_file", "arguments": json.dumps({"path": os.path.join(folder, "missing.txt")})}}]
        scripts = [[("tool_calls", calls), ("finish", "tool_calls")],
                   [("text", "The file was not found."), ("finish", "stop")]]
        model = RecordingModel(scripts)
        agent = LeanAgent("st", model, folder=folder)
        agent.on_connect(_Conn())
        opened = await agent.new_session(cwd=folder)
        await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="Read missing.txt")])
        self.assertEqual(len(model.tool_sets), 2)
        self.assertIn("read_file", model.tool_sets[1], "a failed run must offer the tool again")

    async def test_a_new_turn_offers_every_tool_again(self):
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(folder, "note.txt"), "w") as fh:
            fh.write("hello")
        calls = [{"id": "c1", "type": "function", "function": {
            "name": "read_file", "arguments": json.dumps({"path": os.path.join(folder, "note.txt")})}}]
        scripts = [[("tool_calls", calls), ("finish", "tool_calls")],
                   [("text", "Done."), ("finish", "stop")],
                   [("text", "You are welcome."), ("finish", "stop")]]
        model = RecordingModel(scripts)
        agent = LeanAgent("st", model, folder=folder)
        agent.on_connect(_Conn())
        opened = await agent.new_session(cwd=folder)
        await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="Read note.txt")])
        await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="Thanks")])
        self.assertEqual(len(model.tool_sets), 3)
        self.assertIn("read_file", model.tool_sets[2], "the next turn offers the tool again")


class TestToolsUsedSet(unittest.TestCase):
    """mark_used / reset_used on the Tools object itself."""

    def test_mark_used_drops_the_schema_and_reset_used_brings_it_back(self):
        tools = Tools()
        names = {spec["function"]["name"] for spec in tools.specs()}
        self.assertIn("vault_list", names)
        tools.mark_used("vault_list")
        names = {spec["function"]["name"] for spec in tools.specs()}
        self.assertNotIn("vault_list", names)
        self.assertIn("list_dir", names, "only the used tool drops")
        tools.mark_used("read_file")
        self.assertIn("read_file", {spec["function"]["name"] for spec in tools.specs()}, "a core tool stays")
        tools.mark_used("computer_press")
        self.assertIn("computer_press", {spec["function"]["name"] for spec in tools.specs()},
                      "a tool that acts stays: a task presses one control after another")
        tools.mark_used("accessibility")
        self.assertIn("accessibility", {spec["function"]["name"] for spec in tools.specs()},
                      "looking at the screen is repeated after every action")
        tools.reset_used()
        self.assertIn("vault_list", {spec["function"]["name"] for spec in tools.specs()})


class TestToolListInStablePrefix(unittest.TestCase):
    """The tool-name line rides in the cacheable prefix while the tool set is unchanged,
    and moves to the per-turn tail when the set changes."""

    def _store(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "What is 2+2?")
        store.add("bot", "4.")
        os.environ.pop("HARNESS_MEMORY_DIR", None)
        return store

    def test_tool_list_in_stable_prefix_when_no_change(self):
        """Two consecutive turns with the same tool set share byte-identical cache-marked
        prefix text, including the Available tools line."""
        store = self._store()
        specs = Tools().specs()
        line = "Available tools: " + ", ".join(sorted(s["function"]["name"] for s in specs))
        first = build(store, "Bench", model_window=8192, tools=specs)
        second = build(store, "Bench", model_window=8192, tools=specs)
        self.assertIn(line, "\n".join(m.get("content", "") for m in first))
        self.assertIn(line, "\n".join(m.get("content", "") for m in second))
        cached_first = [m for m in first if m.get("cache")]
        cached_second = [m for m in second if m.get("cache")]
        self.assertEqual(cached_first, cached_second,
                         "the cacheable prefix must be byte-identical when the tool set is unchanged")
        self.assertIn(line, "\n".join(m.get("content", "") for m in cached_first))

    def test_actual_request_is_byte_identical_when_tool_set_is_unchanged(self):
        """Should send byte-identical Chat Completions and Anthropic requests when the tool
        set is unchanged, even when the caller rebuilds the specs list."""
        from harness.agent.models import AnthropicMessages, ChatCompletions

        store = self._store()
        chat = ChatCompletions("http://127.0.0.1:9/v1", "test-model")
        anthropic = AnthropicMessages("test-model", "fake-key")
        first = build(store, "Bench", model_window=8192, tools=Tools().specs())
        second = build(store, "Bench", model_window=8192, tools=Tools().specs())
        self.assertEqual(chat._request(first, stream=False, tools=Tools().specs()).data,
                         chat._request(second, stream=False, tools=Tools().specs()).data,
                         "the Chat Completions request must not move when the tool set is unchanged")
        self.assertEqual(json.dumps(anthropic._body(first, stream=False, tools=Tools().specs())),
                         json.dumps(anthropic._body(second, stream=False, tools=Tools().specs())),
                         "the Anthropic request must not move when the tool set is unchanged")

    def test_actual_request_system_stays_identical_when_tools_change(self):
        """Should keep the system blocks byte-identical on a hide, with the new tool set
        only in the tail line and the request's tools array."""
        from harness.agent.models import AnthropicMessages, ChatCompletions

        store = self._store()
        chat = ChatCompletions("http://127.0.0.1:9/v1", "test-model")
        anthropic = AnthropicMessages("test-model", "fake-key")
        first = build(store, "Bench", model_window=8192, tools=Tools().specs())
        tools = Tools()
        tools.hide(["browser_tabs"])
        second = build(store, "Bench", model_window=8192, tools=tools.specs())
        first_body = json.loads(chat._request(first, stream=False, tools=Tools().specs()).data)
        second_body = json.loads(chat._request(second, stream=False, tools=tools.specs()).data)
        self.assertEqual(first_body["messages"][0], second_body["messages"][0],
                         "the merged system message must not move on a hide")
        self.assertNotIn("tools", second_body, "definitions ride as system messages, not payload.tools")
        # Only the definition messages, not the merged prompt: its old
        # "Available tools:" line keeps the previous set on purpose.
        defs = "\n".join(m["content"] for m in second_body["messages"]
                         if m.get("content", "").startswith("Tool definitions:"))
        self.assertNotIn("browser_tabs", defs, "the hidden tool leaves the definition messages")
        self.assertEqual(json.dumps(anthropic._body(first, stream=False, tools=Tools().specs())["system"]),
                         json.dumps(anthropic._body(second, stream=False, tools=tools.specs())["system"]),
                         "the Anthropic system blocks must not move on a hide")
        self.assertNotIn("browser_tabs",
                         {tool["name"] for tool in anthropic._body(second, stream=False, tools=tools.specs())["tools"]})

    def test_tool_list_moves_to_tail_when_tools_change(self):
        """Hiding a tool puts the new line in the tail; the previous line stays in the cacheable
        prefix, so the cacheable part does not move."""
        store = self._store()
        first = build(store, "Bench", model_window=8192, tools=Tools().specs())
        tools = Tools()
        tools.hide(["browser_tabs"])
        second = build(store, "Bench", model_window=8192, tools=tools.specs())
        line = "Available tools: " + ", ".join(sorted(s["function"]["name"] for s in tools.specs()))
        self.assertNotIn("browser_tabs", line)
        self.assertIn(line, "\n".join(m.get("content", "") for m in second))
        self.assertNotIn(line, "\n".join(m.get("content", "") for m in second if m.get("cache")),
                         "a changed tool list must not enter the cacheable prefix")
        self.assertIn("Available tools:", "\n".join(m.get("content", "") for m in first if m.get("cache")))
        self.assertEqual([m for m in first if m.get("cache")],
                         [m for m in second if m.get("cache")],
                         "the cacheable prefix must not move when the tool set changes")

    def test_tool_state_is_per_bot_and_per_store_object(self):
        """Should not let one bot's tool set defer another bot's first build, nor a new
        store object on a reused folder inherit the previous object's set."""
        store = self._store()
        build(store, "Ada", model_window=8192, tools=Tools().specs())
        tools = Tools()
        tools.hide(["browser_tabs"])
        line = "Available tools: " + ", ".join(sorted(s["function"]["name"] for s in tools.specs()))
        bench = build(store, "Bench", model_window=8192, tools=tools.specs())
        self.assertIn(line, "\n".join(m.get("content", "") for m in bench if m.get("cache")),
                       "Bench's first build must carry its own set in the prefix, not Ada's")
        other = SessionStore(store.folder)
        self.addCleanup(other.close)
        fresh = build(other, "Bench", model_window=8192, tools=tools.specs())
        self.assertIn(line, "\n".join(m.get("content", "") for m in fresh if m.get("cache")),
                       "a new store object on a reused folder must not inherit the old set")

    def test_reset_tool_names_puts_the_next_set_in_the_prefix(self):
        """Should put the next set in the prefix after reset_tool_names, not defer it."""
        store = self._store()
        build(store, "Bench", model_window=8192, tools=Tools().specs())
        reset_tool_names(store, "Bench")
        tools = Tools()
        tools.hide(["browser_tabs"])
        line = "Available tools: " + ", ".join(sorted(s["function"]["name"] for s in tools.specs()))
        built = build(store, "Bench", model_window=8192, tools=tools.specs())
        self.assertIn(line, "\n".join(m.get("content", "") for m in built if m.get("cache")))

    def test_store_reset_clears_the_tool_state(self):
        """Should put the first set after store.reset() in the prefix, not defer it."""
        store = self._store()
        build(store, "Bench", model_window=8192, tools=Tools().specs())
        store.reset()
        store.add("user", "What is 2+2?")
        store.add("bot", "4.")
        tools = Tools()
        tools.hide(["browser_tabs"])
        line = "Available tools: " + ", ".join(sorted(s["function"]["name"] for s in tools.specs()))
        built = build(store, "Bench", model_window=8192, tools=tools.specs())
        self.assertIn(line, "\n".join(m.get("content", "") for m in built if m.get("cache")))


class TestToolSpecOrderStable(unittest.TestCase):
    """Tool specs come out shared-tools-first, then by name, so registration order cannot move
    the prompt-cache prefix and two turns share their shared specs as a common prefix."""

    def _reversed_tools(self) -> Tools:
        tools = Tools()
        tools.tools = dict(reversed(list(tools.tools.items())))
        return tools

    def test_specs_sorted_regardless_of_registration_order(self):
        """Should return the same byte-identical spec list from either registration order."""
        first = Tools().specs()
        second = self._reversed_tools().specs()
        shared = {"shell", "read_file", "write_file", "edit", "list_dir", "search",
                  "find_files", "list_tools"}
        names = [spec["function"]["name"] for spec in first]
        self.assertEqual(names, sorted(names, key=lambda name: (name not in shared, name)),
                         "shared tools first, then by name")
        self.assertEqual(json.dumps(first), json.dumps(second))

    def test_swapping_tools_between_builds_does_not_move_the_prefix(self):
        """Should build the same prefix when the tools are swapped between two build() calls."""
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "What is 2+2?")
        store.add("bot", "4.")
        first = build(store, "Bench", model_window=8192, tools=Tools().specs())
        second = build(store, "Bench", model_window=8192, tools=self._reversed_tools().specs())
        self.assertEqual(first, second)
        self.assertEqual(
            [message for message in first if message.get("cache")],
            [message for message in second if message.get("cache")],
            "the cached prefix must not move when the tool order swaps")


# ── Test: adaptive result share by fill ratio ────────────────────────────

class TestAdaptiveResultShare(unittest.TestCase):
    """RESULT_SHARE tunes with the fill ratio: high fill stubs older results sooner,
    low fill keeps more of them. Synthetic ratios, no model needed."""

    def _store(self) -> SessionStore:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        return store

    def test_share_thresholds(self):
        """Above 0.7 the share shrinks to 0.15, below 0.5 it expands to 0.45;
        the boundaries themselves and the middle keep the default 0.3."""
        self.assertEqual(result_share(None), 0.3)
        self.assertEqual(result_share(0.7), 0.3)
        self.assertEqual(result_share(0.5), 0.3)
        self.assertEqual(result_share(0.6), 0.3)
        self.assertEqual(result_share(0.71), 0.15)
        self.assertEqual(result_share(0.95), 0.15)
        self.assertEqual(result_share(0.49), 0.45)
        self.assertEqual(result_share(0.0), 0.45)

    def test_high_fill_shrinks_pool_low_fill_expands_it(self):
        """Many unconsumed large results: the 0.15 pool holds fewer stubs than
        the 0.45 pool at the same budget."""
        store = self._store()
        for _ in range(100):
            store.add_tool_result("shell", "word " * 200, "word " * 200, consumed=False)
        high, _ = context_module._tool_result_pool(store, budget=10000, result_keep=1, used=0,
                                                  fill_ratio_value=0.9)
        low, _ = context_module._tool_result_pool(store, budget=10000, result_keep=1, used=0,
                                                  fill_ratio_value=0.2)
        self.assertLess(len(high), len(low),
                        "a high fill must keep less earlier-result text than a low one")
        self.assertLessEqual(len(high), 10000 * 0.15 + 200,
                              "the high-fill text must fit the shrunken pool plus its header")
        self.assertGreater(high.count("(shortened)"), 0)
        self.assertGreater(low.count("(shortened)"), high.count("(shortened)"))

    def test_pool_is_byte_identical_when_the_ratio_is_unchanged(self):
        """Two calls at the same synthetic ratio return the same text and cost."""
        store = self._store()
        store.add_tool_result("read_file", "old " + "word " * 200, "old " + "word " * 200)
        store.add_tool_result("read_file", "newest", "newest")
        for ratio in (0.9, 0.2):
            first = context_module._tool_result_pool(store, budget=10000, result_keep=1, used=0,
                                                     fill_ratio_value=ratio)
            second = context_module._tool_result_pool(store, budget=10000, result_keep=1, used=0,
                                                      fill_ratio_value=ratio)
            self.assertEqual(first, second, f"same ratio {ratio} must rebuild byte-identical text")

    def test_build_is_byte_identical_when_the_ratio_is_unchanged(self):
        """build() at the same ratio twice gives the same request, at both ends of the scale."""
        store = self._store()
        store.add("user", "What is 2+2?")
        store.add("bot", "4.")
        store.add_tool_result("read_file", "old " + "word " * 200, "old " + "word " * 200)
        store.add_tool_result("read_file", "newest", "newest")
        for ratio in (0.9, 0.2):
            self.assertEqual(build(store, "Bench", model_window=32000, fill_ratio_value=ratio),
                             build(store, "Bench", model_window=32000, fill_ratio_value=ratio),
                             f"same ratio {ratio} must build byte-identical requests")

    def test_fill_ratio_remembered_tunes_the_next_build(self):
        """fill_ratio() after an answer tunes the next pool with no explicit ratio:
        a counted 0.9 fill shrinks it, a 0.2 fill expands it."""
        import types

        model = types.SimpleNamespace(context_size=100)
        store = self._store()
        for _ in range(100):
            store.add_tool_result("shell", "word " * 200, "word " * 200, consumed=False)
        self.assertEqual(fill_ratio(90, counted=True, store=store, bot="Bench", model=model), 0.9)
        high, _ = context_module._tool_result_pool(store, budget=10000, result_keep=1, used=0)
        self.assertEqual(fill_ratio(20, counted=True, store=store, bot="Bench", model=model), 0.2)
        low, _ = context_module._tool_result_pool(store, budget=10000, result_keep=1, used=0)
        self.assertLess(len(high), len(low),
                        "the remembered high fill must shrink the pool the next build sees")


# ── Test: adaptive result limits by context window ────────────────────────

class TestAdaptiveResultWindow(unittest.TestCase):
    """RESULT_KEEP and RESULT_SHARE scale with the model's reported window:
    a 16K model gets tighter limits than a 128K one, and both helpers are
    monotonic in the window."""

    def setUp(self):
        os.environ.pop("HARNESS_CONTEXT_TOKENS", None)

    def test_fallback_and_default_window_keep_the_defaults(self):
        """Unknown and 32K windows keep RESULT_KEEP=6 and RESULT_SHARE=0.3."""
        self.assertEqual(_adaptive_result_keep(0), 6)
        self.assertEqual(_adaptive_result_keep(32000), 6)
        self.assertEqual(_adaptive_result_share(0), 0.3)
        self.assertEqual(_adaptive_result_share(32000), 0.3)

    def test_share_and_keep_are_monotonic_in_the_window(self):
        """Larger windows never shrink either limit, and 16K is tighter than 128K."""
        windows = (1024, 4096, 8192, 16384, 32000, 65536, 128000, 256000)
        shares = [_adaptive_result_share(w) for w in windows]
        keeps = [_adaptive_result_keep(w) for w in windows]
        self.assertEqual(shares, sorted(shares), f"shares must be monotonic: {shares}")
        self.assertEqual(keeps, sorted(keeps), f"keeps must be monotonic: {keeps}")
        self.assertLess(_adaptive_result_share(16384), _adaptive_result_share(128000))
        self.assertLess(_adaptive_result_keep(16384), _adaptive_result_keep(128000))
        self.assertTrue(all(0.05 <= share <= 0.5 for share in shares))
        self.assertTrue(all(keep >= 1 for keep in keeps))

    def test_fill_ratio_still_adjusts_the_window_share(self):
        """At the default window the fill tiers match result_share(); they stay
        ordered (and window-monotonic) at other windows."""
        self.assertEqual(_adaptive_result_share(32000, 0.9), 0.15)
        self.assertEqual(_adaptive_result_share(32000, 0.2), 0.45)
        self.assertLess(_adaptive_result_share(128000, 0.9), _adaptive_result_share(128000, 0.2))
        self.assertLess(_adaptive_result_share(16384, 0.9), _adaptive_result_share(128000, 0.9))

    def test_pool_holds_less_for_a_small_window(self):
        """The same budget and results give a smaller pool at 16K than at 128K."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        for _ in range(100):
            store.add_tool_result("shell", "word " * 200, "word " * 200, consumed=False)
        small, _ = context_module._tool_result_pool(store, budget=10000, result_keep=1, used=0,
                                                    model_window=16384)
        large, _ = context_module._tool_result_pool(store, budget=10000, result_keep=1, used=0,
                                                    model_window=128000)
        self.assertLess(len(small), len(large),
                        "a 16K window must hold less earlier-result text than a 128K one")

    def test_build_uses_the_adaptive_share(self):
        """build() consults _adaptive_result_share: forcing a tiny share shrinks
        the earlier-results block the build sends."""
        from unittest.mock import patch

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("user", "What is 2+2?")
        store.add("bot", "4.")
        for i in range(20):
            store.add_tool_result("shell", f"MARK{i} " + "word " * 200, f"MARK{i} " + "word " * 200)
        with patch.object(context_module, "_adaptive_result_share", return_value=0.01):
            tight = build(store, "Bench", model_window=32000)
        with patch.object(context_module, "_adaptive_result_share", return_value=0.45):
            roomy = build(store, "Bench", model_window=32000)
        tight_text = "\n".join(m.get("content", "") for m in tight)
        roomy_text = "\n".join(m.get("content", "") for m in roomy)
        self.assertLess(len(tight_text), len(roomy_text),
                        "build() must shrink with a forced tiny adaptive share")


# ── Test: pre-finish checklist on high fill ──────────────────────────────

class TestPreFinishChecklist(unittest.TestCase):
    """Above FILL_CHECKLIST, build() appends a pre-finish checklist to the last
    user message; below it, nothing changes."""

    def _store(self) -> SessionStore:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        return store

    def _last_user(self, messages: list[dict]) -> str:
        return next(m["content"] for m in reversed(messages) if m["role"] == "user")

    def test_high_fill_appends_checklist_to_last_user_message(self):
        """At 0.9 the last user message carries the checklist; earlier ones do not."""
        store = self._store()
        store.add("user", "First request.")
        store.add("bot", "Done.")
        store.add("user", "Second request.")
        messages = build(store, "Bench", model_window=32000, fill_ratio_value=0.9)
        self.assertIn(context_module.PRE_FINISH_CHECKLIST, self._last_user(messages))
        checklist = context_module.PRE_FINISH_CHECKLIST
        for phrase in ("re-read each file you modified", "run the project's check command",
                       "only then answer"):
            self.assertIn(phrase, checklist)
        first = next(m["content"] for m in messages if m["role"] == "user")
        self.assertNotIn(context_module.PRE_FINISH_CHECKLIST, first)

    def test_low_fill_and_below_threshold_get_no_checklist(self):
        """0.2 and 0.84 leave the last user message exactly as stored; 0.85 appends."""
        store = self._store()
        store.add("user", "Do the work.")
        for ratio, expected in ((0.2, False), (0.84, False), (0.85, True)):
            messages = build(store, "Bench", model_window=32000, fill_ratio_value=ratio)
            self.assertEqual(context_module.PRE_FINISH_CHECKLIST in self._last_user(messages),
                             expected, f"ratio {ratio}")

    def test_remembered_fill_appends_without_explicit_ratio(self):
        """The agent calls build() with no ratio: the last fill_ratio() for the store decides."""
        import types

        store = self._store()
        store.add("user", "Do the work.")
        self.assertEqual(fill_ratio(90, counted=True, store=store, bot="Bench",
                                    model=types.SimpleNamespace(context_size=100)), 0.9)
        messages = build(store, "Bench", model_window=32000)
        self.assertIn(context_module.PRE_FINISH_CHECKLIST, self._last_user(messages))

    def test_no_user_message_still_builds(self):
        """High fill with no user message appends nothing and does not raise."""
        store = self._store()
        store.add("bot", "Hello.")
        messages = build(store, "Bench", model_window=32000, fill_ratio_value=0.9)
        self.assertNotIn(context_module.PRE_FINISH_CHECKLIST,
                          "\n".join(m.get("content", "") for m in messages))


if __name__ == "__main__":
    unittest.main()
