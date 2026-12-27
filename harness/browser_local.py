"""Read a page from a file, or from the user's Chrome.

Live control talks to the Chrome that has remote debugging on (chrome://inspect). When no Chrome
process is running, this starts the normal Chrome (default profile, no --remote-debugging-port and no
separate profile) and waits for its DevToolsActivePort. When Chrome is already running without that
port, the user is told to allow it. Chrome asks the user to Allow for every new connection, so a
connection that is already approved is used before a new one is made: the browser-use daemon's, when
one runs (it lives beyond this process and serves every client), else one of our own. No extension,
no second profile, no Playwright; browser-use is only a socket that may or may not be there.
"""

import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

_SECRET = re.compile(
    r"(?i)(bearer\s+)\S+"
    r"|(\"(?:access_token|refresh_token|id_token|token|api_key|authorization)\"\s*:\s*\")[^\"]*"
)


def redact(text: str) -> str:
    """Hide bearer strings and token fields. The logged-in cookie stays in the page."""
    return _SECRET.sub(lambda match: (match.group(1) or match.group(2)) + "[redacted]", text)


def fixture_title(path: str) -> str:
    """The <title> of a local HTML file. Empty when the file has none."""
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    found = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    return found.group(1).strip() if found else ""


def read_page(path: str) -> dict:
    return {"url": os.path.abspath(path), "title": fixture_title(path), "transport": "fixture"}


