"""Phase 1: an ACP agent behind the calls the face already makes, driven by the fake agent."""

import asyncio
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

from botwidget import acplink
from botwidget.acplink import AcpLink

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE = f"{sys.executable} {os.path.join(ROOT, 'tests', 'fake_acp_agent.py')}"


def wait_for(condition, timeout: float = 20.0):
    """Wait for something the agent pushes; the link answers from another thread."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


CONFIGURED = {"acp_bots": [
    {"name": "Local Bot", "command": "python -m harness.agent",
     "env": {"HARNESS_MODEL": "local", "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:8080/v1",
             "PATH": "/nope", "api_key": "leak"}, "key_file": "~/.config/llm/key"},
    {"name": "no command"},
    "not an entry",
]}


class Configured(unittest.TestCase):
    """A face per bot in widget.json, with its own command, env and key file."""

    def test_a_configured_bot_becomes_a_face_with_its_command_and_its_harness_env(self):
        with mock.patch.object(acplink, "widget_config", return_value=CONFIGURED):
            bots = acplink.configured_bots()
            self.assertEqual([bot["id"] for bot in bots], ["acp:local-bot"])
            self.assertEqual(bots[0]["name"], "Local Bot")
            self.assertEqual(acplink.target_for("acp:local-bot"), "python -m harness.agent")
            options = acplink.options_for("acp:local-bot")
        self.assertEqual(options["face"], "acp:local-bot")
        self.assertEqual(options["env"], {"HARNESS_MODEL": "local",
                                          "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:8080/v1"})
        self.assertEqual(options["key_file"], "~/.config/llm/key",
                         "only the path is in widget.json, never the key")

    def test_an_unconfigured_face_falls_back_to_the_settings(self):
        with mock.patch.object(acplink, "widget_config", return_value={"acp_target": "hermes-acp"}):
            self.assertEqual(acplink.target_for("acp:whatever"), "hermes-acp")
            self.assertEqual(acplink.options_for("acp:whatever"), {})

    def test_the_key_is_read_from_its_file_into_the_environment(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        key = os.path.join(folder, "key")
        with open(key, "w") as fh:
            fh.write("sk-from-file\n")
        link = AcpLink("python -m harness.agent", env={"HARNESS_MODEL": "local"}, key_file=key)
        self.addCleanup(link.close)
        self.addCleanup(shutil.rmtree, link.room(), True)
        self.assertEqual(link._environment(),
                         {"HARNESS_MODEL": "local", "HARNESS_MODEL_API_KEY": "sk-from-file",
                          "HARNESS_FACE": link.face})

    def test_a_key_file_that_cannot_be_read_says_which_file(self):
        link = AcpLink("python -m harness.agent", key_file="/nonexistent/llm/key")
        self.addCleanup(link.close)
        self.addCleanup(shutil.rmtree, link.room(), True)
        with self.assertRaises(RuntimeError) as caught:
            link._environment()
        self.assertIn("/nonexistent/llm/key", str(caught.exception))

    def test_a_prefixed_id_is_kept_once_and_the_connection_supplies_the_key(self):
        """Should ignore a second bot with the same id, and read the key file from the connection."""
        config = {"connections": [{"id": "c", "base_url": "http://127.0.0.1:9/v1", "model": "qwen",
                                   "key_file": "/keys/one", "enabled": True}],
                  "acp_bots": [
                      {"id": "acp:same", "name": "One", "command": "python -m harness.agent", "connection": "c"},
                      {"id": "acp:same", "name": "Two", "command": "python -m harness.agent", "connection": "c"},
                  ]}
        with mock.patch.object(acplink, "widget_config", return_value=config):
            bots = acplink.configured_bots()
        self.assertEqual([bot["id"] for bot in bots], ["acp:same"])
        self.assertEqual(bots[0]["key_file"], "/keys/one")
        self.assertEqual(bots[0]["env"]["HARNESS_MODEL"], "qwen")


class AcpTurns(unittest.TestCase):
    def link(self, **kwargs) -> AcpLink:
        face = "acp:test-" + next(tempfile._get_candidate_names())
        kwargs.setdefault("face", face)
        env = dict(kwargs.get("env") or {})
        if "HARNESS_AGENT_DIR" not in env:
            agent_folder = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, agent_folder, True)
            env["HARNESS_AGENT_DIR"] = agent_folder
        kwargs["env"] = env
        link = AcpLink(FAKE, **kwargs)
        self.addCleanup(shutil.rmtree, link.room(), True)
        self.addCleanup(link.close)
        return link

    def test_a_message_shows_the_thought_as_activity_and_then_the_answer(self):
        link = self.link()
        ok, error = link.send("slow down")
        self.assertTrue(ok, error)
        self.assertTrue(link.active(), "the face keeps drawing while the turn runs")
        self.assertTrue(link.chat()["turn"], "the face shows Thinking before the first thought arrives")
        self.assertTrue(wait_for(lambda: link.chat()["activity"].startswith("step")))
        link.cancel()
        self.assertTrue(wait_for(lambda: not link.active()))
        chat = link.chat()
        self.assertEqual(chat["activity"], "")
        self.assertFalse(chat["turn"])
        self.assertEqual([message["role"] for message in chat["messages"]], ["user", "bot"])
        self.assertIn("part 0", chat["messages"][-1]["text"])

    def test_new_user_and_bot_messages_carry_a_numeric_ts(self):
        link = self.link()
        link.send("hello")
        self.assertTrue(wait_for(lambda: not link.active()))
        messages = link.chat()["messages"]
        self.assertEqual([message["role"] for message in messages], ["user", "bot"])
        for message in messages:
            self.assertIsInstance(message["ts"], (int, float), message)

    def test_a_reset_forgets_the_conversation_and_the_next_message_starts_a_fresh_session(self):
        link = self.link()
        link.send("hello")
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertTrue(os.path.exists(os.path.join(link.room(), "session.json")))
        link.reset()
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.chat()["messages"], [])
        self.assertFalse(os.path.exists(os.path.join(link.room(), "session.json")), "no session to load again")
        link.send("again")
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual([message["role"] for message in link.chat()["messages"]], ["user", "bot"])

    def test_a_reset_clears_the_session_store_in_memory_and_on_disk(self):
        """session.json was not enough: the same session.sqlite was reopened, so a Qwen 500 stuck."""
        from harness.agent.store import SessionStore
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        store.add("user", "hello")
        store.add("bot", "hi")
        store.add_tool_result("read_file", "shown", "full")
        store.set("facts", "keep me?")
        store.close()
        link = self.link(env={"HARNESS_AGENT_DIR": folder, "HARNESS_BOT": "Ada"})
        self.assertEqual(link.agent_dir(), folder)
        link.send("hello")
        self.assertTrue(wait_for(lambda: not link.active()))
        link.reset()
        self.assertTrue(wait_for(lambda: not link.active() and not os.path.exists(
            os.path.join(link.room(), "session.json"))))
        self.assertEqual(link.chat()["messages"], [])
        again = SessionStore(folder)
        self.addCleanup(again.close)
        self.assertEqual(again.messages(), [])
        self.assertEqual(again.tool_results(), [])
        self.assertEqual(again.get("facts"), "")

    def test_a_restart_loads_the_saved_session(self):
        face = "acp:restart-" + next(tempfile._get_candidate_names())
        first = AcpLink(FAKE, face=face)
        self.addCleanup(shutil.rmtree, first.room(), True)
        first.send("hello")
        self.assertTrue(wait_for(lambda: not first.active()))
        first.close()
        second = AcpLink(FAKE, face=face)
        self.addCleanup(second.close)
        second.send("again")
        self.assertTrue(wait_for(lambda: not second.active()))
        self.assertTrue(wait_for(lambda: any("restored" in message["text"]
                                             for message in second.chat()["messages"])),
                        "the saved session is in the bubble before the next message")
        messages = second.chat()["messages"]
        self.assertEqual([message["role"] for message in messages], ["bot", "user", "bot"])
        self.assertIn("restored", messages[0]["text"])

    def test_a_turn_cut_off_by_a_restart_is_picked_up_again_without_a_message_from_you(self):
        face = "acp:resume-" + next(tempfile._get_candidate_names())
        first = AcpLink(FAKE, face=face)
        self.addCleanup(shutil.rmtree, first.room(), True)
        first.send("hello")
        self.assertTrue(wait_for(lambda: not first.active()))
        first.close(wait=5)  # until its agent is gone: a process still open when its loop ends is a warning on Windows
        second = AcpLink(FAKE, face=face, env={"FAKE_ACP_INTERRUPTED": "1"})
        self.addCleanup(second.close, 5)
        self.assertTrue(wait_for(lambda: any("[resume]" in message["text"] for message in second.chat()["messages"])),
                        "the agent answered the turn that was cut off")
        self.assertTrue(wait_for(lambda: not second.active()))
        self.assertNotIn("user", [message["role"] for message in second.chat()["messages"][1:]],
                         "picking up again is not a new message of yours")

    def test_a_model_error_is_shown_in_the_note_instead_of_a_bare_refusal(self):
        from harness.acp_client import Turn
        link = self.link()

        class Stub:
            async def prompt(self, text):
                return Turn(stop_reason="refusal", error="HTTP 401: invalid api key")

        async def fake_ensure():
            # Boot may call this stand-in before the real opener clears the flag.
            try:
                return Stub()
            finally:
                with link._lock:
                    link._booting = False

        link._ensure = fake_ensure
        with mock.patch.object(acplink, "login_path", return_value=("/usr/bin", "")):
            link.send("hi")
            self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.note(), "HTTP 401: invalid api key")

    def test_a_wake_send_marks_the_prompt_and_a_user_send_does_not(self):
        from harness.acp_client import Turn
        link = self.link()
        seen = []

        class Stub:
            async def prompt(self, text, wake=False):
                seen.append((text, wake))
                return Turn(stop_reason="end_turn")

        async def fake_ensure():
            try:
                return Stub()
            finally:
                with link._lock:
                    link._booting = False

        link._ensure = fake_ensure
        with mock.patch.object(acplink, "login_path", return_value=("/usr/bin", "")):
            link.send("wake up", wake=True)
            self.assertTrue(wait_for(lambda: not link.active()))
            link.send("hello")
            self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(seen, [("wake up", True), ("hello", False)])

    def test_a_cancel_with_nothing_running_never_reaches_the_agent(self):
        link = self.link()

        class Stub:
            cancels = 0

            async def cancel(self):
                Stub.cancels += 1

        link._client = Stub()
        link.cancel()
        self.assertEqual(Stub.cancels, 0)
        link._client = None

    def test_a_short_turn_still_leaves_the_answer_and_no_activity(self):
        link = self.link()
        link.send("hello")
        self.assertTrue(wait_for(lambda: not link.active()))
        chat = link.chat()
        self.assertEqual(chat["activity"], "")
        self.assertIn("Answer hello", chat["messages"][-1]["text"])

    def test_a_permission_request_waits_for_the_bubble_and_the_choice_reaches_the_agent(self):
        link = self.link()
        link.send("please ask")
        self.assertTrue(wait_for(lambda: link.attention()["approvals"]), "the bubble shows Accept and Decline")
        request = link.attention()["approvals"][0]
        self.assertIn("Write", request["reason"])
        self.assertFalse(request["always"], "this ask has no command to remember")
        link.decide(request["requestId"], True)
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.chat()["messages"][-1]["text"], "chose yes")

    def test_an_answer_is_logged_with_who_gave_it_and_the_face_is_woken(self):
        from harness import approvals
        link = self.link()
        woken = []
        link.on_change = lambda: woken.append(1)
        link.send("please ask")
        self.assertTrue(wait_for(lambda: link.attention()["approvals"]))
        self.assertGreaterEqual(len(woken), 2, "the message and the question each wake the face")
        self.assertTrue(link.decide(link.attention()["approvals"][0]["requestId"], False, "cli", "claude"))
        self.assertTrue(wait_for(lambda: not link.active()))
        last = approvals.recent(1)
        self.assertIn('"decision": "declined"', last)
        self.assertIn('"source": "cli"', last)
        self.assertIn('"by": "claude"', last)

    def test_always_allow_is_offered_only_with_that_option_and_the_choice_comes_back(self):
        """Should show the remember choice only when the agent offered it, and return that choice."""
        import asyncio
        link = self.link()

        class Option:
            def __init__(self, kind):
                self.kind = kind

        async def ask(options):
            return await link._ask("shell git status", options)

        waiting = asyncio.run_coroutine_threadsafe(
            ask([Option("allow_once"), Option("allow_always"), Option("reject_once")]), link._loop)
        self.assertTrue(wait_for(lambda: link.attention()["approvals"]))
        request = link.attention()["approvals"][0]
        self.assertTrue(request["always"])
        self.assertTrue(link.chat()["approvals"][0]["always"])
        self.assertTrue(link.decide(request["requestId"], "allow_always"))
        self.assertEqual(waiting.result(2), "allow_always")

        plain = asyncio.run_coroutine_threadsafe(ask([Option("allow_once"), Option("reject_once")]), link._loop)
        self.assertTrue(wait_for(lambda: link.attention()["approvals"]))
        request = link.attention()["approvals"][0]
        self.assertFalse(request["always"])
        link.decide(request["requestId"], True)
        self.assertIs(plain.result(2), True)

    def test_declining_says_no_to_the_agent(self):
        link = self.link()
        link.send("please ask")
        self.assertTrue(wait_for(lambda: link.attention()["approvals"]))
        link.decide(link.attention()["approvals"][0]["requestId"], False)
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.chat()["messages"][-1]["text"], "chose no")

    def test_a_message_while_a_choice_waits_declines_it_and_stops_the_turn(self):
        link = self.link()
        link.send("please ask")
        self.assertTrue(wait_for(lambda: link.attention()["approvals"]))
        link.interrupt()
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.attention()["approvals"], [])
        self.assertTrue(link.send("next")[0], "the turn is over, so the next message goes out")

    def test_the_login_shell_path_is_used_and_a_miss_falls_back_without_a_bubble(self):
        """Should read a login shell between markers, and on a miss keep a usable PATH out of the bubble."""
        acplink.login_path.cache_clear()
        if os.name == "nt":
            self.assertEqual(acplink.login_path(), ("", ""))
            acplink.login_path.cache_clear()
            return
        done = mock.Mock(
            stdout="motd\n__BWPATH_START__/opt/homebrew/bin:/usr/bin__BWPATH_END__\nbye", returncode=0)
        with mock.patch.object(acplink.subprocess, "run", return_value=done) as run:
            acplink.login_path.cache_clear()
            self.assertEqual(acplink.login_path(), ("/opt/homebrew/bin:/usr/bin", ""))
            args = run.call_args.args[0]
            self.assertIn("-lc", args)
            self.assertNotIn("-i", args)
            self.assertNotIn("-ilc", args)
        with mock.patch.object(acplink.subprocess, "run", side_effect=acplink.subprocess.TimeoutExpired("bash", 5)):
            acplink.login_path.cache_clear()
            path, problem = acplink.login_path()
            self.assertEqual(problem, "timed out")
            self.assertTrue(path)
        empty = mock.Mock(stdout="", stderr="no job control\n", returncode=0)
        with mock.patch.object(acplink.subprocess, "run", return_value=empty), \
                mock.patch.object(acplink, "_FALLBACK_BINS", ()), \
                mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            acplink.login_path.cache_clear()
            self.assertEqual(acplink.login_path(), ("/usr/bin:/bin", "no PATH printed (exit 0)"))
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with mock.patch.object(acplink.subprocess, "run", return_value=empty), \
                mock.patch.object(acplink, "_FALLBACK_BINS", (folder,)), \
                mock.patch.dict(os.environ, {"PATH": "/usr/bin"}):
            acplink.login_path.cache_clear()
            path, problem = acplink.login_path()
            self.assertEqual(problem, "no PATH printed (exit 0)")
            self.assertEqual(path.split(os.pathsep)[0], folder)
            self.assertIn("/usr/bin", path.split(os.pathsep))
        blank = mock.Mock(stdout="__BWPATH_START____BWPATH_END__", returncode=0)
        with mock.patch.object(acplink.subprocess, "run", return_value=blank), \
                mock.patch.object(acplink, "_FALLBACK_BINS", ()), \
                mock.patch.dict(os.environ, {"PATH": "/usr/bin"}):
            acplink.login_path.cache_clear()
            self.assertEqual(acplink.login_path(), ("/usr/bin", "login shell PATH was empty"))
        acplink.login_path.cache_clear()

    def test_a_missing_login_path_is_logged_and_stays_out_of_the_bubble(self):
        """Should log the fallback and leave the bubble's note alone."""
        # Patch before creating the link: its background boot may open the agent
        # (and read the login PATH) before a send, so patching after creation races it.
        with mock.patch.object(acplink, "login_path",
                                return_value=("/usr/bin:/home/me/.local/bin", "no PATH printed (exit 0)")), \
                mock.patch("botwidget.lifecycle.note") as noted:
            link = self.link()
            link.send("hello")
            self.assertTrue(wait_for(lambda: not link.active()))
        self.assertNotIn("PATH", link.note())
        self.assertNotIn("Could not read", link.note())
        self.assertTrue(any("fallback" in str(call.args) for call in noted.call_args_list))

    def test_a_running_turn_can_be_cancelled(self):
        link = self.link()
        link.send("slow down")
        self.assertTrue(wait_for(lambda: link.chat()["activity"].startswith("step")))
        link.cancel()
        shown = link.chat()
        self.assertEqual((shown["turn"], shown["activity"]), (False, ""), "stopped at once, before the agent is")
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.note(), "Cancelled.")

    def test_cancel_while_a_turn_runs_ends_it_and_leaves_the_link_open(self):
        """After cancel the link is usable again: the agent stopped but the connection is alive."""
        link = self.link()
        link.send("slow down")
        self.assertTrue(wait_for(lambda: link.chat()["activity"].startswith("step")))
        link.cancel()
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.note(), "Cancelled.")
        # The link should be usable again for a new message
        ok, error = link.send("hello again")
        self.assertTrue(ok, error)
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.note(), "")

    def test_a_failed_turns_line_does_not_linger_under_a_later_answer(self):
        from harness.acp_client import Turn
        link = self.link()
        turns = iter([Turn(stop_reason="refusal", error="boom"),
                      Turn(stop_reason="complete")])

        class Stub:
            async def prompt(self, text):
                return next(turns)

        async def fake_ensure():
            try:
                return Stub()
            finally:
                with link._lock:
                    link._booting = False

        link._ensure = fake_ensure
        with mock.patch.object(acplink, "login_path", return_value=("/usr/bin", "")):
            link.send("first")
            self.assertTrue(wait_for(lambda: not link.active()))
            self.assertEqual(link.chat()["failed"], "boom")
            link.send("second")
            self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.chat()["failed"], "", "a later successful turn clears the stale failure line")

    def test_a_failed_turn_says_so_under_the_conversation(self):
        link = self.link()
        link.send("this will fail")
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(link.chat()["failed"], "The model refused to answer.")

    def test_the_context_meter_and_the_compaction_notice_reach_the_note(self):
        from harness.acp_client import Update
        link = self.link()
        # At 80%: show percentage.
        link._updated(Update("usage", extra={"used": 80, "size": 100}))
        self.assertEqual(link.note(), "Context 80% full.")
        self.assertEqual(link.trouble(), "", "a meter is information, so the face does not look offline")
        link._updated(Update("usage", extra={"jobs_only": True, "jobs": 1}))
        self.assertEqual(link.trouble(), "")
        link._updated(Update("usage", extra={"jobs_only": True, "jobs": 0}))
        link.failed = "HTTP 401: invalid api key"
        self.assertEqual(link.trouble(), "HTTP 401: invalid api key")
        link.failed = ""
        # Below 50%: silence (no chatter for nearly empty windows).
        link._updated(Update("usage", extra={"used": 20, "size": 100}))
        self.assertEqual(link.note(), "")
        # Very small fraction (<1%) is also silent.
        link._updated(Update("usage", extra={"used": 100, "size": 131072}))
        self.assertEqual(link.note(), "")
        # Compacted notice is always shown.
        link._updated(Update("usage", extra={"used": 20, "size": 100, "compacted": True}))
        self.assertEqual(link.note(), "Compacted older turns.")
        # Size 0 shows nothing.
        link._updated(Update("usage", extra={"used": 1, "size": 0}))
        self.assertEqual(link.note(), "")

    def test_an_agent_that_cannot_start_does_not_hang_the_face(self):
        link = AcpLink(f"{sys.executable} -c 'raise SystemExit(1)'")
        self.addCleanup(link.close)
        ok, _error = link.send("hello")
        self.assertTrue(ok, "the message was accepted; the failure comes as a note")
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertIn("did not start", link.chat()["failed"])
        self.assertTrue(link.stopped)

    def test_a_command_with_an_unquoted_space_says_which_program_is_missing_and_how_to_fix_it(self):
        link = AcpLink("/Applications/Bot Widget.app/Contents/MacOS/Bot Widget -m harness.agent")
        self.addCleanup(link.close)
        link.send("hello")
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertIn("'/Applications/Bot' does not exist", link.chat()["failed"])
        self.assertIn("in quotes", link.chat()["failed"])

    def test_a_thought_that_arrives_in_pieces_shows_as_one_growing_line_not_as_the_last_piece(self):
        """Should keep what has come in of the thought: the cloud showed "ok" and "." as the thought went by."""
        from harness.acp_client import Update
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        link._sending = True
        for piece in ("Let", " me", " take", " a", " lo", "ok"):
            link._updated(Update("thought", piece))
        self.assertEqual(link.chat()["activity"], "Let me take a look")
        self.assertEqual(link.chat()["thought"], "Let me take a look", "read sees the whole thought, not only its last line")
        link._updated(Update("thought", "\nNext"))
        self.assertEqual(link.chat()["activity"], "Next", "the line the thought is on now")
        link._updated(Update("tool", "shell ls"))
        link._updated(Update("thought", "Ready"))
        self.assertEqual(link.chat()["activity"], "Ready", "a thought after a tool starts over")

    def test_a_thought_or_tool_that_arrives_after_the_turn_ended_leaves_no_cloud_behind(self):
        from harness.acp_client import Update
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        link._updated(Update("thought", "Too late"))
        link._updated(Update("tool", "shell ls"))
        self.assertEqual(link.chat()["activity"], "")

    def test_a_failed_background_job_is_not_shown_as_the_user(self):
        """Should leave a background notice out of the bubble and out of the loaded history."""
        from botwidget.markdown import conversation_blocks
        from harness.acp_client import Update
        from harness.agent.jobs import format_result

        notice = format_result({
            "job_id": "j9", "command": "boom", "exit_code": 2, "duration": 0.2,
            "status": "exited", "summary": "stderr:\nBOOM-ERR",
        })
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        link._updated(Update("user", notice))
        self.assertFalse(any("BOOM-ERR" in message["text"] for message in link.messages))
        link._updated(Update("user", "a real message"))
        self.assertEqual((link.messages[-1]["role"], link.messages[-1]["text"]), ("user", "a real message"))
        self.assertIsInstance(link.messages[-1]["ts"], (int, float))
        link._loading = True
        link._history = []
        link._updated(Update("user", notice))
        self.assertEqual(link._history, [])
        link._updated(Update("user", "loaded"))
        self.assertEqual(len(link._history), 1)
        self.assertEqual((link._history[0]["role"], link._history[0]["text"]), ("user", "loaded"))
        self.assertIsInstance(link._history[0]["ts"], (int, float))
        blocks = conversation_blocks(
            [{"role": "user", "text": notice}, {"role": "notice", "text": notice},
             {"role": "bot", "text": "The job failed."}], "Bot")
        shown = " ".join(block.get("copy", "") for block in blocks)
        self.assertNotIn("BOOM-ERR", shown)
        self.assertIn("The job failed.", shown)

    def test_a_job_that_ends_is_counted_so_the_face_can_react(self):
        from harness.acp_client import Update
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        for running in (1, 2, 1, 1, 0):
            link._updated(Update("usage", "", extra={"jobs_only": True, "jobs": running}))
        self.assertEqual(link.jobs_finished, 2, "two went away; a job that starts is not one that ended")

    def test_a_space_that_arrives_on_its_own_stays_in_the_thought(self):
        """Should keep a piece that is only a space: the thought read "November26" without it."""
        from harness.acp_client import Update
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        link._sending = True
        for piece in ("Op", " ", "November", " ", "26"):
            link._updated(Update("thought", piece))
        self.assertEqual(link.chat()["activity"], "Op November 26")
        link._updated(Update("tool", "shell: ls"))
        link._updated(Update("thought", " "))
        self.assertEqual(link.chat()["activity"], "Op November 26", "a tool is not a thought, and a space starts none")
        self.assertEqual(link.chat()["tool"], "shell")

    def test_steer_while_a_turn_runs_goes_to_the_agent_without_a_second_prompt(self):
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        asked = []

        class Stub:
            async def ask(self, method, params):
                asked.append((method, params))
                return {}

        link._client = Stub()
        link._sending = True
        ok, error = link.steer("Steer me")
        self.assertTrue(ok, error)
        self.assertTrue(wait_for(lambda: asked), "the steer reaches the agent at once")
        self.assertEqual(asked, [("steer", {"text": "Steer me"})])
        self.assertEqual((link.messages[-1]["role"], link.messages[-1]["text"]), ("user", "Steer me"))
        self.assertIsInstance(link.messages[-1]["ts"], (int, float))
        ok, why = link.send("again")
        self.assertTrue(ok, f"a plain send steers into the running turn instead of being rejected: {why}")
        self.assertEqual(asked[-1], ("steer", {"text": "again"}))
        link._sending = False
        link._client = None

    def test_a_wake_steered_into_a_running_turn_keeps_its_wake_marking(self):
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        asked = []

        class Stub:
            async def ask(self, method, params):
                asked.append((method, params))
                return {}

        link._client = Stub()
        link._sending = True
        self.assertTrue(link.send("wake up", wake=True)[0])
        self.assertEqual(asked, [("steer", {"text": "wake up", "wake": True})])
        self.assertTrue(link.steer("plain")[0])
        self.assertEqual(asked[-1], ("steer", {"text": "plain"}))
        link._sending = False
        link._client = None

    def test_steer_reports_a_failed_delivery_instead_of_losing_the_message(self):
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))

        class Refusing:
            async def ask(self, method, params):
                return {"error": "no conversation to steer"}

        link._client = Refusing()
        link._sending = True
        before = len(link.messages)
        ok, error = link.steer("Steer me")
        self.assertFalse(ok)
        self.assertIn("no conversation to steer", error)
        self.assertEqual(len(link.messages), before, "a refused steer is not shown as sent")
        link._sending = False
        link._client = None

    def test_steer_with_no_turn_running_is_a_plain_send(self):
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        with mock.patch.object(link, "send", return_value=(True, "")) as send:
            self.assertEqual(link.steer("Hello"), (True, ""))
        send.assert_called_once_with("Hello", wake=False)

    def test_a_wake_steer_with_no_turn_running_is_a_wake_send(self):
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        with mock.patch.object(link, "send", return_value=(True, "")) as send:
            self.assertEqual(link.steer("Wake up", wake=True), (True, ""))
        send.assert_called_once_with("Wake up", wake=True)

    def test_send_during_a_followup_turn_steers_instead_of_starting_a_second_turn(self):
        """Should steer a send into a follow-up turn (background job), not reject it or prompt twice."""
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        asked = []

        class Stub:
            async def ask(self, method, params):
                asked.append((method, params))
                return {}

            async def prompt(self, text):  # pragma: no cover - a second turn must never start
                raise AssertionError("a second prompt while a follow-up runs")

        link._client = Stub()
        link._followup = True
        ok, error = link.send("while the job wakes")
        self.assertTrue(ok, error)
        self.assertEqual(asked, [("steer", {"text": "while the job wakes"})])
        self.assertEqual(link.messages[-1]["text"], "while the job wakes")
        link._followup = False
        link._client = None

    def test_send_while_stopped_or_not_yet_started_still_refuses(self):
        """Should refuse a send into a stopped turn, and while the agent has not started yet."""
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        link._sending = True
        link._halted = True
        link._client = object()  # steering is possible, but a stopped turn takes none
        self.assertFalse(link.send("too late")[0], "a stopped turn takes no steering")
        self.assertFalse(link.steer("too late")[0], "a stopped turn takes no steering either")
        link._halted = False
        link._client = None
        ok, why = link.send("not yet")
        self.assertFalse(ok)
        self.assertIn("still answering", why)
        link._sending = False

    def test_a_second_send_waits_and_a_silent_turn_says_nothing_came_back(self):
        """Should refuse a send while the agent has not started yet, and say so when a turn ends with no words."""
        import asyncio

        from harness.acp_client import Turn, Update
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertFalse(link.due())
        self.assertFalse(link.is_polling)
        link.poll()
        link.request_fetch()
        link._note = "old"
        link.resume()
        self.assertEqual(link.note(), "")
        link._sending = True
        link._client = None  # the agent is still starting, so there is nothing to steer into
        ok, why = link.send("again")
        self.assertFalse(ok)
        self.assertIn("still answering", why)
        link._sending = False
        link._loading = True
        link._updated(Update("text", "first"))
        link._updated(Update("text", " second"))
        self.assertEqual(link._history[-1]["text"], "first second")
        link._loading = False
        link._sending = True
        link._updated(Update("tool", "   "))
        link._updated(Update("tool", "read_file: a.txt"))
        link._updated(Update("tool", ""))
        self.assertEqual((link.chat()["tool"], link.chat()["activity"]), ("read_file", ""))
        link._sending = False
        link._updated(Update("usage", extra={"used": 1, "size": 0}))
        self.assertEqual(link.note(), "")
        link._updated(Update("usage", extra={"used": 80, "size": 100}))
        link._updated(Update("usage", extra={"jobs_only": True, "jobs": 1, "followup": True}))
        self.assertEqual(link.note(), "Context 80% full.", "a count with no command is not shown")
        self.assertNotIn("background job", link.note())
        link._updated(Update("usage", extra={"jobs_only": True, "jobs": 1, "job": "Still running: sleep 5",
                                             "followup": True}))
        self.assertEqual(link.note(), "Context 80% full. · Still running: sleep 5")
        self.assertTrue(link._followup)
        woken = []
        link.on_change = lambda: woken.append(1)
        link._updated(Update("text", "job done"))
        self.assertEqual(woken, [1], "a follow-up answer wakes the face")
        self.assertNotIn("job done", [m.get("text", "") for m in link.messages],
                         "answer text waits until the turn ends, not shown mid-turn")
        link._updated(Update("usage", extra={"jobs_only": True, "jobs": 0, "followup": False}))
        self.assertIn("job done", link.messages[-1]["text"])
        link.on_change = None
        link._followup = True  # a new turn is under way again, so the next thought shows as activity
        link._updated(Update("user", "Background job j1 finished."))
        self.assertEqual(link.messages[-1]["role"], "user")
        self.assertIn("j1", link.messages[-1]["text"])
        link._updated(Update("thought", "Reading the result of the job"))
        self.assertIn("Reading", link.chat()["activity"])
        link._updated(Update("usage", extra={"jobs_only": True, "jobs": 0, "followup": False}))
        self.assertEqual(link.note(), "Context 80% full.")
        self.assertFalse(link._followup)
        self.assertEqual(link.chat()["activity"], "", "a turn the agent started itself must not leave Thinking behind")
        link.decide("no-such-request", False)
        link.cancel()

        class Stub:
            async def prompt(self, text):
                return Turn(stop_reason="end_turn")

        async def fake_ensure():
            try:
                return Stub()
            finally:
                with link._lock:
                    link._booting = False

        link._ensure = fake_ensure
        link.send("silent")
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertIn("no answer", link.note())
        with mock.patch.object(acplink.os, "makedirs", side_effect=OSError("ro")):
            link._save_session("abc")
        with mock.patch.object(acplink, "PERMISSION_WAIT_S", 0.05):
            answered = asyncio.run_coroutine_threadsafe(link._ask("Write"), link._loop).result(2)
        self.assertEqual(answered, "timeout")
        self.assertIn("No answer", link.note())

    def test_closing_a_client_that_fails_still_stops_the_loop(self):
        """Should ignore a client that errors while closing, and a loop that is already gone."""
        link = self.link()

        class Bad:
            async def __aexit__(self, *args):
                raise RuntimeError("bye")

        link._client = Bad()
        link.close()
        self.assertTrue(link._closed)

    def test_closing_does_not_wait_for_an_agent_that_is_slow_to_stop(self):
        """Should return at once: close runs on the Qt thread, where a wait freezes every animation."""
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))

        class Slow:
            async def __aexit__(self, *args):
                await asyncio.sleep(1.5)

        link._client = Slow()
        start = time.monotonic()
        link.close()
        self.assertLess(time.monotonic() - start, 0.5)
        self.assertTrue(wait_for(lambda: not link._thread.is_alive(), timeout=4), "the loop stops afterwards")

    def test_closing_again_after_the_loop_has_stopped_still_finishes(self):
        """Should give up when the background loop is already gone."""
        link = self.link()
        self.assertTrue(wait_for(lambda: not link.active()))
        link.close()
        link._closed = False
        link.close()
        self.assertTrue(link._closed)


