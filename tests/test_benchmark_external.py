"""Tests for the external pilot reporting math (harness.benchmark_external).

Fixtures only: no model calls, no dataset, no network.
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import benchmark
from harness import benchmark_external as ext


def _run(ok, steps, tokens):
    return {"ok": ok, "steps": steps, "input_tokens": tokens}


class TestSummarizeExternalRuns(unittest.TestCase):
    def test_pass_at_1_uses_first_run_only(self):
        runs = {
            "a": [_run(True, 2, 100)] + [_run(False, 3, 200)] * 4,
            "b": [_run(False, 4, 300)] + [_run(True, 5, 400)] * 4,
            "c": [_run(True, 6, 500)] * 5,
        }
        report = ext.summarize_external_runs(runs)
        self.assertEqual(report["pass@1"], 0.6667)  # 2 of 3 first runs, rounded to 4 places
        self.assertTrue(report["per_task"]["a"]["pass@1"])
        self.assertFalse(report["per_task"]["b"]["pass@1"])
        self.assertEqual(report["seed"], ext.PILOT_SEED)
        self.assertEqual(report["temperature"], ext.PILOT_TEMPERATURE)
        self.assertEqual(report["reps"], 5)

    def test_median_steps_and_input_tokens_over_all_runs(self):
        runs = {"a": [_run(True, s, t) for s, t in [(1, 10), (2, 20), (3, 30), (4, 40), (5, 50)]]}
        report = ext.summarize_external_runs(runs)
        self.assertEqual(report["median_steps"], 3)
        self.assertEqual(report["median_input_tokens"], 30)
        self.assertEqual(report["per_task"]["a"]["median_steps"], 3)
        self.assertEqual(report["per_task"]["a"]["median_input_tokens"], 30)

    def test_flip_rate_counts_consecutive_changes(self):
        runs = {"a": [_run(ok, 1, 10) for ok in (True, True, False, False, True)]}
        report = ext.summarize_external_runs(runs)
        self.assertEqual(report["flip_rate"], 0.5)  # 2 flips over 4 comparisons
        self.assertEqual(report["per_task"]["a"]["flips"], 2)
        stable = {"a": [_run(True, 1, 10)] * 5}
        self.assertEqual(ext.summarize_external_runs(stable)["flip_rate"], 0.0)

    def test_requires_at_least_five_runs(self):
        with self.assertRaises(ValueError):
            ext.summarize_external_runs({"a": [_run(True, 1, 10)] * 4})
        with self.assertRaises(ValueError):
            ext.summarize_external_runs({"a": [_run(True, 1, 10)] * 5}, reps=4)

    def test_empty_input_is_zero_not_a_crash(self):
        report = ext.summarize_external_runs({})
        self.assertEqual(report["pass@1"], 0.0)
        self.assertEqual(report["n_tasks"], 0)


class TestPilotGating(unittest.TestCase):
    def test_disabled_by_default_and_runs_refused(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(ext.external_pilot_enabled())
            with self.assertRaises(RuntimeError):
                ext.run_external_pilot([("swe-bench-lite", "x")], lambda *a: _run(True, 1, 1))

    def test_enabled_requires_a_runner_and_fixed_params(self):
        calls = []

        def runner(subset, task_id, rep, seed, temperature):
            calls.append((subset, task_id, rep, seed, temperature))
            return _run(rep < 3, rep + 1, 100 * (rep + 1))

        with mock.patch.dict(os.environ, {ext.PILOT_ENV: "1"}):
            report = ext.run_external_pilot([("terminal-bench", "tb-1")], runner)
        self.assertEqual(len(calls), 5)
        self.assertTrue(all(c[3] == ext.PILOT_SEED and c[4] == ext.PILOT_TEMPERATURE for c in calls))
        self.assertEqual(report["pass@1"], 1.0)
        self.assertEqual(report["per_task"]["tb-1"]["flips"], 1)

    def test_unknown_subset_rejected(self):
        with mock.patch.dict(os.environ, {ext.PILOT_ENV: "1"}):
            with self.assertRaises(ValueError):
                ext.run_external_pilot([("nope", "x")], lambda *a: _run(True, 1, 1))

    def test_cli_flag_is_gated_without_network(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            result = benchmark.main(["--external", "--json"])
        self.assertIn("error", result)
        self.assertIn(ext.PILOT_ENV, result["error"])


def _record(subset, task_id, check_command=("python", "-m", "unittest", "test_x")):
    return {"subset": subset, "task_id": task_id, "prompt": "Fix it.",
            "files": {"test_x.py": "x = 1\n"},
            "check": {"command": list(check_command), "expect": ""}}


class TestDatasetLoader(unittest.TestCase):
    def test_loads_both_subsets_in_order(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "swe-bench-lite.jsonl"), "w") as fh:
                fh.write(json.dumps(_record("swe-bench-lite", "swe-1")) + "\n")
            with open(os.path.join(folder, "terminal-bench.jsonl"), "w") as fh:
                fh.write(json.dumps(_record("terminal-bench", "tb-1")) + "\n")
            records = ext.load_external_tasks(folder)
        self.assertEqual(ext.tasks_from_records(records),
                          [("swe-bench-lite", "swe-1"), ("terminal-bench", "tb-1")])
        self.assertEqual(records[0]["files"]["test_x.py"], "x = 1\n")

    def test_missing_directory_and_missing_files(self):
        with self.assertRaises(FileNotFoundError):
            ext.load_external_tasks("/nonexistent-dir-xyz")
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(FileNotFoundError):
                ext.load_external_tasks(folder)

    def test_rejects_wrong_subset_missing_prompt_and_duplicates(self):
        bad = _record("terminal-bench", "x")
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "swe-bench-lite.jsonl"), "w") as fh:
                fh.write(json.dumps(bad) + "\n")
            with self.assertRaises(ValueError):
                ext.load_external_tasks(folder)
        missing = _record("swe-bench-lite", "y")
        del missing["prompt"]
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "swe-bench-lite.jsonl"), "w") as fh:
                fh.write(json.dumps(missing) + "\n")
            with self.assertRaises(ValueError):
                ext.load_external_tasks(folder)
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "swe-bench-lite.jsonl"), "w") as fh:
                fh.write(json.dumps(_record("swe-bench-lite", "dup")) + "\n"
                          + json.dumps(_record("swe-bench-lite", "dup")) + "\n")
            with self.assertRaises(ValueError):
                ext.load_external_tasks(folder)

    def test_record_check_passes_and_fails(self):
        ok_record = _record("swe-bench-lite", "c1", check_command=("python", "-c", "print(6)"))
        ok_record["check"]["expect"] = "6"
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(ext._record_check(ok_record)(folder, ""), "")
            bad = {**ok_record, "check": {"command": ["python", "-c", "raise SystemExit(1)"], "expect": ""}}
            self.assertNotEqual(ext._record_check(bad)(folder, ""), "")


class TestPilotEntrypoint(unittest.TestCase):
    def test_enabled_with_injected_runner_runs_real_pilot(self):
        def runner(subset, task_id, rep, seed, temperature):
            return _run(rep < 3, rep + 1, 100 * (rep + 1))

        with mock.patch.dict(os.environ, {ext.PILOT_ENV: "1", ext.MODEL_ENV: "fixed-model"}):
            report = ext.main(["--json"], tasks=[("swe-bench-lite", "swe-1")],
                              runner=runner, model=type("M", (), {"model": "fixed-model"})())
        self.assertNotIn("error", report)
        self.assertEqual(report["pass@1"], 1.0)
        self.assertEqual(report["model"], "fixed-model")
        self.assertEqual(report["n_tasks"], 1)

    def test_enabled_with_dataset_dir_and_fake_runner(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "swe-bench-lite.jsonl"), "w") as fh:
                fh.write(json.dumps(_record("swe-bench-lite", "swe-9")) + "\n")
            with mock.patch.dict(os.environ, {ext.PILOT_ENV: "1", ext.DATASETS_ENV: folder}):
                report = ext.main([], runner=lambda *a: _run(True, 2, 50),
                                  model=type("M", (), {"model": "m"})())
        self.assertNotIn("error", report)
        self.assertEqual(report["pass@1"], 1.0)

    def test_enabled_without_dataset_dir_names_env_not_stub(self):
        with mock.patch.dict(os.environ, {ext.PILOT_ENV: "1"}, clear=True):
            report = ext.main(["--json"])
        self.assertIn("error", report)
        self.assertIn(ext.DATASETS_ENV, report["error"])
        self.assertNotIn("no dataset loader is configured", report["error"])

    def test_fixed_model_enforced(self):
        with mock.patch.dict(os.environ, {ext.PILOT_ENV: "1", ext.MODEL_ENV: "fixed-model"}):
            with self.assertRaises(ValueError):
                ext.run_external_pilot([("swe-bench-lite", "x")],
                                       lambda *a: _run(True, 1, 1), model="other")


if __name__ == "__main__":
    unittest.main()