class Cdp:
    """DevTools calls. *call* is ``(method, params, session_id) -> result``."""

    def __init__(self, call, session_id: str | None = None):
        self._call = call
        self.session_id = session_id

    def call(self, method: str, params: dict | None = None):
        return self._call(method, params or {}, self.session_id)

    def list_tabs(self) -> list:
        info = self.call("Target.getTargets")
        return [
            {"id": target["targetId"], "title": target.get("title") or "", "url": target.get("url") or ""}
            for target in info.get("targetInfos", [])
            if target.get("type") == "page"
        ]

    def switch_tab(self, target_id: str) -> None:
        """Bring an existing tab forward. Does not open a window or a tab."""
        self.call("Target.activateTarget", {"targetId": target_id})

    def open_tab(self, url: str) -> str:
        """One new tab in the window that is already open. Never a new window."""
        created = self.call("Target.createTarget", {"url": url, "newWindow": False})
        return created.get("targetId") or ""

    def use_tab(self, target_id: str) -> "Cdp":
        attached = self.call("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        return Cdp(self._call, attached.get("sessionId"))

    def release(self) -> None:
        """Let go of the tab a use_tab() attached to. A connection that outlives this process keeps what is left."""
        if self.session_id:
            self._call("Target.detachFromTarget", {"sessionId": self.session_id}, None)

    def goto_url(self, url: str) -> None:
        self.call("Page.navigate", {"url": url})
        self.wait_for_load()

    def wait_for_load(self) -> None:
        for _ in range(50):
            if self._value("document.readyState") == "complete":
                return
            time.sleep(0.1)
        raise TimeoutError("page did not finish loading")

    def read_text(self) -> str:
        return self._value("document.body ? document.body.innerText : ''") or ""

    def console_errors(self) -> str:
        """Console errors of one load of the tab: the hook runs before the reload, so a
        script that dies at load is caught. Empty text from read_text() can mean a
        crashed script, not an empty page."""
        hook = (
            "window.__bw_errors=[];"
            "window.onerror=function(m,s,l,c){window.__bw_errors.push({kind:'error',message:String(m),line:l,column:c});};"
            "var _ce=console.error.bind(console);"
            "console.error=function(){window.__bw_errors.push({kind:'console',message:[].join.call(arguments,' ')});_ce.apply(console,arguments);};"
        )
        # Page.enable first: without it the hook never runs in a flattened session,
        # so a script that dies at load is missed (verified live against Chrome).
        self.call("Page.enable")
        self.call("Page.addScriptToEvaluateOnNewDocument", {"source": hook})
        self.call("Page.reload")
        self.wait_for_load()
        raw = self._value("JSON.stringify(window.__bw_errors || [])")
        try:
            entries = json.loads(raw) if raw else []
        except ValueError:
            return ""
        lines = []
        for entry in entries:
            line = f"{entry.get('kind') or 'error'}: {entry.get('message') or ''}"
            if entry.get('line'):
                line += f" (line {entry.get('line')}, column {entry.get('column') or ''})"
            lines.append(redact(line))
        return "\n".join(lines)

    def screenshot(self) -> str:
        """PNG of this tab. Does not activate it, so a background tab stays in the background."""
        shot = self.call("Page.captureScreenshot", {"format": "png"})
        return shot.get("data") or ""

    def click_text(self, text: str) -> bool:
        quoted = json.dumps(text)
        expression = (
            "(() => { const want = " + quoted + "; "
            "const element = [...document.querySelectorAll('a,button,input,[role=\"button\"]')]"
            ".find(node => ((node.innerText || node.value || '').trim()).includes(want)); "
            "if (!element) return false; element.click(); return true; })()"
        )
        return bool(self._value(expression))

    def fill_text(self, label: str, value: str) -> str:
        """Put value in the field whose label, placeholder, name or id contains label: "ok", "none" or "password"."""
        expression = (
            "(() => { const want = " + json.dumps(label) + ".toLowerCase(); const value = " + json.dumps(value) + "; "
            "const field = [...document.querySelectorAll('input:not([type=hidden]),textarea,select')].find(node => "
            "[node.getAttribute('aria-label'), node.placeholder, node.name, node.id, "
            "...[...(node.labels || [])].map(l => l.innerText)].some(text => (text || '').toLowerCase().includes(want))); "
            "if (!field) return 'none'; if (field.type === 'password') return 'password'; "
            "const proto = field.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : "
            "field.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype; "
            "Object.getOwnPropertyDescriptor(proto, 'value').set.call(field, value); "
            "field.dispatchEvent(new Event('input', {bubbles: true})); "
            "field.dispatchEvent(new Event('change', {bubbles: true})); return 'ok'; })()"
        )
        return str(self._value(expression) or "none")

    def measure(self, selector: str) -> str:
        """The rendered rect and computed style of one element: position evidence, not text."""
        quoted = json.dumps(selector)
        expression = (
            "(() => { const el = document.querySelector(" + quoted + "); "
            "if (!el) return {missing: true}; const r = el.getBoundingClientRect(); const cs = getComputedStyle(el); "
            "return {left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height, "
            "offsetWidth: el.offsetWidth, offsetHeight: el.offsetHeight, hidden: el.hidden, "
            "computedLeft: cs.left, computedTop: cs.top, transform: cs.transform, display: cs.display, "
            "viewport: [innerWidth, innerHeight], centre: [r.left + r.width / 2, r.top + r.height / 2]}; })()"
        )
        value = self._value(expression)
        if isinstance(value, dict) and value.get("missing"):
            return f"no element matches {selector!r}"
        return redact(json.dumps(value) if isinstance(value, dict) else str(value or ""))

    def title(self) -> str:
        return str(self._value("document.title") or "")

    def scroll(self, dy: int) -> None:
        self._value(f"window.scrollBy(0, {int(dy)})")

    def page_fetch(self, url: str) -> dict:
        """fetch() inside the page, so the logged-in session is the browser's. Tokens are not returned."""
        quoted = json.dumps(url)
        expression = (
            "(async () => { const res = await fetch(" + quoted + ", {credentials: 'include'}); "
            "const body = await res.text(); return {status: res.status, body}; })()"
        )
        value = self._value(expression, await_promise=True)
        if not isinstance(value, dict):
            return {"status": 0, "body": redact(str(value or ""))}
        return {"status": value.get("status") or 0, "body": redact(str(value.get("body") or ""))}

    def _value(self, expression: str, await_promise: bool = False):
        result = self.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": await_promise,
        })
        return (result.get("result") or {}).get("value")


def devtools_version(port: int = 9222, timeout: float = 0.4) -> dict | None:
    """The browser's /json/version, or None when nothing is listening.

    Listening means the user already allowed remote debugging. This does not start Chrome.
    """
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except (OSError, urllib.error.URLError, ValueError, TimeoutError):
        return None


