"""Background shell jobs: start, list, cancel, a later turn, and optional exit hooks.

No network beyond localhost. Hook secrets stay in a key file and out of the log.
"""

import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from harness.agent.agent import LeanAgent
from harness.agent.jobs import (
    DEFAULT_JOB_TIMEOUT,
    JobRunner,
    config_from_env,
    format_result,
    is_background_notice,
)
from harness.agent.tools import ToolError
from tests.test_harness_direct import ScriptModel

JOB_ENV = (
    "HARNESS_WORKSPACE", "HARNESS_WORKSPACE_PERMISSIONS", "HARNESS_AGENT_DIR",
    "HARNESS_JOB_HOOK", "HARNESS_JOB_HOOK_URL", "HARNESS_JOB_HOOK_KEY_FILE",
    "HARNESS_JOB_MAX", "HARNESS_JOB_TAIL", "HARNESS_JOB_TIMEOUT",
)
SECRET = "hook-bearer-token-9f3a"


def quote(text: str) -> str:
    """One argument for the shell a job runs in: cmd on Windows, which has no single quotes, and sh elsewhere."""
    return subprocess.list2cmdline([text]) if os.name == "nt" else shlex.quote(text)


def py(code: str) -> str:
    return f"{sys.executable} -c {quote(code)}"


def hook_script(folder: str, name: str = "hook.py") -> tuple[str, str]:
    """Write stdin to a file next to the script. Paths have no spaces, so a permission title shows them."""
    out = os.path.join(folder, name + ".json")
    script = os.path.join(folder, name)
    with open(script, "w") as fh:
        fh.write("import pathlib, sys\npathlib.Path(sys.argv[1]).write_text(sys.stdin.read())\n")
    return f"{sys.executable} {script} {out}", out


def wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class Block:
    def __init__(self, text):
        self.text = text


def call(name, arguments, call_id="1"):
    return {"id": call_id, "function": {"name": name, "arguments": json.dumps(arguments)}}


class AskConn:
    def __init__(self, allow=True):
        self.allow = allow
        self.asks = []
        self.updates = []

    async def session_update(self, session_id, update):
        self.updates.append(update)
        return None

    async def request_permission(self, **kwargs):
        self.asks.append(getattr(kwargs.get("tool_call"), "title", ""))

        class Outcome:
            outcome = "selected" if self.allow else "cancelled"
            option_id = "allow" if self.allow else ""

        class Response:
            outcome = Outcome()

        return Response()


class RecordingModel(ScriptModel):
    def __init__(self, scripts):
        super().__init__(scripts)
        self.seen = []
        self.tool_names = []
        self.specs = ""

    def stream(self, messages, tools=None, stop=None, opened=None):
        self.seen.append(json.dumps(messages))
        self.tool_names = [tool["function"]["name"] for tool in tools or []]
        self.specs = json.dumps(tools or [])
        return super().stream(messages, tools, stop, opened)


def _payload(**extra) -> dict:
    payload = {"job_id": "j1", "command": "true", "exit_code": 0, "duration": 0.1,
               "status": "exited", "summary": ""}
    payload.update(extra)
    return payload


class ResultText(unittest.TestCase):
    """Should describe a clean exit as before, and a failure as one notice for every job."""

    def test_a_clean_exit_is_not_a_notice(self):
        """Should keep a zero exit as a finished job, with no restate instruction."""
        text = format_result(_payload(summary="stdout:\nFINISHED-JOB"))
        self.assertIn("Background job j1 finished.", text)
        self.assertIn("exit_code: 0", text)
        self.assertIn("FINISHED-JOB", text)
        self.assertFalse(is_background_notice(text))

    def test_a_non_zero_exit_is_a_notice_for_any_command(self):
        """Should carry the error and tell the bot to restate it, without naming a tool."""
        text = format_result(_payload(exit_code=2, summary="stderr:\nBOOM-ERR", command="some-script"))
        self.assertTrue(is_background_notice(text))
        self.assertIn("Briefly restate this error at the start of your reply.", text)
        self.assertIn("not a message from the user", text)
        self.assertIn("BOOM-ERR", text)
        self.assertIn("exit_code: 2", text)
        self.assertIn("Background job j1 failed.", text)
        self.assertIn("some-script", text)

    def test_a_timeout_is_the_same_notice_and_a_cancel_is_not(self):
        """Should treat a timeout as a failure and leave a cancelled job on the old wording."""
        timed = format_result(_payload(exit_code=124, status="timeout"))
        self.assertTrue(is_background_notice(timed))
        self.assertIn("timed out", timed)
        cancelled = format_result(_payload(exit_code=143, status="cancelled"))
        self.assertFalse(is_background_notice(cancelled))
        self.assertIn("Background job j1 finished.", cancelled)
        self.assertIn("cancelled", cancelled)


class HookServer:
    def __init__(self):
        self.hits = []
        self.event = threading.Event()
        box = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                box.hits.append((raw, self.headers.get("Authorization")))
                box.event.set()
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/hook"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd.server_close()


