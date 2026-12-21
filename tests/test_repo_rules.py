"""When the working folder is a git repo, AGENTS.md and configured global rules ride in the prefix."""

import os
import shutil
import tempfile
import unittest

from harness.agent.context import build
from harness.agent.store import SessionStore
from harness.agent.workspace import load_turn_rules, rules_fingerprint


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


class RepoRules(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, ".git"))
        _write(os.path.join(self.repo, "AGENTS.md"), "REPO RULE yamllint")
        self.global_dir = os.path.join(self.tmp, "agents")
        os.makedirs(self.global_dir)
        _write(os.path.join(self.global_dir, "AGENTS.md"), "GLOBAL RULE DT-")
        self.addCleanup(os.environ.pop, "HARNESS_AGENT_RULES", None)
        self.addCleanup(os.environ.pop, "HARNESS_WORKSPACE", None)
        os.environ.pop("HARNESS_AGENT_RULES", None)

    def test_a_git_working_dir_loads_its_agents_md_and_configured_global_rules(self):
        os.environ["HARNESS_AGENT_RULES"] = self.global_dir
        text = load_turn_rules(self.repo)
        self.assertIn("REPO RULE yamllint", text)
        self.assertIn("GLOBAL RULE DT-", text)

    def test_a_folder_that_is_not_a_git_repo_does_not_load_global_rules(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        _write(os.path.join(plain, "AGENTS.md"), "PLAIN RULE")
        os.environ["HARNESS_AGENT_RULES"] = self.global_dir
        text = load_turn_rules(plain)
        self.assertIn("PLAIN RULE", text)
        self.assertNotIn("GLOBAL RULE DT-", text)

    def test_unset_global_path_adds_nothing(self):
        text = load_turn_rules(self.repo)
        self.assertIn("REPO RULE yamllint", text)
        self.assertNotIn("GLOBAL RULE DT-", text)
        self.assertNotIn("# Agent rules", text)

    def test_the_prefix_carries_the_rules_and_picks_up_a_changed_file(self):
        os.environ["HARNESS_AGENT_RULES"] = self.global_dir
        os.environ["HARNESS_WORKSPACE"] = self.repo
        store = SessionStore(os.path.join(self.tmp, "bot"))
        store.add("user", "hi")
        first = " ".join(m.get("content", "") for m in build(store, "Ada", workspace=self.repo))
        self.assertIn("REPO RULE yamllint", first)
        self.assertIn("GLOBAL RULE DT-", first)
        _write(os.path.join(self.repo, "AGENTS.md"), "REPO RULE changed")
        second = " ".join(m.get("content", "") for m in build(store, "Ada", workspace=self.repo))
        self.assertIn("REPO RULE changed", second)
        self.assertNotEqual(rules_fingerprint(self.repo), ())

    def test_a_full_repo_file_does_not_drop_the_global_rules(self):
        os.environ["HARNESS_RULES_MAX_CHARS"] = "80"
        self.addCleanup(os.environ.pop, "HARNESS_RULES_MAX_CHARS", None)
        os.environ["HARNESS_AGENT_RULES"] = self.global_dir
        _write(os.path.join(self.repo, "AGENTS.md"), "R" * 200)
        text = load_turn_rules(self.repo)
        self.assertIn("GLOBAL RULE DT-", text)

    def test_rules_stay_bounded(self):
        os.environ["HARNESS_RULES_MAX_CHARS"] = "80"
        self.addCleanup(os.environ.pop, "HARNESS_RULES_MAX_CHARS", None)
        os.environ["HARNESS_AGENT_RULES"] = self.global_dir
        _write(os.path.join(self.repo, "AGENTS.md"), "R" * 200)
        _write(os.path.join(self.global_dir, "AGENTS.md"), "G" * 200)
        text = load_turn_rules(self.repo)
        self.assertIn("R" * 80, text)
        self.assertIn("G" * 80, text)
        self.assertNotIn("R" * 81, text)
        self.assertNotIn("G" * 81, text)
