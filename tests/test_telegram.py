import json
import unittest
from unittest import mock

from botwidget import telegram
from botwidget.telegram import (
    TelegramClient,
    TelegramConfig,
    chunk_text,
    handle_update,
    load_config,
    process_updates,
)


class FakeClient:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))


class FakeAgent:
    def __init__(self, answer="pong"):
        self.answer = answer
        self.calls = []
        self.reset_calls = 0

    def ask(self, text):
        self.calls.append(text)
        return self.answer

    def reset(self):
        self.reset_calls += 1
        return True


class FakeHttp:
    def __init__(self, data=None, fail=False):
        self.data = data or {}
        self.fail = fail
        self.posts = []

    def get(self, url, timeout=10):
        if self.fail:
            raise OSError("refused")
        return self.data.get(url, {})

    def post(self, url, payload, headers=None, timeout=10):
        self.posts.append((url, payload, headers))
        if self.fail:
            raise OSError("refused")
        return {}


def update(text, user_id=42, chat_id=7, update_id=1):
    return {"update_id": update_id, "message": {"text": text,
                                                 "from": {"id": user_id}, "chat": {"id": chat_id}}}


CONFIG = TelegramConfig(token="tok", allowed_user_ids=frozenset({42}))


class ConfigTest(unittest.TestCase):
    def test_empty_allowlist_refuses(self):
        """Should refuse to start when TELEGRAM_ALLOWED_USER_IDS is empty or missing."""
        for environ in ({}, {"TELEGRAM_BOT_TOKEN": "tok"},
                        {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_ALLOWED_USER_IDS": ""},
                        {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_ALLOWED_USER_IDS": "abc"},
                        {"TELEGRAM_ALLOWED_USER_IDS": "42"}):
            with self.assertRaises(ValueError):
                load_config(environ)

    def test_allowlist_parses_numeric_ids(self):
        """Should keep numeric user IDs and drop junk entries."""
        config = load_config({"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_ALLOWED_USER_IDS": "42, 7,,abc,43"})
        self.assertEqual(config.allowed_user_ids, frozenset({42, 7, 43}))

    def test_main_refuses_without_polling(self):
        """Should exit 2 and never poll when the allowlist is empty."""
        with mock.patch.object(telegram, "run_loop") as run_loop:
            self.assertEqual(telegram.main(environ={"TELEGRAM_BOT_TOKEN": "tok"}), 2)
        run_loop.assert_not_called()


class AllowlistTest(unittest.TestCase):
    def test_non_allowed_user_is_dropped_silently(self):
        """Should not reply to, or route, a message from a user ID not on the allowlist."""
        client, agent = FakeClient(), FakeAgent()
        self.assertFalse(handle_update(update("hello", user_id=99), CONFIG, client, agent, FakeHttp()))
        self.assertEqual(client.sent, [])
        self.assertEqual(agent.calls, [])

    def test_allowed_plain_text_routes_to_agent(self):
        """Should send the agent's reply back in the same chat."""
        client, agent = FakeClient(), FakeAgent()
        self.assertTrue(handle_update(update("hello"), CONFIG, client, agent, FakeHttp()))
        self.assertEqual(agent.calls, ["hello"])
        self.assertEqual(client.sent, [(7, "pong")])

    def test_process_updates_advances_offset_past_dropped(self):
        """Should advance the offset past allowed and dropped updates alike."""
        client, agent = FakeClient(), FakeAgent()
        offset = process_updates([update("hi", user_id=99, update_id=5), update("hi", update_id=9)],
                                 CONFIG, client, agent, FakeHttp())
        self.assertEqual(offset, 10)
        self.assertEqual(agent.calls, ["hi"])


class SlashCommandsTest(unittest.TestCase):
    def test_help_lists_commands(self):
        """Should answer /help with the command list."""
        client = FakeClient()
        handle_update(update("/help"), CONFIG, client, FakeAgent(), FakeHttp())
        self.assertIn("/task", client.sent[0][1])
        self.assertIn("/status", client.sent[0][1])

    def test_status_reports_model_and_factory(self):
        """Should report local model status and Software Factory status from GET /api."""
        http = FakeHttp({telegram.FACTORY_API: {"tasks": [1, 2, 3]},
                        "http://127.0.0.1:8080/v1/models": {"data": [{"id": "local"}]}})
        client = FakeClient()
        handle_update(update("/status"), CONFIG, client, FakeAgent(), http,
                     environ={"HARNESS_MODEL_BASE_URL": "http://127.0.0.1:8080/v1"})
        text = client.sent[0][1]
        self.assertIn("Local model: reachable", text)
        self.assertIn("Software Factory: reachable", text)
        self.assertIn("tasks: 3", text)

    def test_status_still_replies_when_factory_is_down(self):
        """Should reply with both unreachable lines instead of raising when the factory is down."""
        client = FakeClient()
        handle_update(update("/status"), CONFIG, client, FakeAgent(), FakeHttp(fail=True))
        text = client.sent[0][1]
        self.assertIn("Local model: unreachable", text)
        self.assertIn("Software Factory: unreachable", text)

    def test_task_posts_add_task(self):
        """Should queue /task via POST /act with the dashboard header and add-task payload."""
        http = FakeHttp()
        handle_update(update("/task dotfiles Fix the thing"), CONFIG, FakeClient(), FakeAgent(), http)
        url, payload, headers = http.posts[0]
        self.assertEqual(url, telegram.FACTORY_ACT)
        self.assertEqual(headers, {"X-Loop-Dashboard": "1"})
        self.assertEqual(payload, {"name": "add-task", "arg": {"repo": "dotfiles", "text": "Fix the thing"}})

    def test_task_without_arguments_asks_for_usage(self):
        """Should not POST when /task has no repo or text."""
        http = FakeHttp()
        client = FakeClient()
        handle_update(update("/task onlyrepo"), CONFIG, client, FakeAgent(), http)
        self.assertEqual(http.posts, [])
        self.assertIn("Usage: /task", client.sent[0][1])

    def test_reset_starts_fresh_session(self):
        """Should call agent.reset on /reset and confirm."""
        agent = FakeAgent()
        client = FakeClient()
        handle_update(update("/reset"), CONFIG, client, agent, FakeHttp())
        self.assertEqual(agent.reset_calls, 1)
        self.assertIn("fresh chat session", client.sent[0][1])

    def test_unknown_command_is_named(self):
        """Should tell an allowed user an unknown command is unknown, without routing it."""
        agent = FakeAgent()
        client = FakeClient()
        handle_update(update("/nope"), CONFIG, client, agent, FakeHttp())
        self.assertEqual(agent.calls, [])
        self.assertIn("Unknown command", client.sent[0][1])

    def test_long_agent_reply_is_chunked(self):
        """Should send a long reply as multiple messages, each under 4096 characters."""
        agent = FakeAgent(answer="\n\n".join("paragraph " + "x" * 3000 for _ in range(3)))
        client = FakeClient()
        handle_update(update("long"), CONFIG, client, agent, FakeHttp())
        self.assertGreater(len(client.sent), 1)
        self.assertTrue(all(len(text) <= 4096 for _, text in client.sent))


class ChunkTextTest(unittest.TestCase):
    def test_paragraph_boundary_preferred(self):
        """Should split on paragraph boundaries when the text exceeds the limit."""
        chunks = chunk_text("\n\n".join("p" * 3000 for _ in range(2)))
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len(chunk) <= 4096 for chunk in chunks))

    def test_line_boundary_preferred(self):
        """Should split on line boundaries when the text exceeds the limit."""
        chunks = chunk_text("\n".join("l" * 3000 for _ in range(2)))
        self.assertEqual(len(chunks), 2)

    def test_single_long_word_hard_cut(self):
        """Should hard-cut a word longer than the limit, preserving every character."""
        chunks = chunk_text("x" * 9000)
        self.assertEqual([len(chunk) for chunk in chunks], [4096, 4096, 808])
        self.assertEqual("".join(chunks), "x" * 9000)

    def test_paragraph_boundary_preferred_over_partial_next_paragraph(self):
        """Should break at a paragraph boundary even when words of the next paragraph would fit."""
        para1, para2 = "one two three", "four five six seven"
        self.assertEqual(chunk_text(f"{para1}\n\n{para2}", limit=20), [para1, para2])

    def test_line_boundary_preferred_over_partial_next_line(self):
        """Should break at a line boundary even when words of the next line would fit."""
        line1, line2 = "one two three", "four five six seven"
        self.assertEqual(chunk_text(f"{line1}\n{line2}", limit=20), [line1, line2])

    def test_small_paragraphs_share_a_chunk(self):
        """Should pack several whole paragraphs into one chunk while they fit."""
        self.assertEqual(chunk_text("aaa\n\nbbb\n\nccc", limit=20), ["aaa\n\nbbb\n\nccc"])

    def test_word_boundary_when_no_paragraph_or_line_split(self):
        """Should break at a word boundary when a single line does not fit."""
        self.assertEqual(chunk_text("aaa bbb ccc", limit=10), ["aaa bbb", "ccc"])

    def test_short_and_empty_text(self):
        """Should return one chunk for short text and none for empty text."""
        self.assertEqual(chunk_text("hi"), ["hi"])
        self.assertEqual(chunk_text(""), [])


