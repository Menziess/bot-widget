"""Tests for scripts/harness_regression.py: mocked runner output, no live model."""

import importlib.util
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location(
    "harness_regression",
    os.path.join(os.path.dirname(__file__), "..", "scripts", "harness_regression.py"))
reg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reg)


def make_report(passed, total_ms=1000, n=10):
    tasks = [{"id": f"task{i}", "ok": i < passed, "total_ms": total_ms,
              "first_ms": 100, "input_tokens": 1000} for i in range(n)]
    return {"suite": "h2", "mode": "live", "model": {"model": "glimmer"},
            "tasks": tasks}


class TestAggregateAndEvaluate(unittest.TestCase):
    def test_aggregate_pools_five_runs_of_ten(self):
        stats = reg.aggregate_reports([make_report(9, 1000) for _ in range(5)])
        self.assertEqual((stats["reps"], stats["passed"], stats["total"]), (5, 45, 50))
        self.assertEqual(stats["pass_rate"], 0.9)
        self.assertEqual(stats["median_total_ms"], 1000)

    def test_pass_drop_below_baseline_alerts(self):
        alert, reasons = reg.evaluate(
            {"total": 50, "passed": 45, "pass_rate": 0.9, "median_total_ms": 1000}, reg.BASELINE)
        self.assertTrue(alert)
        self.assertIn("46/50", reasons[0])

    def test_baseline_score_does_not_alert(self):
        alert, _ = reg.evaluate(
            {"total": 50, "passed": 46, "pass_rate": 0.92, "median_total_ms": 1000}, reg.BASELINE)
        self.assertFalse(alert)

    def test_latency_regression_vs_previous_alerts(self):
        stats = {"total": 50, "passed": 46, "pass_rate": 0.92, "median_total_ms": 1300}
        self.assertFalse(reg.evaluate(stats, reg.BASELINE, previous={"median_total_ms": 1200})[0])
        self.assertTrue(reg.evaluate(stats, reg.BASELINE, previous={"median_total_ms": 1000})[0])

    def test_latency_regression_vs_baseline_median_alerts(self):
        stats = {"total": 50, "passed": 46, "pass_rate": 0.92, "median_total_ms": 1300}
        self.assertTrue(reg.evaluate(stats, {**reg.BASELINE, "median_total_ms": 1000})[0])


class TestShouldRun(unittest.TestCase):
    NOW = 1_700_000_000.0

    def test_first_run_and_new_sha_run(self):
        self.assertTrue(reg.should_run("a", {}, self.NOW))
        self.assertTrue(reg.should_run("b", {"last_sha": "a", "last_run_epoch": self.NOW}, self.NOW))

    def test_same_sha_recent_skips_weekly_runs(self):
        state = {"last_sha": "a", "last_run_epoch": self.NOW}
        self.assertFalse(reg.should_run("a", state, self.NOW + 86400))
        self.assertTrue(reg.should_run("a", state, self.NOW + reg.WEEK_SECONDS))
        self.assertTrue(reg.should_run("a", state, self.NOW, force=True))


class FakeRunner:
    """Writes a canned report to the --out path the script asks for."""

    def __init__(self, report):
        self.report, self.calls = report, []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps(self.report))
        return SimpleNamespace(returncode=0, stdout="", stderr="")


class TestRunRegression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))
        self.out = Path(self.tmp) / "benchmarks"

    def _run(self, runner, **kwargs):
        kwargs.setdefault("sha", "abc123")
        return reg.run_regression(self.out, runner=runner,
                                  now=datetime(2026, 12, 28, 12, 0, 0), **kwargs)

    def test_saves_summary_and_state_on_ok_run(self):
        runner = FakeRunner(make_report(9))  # 45/50 across five reps -> regression
        result = self._run(runner, reps=5)
        self.assertEqual(result["status"], "ran")
        self.assertTrue(result["alert"])  # 45 < 46 baseline
        self.assertEqual(len(runner.calls), 5)
        summary = json.loads(Path(result["json_path"]).read_text())
        self.assertEqual((summary["passed"], summary["total"], summary["sha"]), (45, 50, "abc123"))
        self.assertIn("45/50", Path(result["md_path"]).read_text())
        self.assertTrue((self.out / "harness-regression-latest.json").is_file())
        self.assertEqual(reg.load_state(self.out)["last_sha"], "abc123")

    def test_second_call_same_sha_skips_without_running(self):
        self._run(FakeRunner(make_report(10)), reps=1)
        runner = FakeRunner(make_report(0))
        self.assertEqual(self._run(runner, reps=1)["status"], "skipped")
        self.assertEqual(runner.calls, [])

    def test_wake_command_runs_only_on_regression(self):
        woken = []
        wake = lambda cmd, **kw: woken.append(cmd) or SimpleNamespace(returncode=0)
        self._run(FakeRunner(make_report(10)), reps=1, wake_command="wake",
                  wake_runner=wake)
        self.assertEqual(woken, [])
        self._run(FakeRunner(make_report(9)), reps=1, sha="def456",
                  wake_command="wake", wake_runner=wake)
        self.assertEqual(len(woken), 1)

    def test_failed_benchmark_does_not_update_state(self):
        def failing(cmd, **kwargs):
            return SimpleNamespace(returncode=1, stdout="", stderr="boom")
        result = self._run(failing, reps=1)
        self.assertEqual(result["status"], "error")
        self.assertEqual(reg.load_state(self.out), {})

    def test_render_markdown_shows_verdict(self):
        md = reg.render_markdown({"run_at": "2026-12-28T12:00:00", "sha": "x",
                                 "model": "glimmer", "reps": 5, "passed": 46,
                                 "total": 50, "pass_rate": 0.92,
                                 "median_total_ms": 1000, "median_first_ms": 100,
                                 "median_input_tokens": 1000, "alert": False,
                                 "reasons": [], "baseline": reg.BASELINE})
        self.assertIn("46/50", md)
        self.assertIn("**ok**", md)


if __name__ == "__main__":
    unittest.main()
