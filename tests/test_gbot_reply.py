"""A question sent through gbot comes back into the widget chat.

The gbot here is fake: a function that records the arguments and returns scripted
JSON. No network and no Qt.
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from botwidget import gbot_reply, openbot, remote
from botwidget.cli_json import Result
from botwidget.gbot_reply import ask, deliver_reply, register

os.environ["BOTWIDGET_REPLY_ARM"] = "0"

ORIGIN = "acp:bot"
BOT = "General"
CORR = "round-1"

# CreateProcess runs a PE image. A shebang script or a .cmd is WinError 193, so Windows
# gets this console trampoline: it runs the interpreter named in "<exe>.python" on "<exe>.py"
# and appends the original arguments after argv0. Rebuild with the comment in win_trampoline.c.
_TRAMPOLINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "win_trampoline.exe")


def executable_program(folder: str, name: str, source: str) -> str:
    """A program subprocess can start on this OS, running `source` as Python."""
    if os.name == "nt":
        path = os.path.join(folder, name + ".exe")
        with open(_TRAMPOLINE, "rb") as src, open(path, "wb") as dst:
            dst.write(src.read())
        with open(path + ".py", "w", newline="\n") as handle:
            handle.write(source)
        with open(path + ".python", "wb") as handle:
            handle.write(sys.executable.encode("utf-16le"))
        return path
    path = os.path.join(folder, name)
    with open(path, "w", newline="\n") as handle:
        handle.write("#!/usr/bin/env python3\n" + source)
    os.chmod(path, 0o755)
    return path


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

    def __init__(self, threads: list, send: dict | None = None, send_rc: int = 0):
        self.threads = list(threads)
        self.send = send if send is not None else {"result": {"accepted": True}, "delivery": "unknown"}
        self.send_rc = send_rc
        self.calls = []

    def run(self, args, timeout, wake=False):
        self.calls.append((list(args), wake))
        if args[0] == "send":
            note = "" if self.send_rc == 0 else "gbot failed"
            return Result(self.send_rc, self.send, note)
        if args[0] == "thread" and "--after" not in args:
            return Result(0, thread_data([{"id": "cursor-0", "kind": "other"}]), "")
        data = self.threads.pop(0) if self.threads else thread_data([])
        return Result(0, data, "")


class Wall:
    def __init__(self):
        self.t = 1_000.0

    def __call__(self) -> float:
        return self.t


class Ask(unittest.TestCase):
    """Should bring the correlated reply into the originating chat."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        os.environ["BOTWIDGET_REPLIES"] = os.path.join(self.folder.name, "replies.json")
        os.environ["BOTWIDGET_REPLY_ARM"] = "0"

    def deliver_of(self):
        got = []

        def deliver(origin, text):
            got.append((origin, text))
            return True

        return got, deliver

    def ask(self, fake, timeout_s=100.0, block=True, deliver=None, gateway=True, wake=None, bot=BOT):
        got, default = self.deliver_of()
        clock = Clock()
        self.wall = Wall()
        reply = ask(bot, "question", origin=ORIGIN, correlation=CORR, timeout_s=timeout_s,
                    block=block, deliver=deliver or default, run=fake.run, sleep=clock.sleep, now=clock.now,
                    gateway=gateway, wake=wake, wall=self.wall)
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
                               now=lambda: 0.0, gateway=True)

        worker = threading.Thread(target=invoke)
        worker.start()
        worker.join(1)
        self.assertFalse(worker.is_alive(), "ask waited for the reply")
        release.set()
        self.assertTrue(box["reply"].done.wait(2))
        self.assertEqual(box["reply"].text, f"pong {CORR}")

    def test_thread_polling_runs_only_with_gateway_auth(self):
        """Should read the thread when gateway auth is present, and not when it is absent."""
        for gateway, expect_thread in ((True, True), (False, False)):
            with self.subTest(gateway=gateway):
                fake = FakeGbot([thread_data([bot_message(f"pong {CORR}", "m1")])])
                woke = []
                got, reply = self.ask(
                    fake, gateway=gateway,
                    wake=lambda bot, text, box=woke: box.append((bot, text)) or (True, ""))
                threads = [args for args, _wake in fake.calls if args[0] == "thread"]
                if expect_thread:
                    self.assertTrue(threads)
                    self.assertEqual(woke, [])
                    self.assertEqual(got, [(ORIGIN, f"pong {CORR}")])
                    self.assertEqual(reply.route, "gbot")
                    self.assertNotIn("[reply:", fake.calls[-1][0][-1])
                else:
                    self.assertEqual(threads, [])
                    self.assertEqual(woke, [])
                    self.assertEqual(reply.route, "gbot")
                    self.assertIn(f"[reply:{CORR}]", fake.calls[-1][0][-1])
                    self.assertIn(f"{sys.executable} -m botwidget reply {CORR}", fake.calls[-1][0][-1])
                    self.assertEqual(got, [])
                    self.assertEqual(deliver_reply(CORR, f"pong {CORR}", now=self.wall(), deliver=self.deliver_of()[1]), "")

    def test_a_failed_gbot_send_wakes_with_the_reply_tag(self):
        """Should fall back to the webhook, tagged, and not read the thread."""
        fake = FakeGbot([], send_rc=1)
        woke = []

        def wake(bot, text):
            woke.append((bot, text))
            return True, ""

        got, reply = self.ask(fake, gateway=False, wake=wake, bot="Ada")
        self.assertEqual(reply.route, "webhook")
        self.assertEqual(woke[0][0], "Ada", "the bot name comes from the caller")
        self.assertTrue(woke[0][1].startswith("question\n"))
        self.assertIn(f"[reply:{CORR}]", woke[0][1])
        self.assertIn("Answer with:", woke[0][1])
        self.assertIn(f"{sys.executable} -m botwidget reply {CORR}", woke[0][1])
        self.assertEqual([args[0] for args, _wake in fake.calls], ["send"])
        landed = []

        def deliver(origin, text):
            landed.append((origin, text))
            return True

        self.assertEqual(deliver_reply(CORR, "pong here", now=self.wall(), deliver=deliver), "")
        self.assertEqual(landed, [(ORIGIN, "pong here")])
        self.assertEqual(got, [], "the webhook itself is not the answer")

    def test_when_gbot_and_the_webhook_both_fail_the_chat_hears_why(self):
        """Should put the failure in the originating chat and leave no waiting id."""
        fake = FakeGbot([], send_rc=1)
        got, reply = self.ask(fake, gateway=False, wake=lambda _bot, _text: (False, "webhook failed"))
        self.assertEqual(got[0][0], ORIGIN)
        self.assertTrue(got[0][1])
        self.assertIn("unknown", deliver_reply(CORR, "pong", now=self.wall(), deliver=lambda *_a: True))
        self.assertEqual(reply.route, "")


