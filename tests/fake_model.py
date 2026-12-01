"""A stand-in for any OpenAI-compatible server: streams words, reports usage, records requests.

No model, no network beyond localhost, and the same shape a local server and a hosted provider
answer in, so the adapter is tested once for both.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeModel:
    """One server on a free port; `reply` is what the model says, in words."""

    def __init__(self, reply: str = "Hello from the fake model.", slow_complete: float = 0.0,
                 first_delay: float = 0.0, script: list | None = None, status: int = 200,
                 context_size: int = 0, cache_share: float = 0.0):
        self.reply = reply
        self.slow_complete = slow_complete  # a summary call, when it must not block a turn
        self.first_delay = first_delay  # a model that thinks before its first token
        # A scripted answer per request: a string, or {"tool_calls": [...]} to ask for a tool first.
        self.script = list(script or [])
        self.model = "fake-model"
        self.status = status  # a server that answers, but not with an answer: a 401, say
        self.context_size = context_size  # what /props reports, like llama.cpp does
        self.cache_share = cache_share  # 0-1: fraction of prompt tokens reported as cached when prefix matches
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.get_headers: list[dict] = []
        self.require_auth = False
        self._last_messages_hash: str | None = None
        self._lock = threading.Lock()
        model = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def do_GET(self):
                with model._lock:
                    model.get_headers.append(dict(self.headers))
                if model.require_auth and not (self.headers.get("Authorization") or "").startswith("Bearer "):
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path.endswith("/props") and model.context_size:
                    payload = json.dumps({"default_generation_settings": {"n_ctx": model.context_size}}).encode()
                elif self.path.endswith("/models"):
                    payload = json.dumps({"data": [{"id": model.model}]}).encode()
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
                    model.headers.append(dict(self.headers))
                if model.status != 200:
                    payload = json.dumps({"error": {"message": "invalid api key"}}).encode()
                    self.send_response(model.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if body.get("stream"):
                    self._stream(body)
                else:
                    time.sleep(model.slow_complete)
                    self._once(body)

            def _once(self, body):
                payload = json.dumps({"id": "x", "object": "chat.completion",
                                      "choices": [{"index": 0, "message": {"role": "assistant",
                                                                          "content": model.reply},
                                                   "finish_reason": "stop"}],
                                      "usage": model._usage(body)}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _send(self, data=None):
                # A cancel can close the client socket first; on Windows that is WinError 10038.
                try:
                    if data is not None:
                        self.wfile.write(data)
                    else:
                        self.wfile.flush()
                    return True
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return False

            def _stream(self, body):
                time.sleep(model.first_delay)
                with model._lock:
                    reply = model.script.pop(0) if model.script else model.reply
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                if isinstance(reply, dict):
                    for index, call in enumerate(reply["tool_calls"]):
                        part = {"index": index, "id": f"call-{index}", "type": "function",
                                "function": {"name": call["name"], "arguments": json.dumps(call["arguments"])}}
                        if not self._send(f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'tool_calls': [part]}}]})}\n\n".encode()):
                            return
                    done = {"choices": [], "usage": model._usage(body)}
                    if not self._send(f"data: {json.dumps(done)}\n\n".encode()):
                        return
                    if not self._send(b"data: [DONE]\n\n"):
                        return
                    self._send()
                    return
                for word in reply.split(" "):
                    chunk = {"choices": [{"index": 0, "delta": {"content": word + " "}}]}
                    if not self._send(f"data: {json.dumps(chunk)}\n\n".encode()):
                        return
                    if not self._send():
                        return
                    time.sleep(0.01)
                done = {"choices": [], "usage": model._usage(body)}
                if not self._send(f"data: {json.dumps(done)}\n\n".encode()):
                    return
                if not self._send(b"data: [DONE]\n\n"):
                    return
                self._send()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @staticmethod
    def usage(body) -> dict:
        size = sum(len(message["content"]) for message in body.get("messages", []))
        prompt = max(1, size // 4)
        return {"prompt_tokens": prompt, "completion_tokens": 5,
                "total_tokens": prompt + 5}

    def _usage(self, body) -> dict:
        """Simulate a provider cache: if the messages prefix matches the last request,
        report a fraction of prompt tokens as cached."""
        base = self.usage(body)
        if self.cache_share <= 0:
            return base
        import hashlib
        # Cache is on the prefix: compare all but the last message (the new user input differs).
        msgs = body.get("messages", [])
        prefix_key = json.dumps(msgs[:-2] if len(msgs) >= 2 else msgs, sort_keys=True)
        current_hash = hashlib.sha256(prefix_key.encode()).hexdigest()
        with self._lock:
            if self._last_messages_hash is not None and self._last_messages_hash == current_hash:
                prompt = base["prompt_tokens"]
                base["prompt_tokens_details"] = {"cached_tokens": int(prompt * self.cache_share)}
            self._last_messages_hash = current_hash
        return base

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
