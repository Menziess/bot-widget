"""Checkout fast-forward, the remembered variant, takeover, and the dev crash retry."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from botwidget import config, dev, pc_update, startup, supervisor


class FastForward(unittest.TestCase):
    """Should fast-forward only a clean checkout."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        subprocess.check_call(["git", "init"], cwd=self.dir, stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "config", "user.email", "t@example.com"], cwd=self.dir)
        subprocess.check_call(["git", "config", "user.name", "t"], cwd=self.dir)
        open(os.path.join(self.dir, "a.txt"), "w").close()
        subprocess.check_call(["git", "add", "a.txt"], cwd=self.dir)
        subprocess.check_call(["git", "commit", "-m", "a"], cwd=self.dir, stdout=subprocess.DEVNULL)
        bare = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, bare, True)
        subprocess.check_call(["git", "init", "--bare", bare], stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "remote", "add", "origin", bare], cwd=self.dir)
        subprocess.check_call(["git", "push", "-u", "origin", "HEAD:main"], cwd=self.dir, stdout=subprocess.DEVNULL)

    def test_a_dirty_tree_is_not_fast_forwarded(self):
        Path(os.path.join(self.dir, "a.txt")).write_text("dirty")
        before = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.dir, text=True)
        self.assertEqual(pc_update.fast_forward(self.dir), "dirty")
        after = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.dir, text=True)
        self.assertEqual(before, after)

    def test_a_clean_tree_fast_forwards(self):
        self.assertEqual(pc_update.fast_forward(self.dir), "updated")


class RestartPlan(unittest.TestCase):
    """Should restart only an existing idle dev pid."""

    def test_absent_busy_and_idle(self):
        self.assertEqual(pc_update.plan_restart("", False), "absent")
        self.assertEqual(pc_update.plan_restart("123", True), "busy")
        self.assertEqual(pc_update.plan_restart("123", False), "restart")


class Variant(unittest.TestCase):
    """Should keep the old launch command until a variant is remembered."""

    def test_no_variant_matches_launch_command_and_a_variant_uses_the_supervisor(self):
        self.assertIsNone(supervisor.remembered_variant())
        self.assertEqual(supervisor.login_command(), startup.launch_command())
        self.assertEqual(supervisor.selected_argv(), startup.launch_command())
        config.save_widget_config(variant="dev", local_command=["/usr/bin/true", "--dev"])
        self.assertEqual(supervisor.remembered_variant(), "dev")
        self.assertEqual(supervisor.selected_argv(), ["/usr/bin/true", "--dev"])
        self.assertEqual(supervisor.login_command()[-2:], ["botwidget.supervisor", "run"])
        config.save_widget_config(variant="installed", local_command=["/usr/bin/true", "--dev"])
        with mock.patch("botwidget.system.current.stable_app_command", return_value=["/opt/botwidget"]):
            self.assertEqual(supervisor.selected_argv(), ["/opt/botwidget"])


