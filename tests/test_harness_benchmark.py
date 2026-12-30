"""Tests for the H2 harness benchmark (harness.benchmark).

No live network, no llama.cpp, no secrets. Every task either uses ScriptModel
or builds context from a seeded SessionStore directly.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

# Make sure the benchmark module is importable.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pathlib import Path

from harness import benchmark


class TestAsyncTasks(unittest.IsolatedAsyncioTestCase):
    """Async tasks (A, B, C) return the expected ok values."""

    async def test_a_short_answer_passes(self):
        result = await benchmark._run_async_task("short_answer",
                                                  benchmark.task_short_answer)
        self.assertTrue(result["ok"],
                        "short_answer should find 'Paris' in the scripted reply")
        self.assertEqual(result["id"], "short_answer")
        self.assertGreater(result["total_ms"], 0)
        self.assertEqual(result["path_steps"], 1)

    async def test_b_tool_read_passes(self):
        result = await benchmark._run_async_task("tool_read",
                                                  benchmark.task_tool_read)
        self.assertTrue(result["ok"],
                        "tool_read should contain 'CORAL-TREE-19' after reading the file")
        self.assertGreater(result["path_steps"], 0,
                           "a tool call should add to path_steps")

    async def test_c_topic_switch_recall_passes(self):
        result = await benchmark._run_async_task(
            "topic_switch_recall", benchmark.task_topic_switch_recall)
        self.assertTrue(result["ok"],
                        "topic_switch_recall should have 'Coral' in both answer and context")

    async def test_f_many_tool_calls_passes(self):
        """F: one turn makes twelve read_file calls; every call must land in the session."""
        result = await benchmark._run_async_task("many_tool_calls",
                                                benchmark.task_many_tool_calls)
        self.assertTrue(result["ok"],
                        "many_tool_calls should run 12 tool calls in one turn: "
                        + result["reason"])

    async def test_g_tool_specs_trim_passes(self):
        """G: the request carries only the tools the turn names; the schemas are smaller than the baseline."""
        result = await benchmark._run_async_task("tool_specs_trim",
                                                benchmark.task_tool_specs_trim)
        self.assertTrue(result["ok"],
                        "tool_specs_trim should trim the request's tool list: " + result["reason"])


class TestCompactTasks(unittest.IsolatedAsyncioTestCase):
    """Compact tasks (D, E) run through the agent loop and measure path_steps + usage."""

    async def test_d_compact_without_summary_passes(self):
        """D: without a summary, older turns are kept via BACKGROUND extract — ok must be True."""
        result = await benchmark._run_async_task("compact_without_summary",
                                                benchmark.task_compact_without_summary)
        self.assertTrue(result["ok"],
                        "compact_without_summary should keep older turns via BACKGROUND")
        self.assertIn("id", result)
        self.assertIn("reason", result)
        self.assertEqual(result["path_steps"], 1,
                         "D should run one model step through the agent loop")
        self.assertGreater(result["input_tokens"], 0,
                           "D should record usage from the turn it ran")

    async def test_e_compact_with_summary_passes(self):
        """E: with a summary that preserves the fact, ok should be True."""
        result = await benchmark._run_async_task("compact_with_summary",
                                                benchmark.task_compact_with_summary)
        self.assertTrue(result["ok"],
                        "compact_with_summary should keep 'SILVER-ORCHID-7' "
                        "via the summary")
        self.assertEqual(result["path_steps"], 1,
                         "E should run one model step through the agent loop")
        self.assertGreater(result["input_tokens"], 0,
                           "E should record usage from the turn it ran")


class TestSummary(unittest.TestCase):
    """The summary dict counts passed / failed correctly."""

    def test_summary_counts(self):
        tasks = [
            {"ok": True, "first_ms": 100, "total_ms": 200,
             "input_tokens": 10, "output_tokens": 5, "path_steps": 1},
            {"ok": False, "first_ms": 0, "total_ms": 0,
             "input_tokens": 0, "output_tokens": 0, "path_steps": 0},
            {"ok": True, "first_ms": 150, "total_ms": 300,
             "input_tokens": 20, "output_tokens": 8, "path_steps": 2},
        ]
        summary = benchmark._summary(tasks)
        self.assertEqual(summary["n"], 3)
        self.assertEqual(summary["passed"], 2)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["cost"], 0)
        self.assertEqual(summary["median_path_steps"], 1)

    def test_summary_empty(self):
        summary = benchmark._summary([])
        self.assertEqual(summary["n"], 0)
        self.assertEqual(summary["passed"], 0)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(summary["median_first_ms"], 0)


class TestRunAll(unittest.IsolatedAsyncioTestCase):
    """The full suite returns suite name, mode, tasks, and summary."""

    async def test_run_all_structure(self):
        report = await benchmark.run_all()
        self.assertEqual(report["suite"], "h2")
        self.assertEqual(report["mode"], "scripted")
        self.assertEqual(len(report["tasks"]), 10)
        self.assertIn("summary", report)
        summary = report["summary"]
        self.assertIsInstance(summary["passed"], int)
        self.assertIsInstance(summary["failed"], int)

    async def test_run_all_expected_ok_values(self):
        """A through J all pass — H4 fixed compact_without_summary."""
        report = await benchmark.run_all()
        by_id = {t["id"]: t["ok"] for t in report["tasks"]}
        self.assertTrue(by_id["short_answer"])
        self.assertTrue(by_id["tool_read"])
        self.assertTrue(by_id["topic_switch_recall"])
        self.assertTrue(by_id["compact_without_summary"])
        self.assertTrue(by_id["compact_with_summary"])
        self.assertTrue(by_id["many_tool_calls"])
        self.assertTrue(by_id["tool_specs_trim"])
        self.assertTrue(by_id["tool_specs_domain_trim"])
        self.assertTrue(by_id["tool_list_cache_share"])
        self.assertTrue(by_id["tool_search_defer_loading"],
                       "tool_search_defer_loading should keep ToolSearch on a named turn "
                       "and promote a deferred tool with defer_loading cleared")

    async def test_run_all_reports_cached_tokens(self):
        """The scripted tasks read the agent's usage line, so the cached column is non-zero.

        The model reports cached tokens in every usage event; the benchmark must
        pass them through instead of reporting a flat 0.
        """
        report = await benchmark.run_all()
        by_id = {t["id"]: t for t in report["tasks"]}
        self.assertGreater(by_id["short_answer"]["cached_tokens"], 0,
                           "short_answer should report the cached tokens the scripted model sent")
        self.assertGreater(by_id["tool_read"]["cached_tokens"], 0,
                           "tool_read should report cached tokens across its two steps")

    async def test_run_all_summary_matches_tasks(self):
        report = await benchmark.run_all()
        tasks = report["tasks"]
        passed = sum(1 for t in tasks if t["ok"])
        failed = sum(1 for t in tasks if not t["ok"])
        self.assertEqual(report["summary"]["passed"], passed)
        self.assertEqual(report["summary"]["failed"], failed)
        self.assertEqual(report["summary"]["n"], len(tasks))


class TestCLI(unittest.TestCase):
    """The CLI writes a JSON file and prints when asked."""

    def test_cli_writes_file_and_json(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            benchmark.main(["--out", path, "--json"])
            self.assertTrue(os.path.exists(path))
            with open(path) as fh:
                report = json.load(fh)
            self.assertEqual(report["suite"], "h2")
            self.assertEqual(len(report["tasks"]), 10)
            self.assertIn("summary", report)
        finally:
            os.unlink(path)

    def test_default_cli_stays_scripted(self):
        """--live is opt-in; the default path never leaves scripted mode."""
        source = Path(benchmark.__file__).read_text()
        self.assertIn("--live", source)
        self.assertIn("run_all_live", source)
        self.assertNotIn("8080", source)

    def test_live_runner_with_injected_model_records_real_metrics(self):
        """run_all_live accepts an injected model and never needs a key or a server."""
        import asyncio

        from harness.benchmark_live import run_all_live

        model = benchmark.ScriptModel([
            [("text", "PONG"),
             ("usage", {"prompt_tokens": 11, "completion_tokens": 1,
                         "prompt_tokens_details": {"cached_tokens": 2}})],
        ] * 12)
        report = asyncio.run(run_all_live(model))
        self.assertEqual(report["mode"], "live")
        self.assertIn("model", report)
        dumped = json.dumps(report).lower()
        self.assertNotIn("api_key", dumped)
        self.assertNotIn("key_file", dumped)
        by_id = {t["id"]: t for t in report["tasks"]}
        self.assertTrue(by_id["short_answer"]["ok"], by_id["short_answer"].get("reason"))
        self.assertGreaterEqual(by_id["short_answer"]["output_tokens"], 0)
        self.assertIn("summary", report)
        # Two usage chunks in one turn: a tool step, then the answer. The usage line must
        # carry one steps_detail entry per step, summing to the turn totals.
        from harness.agent.agent import LeanAgent
        from harness.agent.tools import Tools

        async def two_step_turn():
            folder = tempfile.mkdtemp()
            try:
                with open(os.path.join(folder, "data.txt"), "w") as fh:
                    fh.write("CORAL-TREE-19\n")
                model = benchmark.ScriptModel([
                    [("tool_calls", [{"id": "t1", "function": {"name": "read_file",
                                     "arguments": json.dumps({"path": os.path.join(folder, "data.txt")})}}]),
                     ("usage", {"prompt_tokens": 20, "completion_tokens": 5,
                                "prompt_tokens_details": {"cached_tokens": 5}})],
                    [("text", "The file says CORAL-TREE-19."),
                     ("usage", {"prompt_tokens": 25, "completion_tokens": 8,
                                "prompt_tokens_details": {"cached_tokens": 6}})],
                ])
                agent = LeanAgent("Bench", model, folder=folder, tools=Tools("", workspace=folder))
                session = (await agent.new_session(".")).session_id
                await agent.prompt(session, [benchmark._Block("Read data.txt and tell me the code.")])
                lines = Path(os.path.join(folder, "usage.jsonl")).read_text().splitlines()
                record = json.loads(lines[-1])
                for store in agent.stores.values():
                    store.close()
                return record
            finally:
                shutil.rmtree(folder, True)

        line = asyncio.run(two_step_turn())
        self.assertEqual(line["steps"], 2)
        self.assertEqual(len(line["steps_detail"]), 2)
        self.assertEqual(sum(e["cached_tokens"] for e in line["steps_detail"]), line["cached_tokens"])
        self.assertEqual(sum(e["prompt_tokens"] for e in line["steps_detail"]), line["input_tokens"])
        self.assertEqual(sum(e["completion_tokens"] for e in line["steps_detail"]), line["output_tokens"])
        self.assertAlmostEqual(line["cache_ratio"], line["cached_tokens"] / line["input_tokens"])
        for entry in line["steps_detail"]:
            self.assertEqual(set(entry), {"prompt_tokens", "cached_tokens", "completion_tokens", "first_ms"})
            self.assertGreaterEqual(entry["first_ms"], 0)

    def test_live_tasks_isolate_memory(self):
        """The topic-switch task writes memory into its own folder, not the real user dir."""
        import asyncio
        from unittest import mock

        from harness.benchmark_live import _live_topic_switch_recall

        sentinel = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, sentinel, True)

        # ScriptModel that calls memory_write on its first step.
        model = benchmark.ScriptModel([
            [("tool_calls", [{"id": "c1", "type": "function", "function": {
                "name": "memory_write",
                "arguments": json.dumps({"text": "The user's mascot name is Coral."})}}]),
             ("finish", "tool_calls")],
            [("text", "Done."), ("finish", "stop")],
        ] * 3)

        with mock.patch.dict(os.environ, {"HARNESS_MEMORY_DIR": sentinel}):
            asyncio.run(_live_topic_switch_recall(model))

        # The task must have redirected memory to its own folder, so the sentinel stays empty.
        self.assertEqual(os.listdir(sentinel), [],
                         "memory_write should not reach HARNESS_MEMORY_DIR set by the test")


class TestNoNetworkAndNoKeys(unittest.TestCase):
    """No test in this file connects to the local agent port or reads any key file."""

    def test_benchmark_source_names_no_live_endpoint_or_key_path(self):
        with open(os.path.join(os.path.dirname(__file__),
                               "..", "harness", "benchmark.py")) as fh:
            source = fh.read()
        self.assertNotIn("8080", source, "benchmark must not connect to 127.0.0.1:8080")
        self.assertNotIn("/key", source, "benchmark must not reference LLM key files")


if __name__ == "__main__":
    unittest.main()
