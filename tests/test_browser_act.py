"""browser_act: click, fill, scroll and go to an address in a Chrome tab, one action at a time, after Accept."""

import json
import unittest
from unittest import mock

from harness.agent.agent import LeanAgent
from harness.agent.tools import ToolError, Tools, browser_act
from harness.browser_local import Cdp


class Scripted:
    def __init__(self, replies=()):
        self.calls = []
        self.replies = list(replies)

    def __call__(self, method, params, session_id):
        self.calls.append((method, params))
        return self.replies.pop(0) if self.replies else {}


class FakeTab:
    def __init__(self, clicked=True, filled="ok"):
        self.calls = []
        self.clicked, self.filled = clicked, filled

    def click_text(self, text):
        self.calls.append(("click", text))
        return self.clicked

    def fill_text(self, label, value):
        self.calls.append(("fill", label, value))
        return self.filled

    def scroll(self, dy):
        self.calls.append(("scroll", dy))

    def goto_url(self, url):
        self.calls.append(("goto", url))

    def title(self):
        return "After"

    def release(self):
        pass


class FakeBrowser:
    def __init__(self, tab):
        self.tab = tab
        self.tabs = [{"id": "a", "title": "Shop", "url": "https://shop.test"},
                     {"id": "b", "title": "Mail", "url": "https://mail.test"}]
        self.used = []

    def list_tabs(self):
        return self.tabs

    def use_tab(self, target_id):
        self.used.append(target_id)
        return self.tab


class Act(unittest.TestCase):
    def run_act(self, arguments, tab):
        with mock.patch("harness.browser_local.attach", return_value=FakeBrowser(tab)):
            return browser_act(arguments)

    def test_each_action_reaches_the_tab_that_was_named(self):
        tab = FakeTab()
        browser = FakeBrowser(tab)
        with mock.patch("harness.browser_local.attach", return_value=browser):
            said = browser_act({"action": "click", "text": "Buy", "title": "mail"})
            browser_act({"action": "fill", "text": "Email", "value": "a@b.test"})
            browser_act({"action": "scroll"})
            browser_act({"action": "goto", "url": "https://x.test/"})
        self.assertEqual(said, "ok. The tab is now titled 'After'.", "the answer shows whether the page reacted")
        self.assertEqual(tab.calls, [("click", "Buy"), ("fill", "Email", "a@b.test"), ("scroll", 600),
                                     ("goto", "https://x.test/")])
        self.assertEqual(browser.used, ["b", "a", "a", "a"], "a title picks the tab, none means the first")

    def test_a_miss_says_what_to_do_and_a_password_is_never_filled(self):
        with self.assertRaisesRegex(ToolError, "no link or button"):
            self.run_act({"action": "click", "text": "Nope"}, FakeTab(clicked=False))
        with self.assertRaisesRegex(ToolError, "no field"):
            self.run_act({"action": "fill", "text": "x", "value": "y"}, FakeTab(filled="none"))
        with self.assertRaisesRegex(ToolError, "password"):
            self.run_act({"action": "fill", "text": "Password", "value": "y"}, FakeTab(filled="password"))
        for bad in ({"action": "click"}, {"action": "fill", "text": "x"}, {"action": "goto", "url": "file:///etc/passwd"},
                    {"action": "dance"}):
            with self.subTest(bad=bad), self.assertRaises(ToolError):
                self.run_act(bad, FakeTab())

    def test_no_chrome_gives_the_same_error_as_the_other_browser_tools(self):
        with mock.patch("harness.browser_local.attach", side_effect=ConnectionError("refused")):
            with self.assertRaisesRegex(ToolError, "Chrome is not listening"):
                browser_act({"action": "scroll"})


class Page(unittest.TestCase):
    def test_a_label_and_a_value_travel_as_quoted_data(self):
        socket = Scripted([{"result": {"value": "ok"}}])
        self.assertEqual(Cdp(socket).fill_text("E-mail", "x'); alert(1); ('"), "ok")
        expression = socket.calls[0][1]["expression"]
        self.assertIn(json.dumps("x'); alert(1); ('"), expression)
        self.assertIn("type === 'password'", expression)

    def test_scroll_is_a_number(self):
        socket = Scripted()
        Cdp(socket).scroll("300")
        self.assertIn("window.scrollBy(0, 300)", socket.calls[0][1]["expression"])


class Approval(unittest.TestCase):
    def test_it_writes_so_it_asks_and_a_saved_yes_lasts_only_the_session(self):
        tool = Tools().find("browser_act")
        self.assertTrue(tool.writes)
        agent = LeanAgent.__new__(LeanAgent)
        agent.rules, agent.tools = mock.Mock(), mock.Mock(workspace="")
        rules, save = agent._always("browser_act", {"action": "click"})
        self.assertEqual(rules, ["browser_act"])
        save()
        agent.rules.allow_for_session.assert_called_once_with("browser_act")
        agent.rules.remember.assert_not_called()


if __name__ == "__main__":
    unittest.main()
