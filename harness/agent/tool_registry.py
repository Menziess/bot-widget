"""Deferred tool registry.

H9: replace the always-included tool list with a registry of full schemas and a
search_tools tool that returns schemas on demand. The initial tool list sent to the
model is a small set of stubs (name + short description) plus search_tools. When the
model calls search_tools with tool names, it gets the full schemas back.

Already present and not rebuilt: spill.py, RESULT_STUB, FILL_SUMMARISE,
_skill_store/_brief.
"""


class ToolRegistry:
    """A name → full tool spec lookup. Built from the tool list at startup."""

    def __init__(self):
        self._specs: dict[str, dict] = {}

    def register(self, tool) -> None:
        """Register a Tool (or dict with spec) by name."""
        if hasattr(tool, "spec"):
            self._specs[tool.name] = tool.spec()

    def get(self, name: str) -> dict | None:
        """Return the full schema for *name*, or None."""
        return self._specs.get(name)

    def get_many(self, names: list[str]) -> list[dict]:
        """Return full schemas for the names that exist in the registry."""
        return [spec for name in names if (spec := self._specs.get(name)) is not None]

    def names(self) -> set[str]:
        return set(self._specs.keys())