class ReplyCommand(unittest.TestCase):
    """Should match a waiting id and refuse one that is unknown or expired."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        os.environ["BOTWIDGET_REPLIES"] = os.path.join(self.folder.name, "replies.json")
        os.environ["BOTWIDGET_REPLY_ARM"] = "0"
        self.wall = Wall()

    def test_an_unknown_id_exits_nonzero(self):
        """Should say the id is unknown and exit nonzero, without calling the widget."""
        with self.assertRaises(SystemExit) as caught:
            remote.main(["reply", "missing-id", "pong"])
        self.assertNotEqual(caught.exception.code, 0)
        self.assertIn("unknown", str(caught.exception.code))

    def test_an_expired_id_exits_nonzero(self):
        """Should say the id expired and exit nonzero."""
        register("old-id", ORIGIN, "Ada", time.time() - 5)
        with self.assertRaises(SystemExit) as caught:
            remote.main(["reply", "old-id", "pong"])
        self.assertNotEqual(caught.exception.code, 0)
        self.assertIn("expired", str(caught.exception.code))

    def test_the_answer_goes_to_the_chat_that_asked(self):
        """Should deliver into that origin and not into the other waiting chat."""
        register("id-one", "acp:one", "Ada", self.wall() + 50)
        register("id-two", "acp:two", "Bea", self.wall() + 50)
        got = []

        def deliver(origin, text):
            got.append((origin, text))
            return True

        self.assertEqual(deliver_reply("id-two", "pong two", now=self.wall(), deliver=deliver), "")
        self.assertEqual(got, [("acp:two", "pong two")])
        self.assertIn("unknown", deliver_reply("id-two", "again", now=self.wall(), deliver=deliver))
        self.assertEqual(deliver_reply("id-one", "pong one", now=self.wall(), deliver=deliver), "")
        self.assertEqual(got[1], ("acp:one", "pong one"))

    def test_ask_with_the_id_prefix_sends_the_answer_to_that_chat(self):
        """Should keep `botwidget ask <origin> "<id> <answer>"` as another way to deliver."""
        register("abc", ORIGIN, "Ada", time.time() + 50)
        calls = []

        def fake_call(path, body=None):
            calls.append((path, body))
            if body is None:
                return {"messages": [], "approvals": [], "active": False}
            return {"ok": True}

        with mock.patch.object(remote.time, "sleep"), mock.patch.object(remote, "_call", fake_call):
            remote.main(["ask", ORIGIN, "abc pong extra"])
        sent = [body for path, body in calls if body and body.get("text")]
        self.assertEqual(sent[0], {"bot": ORIGIN, "text": "pong extra"})
        self.assertIn("unknown", deliver_reply("abc", "again", deliver=lambda *_a: True))

    def test_a_normal_ask_is_not_captured(self):
        """Should send the words the user typed when they are not a waiting id."""
        calls = []

        def fake_call(path, body=None):
            calls.append(body)
            if body is None:
                return {"messages": [], "approvals": [], "active": False}
            return {"ok": True}

        with mock.patch.object(remote.time, "sleep"), mock.patch.object(remote, "_call", fake_call):
            remote.main(["ask", ORIGIN, "hello there"])
        self.assertEqual(calls[1], {"bot": ORIGIN, "text": "hello there"})


class GatewayDoctor(unittest.TestCase):
    """Should treat gbot doctor's gateway line as the switch for thread polling."""

    def test_present_is_on_and_no_is_off(self):
        """Should read `gateway auth: present` as on, and `gateway auth: no` as off."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        out = os.path.join(folder.name, "out.txt")
        script = executable_program(
            folder.name, "gbot",
            "import pathlib, sys\n"
            f"sys.stdout.write(pathlib.Path({out!r}).read_text())\n")
        old = openbot.GBOT
        self.addCleanup(setattr, openbot, "GBOT", old)
        openbot.GBOT = script
        with open(out, "w") as handle:
            handle.write("gateway auth: present\n")
        gbot_reply._gateway = None
        self.assertTrue(gbot_reply.gateway_auth())
        with open(out, "w") as handle:
            handle.write("gateway auth: no\n")
        self.assertTrue(gbot_reply.gateway_auth(), "the first answer stays for this process")
        gbot_reply._gateway = None
        self.assertFalse(gbot_reply.gateway_auth())


class WakeScript(unittest.TestCase):
    """Should call the wake script with the bot's name and the tagged text."""

    def test_a_missing_script_fails_closed(self):
        """Should not raise, and should not pretend the message went out."""
        with mock.patch.object(gbot_reply, "wake_script", return_value=""):
            ok, note = gbot_reply.wake_bot("Ada", "hello")
        self.assertFalse(ok)
        self.assertTrue(note)

    def test_the_script_is_given_the_bot_and_the_text(self):
        """Should pass the name and the message as arguments, not through a shell."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        recorded = os.path.join(folder.name, "args")
        script = executable_program(
            folder.name, "wake-bot",
            "import pathlib, sys\n"
            f"pathlib.Path({recorded!r}).write_text('\\n'.join(sys.argv[1:]))\n")
        with mock.patch.object(gbot_reply, "wake_script", return_value=script):
            ok, note = gbot_reply.wake_bot("Ada", "hello there")
        self.assertTrue(ok, note)
        with open(recorded) as handle:
            self.assertEqual(handle.read().splitlines(), ["Ada", "hello there"])
