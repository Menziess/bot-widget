"""ask_bot reaches another bot of this widget, and a Grok bot only when it is listed."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from botwidget import config, gbot_reply
from harness.agent.tools import Tools


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


ADA = {"id": "acp:ada", "name": "Ada"}
BEA = {"id": "acp:bea", "name": "Bea"}


class Roster(unittest.TestCase):
    """Should list other bots of this widget, and outside names only from the config."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.old = config.CONFIG_PATH
        config.CONFIG_PATH = os.path.join(self.folder, "widget.json")
        config._config_read[:] = [None, {}]
        self.addCleanup(setattr, config, "CONFIG_PATH", self.old)
        self.addCleanup(lambda: config._config_read.__setitem__(slice(None), [None, {}]))
        self.face = os.environ.get("HARNESS_FACE")
        os.environ["HARNESS_FACE"] = "acp:ada"

        def restore():
            if self.face is None:
                os.environ.pop("HARNESS_FACE", None)
            else:
                os.environ["HARNESS_FACE"] = self.face
        self.addCleanup(restore)

    def test_a_grok_face_and_the_placeholder_are_not_inside(self):
        others, self_bot = gbot_reply.collect_faces(
            [ADA, BEA],
            [{"id": "grok:Nia", "name": "Nia"}, {"id": "unlinked", "name": "Bot"},
             {"id": "home", "name": "Home"}, BEA],
            "acp:ada")
        self.assertEqual([bot["id"] for bot in others], ["acp:bea", "home"])
        self.assertEqual(self_bot["name"], "Ada")

    def test_the_roster_comes_from_config_and_running_faces(self):
        config.save_widget_config(
            remote_control=True,
            acp_bots=[{"name": "Ada", "command": "true", "id": "ada"},
                      {"name": "Bea", "command": "true", "id": "bea"}],
            outside_bots=["Nia", "Bea"])
        config._config_read[:] = [None, {}]
        faces = {"faces": [
            ADA, BEA,
            {"id": "grok:Nia", "name": "Nia"},
            {"id": "unlinked", "name": "Bot"},
            {"id": "home", "name": "Home"},
        ]}
        with mock.patch("botwidget.remote.try_call", return_value=faces) as called:
            others, outside, self_bot = gbot_reply.split_roster()
        called.assert_called_once()
        self.assertEqual([bot["name"] for bot in others], ["Bea", "Home"])
        self.assertEqual(outside, ["Nia"])
        self.assertEqual(self_bot["id"], "acp:ada")

    def test_running_faces_stay_unread_until_remote_control_is_on(self):
        config.save_widget_config(acp_bots=[
            {"name": "Ada", "command": "true", "id": "ada"},
            {"name": "Bea", "command": "true", "id": "bea"},
        ])
        config._config_read[:] = [None, {}]
        with mock.patch("botwidget.remote.try_call") as called:
            others, outside, _self = gbot_reply.split_roster()
        called.assert_not_called()
        self.assertEqual([bot["name"] for bot in others], ["Bea"])
        self.assertEqual(outside, [])

    def test_outside_bots_is_saved_and_blank_when_absent(self):
        self.assertEqual(gbot_reply.outside_bots({}), [])
        self.assertEqual(gbot_reply.outside_bots({"outside_bots": "Nia"}), [])
        config.save_widget_config(outside_bots=["Nia"])
        config._config_read[:] = [None, {}]
        self.assertEqual(config.widget_config()["outside_bots"], ["Nia"])
        self.assertIn("outside_bots", config.SETTING_KEYS)


