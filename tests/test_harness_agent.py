"""Phase 2: the lean agent's promises, against a fake model and a fake ACP client.

The widget is replaced by `harness.acp_client`, the model by `tests.fake_model`, so nothing here
needs a real model, a provider key or a network beyond localhost.
"""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from harness.acp_client import AcpClient
from harness.agent import context
from harness.agent.store import SessionStore
from tests.answers import on_screen
from tests.fake_model import FakeModel

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = f"{sys.executable} -m harness.agent"


class FirstText(unittest.IsolatedAsyncioTestCase):
    """The number the face shows is when the answer starts, not when anything arrives."""

    async def test_a_usage_update_is_not_the_first_text(self):
        from acp.schema import AgentMessageChunk, TextContentBlock, UsageUpdate

        from harness.acp_client import AcpClient, Turn
        client = AcpClient("x")
        client._turn = Turn(started=time.monotonic())
        await client.session_update(session_id="s", update=UsageUpdate(
            session_update="usage_update", used=10, size=100))
        self.assertEqual(client._turn.first_update, 0, "the meter goes out before the model answers")
        await client.session_update(session_id="s", update=AgentMessageChunk(
            session_update="agent_message_chunk", content=TextContentBlock(type="text", text="hi")))
        self.assertGreater(client._turn.first_update, 0)


class Defaults(unittest.TestCase):
    def test_context_size_comes_from_props_or_stays_a_guess(self):
        from harness.agent.models import ChatCompletions
        for size in (4096, 0):
            with self.subTest(size=size):
                server = FakeModel(context_size=size)
                self.addCleanup(server.close)
                model = ChatCompletions(server.base_url, "fake-model")
                model.ready(timeout=2.0)
                self.assertEqual(model.context_size, size)

    def test_props_sends_the_bearer_key(self):
        from harness.agent.models import ChatCompletions
        server = FakeModel(context_size=131072)
        server.require_auth = True
        self.addCleanup(server.close)
        model = ChatCompletions(server.base_url, "fake-model", api_key="sk-test")
        model.ready(timeout=2.0)
        self.assertEqual(model.context_size, 131072, "a keyed /props is what fills the meter")
        bare = ChatCompletions(server.base_url, "fake-model")
        bare.ready(timeout=2.0)
        self.assertEqual(bare.context_size, 0, "without the key the server answers 401 and the guess stays")

    def test_a_missing_model_server_is_a_sentence_after_seconds_not_a_hang(self):
        import time as clock

        from harness.agent.models import ChatCompletions, ModelError
        model = ChatCompletions("http://127.0.0.1:9/v1", "local")
        started = clock.monotonic()
        with self.assertRaises(ModelError) as caught:
            model.ready(timeout=2.0, wait=30.0)
        self.assertLess(clock.monotonic() - started, 5.0)
        self.assertIn("no model server", str(caught.exception))
        self.assertIn("Connection refused", str(caught.exception))

    def test_a_probe_that_timed_out_on_a_closed_port_is_still_a_missing_server(self):
        """Should not wait out the whole time when the probe timed out only because a refusal is slow, as on Windows."""
        import time as clock
        import urllib.error
        from unittest import mock

        from harness.agent.models import ChatCompletions, ModelError
        model = ChatCompletions("http://127.0.0.1:9/v1", "local")
        started = clock.monotonic()
        with mock.patch.object(ChatCompletions, "_probe", side_effect=urllib.error.URLError(TimeoutError("timed out"))):
            with self.assertRaises(ModelError) as caught:
                model.ready(timeout=0.5, wait=30.0)
        self.assertLess(clock.monotonic() - started, 6.0)
        self.assertIn("Connection refused", str(caught.exception))

    def test_a_server_that_accepts_and_then_answers_is_still_loading(self):
        """Should wait out a first quiet accept, which is the proxy while the model loads."""
        import socket
        import threading
        import time as clock

        from harness.agent.models import ChatCompletions

        gate = threading.Event()
        done = threading.Event()

        def serve():
            server = socket.socket()
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("127.0.0.1", 0))
            server.listen(5)
            port.append(server.getsockname()[1])
            gate.set()
            seen = 0
            held = []
            while not done.is_set():
                server.settimeout(0.2)
                try:
                    conn, _addr = server.accept()
                except socket.timeout:
                    continue
                seen += 1
                if seen == 1:
                    held.append(conn)  # accepted and quiet, the way a proxy is while the model loads
                    continue
                conn.settimeout(1)
                try:
                    conn.recv(4096)
                except OSError:
                    pass
                body = b"{}"
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n" + body)
                conn.close()
            server.close()

        port = []
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.assertTrue(gate.wait(2))
        self.addCleanup(done.set)
        model = ChatCompletions(f"http://127.0.0.1:{port[0]}/v1", "local")
        started = clock.monotonic()
        model.ready(timeout=0.2, wait=2.0)
        self.assertLess(clock.monotonic() - started, 2.0)
        self.assertGreater(clock.monotonic() - started, 0.2)

    def test_the_default_model_server_is_the_local_llama_cpp_one(self):
        from harness.agent.models import from_environment
        model = from_environment({})
        self.assertEqual(model.base_url, "http://127.0.0.1:8081/v1")
        self.assertEqual(model.model, "local")