class _Response:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self._body


class _FakeOpener:
    def __init__(self, payload):
        self.payload = payload
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append((request.full_url, json.loads(request.data or b"{}")))
        return _Response(self.payload)


class TelegramClientTest(unittest.TestCase):
    def test_get_updates_and_send_message_hit_the_bot_api(self):
        """Should call getUpdates with offset and sendMessage with chat_id and text."""
        opener = _FakeOpener({"ok": True, "result": [{"update_id": 3}]})
        client = TelegramClient("tok", opener=opener)
        self.assertEqual(client.get_updates(offset=3), [{"update_id": 3}])
        client.send_message(7, "hi")
        self.assertEqual(opener.requests[0][0], "https://api.telegram.org/bottok/getUpdates")
        self.assertEqual(opener.requests[0][1]["offset"], 3)
        self.assertEqual(opener.requests[1][0], "https://api.telegram.org/bottok/sendMessage")
        self.assertEqual(opener.requests[1][1], {"chat_id": 7, "text": "hi"})

    def test_http_api_base_is_refused(self):
        """Should refuse a plain-http API base because the token travels in the URL."""
        with self.assertRaises(ValueError):
            TelegramClient("tok", api_base="http://api.telegram.org")

    def test_error_response_raises(self):
        """Should raise when the API answers ok=false."""
        client = TelegramClient("tok", opener=_FakeOpener({"ok": False, "description": "bad"}))
        with self.assertRaises(RuntimeError):
            client.get_updates()


if __name__ == "__main__":
    unittest.main()
