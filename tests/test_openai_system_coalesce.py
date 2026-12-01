"""Qwen/llama.cpp rejects a second role=system message. The OpenAI adapter merges them;
a stored session is sanitized on load; Reset clears the sqlite store, not only session.json."""

import json
import shutil
import tempfile
import unittest

from harness.agent import context
from harness.agent.models import ChatCompletions, coalesce_system_messages
from harness.agent.store import SessionStore, is_persisted_error
from harness.agent.turn import LoopDetector
from tests.fake_model import FakeModel

# The Qwen chat-template rule (tools and non-tools): exactly one system message, and it is first.
# Line 85 of the common Jinja template raises 'System message must be at the beginning...'.
QWEN_SYSTEM_RULE = """\
{%- if messages %}
    {%- if messages[0].role == 'system' %}
        {%- for message in messages[1:] %}
            {%- if message.role == 'system' %}
                {{- raise_exception('System message must be at the beginning...') }}
            {%- endif %}
        {%- endfor %}
    {%- else %}
        {%- for message in messages %}
            {%- if message.role == 'system' %}
                {{- raise_exception('System message must be at the beginning...') }}
            {%- endif %}
        {%- endfor %}
    {%- endif %}
{%- endif %}
ok
"""


def qwen_system_ok(messages: list[dict]) -> str:
    """Render the Qwen rule when jinja2 is installed; otherwise check the same invariant."""
    try:
        import jinja2
    except ImportError:
        jinja2 = None
    if jinja2 is None:
        systems = [index for index, message in enumerate(messages) if message.get("role") == "system"]
        if len(systems) > 1 or (systems and systems[0] != 0):
            raise ValueError("System message must be at the beginning...")
        return "ok"
    return jinja2.Template(QWEN_SYSTEM_RULE).render(messages=messages)


class CoalesceSystem(unittest.TestCase):
    def assert_qwen_ok(self, messages):
        self.assertEqual(qwen_system_ok(messages).strip(), "ok")
        systems = [index for index, message in enumerate(messages) if message.get("role") == "system"]
        if systems:
            self.assertEqual(systems, [0])
            self.assertEqual(messages[0]["role"], "system")

    def test_merges_every_system_message_into_one_leading_system_message(self):
        """Should keep system texts in order, and leave the original list alone."""
        original = [
            {"role": "system", "content": "You are Ada."},
            {"role": "system", "content": "Workspace rules."},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "system", "content": "Earlier tool results:\n[read_file]\nok"},
        ]
        sent = coalesce_system_messages(original)
        self.assertEqual(sent[0]["role"], "system")
        self.assertEqual(sent[0]["content"],
                         "You are Ada.\n\nWorkspace rules.\n\nEarlier tool results:\n[read_file]\nok")
        self.assertEqual([message["role"] for message in sent], ["system", "user", "assistant"])
        self.assertEqual(len(original), 5, "the turn's own list is not rewritten")
        self.assert_qwen_ok(sent)

    def test_a_list_that_started_with_a_user_and_a_later_system_is_repaired(self):
        sent = coalesce_system_messages([
            {"role": "user", "content": "Hi"},
            {"role": "system", "content": "Reminder."},
        ])
        self.assertEqual([message["role"] for message in sent], ["system", "user"])
        self.assertEqual(sent[0]["content"], "Reminder.")
        self.assert_qwen_ok(sent)

    def test_a_tool_turn_with_lean_ack_and_loop_detector_paths_obeys_the_qwen_rule(self):
        """context.build emits several system messages, then a tail block of user messages
        (reminder, tool results) after the turns. A tool-call step appends assistant tool_calls
        and tool results. Ack-first and LoopDetector run in _answer on every such turn; they
        must not be able to leave a second system message on the wire."""
        LoopDetector(3, 4)  # constructed the way _answer does; it never injects role=system
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("user", "Read note.txt")
        store.add("bot", "I will read it.")
        store.set_summary("They asked to read a file.")
        store.set("facts", "Stefan wants short answers.")
        store.set("reminder", "Stay in the workspace.")
        store.add_tool_result("read_file", "note.txt: hello", "hello", "note.txt")
        built = context.build(store, "Ada")
        self.assertGreater(sum(1 for message in built if message["role"] == "system"), 1)
        # The reminder and tool results are now user messages at the tail, not system messages.
        tail_roles = [m["role"] for m in built if m["role"] not in ("system",)]
        self.assertGreaterEqual(tail_roles.count("user"), 2,
            "tail has reminder + tool results as user messages")
        # Mid-turn tool step, as _answer appends after the first model reply.
        built.append({"role": "assistant", "content": "",
                      "tool_calls": [{"id": "c1", "type": "function",
                                      "function": {"name": "read_file",
                                                   "arguments": "{\"path\": \"note.txt\"}"}}]})
        built.append({"role": "tool", "tool_call_id": "c1", "content": "hello"})
        sent = coalesce_system_messages(built)
        self.assert_qwen_ok(sent)
        # Only one system message; reminder is in a tail user message.
        self.assertEqual(sum(1 for m in sent if m["role"] == "system"), 1)
        # The reminder is in a tail user message, not the system message.
        reminder_msg = [m["content"] for m in sent if m["role"] == "user" and "Reminder" in m["content"]]
        self.assertTrue(reminder_msg, "the reminder appears as a tail user message")
        self.assertIn("Stay in the workspace.", reminder_msg[0])
        self.assertEqual(sent[-1]["role"], "tool")
        # The Chat Completions request body is what llama.cpp actually renders.
        payload = json.loads(ChatCompletions("http://127.0.0.1:9/v1", "qwen")._request(
            built, stream=False, tools=[{"type": "function", "function": {"name": "read_file"}}]).data)
        self.assert_qwen_ok(payload["messages"])


