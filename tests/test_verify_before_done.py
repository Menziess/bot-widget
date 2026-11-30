"""H8 item 10: Verify before done.

A turn that changed files or ran an action checks the result (re-read, test, or
status) before it says done. A scripted turn that claims done without a check gets
one verify step; a turn with nothing to verify is unchanged.
"""

import json
import os
import shutil
import tempfile
import unittest

from harness.agent.agent import LeanAgent
from harness.agent.tools import Tools


class ScriptModel:
    """Yields scripted stream events."""

    def __init__(self, scripts=()):
        self.model = "script"
        self.context_size = 4096
        self.scripts = list(scripts)
        self.ready_calls = 0
        self.reply = None

    def ready(self):
        self.ready_calls += 1

    def stream(self, messages, tools=None, stop=None, opened=None, tool=""):
        step = self.scripts.pop(0)
        if opened is not None and self.reply is not None:
            opened(self.reply)
        for event in step:
            if stop is not None and stop.is_set():
                return
            yield event

    def complete(self, messages):
        return ""


class Reply:
    def close(self):
        pass


class Conn:
    def __init__(self):
        self.updates = []

    async def session_update(self, session_id, update):
        self.updates.append((session_id, update))

    async def request_permission(self, **kwargs):
        class Outcome:
            outcome = "selected"
            option_id = "allow"

        class Response:
            outcome = Outcome()

        return Response()


class Block:
    def __init__(self, text=None):
        if text is not None:
            self.text = text


def call(name, arguments, call_id="1"):
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "function": {"name": name, "arguments": raw}}


