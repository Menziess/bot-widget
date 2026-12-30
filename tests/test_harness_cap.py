"""Mid-truncation of oversized tool results: one cap() for built-ins, workspace and MCP tools."""

import os
import shutil
import tempfile
import unittest

from harness.agent.tools import Tool, ToolError, Tools, _cap_path, cap


class CapEnv(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for key, value in (("HARNESS_SPILL_DIR", self.dir), ("HARNESS_TOOL_OUTPUT_LIMIT", "1000")):
            os.environ[key] = value
            self.addCleanup(os.environ.pop, key, None)


class Cap(CapEnv):
    def test_a_500k_result_is_capped_with_head_tail_and_a_spill_file(self):
        text = "HEAD" + "x" * 500000 + "TAIL"
        shown = cap(text, 1000, name="big")
        self.assertLessEqual(len(shown), 1000)
        self.assertTrue(shown.startswith("HEAD"))
        self.assertTrue(shown.endswith("TAIL"))
        self.assertIn("chars cut", shown)
        path = _cap_path(shown)
        self.assertTrue(path)
        self.assertIn(path, shown)
        with open(path) as fh:
            self.assertEqual(fh.read(), text)

    def test_under_the_limit_is_byte_identical_and_writes_nothing(self):
        self.assertEqual(cap("hello", 1000), "hello")
        self.assertEqual(cap("x" * 1000, 1000), "x" * 1000)
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_zero_limit_turns_capping_off(self):
        self.assertEqual(cap("y" * 5000, 0), "y" * 5000)

    def test_capping_twice_changes_nothing(self):
        text = "HEAD" + "x" * 50000 + "TAIL"
        self.assertEqual(cap(cap(text, 1000, name="big"), 1000, name="big"), cap(text, 1000, name="big"))


class ToolCap(CapEnv):
    def test_a_tool_returning_500k_chars_is_capped_and_spilled(self):
        tool = Tool("big", "Return a huge result.", {"type": "object", "properties": {}},
                    lambda _a: "HEAD" + "x" * 500000 + "TAIL")
        shown = tool.run({})
        self.assertLessEqual(len(shown), 1000)
        self.assertTrue(shown.startswith("HEAD") and shown.endswith("TAIL"))
        path = _cap_path(shown)
        self.assertTrue(path)
        with open(path) as fh:
            self.assertEqual(fh.read(), "HEAD" + "x" * 500000 + "TAIL")

    def test_a_tool_under_the_limit_is_byte_identical(self):
        tool = Tool("small", "Return a short result.", {"type": "object", "properties": {}},
                    lambda _a: "hello")
        self.assertEqual(tool.run({}), "hello")


class McpCap(CapEnv, unittest.IsolatedAsyncioTestCase):
    async def test_the_mcp_caller_caps_through_the_same_function(self):
        class Session:
            async def call_tool(self, name, arguments):
                class Part:
                    text = "HEAD" + "x" * 500000 + "TAIL"

                class Result:
                    content = [Part()]
                    isError = False

                return Result()

        shown = await Tools._caller("echo", Session())({})
        self.assertLessEqual(len(shown), 1000)
        self.assertTrue(shown.startswith("HEAD") and shown.endswith("TAIL"))
        self.assertTrue(_cap_path(shown))

    async def test_the_mcp_caller_still_raises_an_error_result(self):
        class Session:
            async def call_tool(self, name, arguments):
                class Part:
                    text = ""

                class Result:
                    content = [Part()]
                    isError = True

                return Result()

        with self.assertRaises(ToolError):
            await Tools._caller("x", Session())({})


if __name__ == "__main__":
    unittest.main()