def websocket_from_port_file(text: str) -> str:
    """The browser socket written in DevToolsActivePort. Chrome's HTTP /json/version is often closed."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2 or not lines[0].isdigit() or not lines[1].startswith("/"):
        raise ValueError("not a DevToolsActivePort file")
    return f"ws://127.0.0.1:{lines[0]}{lines[1]}"


# Every browser built on Chromium speaks the same DevTools protocol, so one row each is all a browser needs:
# app (macOS app name, also its process name), data (its folder under Application Support, and under LOCALAPPDATA
# with "User Data"), config (its folder under ~/.config), bins (Linux programs), exe (Windows, under Program Files or
# LOCALAPPDATA), procs (command-name prefixes for lsof). Order is the order a browser is started in when none runs;
# HARNESS_BROWSER names one to try first. Safari and Firefox are not on this list: the accessibility tools
# (`accessibility` with app, `computer_press`) drive them like any other app.
BROWSERS = (
    {"app": "Google Chrome", "data": "Google/Chrome", "config": "google-chrome",
     "bins": ("google-chrome", "google-chrome-stable"), "exe": "Google/Chrome/Application/chrome.exe",
     "procs": ("Google", "chrome")},
    {"app": "Chromium", "data": "Chromium", "config": "chromium", "bins": ("chromium", "chromium-browser"),
     "exe": "Chromium/Application/chrome.exe", "procs": ("Chromium", "chromium")},
    {"app": "Microsoft Edge", "data": "Microsoft Edge", "config": "microsoft-edge",
     "bins": ("microsoft-edge", "microsoft-edge-stable"), "exe": "Microsoft/Edge/Application/msedge.exe",
     "procs": ("Microsoft", "msedge", "microsoft-edge")},
    {"app": "Brave Browser", "data": "BraveSoftware/Brave-Browser", "config": "BraveSoftware/Brave-Browser",
     "bins": ("brave-browser", "brave"), "exe": "BraveSoftware/Brave-Browser/Application/brave.exe",
     "procs": ("Brave", "brave")},
    {"app": "Vivaldi", "data": "Vivaldi", "config": "vivaldi", "bins": ("vivaldi", "vivaldi-stable"),
     "exe": "Vivaldi/Application/vivaldi.exe", "procs": ("Vivaldi", "vivaldi")},
    {"app": "Arc", "data": "Arc", "config": "", "bins": (), "exe": "", "procs": ("Arc",)},
)


def _browsers() -> list:
    """BROWSERS, the one named in HARNESS_BROWSER first."""
    wanted = (os.environ.get("HARNESS_BROWSER") or "").strip().lower()
    return sorted(BROWSERS, key=lambda row: wanted not in (row["app"].lower(), row["config"].lower()) or not wanted)


def _profile_port_files() -> tuple[str, ...]:
    """DevToolsActivePort in each default user-data dir. The file sits next to the Default profile."""
    home = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA", home)
    paths = []
    for row in BROWSERS:
        if row["config"]:
            paths.append(os.path.join(home, ".config", row["config"], "DevToolsActivePort"))
        paths.append(os.path.join(home, "Library", "Application Support", *row["data"].split("/"),
                                  "DevToolsActivePort"))
        if row["exe"]:
            paths.append(os.path.join(local, *row["data"].split("/"), "User Data", "DevToolsActivePort"))
    return tuple(paths)


def _port_accepts(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), 0.3):
            return True
    except OSError:
        return False


def _live_port_url() -> str | None:
    """A DevToolsActivePort whose port accepts a connection. A stale file is not live."""
    for path in _profile_port_files():
        try:
            with open(path, encoding="utf-8") as fh:
                url = websocket_from_port_file(fh.read())
        except (OSError, ValueError):
            continue
        port = urlparse(url).port
        if port and _port_accepts(port):
            return url
    return None


def _port_file_url() -> str | None:
    return _live_port_url()


_BROWSER_COMM = frozenset(name for row in BROWSERS for name in (*row["bins"], row["procs"][-1], row["procs"][-1] + ".exe"))
PORT_WAIT_S = 15
def _browser_label() -> str:
    """The preferred browser's name, from the BROWSERS table."""
    return _browsers()[0]["app"]


def _debugging_off() -> str:
    return f"{_browser_label()} is running but remote debugging is off. Turn on remote debugging in chrome://inspect and choose Allow."


