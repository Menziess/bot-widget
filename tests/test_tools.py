"""ToolRegistry: lazy, cached spec building, and per-turn hide."""

import unittest

from harness.agent.tools import Tool, ToolRegistry, Tools


def _tool(name):
    return Tool(name, f"Do {name}.", {"type": "object", "properties": {}}, lambda _args: "ok")


class RegistryLaziness(unittest.TestCase):
    def test_factory_is_not_run_until_a_spec_is_requested(self):
        """Should build the Tool only on the first spec() call, not on register()."""
        built = []

        def factory():
            built.append("alpha")
            return _tool("alpha")

        registry = ToolRegistry()
        registry.register("alpha", factory)
        self.assertEqual(built, [])
        self.assertEqual(registry.spec("alpha")["function"]["name"], "alpha")
        self.assertEqual(built, ["alpha"])
        registry.spec("alpha")
        self.assertEqual(built, ["alpha"], "the factory runs once, the spec is cached")

    def test_register_accepts_a_tool_instance(self):
        """Should cache a registered Tool instance's spec without rebuilding it."""
        registry = ToolRegistry()
        registry.add(_tool("beta"))
        self.assertIs(registry.spec("beta"), registry.spec("beta"))


class RegistryCache(unittest.TestCase):
    def test_specs_returns_the_same_list_and_dicts_while_unchanged(self):
        """Should return the same cached list object and the same dicts across turns."""
        registry = ToolRegistry()
        registry.add(_tool("beta"))
        registry.add(_tool("alpha"))
        first = registry.specs()
        second = registry.specs()
        self.assertIs(first, second)
        self.assertEqual([spec["function"]["name"] for spec in first], ["alpha", "beta"])
        self.assertIs(first[0], second[0])
        self.assertIs(first[1], second[1])

    def test_tools_specs_reuse_cached_dicts_across_turns(self):
        """Should return the same spec dict objects from Tools.specs() on a new turn."""
        tools = Tools()
        first = {spec["function"]["name"]: spec for spec in tools.specs()}
        tools.reset_used()  # a new turn
        second = {spec["function"]["name"]: spec for spec in tools.specs()}
        self.assertIs(first["read_file"], second["read_file"])
        self.assertIs(first["list_dir"], second["list_dir"])


class RegistryHide(unittest.TestCase):
    def test_hide_removes_only_for_that_turn(self):
        """Should drop a hidden tool from specs() until the next hide() call, keeping its cached spec."""
        registry = ToolRegistry()
        registry.add(_tool("alpha"))
        registry.add(_tool("beta"))
        before = registry.specs()
        alpha_spec = registry.spec("alpha")

        registry.hide(["alpha"])
        hidden = registry.specs()
        self.assertIsNot(hidden, before)
        self.assertEqual([spec["function"]["name"] for spec in hidden], ["beta"])
        self.assertIs(hidden[0], registry.spec("beta"))

        registry.hide([])  # the next turn re-hides from scratch
        restored = registry.specs()
        self.assertEqual([spec["function"]["name"] for spec in restored], ["alpha", "beta"])
        self.assertIs(restored[0], alpha_spec, "hide kept the cached dict")

    def test_hide_matches_globs(self):
        """Should hide every tool whose name matches a glob pattern."""
        registry = ToolRegistry()
        for name in ("browser_tabs", "browser_read", "read_file"):
            registry.add(_tool(name))
        registry.hide(["browser_*"])
        self.assertEqual([spec["function"]["name"] for spec in registry.specs()], ["read_file"])

    def test_tools_hide_keeps_the_next_turn_intact(self):
        """Should hide through Tools.hide() without losing tools for the next turn."""
        tools = Tools()
        tools.hide(["browser_*"])
        self.assertNotIn("browser_tabs", {spec["function"]["name"] for spec in tools.specs()})
        tools.hide([])
        self.assertIn("browser_tabs", {spec["function"]["name"] for spec in tools.specs()})

    def test_discard_removes_the_spec(self):
        """Should drop a discarded tool from specs() and from its cache."""
        registry = ToolRegistry()
        registry.add(_tool("alpha"))
        registry.discard("alpha")
        self.assertEqual(registry.specs(), [])
        with self.assertRaises(KeyError):
            registry.spec("alpha")


if __name__ == "__main__":
    unittest.main()
