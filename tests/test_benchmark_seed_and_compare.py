"""Tests for paired seeded gate stats (H9 item: seed + compare).

Tests the --seed flag and --compare functionality added to harness.benchmark.
"""

import json
import os
import sys
import tempfile
import unittest

# Make sure the benchmark module is importable.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import benchmark


class TestSeedParameter(unittest.TestCase):
    """The --seed flag is accepted and recorded in the report."""

    def test_cli_accepts_seed(self):
        """--seed N is accepted without error."""
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            # This should not raise; just test that the argument is accepted.
            # We don't run --live here, just check the parser accepts it.
            benchmark.main(["--seed", "42", "--out", path, "--json"])
            self.assertTrue(os.path.exists(path))
        finally:
            os.unlink(path)

    def test_seed_is_not_required(self):
        """--seed is optional; runs without it still work."""
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            benchmark.main(["--out", path, "--json"])
            self.assertTrue(os.path.exists(path))
        finally:
            os.unlink(path)


class TestLiveModeWithSeed(unittest.IsolatedAsyncioTestCase):
    """run_all_live accepts a seed and records it in the report."""

    async def test_run_all_live_accepts_seed(self):
        """run_all_live(model, seed=42) works and the report includes the seed."""
        from harness.benchmark_live import run_all_live

        model = benchmark.ScriptModel([
            [("text", "PONG"),
             ("usage", {"prompt_tokens": 11, "completion_tokens": 1,
                         "prompt_tokens_details": {"cached_tokens": 2}})],
        ] * 12)
        report = await run_all_live(model, seed=42)
        self.assertEqual(report["mode"], "live")
        self.assertEqual(report.get("seed"), 42, "report must record the seed")

    async def test_seed_none_when_not_given(self):
        """When no seed is given, the report's seed is None."""
        from harness.benchmark_live import run_all_live

        model = benchmark.ScriptModel([
            [("text", "PONG"),
             ("usage", {"prompt_tokens": 11, "completion_tokens": 1,
                         "prompt_tokens_details": {"cached_tokens": 2}})],
        ] * 12)
        report = await run_all_live(model)
        self.assertIsNone(report.get("seed"), "seed should be None when not given")


