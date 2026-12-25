"""The fixture browser returns the title of a local page.

The same module's DevTools calls are driven through a scripted socket, so a
missing Chrome still proves list, switch, navigation, read, screenshot, click
and in-page fetch.
"""

import json
import os
import tempfile
import time
import unittest

from harness.browser_local import Cdp, read_page, redact, websocket_from_port_file


class FixturePage(unittest.TestCase):
    """Should read a title from a file and not from the network."""

    def test_a_fixture_page_returns_its_title(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        path = os.path.join(folder, "page.html")
        with open(path, "w") as fh:
            fh.write("<html><head><title>Offline title</title></head></html>")
        page = read_page(path)
        self.assertEqual(page["title"], "Offline title")
        self.assertEqual(page["transport"], "fixture")


class Scripted:
    """Records DevTools calls and returns the next queued result."""

    def __init__(self, replies):
        self.calls = []
        self.replies = list(replies)

    def __call__(self, method, params, session_id):
        self.calls.append((method, params, session_id))
        return self.replies.pop(0) if self.replies else {}


class DirectCdp(unittest.TestCase):
    """Should drive the shipped Cdp methods, including the rule that a window is never opened."""

    def setUp(self):
        from unittest import mock

        from harness import browser_local
        browser_local._shared.clear()
        browser_local._attached = None
        patcher = mock.patch.object(browser_local, "_ensure_daemon", lambda *a, **k: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: (browser_local._shared.clear(), setattr(browser_local, '_attached', None)))

    def test_list_and_switch_reuse_tabs(self):
        socket = Scripted([{"targetInfos": [
            {"targetId": "a", "type": "page", "title": "One", "url": "https://one.example"},
            {"targetId": "b", "type": "page", "title": "Two", "url": "https://two.example"},
            {"targetId": "w", "type": "worker", "title": "", "url": ""},
        ]}])
        browser = Cdp(socket)
        self.assertEqual([tab["id"] for tab in browser.list_tabs()], ["a", "b"])
        browser.switch_tab("b")
        self.assertEqual(socket.calls[1][0], "Target.activateTarget")
        self.assertNotIn("Target.createTarget", [call[0] for call in socket.calls])

    def test_a_new_tab_is_not_a_new_window(self):
        socket = Scripted([{"targetId": "fresh"}])
        tab = Cdp(socket).open_tab("https://example.test")
        method, params, _session = socket.calls[0]
        self.assertEqual(tab, "fresh")
        self.assertEqual(method, "Target.createTarget")
        self.assertEqual(params["newWindow"], False)
        self.assertEqual(params["url"], "https://example.test")

    def test_goto_waits_until_the_document_has_loaded(self):
        socket = Scripted([
            {"frameId": "f"},
            {"result": {"value": "interactive"}},
            {"result": {"value": "complete"}},
        ])
        Cdp(socket).goto_url("https://example.test/next")
        self.assertEqual(socket.calls[0][0], "Page.navigate")
        self.assertEqual(socket.calls[0][1]["url"], "https://example.test/next")
        states = [call[1]["expression"] for call in socket.calls if call[0] == "Runtime.evaluate"]
        self.assertEqual(states, ["document.readyState", "document.readyState"])

    def test_console_errors_reload_with_a_hook_and_report_what_it_catches(self):
        import json
        socket = Scripted([
            {},  # Page.enable (required, or the hook never runs in a flattened session)
            {},  # Page.addScriptToEvaluateOnNewDocument
            {},  # Page.reload
            {"result": {"value": "complete"}},  # wait_for_load
            {"result": {"value": json.dumps([
                {"kind": "error", "message": "SyntaxError: Invalid regular expression", "line": 348, "column": 9},
                {"kind": "console", "message": "boom"},
            ])}},
        ])
        errors = Cdp(socket).console_errors()
        methods = [call[0] for call in socket.calls]
        self.assertEqual(methods[:3], ["Page.enable", "Page.addScriptToEvaluateOnNewDocument", "Page.reload"])
        self.assertIn("window.onerror", socket.calls[1][1]["source"])
        self.assertIn("error: SyntaxError: Invalid regular expression (line 348, column 9)", errors)
        self.assertIn("console: boom", errors)

    def test_measure_reports_rect_viewport_and_centre(self):
        socket = Scripted([{"result": {"value": {"left": 640, "top": 341, "width": 320, "height": 139,
            "viewport": [1920, 961], "centre": [800, 411]}}}])
        measured = Cdp(socket).measure("#tip")
        self.assertIn("querySelector", socket.calls[0][1]["expression"])
        self.assertIn('"centre": [800, 411]', measured)
        self.assertIn('"viewport": [1920, 961]', measured)

    def test_measure_reports_no_match(self):
        socket = Scripted([{"result": {"value": {"missing": True}}}])
        self.assertIn("no element matches", Cdp(socket).measure("#nope"))

    def test_read_text_uses_inner_text(self):
        socket = Scripted([{"result": {"value": "Hello page"}}])
        self.assertEqual(Cdp(socket).read_text(), "Hello page")
        self.assertIn("document.body.innerText", socket.calls[0][1]["expression"])

    def test_screenshot_does_not_activate_the_tab(self):
        socket = Scripted([{"data": "abc"}])
        self.assertEqual(Cdp(socket).screenshot(), "abc")
        self.assertEqual([call[0] for call in socket.calls], ["Page.captureScreenshot"])

    def test_click_uses_element_click_on_the_visible_text(self):
        socket = Scripted([{"result": {"value": True}}])
        self.assertTrue(Cdp(socket).click_text("Save"))
        expression = socket.calls[0][1]["expression"]
        self.assertIn("element.click()", expression)
        self.assertIn("Save", expression)
        self.assertNotIn("Input.dispatchMouseEvent", expression)

    def test_page_fetch_keeps_the_session_and_hides_tokens(self):
        body = '{"access_token":"super-secret-token"} Authorization: Bearer super-secret-token'
        socket = Scripted([{"result": {"value": {"status": 200, "body": body}}}])
        fetched = Cdp(socket).page_fetch("https://example.test/me")
        expression = socket.calls[0][1]["expression"]
        self.assertIn("fetch(", expression)
        self.assertIn("credentials", expression)
        self.assertTrue(socket.calls[0][1]["awaitPromise"])
        self.assertEqual(fetched["status"], 200)
        self.assertNotIn("super-secret-token", fetched["body"])
        self.assertIn("[redacted]", fetched["body"])
        self.assertNotIn("super-secret-token", redact(body))

    def test_a_fake_devtools_port_file_is_the_socket(self):
        import tempfile
        from unittest import mock

        from harness import browser_local

        class Socket:
            urls = []

            def __init__(self, url):
                Socket.urls.append(url)

            def call(self, method, params=None, session_id=None):
                return {"targetInfos": []}

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "DevToolsActivePort")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("9333\n/devtools/browser/fixture\n")
            browser_local._shared.clear()
            with mock.patch.object(browser_local, "WebSocketCdp", Socket), \
                    mock.patch.object(browser_local, "devtools_version", return_value=None), \
                    mock.patch.object(browser_local.subprocess, "run", return_value=mock.Mock(stdout="")):
                browser_local.attach(port_file=path).list_tabs()
            browser_local._shared.clear()
        self.assertEqual(Socket.urls, ["ws://127.0.0.1:9333/devtools/browser/fixture"])

    def test_the_port_file_is_the_browser_socket_when_json_version_is_closed(self):
        url = websocket_from_port_file("9222\n/devtools/browser/abc\n")
        self.assertEqual(url, "ws://127.0.0.1:9222/devtools/browser/abc")

    def test_one_connection_serves_every_call_and_a_dead_one_is_replaced(self):
        from unittest import mock

        from harness import browser_local

        class Socket:
            made = []

            def __init__(self, url):
                self.dead = False
                Socket.made.append(self)

            def call(self, method, params=None, session_id=None):
                if self.dead:
                    raise ConnectionError("socket closed")
                return {"ok": method}

        browser_local._shared.clear()
        with mock.patch.object(browser_local, "WebSocketCdp", Socket):
            call = browser_local._shared_call("ws://x")
            call("a"), browser_local._shared_call("ws://x")("b")
            self.assertEqual(len(Socket.made), 1, "Chrome asks the user for every new connection")
            Socket.made[0].dead = True
            self.assertEqual(call("c"), {"ok": "c"})
        self.assertEqual(len(Socket.made), 2)
        browser_local._shared.clear()

    def test_chrome_is_found_from_the_system_when_its_own_folder_is_off_limits(self):
        from unittest import mock

        from harness import browser_local

        class Socket:
            def __init__(self, url):
                if "1111" in url:
                    raise browser_local.NotABrowser("HTTP/1.1 403 Forbidden")
                self.url = url

            def call(self, method, params=None, session_id=None):
                return {"targetInfos": [{"targetId": "t", "type": "page", "title": self.url, "url": "u"}]}

        listing = mock.Mock(stdout="p1\nn127.0.0.1:1111\nn*:5000\nn127.0.0.1:2222\n")
        browser_local._shared.clear()
        with mock.patch.object(browser_local.subprocess, "run", return_value=listing), \
                mock.patch.object(browser_local, "devtools_version", return_value=None), \
                mock.patch.object(browser_local, "WebSocketCdp", Socket), \
                mock.patch("builtins.open", side_effect=PermissionError("Operation not permitted")):
            tabs = browser_local.attach().list_tabs()
        browser_local._shared.clear()
        self.assertEqual(tabs[0]["title"], "ws://127.0.0.1:2222/devtools/browser")