class LockAndTakeover(unittest.TestCase):
    """Should refuse a second supervisor and restore the variant after takeover."""

    def test_the_lock_refuses_a_second_holder(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        path = os.path.join(folder, "lock")
        first = supervisor.try_lock(path)
        self.assertIsNotNone(first)
        self.assertIsNone(supervisor.try_lock(path))
        first.close()

    def test_takeover_stops_runs_and_restores_on_exit_crash_and_timeout(self):
        events = []

        class Proc:
            def __init__(self, status):
                self.status = status

        def stop():
            events.append("stop")

        def spawn(cmd):
            events.append(("spawn", cmd))
            return Proc(spawn.status)

        def wait(proc, timeout):
            events.append(("wait", timeout))
            return proc.status

        def restore():
            events.append("restore")

        for status in ("exit", "crash", "timeout"):
            events.clear()
            spawn.status = status
            self.assertEqual(supervisor.takeover(["/bin/custom"], 5, stop=stop, spawn=spawn, wait=wait, restore=restore), status)
            self.assertEqual(events[0], "stop")
            self.assertEqual(events[1], ("spawn", ["/bin/custom"]))
            self.assertEqual(events[-1], "restore")

    def test_a_live_pid_without_procfs_is_still_running(self):
        self.assertFalse(supervisor.exited_from_probe(True, None))
        self.assertTrue(supervisor.exited_from_probe(False, None))
        self.assertTrue(supervisor.exited_from_probe(True, "Z"))
        self.assertFalse(supervisor.exited_from_probe(True, "S"))
        with mock.patch("builtins.open", side_effect=OSError):
            self.assertFalse(supervisor.pid_has_exited(os.getpid()))

    def test_main_takeover_stops_the_recorded_variant_before_the_command(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        sleeper = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: sleeper.poll() is None and sleeper.kill())
        pidfile = os.path.join(folder, "dev.pid")
        Path(pidfile).write_text(str(sleeper.pid))
        marker = os.path.join(folder, "ran")
        config.save_widget_config(variant="dev", local_command=[sys.executable, "-c", "pass"])
        env = {"BOTWIDGET_DEV_PID": pidfile, "TMPDIR": folder}
        # The command checks the pid itself. It must not call pid_has_exited, or a helper that
        # treats a missing /proc as dead would agree with itself on macOS.
        check = (
            "import os, pathlib, sys\n"
            "pid = int(sys.argv[1])\n"
            "dead = False\n"
            "if os.name == 'nt':\n"
            "    import ctypes\n"
            "    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)\n"
            "    if not handle:\n"
            "        dead = True\n"
            "    else:\n"
            "        code = ctypes.c_ulong()\n"
            "        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))\n"
            "        ctypes.windll.kernel32.CloseHandle(handle)\n"
            "        dead = bool(ok) and code.value != 259\n"
            "else:\n"
            "    try:\n"
            "        os.kill(pid, 0)\n"
            "    except OSError:\n"
            "        dead = True\n"
            "pathlib.Path(sys.argv[2]).write_text('dead' if dead else 'alive')\n"
        )
        with mock.patch.dict(os.environ, env):
            code = supervisor.main([
                "takeover", "--timeout", "5", "--cmd",
                sys.executable, "-c", check, str(sleeper.pid), marker,
            ])
        self.assertEqual(code, 0)
        self.assertEqual(Path(marker).read_text(), "dead")


class CrashRetry(unittest.TestCase):
    """Should retry a crash instead of waiting forever, and fast-forward before the retry."""

    def test_a_poke_reexecs_when_the_supervisor_code_changed(self):
        """Should replace the supervisor process when its own code changed, and only restart the child otherwise."""
        with mock.patch("os.execv") as execv:
            dev.poke_action(True)
        execv.assert_called_once_with(sys.executable, [sys.executable, *sys.argv])
        with mock.patch("os.execv") as execv:
            self.assertEqual(dev.poke_action(False), "child")
        execv.assert_not_called()

    def test_a_syntax_error_retries_and_a_handover_stops(self):
        self.assertEqual(dev.on_child_exit(1), "retry")
        self.assertEqual(dev.on_child_exit(dev.HANDOVER_EXIT), "stop")
        self.assertEqual(dev.on_child_exit(0), "stop", "Quit must not bring it back")
        self.assertLess(supervisor.retry_delay(0), supervisor.retry_delay(3))
        self.assertEqual(supervisor.retry_delay(20), 60.0)

    def test_prepare_retry_fast_forwards_a_clean_checkout(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        subprocess.check_call(["git", "init"], cwd=folder, stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "config", "user.email", "t@example.com"], cwd=folder)
        subprocess.check_call(["git", "config", "user.name", "t"], cwd=folder)
        open(os.path.join(folder, "a.txt"), "w").close()
        subprocess.check_call(["git", "add", "a.txt"], cwd=folder)
        subprocess.check_call(["git", "commit", "-m", "a"], cwd=folder, stdout=subprocess.DEVNULL)
        bare = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, bare, True)
        subprocess.check_call(["git", "init", "--bare", bare], stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "remote", "add", "origin", bare], cwd=folder)
        subprocess.check_call(["git", "push", "-u", "origin", "HEAD:main"], cwd=folder, stdout=subprocess.DEVNULL)
        pulled, delay = dev.prepare_retry(folder, 0)
        self.assertEqual(pulled, "updated")
        self.assertEqual(delay, 1.0)
        Path(os.path.join(folder, "a.txt")).write_text("x")
        self.assertEqual(dev.prepare_retry(folder, 1)[0], "dirty")


