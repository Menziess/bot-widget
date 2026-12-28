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
    def messages(self, result="README.md\n", next_args=None):
        return (step("list_dir", {"path": "."}, "1", result)
                + step("read_file", next_args or {"path": "README.md"}, "2", "hello"))

    def test_repeated_successful_transition_replays(self):
        graph = DecisionGraph()
        graph.learn(self.messages())
        graph.learn(self.messages())
        found = graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"})
        self.assertEqual(found["function"]["name"], "read_file")
        self.assertEqual(found["function"]["arguments"], '{"path": "README.md"}')

    def test_changed_predecessor_result_does_not_replay(self):
        graph = DecisionGraph()
        graph.learn(self.messages(result="README.md\n"))
        graph.learn(self.messages(result="README.md\n"))
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "OTHER.md\n", {"read_file"}))
        self.assertIsNotNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))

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
        found = graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"})
        self.assertEqual(found["function"]["arguments"], '{"path": "B.md"}')

    def test_learn_new_does_not_double_count_history(self):
        graph = DecisionGraph()
        graph.learn_new(self.messages())
        graph.learn_new(self.messages())
        self.assertIsNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))
        graph.learn_new(self.messages() + self.messages())
        self.assertIsNotNone(graph.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))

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
        self.assertEqual(loaded.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"})["function"]["name"],
                          "read_file")
        self.assertIsNone(DecisionGraph.load(os.path.join(folder, "missing.json")).lookup(
            call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))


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
        self.assertIsNotNone(loaded.lookup(call("list_dir", {"path": "."}, "9"), "README.md\n", {"read_file"}))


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
        ])
        self.agent = LeanAgent("Ada", self.model, folder=self.folder, tools=Tools("", workspace=self.folder))
        self.agent.on_connect(Conn())

    async def test_repeated_pattern_skips_the_model_call(self):
        session = (await self.agent.new_session(".")).session_id
        # Three warm-up turns: the first listing differs once decision-graph.json exists in the
        # folder, so only the second listing result repeats exactly and reaches MIN_COUNT.
        for _ in range(3):
            await self.agent.prompt(session, [Block("list and read")])
        self.assertTrue(os.path.exists(graph_path(self.folder)), "the learned graph is persisted")
        before = len(self.model.scripts)
        await self.agent.prompt(session, [Block("list and read")])
        self.assertEqual(before - len(self.model.scripts), 2,
                         "the fourth turn makes only the list_dir and closing model calls")
        self.assertTrue(any("hello" in m["text"] for m in self.agent.stores[session].messages()
                            if m["role"] == "tool"))


if __name__ == "__main__":
    unittest.main()
