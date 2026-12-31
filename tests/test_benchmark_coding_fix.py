"""Tests for the H2 coding-fix suite in harness.benchmark_live.

No live model: the suite definition itself is checked (ids unique, every
task has a check, splits disjoint) and each task is proved solvable offline
by applying its ``solution`` and re-running its ``check``.
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import benchmark_live as live


class TestCodingFixSuite(unittest.TestCase):
    def test_ids_unique_and_have_checks(self):
        ids = [spec["id"] for spec in live.CODING_FIX_SPECS]
        self.assertEqual(len(ids), len(set(ids)), "coding-fix ids must be unique")
        self.assertGreaterEqual(len(ids), 13)
        for spec in live.CODING_FIX_SPECS:
            self.assertTrue(callable(spec["check"]), spec["id"])
            self.assertTrue(spec["files"], spec["id"])
            self.assertTrue(spec["solution"], spec["id"])
            self.assertTrue(spec["prompt"], spec["id"])

    def test_categories_cover_the_required_kinds(self):
        categories = {spec["category"] for spec in live.CODING_FIX_SPECS}
        for required in ("bug_fix", "missing_guard", "off_by_one", "wrong_import",
                         "failing_test", "multi_file"):
            self.assertIn(required, categories)

    def test_splits_are_disjoint_and_cover_the_suite(self):
        split = live.CODING_FIX_SPLIT
        self.assertEqual(set(split), {"train", "dev", "test"})
        seen = []
        for ids in split.values():
            self.assertEqual(len(ids), len(set(ids)))
            seen.extend(ids)
        self.assertEqual(len(seen), len(set(seen)), "splits must be disjoint")
        self.assertEqual(set(seen), {spec["id"] for spec in live.CODING_FIX_SPECS})

    def test_split_lookup_rejects_unknown_split(self):
        with self.assertRaises(ValueError):
            live.coding_tasks_for_split("bogus")

    def test_existing_live_tasks_unchanged(self):
        self.assertEqual([name for name, _ in live.LIVE_TASKS], [
            "short_answer", "tool_read", "topic_switch_recall",
            "compact_without_summary", "compact_with_summary",
            "recover_missing_condition", "wait_until_ready",
            "current_state_first", "ask_before_irreversible", "start_stack",
        ])

    def test_greet_wrong_import_prompt_workspace_and_check_agree(self):
        spec = next(s for s in live.CODING_FIX_SPECS if s["id"] == "greet_wrong_import")
        # The prompt says to make the tests pass, so a test file must exist.
        self.assertIn("test_app.py", spec["files"])
        self.assertIn("greet_user", spec["files"]["test_app.py"])
        self.assertIn("unittest", spec["prompt"])

    def test_live_cli_runs_coding_fix_suite_too(self):
        from harness import benchmark

        async def fake_live(seed=None):
            return {"suite": "h2", "mode": "live", "model": {"model": "m"},
                    "tasks": [{"id": "short_answer", "ok": True, "first_ms": 1,
                               "total_ms": 1, "input_tokens": 1, "output_tokens": 1,
                               "cached_tokens": 0, "steps": 1, "path_steps": 1, "reason": ""}],
                    "summary": {"n": 1, "passed": 1, "failed": 0}}

        async def fake_coding(seed=None):
            return {"suite": "h2-coding-fix", "mode": "live", "model": {"model": "m"},
                    "tasks": [{"id": "fix_add", "ok": True, "first_ms": 1,
                               "total_ms": 1, "input_tokens": 2, "output_tokens": 1,
                               "cached_tokens": 0, "steps": 1, "path_steps": 1, "reason": ""}],
                    "summary": {"n": 1, "passed": 1, "failed": 0}}

        with mock.patch.object(live, "run_all_live", fake_live), \
             mock.patch.object(live, "run_all_coding_fix", fake_coding):
            report = benchmark.main(["--live"])
        self.assertEqual([t["id"] for t in report["tasks"]], ["short_answer", "fix_add"])
        self.assertEqual(report["summary"]["n"], 2)
        self.assertEqual(report["coding_fix"]["n"], 1)
        self.assertEqual(report["live"]["n"], 1)

    def test_every_task_fails_broken_and_passes_with_solution(self):
        for spec in live.CODING_FIX_SPECS:
            with self.subTest(spec=spec["id"]):
                with tempfile.TemporaryDirectory() as folder:
                    live._write(folder, **spec["files"])
                    self.assertNotEqual(spec["check"](folder, ""), "",
                                        f"{spec['id']} should fail in its broken state")
                with tempfile.TemporaryDirectory() as folder:
                    live._write(folder, **spec["files"])
                    live._write(folder, **spec["solution"])
                    self.assertEqual(spec["check"](folder, ""), "",
                                     f"{spec['id']} should pass with its solution")


if __name__ == "__main__":
    unittest.main()
