import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from botwidget import config, remote


class FakeLink:
    def __init__(self):
        self.messages = []

    def send(self, text, wake=False):
        self.messages.append({"role": "user", "text": text, "wake": wake})
        return True, ""

    def chat(self):
        return {"messages": list(self.messages), "activity": "", "failed": "", "approvals": []}

    def active(self):
        return False

    def decide(self, request_id, accept, source, by):
        self.decided = (request_id, accept, source, by)
        return request_id == "r1"

    def note(self):
        return ""


class BusyLink(FakeLink):
    """A link with a turn running: a plain send is rejected, steering is taken."""

    def __init__(self):
        super().__init__()
        self.steered = []

    def send(self, text, wake=False):
        return False, "still answering the last message"

    def steer(self, text, wake=False):
        self.steered.append((text, wake))
        self.messages.append({"role": "user", "text": text, "wake": wake})
        return True, ""


class StoppedLink(BusyLink):
    def steer(self, text, wake=False):
        return False, "still answering the last message"


class PlainLink:
    """A non-ACP link: no steer, and send takes no wake flag."""

    def __init__(self):
        self.messages = []

    def send(self, text):
        self.messages.append({"role": "user", "text": text})
        return True, ""

    def chat(self):
        return {"messages": list(self.messages), "activity": "", "failed": "", "approvals": []}

    def active(self):
        return False

    def note(self):
        return ""


class FakeStopSignal:
    def __init__(self):
        self.emitted = 0

    def emit(self):
        self.emitted += 1


class FakeSignal:
    def __init__(self):
        self.emitted = []

    def emit(self, *args):
        self.emitted.append(args)