class ThumbsUp(unittest.TestCase):
    """H8 block 5: a 👍 from the UI triggers no model call."""

    def test_a_thumbs_up_message_does_not_start_the_agent(self):
        """When the user sends only '👍', the agent must not be called: no prompt() invocation."""
        link = AcpLink(FAKE)
        self.addCleanup(shutil.rmtree, link.room(), True)
        self.addCleanup(link.close)

        prompt_called = []

        class Stub:
            async def prompt(self, text):
                prompt_called.append(text)
                from harness.acp_client import Turn
                return Turn(stop_reason="end_turn")

        async def fake_ensure():
            return Stub()

        self.assertTrue(wait_for(lambda: not link.active()))  # the history load at start is not the turn
        link._ensure = fake_ensure
        ok, error = link.send("\U0001f44d")
        self.assertTrue(ok, error)
        # The turn should be over immediately — the agent was never called
        self.assertTrue(wait_for(lambda: not link.active()))
        self.assertEqual(prompt_called, [], "👍 must not trigger a model call")
        # The user message should still be recorded
        messages = link.chat()["messages"]
        self.assertEqual(messages[-1]["text"], "\U0001f44d")
        self.assertIsInstance(messages[-1]["ts"], (int, float))


class AcpFace(unittest.TestCase):
    """An `acp:` id gives a face an ACP link, and nothing else in the face changes."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_the_face_picks_the_acp_link_for_an_acp_id_and_none_otherwise(self):
        from unittest import mock

        from botwidget.qt_ui import face
        with mock.patch.object(face, "latest_chat", return_value={"messages": [], "activity": ""}), \
                mock.patch.object(face, "automation_ready", return_value=False):
            # Other tests share this face's folder; a saved session would show up at start now.
            shutil.rmtree(os.path.expanduser(
                "~/.local/share/botwidget/harness/" + acplink._slug(FAKE)), ignore_errors=True)
            window = face.FaceWindow("acp:" + FAKE, "T", spot=(300, 400))
            self.addCleanup(window.close_face)
            window._poll_timer.stop()
            self.assertIsNotNone(window.acp)
            self.assertIs(window.link, window.acp)
            self.assertIsNone(window.grok)
            self.assertIsNone(window.hermes)
            self.assertEqual(window._latest(), {"messages": [], "activity": "", "failed": "", "turn": False, "approvals": [],
                                              "tool": "", "live": False, "waking": False, "resend": "", "thought": ""})

    def test_a_missing_voice_part_asks_with_a_choice_and_the_choice_asks_the_bot(self):
        from unittest import mock

        from botwidget import speech
        from botwidget.qt_ui import face
        with mock.patch.object(face, "latest_chat", return_value={"messages": [], "activity": ""}), \
                mock.patch.object(face, "automation_ready", return_value=False), \
                mock.patch.object(face.FaceWindow, "_with_local",
                                  return_value=[{"role": "bot", "text": "pong"}]), \
                mock.patch.object(speech, "missing", return_value=["a speech model"]):
            window = face.FaceWindow("acp:" + FAKE, "T", spot=(300, 400))
            self.addCleanup(window.close_face)
            window._poll_timer.stop()
            window.offer_voice_setup()
            self.assertIn("a speech model", window.bubble.full_text)
            self.assertIn("Not now", window.bubble.full_text)
            self.assertNotIn("pong", window.bubble.full_text)
            window.bubble._entry.set_commands_open(True)
            self.assertFalse(window.bubble._entry.mic_button.shown)
            with mock.patch.object(window, "on_user_message") as send:
                window._menu_command("voice/small")
            self.assertIn("ggml-small.bin", send.call_args.args[0])
            self.assertEqual(window._voice_setup_blocks(), [])
            with mock.patch.object(window, "on_user_message") as send:
                window.menu_command.emit("voice/small")
            self.assertIn("ggml-small.bin", send.call_args.args[0])


class LoopClosed(unittest.TestCase):
    def test_an_agent_loop_is_closed_when_its_link_is(self):
        link = AcpLink("python -m harness.agent")
        loop = link._loop
        link.close(wait=5)
        deadline = time.monotonic() + 5
        while not loop.is_closed() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(loop.is_closed(), "an open loop keeps its sockets for as long as the process lives")


class KeyFileNote(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    def test_a_key_file_other_users_can_read_is_said_in_the_note(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "key")
        with open(path, "w") as fh:
            fh.write("sk-secret-123456")
        os.chmod(path, 0o644)
        link = AcpLink("python -m harness.agent", key_file=path)
        self.addCleanup(link.close)
        self.addCleanup(shutil.rmtree, link.room(), True)
        self.assertEqual(link._environment()["HARNESS_MODEL_API_KEY"], "sk-secret-123456")
        self.assertIn("chmod 600", link.note())
        self.assertNotIn("sk-secret-123456", link.note())


class BubbleLine(unittest.TestCase):
    def test_a_long_thought_line_is_cut_between_words_not_in_one(self):
        from botwidget.acplink import ACTIVITY_CHARS, _bubble_line
        self.assertEqual(_bubble_line("Reading the file first.\nThen I compare"), "Then I compare")
        self.assertEqual(_bubble_line("word"), "word")
        self.assertEqual(_bubble_line(""), "")
        cut = _bubble_line(" ".join(["wordy"] * 40))
        self.assertLessEqual(len(cut), ACTIVITY_CHARS + 1)
        self.assertEqual(cut.split(" ")[-1], "wordy…", "no half word before the dots")