def _started_silent() -> str:
    return f"{_browser_label()} was started, but remote debugging did not come up. Turn on remote debugging in chrome://inspect and choose Allow."


def _browser_missing() -> str:
    return f"{_browser_label()} could not be found or failed to start."


def _chrome_running() -> bool:
    if os.name == "nt":
        try:
            listed = subprocess.run(
                ["tasklist", "/NH"], capture_output=True, text=True, timeout=5,
            ).stdout.lower()
        except (OSError, subprocess.SubprocessError):
            return False
        return any(os.path.basename(row["exe"]).lower() in listed for row in BROWSERS if row["exe"])
    if sys.platform == "darwin":
        for name in [row["app"] for row in BROWSERS]:
            try:
                if subprocess.run(["pgrep", "-x", name], capture_output=True, timeout=3).returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                return False
        return False
    try:
        entries = os.listdir("/proc")
    except OSError:
        return False
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(os.path.join("/proc", entry, "comm"), encoding="utf-8") as fh:
                name = fh.read().strip()
        except OSError:
            continue
        if name in _BROWSER_COMM:
            return True
    return False


def _chrome_launch_command() -> list[str] | None:
    """The user's normal browser, default profile. No debugging flag and no profile flag."""
    if sys.platform == "darwin":
        installed = [row for row in _browsers() if os.path.isdir(f"/Applications/{row['app']}.app")]
        return ["open", "-a", (installed or BROWSERS)[0]["app"]]
    if os.name == "nt":
        roots = (os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                 os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), os.environ.get("LOCALAPPDATA", ""))
        for row in _browsers():
            for root in roots if row["exe"] else ():
                path = os.path.join(root, *row["exe"].split("/"))
                if os.path.isfile(path):
                    return [path]
        return None
    for row in _browsers():
        for name in row["bins"]:
            found = shutil.which(name)
            if found:
                return [found]
    return None


def _spawn(argv: list[str]) -> subprocess.Popen:
    # New session and no inherited stdio: Chrome keeps running after the widget exits.
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(argv, **kwargs)


def _start_chrome() -> str | None:
    argv = _chrome_launch_command()
    if not argv:
        return _browser_missing()
    try:
        proc = _spawn(argv)
    except OSError:
        return _browser_missing()
    if os.path.basename(argv[0]) != "open":
        return None
    # open returns once it has handed off. A non-zero exit means the browser never started.
    try:
        code = proc.wait(timeout=PORT_WAIT_S)
    except subprocess.TimeoutExpired:
        return _browser_missing()
    if code != 0:
        return _browser_missing()
    return None


