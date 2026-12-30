"""Memoized background extract: a new turn must not rescan the older text.

`build_prefix` used to re-run the regex extract over every older message on every
build. The extract is now cached per store by the oldest message, the budget, the
keep-turn count and how many older messages it covered, so one new message extracts
only the message that newly aged into the older set.
"""

import shutil
import tempfile
import unittest
from unittest import mock

from harness.agent import context
from harness.agent.store import SessionStore


class BackgroundExtractMemo(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = SessionStore(self.dir)
        self.addCleanup(self.store.close)
        for i in range(26):
            self.store.add("user", f"remember PROJECT-X{i} budget {42 + i}")
            self.store.add("bot", f"noted PROJECT-X{i} budget {42 + i}")

    def _build(self):
        return context.build(self.store, "Ada", model_window=32000)

    def test_second_build_with_one_new_message_does_not_rescan_older_text(self):
        """One new message extracts only the newly-older message, not the whole older set."""
        with mock.patch.object(context, "_build_background",
                                 wraps=context._build_background) as extract:
            self._build()
            self.assertEqual(extract.call_count, 1)
            first_args = extract.call_args[0][0]
            self.assertIn("PROJECT-X0", first_args[0]["text"])
            self.store.add("user", "remember NEWEST-TOKEN-99")
            built = self._build()
        self.assertEqual(extract.call_count, 2, "the newly-older message needs one more extract")
        delta = extract.call_args[0][0]
        self.assertEqual(len(delta), 1, "only the message that aged into the older set is rescanned")
        self.assertIn("PROJECT-X14", delta[0]["text"])
        self.assertNotIn("PROJECT-X0", delta[0]["text"])
        text = "\n".join(m["content"] for m in built)
        self.assertIn("PROJECT-X0", text, "the cached lines from the first build stay")
        self.assertIn("PROJECT-X14", text, "the newly-older message joins the extract")

    def test_summary_drops_the_background_cache(self):
        """A summary landing drops the cache, so a later no-summary build extracts afresh."""
        with mock.patch.object(context, "_build_background",
                                 wraps=context._build_background) as extract:
            self._build()
            self.assertEqual(extract.call_count, 1)
            self.store.set_summary("PROJECT-X0 budget 42")
            self._build()
            self.assertEqual(extract.call_count, 1, "no extract runs while a summary is present")
            self.store.set("summary", "")
            self._build()
        self.assertEqual(extract.call_count, 2, "the dropped cache is rebuilt, not reused")


if __name__ == "__main__":
    unittest.main()