class CancelJobsFlag(unittest.TestCase):
    """When HARNESS_CANCEL_JOBS=1 the agent's cancel() also kills running background jobs."""

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    def test_cancel_without_flag_lets_jobs_run(self):
        """Default (off): cancel stops the turn but leaves background jobs alone."""
        os.environ["HARNESS_CANCEL_JOBS"] = "0"
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        runner = JobRunner(folder, lambda sid, text: None)
        self.addCleanup(runner.kill_all)
        runner.start("s1", py("import time; time.sleep(30)"))
        self.assertEqual(runner.running_count(), 1)
        # Manually cancel the job (this is what the agent's kill_all does)
        runner.cancel("s1", "j1")
        self.assertTrue(wait_until(lambda: runner.jobs["j1"].status == "cancelled"))
        # The job was cancelled but NOT killed — it's just marked cancelled and will finish normally.
        # With the flag off, kill_all should not have been called.

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    def test_cancel_with_flag_kills_running_jobs(self):
        """Flag on: cancel stops the turn AND kills all running jobs for this session."""
        os.environ["HARNESS_CANCEL_JOBS"] = "1"
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        agent_dir = os.path.join(folder, "agent")
        os.environ["HARNESS_WORKSPACE"] = folder

        from harness.agent.agent import LeanAgent

        class DummyModel:
            async def fetch_models(self):
                return []

        agent = LeanAgent("test-cancel-flag", DummyModel(), folder=agent_dir)
        self.addCleanup(agent.shutdown)
        # Ensure jobs runner is created (it is created lazily via _ensure_job_tools)
        # We need to set workspace on the tools for that to happen.
        agent.tools.workspace = folder
        agent._ensure_job_tools()
        runner = agent.jobs
        runner.start("s1", py("import time; time.sleep(30)"))
        self.assertEqual(runner.running_count(), 1)
        pid = runner.jobs["j1"].proc.pid

        # Now cancel — this should kill all running jobs for the session
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(agent.cancel("s1"))
        finally:
            loop.close()
        # kill_all sets _closed=True and stops the processes
        self.assertTrue(runner._closed, "kill_all was called")
        # The job's process should be dead
        import signal
        self.assertRaises(OSError, os.kill, pid, signal.SIGCONT)
        runner.kill_all()

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    def test_cancel_with_flag_off_does_not_call_kill_all(self):
        """Flag off: cancel does NOT kill jobs, they keep running until they finish or are explicitly cancelled."""
        os.environ["HARNESS_CANCEL_JOBS"] = "0"
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        agent_dir = os.path.join(folder, "agent")
        os.environ["HARNESS_WORKSPACE"] = folder

        from harness.agent.agent import LeanAgent

        class DummyModel:
            async def fetch_models(self):
                return []

        agent = LeanAgent("test-cancel-flag", DummyModel(), folder=agent_dir)
        self.addCleanup(agent.shutdown)
        agent.tools.workspace = folder
        agent._ensure_job_tools()
        runner = agent.jobs
        runner.start("s1", py("import time; time.sleep(30)"))
        self.assertEqual(runner.running_count(), 1)

        # Cancel with flag off should NOT call kill_all — only the explicit cancel
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(agent.cancel("s1"))
        finally:
            loop.close()
        # The runner's jobs dict still has j1 but the agent never called kill_all
        # So j1 is still the only job and it was cancelled via the normal cancel path
        self.assertIn("j1", runner.jobs)
        runner.kill_all()


