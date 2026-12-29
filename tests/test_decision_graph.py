import json
import os
import shutil
import tempfile
import unittest

from harness.agent.agent import LeanAgent
from harness.agent.decision_graph import DecisionGraph, graph_path
from harness.agent.tools import Tools
from tests.test_harness_direct import Block, Conn, ScriptModel, call


def step(name, args, call_id, result):
    return [{"role": "bot", "text": "", "calls": json.dumps([call(name, args, call_id)]), "call_id": ""},
            {"role": "tool", "text": result, "calls": "", "call_id": call_id}]


class DecisionGraphUnit(unittest.TestCase):
    def workspace(self, *files, dirs=()):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        for name in dirs:
            os.mkdir(os.path.join(folder, name))
        for name in files:
            with open(os.path.join(folder, name), "w") as fh:
                fh.write("x")
        return folder

    def messages(self, result="README.md\n", next_args=None):
        return (step("list_dir", {"path": "."}, "1", result)
                + step("read_file", next_args or {"path": "README.md"}, "2", "hello"))

    def test_repeated_successful_transition_replays(self):
        graph = DecisionGraph()
        graph.learn(self.messages())
        graph.learn(self.messages())
        found = graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"},
                            self.workspace("README.md"))
        self.assertEqual(found["function"]["name"], "read_file")
        self.assertEqual(found["function"]["arguments"], '{"path": "README.md"}')

    def test_changed_predecessor_result_does_not_replay(self):
        graph = DecisionGraph()
        graph.learn(self.messages(result="README.md\n"))
        graph.learn(self.messages(result="README.md\n"))
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "OTHER.md\n", {"read_file"}))
        self.assertIsNotNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"},
                                           self.workspace("README.md")))

    def test_lookup_prefers_most_frequent_successor(self):
        first = (step("list_dir", {"path": "."}, "1", "README.md\n")
                 + step("read_file", {"path": "A.md"}, "2", "a"))
        second = (step("list_dir", {"path": "."}, "1", "README.md\n")
                  + step("read_file", {"path": "B.md"}, "2", "b"))
        graph = DecisionGraph()
        graph.learn(first)
        graph.learn(first)
        for _ in range(3):
            graph.learn(second)
        found = graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"},
                            self.workspace("A.md", "B.md"))
        self.assertEqual(found["function"]["arguments"], '{"path": "B.md"}')

    def test_learn_new_does_not_double_count_history(self):
        graph = DecisionGraph()
        graph.learn_new(self.messages())
        graph.learn_new(self.messages())
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))
        graph.learn_new(self.messages() + self.messages())
        self.assertIsNotNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"},
                                          self.workspace("README.md")))

    def test_one_sighting_and_failed_predecessor_do_not_replay(self):
        graph = DecisionGraph()
        graph.learn(self.messages())
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))
        graph = DecisionGraph()
        graph.learn(self.messages(result="The tool failed (list_dir): nope"))
        graph.learn(self.messages(result="The tool failed (list_dir): nope"))
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))

    def test_writing_placeholder_and_same_call_do_not_replay(self):
        graph = DecisionGraph()
        graph.learn(step("read_file", {"path": "a"}, "1", "x") + step("write_file", {"path": "a", "content": "y"}, "2", "ok"))
        graph.learn(step("read_file", {"path": "a"}, "1", "x") + step("write_file", {"path": "a", "content": "y"}, "2", "ok"))
        # The agent only passes non-writing tools as allowed; a write next call is never offered.
        self.assertIsNone(graph.lookup(call("read_file", {"path": "a"}, "9"), "x", {"read_file"}))
        graph = DecisionGraph()
        graph.learn(self.messages(next_args={"path": "${FILE}"}))
        graph.learn(self.messages(next_args={"path": "${FILE}"}))
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))
        graph = DecisionGraph()
        graph.learn(step("list_dir", {"path": "."}, "1", "x") + step("list_dir", {"path": "."}, "2", "x"))
        graph.learn(step("list_dir", {"path": "."}, "1", "x") + step("list_dir", {"path": "."}, "2", "x"))
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "x", {"list_dir"}))

    def test_persistence_round_trip(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        graph = DecisionGraph()
        graph.learn(self.messages())
        graph.learn(self.messages())
        graph.save(graph_path(folder))
        loaded = DecisionGraph.load(graph_path(folder))
        self.assertEqual(loaded.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"},
                                      self.workspace("README.md"))["function"]["name"],
                          "read_file")
        self.assertIsNone(DecisionGraph.load(os.path.join(folder, "missing.json")).lookup(
            call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))


    def test_file_exists_check_blocks_replay(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(folder, "README.md"), "w") as fh:
            fh.write("hello")
        graph = DecisionGraph()
        graph.learn(self.messages())
        graph.learn(self.messages())
        found = graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}, folder)
        self.assertEqual(found["function"]["name"], "read_file")
        os.remove(os.path.join(folder, "README.md"))
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}, folder))

    def test_empty_workspace_fails_the_path_check(self):
        graph = DecisionGraph()
        graph.learn(self.messages())
        graph.learn(self.messages())
        # No workspace to resolve `path` against: the check fails instead of being skipped.
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))
        self.assertIsNotNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"},
                                          self.workspace("README.md")))
        pair = step("read_file", {"path": "a"}, "1", "x") + step("list_dir", {"path": "sub"}, "2", "y")
        graph = DecisionGraph()
        graph.learn(pair)
        graph.learn(pair)
        self.assertIsNone(graph.lookup(call("read_file", {"path": "a"}, "9"), "x", {"list_dir"}))
        self.assertIsNotNone(graph.lookup(call("read_file", {"path": "a"}, "9"), "x", {"list_dir"},
                                          self.workspace(dirs=("sub",))))

    def test_directory_check_blocks_replay(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        os.mkdir(os.path.join(folder, "sub"))
        graph = DecisionGraph()
        pair = step("read_file", {"path": "a"}, "1", "x") + step("list_dir", {"path": "sub"}, "2", "y")
        graph.learn(pair)
        graph.learn(pair)
        self.assertIsNotNone(graph.lookup(call("read_file", {"path": "a"}, "9"), "x", {"list_dir"}, folder))
        self.assertIsNone(graph.lookup(call("read_file", {"path": "a"}, "9"), "x", {"list_dir"}, "/nonexistent-dir-xyz"))

    def test_shell_tests_passed_predecessor_replays_failed_does_not(self):
        graph = DecisionGraph()
        pair = step("shell", {"command": "python -m unittest"}, "1", "OK\n") + step("read_file", {"path": "a"}, "2", "x")
        graph.learn(pair)
        graph.learn(pair)
        self.assertIsNotNone(graph.lookup(call("shell", {"command": "python -m unittest"}, "9"), "OK\n", {"read_file"},
                                         self.workspace("a")))
        failed = DecisionGraph()
        bad = step("shell", {"command": "python -m unittest"}, "1", "The tool failed (shell): shell failed (1): boom") \
            + step("read_file", {"path": "a"}, "2", "x")
        failed.learn(bad)
        failed.learn(bad)
        self.assertIsNone(failed.lookup(call("shell", {"command": "python -m unittest"}, "9"),
                                         "The tool failed (shell): shell failed (1): boom", {"read_file"}))

    def test_learn_new_seen_survives_reload(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        graph = DecisionGraph()
        graph.learn_new(self.messages())
        graph.save(graph_path(folder))
        loaded = DecisionGraph.load(graph_path(folder))
        loaded.learn_new(self.messages())  # same history again: must not reach MIN_COUNT
        self.assertIsNone(loaded.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))
        loaded.learn_new(self.messages() + self.messages())
        self.assertIsNotNone(loaded.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"},
                                            self.workspace("README.md")))