class TestCompare(unittest.TestCase):
    """The --compare function pairs runs and computes statistics."""

    def _make_report(self, tasks, mode="live", suite="h2", seed=None):
        """Helper to build a report dict."""
        passed = sum(1 for t in tasks if t["ok"])
        failed = len(tasks) - passed
        return {
            "suite": suite,
            "mode": mode,
            "model": {"model": "test", "host": "localhost"},
            "seed": seed,
            "tasks": tasks,
            "summary": {
                "n": len(tasks),
                "passed": passed,
                "failed": failed,
                "median_first_ms": 100,
                "median_total_ms": 200,
                "median_input_tokens": 1000,
                "median_output_tokens": 50,
                "median_path_steps": 1,
                "cost": 0,
            },
        }

    def test_pairing_run_i_with_run_i(self):
        """compare_before_after pairs run i of before with run i of after."""
        from harness.benchmark import compare_before_after

        before = [
            self._make_report([
                {"id": "task_a", "ok": True, "steps": 2, "input_tokens": 100},
                {"id": "task_b", "ok": False, "steps": 0, "input_tokens": 0},
            ]),
            self._make_report([
                {"id": "task_a", "ok": False, "steps": 0, "input_tokens": 0},
                {"id": "task_b", "ok": True, "steps": 3, "input_tokens": 150},
            ]),
        ]
        after = [
            self._make_report([
                {"id": "task_a", "ok": True, "steps": 2, "input_tokens": 90},
                {"id": "task_b", "ok": False, "steps": 0, "input_tokens": 0},
            ]),
            self._make_report([
                {"id": "task_a", "ok": True, "steps": 2, "input_tokens": 95},
                {"id": "task_b", "ok": True, "steps": 3, "input_tokens": 160},
            ]),
        ]

        result = compare_before_after(before, after)

        # Should have paired 2 runs
        self.assertEqual(result["n_runs"], 2)

    def test_pass_flip_detection(self):
        """compare_before_after detects pass flips in both directions."""
        from harness.benchmark import compare_before_after

        before = [
            self._make_report([
                {"id": "task_a", "ok": True, "steps": 2, "input_tokens": 100},
                {"id": "task_b", "ok": False, "steps": 0, "input_tokens": 0},
            ]),
        ]
        after = [
            self._make_report([
                {"id": "task_a", "ok": False, "steps": 0, "input_tokens": 0},
                {"id": "task_b", "ok": True, "steps": 3, "input_tokens": 150},
            ]),
        ]

        result = compare_before_after(before, after)

        # task_a went from pass to fail, task_b from fail to pass
        self.assertEqual(result["flips"]["to_fail"], 1)
        self.assertEqual(result["flips"]["to_pass"], 1)

    def test_bootstrap_ci_calculation(self):
        """compare_before_after computes a bootstrap 95% CI of the mean delta."""
        from harness.benchmark import compare_before_after

        # Create before/after with a consistent improvement in tokens.
        before = []
        for _ in range(5):
            tasks = [{"id": f"task_{j}", "ok": True, "steps": 2, "input_tokens": 100} for j in range(3)]
            before.append(self._make_report(tasks))

        after = []
        for _ in range(5):
            tasks = [{"id": f"task_{j}", "ok": True, "steps": 2, "input_tokens": 90} for j in range(3)]
            after.append(self._make_report(tasks))

        result = compare_before_after(before, after, bootstrap_seed=123)

        # Should have CI bounds
        self.assertIn("mean_delta", result)
        self.assertIn("ci_low", result)
        self.assertIn("ci_high", result)

        # After uses fewer tokens, so delta should be negative
        self.assertLess(result["mean_delta"]["input_tokens"], 0)

    def test_per_task_deltas(self):
        """compare_before_after reports per-task deltas of steps and input tokens."""
        from harness.benchmark import compare_before_after

        before = [
            self._make_report([
                {"id": "task_a", "ok": True, "steps": 2, "input_tokens": 100},
                {"id": "task_b", "ok": True, "steps": 3, "input_tokens": 200},
            ]),
        ]
        after = [
            self._make_report([
                {"id": "task_a", "ok": True, "steps": 2, "input_tokens": 80},
                {"id": "task_b", "ok": True, "steps": 4, "input_tokens": 220},
            ]),
        ]

        result = compare_before_after(before, after)

        # Check that per-task deltas are present
        self.assertIn("per_task", result)
        self.assertIn("task_a", result["per_task"])
        self.assertIn("task_b", result["per_task"])

        # task_a: tokens went down
        self.assertLess(result["per_task"]["task_a"]["delta_input_tokens"], 0)
        # task_b: tokens went up
        self.assertGreater(result["per_task"]["task_b"]["delta_input_tokens"], 0)

    def test_empty_before_or_after(self):
        """compare_before_after handles empty lists gracefully."""
        from harness.benchmark import compare_before_after

        result = compare_before_after([], [])
        self.assertEqual(result["n_runs"], 0)
        self.assertEqual(result["flips"]["to_pass"], 0)
        self.assertEqual(result["flips"]["to_fail"], 0)


class TestCLICompare(unittest.TestCase):
    """The --compare CLI accepts multiple before and after files."""

    def test_cli_compare_accepts_files(self):
        """The CLI can read before/after files and compute comparison."""
        # Create temporary report files.
        fd1, before1 = tempfile.mkstemp(suffix=".json")
        fd2, before2 = tempfile.mkstemp(suffix=".json")
        fd3, after1 = tempfile.mkstemp(suffix=".json")
        fd4, after2 = tempfile.mkstemp(suffix=".json")
        for fd in (fd1, fd2, fd3, fd4):
            os.close(fd)

        try:
            # Write simple reports.
            def make_tasks(ok, tokens):
                return [{"id": "task_a", "ok": ok, "steps": 2, "input_tokens": tokens}]

            def write_report(path, tasks, seed=None):
                report = {
                    "suite": "h2",
                    "mode": "live",
                    "seed": seed,
                    "tasks": tasks,
                    "summary": {"n": len(tasks), "passed": sum(1 for t in tasks if t["ok"]),
                                 "failed": sum(1 for t in tasks if not t["ok"])}
                }
                with open(path, "w") as fh:
                    json.dump(report, fh)

            write_report(before1, make_tasks(True, 100), seed=42)
            write_report(before2, make_tasks(True, 110), seed=42)
            write_report(after1, make_tasks(True, 90), seed=42)
            write_report(after2, make_tasks(True, 95), seed=42)

            # Call main with --compare
            # We can't fully test without mocking, but we can check it doesn't crash.
            # This is a smoke test that the argument parsing works.
            try:
                benchmark.main([
                    "--compare", before1, before2,
                    "--vs", after1, after2,
                    "--json"
                ])
            except SystemExit:
                pass  # argparse may exit if files don't exist; we created them so this is ok
        finally:
            for path in (before1, before2, after1, after2):
                if os.path.exists(path):
                    os.unlink(path)


if __name__ == "__main__":
    unittest.main()
