"""H9: a tool call that streams in starts its read while the model is still talking.

The first read of a step begins as soon as the call's arguments are complete, before the usage
chunk arrives, and its result goes back to the model on the next request.
"""

import http.server
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from harness.agent.agent import LeanAgent
from harness.agent.models import ChatCompletions
from tests.test_h7_diffs import _Conn


class _StreamHandler(http.server.BaseHTTPRequestHandler):
    """One scripted SSE answer per POST; a pause between the tool chunk and the usage chunk
    tells a read that started mid-stream from one that started after the stream."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep the test output clean
        pass

    def do_GET(self):
        body = json.dumps({}).encode()  # /models and /props: anything answers, the ready probe passes
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        server = self.server
        with server.lock:
            server.requests.append(json.loads(self.rfile.read(length)))
            script = server.scripts.pop(0) if server.scripts else []
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for kind, value in script:
            if kind == "pause":
                time.sleep(value)
                continue
            if kind == "usage":
                server.usage_sent.append(time.monotonic())
                data = {"choices": [], "usage": value}
            elif kind == "finish":
                data = {"choices": [{"delta": {}, "finish_reason": value}]}
            else:
                data = {"choices": [{"delta": value}]}
            self.wfile.write(f"data: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


class _StreamServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, scripts):
        super().__init__(("127.0.0.1", 0), _StreamHandler)
        self.scripts = list(scripts)
        self.lock = threading.Lock()
        self.requests: list = []
        self.usage_sent: list[float] = []


class StreamedToolCall(unittest.IsolatedAsyncioTestCase):
    """Should start the read while the model still streams, and send its result back."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.workspace = os.path.join(self.tmp, "work")
        os.makedirs(self.workspace)
        with open(os.path.join(self.workspace, "bay.txt"), "w", encoding="utf-8") as fh:
            fh.write("bay data\n")
        patched = mock.patch.dict(os.environ, {"HARNESS_WORKSPACE": self.workspace,
                                               "HARNESS_CONTEXT_PATHS": "",
                                               "HARNESS_MCP_SERVER": ""})
        patched.start()
        self.addCleanup(patched.stop)
        scripts = [
            [("text", {"content": "Let me check."}),
             ("tool", {"tool_calls": [{"index": 0, "id": "call_0",
                                      "function": {"name": "read_file",
                                                   "arguments": json.dumps({"path": "bay.txt"})}}]}),
             ("pause", 0.3),
             ("usage", {"prompt_tokens": 3, "completion_tokens": 5}),
             ("finish", "tool_calls")],
            [("text", {"content": "Bay 4 is free."}),
             ("finish", "stop")],
        ]
        self.server = _StreamServer(scripts)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)

    async def test_the_read_starts_before_the_usage_chunk(self):
        """Should start the read mid-stream: before the usage chunk the model sends next."""
        model = ChatCompletions(f"http://127.0.0.1:{self.server.server_port}/v1", "local")
        agent = LeanAgent("Ada", model, folder=os.path.join(self.tmp, "bot"))
        conn = _Conn()
        agent.on_connect(conn)
        session = (await agent.new_session(cwd=self.tmp)).session_id
        starts: list[float] = []
        run = agent._run_single_call  # the instance attribute survives tools.start() re-registering

        async def recorded(session_id, store, call, tool):
            starts.append(time.monotonic())
            return await run(session_id, store, call, tool)

        agent._run_single_call = recorded
        response = await agent.prompt(session, [type("Block", (), {"text": "Is bay 4 free?"})()])
        self.assertTrue(starts, "the read never ran")
        self.assertTrue(self.server.usage_sent, "the usage chunk never arrived")
        self.assertLess(starts[0], self.server.usage_sent[0])
        self.assertGreaterEqual(len(self.server.requests), 2)
        self.assertIn("bay data", json.dumps(self.server.requests[-1]))  # the result went back to the model
        chunks = [update.content.text for _session, update in conn.updates
                  if getattr(update, "session_update", "") == "agent_message_chunk"]
        self.assertEqual("".join(chunks), "Bay 4 is free.")
        self.assertEqual(response.stop_reason, "end_turn")


if __name__ == "__main__":
    unittest.main()