class Store(unittest.TestCase):
    def test_a_restart_opens_the_same_conversation(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        first = SessionStore(folder)
        first.add("user", "Ready?")
        first.add("bot", "Yes.")
        first.set_summary("They agreed on the plan.")
        first.close()
        again = SessionStore(folder)
        self.addCleanup(again.close)
        self.assertEqual([m["text"] for m in again.messages()], ["Ready?", "Yes."])
        self.assertEqual(again.summary, "They agreed on the plan.")

    def test_instructions_summary_and_facts_are_system_messages(self):
        from unittest import mock

        from harness.agent import context
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("user", "Hello")
        store.add("bot", "Hi")
        store.set_summary("They greeted each other.")
        store.set("facts", "Stefan wants short answers.")
        store.add("bot", "", calls='[{"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}]')
        store.add("tool", "The user declined this action. Do not try it another way.", call_id="c1")
        # The host shell may export HARNESS_CONTEXT_PATHS (skills) or HARNESS_WORKSPACE; either adds a
        # system message and breaks the expected count. Build with no extra context.
        with mock.patch.dict(os.environ, {"HARNESS_CONTEXT_PATHS": "", "HARNESS_WORKSPACE": ""}):
            built = context.build(store, "Test")
        self.assertEqual([message["role"] for message in built],
                         ["system", "system", "system", "user", "assistant", "assistant", "tool"])
        self.assertEqual(built[-1]["role"], "tool")
        self.assertIn("declined", built[-1]["content"])
        self.assertFalse(any(message["role"] == "system" and "declined" in message["content"] for message in built))

    def test_a_limited_read_is_the_newest_messages_in_order(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        for step in range(50):
            store.add("user" if step % 2 == 0 else "bot", f"line {step}")
        self.assertEqual([m["text"] for m in store.messages(limit=4)],
                         ["line 46", "line 47", "line 48", "line 49"])
        self.assertEqual(len(store.messages()), 50)

    def test_a_usage_line_is_one_json_object_per_turn(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.usage({"bot": "Test", "ms": 12})
        store.usage({"bot": "Test", "ms": 34})
        lines = [json.loads(line) for line in Path(os.path.join(folder, "usage.jsonl")).read_text().splitlines()]
        self.assertEqual([line["ms"] for line in lines], [12, 34])


class Context(unittest.TestCase):
    def store(self, messages: int) -> SessionStore:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        for step in range(messages):
            store.add("user" if step % 2 == 0 else "bot", f"line {step}")
        return store

    def test_the_prefix_is_the_same_every_turn_so_a_provider_can_cache_it(self):
        store = self.store(4)
        first = context.build(store, "T")
        store.add("user", "and now?")
        second = context.build(store, "T")
        self.assertEqual(first[0], second[0], "the system line never changes")
        self.assertEqual([message["content"] for message in first], [m["content"] for m in second[:len(first)]])

    def test_the_summary_and_the_facts_ride_along_with_the_recent_turns(self):
        store = self.store(4)
        store.set_summary("They like short answers.")
        store.set("facts", "The bot is called Test.")
        built = context.build(store, "T")
        self.assertIn("They like short answers.", built[1]["content"])
        self.assertIn("The bot is called Test.", built[2]["content"])
        self.assertEqual(built[-1]["content"], "line 3")

    def test_only_the_older_half_is_summarised_and_the_newest_turns_are_left_alone(self):
        store = self.store(context.SUMMARY_AFTER + 4)
        older = context.to_summarise(store)
        kept = context.KEEP_TURNS * 2
        self.assertEqual(len(older), context.SUMMARY_AFTER + 4 - kept,
                         "everything before the part that stays verbatim")
        self.assertEqual(older[0]["text"], "line 0")
        store.set("summary_upto", "4")
        self.assertEqual(context.to_summarise(store)[0]["text"], "line 4", "a second pass goes on where it stopped")

    def test_compaction_starts_on_the_message_after_the_threshold(self):
        """Should fold nothing at SUMMARY_AFTER messages and the older turns on the next one."""
        at_limit = self.store(context.SUMMARY_AFTER)
        self.assertEqual(context.to_summarise(at_limit), [])
        past = self.store(context.SUMMARY_AFTER + 1)
        older = context.to_summarise(past)
        self.assertEqual(len(older), context.SUMMARY_AFTER + 1 - context.KEEP_TURNS * 2)
        self.assertEqual(older[0]["text"], "line 0")
        self.assertEqual(older[-1]["text"], f"line {len(older) - 1}")


class Turns(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model = FakeModel("Answer in two words.")
        self.addCleanup(self.model.close)
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def client(self) -> AcpClient:
        return AcpClient(*AGENT.split(), cwd=ROOT,
                         env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                              "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder})

    async def test_a_turn_streams_the_answer_and_writes_a_usage_line(self):
        async with self.client() as client:
            await client.start()
            turn = await client.prompt("Hello")
        self.assertEqual(turn.stop_reason, "end_turn")
        self.assertEqual("".join(update.text for update in turn.updates if update.kind == "text"),
                         "Answer in two words. ")
        usage = [json.loads(line) for line in Path(os.path.join(self.folder, "usage.jsonl")).read_text().splitlines()]
        self.assertEqual(len(usage), 1)
        self.assertEqual(usage[0]["model"], "fake-model")
        self.assertEqual(usage[0]["bot"], "Test")
        self.assertGreater(usage[0]["output_tokens"], 0)
        self.assertGreater(usage[0]["first_ms"], 0, "the time to the first word is measured")
        last = usage[0]["last_step"]
        self.assertEqual(last["calls"], 0)
        self.assertTrue(last["text_tail"].endswith("two words. "), "a turn that ends on talk keeps how it ended")

    async def test_the_widget_asks_the_running_agent_for_a_tool_that_only_reads(self):
        open(os.path.join(self.folder, "marker.txt"), "w").close()
        async with self.client() as client:
            await client.start()
            listing = await client.ask("tool", {"name": "list_dir", "arguments": {"path": self.folder}})
            refused = await client.ask("tool", {"name": "write_file", "arguments": {"path": "x", "content": "y"}})
        self.assertIn("marker.txt", listing["text"])
        self.assertIn("error", refused)

    async def test_a_read_answer_that_quotes_nothing_is_sent_back_until_it_quotes_the_result(self):
        with open(os.path.join(self.folder, "config.yaml"), "w") as fh:
            fh.write("port: 8081\n")
        self.model.script = [
            {"tool_calls": [{"name": "read_file", "arguments": {"path": "config.yaml"}}]},
            "I read the configuration file.",  # a closing that quotes nothing of the result
            "The port is 8081.",               # after the nudge: the result is quoted
        ]
        client = AcpClient(*AGENT.split(), cwd=ROOT,
                           env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                                "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder,
                                "HARNESS_WORKSPACE": self.folder})
        async with client:
            await client.start()
            turn = await client.prompt("read config.yaml and tell me the port")
        self.assertEqual(turn.stop_reason, "end_turn")
        shown = on_screen(turn.updates)
        self.assertIn("8081", shown, "the answer quotes the port")
        self.assertNotIn("I read the configuration file.", shown, "the unquoted answer does not stay on screen")
        self.assertEqual(len(self.model.requests), 3, "one nudge, then the quoted answer ends the turn")

    async def test_a_turn_cut_off_by_a_restart_is_offered_again_and_answered_without_a_second_user_line(self):
        from harness import RESUME_PROMPT
        async with self.client() as client:
            await client.start()
            session = client.session_id
            await client.prompt("Create a file.")
        store = SessionStore(self.folder)
        self.addCleanup(store.close)
        store.add("user", "Another task.")
        store.set("open_turn", "1")  # the process went away in the middle of this turn
        again = self.client()
        async with again:
            info = await again.start(load=session)
            self.assertTrue(info["interrupted"])
            turn = await again.prompt(RESUME_PROMPT)
        self.assertEqual(turn.stop_reason, "end_turn")
        users = [m["text"] for m in store.messages() if m["role"] == "user"]
        self.assertEqual(users, ["Create a file.", "Another task."], "the resume prompt is not a message")
        self.assertEqual(store.get("open_turn"), "", "an answered turn is closed")
        async with self.client() as quiet:
            self.assertFalse((await quiet.start(load=session))["interrupted"])

    async def test_two_questions_without_an_answer_between_stay_two_messages_in_the_history(self):
        """A restart replays the saved lines; user lines without an id ran together into one prompt."""
        async with self.client() as client:
            await client.start()
            session = client.session_id
        store = SessionStore(self.folder)
        store.add("user", "first question")
        store.add("user", "second question")
        again = self.client()
        async with again:
            await again.start()
            replayed = []
            again.on_update = lambda update: replayed.append((update.kind, update.text, update.message_id))
            await again.conn.load_session(cwd=ROOT, session_id=session, mcp_servers=[])
        users = [(text, mid) for kind, text, mid in replayed if kind == "user" and "question" in text]
        self.assertEqual([text for text, _ in users], ["first question", "second question"])
        self.assertEqual(len({mid for _, mid in users}), 2, "each line has its own id, so the widget keeps them apart")

    async def test_a_restart_keeps_the_conversation_and_sends_it_again(self):
        async with self.client() as client:
            await client.start()
            session = client.session_id
            await client.prompt("My name is Stefan.")
        again = self.client()
        async with again:
            await again.start()
            restored = []
            again.on_update = lambda update: restored.append((update.kind, update.text))
            await again.conn.load_session(cwd=ROOT, session_id=session, mcp_servers=[])
            self.assertIn(("user", "My name is Stefan."), restored,
                          "the replayed history keeps the user's lines, so the bubble can show them")
            await again.prompt("And now?")
        last_request = self.model.requests[-1]
        sent = [message["content"] for message in last_request["messages"]]
        self.assertIn("My name is Stefan.", sent, "the earlier turn is part of the next request")

    async def test_a_local_and_a_hosted_provider_use_the_same_adapter(self):
        hosted = FakeModel("Van de hosted provider.")
        self.addCleanup(hosted.close)
        client = AcpClient(*AGENT.split(), cwd=ROOT,
                           env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": hosted.base_url,
                                "HARNESS_MODEL": "hosted-model", "HARNESS_MODEL_API_KEY": "sk-test",
                                "HARNESS_AGENT_DIR": self.folder})
        async with client:
            await client.start()
            turn = await client.prompt("Hello")
        self.assertEqual(turn.stop_reason, "end_turn")
        self.assertIn("Van de hosted provider.", "".join(update.text for update in turn.updates))
        self.assertEqual(hosted.headers[-1].get("Authorization"), "Bearer sk-test")

    async def test_a_cancel_ends_the_turn_while_the_model_is_still_thinking(self):
        self.model.first_delay = 5.0  # a model that has not sent a single token yet
        async with self.client() as client:
            await client.start()
            turn = asyncio.create_task(client.prompt("Hello"))
            while not self.model.requests:  # a slow machine needs longer than any fixed pause to get there
                await asyncio.sleep(0.01)
            started = time.monotonic()
            await client.cancel()
            result = await asyncio.wait_for(turn, timeout=5)
            took = time.monotonic() - started
        self.assertEqual(result.stop_reason, "cancelled")
        self.assertLess(took, 1.0, "a cancel is read while the model stream is still open")
        usage = [json.loads(line) for line in Path(os.path.join(self.folder, "usage.jsonl")).read_text().splitlines()]
        self.assertTrue(usage[-1]["estimated"], "a cancel before any usage chunk is an estimate, not a measured 0")
        self.assertGreater(usage[-1]["input_tokens"], 0)

    async def test_a_cancel_before_the_request_is_sent_sends_none(self):
        from unittest import mock

        from harness.agent.agent import LeanAgent
        agent = LeanAgent("Test", mock.Mock(model="m"), folder=self.folder)
        agent._cancelled.add("s")
        self.assertEqual([event async for event in agent._events("s", [])], [("cancelled", "")])
        agent.model.stream.assert_not_called()

    async def test_a_cancelled_rpc_is_reported_as_a_cancelled_turn(self):
        """CancelledError from the RPC (Windows often raises this) is a cancelled turn, not a leaked exception."""
        async with self.client() as client:
            await client.start()

            async def boom(*_a, **_k):
                raise asyncio.CancelledError()

            client.conn.prompt = boom
            turn = await client.prompt("Hello")
        self.assertEqual(turn.stop_reason, "cancelled")
        self.assertEqual(turn.error, "")

    async def test_a_turn_that_ends_closes_its_flag_and_one_cut_off_by_a_vanished_client_leaves_it(self):
        from unittest import mock

        from acp.schema import PromptResponse, TextContentBlock

        from harness.agent.agent import LeanAgent
        agent = LeanAgent("Test", mock.Mock(model="m"), folder=self.folder)
        store = SessionStore(self.folder)
        self.addCleanup(store.close)
        agent.stores["s"] = store
        prompt = [TextContentBlock(type="text", text="Hello")]
        with mock.patch.object(LeanAgent, "_answer", return_value=PromptResponse(stop_reason="end_turn")) as answer:
            answer.side_effect = None
            await agent.prompt("s", prompt)
            self.assertEqual(store.get("open_turn"), "", "an answered or cancelled turn has nothing to pick up")
        with mock.patch.object(LeanAgent, "_answer", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await agent.prompt("s", prompt)
        self.assertEqual(store.get("open_turn"), "1", "a turn cut off by a vanished client is picked up again")

    async def test_a_wake_is_stored_as_a_notice_not_a_user_message(self):
        """A wake must not become the turn's user_text and bury the user's own question."""
        from unittest import mock

        from acp.schema import PromptResponse, TextContentBlock

        from harness.agent.agent import LeanAgent
        agent = LeanAgent("Test", mock.Mock(model="m"), folder=self.folder)
        store = SessionStore(self.folder)
        self.addCleanup(store.close)
        agent.stores["s"] = store
        with mock.patch.object(LeanAgent, "_answer", return_value=PromptResponse(stop_reason="end_turn")):
            await agent.prompt("s", [TextContentBlock(type="text", text="What is this output about?")])
            await agent.prompt("s", [TextContentBlock(type="text", text="queue_empty: 3 tasks")], wake=True)
        roles = [(m["role"], m["text"]) for m in store.messages()]
        self.assertIn(("user", "What is this output about?"), roles)
        self.assertIn(("notice", "queue_empty: 3 tasks"), roles)

    async def test_a_cancel_mid_stream_stops_the_answer_and_says_cancelled(self):
        self.model.first_delay = 0.0
        async with self.client() as client:
            await client.start()
            turn = asyncio.create_task(client.prompt("Hello"))
            await asyncio.sleep(0.005)
            started = time.monotonic()
            await client.cancel()
            result = await asyncio.wait_for(turn, timeout=5)
            took = time.monotonic() - started
        self.assertEqual(result.stop_reason, "cancelled")
        self.assertLess(took, 1.0)

    async def test_the_context_meter_uses_the_window_the_server_reports(self):
        self.model.context_size = 4096
        seen = []
        client = AcpClient(*AGENT.split(), cwd=ROOT, on_update=seen.append,
                           env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": self.model.base_url,
                                "HARNESS_MODEL": "fake-model", "HARNESS_AGENT_DIR": self.folder})
        async with client:
            await client.start()
            await client.prompt("Hello")
        sizes = [update.extra["size"] for update in seen if update.kind == "usage"]
        self.assertEqual(sizes[0], 4096, "the meter draws against the server's n_ctx, not a fixed 32000")

    async def test_the_usage_line_times_the_first_word(self):
        self.model.first_delay = 0.3
        async with self.client() as client:
            await client.start()
            await client.prompt("Hello")
        usage = [json.loads(line) for line in Path(os.path.join(self.folder, "usage.jsonl")).read_text().splitlines()]
        self.assertGreaterEqual(usage[-1]["first_ms"], 250,
                                "the first word's delay is measured, not an earlier event")

    async def test_a_cancel_sent_before_the_turn_does_not_cancel_it(self):
        async with self.client() as client:
            await client.start()
            await client.cancel()  # nothing runs yet; this used to land on the next turn
            turn = await client.prompt("Hello")
        self.assertEqual(turn.stop_reason, "end_turn")
        usage = [json.loads(line) for line in Path(os.path.join(self.folder, "usage.jsonl")).read_text().splitlines()]
        self.assertFalse(usage[-1]["cancelled"], "the turn was not cancelled and its summary is not skipped")

    async def test_a_model_server_that_is_not_there_ends_the_turn_in_seconds(self):
        client = AcpClient(*AGENT.split(), cwd=ROOT,
                           env={"HARNESS_BOT": "Test", "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:9/v1",
                                "HARNESS_MODEL": "local", "HARNESS_AGENT_DIR": self.folder})
        async with client:
            await client.start()
            started = time.monotonic()
            turn = await client.prompt("Hello")
        self.assertEqual(turn.stop_reason, "refusal")
        self.assertIn("no model server", turn.error)
        self.assertLess(time.monotonic() - started, 10.0, "a missing server does not hold the bubble for minutes")

    async def test_a_model_error_reaches_the_widget_with_its_reason(self):
        self.model.status = 401
        async with self.client() as client:
            await client.start()
            turn = await client.prompt("Hello")
        self.assertEqual(turn.stop_reason, "refusal")
        self.assertIn("401", turn.error, "a refusal alone cannot tell a 401 from a bad prompt")

    async def test_a_429_condenses_oldest_turns_and_retries(self):
        """When the API refuses with 429, the oldest two turns are summarized, removed, and the
        request is retried once. If the retry succeeds, the answer flows through — not refusal."""
        import time as clock

        self.model.status = [200, 200, 429, 200]  # first two succeed, third fails, condensation+retry succeed
        async with self.client() as client:
            await client.start()
            # Give the session some history so there are older turns to condense.
            await client.prompt("first task")
            await client.prompt("second task")
            store = SessionStore(self.folder)
            store.set_summary("earlier: the boat is blue")
            store.set("summary_upto", "4")
            store.close()
            # Now send a prompt that hits 429 on the first try; condensation should kick in.
            started = clock.monotonic()
            turn = await client.prompt("third task")
            took = clock.monotonic() - started  # inside the block: stopping the agent is not part of the retry
        self.assertEqual(turn.stop_reason, "end_turn",
                         "429 should trigger condensation and retry, not refusal")
        self.assertLess(took, 30.0, "condensation and retry do not wait out a backoff")
        # The answer should contain words from the normal reply, proving the retry succeeded.
        text = "".join(update.text for update in turn.updates if update.kind == "text")
        self.assertIn("Answer in two", text, "the retried request should have produced a real answer")
        # The store should now have a summary of the oldest two turns.
        store = SessionStore(self.folder)
        self.addCleanup(store.close)
        self.assertTrue(store.summary.startswith("earlier: the boat is blue\n"),
                        "condensation adds to the summary that was there")
        self.assertEqual(store.get("summary_upto"), "0", "the mark moves down with the deleted messages")
        # The oldest two turns should not appear verbatim in the conversation anymore.
        messages = store.messages()
        msg_texts = [m["text"] for m in messages]
        self.assertNotIn("first task", msg_texts, "oldest turn should have been removed by condensation")
        self.assertNotIn("second task", msg_texts, "second oldest turn should have been removed by condensation")
        # The latest messages should still be there.
        self.assertIn("third task", msg_texts[-2],
                      "the newest user message is still in the store")

    async def test_a_summary_never_delays_the_turn_that_triggers_it(self):
        self.model.slow_complete = 3.0  # a summary that takes three seconds
        async with self.client() as client:
            await client.start()
            session = client.session_id
            await client.prompt("first")
            # Fill the file past the threshold, as a long conversation would.
            store = SessionStore(self.folder)
            for step in range(context.SUMMARY_AFTER + 2):
                store.add("user" if step % 2 == 0 else "bot", f"line {step}")
            store.close()
            turn = await client.prompt("and the next one?")
            self.assertEqual(turn.stop_reason, "end_turn")
            # A Windows runner can take longer than two seconds to answer, and longer than this
            # summary sleeps. The summary is stored only after that sleep, so an empty summary
            # is the proof the answer did not wait for it.
            store = SessionStore(self.folder)
            pending = store.summary
            store.close()
            self.assertEqual(pending, "", "the answer comes back while the summary is still running")
            # The agent process has to stay up for the background summary to finish.
            deadline = time.monotonic() + 10
            summary = ""
            while time.monotonic() < deadline and not summary:
                await asyncio.sleep(0.1)
                store = SessionStore(self.folder)
                summary = store.summary
                store.close()
            self.assertEqual(session, client.session_id)
        self.assertTrue(summary, "the summary lands in the background, between turns")


if __name__ == "__main__":
    unittest.main()



class Steer(unittest.IsolatedAsyncioTestCase):
    async def test_a_steer_is_held_until_the_next_model_step_and_then_joins_the_request(self):
        from harness.agent.agent import LeanAgent
        from harness.agent.store import SessionStore

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        agent = LeanAgent("Test", object(), folder=folder)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        agent.stores["s"] = store
        agent._tool_session = "s"

        class RecordingConn:
            def __init__(self):
                self.updates = []

            async def session_update(self, session_id, update):
                self.updates.append(update)

        agent.conn = RecordingConn()
        self.assertEqual(await agent.ext_method("steer", {"text": "Steer me"}), {"text": "steering"})
        self.assertEqual(await agent.ext_method("steer", {"text": ""}), {"error": "nothing to steer"})
        messages = []
        await agent._drain_steers("s", store, messages)
        self.assertEqual(messages, [{"role": "user", "content": "Steer me"}])
        self.assertEqual(agent.conn.updates, [], "not chunked back: the widget already shows it, a chunk would show it twice")
        self.assertIn("Steer me", [m["text"] for m in store.messages()])
        await agent._drain_steers("s", store, messages)
        self.assertEqual(messages, [{"role": "user", "content": "Steer me"}], "drained once, not twice")

    async def test_a_wake_steer_carries_the_job_listing_to_the_next_step_and_a_plain_steer_does_not(self):
        from harness.agent.agent import LeanAgent
        from harness.agent.store import SessionStore

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        agent = LeanAgent("Test", object(), folder=folder)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        agent.stores["s"] = store
        agent._tool_session = "s"

        class Jobs:
            def wake_listing(self):
                return "Background jobs still running at this wake:\n- j1 (running 45s): sleep"

        agent.jobs = Jobs()
        await agent.ext_method("steer", {"text": "Wake up", "wake": True})
        await agent.ext_method("steer", {"text": "Plain"})
        messages = []
        await agent._drain_steers("s", store, messages)
        self.assertEqual(messages, [
            {"role": "user", "content": "Wake up"},
            {"role": "user", "content": "Background jobs still running at this wake:\n- j1 (running 45s): sleep"},
            {"role": "user", "content": "Plain"},
        ])

    async def test_a_steer_with_no_conversation_is_refused(self):
        from harness.agent.agent import LeanAgent

        agent = LeanAgent("Test", object(), folder=tempfile.mkdtemp())
        agent._tool_session = ""
        self.assertEqual(await agent.ext_method("steer", {"text": "Steer me"}),
                         {"error": "no conversation to steer"})


class SelfEditFlag(unittest.IsolatedAsyncioTestCase):
    async def test_a_write_to_the_widgets_own_python_marks_the_turn_and_the_end_clears_it(self):
        import tempfile

        from harness.agent import agent as agent_module
        agent = agent_module.LeanAgent("Test", object(), folder=tempfile.mkdtemp())
        calls = []

        async def widget(method, **params):
            calls.append((method, params["on"]))
            return ""
        agent._widget = widget
        own = os.path.join(agent_module.OWN_ROOT, "botwidget", "x.py")
        await agent._begin_self_edit("edit", {"path": os.path.join(agent_module.OWN_ROOT, "README.md")}, "/")
        await agent._begin_self_edit("shell", {"path": own}, "/")
        await agent._begin_self_edit("edit", {"path": os.path.join(agent_module.OWN_ROOT, "tests", "t.py")}, "/")
        self.assertEqual(calls, [], "docs, tests and other tools do not lock anything")
        await agent._begin_self_edit("edit", {"path": own}, "/")
        await agent._begin_self_edit("write_file", {"path": own}, "/")
        self.assertEqual(calls, [("self_edit", True)], "once per turn")
        await agent._end_self_edit()
        await agent._end_self_edit()
        self.assertEqual(calls, [("self_edit", True), ("self_edit", False)])


class IdenticalPrompt(unittest.IsolatedAsyncioTestCase):
    async def test_skip_identical_prompt(self):
        """Two identical user messages with no intervening turn call the model only once."""
        from unittest import mock

        from harness.agent.agent import LeanAgent
        from tests.test_h7_diffs import ScriptModel, _Conn

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        model = ScriptModel([[("text", "Cached answer.")]])
        with mock.patch.dict(os.environ, {"HARNESS_CONTEXT_PATHS": ""}):
            agent = LeanAgent("Test", model, folder=folder)
            conn = _Conn()
            agent.on_connect(conn)
            session = (await agent.new_session(cwd=folder)).session_id

            class Block:
                def __init__(self, text):
                    self.text = text

            first = await agent.prompt(session, [Block("What is the answer?")])
            second = await agent.prompt(session, [Block("What is the answer?")])
        self.assertEqual(first.stop_reason, "end_turn")
        self.assertEqual(second.stop_reason, "end_turn")
        self.assertEqual(len(model.required), 1, "the second identical prompt skips the model call")
        self.assertEqual(model.scripts, [], "no scripted answer was consumed twice")
        store = agent.stores[session]
        self.assertEqual([m["text"] for m in store.messages() if m["role"] == "bot"],
                         ["Cached answer.", "Cached answer."], "the cached answer is returned and stored")
        shown = [update.content.text for _session, update in conn.updates
                 if getattr(update, "session_update", "") == "agent_message_chunk"]
        self.assertGreaterEqual(shown.count("Cached answer."), 2, "the cached answer is shown again")

    async def test_cancelled_turn_is_not_cached(self):
        """A stopped turn's partial answer is not replayed: the identical retry calls the model again."""
        from unittest import mock

        from harness.agent.agent import LeanAgent
        from tests.test_h7_diffs import ScriptModel, _Conn

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)

        def partial(stop):
            yield ("text", "Partial answer.")
            stop.wait(5)

        model = ScriptModel([partial, [("text", "Full answer.")]])
        with mock.patch.dict(os.environ, {"HARNESS_CONTEXT_PATHS": ""}):
            agent = LeanAgent("Test", model, folder=folder)
            conn = _Conn()
            agent.on_connect(conn)
            session = (await agent.new_session(cwd=folder)).session_id

            class Block:
                def __init__(self, text):
                    self.text = text

            turn = asyncio.create_task(agent.prompt(session, [Block("What is the answer?")]))
            for _ in range(500):
                # not just `started`: the cancel must come after the agent took the chunk, or it overtakes it
                if any(getattr(getattr(update, "content", None), "text", "") == "Partial answer." for _, update in conn.updates):
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(conn.updates, "the model streamed a partial answer before the cancel")
            await agent.cancel(session)
            first = await asyncio.wait_for(turn, timeout=5)
            second = await agent.prompt(session, [Block("What is the answer?")])
        self.assertEqual(first.stop_reason, "cancelled")
        self.assertEqual(second.stop_reason, "end_turn")
        self.assertEqual(len(model.required), 2, "the retry after a cancel calls the model again")
        self.assertEqual(model.scripts, [])
        store = agent.stores[session]
        self.assertEqual([m["text"] for m in store.messages() if m["role"] == "bot"],
                         ["Partial answer.", "Full answer."], "the partial answer is not replayed as the retry")


def _cap_call(i, name="ping", **args):
    return {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class _RecordingModel:
    """ScriptModel that also keeps a copy of every request it was sent."""

    def __init__(self, scripts=()):
        from tests.test_h7_diffs import ScriptModel
        self._inner = ScriptModel(scripts)
        self.seen = []  # messages per stream call
        self.seen_tools = []  # tools kwarg per stream call

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
        import copy
        self.seen.append(copy.deepcopy(messages))
        self.seen_tools.append(copy.deepcopy(tools))
        yield from self._inner.stream(messages, tools=tools, stop=stop, opened=opened, tool=tool)


class StepCap(unittest.IsolatedAsyncioTestCase):
    """The step cap: at HARNESS_MAX_STEPS the turn replays the frozen request once, tools forbidden."""

    async def _run(self, scripts, **env):
        for key, value in env.items():
            os.environ[key] = value
            self.addCleanup(os.environ.pop, key, None)
        os.environ["HARNESS_WORKSPACE"] = "off"
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        from acp.schema import TextContentBlock

        from harness.agent.agent import LeanAgent
        from harness.agent.tools import Tool
        from tests.test_h7_diffs import _Conn

        model = _RecordingModel(scripts)
        agent = LeanAgent("st", model, folder=folder)
        conn = _Conn()
        agent.on_connect(conn)
        self.pings = []
        agent.tools.add(Tool("ping", "x", {"type": "object", "properties": {"n": {"type": "integer"}}},
                             lambda a: self.pings.append(a) or "pong"))
        opened = await agent.new_session(cwd=folder)
        await agent.prompt(opened.session_id, [TextContentBlock(type="text", text="go")])
        return agent, model, on_screen(u for _s, u in conn.updates)

    async def test_cap_hit_forces_the_final_answer_path(self):
        scripts = [[("tool_calls", [_cap_call(i, n=i)]), ("finish", "tool_calls")] for i in range(2)]
        scripts.append([("tool_calls", [_cap_call(9, "final_answer", answer="Final from cap.")]),
                        ("finish", "tool_calls")])
        agent, model, text = await self._run(scripts, HARNESS_MAX_STEPS="2")
        self.assertEqual(len(self.pings), 2, "no tool runs after the cap")
        self.assertEqual(model.required, ["", "", "none"], "the frozen last step forbids tool calls")
        self.assertEqual(model.scripts, [])
        self.assertIn("Final from cap.", text)
        self.assertNotIn("I stopped after 2 steps", text, "final_answer replaces the stop notice")
        store = agent.stores[next(iter(agent.stores))]
        self.assertEqual([m["text"] for m in store.messages() if m["role"] == "bot" and m["text"]],
                         ["Final from cap."])

    async def test_frozen_last_step_replays_previous_request(self):
        scripts = [[("tool_calls", [_cap_call(i, n=i)]), ("finish", "tool_calls")] for i in range(2)]
        scripts.append([("text", "from what I already have"), ("finish", "stop")])
        _agent, model, text = await self._run(scripts, HARNESS_MAX_STEPS="2")
        self.assertEqual(len(model.seen), 3)
        self.assertEqual(model.seen[-1], model.seen[-2],
                         "the frozen last step must be byte-identical to the step before it")
        self.assertNotEqual(model.seen[0], model.seen[1], "a normal turn still grows between steps")
        self.assertEqual(model.seen_tools[-1], model.seen_tools[-2],
                         "the frozen last step must hold the tool list of the step before it")
        self.assertEqual(model.required[-1], "none", "the frozen step forbids further tool calls")
        self.assertIn("from what I already have", text)

    async def test_under_cap_turn_finishes_normally(self):
        scripts = [[("tool_calls", [_cap_call(0, n=1)]), ("finish", "tool_calls")],
                    [("text", "all done"), ("finish", "stop")]]
        _agent, model, text = await self._run(scripts, HARNESS_MAX_STEPS="10")
        self.assertEqual(len(self.pings), 1)
        self.assertEqual(model.required, ["", ""], "final_answer is not forced under the cap")
        self.assertIn("all done", text)
        self.assertNotIn("I stopped", text)

    async def test_no_tool_loop_after_the_cap(self):
        scripts = [[("tool_calls", [_cap_call(i, n=i)]), ("finish", "tool_calls")] for i in range(10)]
        _agent, model, text = await self._run(scripts, HARNESS_MAX_STEPS="2")
        self.assertEqual(len(self.pings), 2, "the forced step's tool call is dropped, not executed")
        self.assertEqual(len(model.scripts), 7, "only two tool steps plus the one forced step ran")
        self.assertIn("I stopped after 2 steps", text)
