"""The working folder, native tool history, and completion limits.

A file name with no folder is looked up in the working folder, not in a decoy
elsewhere under home. An earlier tool call stays a tool call. The request sends
the same completion fields Pi sends, and drops one a provider rejects.
"""

import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error

from harness.agent.agent import LeanAgent
from harness.agent.context import build
from harness.agent.models import ChatCompletions, from_environment
from harness.agent.store import SessionStore
from harness.agent.workspace import find_files, resolve_workspace
from harness.benchmark_toolcall import outside_args, seed_run, summarize


def _calls(call_id: str, name: str, arguments: dict) -> str:
    return json.dumps([{"id": call_id, "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)}}])


class WorkingFolder(unittest.TestCase):
    def test_find_files_without_a_path_stays_in_the_working_folder(self):
        """Should not return a decoy of the same name outside the working folder."""
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        ws = seed_run(home)
        found = find_files(ws, "notes.txt")
        self.assertIn(os.path.join(ws, "notes.txt"), found)
        self.assertNotIn(os.path.join(home, "notes.txt"), found)

    def test_the_prompt_names_the_working_folder(self):
        """Should name the working folder in the system prompt when one is set."""
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        ws = seed_run(home)
        store = SessionStore(os.path.join(home, "agent"))
        self.addCleanup(store.close)
        store.add("user", "hi")
        text = "\n".join(message["content"] for message in build(store, "Ada", workspace=ws)
                         if message["role"] == "system")
        self.assertIn(f"Working folder: {resolve_workspace(ws)}", text)

    def test_no_working_folder_line_when_there_is_no_workspace(self):
        """Should leave the working-folder line off when no workspace is set."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("user", "hi")
        os.environ.pop("HARNESS_WORKSPACE", None)
        text = "\n".join(message["content"] for message in build(store, "Ada", workspace="")
                         if message["role"] == "system")
        self.assertNotIn("Working folder:", text)


class NativeToolHistory(unittest.TestCase):
    def test_an_earlier_call_stays_a_tool_call_and_its_result(self):
        """Should send the earlier call as tool_calls plus a role=tool result."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("user", "read it")
        store.add("bot", "", calls=_calls("c1", "read_file", {"path": "notes.txt"}))
        store.add("tool", "BLUE-HERON-42", call_id="c1")
        store.add("user", "what was line 3?")
        built = build(store, "Ada", workspace="")
        blob = json.dumps(built)
        self.assertNotIn("Tool outcomes", blob)
        self.assertNotIn("Earlier tool results", blob)
        tool = next(message for message in built if message["role"] == "tool")
        self.assertEqual(tool["content"], "BLUE-HERON-42")
        self.assertEqual(tool["tool_call_id"], "c1")
        call = next(message for message in built if message.get("tool_calls"))
        self.assertEqual(call["tool_calls"][0]["function"]["name"], "read_file")

    def test_a_row_without_a_call_id_is_left_out(self):
        """Should omit an old tool row that has no call id."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("user", "hi")
        store.add("tool", "read_file: ok")
        self.assertNotIn("read_file: ok", json.dumps(build(store, "Ada", workspace="")))


class WriteAfterAFailedRead(unittest.IsolatedAsyncioTestCase):
    async def test_a_file_that_mentions_failed_is_not_a_failed_read(self):
        """Should still allow the write when the file body merely contains the word failed."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        agent = LeanAgent("t", object(), folder=folder)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("bot", "", calls=_calls("r", "read_file", {"path": "notes.txt"}))
        store.add("tool", "the build failed yesterday but the file is fine", call_id="r")
        write = {"id": "w", "function": {"name": "write_file",
                                         "arguments": json.dumps({"path": "notes.txt", "content": "x"})}}
        self.assertTrue(await agent._should_write("s", store, write))

    async def test_a_read_that_failed_skips_the_write(self):
        """Should skip the write when the read result starts with the failure sentence."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        agent = LeanAgent("t", object(), folder=folder)
        store = SessionStore(folder)
        self.addCleanup(store.close)
        store.add("bot", "", calls=_calls("r", "read_file", {"path": "notes.txt"}))
        store.add("tool", "The tool failed (read_file).", call_id="r")
        write = {"id": "w", "function": {"name": "write_file",
                                         "arguments": json.dumps({"path": "notes.txt", "content": "x"})}}
        self.assertFalse(await agent._should_write("s", store, write))


class CompletionLimits(unittest.TestCase):
    def test_the_request_sends_medium_and_16384(self):
        """Should send reasoning_effort medium and max_completion_tokens 16384 by default."""
        model = ChatCompletions("http://127.0.0.1:9/v1", "local")
        body = json.loads(model._request([{"role": "user", "content": "hi"}], False).data)
        self.assertEqual(body["reasoning_effort"], "medium")
        self.assertEqual(body["max_completion_tokens"], 16384)

    def test_off_and_zero_leave_the_fields_out(self):
        """Should omit both fields when reasoning is off and the token cap is 0."""
        model = from_environment({
            "HARNESS_MODEL_PROVIDER": "chat", "HARNESS_MODEL": "local",
            "HARNESS_MODEL_BASE_URL": "http://127.0.0.1:9/v1",
            "HARNESS_REASONING": "off", "HARNESS_MAX_COMPLETION_TOKENS": "0",
        })
        body = json.loads(model._request([{"role": "user", "content": "hi"}], False).data)
        self.assertNotIn("reasoning_effort", body)
        self.assertNotIn("max_completion_tokens", body)

    def test_a_400_that_names_the_field_drops_it(self):
        """Should drop reasoning_effort when a 400 names it, and leave the token cap."""
        model = ChatCompletions("http://127.0.0.1:9/v1", "local")
        body = io.BytesIO(b'{"error":"unknown field reasoning_effort"}')
        error = urllib.error.HTTPError("http://127.0.0.1/v1/chat/completions", 400, "bad", {}, body)
        self.assertTrue(model._drop_rejected(error))
        error.close()
        self.assertEqual(model.reasoning, "")
        self.assertEqual(model.max_completion_tokens, 16384)


class ToolcallScore(unittest.TestCase):
    def test_a_path_outside_the_workspace_is_counted(self):
        """Should count an absolute path outside the working folder, and ignore a relative name."""
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        ws = seed_run(home)
        titles = [f"read_file: {os.path.join(ws, 'notes.txt')}", "read_file: /etc/hostname"]
        self.assertEqual(outside_args(titles, ws), ["/etc/hostname"])
        self.assertEqual(outside_args(["read_file: notes.txt"], ws), [])

    def test_summarize_is_the_pass_rate_and_the_means(self):
        """Should report the pass rate and the mean steps and tokens."""
        report = summarize([
            {"pass": True, "pass_strict": True, "steps": 2, "tokens": 100},
            {"pass": False, "pass_strict": False, "steps": 4, "tokens": 300},
        ])
        self.assertEqual(report["pass_rate"], 0.5)
        self.assertEqual(report["mean_steps"], 3)
        self.assertEqual(report["mean_tokens"], 200)


if __name__ == "__main__":
    unittest.main()