class LaunchScript(unittest.TestCase):
    """Should point the desktop entry at the launcher."""

    def test_install_script_and_launcher_read_the_variant(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        install = Path(os.path.join(root, "packaging", "install.sh")).read_text()
        launch = Path(os.path.join(root, "packaging", "botwidget-launch")).read_text()
        self.assertIn("botwidget-launch", install)
        self.assertIn("botwidget.supervisor launch", launch)
        unit = Path(os.path.join(root, "packaging", "systemd", "botwidget-update.service")).read_text()
        timer = Path(os.path.join(root, "packaging", "systemd", "botwidget-update.timer")).read_text()
        self.assertIn("botwidget-pc-update", unit)
        self.assertIn("OnUnitActiveSec", timer)


class BusyDev(unittest.TestCase):
    """Should let the dev loop publish the busy file the updater already reads."""

    def test_a_tool_marks_busy_and_the_updater_leaves_that_pid_alone(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        want = os.path.join(folder, "want")
        busy = os.path.join(folder, "busy")
        env = {"BOTWIDGET_DEV_WANT": want, "BOTWIDGET_DEV_BUSY": busy}
        from botwidget.acplink import AcpLink
        link = AcpLink("local")
        link._sending = True
        with mock.patch.dict(os.environ, env):
            link._updated(SimpleNamespace(kind="tool", text="looping on a tool", extra={}))
            child = mock.Mock()
            child.poll.return_value = None

            def nap(_seconds):
                raise SystemExit

            with mock.patch.object(dev, "snapshot", return_value={"a.py": 1}), \
                    mock.patch.object(dev, "start", return_value=child), \
                    mock.patch.object(dev, "ensure_single_instance"), \
                    mock.patch.object(dev.signal, "signal"), \
                    mock.patch.object(dev.time, "sleep", nap), \
                    mock.patch("builtins.print"), \
                    self.assertRaises(SystemExit):
                dev.run(poll=0)
            self.assertTrue(os.path.exists(busy), "the dev loop wrote the busy file")
            link._updated(SimpleNamespace(kind="thought", text="", extra={}))
            # A finished turn clears activity only on the turn path; drop the flag the same way.
            dev.note_tool(False)
            dev.publish_busy()
            self.assertFalse(os.path.exists(busy))

        # The shipped updater script: a busy pid is not signalled; an idle one is.
        checkout = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, checkout, True)
        subprocess.check_call(["git", "init"], cwd=checkout, stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "config", "user.email", "t@example.com"], cwd=checkout)
        subprocess.check_call(["git", "config", "user.name", "t"], cwd=checkout)
        open(os.path.join(checkout, "a.txt"), "w").close()
        subprocess.check_call(["git", "add", "a.txt"], cwd=checkout)
        subprocess.check_call(["git", "commit", "-m", "a"], cwd=checkout, stdout=subprocess.DEVNULL)
        bare = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, bare, True)
        subprocess.check_call(["git", "init", "--bare", bare], stdout=subprocess.DEVNULL)
        subprocess.check_call(["git", "remote", "add", "origin", bare], cwd=checkout)
        subprocess.check_call(["git", "push", "-u", "origin", "HEAD:main"], cwd=checkout, stdout=subprocess.DEVNULL)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        script = os.path.join(root, "scripts", "botwidget-pc-update")
        source = Path(script).read_text()
        self.assertIn("BOTWIDGET_DEV_BUSY", source)
        self.assertIn("plan == \"restart\"", source)
        # The shebang is not a Win32 program, and Git bash cannot cd to a Windows temp path.
        # This is the Python program the script runs, taken from the file.
        body = source.split("-c '\n", 1)[1].split("\n'", 1)[0]
        idle = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: idle.poll() is None and idle.kill())
        pidfile = os.path.join(folder, "pid")
        Path(pidfile).write_text(str(idle.pid))
        open(busy, "w").close()
        run_env = os.environ.copy()
        run_env.update({
            "PYTHONPATH": root,
            "BOTWIDGET_CHECKOUT": checkout,
            "BOTWIDGET_DEV_PID": pidfile,
            "BOTWIDGET_DEV_BUSY": busy,
        })
        done = subprocess.run([sys.executable, "-c", body, checkout, pidfile, busy], env=run_env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("busy", done.stdout)
        self.assertIsNone(idle.poll(), "a busy dev pid is not restarted")
        os.remove(busy)
        done = subprocess.run([sys.executable, "-c", body, checkout, pidfile, busy], env=run_env, capture_output=True, text=True)
        self.assertIn("restart", done.stdout)
        self.assertIsNotNone(idle.poll(), "an idle dev pid gets the restart signal")


class RestartWaitsForTheTurn(unittest.TestCase):
    def test_a_changed_file_restarts_the_widget_only_when_no_turn_is_running(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        want, busy = os.path.join(folder, "want"), os.path.join(folder, "busy")
        env = {"BOTWIDGET_DEV_WANT": want, "BOTWIDGET_DEV_BUSY": busy}
        started = []
        child = mock.Mock(pid=os.getpid())
        child.poll.return_value = None
        steps = iter([True, False])

        def nap(_seconds):
            try:
                busy_now = next(steps)
            except StopIteration:
                raise SystemExit from None
            dev.note_tool(busy_now)

        snapshots = iter([{"a.py": 1}] + [{"a.py": 2}] * 10)
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(dev, "snapshot", lambda *_: next(snapshots)), \
                mock.patch.object(dev, "start", lambda *_: started.append(1) or child), \
                mock.patch.object(dev, "stop"), mock.patch.object(dev, "ensure_single_instance"), \
                mock.patch.object(dev.signal, "signal"), mock.patch.object(dev.time, "sleep", nap), \
                mock.patch("builtins.print"), self.assertRaises(SystemExit):
            dev.run(poll=0)
        self.assertEqual(len(started), 2, "the first start, and one restart once the turn ended: none while it ran")

    def test_a_flag_left_by_a_crashed_widget_stops_holding_after_a_while(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        want, busy = os.path.join(folder, "want"), os.path.join(folder, "busy")
        with mock.patch.dict(os.environ, {"BOTWIDGET_DEV_WANT": want, "BOTWIDGET_DEV_BUSY": busy}):
            dev.note_tool(True)
            self.assertTrue(dev.turn_running(os.getpid()))
            self.assertFalse(dev.turn_running(os.getpid() + 1), "another process's flag holds nothing")
            old = os.stat(want).st_mtime - dev.BUSY_STALE_S - 5
            os.utime(want, (old, old))
            self.assertFalse(dev.turn_running(os.getpid()))
