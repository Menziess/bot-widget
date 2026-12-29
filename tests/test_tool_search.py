"""Deferred tool loading: non-essential tools are names only until ToolSearch loads them."""

import asyncio
import tempfile
import unittest

from harness.agent.models import AnthropicMessages
from harness.agent.tools import Tool, Tools
from harness.agent.turn import Turn


class DeferLoading(unittest.TestCase):
    def test_spec_marks_defer_loading_only_when_set(self):
        plain = Tool("x", "Do x.", {"type": "object"}, lambda _: "ok").spec()
        deferred = Tool("y", "Do y.", {"type": "object"}, lambda _: "ok", defer_loading=True).spec()
        self.assertNotIn("defer_loading", plain["function"])
        self.assertIs(deferred["function"]["defer_loading"], True)

    def test_deferred_specs_are_stubs_and_core_stays_full(self):
        tools = Tools(defer_tools=True)
        by_name = {spec["function"]["name"]: spec for spec in tools.specs()}
        self.assertIn("ToolSearch", by_name)
        self.assertIs(by_name["browser_tabs"]["function"].get("defer_loading"), True)
        self.assertEqual(by_name["browser_tabs"]["function"]["parameters"],
                         {"type": "object", "properties": {}})
        self.assertNotIn("defer_loading", by_name["read_file"]["function"])

    def test_tool_search_promotes_only_matches(self):
        tools = Tools(defer_tools=True)
        by_name = {spec["function"]["name"]: spec for spec in tools.specs()}
        self.assertIs(by_name["browser_tabs"]["function"].get("defer_loading"), True)
        answer = tools._tool_search({"query": "browser"})
        self.assertIn("browser_tabs", answer)
        self.assertNotIn("computer_click", answer)
        by_name = {spec["function"]["name"]: spec for spec in tools.specs()}
        # Full schema again (parameters present, defer_loading cleared), where the stub had none.
        self.assertTrue(by_name["browser_read"]["function"]["parameters"].get("properties"))
        self.assertNotIn("defer_loading", by_name["browser_read"]["function"])
        self.assertIs(by_name["computer_click"]["function"].get("defer_loading"), True)

    def test_trimmed_turn_keeps_tool_search_with_deferred_stubs(self):
        # Should keep ToolSearch whenever a deferred stub survives trimming,
        # on a hinted turn and on a named turn alike, so a stub is never offered
        # without the way to load its full schema.
        by_name = {spec["function"]["name"]: spec for spec in
                    Tools(defer_tools=True).specs(Turn(user_text="Click the button", offered=set()))}
        self.assertIn("ToolSearch", by_name)
        self.assertIs(by_name["computer_click"]["function"].get("defer_loading"), True)
        self.assertEqual(by_name["computer_click"]["function"]["parameters"],
                         {"type": "object", "properties": {}})

        with tempfile.TemporaryDirectory() as folder:
            tools = Tools("", workspace=folder, defer_tools=True)
            asyncio.run(tools.start())
            by_name = {spec["function"]["name"]: spec for spec in
                       tools.specs(Turn(user_text="Show git status", offered=set()))}
            self.assertIn("ToolSearch", by_name)
            self.assertIs(by_name["git_status"]["function"].get("defer_loading"), True)
            self.assertEqual(by_name["git_status"]["function"]["parameters"],
                             {"type": "object", "properties": {}})
            tools._tool_search({"query": "git"})
            by_name = {spec["function"]["name"]: spec for spec in tools.specs()}
            self.assertNotIn("defer_loading", by_name["git_status"]["function"])
            self.assertTrue(by_name["git_status"]["function"]["parameters"].get("properties"))

    def test_deferral_off_by_default(self):
        specs = Tools().specs()
        by_name = {spec["function"]["name"]: spec for spec in specs}
        self.assertNotIn("ToolSearch", by_name)
        self.assertTrue(by_name["browser_read"]["function"]["parameters"].get("properties"))
        # No request without a ToolSearch tool carries defer_loading, on any tool.
        self.assertFalse(any("defer_loading" in spec["function"] for spec in specs))

    def test_workspace_tools_carry_no_defer_loading_without_deferral(self):
        from harness.agent.workspace import EditStore, workspace_builtins
        specs = [tool.spec() for tool in workspace_builtins("/tmp", EditStore())]
        self.assertFalse(any("defer_loading" in spec["function"] for spec in specs))
        self.assertTrue(next(spec for spec in specs
                             if spec["function"]["name"] == "git_status")["function"]["parameters"].get("properties"))

    def test_flagged_tool_is_stripped_when_deferral_is_off(self):
        tools = Tools()
        tools.add(Tool("custom_tool", "Do it.", {"type": "object", "properties": {"x": {"type": "string"}}},
                      lambda _: "ok", defer_loading=True))
        by_name = {spec["function"]["name"]: spec for spec in tools.specs()}
        self.assertNotIn("defer_loading", by_name["custom_tool"]["function"])
        self.assertTrue(by_name["custom_tool"]["function"]["parameters"].get("properties"))

    def test_anthropic_body_keeps_defer_loading(self):
        model = AnthropicMessages("claude-test", "sk-test", "http://127.0.0.1:9")
        body = model._body([{"role": "user", "content": "Hi"}], False, [
            {"type": "function", "function": {"name": "browser_tabs", "description": "Tabs.",
                                              "parameters": {"type": "object"}, "defer_loading": True}}])
        self.assertIs(body["tools"][0].get("defer_loading"), True)


if __name__ == "__main__":
    unittest.main()