class OneAllowPopup(unittest.TestCase):
    def setUp(self):
        from unittest import mock

        from harness import browser_local
        self.module = browser_local
        browser_local._shared.clear()
        browser_local._attached = None
        patcher = mock.patch.object(browser_local, "_ensure_daemon", lambda *a, **k: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: (browser_local._shared.clear(), setattr(browser_local, '_attached', None)))

    def test_a_declined_connection_is_not_tried_again_at_another_address_of_the_same_chrome(self):
        from unittest import mock
        tried = []

        class Socket:
            def __init__(self, url):
                tried.append(url)
                raise ConnectionError("websocket handshake closed")

        with mock.patch.object(self.module, "WebSocketCdp", Socket), \
                mock.patch.object(self.module, "devtools_version", return_value=None), \
                mock.patch.object(self.module, "_port_file_url", return_value="ws://127.0.0.1:5555/devtools/browser/abc"), \
                mock.patch.object(self.module, "_listening_urls", return_value=["ws://127.0.0.1:5555/devtools/browser"]), \
                mock.patch.object(self.module, "_chrome_running", return_value=True), \
                mock.patch.object(self.module.subprocess, "Popen", side_effect=AssertionError("launched")):
            with self.assertRaises(ConnectionError):
                self.module.attach()
        self.assertEqual(tried, ["ws://127.0.0.1:5555/devtools/browser/abc"])

    def test_attach_twice_makes_one_socket(self):
        from unittest import mock
        made = []
        class Socket:
            def __init__(self, url):
                made.append(url)
            def call(self, method, params=None, session_id=None):
                return {"targetInfos": []}
        with mock.patch.object(self.module, "WebSocketCdp", Socket), \
                mock.patch.object(self.module, "devtools_version", return_value={"webSocketDebuggerUrl": "ws://x/y"}), \
                mock.patch.object(self.module, "_port_file_url", return_value=None), \
                mock.patch.object(self.module, "_listening_urls", return_value=[]):
            self.module.attach().list_tabs()
            self.module.attach().list_tabs()
        self.assertEqual(made, ["ws://x/y"])

    def test_a_slow_answer_keeps_the_connection(self):
        from unittest import mock
        made = []

        class Socket:
            def __init__(self, url):
                made.append(self)

            def call(self, method, params=None, session_id=None):
                raise TimeoutError("timed out")

        with mock.patch.object(self.module, "WebSocketCdp", Socket):
            call = self.module._shared_call("ws://x")
            with self.assertRaises(TimeoutError):
                call("a")
            with self.assertRaises(TimeoutError):
                call("b")
        self.assertEqual(len(made), 1)