class Routing(unittest.TestCase):
    """Should deliver inside this widget, and use gbot only for a listed outside name."""

    def setUp(self):
        self.face = os.environ.get("HARNESS_FACE")
        os.environ["HARNESS_FACE"] = "acp:ada"

        def restore():
            if self.face is None:
                os.environ.pop("HARNESS_FACE", None)
            else:
                os.environ["HARNESS_FACE"] = self.face
        self.addCleanup(restore)

    def test_an_inside_bot_is_asked_in_its_chat(self):
        sent = []

        def inside(bot, text, origin):
            sent.append((bot["id"], text, origin))

        def outside(*_args, **_kwargs):
            raise AssertionError("gbot was used")

        text = gbot_reply.ask_bot("bea", "ping", roster=([BEA], ["Nia"], ADA),
                                  deliver_inside=inside, outside_ask=outside)
        self.assertEqual(sent, [("acp:bea", "ping", "acp:ada")])
        self.assertIn("Bea", text)

    def test_a_bot_cannot_ask_itself_even_when_the_name_is_listed_outside(self):
        def outside(*_args, **_kwargs):
            raise AssertionError("gbot was used")

        with self.assertRaises(ValueError) as raised:
            gbot_reply.ask_bot("Ada", "ping", roster=([], ["Ada"], ADA), outside_ask=outside)
        self.assertIn("itself", str(raised.exception))

    def test_an_unlisted_name_is_not_sent_through_the_webhook(self):
        called = []
        with self.assertRaises(ValueError) as raised:
            gbot_reply.ask_bot("General", "ping", roster=([BEA], [], ADA),
                               outside_ask=lambda *args, **kwargs: called.append(args))
        self.assertEqual(called, [])
        self.assertIn("Bea", str(raised.exception))
        self.assertNotIn("webhook", str(raised.exception).lower())

    def test_a_configured_outside_name_uses_the_gbot_route(self):
        called = []

        def outside(bot, text, **kwargs):
            called.append((bot, text, kwargs.get("origin")))

        text = gbot_reply.ask_bot("general", "ping", roster=([BEA], ["General"], ADA), outside_ask=outside)
        self.assertEqual(called, [("General", "ping", "acp:ada")])
        self.assertIn("General", text)


class Delivery(unittest.TestCase):
    """Should bring the other face's answer back, and say so when it never comes."""

    def setUp(self):
        self.face = os.environ.get("HARNESS_FACE")
        os.environ["HARNESS_FACE"] = "acp:ada"

        def restore():
            if self.face is None:
                os.environ.pop("HARNESS_FACE", None)
            else:
                os.environ["HARNESS_FACE"] = self.face
        self.addCleanup(restore)
        self.clock = Clock()
        self.got = []

    def ask(self, call, timeout_s=5):
        gbot_reply.ask_bot(
            "Bea", "ping", block=True, roster=([BEA], [], ADA), timeout_s=timeout_s,
            deliver=lambda origin, text: self.got.append((origin, text)) or True,
            call=call, sleep=self.clock.sleep, now=self.clock.now)

    def test_the_answer_comes_back_into_the_asking_chat(self):
        reads = {"n": 0}

        def call(path, body=None):
            if body is not None:
                return {"ok": True}
            reads["n"] += 1
            if reads["n"] == 1:
                return {"messages": [{"role": "user", "text": "old"}], "active": False, "approvals": []}
            if self.clock.t < 2:
                return {"messages": [{"role": "user", "text": "old"}, {"role": "user", "text": "ping"}],
                        "active": True, "approvals": []}
            return {"messages": [
                {"role": "user", "text": "old"},
                {"role": "user", "text": "ping"},
                {"role": "bot", "text": "pong"},
            ], "active": False, "approvals": []}

        self.ask(call)
        self.assertEqual(self.got, [("acp:ada", "pong")])

    def test_a_quiet_bot_is_reported(self):
        def call(path, body=None):
            if body is not None:
                return {"ok": True}
            return {"messages": [{"role": "user", "text": "old"}], "active": True, "approvals": []}

        self.ask(call, timeout_s=2)
        self.assertEqual(self.got, [("acp:ada", "No reply from Bea within 2s.")])

    def test_a_face_that_is_not_running_is_reported(self):
        def call(path, body=None):
            return {"error": "no running bot 'acp:bea'"}

        self.ask(call)
        self.assertEqual(self.got, [("acp:ada", "no running bot 'acp:bea'")])


class Offered(unittest.TestCase):
    """Should hide ask_bot until there is someone to ask, and then name those bots."""

    def test_ask_bot_is_hidden_when_there_is_nobody_to_ask(self):
        with mock.patch("botwidget.gbot_reply.split_roster", return_value=([], [], None)):
            tools = Tools()
            self.assertIsNone(tools.find("ask_bot"))
            self.assertNotIn("ask_bot", {spec["function"]["name"] for spec in tools.specs()})

    def test_the_offered_spec_stays_short_and_the_line_names_the_targets(self):
        others = [BEA]
        with mock.patch("botwidget.gbot_reply.split_roster", return_value=(others, ["Nia"], ADA)):
            tools = Tools()
            tool = tools.find("ask_bot")
            self.assertIsNotNone(tool)
            spec = next(item for item in tools.specs() if item["function"]["name"] == "ask_bot")
            line = gbot_reply.ask_context_line()
        text = spec["function"]["description"]
        self.assertLessEqual(len(text), 80)
        self.assertEqual(text, tool.description)
        # The roster lives in the system line, not in the spec.
        self.assertIn("Bea", line)
        self.assertIn("Nia", line)
        self.assertNotIn("General", line)
        self.assertNotIn("Bea", text)


if __name__ == "__main__":
    unittest.main()
