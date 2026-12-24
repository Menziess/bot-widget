"""When nothing is listening, start the user's normal Chrome. Never a second profile.

No test starts a real browser. Process checks, launch, and the DevTools socket are fakes.
A DevToolsActivePort whose port accepts nothing is not a live debugger.
"""

import os
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from harness import browser_local


def _plain(argv):
    for arg in argv:
        if "remote-debugging" in arg or "user-data-dir" in arg or "profile" in arg:
            raise AssertionError(argv)


def _serve(sock):
    def accept():
        while True:
            try:
                conn, _addr = sock.accept()
            except OSError:
                return
            conn.close()
    threading.Thread(target=accept, daemon=True).start()


class NormalChromeLaunch(unittest.TestCase):
    """Should start the normal Chrome only when no Chrome is running, then use its port file."""

    def setUp(self):
        browser_local._shared.clear()
        browser_local._attached = None
        self.addCleanup(browser_local._shared.clear)
        self.addCleanup(lambda: setattr(browser_local, "_attached", None))
        # Isolate from the real daemon socket and never spawn one in tests.
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"BH_RUNTIME_DIR": self._tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(browser_local, "_ensure_daemon", lambda *a, **k: False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_chrome_launches_and_connects_once_the_port_file_appears(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "DevToolsActivePort")
            server = socket.socket()
            self.addCleanup(server.close)
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            _serve(server)
            port = server.getsockname()[1]
            launched = []

            def popen(argv, **kwargs):
                launched.append((argv, kwargs))
                return mock.Mock()

            def sleep(_seconds):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(f"{port}\n/devtools/browser/appeared\n")

            class Socket:
                urls = []

                def __init__(self, url):
                    Socket.urls.append(url)

                def call(self, method, params=None, session_id=None):
                    return {"targetInfos": [{"targetId": "t", "type": "page", "title": "Tab", "url": "u"}]}

            with mock.patch.object(browser_local, "_chrome_running", return_value=False), \
                    mock.patch.object(browser_local, "devtools_version", return_value=None), \
                    mock.patch.object(browser_local, "_listening_urls", return_value=[]), \
                    mock.patch.object(browser_local, "_profile_port_files", return_value=(path,)), \
                    mock.patch.object(browser_local, "_chrome_launch_command", return_value=["/usr/bin/google-chrome"]), \
                    mock.patch.object(browser_local.subprocess, "Popen", popen), \
                    mock.patch.object(browser_local.time, "sleep", sleep), \
                    mock.patch.object(browser_local, "WebSocketCdp", Socket):
                tabs = browser_local.attach().list_tabs()
        self.assertEqual(tabs, [{"id": "t", "title": "Tab", "url": "u"}])
        self.assertEqual(Socket.urls, [f"ws://127.0.0.1:{port}/devtools/browser/appeared"])
        self.assertEqual(len(launched), 1)
        argv, kwargs = launched[0]
        self.assertEqual(argv, ["/usr/bin/google-chrome"])
        _plain(argv)
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(kwargs["stderr"], subprocess.DEVNULL)
        if os.name == "nt":
            self.assertEqual(kwargs["creationflags"], 0x00000008 | 0x00000200)
        else:
            self.assertTrue(kwargs["start_new_session"])

    def test_no_chrome_and_a_port_that_never_appears_says_debugging_did_not_come_up(self):
        clock = {"t": 0.0}

        def monotonic():
            return clock["t"]

        def sleep(seconds):
            clock["t"] += seconds
            if clock["t"] > 2:
                raise AssertionError("the wait ignored PORT_WAIT_S")

        with mock.patch.object(browser_local, "PORT_WAIT_S", 0.4), \
                mock.patch.object(browser_local, "_chrome_running", return_value=False), \
                mock.patch.object(browser_local, "devtools_version", return_value=None), \
                mock.patch.object(browser_local, "_listening_urls", return_value=[]), \
                mock.patch.object(browser_local, "_profile_port_files", return_value=()), \
                mock.patch.object(browser_local, "_chrome_launch_command", return_value=["/usr/bin/google-chrome"]), \
                mock.patch.object(browser_local.subprocess, "Popen", return_value=mock.Mock()) as popen, \
                mock.patch.object(browser_local.time, "monotonic", monotonic), \
                mock.patch.object(browser_local.time, "sleep", sleep):
            with self.assertRaises(ConnectionError) as caught:
                browser_local.attach()
        text = str(caught.exception)
        self.assertIn("was started", text)
        self.assertIn("chrome://inspect", text)
        self.assertIn("Allow", text)
        self.assertNotIn("could not be found", text)
        self.assertNotIn("remote debugging is off", text)
        popen.assert_called_once()
        _plain(popen.call_args.args[0])

    def test_chrome_running_with_debugging_off_hints_at_inspect_and_does_not_launch(self):
        with mock.patch.object(browser_local, "_chrome_running", return_value=True), \
                mock.patch.object(browser_local, "devtools_version", return_value=None), \
                mock.patch.object(browser_local, "_listening_urls", return_value=[]), \
                mock.patch.object(browser_local, "_profile_port_files", return_value=()), \
                mock.patch.object(browser_local.subprocess, "Popen", side_effect=AssertionError("launched")):
            with self.assertRaises(ConnectionError) as caught:
                browser_local.attach()
        text = str(caught.exception)
        self.assertIn("chrome://inspect", text)
        self.assertIn("Allow", text)
        self.assertIn("remote debugging is off", text)
        self.assertNotIn("was started", text)
        self.assertNotIn("could not be found", text)

    def test_chrome_running_with_debugging_on_connects_without_launching(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "DevToolsActivePort")
            server = socket.socket()
            self.addCleanup(server.close)
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            _serve(server)
            port = server.getsockname()[1]
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(f"{port}\n/devtools/browser/already\n")

            class Socket:
                urls = []

                def __init__(self, url):
                    Socket.urls.append(url)

                def call(self, method, params=None, session_id=None):
                    return {"targetInfos": [{"targetId": "t", "type": "page", "title": "Open", "url": "u"}]}

            with mock.patch.object(browser_local, "_chrome_running", return_value=True), \
                    mock.patch.object(browser_local, "devtools_version", return_value=None), \
                    mock.patch.object(browser_local, "_listening_urls", return_value=[]), \
                    mock.patch.object(browser_local, "_profile_port_files", return_value=(path,)), \
                    mock.patch.object(browser_local.subprocess, "Popen", side_effect=AssertionError("launched")), \
                    mock.patch.object(browser_local, "WebSocketCdp", Socket):
                tabs = browser_local.attach().list_tabs()
        self.assertEqual([tab["title"] for tab in tabs], ["Open"])
        self.assertEqual(Socket.urls, [f"ws://127.0.0.1:{port}/devtools/browser/already"])

    def test_a_stale_devtools_port_is_not_live(self):
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            dead = closed.getsockname()[1]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "DevToolsActivePort")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(f"{dead}\n/devtools/browser/stale\n")
            with mock.patch.object(browser_local, "_profile_port_files", return_value=(path,)):
                self.assertIsNone(browser_local._live_port_url())
                server = socket.socket()
                self.addCleanup(server.close)
                server.bind(("127.0.0.1", 0))
                server.listen(1)
                _serve(server)
                live = server.getsockname()[1]
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(f"{live}\n/devtools/browser/live\n")
                self.assertEqual(
                    browser_local._live_port_url(),
                    f"ws://127.0.0.1:{live}/devtools/browser/live",
                )

    def test_missing_chrome_is_not_the_inspect_hint(self):
        with mock.patch.object(browser_local, "_chrome_running", return_value=False), \
                mock.patch.object(browser_local, "devtools_version", return_value=None), \
                mock.patch.object(browser_local, "_listening_urls", return_value=[]), \
                mock.patch.object(browser_local, "_profile_port_files", return_value=()), \
                mock.patch.object(browser_local.sys, "platform", "linux"), \
                mock.patch.object(browser_local.os, "name", "posix"), \
                mock.patch.object(browser_local.shutil, "which", return_value=None), \
                mock.patch.object(browser_local.subprocess, "Popen", side_effect=AssertionError("launched")):
            with self.assertRaises(ConnectionError) as caught:
                browser_local.attach()
        text = str(caught.exception)
        self.assertIn("could not be found or failed to start", text)
        self.assertNotIn("chrome://inspect", text)

    def test_chrome_that_fails_to_start_is_not_the_inspect_hint(self):
        with mock.patch.object(browser_local, "_chrome_running", return_value=False), \
                mock.patch.object(browser_local, "devtools_version", return_value=None), \
                mock.patch.object(browser_local, "_listening_urls", return_value=[]), \
                mock.patch.object(browser_local, "_profile_port_files", return_value=()), \
                mock.patch.object(browser_local, "_chrome_launch_command", return_value=["/usr/bin/google-chrome"]), \
                mock.patch.object(browser_local.subprocess, "Popen", side_effect=OSError("nope")):
            with self.assertRaises(ConnectionError) as caught:
                browser_local.attach()
        text = str(caught.exception)
        self.assertIn("could not be found or failed to start", text)
        self.assertNotIn("chrome://inspect", text)


