import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from harness.agent.models import ChatCompletions, ModelError, from_environment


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


class TestModelStall(unittest.TestCase):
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
        self.assertEqual(default.timeout, 120)


if __name__ == "__main__":
    unittest.main()