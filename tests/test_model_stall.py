import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from harness.agent.agent import LeanAgent
from harness.agent.models import ChatCompletions, ModelError, from_environment
from harness.agent.tools import Tools


class _Block:
    """The prompt block shape agent.prompt reads."""

    def __init__(self, text=None):
        if text is not None:
            self.text = text


class _Conn:
    """Records the chunks a turn sends."""

    def __init__(self):
        self.updates = []

    async def session_update(self, session_id, update):
        self.updates.append((session_id, update))

    async def request_permission(self, **kwargs):
        class Outcome:
            outcome = "selected"
            option_id = "allow"

        class Response:
            outcome = Outcome()

        return Response()


class _ScriptModel:
    """Yields scripted stream events. A BaseException script is raised; anything else is a list of events."""

    def __init__(self, scripts=()):
        self.model = "script"
        self.context_size = 32768
        self.scripts = list(scripts)
        self.calls = 0

    def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
        self.calls += 1
        step = self.scripts.pop(0)
        if isinstance(step, BaseException):
            raise step
        for event in step:
            if stop is not None and stop.is_set():
                return
            yield event

    def complete(self, messages):
        return ""


class TestModelStallRetry(unittest.IsolatedAsyncioTestCase):
    """A silent stream (ModelError 'The model sent no data ...') gets one automatic retry of the same step."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    async def test_first_stall_retries_once_and_answers(self):
        """First stream stalls, second answers: the reply is 'ok' and the model was called twice."""
        stall = ModelError("The model sent no data for 120 s")
        model = _ScriptModel([stall, [("text", "ok")]])
        agent = LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))
        agent.conn = _Conn()
        session = (await agent.new_session(".")).session_id
        result = await agent.prompt(session, [_Block("hi")])
        self.assertEqual(result.stop_reason, "end_turn")
        self.assertEqual(model.calls, 2)
        self.assertIn("ok", "".join(text for _, update in agent.conn.updates
                                    for text in [getattr(getattr(update, "content", None), "text", "")]))

    async def test_both_stalls_end_the_turn_and_the_session_survives(self):
        """Both streams stall: the turn ends with a plain notice and the next message still works."""
        stall = ModelError("The model sent no data for 120 s")
        model = _ScriptModel([stall, stall, [("text", "fine again")]])
        agent = LeanAgent("Ada", model, folder=self.folder, tools=Tools("", workspace=self.folder))
        agent.conn = _Conn()
        session = (await agent.new_session(".")).session_id
        result = await agent.prompt(session, [_Block("hi")])
        self.assertEqual(result.stop_reason, "end_turn")
        self.assertEqual(model.calls, 2)
        said = "".join(text for _, update in agent.conn.updates
                       for text in [getattr(getattr(update, "content", None), "text", "")])
        self.assertIn("stopped answering", said)
        self.assertIn("no data for 120 s", said)
        store = agent.stores[session]
        self.assertTrue(any(m["role"] == "bot" and "stopped answering" in m["text"] for m in store.messages()))
        # The session stays usable: the next message gets a normal answer.
        again = await agent.prompt(session, [_Block("continue")])
        self.assertEqual(again.stop_reason, "end_turn")
        self.assertEqual(model.calls, 3)


class _StallHandler(BaseHTTPRequestHandler):
    """Sends 200 text/event-stream, flushes the headers, then goes silent."""

    def do_POST(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.flush()
        time.sleep(8)

    def log_message(self, fmt, *args):  # keep test output quiet
        pass


class _ErrorChunkHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        body = b'data: {"error": {"code": 500, "message": "Context size has been exceeded."}}\n\ndata: [DONE]\n\n'
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestModelStall(unittest.TestCase):
    def test_an_error_inside_the_stream_is_a_model_error(self):
        server = HTTPServer(("127.0.0.1", 0), _ErrorChunkHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        client = ChatCompletions(f"http://127.0.0.1:{server.server_address[1]}", "m", timeout=5)
        with self.assertRaises(ModelError) as caught:
            list(client.stream([{"role": "user", "content": "hi"}]))
        self.assertIn("Context size has been exceeded", str(caught.exception))

    def test_stalled_stream_raises_model_error(self):
        server = HTTPServer(("127.0.0.1", 0), _StallHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            client = ChatCompletions(f"http://127.0.0.1:{port}", "m", timeout=1)
            start = time.monotonic()
            with self.assertRaises(ModelError) as caught:
                list(client.stream([{"role": "user", "content": "hi"}]))
            elapsed = time.monotonic() - start
            self.assertLess(elapsed, 4.0)
            self.assertIn("no data", str(caught.exception))
        finally:
            server.shutdown()

    def test_from_environment_stall_timeout(self):
        client = from_environment({"HARNESS_STALL_SECONDS": "7"})
        self.assertEqual(client.timeout, 7)
        default = from_environment({})
        self.assertEqual(default.timeout, 300)

    def test_completion_timeout_is_a_model_error(self):
        client = ChatCompletions("http://127.0.0.1:9", "m", timeout=12)
        with mock.patch("harness.agent.models.open_url", side_effect=TimeoutError("timed out")):
            with self.assertRaises(ModelError) as caught:
                client.complete([{"role": "user", "content": "hi"}])
        self.assertIn("no data for 12 s", str(caught.exception))


if __name__ == "__main__":
    unittest.main()