@unittest.skipIf(os.name == "nt", "the daemon is an AF_UNIX socket on POSIX")
class DeadSocketRetry(unittest.TestCase):
    """A dead socket is closed, then a fresh one is made and the call succeeds."""

    def test_shared_call_closes_dead_socket_before_retry(self):
        from unittest import mock

        made = []

        class Socket:
            def __init__(self, url):
                self.closed = False
                made.append(self)

            def call(self, method, params=None, session_id=None):
                if len(made) == 1:
                    raise ConnectionError("socket closed")
                return {"targetInfos": []}

            def close(self):
                self.closed = True

        module = __import__("harness.browser_local", fromlist=["_shared"])
        module._shared.clear()
        with mock.patch.object(module, "WebSocketCdp", Socket):
            module._shared["ws://x"] = Socket("ws://x")  # already-cached, dead socket
            call = module._shared_call("ws://x")
            self.assertEqual(call("Target.getTargets"), {"targetInfos": []})
        self.assertEqual(len(made), 2)
        self.assertTrue(made[0].closed)
        self.assertFalse(made[1].closed)

    def test_daemon_call_closes_dead_socket_before_retry(self):
        import threading

        from harness import browser_daemon, browser_local

        made = []

        class Socket:
            def __init__(self, url):
                self.closed = False
                made.append(self)

            def call(self, method, params=None, session_id=None):
                if len(made) == 1:
                    raise ConnectionError("socket closed")
                return {"targetInfos": []}

            def close(self):
                self.closed = True

        holder = browser_daemon.SocketHolder.__new__(browser_daemon.SocketHolder)
        holder.lock = threading.Lock()
        holder.url = "ws://x"
        holder.sock = Socket("ws://x")
        holder.last_activity = 0.0
        with __import__("unittest.mock", fromlist=["patch"]).patch.object(
            browser_local, "WebSocketCdp", lambda url: Socket(url)):
            self.assertEqual(holder.call("Target.getTargets"), {"targetInfos": []})
        self.assertTrue(made[0].closed)
        self.assertEqual(len(made), 2)


