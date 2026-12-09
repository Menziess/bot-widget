"""A question sent through gbot comes back into the widget chat.

The gbot here is fake: a function that records the arguments and returns scripted
JSON. No network and no Qt.
"""

import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from botwidget.cli_json import Result
from botwidget.gbot_reply import ask

ORIGIN = "acp:bot"
BOT = "General"
CORR = "round-1"


def bot_message(text: str, entry_id: str) -> dict:
    return {"kind": "send-message", "id": entry_id, "timestampMs": 5,
            "message": {"type": "text", "content": text}}


def thread_data(entries: list) -> dict:
    return {"transcript": {"entries": entries}}


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class FakeGbot:
    """Scripted answers. `threads` are the polls after the send, in order."""

    def __init__(self, threads: list, send: dict | None = None):
        self.threads = list(threads)
        self.send = send if send is not None else {"result": {"accepted": True}, "delivery": "unknown"}
        self.calls = []

    def run(self, args, timeout, wake=False):
        self.calls.append((list(args), wake))
        if args[0] == "send":
            return Result(0, self.send, "")
        if args[0] == "thread" and "--after" not in args:
            return Result(0, thread_data([{"id": "cursor-0", "kind": "other"}]), "")
        data = self.threads.pop(0) if self.threads else thread_data([])
        return Result(0, data, "")


class Ask(unittest.TestCase):
    """Should bring the correlated reply into the originating chat."""

    def deliver_of(self):
        got = []

        def deliver(origin, text):
            got.append((origin, text))
            return True

        return got, deliver

    def ask(self, fake, timeout_s=100.0, block=True, deliver=None):
        got, default = self.deliver_of()
        clock = Clock()
        reply = ask(BOT, "question", origin=ORIGIN, correlation=CORR, timeout_s=timeout_s,
                    block=block, deliver=deliver or default, run=fake.run, sleep=clock.sleep, now=clock.now)
        return got, reply

    def test_a_reply_that_is_already_there_is_delivered(self):
        """Should hand the bot's text to the originating chat when the first look finds it."""
        fake = FakeGbot([thread_data([bot_message(f"pong {CORR}", "m1")])])
        got, reply = self.ask(fake)
        self.assertEqual(got, [(ORIGIN, f"pong {CORR}")])
        self.assertEqual(reply.text, f"pong {CORR}")
        self.assertEqual(reply.error, "")
        send = next(args for args, _wake in fake.calls if args[0] == "send")
        self.assertEqual(send, ["send", BOT, "--json", "--reply-mode", "manual",
                                 "--correlation-id", CORR, "--", "question"])
        self.assertEqual(fake.calls[0][1], False, "a look never wakes the app")
        self.assertTrue(fake.calls[1][1], "the send may wake the app")

    def test_a_late_reply_is_delivered(self):
        """Should keep looking until the reply shows up."""
        fake = FakeGbot([
            thread_data([]),
            thread_data([bot_message("still thinking", "m1")]),
            thread_data([bot_message(f"pong {CORR}", "m2")]),
        ])
        got, reply = self.ask(fake)
        self.assertEqual(got, [(ORIGIN, f"pong {CORR}")])
        self.assertEqual(reply.text, f"pong {CORR}")
        polls = [args for args, _wake in fake.calls if args[0] == "thread" and "--after" in args]
        self.assertEqual(len(polls), 3)

    def test_no_reply_before_the_timeout_is_reported(self):
        """Should say so in the chat when nothing comes back, and then stop."""
        fake = FakeGbot([])
        got, reply = self.ask(fake, timeout_s=3)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], ORIGIN)
        self.assertIn("No reply from General", got[0][1])
        self.assertIn(CORR, got[0][1])
        self.assertEqual(reply.text, got[0][1])
        self.assertLess(sum(1 for args, _wake in fake.calls if args[0] == "thread"), 8)

    def test_unrelated_messages_before_the_reply_are_ignored(self):
        """Should skip traffic that is not the reply, including an earlier poll."""
        user = {"kind": "message", "role": "user", "id": "u1", "content": f"question {CORR}"}
        other = bot_message("unrelated status", "m1")
        tool = {"kind": "send-message", "id": "m2", "toAgent": {"id": "a"},
                "message": {"type": "text", "content": f"secret {CORR}"}}
        fake = FakeGbot([
            thread_data([other]),
            thread_data([user, tool, other, bot_message(f"pong {CORR}", "m3")]),
        ])
        got, _reply = self.ask(fake)
        self.assertEqual(got, [(ORIGIN, f"pong {CORR}")])

    def test_a_different_correlation_is_not_the_reply(self):
        """Should wait for this question's id and ignore a reply to another one."""
        fake = FakeGbot([
            thread_data([bot_message("pong other-question", "m1")]),
            thread_data([bot_message(f"pong {CORR}", "m2")]),
        ])
        got, _reply = self.ask(fake)
        self.assertEqual(got, [(ORIGIN, f"pong {CORR}")])

    def test_the_caller_returns_before_the_reply(self):
        """Should not block the caller while gbot is still working."""
        release = threading.Event()

        def run(args, timeout, wake=False):
            if args[0] == "send":
                release.wait(2)
                return Result(0, {"result": {"accepted": True}}, "")
            if "--after" not in args:
                return Result(0, thread_data([{"id": "cursor-0", "kind": "other"}]), "")
            return Result(0, thread_data([bot_message(f"pong {CORR}", "m1")]), "")

        box = {}

        def invoke():
            _got, deliver = self.deliver_of()
            box["reply"] = ask(BOT, "question", origin=ORIGIN, correlation=CORR, timeout_s=30,
                               block=False, deliver=deliver, run=run, sleep=lambda _s: None,
                               now=lambda: 0.0)

        worker = threading.Thread(target=invoke)
        worker.start()
        worker.join(1)
        self.assertFalse(worker.is_alive(), "ask waited for the reply")
        release.set()
        self.assertTrue(box["reply"].done.wait(2))
        self.assertEqual(box["reply"].text, f"pong {CORR}")
