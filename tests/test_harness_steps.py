"""Harness action 5: a configurable step limit (default 30) and a stop on the same call repeated."""

import copy
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from acp.schema import AgentMessageChunk, TextContentBlock

from harness.agent import agent as agent_module
from harness.agent.agent import LeanAgent
from harness.agent.tools import Tool, ToolError
from harness.agent.turn import LoopDetector, Step, StopRule
from tests.answers import on_screen
from tests.test_h7_diffs import ScriptModel, _Conn


def _call(i, name="ping", **args):
    return {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class Steps(unittest.IsolatedAsyncioTestCase):
    async def _run(self, scripts, extra=None, **env):
        for key, value in env.items():
            os.environ[key] = value
            self.addCleanup(os.environ.pop, key, None)
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = ScriptModel(scripts)
        agent = LeanAgent("st", model, folder=folder)
        conn = _Conn()
        self.conn = conn
        agent.on_connect(conn)
        self.pings = []
        agent.tools.add(Tool("ping", "x", {"type": "object", "properties": {"n": {"type": "integer"}}},
                             lambda a: self.pings.append(a) or "pong"))
        for name, run in extra or []:
            agent.tools.add(Tool(name, "x", {"type": "object", "properties": {"n": {"type": "integer"}}}, run))
        opened = await agent.new_session(cwd=folder)
        await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="go")])
        text = on_screen(u for _s, u in conn.updates)
        return agent, model, text

    def test_default_is_two_hundred(self):
        self.assertEqual(agent_module.MAX_STEPS, 200)

    async def test_a_long_task_of_different_calls_runs_past_six_steps(self):
        scripts = [[("tool_calls", [_call(i, n=i)]), ("finish", "tool_calls")] for i in range(10)]
        scripts.append([("text", "all done"), ("finish", "stop")])
        _agent, _model, text = await self._run(scripts)
        self.assertEqual(len(self.pings), 10)
        self.assertIn("all done", text)

    async def test_the_same_call_three_times_in_a_row_stops_the_run(self):
        scripts = [[("tool_calls", [_call(i, n=1)]), ("finish", "tool_calls")] for i in range(10)]
        agent, model, text = await self._run(scripts)
        # The third identical call runs, the budget trips, the model is nudged onto a different path,
        # and the turn stops when the same budget trips again: four steps, four of them the ping.
        self.assertEqual(len(self.pings), 4)
        self.assertEqual(len(model.scripts), 6)  # four tool steps, the nudge step and the closing step
        self.assertIn("same arguments 3 times in a row", text)

    async def test_two_calls_alternating_stop_the_run(self):
        scripts = [[("tool_calls", [_call(i, n=i % 2)]), ("finish", "tool_calls")] for i in range(20)]
        _agent, _model, text = await self._run(scripts)
        self.assertEqual(len(self.pings), 13)  # two new, ten with nothing new, one on the nudge step
        self.assertIn("without anything new", text)

    async def test_a_model_failure_while_the_summary_runs_is_tried_again_after_it(self):
        import asyncio

        from harness.agent.models import ModelError
        order = []

        async def summary():
            await asyncio.sleep(0.2)
            order.append("summary done")

        class Failing(ScriptModel):
            def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
                order.append("request")
                return super().stream(messages, tools, stop, opened, tool)

        def fail(stop):
            raise ModelError("The model server failed: Context size has been exceeded.")
            yield

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        model = Failing([fail, [("text", "fine"), ("finish", "stop")]])
        agent = LeanAgent("st", model, folder=folder)
        conn = _Conn()
        agent.on_connect(conn)
        opened = await agent.new_session(cwd=folder)
        agent._summary_task = asyncio.ensure_future(summary())
        with mock.patch("harness.agent.context.SUMMARY_WAIT_S", 0.05):
            await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="go")])
        text = on_screen(u for _s, u in conn.updates)
        # The retry must not wait for the summary (a real summary waits on _stream_idle, set only
        # in the answer's finally): it goes at once, and the summary finishes afterwards.
        self.assertEqual(order[:2], ["request", "request"])
        self.assertIn("fine", text)

    async def test_a_retry_after_a_refused_prompt_runs_its_tool_calls(self):
        from harness.agent.models import ModelError

        def refuse(stop):
            raise ModelError("HTTP 429: too many tokens")
            yield

        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = ScriptModel([refuse, [("tool_calls", [_call(1, n=1)]), ("finish", "tool_calls")],
                             [("text", "fine"), ("finish", "stop")]])
        agent = LeanAgent("st", model, folder=folder)
        conn = _Conn()
        agent.on_connect(conn)
        pings = []
        agent.tools.add(Tool("ping", "x", {"type": "object", "properties": {"n": {"type": "integer"}}},
                             lambda a: pings.append(a) or "pong"))
        opened = await agent.new_session(cwd=folder)
        store = agent.stores[opened.session_id]
        for i in range(4):
            store.add("user" if i % 2 == 0 else "bot", f"old {i}")
        response = await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="go")])
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertEqual(len(pings), 1)
        self.assertIn("fine", on_screen(u for _s, u in conn.updates))
        self.assertNotIn("old 0", [m["text"] for m in store.messages()])

    async def _seeded(self, scripts, context_size=32768):
        """An agent over *scripts* with four stored turns behind the new prompt."""
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)

        class Counting(ScriptModel):
            def __init__(self, scripts):
                super().__init__(scripts)
                self.stream_calls = 0
                self.complete_calls = 0
                self.order = []
                self.stream_requests = []
                self.complete_requests = []

            def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
                self.stream_calls += 1
                self.order.append("stream")
                self.stream_requests.append(copy.deepcopy(messages))
                yield from super().stream(messages, tools, stop, opened, tool)

            def complete(self, messages):
                self.complete_calls += 1
                self.order.append("complete")
                self.complete_requests.append(copy.deepcopy(messages))
                return super().complete(messages)

        model = Counting(scripts)
        model.context_size = context_size
        agent = LeanAgent("st", model, folder=folder)
        conn = _Conn()
        agent.on_connect(conn)
        opened = await agent.new_session(cwd=folder)
        store = agent.stores[opened.session_id]
        for i in range(4):
            store.add("user" if i % 2 == 0 else "bot", f"old {i}")
        return agent, model, conn, opened.session_id, store

    async def test_a_context_length_400_condenses_and_retries(self):
        from harness.agent.models import ModelError

        def refuse(stop):
            raise ModelError("HTTP 400: context length exceeded: prompt is too long")
            yield

        agent, model, conn, session_id, store = await self._seeded(
            [refuse, [("text", "fine"), ("finish", "stop")]])
        response = await agent.prompt(session_id, [TextContentBlock(type="text", text="go")])
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertIn("fine", on_screen(u for _s, u in conn.updates))
        self.assertEqual(model.stream_calls, 2, "one refused request, then the retried one")
        self.assertNotIn("old 0", [m["text"] for m in store.messages()],
                         "condensation removed the oldest turns")

    async def test_a_condense_appends_to_the_failed_request_instead_of_reprefilling(self):
        from harness.agent.context import CONDENSE_PROMPT
        from harness.agent.models import ModelError

        def refuse(stop):
            raise ModelError("HTTP 400: context length exceeded: prompt is too long")
            yield

        agent, model, conn, session_id, store = await self._seeded(
            [refuse, [("text", "fine"), ("finish", "stop")]])
        response = await agent.prompt(session_id, [TextContentBlock(type="text", text="go")])
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertEqual(model.complete_calls, 1, "one condensation, on top of the failed request")
        condensed = model.complete_requests[0]
        # The condense request is the failed request byte for byte, plus one trailing question:
        # the fake model sees no second full prefill.
        self.assertEqual(condensed[:-1], model.stream_requests[0])
        self.assertEqual(len(condensed), len(model.stream_requests[0]) + 1)
        final = condensed[-1]
        self.assertEqual(final["role"], "user")
        self.assertIn(CONDENSE_PROMPT, final["content"])
        self.assertIn("old 0", final["content"])  # the oldest turns the condense covers
        self.assertNotIn("old 0", [m["text"] for m in store.messages()],
                         "condensation removed the oldest turns")

    async def test_a_template_404_condenses_and_retries(self):
        from harness.agent.models import ModelError

        def refuse(stop):
            raise ModelError("HTTP 404: chat template does not support tool calls")
            yield

        agent, model, conn, session_id, store = await self._seeded(
            [refuse, [("text", "fine"), ("finish", "stop")]])
        response = await agent.prompt(session_id, [TextContentBlock(type="text", text="go")])
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertIn("fine", on_screen(u for _s, u in conn.updates))
        self.assertNotIn("old 0", [m["text"] for m in store.messages()])

    async def test_a_non_context_400_is_refused_without_condensing(self):
        from harness.agent.models import ModelError

        def refuse(stop):
            raise ModelError("HTTP 400: unknown field in request")
            yield

        agent, model, conn, session_id, store = await self._seeded(
            [refuse, [("text", "fine"), ("finish", "stop")]])
        response = await agent.prompt(session_id, [TextContentBlock(type="text", text="go")])
        self.assertEqual(response.stop_reason, "refusal")
        self.assertIn("HTTP 400", response.field_meta["error"])
        self.assertEqual(model.stream_calls, 1, "no retry after a non-context 400")
        self.assertEqual(model.complete_calls, 0, "no condensation was attempted")
        self.assertIn("old 0", [m["text"] for m in store.messages()], "history is untouched")

    async def test_a_full_window_condenses_before_the_first_request(self):
        # A tiny window makes fill_ratio pass FILL_CONDENSE on the stored turns alone.
        agent, model, conn, session_id, store = await self._seeded(
            [[("text", "fine"), ("finish", "stop")]], context_size=100)
        for i in range(26):  # past the keep batch, so the proactive fold has room to work
            store.add("user" if i % 2 == 0 else "bot", f"line {i}")
        response = await agent.prompt(session_id, [TextContentBlock(type="text", text="go")])
        self.assertEqual(response.stop_reason, "end_turn")
        self.assertIn("fine", on_screen(u for _s, u in conn.updates))
        self.assertEqual(model.order[0], "stream", "no model call ran before the first request")
        self.assertEqual(model.stream_calls, 1, "only the post-fold request went out")
        self.assertNotIn("old 0", [m["text"] for m in store.messages()],
                         "condensation removed the oldest turns")

    async def test_the_same_call_three_times_inside_one_answer_still_runs_once(self):
        scripts = [[("tool_calls", [_call(i, n=1) for i in range(3)]), ("finish", "tool_calls")],
                   [("text", "fine"), ("finish", "stop")]]
        _agent, _model, text = await self._run(scripts)
        self.assertEqual(len(self.pings), 1)
        self.assertIn("fine", text)
        self.assertNotIn("I stopped", text)

    async def test_only_the_closing_step_is_the_answer_what_came_before_a_tool_call_is_progress(self):
        scripts = [[("text", "All done, I am finished."), ("tool_calls", [_call(0, n=1)]), ("finish", "tool_calls")],
                   [("text", "It worked."), ("finish", "stop")]]
        _agent, _model, text = await self._run(scripts)
        self.assertEqual(text, "It worked.")
        self.assertEqual(_agent.stores[next(iter(_agent.stores))].messages()[-1]["text"], "It worked.")

    async def test_a_turn_without_a_closing_message_still_shows_the_last_thing_said(self):
        # The second script is the forced final-answer step: another tool call is dropped, not run.
        scripts = [[("text", "I will look into it."), ("tool_calls", [_call(0, n=1)]), ("finish", "tool_calls")],
                   [("tool_calls", [_call(1, n=2)]), ("finish", "tool_calls")]]
        _agent, _model, text = await self._run(scripts, HARNESS_MAX_STEPS="1")
        self.assertEqual(len(self.pings), 1, "the forced step's tool call is dropped, not executed")
        self.assertIn("I will look into it.", text)
        self.assertIn("I stopped after 1 steps", text)

    async def test_the_answer_and_a_notice_are_separate_messages(self):
        scripts = [[("text", "I will look into it."), ("tool_calls", [_call(0, n=1)]), ("finish", "tool_calls")],
                   [("tool_calls", [_call(1, n=2)]), ("finish", "tool_calls")]]
        await self._run(scripts, HARNESS_MAX_STEPS="1")
        chunks = [(u.content.text, u.message_id) for _s, u in self.conn.updates if isinstance(u, AgentMessageChunk)]
        self.assertEqual([text for text, _id in chunks][0], "I will look into it.")
        self.assertTrue(all(mid for _text, mid in chunks), "every piece says which message it belongs to")
        self.assertEqual(len({mid for _text, mid in chunks}), 2, "the answer and the notice are two messages")

    async def test_words_go_out_as_they_come_and_progress_is_taken_back(self):
        scripts = [[("text", "Let me "), ("text", "look."), ("tool_calls", [_call(0, n=1)]), ("finish", "tool_calls")],
                   [("text", "All "), ("text", "done."), ("finish", "stop")]]
        _agent, _model, text = await self._run(scripts)
        sent = [(u.content.text, bool((u.field_meta or {}).get("replace")))
                for _s, u in self.conn.updates if isinstance(u, AgentMessageChunk)]
        self.assertEqual(sent, [("Let me ", False), ("look.", False), ("", True), ("All ", False), ("done.", False)])
        self.assertEqual(text, "All done.")

    async def test_different_arguments_do_not_count_as_a_loop(self):
        scripts = [[("tool_calls", [_call(0, n=1)]), ("finish", "tool_calls")],
                   [("tool_calls", [_call(1, n=2)]), ("finish", "tool_calls")],
                   [("tool_calls", [_call(2, n=1)]), ("finish", "tool_calls")],
                   [("text", "fine"), ("finish", "stop")]]
        _agent, _model, text = await self._run(scripts)
        self.assertIn("fine", text)
        self.assertNotIn("I stopped", text)

    async def test_repeat_limit_is_configurable_and_can_be_off(self):
        scripts = [[("tool_calls", [_call(i, n=1)]), ("finish", "tool_calls")] for i in range(6)]
        scripts.append([("text", "end"), ("finish", "stop")])
        _agent, model, text = await self._run(scripts, HARNESS_LOOP_REPEATS="0")
        self.assertNotIn("I stopped", text)
        self.assertEqual(model.scripts, [])
        scripts = [[("tool_calls", [_call(i, n=1)]), ("finish", "tool_calls")] for i in range(6)]
        _agent, model, text = await self._run(scripts, HARNESS_LOOP_REPEATS="2")
        self.assertIn("2 times in a row", text)

    async def test_the_step_limit_is_configurable_and_says_so(self):
        scripts = [[("tool_calls", [_call(i, n=i)]), ("finish", "tool_calls")] for i in range(10)]
        agent, model, text = await self._run(scripts, HARNESS_MAX_STEPS="4")
        self.assertEqual(len(self.pings), 4, "the forced final-answer step's call is dropped, not run")
        self.assertIn("stopped after 4 steps", text)
        self.assertEqual(len(model.scripts), 5, "four tool steps plus one forced final-answer step")

    async def test_a_bad_value_falls_back_to_the_default(self):
        scripts = [[("text", "ok"), ("finish", "stop")]]
        _agent, _model, text = await self._run(scripts, HARNESS_MAX_STEPS="lots")
        self.assertIn("ok", text)

    async def test_three_same_kind_failures_stop_the_run(self):
        def boom(a):
            self.booms.append(a)
            raise ToolError("no")

        scripts = [[("tool_calls", [_call(i, "boom", n=i)]), ("finish", "tool_calls")] for i in range(10)]
        self.booms = []
        _agent, _model, text = await self._run(scripts, extra=[("boom", boom)])
        # Third failure trips the budget (nudge), fourth trips it again and stops.
        self.assertEqual(len(self.booms), 4)
        self.assertIn("boom failed 3 times in a row", text)

    async def test_different_commands_do_not_stop_the_run(self):
        def boom(a):
            raise ToolError("no")

        scripts = [[("tool_calls", [_call(0, "boom", n=1)]), ("finish", "tool_calls")],
                   [("tool_calls", [_call(1, "read_file", n=1)]), ("finish", "tool_calls")],
                   [("tool_calls", [_call(2, "boom", n=2)]), ("finish", "tool_calls")],
                   [("tool_calls", [_call(3, "read_file", n=2)]), ("finish", "tool_calls")],
                   [("tool_calls", [_call(4, "boom", n=3)]), ("finish", "tool_calls")],
                   [("tool_calls", [_call(5, "read_file", n=3)]), ("finish", "tool_calls")],
                   [("text", "fine"), ("finish", "stop")]]
        _agent, _model, text = await self._run(
            scripts, extra=[("boom", boom), ("read_file", lambda a: "the file")])
        self.assertIn("fine", text)
        self.assertNotIn("failed 3 times in a row", text)

    async def test_search_budget_ends_at_the_set_count(self):
        def search(a):
            self.searches.append(a)
            return f"result {a['n']}"

        scripts = [[("tool_calls", [_call(i, "search", n=i)]), ("finish", "tool_calls")] for i in range(10)]
        self.searches = []
        _agent, _model, text = await self._run(scripts, extra=[("search", search)],
                                              HARNESS_SEARCH_STEPS="3")
        # Third search trips the budget (nudge), fourth trips it again and stops.
        self.assertEqual(len(self.searches), 4)
        self.assertIn("searches in a row", text)

    def test_the_max_steps_rule_fires_at_its_limit(self):
        call = {"id": "c", "function": {"name": "ping", "arguments": json.dumps({"n": 1})}}
        step = Step(chunks=[""], calls=[call])
        loop = LoopDetector(max_steps=2)
        self.assertEqual(loop.check(step, ["text"], step_index=1), [])
        reasons = loop.check(step, ["text"], step_index=2)
        self.assertEqual([reason.kind for reason in reasons], ["max_steps"])
        self.assertIn("I stopped after 2 steps in one turn", reasons[0].notice)

    def test_an_unknown_rule_name_is_ignored(self):
        def explode(*_args, **_kwargs):
            raise AssertionError("an unknown rule must not be called")

        loop = LoopDetector(3, rules=[StopRule("bogus", explode, 1, None, "bogus {subject} {budget}")])
        call = {"id": "c", "function": {"name": "ping", "arguments": json.dumps({"n": 1})}}
        self.assertEqual(loop.check(Step(chunks=[""], calls=[call]), ["text"]), [])


if __name__ == "__main__":
    unittest.main()
