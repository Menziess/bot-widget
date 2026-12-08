import os
import signal
import subprocess
import sys
import tempfile
import unittest

CODE = "from botwidget import lifecycle; lifecycle.LOG = %r; lifecycle.install('t'); %s"


class Lifecycle(unittest.TestCase):
    def run_child(self, body):
        log = os.path.join(tempfile.mkdtemp(), "life.log")
        proc = subprocess.run([sys.executable, "-c", CODE % (log, body)])
        return proc.returncode, open(log).read()

    def test_big_log_is_rotated(self):
        log = os.path.join(tempfile.mkdtemp(), "life.log")
        with open(log, "w") as f:
            f.write("x" * 300_000)
        subprocess.run([sys.executable, "-c", CODE % (log, "pass")], check=True)
        self.assertLess(os.path.getsize(log), 1000)
        self.assertEqual(os.path.getsize(log + ".1"), 300_000)

    def test_clean_exit_is_logged(self):
        code, text = self.run_child("pass")
        self.assertEqual(code, 0)
        self.assertIn("started", text)
        self.assertIn("exit", text)

    @unittest.skipIf(os.name == "nt", "no SIGHUP on Windows")
    def test_hangup_is_logged(self):
        code, text = self.run_child("import os, signal; os.kill(os.getpid(), signal.SIGHUP)")
        self.assertEqual(code, -signal.SIGHUP)
        self.assertIn("SIGHUP", text)