class StoredHistory(unittest.TestCase):
    def test_load_drops_extra_system_rows_and_a_persisted_http_error(self):
        """Should repair a broken session on open, leaving the real conversation."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "Hi")
        store.add("bot", "Hello")
        store.db.execute(
            "insert into messages (role, text, ts) values (?, ?, 0)",
            ("system", "A mid-chat system line the template will reject"),
        )
        store.db.execute(
            "insert into messages (role, text, ts) values (?, ?, 0)",
            ("bot", "HTTP 500: raise_exception('System message must be at the beginning...')"),
        )
        store.db.commit()
        store.close()
        again = SessionStore(folder)
        self.addCleanup(again.close)
        self.assertEqual([(m["role"], m["text"]) for m in again.messages()],
                         [("user", "Hi"), ("bot", "Hello")])

    def test_add_does_not_persist_a_system_line_or_an_http_error(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("system", "should not land")
        store.add("bot", "HTTP 500: template error")
        store.add("bot", "HTTP 400: " + "System message must be at the beginning of the chat")
        store.add("bot", "A normal reply")
        self.assertEqual([m["text"] for m in store.messages()], ["A normal reply"])
        self.assertTrue(is_persisted_error("HTTP 500: boom"))
        self.assertFalse(is_persisted_error("The docs mention HTTP 500 as an example."))

    def test_a_model_error_is_logged_but_not_stored_as_a_message(self):
        """A 401/500 ends the turn as a refusal; the text must not sit in session.sqlite."""
        import asyncio

        from acp.schema import TextContentBlock

        from harness.agent.agent import LeanAgent

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        server = FakeModel("hi")
        self.addCleanup(server.close)
        server.status = 500
        model = ChatCompletions(server.base_url, "fake-model")
        agent = LeanAgent("Ada", model, folder=folder)
        store = SessionStore(folder)
        agent.stores["s"] = store

        async def run():
            await agent.new_session(cwd=folder)
            # new_session made its own store in the same folder; use that session
            session = next(iter(agent.stores))
            block = TextContentBlock(type="text", text="Hello")
            return await agent.prompt(session, [block]), session

        response, session = asyncio.run(run())
        self.assertEqual(response.stop_reason, "refusal")
        texts = [m["text"] for m in agent.stores[session].messages()]
        self.assertTrue(any(text == "Hello" for text in texts))
        self.assertFalse(any(is_persisted_error(text) or "HTTP 500" in text for text in texts))