@unittest.skipIf(os.name == "nt", "the daemon is an AF_UNIX socket on POSIX")
class DaemonProcess(unittest.TestCase):
    """The daemon holds one approved socket; later processes reuse it instead of asking Chrome again."""

    def test_daemon_holds_one_socket(self):
        import shutil
        import threading
        from unittest import mock

        from harness import browser_daemon, browser_local

        folder = tempfile.mkdtemp(dir="/tmp")
        made = []
        class Socket:
            def __init__(self, url):
                made.append(url)
            def call(self, method, params=None, session_id=None):
                return {"targetInfos": []}
        with mock.patch.dict(os.environ, {"BH_RUNTIME_DIR": folder}), \
             mock.patch.object(browser_local, "_resolve_url", return_value="ws://x/y"), \
             mock.patch.object(browser_local, "WebSocketCdp", Socket):
            thread = threading.Thread(target=browser_daemon.serve, daemon=True)
            thread.start()
            deadline = time.time() + 5
            while time.time() < deadline and not os.path.exists(os.path.join(folder, "bu.sock")):
                time.sleep(0.1)
            self.assertTrue(os.path.exists(os.path.join(folder, "bu.sock")))
            self.assertIsNotNone(browser_local._daemon_call())
            browser_local._daemon_call()("Target.getTargets")
            browser_local._daemon_call()("Target.getTargets")
        self.assertEqual(made, ["ws://x/y"])
        shutil.rmtree(folder, ignore_errors=True)


@unittest.skipIf(os.name == "nt", "the daemon is an AF_UNIX socket on POSIX")
class SharedDaemon(unittest.TestCase):
    """An approved connection that already exists is used before a new one is made, so Chrome asks once."""

    def setUp(self):
        import shutil
        import socket
        import tempfile
        import threading
        from unittest import mock

        from harness import browser_local
        self.module = browser_local
        self.folder = tempfile.mkdtemp(dir="/tmp")  # AF_UNIX paths are short
        self.addCleanup(shutil.rmtree, self.folder, True)
        patcher = mock.patch.object(browser_local, "_ensure_daemon", lambda *a, **k: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        patched = mock.patch.dict(os.environ, {"BH_RUNTIME_DIR": self.folder})
        patched.start()
        self.addCleanup(patched.stop)
        browser_local._shared.clear()
        self.addCleanup(browser_local._shared.clear)
        self.requests = []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(os.path.join(self.folder, "bu.sock"))
        self.server.listen(5)
        self.addCleanup(self.server.close)

        def serve():
            while True:
                try:
                    conn, _ = self.server.accept()
                except OSError:
                    return
                with conn:
                    request = json.loads(conn.makefile().readline())
                    self.requests.append(request)
                    if request.get("meta") == "ping":
                        reply = {"pong": True}
                    elif request.get("method") == "Target.getTargets":
                        reply = {"result": {"targetInfos": [{"targetId": "t1", "type": "page", "title": "One", "url": "u"}]}}
                    elif request.get("method") == "Target.attachToTarget":
                        reply = {"result": {"sessionId": "s1"}}
                    else:
                        reply = {"result": {}}
                    conn.sendall((json.dumps(reply) + "\n").encode())
        threading.Thread(target=serve, daemon=True).start()

    def test_the_daemon_is_used_and_no_connection_of_our_own_is_made(self):
        from unittest import mock
        with mock.patch.object(self.module, "WebSocketCdp") as own:
            tabs = self.module.attach().list_tabs()
        self.assertEqual(tabs, [{"id": "t1", "title": "One", "url": "u"}])
        own.assert_not_called()

    def test_a_tab_that_was_read_is_let_go(self):
        self.module.attach().use_tab("t1").release()
        methods = [request.get("method") for request in self.requests if request.get("method")]
        self.assertEqual(methods, ["Target.attachToTarget", "Target.detachFromTarget"])

    def test_without_a_daemon_the_connection_is_our_own(self):
        from unittest import mock
        os.remove(os.path.join(self.folder, "bu.sock"))
        made = []

        class Socket:
            def __init__(self, url):
                made.append(url)

            def call(self, method, params=None, session_id=None):
                return {"targetInfos": []}

        with mock.patch.object(self.module, "WebSocketCdp", Socket), \
                mock.patch.object(self.module, "devtools_version", return_value={"webSocketDebuggerUrl": "ws://x/y"}), \
                mock.patch.object(self.module, "_port_file_url", return_value=None), \
                mock.patch.object(self.module, "_listening_urls", return_value=[]):
            self.module.attach().list_tabs()
        self.assertEqual(made, ["ws://x/y"])