class DecisionGraphReplay(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        with open(os.path.join(self.folder, "README.md"), "w") as fh:
            fh.write("hello\n")
        self.model = ScriptModel([
            [("tool_calls", [call("list_dir", {"path": "."}, "l1")])],
            [("tool_calls", [call("read_file", {"path": "README.md"}, "r1")])],
            [("text", "Done.")],
            [("tool_calls", [call("list_dir", {"path": "."}, "l2")])],
            [("tool_calls", [call("read_file", {"path": "README.md"}, "r2")])],
            [("text", "Done.")],
            [("tool_calls", [call("list_dir", {"path": "."}, "l3")])],
            [("tool_calls", [call("read_file", {"path": "README.md"}, "r3")])],
            [("text", "Done.")],
            [("tool_calls", [call("list_dir", {"path": "."}, "l4")])],
            [("text", "Done.")],
            [("tool_calls", [call("list_dir", {"path": "."}, "l5")])],
            [("text", "Done.")],
        ])
        self.agent = LeanAgent("Ada", self.model, folder=self.folder, tools=Tools("", workspace=self.folder))
        self.agent.on_connect(Conn())

    async def test_repeated_pattern_skips_the_model_call(self):
        session = (await self.agent.new_session(".")).session_id
        # Four warm-up turns: the first listing differs once decision-graph.json exists in the
        # folder, so the stable listing reaches MIN_COUNT on the third turn; the fourth turn
        # then also records read->list a second time, so the fifth turn can chain both replays.
        for _ in range(4):
            await self.agent.prompt(session, [Block("list and read")])
        self.assertTrue(os.path.exists(graph_path(self.folder)), "the learned graph is persisted")
        before = len(self.model.scripts)
        await self.agent.prompt(session, [Block("list and read")])
        self.assertEqual(before - len(self.model.scripts), 2,
                         "the fifth turn makes only the list_dir and closing model calls")
        self.assertTrue(any("hello" in m["text"] for m in self.agent.stores[session].messages()
                            if m["role"] == "tool"))
        with open(os.path.join(self.folder, "usage.jsonl")) as fh:
            last = json.loads(fh.read().splitlines()[-1])
        self.assertEqual(last["replayed"], 1, "read replayed without a model call")
        self.assertEqual(last["steps"], 2, "only the list and closing model calls ran")
        # Exactly one stored tool row per executed call: a replay must not duplicate the row
        # _execute_calls/_use_tool already recorded via _note_tool.
        ids = [m["call_id"] for m in self.agent.stores[session].messages()
               if m["role"] == "tool" and m.get("call_id")]
        self.assertEqual(len(ids), len(set(ids)), "duplicate tool row for a replayed call")


class DecisionGraphChain(unittest.IsolatedAsyncioTestCase):
    """Should chain two replays when each replayed result is itself a recorded predecessor."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        os.mkdir(os.path.join(self.folder, "sub"))
        with open(os.path.join(self.folder, "sub", "file.txt"), "w") as fh:
            fh.write("hello\n")
        scripts = []
        for i in range(1, 4):
            scripts += [[("tool_calls", [call("list_dir", {"path": "."}, f"a{i}")])],
                        [("tool_calls", [call("list_dir", {"path": "sub"}, f"b{i}")])],
                        [("tool_calls", [call("read_file", {"path": "sub/file.txt"}, f"c{i}")])],
                        [("text", "Done.")]]
        scripts += [[("tool_calls", [call("list_dir", {"path": "."}, "a4")])], [("text", "Done.")]]
        self.model = ScriptModel(scripts)
        self.agent = LeanAgent("Ada", self.model, folder=self.folder, tools=Tools("", workspace=self.folder))
        self.agent.on_connect(Conn())

    async def test_chain_replays_twice(self):
        session = (await self.agent.new_session(".")).session_id
        for _ in range(3):
            await self.agent.prompt(session, [Block("list, list, read")])
        before = len(self.model.scripts)
        await self.agent.prompt(session, [Block("list, list, read")])
        self.assertEqual(before - len(self.model.scripts), 2)
        with open(os.path.join(self.folder, "usage.jsonl")) as fh:
            last = json.loads(fh.read().splitlines()[-1])
        self.assertEqual(last["replayed"], 2, "list sub and read replayed without model calls")


class DecisionGraphEfficiency(unittest.IsolatedAsyncioTestCase):
    """Should use fewer model calls with the graph on than with it off, on the same script."""

    async def _five_turns(self, enabled: bool):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(folder, "README.md"), "w") as fh:
            fh.write("hello\n")

        def full(i):
            return [[("tool_calls", [call("list_dir", {"path": "."}, f"l{i}")])],
                    [("tool_calls", [call("read_file", {"path": "README.md"}, f"r{i}")])],
                    [("text", "Done.")]]

        def replayed(i):
            # With the graph on the replay supplies the read and re-list, so only the
            # list and closing model calls need scripts.
            return [[("tool_calls", [call("list_dir", {"path": "."}, f"l{i}")])], [("text", "Done.")]]

        scripts = full(1) + full(2) + full(3) + (replayed(4) if enabled else full(4)) \
            + (replayed(5) if enabled else full(5))
        model = ScriptModel(scripts)
        old = os.environ.get("HARNESS_DECISION_GRAPH")
        try:
            if enabled:
                os.environ.pop("HARNESS_DECISION_GRAPH", None)
            else:
                os.environ["HARNESS_DECISION_GRAPH"] = "0"
            agent = LeanAgent("Ada", model, folder=folder, tools=Tools("", workspace=folder))
            agent.on_connect(Conn())
            session = (await agent.new_session(".")).session_id
            for _ in range(4):
                await agent.prompt(session, [Block("list and read")])
            before = len(model.scripts)
            await agent.prompt(session, [Block("list and read")])
            consumed = before - len(model.scripts)
        finally:
            if old is None:
                os.environ.pop("HARNESS_DECISION_GRAPH", None)
            else:
                os.environ["HARNESS_DECISION_GRAPH"] = old
        with open(os.path.join(folder, "usage.jsonl")) as fh:
            last = json.loads(fh.read().splitlines()[-1])
        return consumed, last["replayed"]

    async def test_enabled_skips_model_calls_disabled_does_not(self):
        enabled_consumed, enabled_replayed = await self._five_turns(True)
        disabled_consumed, disabled_replayed = await self._five_turns(False)
        self.assertEqual((enabled_consumed, enabled_replayed), (2, 1))
        self.assertEqual((disabled_consumed, disabled_replayed), (3, 0))


if __name__ == "__main__":
    unittest.main()