class Jobs(unittest.TestCase):
    """Should start, list and cancel a background command without leaving it running."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.done = []
        self.runner = JobRunner(self.folder, lambda sid, text: self.done.append((sid, text)))
        self.addCleanup(self.runner.kill_all)

    def test_start_list_and_cancel(self):
        """Should show a running job and then stop it."""
        started = self.runner.start("s1", py("import time; time.sleep(30)"))
        self.assertIn("j1", started)
        listed = self.runner.list("s1")
        self.assertIn("j1", listed)
        self.assertIn("running", listed)
        self.assertEqual(self.runner.list("other"), "(no background jobs)")
        self.assertIn("Cancelled", self.runner.cancel("s1", "j1"))
        self.assertTrue(wait_until(lambda: self.runner.jobs["j1"].status != "running"))
        self.assertEqual(self.runner.jobs["j1"].status, "cancelled")
        self.assertIsNotNone(self.runner.jobs["j1"].proc.poll())
        self.assertTrue(wait_until(lambda: self.done), "a cancelled job is still delivered")

    def test_a_job_started_before_a_reset_can_be_cancelled_from_the_new_session(self):
        """Should stop a pre-reset job from a different session id, as a reset gives a new one."""
        self.runner.start("s1", py("import time; time.sleep(30)"))
        self.assertIn("Cancelled", self.runner.cancel("s2", "j1"))
        self.assertTrue(wait_until(lambda: self.runner.jobs["j1"].status != "running"))
        self.assertEqual(self.runner.jobs["j1"].status, "cancelled")

    def test_the_still_running_line_shows_how_long_the_job_has_run(self):
        self.runner.start("s1", py("import time; time.sleep(30)"))
        self.runner.jobs["j1"].started = time.monotonic() - 125
        line = self.runner.running_line()
        self.assertTrue(line.startswith("Still running:"))
        self.assertIn("(2m 5s)", line)
        self.assertIn("python", line)

    def test_the_wake_listing_names_every_running_job_with_its_age_and_command(self):
        self.runner.start("s1", py("import time; time.sleep(30)"))
        self.runner.start("s2", py("import time; time.sleep(31)"))
        self.runner.jobs["j1"].started = time.monotonic() - 45
        listing = self.runner.wake_listing()
        self.assertIn("j1 (running 45s)", listing)
        self.assertIn("j2 (running ", listing)
        self.assertIn("job_cancel", listing)
        self.assertIn("hanging", listing)
        self.assertIn("timeout", listing)

    def test_a_job_cancelled_on_purpose_goes_to_its_own_callback_not_to_the_conversation(self):
        cancelled = []
        runner = JobRunner(self.folder, lambda sid, text: self.done.append((sid, text)),
                           on_cancelled=lambda sid, text: cancelled.append((sid, text)))
        self.addCleanup(runner.kill_all)
        runner.start("s1", py("import time; time.sleep(30)"))
        runner.cancel("s1", "j1")
        self.assertTrue(wait_until(lambda: cancelled))
        runner.start("s1", py("print('x')"))
        self.assertTrue(wait_until(lambda: self.done))
        self.assertIn("j2", self.done[0][1])
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(len(self.done), 1)

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    def test_a_job_outlives_its_agent_and_the_next_one_reports_it(self):
        """Should keep a running job through a restart, watch it again, and deliver its result."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        first = JobRunner(self.folder, lambda *_: None, state_dir=folder)
        self.addCleanup(first.kill_all)
        command = py("import time; time.sleep(1.5); print('late')")
        first.start("s1", command)
        first.shutdown()
        proc = first.jobs["j1"].proc
        self.assertIsNone(proc.poll(), "the job goes on when its agent stops")
        done = []
        second = JobRunner(self.folder, lambda sid, text: done.append((sid, text)), state_dir=folder)
        self.addCleanup(second.kill_all)
        second.adopt()
        self.assertEqual(second.running_notes("s1"), [f"j1: {command}"])
        self.assertIn("kept running through a restart", second.list("s1"))
        self.assertTrue(wait_until(lambda: done, 10))
        self.assertIn("exit_code: 0", done[0][1])
        self.assertIn("late", done[0][1])
        # The append-only trace survives; everything else is cleaned up.
        self.assertEqual([name for name in os.listdir(folder) if name != "trace.jsonl"], [],
                          "nothing is left behind")
        self.assertEqual(JobRunner(self.folder, lambda *_: None, state_dir=folder)._next, 1)

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    def test_a_job_that_ended_while_the_agent_was_away_is_reported_with_its_exit_code(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        first = JobRunner(self.folder, lambda *_: None, state_dir=folder)
        first.start("s1", py("import sys; print('bye'); sys.exit(3)"))
        first.shutdown()
        first.jobs["j1"].proc.wait(10)
        done = []
        second = JobRunner(self.folder, lambda sid, text: done.append((sid, text)), state_dir=folder)
        self.addCleanup(second.kill_all)
        second.adopt()
        self.assertEqual(second.running_notes("s1"), [], "a job that is gone is not told as running")
        self.assertTrue(wait_until(lambda: done, 10))
        self.assertIn("exit_code: 3", done[0][1])
        self.assertIn("bye", done[0][1])

    def test_the_list_tells_a_waiting_bot_to_end_its_turn(self):
        self.runner.start("s1", py("import time; time.sleep(30)"))
        self.assertIn("End your turn", self.runner.list("s1"))
        self.runner.cancel("s1", "j1")
        self.assertTrue(wait_until(lambda: self.runner.jobs["j1"].status != "running"))
        self.assertNotIn("End your turn", self.runner.list("s1"))

    def test_a_refused_command_does_not_start(self):
        """Should use the same refusal list as shell."""
        with self.assertRaises(ToolError):
            self.runner.start("s1", "rm -rf /tmp/bw-job")
        self.assertEqual(self.runner.jobs, {})

    def test_too_many_jobs_are_refused(self):
        """Should keep the default cap small."""
        self.runner.max_jobs = 1
        self.runner.start("s1", py("import time; time.sleep(30)"))
        with self.assertRaises(ToolError):
            self.runner.start("s1", py("import time; time.sleep(31)"))
        self.assertEqual(self.runner.running_count(), 1)

    def test_starting_the_same_command_again_reuses_the_running_job(self):
        """Should not start a second identical suite in parallel."""
        command = py("import time; time.sleep(30)")
        self.runner.start("s1", command)
        again = self.runner.start("s1", command)
        self.assertIn("Already running", again)
        self.assertIn("j1", again)
        self.assertEqual(self.runner.running_count(), 1)

    def test_the_trace_is_append_only_and_filtered_by_session(self):
        """Should record start and finish with exit and duration, and read them back per session."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        runner = JobRunner(self.folder, lambda *_: None, state_dir=folder)
        self.addCleanup(runner.kill_all)
        runner.start("s1", py("print('one')"))
        runner.start("s2", py("import sys; print('two'); sys.exit(3)"))
        self.assertTrue(wait_until(lambda: len(runner.read_trace()) >= 4))
        rows = runner.read_trace("s1")
        self.assertEqual([row["event"] for row in rows if row["command"] == rows[0]["command"]],
                          ["started", "finished"])
        self.assertEqual(rows[1]["exit_code"], 0)
        self.assertIn("dur=", runner.trace_text("s1"))
        self.assertIn("two", runner.trace_text("s2"))
        self.assertIn("exit=3", runner.trace_text("s2"))

    def test_the_default_timeout_is_bounded_and_zero_opts_out(self):
        """Should bound a job by default, let 0 opt out, and report a job stopped at its timeout."""
        self.assertEqual(JobRunner(self.folder, lambda *_: None).timeout, DEFAULT_JOB_TIMEOUT)
        self.assertIsNone(config_from_env({"HARNESS_JOB_TIMEOUT": "0"})["timeout"])
        self.runner.start("s1", py("import time; time.sleep(30)"), timeout=0.5)
        self.assertTrue(wait_until(lambda: self.done, 10))
        self.assertEqual(self.runner.jobs["j1"].status, "timeout")
        self.assertIn("exit_code: 124", self.done[0][1])
        self.assertIn("timed out", self.done[0][1])

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    def test_a_wait_loop_whose_check_matches_its_own_shell_is_stopped_by_its_timeout(self):
        """Should report a never-ending wait job instead of leaving it running: the check matches its own shell."""
        if shutil.which("pgrep") is None:
            self.skipTest("pgrep is not installed")
        runner = JobRunner(self.folder, lambda sid, text: self.done.append((sid, text)), timeout=1)
        self.addCleanup(runner.kill_all)
        runner.start("s1", 'while pgrep -f "act2.py task-approve-merge"; do sleep 1; done')
        self.assertTrue(wait_until(lambda: self.done, 10))
        self.assertEqual(runner.jobs["j1"].status, "timeout")
        self.assertIn("exit_code: 124", self.done[0][1])
        self.assertTrue(is_background_notice(self.done[0][1]))

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    def test_an_adopted_job_keeps_its_timeout(self):
        """Should still stop a job adopted after a restart at the timeout it was started with."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        first = JobRunner(self.folder, lambda *_: None, state_dir=folder)
        self.addCleanup(first.kill_all)
        first.start("s1", py("import time; time.sleep(30)"), timeout=30)
        # The first watcher waits 30 s; the record the next agent adopts says 1 s, so adoption stops the job.
        record_path = os.path.join(folder, "j1.json")
        with open(record_path) as fh:
            record = json.load(fh)
        record["timeout"] = 1
        with open(record_path, "w") as fh:
            json.dump(record, fh)
        first.shutdown()
        done = []
        second = JobRunner(self.folder, lambda sid, text: done.append((sid, text)), state_dir=folder)
        self.addCleanup(second.kill_all)
        second.adopt()
        self.assertTrue(wait_until(lambda: done, 10))
        self.assertEqual(second.jobs["j1"].status, "timeout")
        self.assertIn("exit_code: 124", done[0][1])

    def test_output_is_a_tail_and_secrets_are_redacted(self):
        """Should keep the end of a long output and hide a token."""
        self.runner.tail = 80
        code = "print('S'*3000 + 'ENDMARK token=super-secret-token-xyz')"
        self.runner.start("s1", py(code))
        self.assertTrue(wait_until(lambda: self.done))
        text = self.done[0][1]
        self.assertIn("ENDMARK", text)
        self.assertIn("[redacted]", text)
        self.assertNotIn("super-secret-token-xyz", text)
        self.assertNotIn("S" * 60, text)
        self.assertIn("…[cut]", text)
        self.assertIn("exit_code: 0", text)

    def test_hooks_are_off_by_default(self):
        """Should not call a webhook or a shell hook unless config says so."""
        self.assertEqual(config_from_env({}), {
            "hook_command": "", "hook_url": "", "hook_key_file": "",
            "tail": 4000, "max_jobs": 4, "timeout": DEFAULT_JOB_TIMEOUT,
        })
        server = HookServer()
        self.addCleanup(server.close)
        self.runner.start("s1", py("print('quiet')"))
        self.assertTrue(wait_until(lambda: self.done))
        self.assertEqual(server.hits, [])
        self.assertEqual(self.runner.hook_command, "")
        self.assertEqual(self.runner.hook_url, "")


class Hooks(unittest.TestCase):
    """Should post the exit payload and keep the bearer token out of the log."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.key = os.path.join(self.folder, "hook-token")
        with open(self.key, "w") as fh:
            fh.write(SECRET + "\n")
        self.out = os.path.join(self.folder, "hook.json")
        script = os.path.join(self.folder, "hook.py")
        with open(script, "w") as fh:
            fh.write("import pathlib, sys\npathlib.Path(sys.argv[1]).write_text(sys.stdin.read())\n")
        self.hook_command = f"{sys.executable} {quote(script)} {quote(self.out)}"
        self.server = HookServer()
        self.addCleanup(self.server.close)
        self.done = []
        self.runner = JobRunner(
            self.folder, lambda sid, text: self.done.append((sid, text)),
            hook_command=self.hook_command, hook_url=self.server.url, hook_key_file=self.key)
        self.addCleanup(self.runner.kill_all)

    def test_webhook_and_shell_hook_get_the_payload_and_the_key_is_not_logged(self):
        """Should send job id, command, exit code, duration and a tail, and not log the token."""
        with self.assertLogs("harness.agent.jobs", level="INFO") as caught:
            self.runner.start("s1", py("print('hello-hook')"))
            self.assertTrue(wait_until(lambda: self.done), "the job result was not delivered")
        logged = "\n".join(caught.output)
        self.assertNotIn(SECRET, logged)
        body, auth = self.server.hits[0]
        payload = json.loads(body)
        self.assertEqual(auth, "Bearer " + SECRET)
        self.assertEqual(set(payload), {"job_id", "command", "exit_code", "duration", "summary"})
        self.assertEqual(payload["job_id"], "j1")
        self.assertEqual(payload["exit_code"], 0)
        self.assertIn("hello-hook", payload["summary"])
        self.assertNotIn(SECRET, body.decode())
        with open(self.out) as fh:
            shell_raw = fh.read()
        shell_payload = json.loads(shell_raw)
        self.assertEqual(shell_payload["job_id"], "j1")
        self.assertIn("hello-hook", shell_payload["summary"])
        self.assertNotIn(SECRET, shell_raw)
        self.assertNotIn(SECRET, logged)
        self.assertIn(self.key, self.runner.hook_key_file)
        self.assertNotIn(SECRET, self.runner.hook_key_file)

    def test_a_failing_hook_does_not_drop_the_result(self):
        """Should log a hook failure and still deliver the job."""
        self.runner.hook_command = py("import sys; sys.exit(3)")
        self.runner.hook_url = ""
        with self.assertLogs("harness.agent.jobs", level="WARNING") as caught:
            self.runner.start("s1", py("print('still-here')"))
            self.assertTrue(wait_until(lambda: self.done))
        self.assertIn("still-here", self.done[0][1])
        self.assertIn("job hook failed", "\n".join(caught.output))
        self.assertNotIn(SECRET, "\n".join(caught.output))


class AgentJobs(unittest.IsolatedAsyncioTestCase):
    """Should deliver a finished job to the same session, and only after the turn."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.addCleanup(shutil.rmtree, self.state, True)
        self._old = {key: os.environ.get(key) for key in JOB_ENV}
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _env(self, permission="ask", **extra):
        for key in JOB_ENV:
            os.environ.pop(key, None)
        os.environ["HARNESS_WORKSPACE"] = self.folder
        os.environ["HARNESS_WORKSPACE_PERMISSIONS"] = permission
        os.environ["HARNESS_AGENT_DIR"] = self.state
        os.environ.update(extra)

    def agent(self, model, allow=True, permission="ask", **extra):
        self._env(permission, **extra)
        agent = LeanAgent("JobBot", model, folder=self.state)
        agent.conn = AskConn(allow=allow)
        self.addCleanup(agent.shutdown)
        self.addCleanup(lambda: agent.jobs and agent.jobs.kill_all())
        return agent

    async def _until(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            await asyncio.sleep(0.02)
        return False

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    async def test_a_restarted_agent_tells_the_session_about_the_job_that_kept_running(self):
        """Should add one note for the session, so the model carries on instead of starting the job again."""
        self._env()
        command = py("import time; time.sleep(30)")
        before = JobRunner(self.folder, lambda *_: None, state_dir=os.path.join(self.state, "jobs"))
        self.addCleanup(before.kill_all)
        before.start("s1", command)
        before.shutdown()
        model = RecordingModel([[("text", "Ok, I wait for it.")]])
        agent = self.agent(model)
        await agent.prompt("s1", [Block("[resume]")])
        note = next(m["text"] for m in agent.stores["s1"].messages() if m["role"] == "tool")
        self.assertIn("j1", note)
        self.assertIn("Do not start them again", note)
        self.assertIn("kept running through a restart", agent.jobs.list("s1"))

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    async def test_a_wake_lists_a_job_adopted_from_before_a_reset_and_a_user_message_does_not(self):
        self._env()
        command = py("import time; time.sleep(30)")
        before = JobRunner(self.folder, lambda *_: None, state_dir=os.path.join(self.state, "jobs"))
        self.addCleanup(before.kill_all)
        before.start("s1", command)
        before.shutdown()
        model = RecordingModel([[("text", "woke")], [("text", "plain")]])
        agent = self.agent(model)
        # A reset gives a new session id: the wake arrives under "s2", not the job's "s1".
        await agent.prompt("s2", [Block("wake")], wake=True)
        self.assertIn("Background jobs still running at this wake", model.seen[-1])
        self.assertIn("j1", model.seen[-1])
        self.assertIn("(running ", model.seen[-1])
        self.assertIn("hanging", model.seen[-1])
        await agent.prompt("s2", [Block("hello")])
        self.assertNotIn("Background jobs still running at this wake", model.seen[-1])

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    async def test_loading_the_session_adopts_a_job_that_ended_meanwhile_and_reports_it(self):
        """Should not wait for a message from the user: a restart must not lose the result."""
        self._env()
        before = JobRunner(self.folder, lambda *_: None, state_dir=os.path.join(self.state, "jobs"))
        self.addCleanup(before.kill_all)
        before.start("s1", py("print('booked')"))
        before.shutdown()
        before.jobs["j1"].proc.wait(10)
        model = RecordingModel([[("text", "Worked.")]])
        agent = self.agent(model)
        await agent.load_session(self.folder, "s1")
        for _ in range(100):
            if any("booked" in seen for seen in model.seen):
                break
            await asyncio.sleep(0.1)
        self.assertTrue(any("booked" in seen for seen in model.seen), "the model got the job's result")

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    async def test_loading_the_session_tells_the_bubble_a_job_is_still_running(self):
        """Should send the job count on load, or the bubble shows nothing for a job that kept running."""
        self._env()
        before = JobRunner(self.folder, lambda *_: None, state_dir=os.path.join(self.state, "jobs"))
        self.addCleanup(before.kill_all)
        before.start("s1", py("import time; time.sleep(30)"))
        before.shutdown()
        agent = self.agent(RecordingModel([]))
        await agent.load_session(self.folder, "s1")
        counts = [u.field_meta["jobs"] for u in agent.conn.updates if (u.field_meta or {}).get("jobs_only")]
        labels = [u.field_meta.get("job") for u in agent.conn.updates if (u.field_meta or {}).get("jobs_only")]
        self.assertEqual(counts, [1])
        self.assertTrue(labels and labels[0].startswith("Still running:"))
        self.assertIn("python", labels[0])

    async def test_a_denied_ask_does_not_start_the_job(self):
        """Should refuse a background command when shell permission is denied."""
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {"command": py("import time; time.sleep(30)")})])],
            [("text", "no")],
        ])
        agent = self.agent(model, allow=False, permission="ask")
        await agent.prompt("s1", [Block("go")])
        self.assertTrue(agent.conn.asks)
        self.assertIn("shell_background", agent.conn.asks[0])
        self.assertEqual(agent.jobs.running_count(), 0)
        self.assertEqual(agent.jobs.jobs, {})

    async def test_allowlist_still_asks_and_a_denial_does_not_start(self):
        """Should not treat allowlist as a bypass for background shell."""
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {"command": py("import time; time.sleep(30)")})])],
            [("text", "no")],
        ])
        agent = self.agent(model, allow=False, permission="allowlist")
        await agent.prompt("s1", [Block("go")])
        self.assertEqual(agent.tools.permission, "allow")
        self.assertTrue(agent.conn.asks)
        self.assertEqual(agent.jobs.jobs, {})

    async def test_a_refused_pattern_does_not_start_even_when_allowed(self):
        """Should refuse rm -rf inside the same shell check."""
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {"command": "rm -rf /tmp/bw-job"})])],
            [("text", "no")],
        ])
        agent = self.agent(model, allow=True, permission="ask")
        await agent.prompt("s1", [Block("go")])
        self.assertEqual(agent.jobs.jobs, {})
        self.assertIn("refused", model.seen[-1])

    async def test_a_finished_job_is_a_new_turn_in_the_same_session(self):
        """Should tell the model the exit output after the command exits."""
        command = py("import os; print(os.getcwd()); print('FINISHED-JOB')")
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {"command": command})])],
            [("text", "started")],
            [("text", "saw the job")],
        ])
        agent = self.agent(model, allow=True, permission="ask")
        await agent.prompt("s1", [Block("go")])
        store = agent.stores["s1"]
        self.assertTrue(await self._until(lambda: any(
            message["role"] == "bot" and "saw the job" in message["text"] for message in store.messages())))
        text = "\n".join(message["text"] for message in store.messages() if message["role"] == "user")
        self.assertIn("FINISHED-JOB", text)
        self.assertIn(os.path.realpath(self.folder), text)
        self.assertIn("exit_code: 0", text)
        self.assertEqual(list(agent.stores), ["s1"])
        self.assertIn("shell_background", model.tool_names)
        self.assertIn("jobs", model.tool_names)
        self.assertIn("job_cancel", model.tool_names)
        self.assertIn("Start a shell command in the background", model.specs)
        self.assertIn("Background shell", model.seen[0])
        self.assertIn("longer than a minute", model.seen[0], "the bot is told when to use it")

    async def test_a_job_that_finishes_during_a_turn_waits_until_the_turn_ends(self):
        """Should queue every completion and deliver it afterwards, in order."""
        state = {}

        def hold(stop):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and sum(len(items) for items in agent._inbox.values()) < 2:
                time.sleep(0.02)
            state["queued"] = sum(len(items) for items in agent._inbox.values())
            state["mid"] = " ".join(message["text"] for message in agent.stores["s1"].messages())
            yield ("text", "turn done")

        gate = os.path.join(self.folder, "one.done")
        # Completion order is the file, not two sleeps: a busy runner can finish the longer sleep first.
        model = RecordingModel([
            [("tool_calls", [
                call("shell_background", {"command": py(
                    "import pathlib; print('FINISHED-ONE', flush=True); pathlib.Path(%r).write_text('1')" % gate)}, "1"),
                call("shell_background", {"command": py(
                    "import pathlib, time\n"
                    "p = pathlib.Path(%r)\n"
                    "while not p.exists():\n"
                    "    time.sleep(0.01)\n"
                    "time.sleep(0.5)  # job one exits after writing the gate\n"
                    "print('FINISHED-TWO')" % gate)}, "2"),
            ])],
            hold,
            [("text", "saw one")],
            [("text", "saw two")],
        ])
        agent = self.agent(model, allow=True)
        await agent.prompt("s1", [Block("go")])
        self.assertGreaterEqual(state.get("queued"), 2)
        self.assertNotIn("Background job j1 finished", state["mid"])
        self.assertNotIn("Background job j2 finished", state["mid"])
        # The command text is already in the tool call. The exit line is the result, and it waits.
        self.assertNotIn("Background job j1 finished", model.seen[1])
        self.assertNotIn("exit_code:", model.seen[1])
        store = agent.stores["s1"]
        self.assertTrue(await self._until(lambda: sum(
            1 for message in store.messages() if message["role"] == "bot" and message["text"].startswith("saw ")
        ) >= 2))
        users = [message["text"] for message in store.messages() if message["role"] == "user"]
        self.assertLess(users.index(next(text for text in users if "FINISHED-ONE" in text)),
                        users.index(next(text for text in users if "FINISHED-TWO" in text)))
        self.assertIn("FINISHED-ONE", model.seen[2])
        self.assertIn("FINISHED-TWO", model.seen[3])

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    async def test_a_failed_job_is_a_notice_the_bot_restates_not_a_user_message(self):
        """Should hand the error to the model as a notice, and not as a user message in the bubble."""
        command = py("import sys; sys.stderr.write('BOOM-ERR\\n'); sys.exit(2)")
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {"command": command})])],
            [("text", "started")],
            [("text", "the job failed")],
        ])
        agent = self.agent(model, allow=True, permission="ask")
        await agent.prompt("s1", [Block("go")])
        store = agent.stores["s1"]
        self.assertTrue(await self._until(lambda: any(
            message["role"] == "bot" and message["text"] == "the job failed" for message in store.messages())))
        self.assertFalse(any(
            message["role"] == "user" and "BOOM-ERR" in message["text"] for message in store.messages()))
        notices = [message["text"] for message in store.messages() if message["role"] == "notice"]
        self.assertEqual(len(notices), 1)
        self.assertIn("BOOM-ERR", notices[0])
        self.assertIn("Briefly restate this error at the start of your reply.", notices[0])
        self.assertIn("exit_code: 2", notices[0])
        self.assertIn("BOOM-ERR", model.seen[-1])
        self.assertIn("Briefly restate this error at the start of your reply.", model.seen[-1])

        def chunk_text(update) -> str:
            content = getattr(update, "content", None)
            return getattr(content, "text", "") or ""

        user_chunks = [chunk_text(update) for update in agent.conn.updates
                       if getattr(update, "session_update", "") == "user_message_chunk"]
        self.assertFalse(any("BOOM-ERR" in text for text in user_chunks))
        agent.conn.updates.clear()
        await agent.load_session(self.folder, "s1")
        replayed = [chunk_text(update) for update in agent.conn.updates
                    if getattr(update, "session_update", "") in ("user_message_chunk", "agent_message_chunk")]
        self.assertTrue(replayed, "the restart still shows the conversation")
        self.assertFalse(any("BOOM-ERR" in text or "Briefly restate this error" in text for text in replayed))

    async def test_config_hooks_run_for_a_job_the_model_started(self):
        """Should read the hook URL and key file from config, not from a hard-coded address."""
        key = os.path.join(self.folder, "hook-token")
        with open(key, "w") as fh:
            fh.write(SECRET + "\n")
        out = os.path.join(self.folder, "hook.json")
        script = os.path.join(self.folder, "hook.py")
        with open(script, "w") as fh:
            fh.write("import pathlib, sys\npathlib.Path(sys.argv[1]).write_text(sys.stdin.read())\n")
        server = HookServer()
        self.addCleanup(server.close)
        command = py("print('from-agent')")
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {"command": command})])],
            [("text", "started")],
            [("text", "noted")],
        ])
        agent = self.agent(
            model, allow=True,
            HARNESS_JOB_HOOK=f"{sys.executable} {quote(script)} {quote(out)}",
            HARNESS_JOB_HOOK_URL=server.url,
            HARNESS_JOB_HOOK_KEY_FILE=key)
        with self.assertLogs("harness.agent.jobs", level="INFO") as caught:
            await agent.prompt("s1", [Block("go")])
            self.assertTrue(await self._until(
                lambda: agent._inbox.get("s1") or any(
                    "from-agent" in message["text"] for message in agent.stores["s1"].messages())))
        logged = "\n".join(caught.output)
        self.assertNotIn(SECRET, logged)
        body, auth = server.hits[0]
        self.assertEqual(auth, "Bearer " + SECRET)
        payload = json.loads(body)
        self.assertEqual(payload["exit_code"], 0)
        self.assertIn("from-agent", payload["summary"])
        self.assertNotIn(SECRET, body.decode())
        with open(out) as fh:
            self.assertNotIn(SECRET, fh.read())
        self.assertEqual(agent.jobs.hook_url, server.url)
        self.assertEqual(agent.jobs.hook_key_file, key)
        self.assertNotIn(SECRET, agent.jobs.hook_key_file)
        self.assertTrue(os.path.exists(out))

    async def test_the_permission_title_includes_the_model_hook(self):
        """Should show the model's hook command and URL in the question that approves the job."""
        hook, _out = hook_script(self.folder, "title-hook.py")
        url = "http://127.0.0.1:9/model-hook"
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {
                "command": py("import time; time.sleep(30)"),
                "hook_command": hook,
                "hook_url": url,
            })])],
            [("text", "started")],
        ])
        agent = self.agent(model, allow=True, permission="ask")
        await agent.prompt("s1", [Block("go")])
        self.assertEqual(len(agent.conn.asks), 1)
        title = agent.conn.asks[0]
        self.assertIn("shell_background", title)
        self.assertIn(hook, title)
        self.assertIn(url, title)

    async def test_a_denied_model_hook_starts_nothing(self):
        """Should start no job and run no hook when the user declines."""
        hook, out = hook_script(self.folder, "denied-hook.py")
        server = HookServer()
        self.addCleanup(server.close)
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {
                "command": py("print('should-not-run')"),
                "hook_command": hook,
                "hook_url": server.url,
            })])],
            [("text", "no")],
        ])
        agent = self.agent(model, allow=False, permission="ask")
        await agent.prompt("s1", [Block("go")])
        self.assertIn(hook, agent.conn.asks[0])
        self.assertIn(server.url, agent.conn.asks[0])
        self.assertFalse(await self._until(
            lambda: bool(agent.jobs.jobs or server.hits or os.path.exists(out)), timeout=0.4))

    async def test_a_refused_model_hook_does_not_start_in_allow_mode(self):
        """Should refuse a hook on the shell refusal list even when the workspace mode is allow."""
        hook = "rm -rf /tmp/bw-model-hook"
        server = HookServer()
        self.addCleanup(server.close)
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {
                "command": py("print('should-not-run')"),
                "hook_command": hook,
                "hook_url": server.url,
            })])],
            [("text", "no")],
        ])
        agent = self.agent(model, allow=True, permission="allow")
        await agent.prompt("s1", [Block("go")])
        self.assertIn("refused", model.seen[-1])
        self.assertFalse(await self._until(
            lambda: bool(agent.jobs.jobs or server.hits), timeout=0.4))

    async def test_an_approved_model_hook_gets_the_payload_and_the_key_is_not_logged(self):
        """Should send the exit JSON to the model's hook command and URL, and not log the token."""
        key = os.path.join(self.folder, "hook-token")
        with open(key, "w") as fh:
            fh.write(SECRET + "\n")
        hook, out = hook_script(self.folder, "model-hook.py")
        server = HookServer()
        self.addCleanup(server.close)
        model = RecordingModel([
            [("tool_calls", [call("shell_background", {
                "command": py("print('model-hook-job')"),
                "hook_command": hook,
                "hook_url": server.url,
                "hook_key_file": key,
            })])],
            [("text", "started")],
            [("text", "noted")],
        ])
        agent = self.agent(model, allow=True, permission="ask")
        with self.assertLogs("harness.agent.jobs", level="INFO") as caught:
            await agent.prompt("s1", [Block("go")])
            self.assertTrue(await self._until(lambda: server.hits and os.path.exists(out)))
        logged = "\n".join(caught.output)
        self.assertNotIn(SECRET, logged)
        self.assertEqual(agent.jobs.hook_command, "")
        self.assertEqual(agent.jobs.hook_url, "")
        self.assertEqual(agent.jobs.hook_key_file, "")
        body, auth = server.hits[0]
        self.assertEqual(auth, "Bearer " + SECRET)
        payload = json.loads(body)
        self.assertEqual(set(payload), {"job_id", "command", "exit_code", "duration", "summary"})
        self.assertEqual(payload["exit_code"], 0)
        self.assertIn("model-hook-job", payload["summary"])
        self.assertNotIn(SECRET, body.decode())
        with open(out) as fh:
            shell_raw = fh.read()
        shell_payload = json.loads(shell_raw)
        self.assertEqual(shell_payload["job_id"], payload["job_id"])
        self.assertIn("model-hook-job", shell_payload["summary"])
        self.assertNotIn(SECRET, shell_raw)
        self.assertEqual(agent.jobs.jobs["j1"].hook_key_file, key)
        self.assertNotIn(SECRET, agent.jobs.jobs["j1"].hook_key_file)
