"""Deferred tool loading: non-essential tools are names only until ToolSearch loads them."""

import unittest

from harness.agent.models import AnthropicMessages
from harness.agent.tools import Tool, Tools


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
        # Full schema again (parameters present), where the stub had none.
        self.assertTrue(by_name["browser_read"]["function"]["parameters"].get("properties"))
        self.assertIs(by_name["computer_click"]["function"].get("defer_loading"), True)

    def test_deferral_off_by_default(self):
        by_name = {spec["function"]["name"]: spec for spec in Tools().specs()}
        self.assertNotIn("ToolSearch", by_name)
        self.assertTrue(by_name["browser_read"]["function"]["parameters"].get("properties"))

    def test_anthropic_body_keeps_defer_loading(self):
        model = AnthropicMessages("claude-test", "sk-test", "http://127.0.0.1:9")
        body = model._body([{"role": "user", "content": "Hi"}], False, [
            {"type": "function", "function": {"name": "browser_tabs", "description": "Tabs.",
                                              "parameters": {"type": "object"}, "defer_loading": True}}])
        self.assertIs(body["tools"][0].get("defer_loading"), True)


if __name__ == "__main__":
    unittest.main()
