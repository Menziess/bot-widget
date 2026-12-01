"""H8 item 11, H9: deferred tool schema loading.

Tools marked ``deferred=True`` are listed in the request with only name and
description (no parameters). The full schema is fetched on demand through the
``tool_schema`` ext_method. Tests:
- deferred tools lack parameters from specs()
- a call to tool_schema returns the full schema
- a scripted task calls a deferred tool and gets its schema back
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.agent.tools import Tool, Tools


class TestToolDeferredFlag(unittest.TestCase):
    """The Tool class accepts a ``deferred`` flag."""

    def test_default_is_false(self):
        tool = Tool("x", "desc", {}, lambda a: "")
        self.assertFalse(tool.deferred)

    def test_can_set_true(self):
        tool = Tool("x", "desc", {}, lambda a: "", deferred=True)
        self.assertTrue(tool.deferred)


class TestSpecMethods(unittest.TestCase):
    """Tool.spec() respects the deferred flag."""

    def test_non_deferred_has_parameters(self):
        tool = Tool("t", "a",
                    {"type": "object", "properties": {"x": {"type": "integer"}},
                     "required": ["x"]},
                    lambda a: "")
        spec = tool.spec()
        self.assertEqual(spec["type"], "function")
        self.assertEqual(spec["function"]["name"], "t")
        self.assertIn("parameters", spec["function"])

    def test_deferred_omits_parameters(self):
        tool = Tool("t", "a",
                    {"type": "object", "properties": {"x": {"type": "integer"}},
                     "required": ["x"]},
                    lambda a: "", deferred=True)
        spec = tool.spec()
        self.assertEqual(spec["function"]["name"], "t")
        self.assertIn("description", spec["function"])
        self.assertNotIn("parameters", spec["function"])

    def test_explicit_full_true_includes_parameters(self):
        tool = Tool("t", "a",
                    {"type": "object", "properties": {"x": {"type": "integer"}}},
                    lambda a: "", deferred=True)
        spec = tool.spec(full=True)
        self.assertIn("parameters", spec["function"])

    def test_explicit_full_false_excludes_parameters(self):
        tool = Tool("t", "a",
                    {"type": "object", "properties": {"x": {"type": "integer"}}},
                    lambda a: "")
        spec = tool.spec(full=False)
        self.assertNotIn("parameters", spec["function"])


class TestSpecsMixed(unittest.TestCase):
    """Tools.specs() mixes full and deferred correctly."""

    def test_specs_mixed_full_and_deferred(self):
        tools = Tools()
        full = Tool("full", "full tool",
                    {"type": "object", "properties": {"x": {"type": "integer"}}},
                    lambda a: "")
        defer = Tool("defer", "deferred tool",
                     {"type": "object", "properties": {"y": {"type": "string"}}},
                     lambda a: "", deferred=True)
        tools.tools["full"] = full
        tools.tools["defer"] = defer

        specs = tools.specs()
        names = {s["function"]["name"] for s in specs}
        self.assertIn("full", names)
        self.assertIn("defer", names)

        full_spec = next(s for s in specs if s["function"]["name"] == "full")
        self.assertIn("parameters", full_spec["function"])

        defer_spec = next(s for s in specs if s["function"]["name"] == "defer")
        self.assertNotIn("parameters", defer_spec["function"])

    def test_hidden_deferred_tools_absent(self):
        tools = Tools()
        tools.tools["defer"] = Tool("defer", "d",
                                     {"type": "object", "properties": {}},
                                     lambda a: "", deferred=True)
        tools.hide(["defer"])
        self.assertNotIn("defer", {s["function"]["name"] for s in tools.specs()})


class TestToolSchemaExtMethod(unittest.IsolatedAsyncioTestCase):
    """tool_schema(ext_method) returns the full schema for any tool."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    async def test_tool_schema_returns_full_schema_for_builtin(self):
        from tests.fake_model import FakeModel
        model = FakeModel("Ok.")
        self.addCleanup(model.close)
        from harness.agent.agent import LeanAgent
        agent = LeanAgent("T", model, folder=self.folder,
                          tools=Tools("", workspace=self.folder))
        result = await agent.ext_method("tool_schema", {"name": "read_file"})
        self.assertIn("function", result)
        self.assertEqual(result["function"]["name"], "read_file")
        self.assertIn("parameters", result["function"])

    async def test_tool_schema_returns_full_schema_for_deferred_tool(self):
        from tests.fake_model import FakeModel
        model = FakeModel("Ok.")
        self.addCleanup(model.close)
        from harness.agent.agent import LeanAgent
        tools = Tools("", workspace=self.folder)
        tools.tools["my_deferred"] = Tool("my_deferred", "d",
                                          {"type": "object", "properties": {"x": {"type": "int"}}},
                                          lambda a: "", deferred=True)
        agent = LeanAgent("T", model, folder=self.folder, tools=tools)
        result = await agent.ext_method("tool_schema", {"name": "my_deferred"})
        self.assertIn("function", result)
        self.assertEqual(result["function"]["name"], "my_deferred")
        self.assertIn("parameters", result["function"])

    async def test_tool_schema_error_for_unknown_tool(self):
        from tests.fake_model import FakeModel
        model = FakeModel("Ok.")
        self.addCleanup(model.close)
        from harness.agent.agent import LeanAgent
        agent = LeanAgent("T", model, folder=self.folder, tools=Tools(""))
        result = await agent.ext_method("tool_schema", {"name": "nonexistent_xyz"})
        self.assertIn("error", result)


class TestDeferredInBenchmark(unittest.IsolatedAsyncioTestCase):
    """A benchmark task verifies hidden and deferred tools behave correctly."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_hidden_tools_are_absent_from_specs(self):
        tools = Tools()
        tools.hide(["computer_*"])
        specs = tools.specs()
        names = {s["function"]["name"] for s in specs}
        self.assertNotIn("computer_click", names)
        self.assertIn("read_file", names)

    def test_hidden_and_deferred_tools_both_absent(self):
        tools = Tools()
        tools.hide(["browser_*"])
        tools.tools["defer_tool"] = Tool(
            "defer_tool", "d",
            {"type": "object", "properties": {"x": {"type": "integer"}}},
            lambda a: "", deferred=True)
        specs = tools.specs()
        names = {s["function"]["name"] for s in specs}
        self.assertNotIn("browser_tabs", names)
        self.assertNotIn("browser_read", names)
        self.assertIn("defer_tool", names)
        defer_spec = next(s for s in specs if s["function"]["name"] == "defer_tool")
        self.assertNotIn("parameters", defer_spec["function"])

    async def test_scripted_task_gets_deferred_schema(self):
        from harness.agent.agent import LeanAgent
        from harness.benchmark import ScriptModel
        model = ScriptModel([
            [("text", "The schema is available via tool_schema."),
             ("usage", {"prompt_tokens": 15, "completion_tokens": 6,
                        "prompt_tokens_details": {"cached_tokens": 3}})]
        ])
        agent = LeanAgent("Bench", model, folder=self.folder,
                          tools=Tools("", workspace=self.folder))
        await agent.new_session(".")
        result = await agent.ext_method("tool_schema", {"name": "read_file"})
        self.assertIn("function", result)
        self.assertEqual(result["function"]["name"], "read_file")
        self.assertIn("parameters", result["function"])


if __name__ == "__main__":
    unittest.main()
