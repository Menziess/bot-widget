"""Raw transcript logging with SQLite FTS5 search.

Each turn is stored as a row with an FTS5 index, and can be searched with
search_log() and read back with read_turn(). The goal is that facts dropped
by condensation can still be found.
"""

import os
import tempfile
import unittest


class TestTranscript(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmpdir, "transcript.sqlite")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_turns_are_logged_with_fts5_index(self):
        """A turn with text can be logged and found by FTS5 search."""
        from harness.agent.transcript import TranscriptLog
        
        log = TranscriptLog(self.db_path)
        
        # Log a turn with a specific fact that might be dropped by condensation
        log.add_turn(
            role="user",
            text="The secret password is PINEAPPLE-42",
            tool_name=None,
            file_paths=None,
            exit_code=None,
            step_number=1
        )
        
        # Search should find it
        results = log.search("PINEAPPLE")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["role"], "user")
        self.assertIn("PINEAPPLE-42", results[0]["text"])
        
        log.close()

    def test_search_log_returns_top_snippets_with_turn_ids(self):
        """search_log returns snippets with turn ids, not full text."""
        from harness.agent.transcript import TranscriptLog
        
        log = TranscriptLog(self.db_path)
        
        long_text = "x" * 10000 + " NEEDLE " + "y" * 10000
        log.add_turn("user", long_text, None, None, None, 1)
        
        results = log.search_log("NEEDLE")
        self.assertEqual(len(results), 1)
        self.assertIn("turn_id", results[0])
        self.assertIn("snippet", results[0])
        # Snippet should be short, not the full 20000 chars
        self.assertLess(len(results[0]["snippet"]), 500)
        
        log.close()

    def test_read_turn_returns_raw_turn(self):
        """read_turn returns the complete raw turn text."""
        from harness.agent.transcript import TranscriptLog
        
        log = TranscriptLog(self.db_path)
        
        long_text = "x" * 10000 + " FACT-XYZ " + "y" * 10000
        log.add_turn("assistant", long_text, None, None, None, 1)
        
        results = log.search("FACT-XYZ")
        self.assertEqual(len(results), 1)
        turn_id = results[0]["turn_id"]
        
        turn = log.read_turn(turn_id)
        self.assertEqual(turn["text"], long_text)
        self.assertEqual(turn["role"], "assistant")
        
        log.close()

    def test_filters_by_tool_name_work(self):
        """Can filter search results by tool name."""
        from harness.agent.transcript import TranscriptLog
        
        log = TranscriptLog(self.db_path)
        
        log.add_turn("user", "ran ls command", "shell", None, None, 1)
        log.add_turn("user", "read config file", "read_file", None, None, 2)
        
        results = log.search("command", tool="shell")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["tool_name"], "shell")
        
        results = log.search("config", tool="read_file")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["tool_name"], "read_file")
        
        log.close()

    def test_filters_by_file_path_work(self):
        """Can filter search results by file paths touched."""
        from harness.agent.transcript import TranscriptLog
        
        log = TranscriptLog(self.db_path)
        
        log.add_turn("user", "edited main.py", "write_file", ["main.py"], None, 1)
        log.add_turn("user", "edited config.yaml", "write_file", ["config.yaml"], None, 2)
        
        results = log.search("edited", path="main.py")
        self.assertEqual(len(results), 1)
        
        results = log.search("edited", path="config.yaml")
        self.assertEqual(len(results), 1)
        
        log.close()

    def test_filters_by_exit_code_work(self):
        """Can filter by exit code (0 for success, non-zero for error)."""
        from harness.agent.transcript import TranscriptLog
        
        log = TranscriptLog(self.db_path)
        
        log.add_turn("user", "command succeeded", "shell", None, 0, 1)
        log.add_turn("user", "command failed", "shell", None, 1, 2)
        
        results = log.search("command", exit_code=0)
        self.assertEqual(len(results), 1)
        
        results = log.search("command", exit_code=1)
        self.assertEqual(len(results), 1)
        
        log.close()

    def test_fact_dropped_by_condensation_can_be_found(self):
        """The main use case: a fact dropped from context can still be searched."""
        from harness.agent.transcript import TranscriptLog
        
        log = TranscriptLog(self.db_path)
        
        # User mentions a unique fact
        log.add_turn("user", "My project code is ZEBRA-99 and I work in Amsterdam", None, None, None, 1)
        
        # Simulate condensation: the fact is lost from the model's view
        # But the transcript still has it
        
        # Later, search finds it
        results = log.search("ZEBRA")
        self.assertEqual(len(results), 1)
        self.assertIn("ZEBRA-99", results[0]["text"])
        
        log.close()

    def test_step_number_is_stored_and_retrieved(self):
        """Step number is stored with the turn."""
        from harness.agent.transcript import TranscriptLog
        
        log = TranscriptLog(self.db_path)
        
        log.add_turn("user", "step 1", None, None, None, 1)
        log.add_turn("user", "step 2", None, None, None, 2)
        log.add_turn("user", "step 3", None, None, None, 3)
        
        results = log.search("step")
        self.assertEqual(len(results), 3)
        
        turn = log.read_turn(results[0]["turn_id"])
        self.assertEqual(turn["step_number"], 1)
        
        log.close()


if __name__ == "__main__":
    unittest.main()
