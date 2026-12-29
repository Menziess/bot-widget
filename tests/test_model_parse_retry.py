"""A llama-server output-parse error is transient: the same request, retried, succeeds.

The server can say it as HTTP 500, or as an error chunk inside a 200 stream. The streamed
step raises a typed ParseError at once (even after reasoning streamed), so the agent can retry
the step and roll the partial answer back; complete() retries in place. Model and sampling
are never changed to avoid it.
"""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from harness.agent.models import ChatCompletions, ModelError, ParseError, is_parse_error

PEG = "The model produced output that does not match the expected peg-native format"


def make_server(actions):
    state = {"count": 0, "bodies": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            action = actions[state["count"]] if state["count"] < len(actions) else actions[-1]
            state["count"] += 1
            if action[0] == "http":
                payload = json.dumps({"error": {"message": action[2]}}).encode()
                self.send_response(action[1])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if action[0] == "stream_thought_error":
                self.wfile.write(f'data: {json.dumps({"choices": [{"delta": {"reasoning_content": "thinking"}}]})}\n\n'.encode())
                self.wfile.write(f'data: {json.dumps({"error": {"code": 500, "message": action[1]}})}\n\n'.encode())
                self.wfile.write(b"data: [DONE]\n\n")
                return
            if action[0] == "stream_error":
                self.wfile.write(f'data: {json.dumps({"error": {"code": 500, "message": action[1]}})}\n\n'.encode())
                self.wfile.write(b"data: [DONE]\n\n")
                return
            if action[0] == "once_ok":
                payload = json.dumps({"choices": [{"message": {"role": "assistant", "content": action[1]},
                                                   "finish_reason": "stop"}]}).encode()
                self.wfile.write(payload)
                return
            for word in action[1].split(" "):
                self.wfile.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': word + ' '}}]})}\n\n".encode())
            self.wfile.write(b'data: {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


class ParseRetry(unittest.TestCase):
    def client(self, actions):
        server, state = make_server(actions)
        self.addCleanup(server.shutdown)
        client = ChatCompletions(f"http://127.0.0.1:{server.server_address[1]}", "m", timeout=5)
        return client, state

    def test_should_raise_a_typed_parse_error_on_an_http_500_parse_error(self):
        client, state = self.client([("http", 500, PEG), ("stream_ok", "hi there")])
        with self.assertLogs("harness.agent.models", level="WARNING") as logs:
            with self.assertRaises(ParseError) as caught:
                list(client.stream([{"role": "user", "content": "hi"}]))
        self.assertEqual(state["count"], 1)
        self.assertIn("peg-native", str(caught.exception))
        self.assertTrue(caught.exception.request_id)
        self.assertIn("request_id=", logs.output[0])
        self.assertIn("peg-native", logs.output[0])

    def test_should_raise_a_typed_parse_error_inside_the_stream(self):
        client, state = self.client([("stream_error", PEG), ("stream_ok", "ok")])
        with self.assertRaises(ParseError) as caught:
            list(client.stream([{"role": "user", "content": "hi"}]))
        self.assertEqual(state["count"], 1)
        self.assertIn("peg-native", str(caught.exception))

    def test_should_raise_a_typed_parse_error_after_reasoning_streamed(self):
        client, state = self.client([("stream_thought_error", PEG), ("stream_ok", "ok")])
        with self.assertRaises(ParseError):
            list(client.stream([{"role": "user", "content": "hi"}]))
        self.assertEqual(state["count"], 1)

    def test_should_retry_a_parse_error_in_complete(self):
        client, state = self.client([("http", 500, "Failed to parse tool call arguments"), ("once_ok", "done")])
        self.assertEqual(client.complete([{"role": "user", "content": "hi"}]), "done")
        self.assertEqual(state["count"], 2)

    def test_should_fail_clearly_after_two_retries_in_complete(self):
        client, state = self.client([("http", 500, PEG)] * 3)
        with self.assertRaises(ParseError) as caught:
            client.complete([{"role": "user", "content": "hi"}])
        self.assertEqual(state["count"], 3)
        self.assertIn("could not parse its output", str(caught.exception))
        self.assertIn("Send your message again", str(caught.exception))

    def test_should_not_retry_a_non_parse_500(self):
        client, state = self.client([("http", 500, "Context size has been exceeded.")])
        with self.assertRaises(ModelError) as caught:
            list(client.stream([{"role": "user", "content": "hi"}]))
        self.assertEqual(state["count"], 1)
        self.assertIn("Context size has been exceeded", str(caught.exception))

    def test_should_classify_parse_failures_and_only_those(self):
        self.assertTrue(is_parse_error(PEG))
        self.assertTrue(is_parse_error("Failed to parse tool call arguments"))
        self.assertTrue(is_parse_error("unable to parse the output"))
        self.assertFalse(is_parse_error("Context size has been exceeded."))
        self.assertFalse(is_parse_error("HTTP 401: invalid api key"))
        self.assertFalse(is_parse_error("System message must be at the beginning"))


if __name__ == "__main__":
    unittest.main()