class RemoteTest(unittest.TestCase):
    def test_send_then_read_through_the_file_info(self):
        link = FakeLink()
        faces = SimpleNamespace(faces={"acp:x": SimpleNamespace(link=link)})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "i")):
            server = remote.serve(faces)
            try:
                listed = remote._call("")
                self.assertEqual(listed["bots"], ["acp:x"])
                self.assertEqual(listed["faces"], [{"id": "acp:x", "name": "acp:x"}])
                self.assertTrue(remote._call("send", {"bot": "acp:x", "text": "hi"})["ok"])
                self.assertEqual(remote._call("acp:x")["messages"][0]["text"], "hi")
                self.assertIn("error", remote._call("nope"))
                self.assertTrue(remote._call("decide", {"bot": "acp:x", "id": "r1", "accept": True, "by": "claude"})["ok"])
                self.assertEqual(link.decided, ("r1", True, "cli", "claude"))
                self.assertFalse(remote._call("decide", {"bot": "acp:x", "id": "r2", "accept": True, "by": "c"})["ok"])
            finally:
                server.shutdown()
                server.server_close()

    def test_a_wake_send_marks_the_message_as_a_wake(self):
        link = FakeLink()
        faces = SimpleNamespace(faces={"acp:x": SimpleNamespace(link=link)})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "i")):
            server = remote.serve(faces)
            try:
                self.assertTrue(remote._call("send", {"bot": "acp:x", "text": "hi", "wake": True})["ok"])
                self.assertTrue(link.messages[0]["wake"])
                self.assertTrue(remote._call("send", {"bot": "acp:x", "text": "hi"})["ok"])
                self.assertFalse(link.messages[1]["wake"])
            finally:
                server.shutdown()
                server.server_close()

    def test_a_post_while_a_turn_runs_steers_instead_of_409(self):
        link = BusyLink()
        faces = SimpleNamespace(faces={"acp:x": SimpleNamespace(link=link)})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "i")):
            server = remote.serve(faces)
            try:
                result = remote._call("send", {"bot": "acp:x", "text": "steer me", "wake": True})
                self.assertTrue(result["ok"], result)
                self.assertEqual(link.steered, [("steer me", True)])
                self.assertEqual(remote._call("acp:x")["messages"][0]["text"], "steer me")
            finally:
                server.shutdown()
                server.server_close()

    def test_a_post_to_a_stopped_agent_still_gets_409(self):
        link = StoppedLink()
        faces = SimpleNamespace(faces={"acp:x": SimpleNamespace(link=link)})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "i")):
            server = remote.serve(faces)
            try:
                result = remote._call("send", {"bot": "acp:x", "text": "too late"})
                self.assertFalse(result["ok"])
                self.assertIn("still answering", result["error"])
            finally:
                server.shutdown()
                server.server_close()

    def test_a_link_without_steer_falls_back_to_send(self):
        link = PlainLink()
        faces = SimpleNamespace(faces={"plain:x": SimpleNamespace(link=link)})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "i")):
            server = remote.serve(faces)
            try:
                self.assertTrue(remote._call("send", {"bot": "plain:x", "text": "hi", "wake": True})["ok"])
                self.assertEqual(link.messages[0]["text"], "hi")
            finally:
                server.shutdown()
                server.server_close()

    def test_send_with_images_stores_them_and_forwards_attached_local_files(self):
        """Should store each dashboard image as a local file and hand the bot `Attached local files:`, as the widget does."""
        import base64
        from pathlib import Path

        from botwidget import attachments

        png = "data:image/png;base64," + base64.b64encode(b"png-bytes").decode()
        link = FakeLink()
        faces = SimpleNamespace(faces={"acp:x": SimpleNamespace(link=link)})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "i")), \
                mock.patch.object(attachments, "TRANSFERS", Path(folder) / "transfers"):
            server = remote.serve(faces)
            try:
                self.assertTrue(remote._call("send", {"bot": "acp:x", "text": "look",
                                                      "images": [{"name": "pic.png", "mime": "image/png", "data": png},
                                                                 png]})["ok"])
                self.assertEqual(remote._call("acp:x")["messages"][0]["text"].splitlines()[0], "look")
                sent = link.messages[0]["text"]
                self.assertIn("Attached local files:", sent)
                for line in sent.splitlines():
                    if line.startswith("- "):
                        self.assertEqual(Path(line.split(":", 1)[1].strip()).read_bytes(), b"png-bytes")
                self.assertTrue(remote._call("send", {"bot": "acp:x", "text": "[afbeelding]",
                                                      "images": [{"name": "only.png", "data": png}]})["ok"])
                self.assertTrue(link.messages[1]["text"].startswith("[afbeelding]\n\nAttached local files:"))
            finally:
                server.shutdown()
                server.server_close()

    def test_send_rejects_bad_or_oversized_images_without_sending(self):
        """Should reject a bad mime, undecodable data and payloads over 5 MB, and send nothing."""
        import base64

        link = FakeLink()
        faces = SimpleNamespace(faces={"acp:x": SimpleNamespace(link=link)})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "i")):
            server = remote.serve(faces)
            try:
                for bad in ({"name": "x.html", "data": "data:text/html;base64,AAAA"},
                            {"name": "x.png", "data": "data:image/png;base64,!!!"},
                            {"name": "big.png", "data": "data:image/png;base64," +
                             base64.b64encode(b"0" * (5 * 1024 * 1024 + 1)).decode()}):
                    self.assertFalse(remote._call("send", {"bot": "acp:x", "text": "x", "images": [bad]})["ok"])
                self.assertEqual(link.messages, [])
            finally:
                server.shutdown()
                server.server_close()


    def test_menu_and_voice_reach_the_face_and_read_shows_the_bubble(self):
        link = FakeLink()
        menu, voice = FakeSignal(), FakeSignal()
        toggle = FakeSignal()
        face = SimpleNamespace(link=link, menu_command=menu, offer_voice=voice, voice_toggle=toggle,
                              bubble=SimpleNamespace(full_text="Yes, fast (142 MB)"), _voice_setup=True)
        faces = SimpleNamespace(faces={"acp:x": face})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "i")):
            server = remote.serve(faces)
            try:
                self.assertTrue(remote._call("menu", {"bot": "acp:x", "menu": "voice/base"})["ok"])
                self.assertEqual(menu.emitted, [("voice/base",)])
                self.assertTrue(remote._call("voice", {"bot": "acp:x", "voice": True})["ok"])
                self.assertEqual(voice.emitted, [()])
                self.assertTrue(remote._call("acp:x", {"voice_toggle": True})["ok"])
                self.assertEqual(toggle.emitted, [()])
                chat = remote._call("acp:x")
                self.assertEqual(chat["bubble"], "Yes, fast (142 MB)")
                self.assertTrue(chat["voice_setup"])
            finally:
                server.shutdown()
                server.server_close()

    def test_interrupt_stops_the_turn_through_the_cli(self):
        link = FakeLink()
        stop = FakeStopSignal()
        faces = SimpleNamespace(faces={"acp:x": SimpleNamespace(link=link, stop_turn=stop)})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "i")):
            server = remote.serve(faces)
            try:
                self.assertTrue(remote._call("interrupt", {"bot": "acp:x", "interrupt": True})["ok"])
                self.assertEqual(stop.emitted, 1)
            finally:
                server.shutdown()
                server.server_close()

    def test_remote_control_is_off_until_the_user_turns_it_on(self):
        with tempfile.TemporaryDirectory() as folder:
            old = config.CONFIG_PATH
            self.addCleanup(setattr, config, "CONFIG_PATH", old)
            config.CONFIG_PATH = os.path.join(folder, "widget.json")
            config._config_read[:] = [None, {}]
            self.assertFalse(config.remote_control())
            config.save_widget_config(remote_control=True)
            config._config_read[:] = [None, {}]
            self.assertTrue(config.remote_control())

    def test_the_commands_say_how_to_turn_it_on_when_nothing_answers(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "none")):
            with self.assertRaises(SystemExit) as stopped:
                remote._call("")
        self.assertIn("remote_control", str(stopped.exception))

    def test_try_call_does_not_exit_when_nothing_answers(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(remote, "INFO", os.path.join(folder, "none")):
            self.assertIsNone(remote.try_call(""))

    def test_the_command_list_is_the_registry(self):
        from botwidget.cli import USAGE
        for name in remote.COMMANDS:
            self.assertIn(name, USAGE)
        with open(os.path.join(os.path.dirname(remote.__file__), "qt_ui", "app.py")) as fh:
            source = fh.read()
        self.assertNotIn('["bots"]', source)
        self.assertIn("cli_exit", source)


class TaskRouting(unittest.TestCase):
    def test_cli_exit_routes_task_before_unknown_rejection(self):
        """Should run `task add` and `task list` through cli_exit, not reject `task` as unknown."""
        import io
        from contextlib import redirect_stdout

        from botwidget.cli import cli_exit

        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(cli_exit(["task", "add", "--title", "Fix", "--body", "g",
                                        "--state-dir", folder]), 0)
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli_exit(["task", "list", "--state-dir", folder]), 0)
            self.assertEqual(out.getvalue().strip(), "T-1 queued Fix")
            self.assertEqual(cli_exit(["nosuch"]), 2)

    def test_the_widget_entry_runs_task_before_qt(self):
        """Should exit through cli_exit on `task`, never creating a QApplication."""
        from botwidget.qt_ui import app as appmod

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(sys, "argv", ["botwidget", "task", "list", "--state-dir", folder]), \
                mock.patch.object(appmod, "QApplication") as application:
            with self.assertRaises(SystemExit) as stopped:
                appmod.main()
        self.assertEqual(stopped.exception.code, 0)
        application.assert_not_called()


class UnknownCommand(unittest.TestCase):
    def test_an_unknown_subcommand_exits_without_starting_a_widget(self):
        import subprocess
        import sys
        done = subprocess.run(
            [sys.executable, "-m", "botwidget", "nosuch"],
            capture_output=True, text=True, timeout=10,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("unknown command nosuch", done.stderr)
        from botwidget.cli import cli_exit
        self.assertEqual(cli_exit(["nosuch"]), 2)
        self.assertIsNone(cli_exit([]))
        self.assertIsNone(cli_exit(["--dev"]))

    def test_the_widget_entry_rejects_an_unknown_word_before_qt(self):
        from botwidget.qt_ui import app as appmod
        with mock.patch.object(sys, "argv", ["botwidget", "nosuch"]), \
                mock.patch.object(appmod, "QApplication") as application:
            with self.assertRaises(SystemExit) as stopped:
                appmod.main()
        self.assertEqual(stopped.exception.code, 2)
        application.assert_not_called()


if __name__ == "__main__":
    unittest.main()