class ChromeLaunchCommand(unittest.TestCase):
    """Should name the normal Chrome for this OS, with no debugging port and no profile flag."""

    def setUp(self):
        browser_local._attached = None
        self.addCleanup(lambda: setattr(browser_local, "_attached", None))
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"BH_RUNTIME_DIR": self._tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(browser_local, "_ensure_daemon", lambda *a, **k: False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_linux_uses_the_first_name_on_path(self):
        def which(name):
            return "/usr/bin/" + name

        with mock.patch.object(browser_local.sys, "platform", "linux"), \
                mock.patch.object(browser_local.os, "name", "posix"), \
                mock.patch.object(browser_local.shutil, "which", which):
            argv = browser_local._chrome_launch_command()
        self.assertEqual(argv, ["/usr/bin/google-chrome"])
        _plain(argv)

    def test_linux_path_order_falls_through_to_chromium_browser(self):
        seen = []

        def which(name):
            seen.append(name)
            return "/usr/bin/chromium-browser" if name == "chromium-browser" else None

        with mock.patch.object(browser_local.sys, "platform", "linux"), \
                mock.patch.object(browser_local.os, "name", "posix"), \
                mock.patch.object(browser_local.shutil, "which", which):
            argv = browser_local._chrome_launch_command()
        self.assertEqual(seen, ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"])
        self.assertEqual(argv, ["/usr/bin/chromium-browser"])
        _plain(argv)

    def test_another_chromium_browser_is_started_when_it_is_the_one_installed_or_named(self):
        def which(name):
            return "/usr/bin/" + name if name == "brave-browser" else None

        with mock.patch.object(browser_local.sys, "platform", "linux"), \
                mock.patch.object(browser_local.os, "name", "posix"), \
                mock.patch.object(browser_local.shutil, "which", which):
            self.assertEqual(browser_local._chrome_launch_command(), ["/usr/bin/brave-browser"])
        with mock.patch.object(browser_local.sys, "platform", "linux"), \
                mock.patch.object(browser_local.os, "name", "posix"), \
                mock.patch.dict(os.environ, {"HARNESS_BROWSER": "Microsoft Edge"}), \
                mock.patch.object(browser_local.shutil, "which", lambda name: "/usr/bin/" + name):
            self.assertEqual(browser_local._chrome_launch_command(), ["/usr/bin/microsoft-edge"])

    def test_every_browser_on_the_list_has_a_port_file_and_a_process_name(self):
        files = "\n".join(browser_local._profile_port_files())
        for row in browser_local.BROWSERS:
            with self.subTest(browser=row["app"]):
                self.assertIn(row["data"].split("/")[-1], files)
                self.assertTrue(row["procs"])

    def test_macos_opens_the_app(self):
        with mock.patch.object(browser_local.sys, "platform", "darwin"):
            argv = browser_local._chrome_launch_command()
        self.assertEqual(argv, ["open", "-a", "Google Chrome"])
        _plain(argv)

    def test_windows_prefers_program_files_then_local_app_data(self):
        program = r"C:\Program Files"
        program_x86 = r"C:\Program Files (x86)"
        local = r"C:\Users\me\AppData\Local"
        env = {"PROGRAMFILES": program, "PROGRAMFILES(X86)": program_x86, "LOCALAPPDATA": local}
        expected = [
            os.path.join(program, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(program_x86, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"),
        ]
        seen = []

        def isfile(path):
            seen.append(path)
            return False

        with mock.patch.dict(os.environ, env), \
                mock.patch.object(browser_local.sys, "platform", "win32"), \
                mock.patch.object(browser_local.os, "name", "nt"), \
                mock.patch.object(browser_local.os.path, "isfile", isfile):
            self.assertIsNone(browser_local._chrome_launch_command())
        self.assertEqual(seen[:3], expected, "Chrome is tried first, in this order; the other Chromium browsers follow")

        def only_local(path):
            return path == expected[2]

        with mock.patch.dict(os.environ, env), \
                mock.patch.object(browser_local.sys, "platform", "win32"), \
                mock.patch.object(browser_local.os, "name", "nt"), \
                mock.patch.object(browser_local.os.path, "isfile", only_local):
            argv = browser_local._chrome_launch_command()
        self.assertEqual(argv, [expected[2]])
        _plain(argv)

    def test_macos_open_failure_is_not_the_inspect_hint(self):
        proc = mock.Mock()
        proc.wait.return_value = 1
        launched = []

        def popen(argv, **kwargs):
            launched.append((argv, kwargs))
            return proc

        with mock.patch.object(browser_local, "_chrome_running", return_value=False), \
                mock.patch.object(browser_local, "devtools_version", return_value=None), \
                mock.patch.object(browser_local, "_listening_urls", return_value=[]), \
                mock.patch.object(browser_local, "_profile_port_files", return_value=()), \
                mock.patch.object(browser_local.sys, "platform", "darwin"), \
                mock.patch.object(browser_local.os, "name", "posix"), \
                mock.patch.object(browser_local.subprocess, "Popen", popen):
            with self.assertRaises(ConnectionError) as caught:
                browser_local.attach()
        text = str(caught.exception)
        self.assertIn("could not be found or failed to start", text)
        self.assertNotIn("chrome://inspect", text)
        self.assertEqual(proc.wait.call_count, 1)
        argv, kwargs = launched[0]
        self.assertEqual(argv, ["open", "-a", "Google Chrome"])
        _plain(argv)
        self.assertTrue(kwargs["start_new_session"])
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
