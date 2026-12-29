"""Every ``tests/replay/fixture_*.json`` runs through ``FixtureRunner``.

The summary from the run must match the pass/fail each fixture declares
in its ``metadata`` key, so a fixture that starts failing (or starts
passing when it expected failure) fails here.
"""

import json
import os
import shutil
import tempfile
import unittest

from harness.fixture_runner import FixtureRunner, expected_ok

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE_DIR = os.path.join(HERE, "replay")


class TestBenchmarkFixtures(unittest.IsolatedAsyncioTestCase):
    async def test_all_fixtures_match_their_metadata(self):
        paths = FixtureRunner.paths(FIXTURE_DIR)
        self.assertGreaterEqual(len(paths), 7, "one fixture per benchmark task")
        expected = {}
        for path in paths:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertIn("metadata", data, path)
            expected[data["id"]] = expected_ok(data)
        report = await FixtureRunner.run_all(FIXTURE_DIR)
        by_id = {task["id"]: task for task in report["tasks"]}
        self.assertEqual(set(by_id), set(expected))
        for task_id, want_ok in expected.items():
            with self.subTest(task_id=task_id):
                self.assertEqual(by_id[task_id]["ok"], want_ok,
                                 f"{task_id}: {by_id[task_id].get('reason')}")
        self.assertEqual(report["summary"]["n"], len(expected))
        self.assertEqual(report["summary"]["passed"],
                         sum(1 for want in expected.values() if want))
        self.assertEqual(report["summary"]["failed"],
                         sum(1 for want in expected.values() if not want))

    async def test_a_fixture_with_a_wrong_expectation_fails(self):
        """Should report ok=False (not raise) when an expectation does not hold."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "fixture_wrong.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"id": "wrong", "metadata": {"expect": "fail"},
                       "user": "Say hello.",
                       "steps": [[{"kind": "text", "text": "Hello."}]],
                       "expect_answer_contains": ["Goodbye"]}, fh)
        result = await FixtureRunner(path).run()
        self.assertFalse(result["ok"])
        self.assertIn("Goodbye", result["reason"])

    def test_expected_ok_reads_the_metadata_key(self):
        self.assertTrue(expected_ok({"metadata": {"expect": "pass"}}))
        self.assertFalse(expected_ok({"metadata": {"expect": "fail"}}))
        self.assertTrue(expected_ok({"metadata": {"expect_pass": True}}))
        self.assertFalse(expected_ok({"metadata": {"expect_pass": False}}))
        with self.assertRaises(ValueError):
            expected_ok({"metadata": {"expect": "maybe"}})


if __name__ == "__main__":
    unittest.main()
