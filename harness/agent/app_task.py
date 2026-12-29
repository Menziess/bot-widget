"""use_app: a task in an app, carried out in a session of its own.

The conversation hands over the task and gets back the outcome and the steps. The session has only the desktop tools
and no history, so its prompt is small and the same every time, which a local model answers from its cache.
"""

import json

from harness.agent.turn import LoopDetector, Step

MAX_STEPS = 20
NAME = "use_app"

SPEC = {"type": "function", "function": {
    "name": NAME,
    "description": "Do a task in an app on this computer: open it, press its buttons, type, read its window. Give the "
                   "whole task in one call, with every value it needs. Answers what the app shows and the steps taken.",
    "parameters": {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]}}}

SYSTEM = (
    "You carry out one task in an app on this computer with the tools, then report. Plan all steps first. Open the app "
    "with computer_open, list its controls with accessibility and its app, then do everything in as few calls as "
    "possible: computer_press takes every control to press in names, in order. After each call check the window text "
    "it answers with. When it is not what the task needs, the app works differently from what you assumed: say to "
    "yourself how, from the controls it has and the text it shows, and start over with the right order. Never repeat "
    "a call that changed nothing. Never state a result the window did not show. Finish with at most two sentences in "
    "the language of the task.")


def desktop_tool(name: str) -> bool:
    return name == "accessibility" or name.startswith("computer_")


def delegated(specs: list) -> list:
    """The specs of the conversation: use_app in place of the desktop tools.

    The incoming order is kept (shared tools first): re-sorting would move the shared
    prefix of the tools block for every turn that delegates."""
    return [*([spec for spec in specs if not desktop_tool(spec["function"]["name"])]), SPEC]


async def run(agent, session_id: str, store, task: str) -> str:
    specs = [tool.spec() for name, tool in sorted(agent.tools.tools.items())
             if desktop_tool(name) and agent.tools.find(name) is not None]
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]
    loop = LoopDetector(repeats=3)
    steps: list = []
    for _ in range(MAX_STEPS):
        step, text = Step(), []
        async for kind, value in agent._events(session_id, messages, specs=specs):
            if kind == "tool_calls":
                step.calls = value
            elif kind == "text":
                text.append(value)
            elif kind == "thought":
                await agent._chunk(session_id, "thought", value)
        if session_id in agent._cancelled:
            return "The tool failed (use_app): the user stopped the turn."
        if not step.calls:
            return "".join(text).strip() + "\nSteps:\n" + "\n".join(steps)
        messages.append({"role": "assistant", "content": "", "tool_calls": step.calls})
        store.add("bot", "", calls=json.dumps(step.calls))  # kept to read back what it did
        results = []
        for call in step.calls:
            result = await agent._use_tool(session_id, store, call)
            results.append(result)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            function = call.get("function") or {}
            steps.append(f"- {function.get('name')} {json.dumps(json.loads(function.get('arguments') or '{}'))[:160]}"
                         f" -> {result[:200]}")
            if session_id in agent._cancelled:
                return "The tool failed (use_app): the user stopped the turn."
        if loop.check(step, results):
            break
    return "The tool failed (use_app): the task was not finished.\nSteps:\n" + "\n".join(steps)
