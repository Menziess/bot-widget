"""A stand-in for an OpenAI-compatible server that supports prompt caching via
``continuous_prompt_cache_key``.

It records every request body, and when a request carries a ``continuous_prompt_cache_key``
it checks whether that key was already seen. If so, the system prefix is reported as
``cached_prompt_tokens`` so the adapter's usage line reflects a cache hit.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeChatCache:
    """One server on a free port that honours ``continuous_prompt_cache_key``."""

    def __init__(self, reply: str = "Hello from the fake model.", context_size: int = 0):
        self.reply = reply
        self.context_size = context_size
        self.requests: list[dict] = []
        self.seen_keys: dict[str, int] = {}  # key -> number of times seen
        self._lock = threading.Lock()
        model = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def do_GET(self):
                with model._lock:
                    if self.path.endswith("/props") and model.context_size:
                        payload = json.dumps(
                            {"default_generation_settings": {"n_ctx": model.context_size}}).encode()
                    elif self.path.endswith("/models"):
                        payload = json.dumps({"data": [{"id": "fake-model"}]}).encode()
                    else:
                        payload = b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with model._lock:
                    model.requests.append(body)
                if body.get("stream"):
                    self._stream(body)
                else:
                    self._once(body)

            def _once(self, body):
                usage = self._usage(body)
                payload = json.dumps({
                    "id": "x", "object": "chat.completion",
                    "choices": [{"index": 0, "message": {"role": "assistant",
                                                          "content": model.reply},
                                 "finish_reason": "stop"}],
                    "usage": usage}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _stream(self, body):
                usage = self._usage(body)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    # Stream a few text chunks then usage.
                    for word in model.reply.split(" "):
                        chunk = {"choices": [{"index": 0, "delta": {"content": word + " "}}]}
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                        self.wfile.flush()
                    done = {"choices": [{"index": 0, "delta": {}, "usage": usage}], "usage": usage}
                    self.wfile.write(f"data: {json.dumps(done)}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except OSError:
                    pass

            def _usage(self, body):
                """Compute token counts; honour continuous_prompt_cache_key for cache reads."""
                key = body.get("continuous_prompt_cache_key")
                cached = 0
                with model._lock:
                    if key:
                        count = model.seen_keys.get(key, 0)
                        if count > 0:
                            # A previously-seen prefix: report the system message size as cached.
                            first = body.get("messages", [{}])
                            cached = len(first[0].get("content", "")) // 4
                        model.seen_keys[key] = count + 1
                size = sum(len(message.get("content", "")) for message in body.get("messages", []))
                return {
                    "prompt_tokens": max(1, size // 4),
                    "completion_tokens": 5,
                    "total_tokens": max(1, size // 4) + 5,
                    "cached_prompt_tokens": cached,
                }

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