def _wait_for_live_port() -> str | None:
    deadline = time.monotonic() + PORT_WAIT_S
    while True:
        found = _live_port_url()
        if found:
            return found
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def _listening_urls() -> list:
    """Where Chrome listens on this machine, from the system and not from a file in Chrome's own folder: macOS
    keeps other apps out of that folder. Chrome takes the socket without the id that the port file holds."""
    try:
        out = subprocess.run(["lsof", "-nP", "-a", "-iTCP", "-sTCP:LISTEN",
                              *[arg for row in BROWSERS for name in row["procs"] for arg in ("-c", name)], "-Fn"],
                             capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [f"ws://127.0.0.1:{line.rsplit(':', 1)[1]}/devtools/browser"
            for line in out.splitlines() if line.startswith("n127.0.0.1:")]


# One attach for the life of the process: a new DevTools websocket asks Chrome for Allow again, so
# every tool call re-attaching would pop the consent dialog again. _shared_call reconnects a dead socket.
_attached: Cdp | None = None
_attached_lock = threading.Lock()


def attach(port: int = 9222, port_file: str | None = None) -> Cdp:
    """The user's Chrome. Starts the normal one when no Chrome process is running."""
    global _attached
    with _attached_lock:
        if _attached is not None:
            try:
                _attached.call("Target.getTargets")  # probe: a dead socket is re-attached once
                return _attached
            except (OSError, RuntimeError, TimeoutError):
                _attached = None
        _attached = _attach_fresh(port, port_file)
        return _attached


def _daemon_candidate(port: int = 9222, port_file: str | None = None) -> bool:
    """A listening Chrome to hand to the daemon. Without one the daemon would only die, so a direct
    connect (which may start Chrome) is the only route."""
    if port_file:
        try:
            with open(port_file, encoding="utf-8") as fh:
                port_of = urlparse(websocket_from_port_file(fh.read())).port
        except (OSError, ValueError):
            port_of = None
        if port_of and _port_accepts(port_of):
            return True
    return _live_port_url() is not None or bool(_listening_urls()) or devtools_version(port) is not None


def _ensure_daemon(port: int = 9222, port_file: str | None = None) -> bool:
    """Spawn the persistent daemon that holds one approved socket. Returns True when spawned; the caller
    waits for it instead of opening a second socket (a second socket is a second Allow popup)."""
    if not hasattr(socket, "AF_UNIX") or _daemon_call() is not None:
        return False  # a socket file alone is not enough: a stale one must respawn the daemon
    if not _daemon_candidate(port, port_file):
        return False
    # Spawn unconditionally: the daemon itself exits if a socket is already serving, so races are safe.
    try:
        subprocess.Popen(
            [sys.executable, "-m", "harness.browser_daemon"],
            start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return True
    except OSError:
        return False


def _attach_fresh(port: int = 9222, port_file: str | None = None) -> Cdp:
    spawned = _ensure_daemon(port, port_file)
    if spawned:
        # The daemon is blocked on Chrome's Allow popup; wait for it instead of opening a second socket.
        deadline = time.time() + CONSENT_WAIT_S
        while time.time() < deadline:
            if (shared := _daemon_call()) is not None:
                return Cdp(shared)
            time.sleep(0.2)
    if (shared := _daemon_call()) is not None:
        return Cdp(shared)
    try:
        return _connect(port, port_file)
    except ConnectionError:
        if port_file is not None:
            raise
        # Already open with debugging off: starting it again would only open a second window.
        if _chrome_running():
            raise ConnectionError(_debugging_off()) from None
    missing = _start_chrome()
    if missing:
        raise ConnectionError(missing)
    if _wait_for_live_port() is None:
        raise ConnectionError(_started_silent())
    return _connect(port, port_file)


def _connect(port: int = 9222, port_file: str | None = None) -> Cdp:
    return Cdp(_shared_call(_resolve_url(port, port_file)))


def _resolve_url(port: int = 9222, port_file: str | None = None) -> str:
    """The browser socket for the Chrome that is already showing the consent dialog's result.

    The port file is tried first. Chrome's built-in debugging toggle answers /json/version with 404
    and puts the real socket path in that file. A stale port file is skipped.
    """
    version = devtools_version(port)
    from_file = None
    if port_file:
        try:
            with open(port_file, encoding="utf-8") as fh:
                from_file = websocket_from_port_file(fh.read())
        except (OSError, ValueError):
            from_file = None
    else:
        from_file = _port_file_url()
    urls = [*_shared, from_file, *([version["webSocketDebuggerUrl"]] if version else []), *_listening_urls()]
    refused = set()  # ports where Chrome answered the connection itself: no other path there will ask less
    for url in filter(None, urls):
        port_of = (urlparse(url).hostname, urlparse(url).port)
        if port_of in refused:
            continue
        with _shared_lock:
            try:
                _shared.get(url) or _shared.setdefault(url, WebSocketCdp(url))
            except NotABrowser:
                continue  # an answer that is not Chrome's debugging socket: the next address may be
            except OSError:
                # Closed or silent after the Allow popup: it was declined, or it is still open. Asking again at
                # another address of the same Chrome would only show the popup twice.
                refused.add(port_of)
                continue
        return url
    raise ConnectionError(
        "Chrome is not listening on 127.0.0.1:%s. Turn on remote debugging in "
        "chrome://inspect and choose Allow." % port)


_shared: dict = {}
_shared_lock = threading.Lock()


def _daemon_socket() -> str:
    """Where the browser-use daemon listens (POSIX; elsewhere it needs a port file and a token, and we make our own)."""
    isolated = os.environ.get("BH_RUNTIME_DIR")
    runtime = isolated or os.path.join(os.path.expanduser("~"), ".config/browser-harness/runtime")
    return os.path.join(runtime, "bu.sock" if isolated else f"bu-{os.environ.get('BU_NAME') or 'default'}.sock")


def _daemon_request(request: dict, timeout: float) -> dict:
    """One JSON line to the daemon, one back."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(_daemon_socket())
        sock.sendall((json.dumps(request) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = sock.recv(1 << 16)
            if not chunk:
                break
            data += chunk
        return json.loads(data or b"{}")
    finally:
        sock.close()


def _daemon_call():
    """A call through the daemon that already holds an approved connection, or None when there is none."""
    if not hasattr(socket, "AF_UNIX") or not os.path.exists(_daemon_socket()):
        return None
    try:
        if _daemon_request({"meta": "ping"}, 1.0).get("pong") is not True:
            return None
    except (OSError, ValueError, AttributeError):
        return None

    def call(method, params=None, session_id=None):
        answer = _daemon_request({"method": method, "params": params or {}, "session_id": session_id}, 30)
        if "error" in answer:
            raise RuntimeError(str(answer["error"]))
        return answer.get("result") or {}
    return call


class NotABrowser(ConnectionError):
    """The address answered, but not as Chrome's debugging socket (a 403, a 404)."""


def _shared_call(url: str):
    """One socket for the life of the process: Chrome asks the user to Allow for every new connection."""
    def call(method, params=None, session_id=None):
        with _shared_lock:
            known = _shared.get(url)
            fresh = known is None
            try:
                if fresh:
                    known = _shared[url] = WebSocketCdp(url)
                return known.call(method, params, session_id)
            except TimeoutError:
                raise  # a slow answer is not a dead socket: a new one means a new Allow popup
            except (OSError, ConnectionError):
                # Close the dead socket before retrying, so the stale one is not left open.
                _shared.pop(url, None)
                try:
                    known.close()
                except AttributeError:
                    pass
                if fresh:
                    raise
                known = _shared[url] = WebSocketCdp(url)  # the old socket had died
                return known.call(method, params, session_id)
    return call


CONSENT_WAIT_S = 120


class WebSocketCdp:
    """A small DevTools websocket. One text frame per call."""

    def __init__(self, url: str, timeout: float = 5):
        parsed = urlparse(url)
        # Chrome holds the handshake until the user has answered its Allow popup.
        self.sock = socket.create_connection((parsed.hostname, parsed.port or 80), max(timeout, CONSENT_WAIT_S))
        key = base64.b64encode(os.urandom(16)).decode()
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        host = parsed.hostname if not parsed.port else f"{parsed.hostname}:{parsed.port}"
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode())
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake closed")
            raw += chunk
        head, self._pending = raw.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise NotABrowser(head.split(b"\r\n", 1)[0].decode(errors="replace"))
        self.sock.settimeout(timeout)
        self._id = 0

    def call(self, method: str, params: dict | None = None, session_id: str | None = None):
        self._id += 1
        payload = {"id": self._id, "method": method, "params": params or {}}
        if session_id:
            payload["sessionId"] = session_id
        self._send(json.dumps(payload).encode())
        while True:
            message = json.loads(self._recv())
            if message.get("id") != self._id:
                continue
            if "error" in message:
                raise RuntimeError(str((message["error"] or {}).get("message") or "cdp error"))
            return message.get("result") or {}

    def close(self):
        """Close the websocket socket; safe to call more than once."""
        try:
            self.sock.close()
        except OSError:
            pass

    def _send(self, data: bytes) -> None:
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(data)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", length)
        header += mask
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(data))
        self.sock.sendall(bytes(header) + masked)

    def _read(self, count: int) -> bytes:
        while len(self._pending) < count:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("socket closed")
            self._pending += chunk
        data, self._pending = self._pending[:count], self._pending[count:]
        return data

    def _recv(self) -> bytes:
        while True:
            header = self._read(2)
            opcode = header[0] & 0x0F
            length = header[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read(8))[0]
            if header[1] & 0x80:
                mask = self._read(4)
                data = bytes(byte ^ mask[index % 4] for index, byte in enumerate(self._read(length)))
            else:
                data = self._read(length)
            if opcode == 0x8:
                raise ConnectionError("websocket closed")
            if opcode == 0x1:
                return data
