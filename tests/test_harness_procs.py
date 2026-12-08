"""Stopping a command stops what it started, whether the caller holds the Popen or only a pid."""

import os
import signal
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from harness.agent import procs
from harness.agent.procs import group_kwargs, stop


def start(marker: str) -> subprocess.Popen:
    return subprocess.Popen(f"(sleep 2; echo late > {marker}) & sleep 30", shell=True, **group_kwargs())


@unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
class Stop(unittest.TestCase):
    def setUp(self):
        self.marker = tempfile.mktemp(prefix="bw-procs-")
        self.addCleanup(lambda: os.path.exists(self.marker) and os.remove(self.marker))

    def check(self):
        time.sleep(2.5)
        self.assertFalse(os.path.exists(self.marker), "the child went with the shell")

    def test_a_popen_is_stopped_with_its_children(self):
        proc = start(self.marker)
        stop(proc)
        self.assertIsNotNone(proc.poll())
        self.check()

    def test_a_pid_alone_is_enough(self):
        proc = start(self.marker)
        stop(proc.pid)
        proc.wait(5)
        self.check()

    def test_a_process_that_is_gone_is_left_alone(self):
        proc = subprocess.Popen("true", shell=True, **group_kwargs())
        proc.wait(5)
        stop(proc)
        stop(proc.pid)


@unittest.skipIf(os.name == "nt", "the stand-in for taskkill is a process group")
class WindowsStop(unittest.TestCase):
    """The Windows branch stops the command and what it started. Linux runs that branch."""

    def setUp(self):
        self.marker = tempfile.mktemp(prefix="bw-procs-win-")
        self.addCleanup(lambda: os.path.exists(self.marker) and os.remove(self.marker))
        self.proc = start(self.marker)

        def reap():
            if self.proc.poll() is None:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(5)

        self.addCleanup(reap)

    def stop_as_windows(self, target):
        def tree(args, **kwargs):
            self.calls.append(args)
            os.killpg(int(args[args.index("/PID") + 1]), signal.SIGKILL)
            return subprocess.CompletedProcess(args, 0)

        self.calls = []
        with mock.patch.object(procs.os, "name", "nt"), mock.patch.object(procs.subprocess, "run", side_effect=tree):
            stop(target)

    def test_stopping_on_windows_kills_the_child_not_only_the_shell(self):
        self.stop_as_windows(self.proc)
        self.assertTrue(any("/T" in args for args in self.calls), "the tree, not only the shell")
        self.assertIsNotNone(self.proc.poll())
        time.sleep(2.5)
        self.assertFalse(os.path.exists(self.marker), "the child went with the shell")

    def test_a_pid_alone_is_enough_on_windows(self):
        self.stop_as_windows(self.proc.pid)
        self.assertTrue(any("/T" in args for args in self.calls))
        self.proc.wait(5)
        time.sleep(2.5)
        self.assertFalse(os.path.exists(self.marker), "the child went with the shell")