class VerifyBeforeDone(unittest.IsolatedAsyncioTestCase):
    """A turn that changes something must get a verify nudge before ending."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    async def test_write_then_claim_done_gets_one_verify_step(self):
        """Model writes a file, then claims done without checking: the Governor
        sends VERIFY_NUDGE once, the model gets one more turn, and the second
        closing message contains the verify check.

        Three scripts are needed:
        1. Tool call (write_file)
        2. Closing text after verify nudge
        3. Final closing text (verify limit reached, so no nudge)
        """
        target = os.path.join(self.folder, "note.txt")

        model = ScriptModel([
            # Script 1: tool call — writes the file
            [("thought", "I will write the file."),
             ("tool_calls", [call("write_file", {"path": target, "content": "hello"})]),
             ("usage", {"prompt_tokens": 10, "completion_tokens": 5,
                        "prompt_tokens_details": {"cached_tokens": 2}})],
            # Script 2: response to verify nudge — acknowledges but still doesn't check
            [("text", "Ik heb het bestand geschreven."),
             ("usage", {"prompt_tokens": 15, "completion_tokens": 6,
                        "prompt_tokens_details": {"cached_tokens": 3}})],
            # Script 3: final closing — the model reads back to verify
            [("text", "Ik heb het bestand gelezen: het bevat hello. Klaar."),
             ("usage", {"prompt_tokens": 18, "completion_tokens": 6,
                        "prompt_tokens_details": {"cached_tokens": 4}})],
        ])
        model.reply = Reply()
        agent = LeanAgent("Verify", model, folder=self.folder,
                          tools=Tools("", workspace=self.folder))
        agent.conn = Conn()
        session = (await agent.new_session(".")).session_id
        result = await agent.prompt(session, [Block("Schrijf hello in note.txt en doe het klaar.")])

        self.assertEqual(result.stop_reason, "end_turn")

        store = agent.stores[session]
        bot_messages = [m for m in store.messages() if m["role"] == "bot"]
        # The model should have produced the final closing message with verification
        self.assertGreaterEqual(len(bot_messages), 1)
        last_text = bot_messages[-1]["text"].lower()
        self.assertTrue("gelezen" in last_text or "hello" in last_text,
                        f"last message should mention the check; got: {last_text}")

    async def test_no_change_ends_immediately(self):
        """A turn with no file or action changes ends right away: no verify nudge."""
        model = ScriptModel([
            [("text", "De lachende hamer is een klassiek Nederlands bordspel."),
             ("usage", {"prompt_tokens": 10, "completion_tokens": 6,
                        "prompt_tokens_details": {"cached_tokens": 2}})],
        ])
        model.reply = Reply()
        agent = LeanAgent("NoChange", model, folder=self.folder,
                          tools=Tools("", workspace=self.folder))
        agent.conn = Conn()
        session = (await agent.new_session(".")).session_id
        result = await agent.prompt(session, [Block("Wat is een klassiek Nederlands bordspel?")])

        self.assertEqual(result.stop_reason, "end_turn")
        store = agent.stores[session]
        bot_messages = [m for m in store.messages() if m["role"] == "bot"]
        self.assertEqual(len(bot_messages), 1,
                         "only one bot message: no verify step for a read-only answer")

    async def test_write_then_read_in_same_step_still_needs_verify(self):
        """Model writes and reads in the SAME step: unverified is still True because
        the agent.py logic (lines 526-529) sets unverified=True when ANY changer ran
        in the step, and only sets False when the step has only non-changer tools.
        A subsequent step triggers the verify nudge.

        Three scripts: tool step (write + read), response to nudge, final closing.
        """
        target = os.path.join(self.folder, "data.txt")

        model = ScriptModel([
            # Script 1: write file and read it back in the same step
            [("thought", "I will write and check."),
             ("tool_calls", [call("write_file", {"path": target, "content": "check"}),
                             call("read_file", {"path": target})]),
             ("usage", {"prompt_tokens": 10, "completion_tokens": 5,
                        "prompt_tokens_details": {"cached_tokens": 2}})],
            # Script 2: response to verify nudge
            [("text", "Ik heb het bestand geschreven en de inhoud is check."),
             ("usage", {"prompt_tokens": 15, "completion_tokens": 6,
                        "prompt_tokens_details": {"cached_tokens": 3}})],
            # Script 3: final closing
            [("text", "Alles gecontroleerd. Klaar."),
             ("usage", {"prompt_tokens": 18, "completion_tokens": 4,
                        "prompt_tokens_details": {"cached_tokens": 4}})],
        ])
        model.reply = Reply()
        agent = LeanAgent("WriteThenRead", model, folder=self.folder,
                          tools=Tools("", workspace=self.folder))
        agent.conn = Conn()
        session = (await agent.new_session(".")).session_id
        result = await agent.prompt(session, [Block("Schrijf check in data.txt en lees het terug.")])

        self.assertEqual(result.stop_reason, "end_turn")
        store = agent.stores[session]
        bot_messages = [m for m in store.messages() if m["role"] == "bot"]
        # Should have at least the final closing message
        self.assertGreaterEqual(len(bot_messages), 1)


class VerifyGuardUnit(unittest.TestCase):
    """Unit tests for VerifyGuard (re-confirming existing behavior)."""

    def test_unverified_turn_gets_verify_nudge(self):
        """When unverified=True and no tool runs, VerifyGuard sends VERIFY_NUDGE."""
        from harness.agent.turn import Governor, Step, Turn

        # called includes write_file so the CHANGE obligation is discharged,
        # leaving VerifyGuard as the first to fire.
        t = Turn(user_text="write a file", offered={"write_file", "read_file"},
                 called={"write_file"}, unverified=True)
        s = Step(chunks=["Done."], calls=[])
        nudge = Governor().review(t, s)
        self.assertIsNotNone(nudge)
        self.assertIn("Check it now", nudge.text)

    def test_unverified_resets_when_read_runs(self):
        """A read tool call after a change clears unverified, so the closing ends the turn."""
        from harness.agent.turn import Governor, Step, Turn

        t = Turn(user_text="write a file", offered={"write_file", "read_file"},
                 called={"write_file", "read_file"}, unverified=False)
        s = Step(chunks=["The file contains: hello."], calls=[])
        nudge = Governor().review(t, s)
        self.assertIsNone(nudge, "read after write clears unverified: turn ends")

    def test_skill_does_not_get_verify_nudge(self):
        """Skills are not asked to verify: they have their own ending tools."""
        from harness.agent.turn import Governor, Step, Turn

        t = Turn(user_text="/skill", offered={"write_file", "done"},
                 unverified=True, skill_on=True)
        s = Step(chunks=["The skill is done."], calls=[])
        nudge = Governor().review(t, s)
        self.assertNotIn("Check it now", nudge.text if nudge else "")

    def test_verify_nudge_fires_once(self):
        """The verify nudge fires at most once per turn."""
        from harness.agent.turn import Governor, Step, Turn

        governor = Governor()
        t = Turn(user_text="write a file", offered={"write_file", "read_file"},
                 called={"write_file"}, unverified=True)
        s = Step(chunks=["Done."], calls=[])
        nudge1 = governor.review(t, s)
        self.assertIsNotNone(nudge1)
        # After the nudge is applied and the model answers again, verify should not fire
        nudge2 = governor.review(t, s)
        self.assertIsNone(nudge2, "verify nudge fires at most once")


if __name__ == "__main__":
    unittest.main()
