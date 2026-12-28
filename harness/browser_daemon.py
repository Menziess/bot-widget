"""Persistent daemon holding one approved DevTools socket.

Every new process that attaches directly asks Chrome for Allow again. This daemon opens the socket
once (one popup) and serves it over an AF_UNIX socket, so every later process reuses it through
``browser_local._daemon_call``. Started lazily by ``attach`` when no socket is listening.

The socket is held indefinitely: a heartbeat keeps it alive while the browser is used (each use
resets the idle timer), and a dead socket is reconnected immediately, so one approval serves until
the socket actually dies.
"""

import fcntl
import json
import os
import socket
import threading
import time

from harness import browser_local

HEARTBEAT_S = 5 * 60


class SocketHolder:
    """One WebSocketCdp, held indefinitely and reconnected immediately when it dies."""

    def __init__(self):
        self.url = browser_local._resolve_url()
        self.sock = browser_local._shared.get(self.url)  # _resolve_url already opened it
        self.last_activity = time.time()
        self.lock = threading.Lock()

    def ensure(self):
        with self.lock:
            if self.sock is not None:
                return self.sock
            browser_local._shared.pop(self.url, None)
            self.sock = browser_local.WebSocketCdp(self.url)
            self.last_activity = time.time()
            return self.sock

    def call(self, method, params=None, session_id=None):
        try:
            return self.ensure().call(method, params, session_id)
        except (OSError, ConnectionError):
            # Close the dead socket before retrying, so the stale one is not left open.
            with self.lock:
                dead, self.sock = self.sock, None
            try:
                dead.close()
            except AttributeError:
                pass
            return self.ensure().call(method, params, session_id)

    def heartbeat(self):
        while True:
            time.sleep(HEARTBEAT_S)
            with self.lock:
                sock, idle = self.sock, time.time() - self.last_activity
            if sock is not None and idle >= HEARTBEAT_S:
                try:
                    sock.call("Target.getTargets")
                except OSError:
                    with self.lock:
                        self.sock = None
                with self.lock:
                    self.last_activity = time.time()


def _claim_socket_path(path: str):
    """A file lock next to the socket, so two daemons spawning at once serve once.

    The ping check alone races: two daemons can both ping a stale file, both
    unlink it, and both bind, leaving one holding the socket and the other
    blocked on Chrome's Allow popup. The lock is held for the daemon's life.
    """
    lock_file = open(path + ".lock", "w")  # noqa: SIM115  (lock held for the daemon's life)
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_file.close()
        return None
    return lock_file


def serve():
    if not hasattr(socket, "AF_UNIX"):
        return
    path = browser_local._daemon_socket()
    if os.path.exists(path):
        # Another daemon already serves: do not steal its socket. (A stale file with no listener is unlinked below.)
        try:
            if browser_local._daemon_request({"meta": "ping"}, 1.0).get("pong") is True:
                return
        except Exception:
            pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        os.unlink(path)
    except OSError:
        pass
    # Take the lock before binding: the ping check above can race two daemons.
    lock_file = _claim_socket_path(path)
    if lock_file is None:
        return
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(1)
    holder = SocketHolder()
    threading.Thread(target=holder.heartbeat, daemon=True).start()
    while True:
        conn, _ = server.accept()
        try:
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
            request = json.loads(data)
            if request.get("meta") == "ping":
                reply = {"pong": True}
            else:
                try:
                    reply = {"result": holder.call(
                        request.get("method"), request.get("params") or {}, request.get("session_id"))}
                    holder.last_activity = time.time()
                except Exception as exc:  # keep serving: a bad call must not kill the held socket
                    reply = {"error": str(exc)}
            conn.sendall((json.dumps(reply) + "\n").encode())
        except (OSError, ValueError):
            pass
        finally:
            conn.close()


if __name__ == "__main__":
    serve()
