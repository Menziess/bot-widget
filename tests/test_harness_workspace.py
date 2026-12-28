"""H3 workspace-scoped tools: containment, secrets, search, git, shell, edit/undo, context rules."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from harness.agent.store import SessionStore
from harness.agent.tools import ToolError
from harness.agent.workspace import (
    PERMISSION_MODES,
    EditStore,
    _git_run,
    _is_secret_dir,
    _is_secret_name,
    _is_secret_path,
    _safe_walk,
    _ws_diff,
    _ws_list,
    _ws_read,
    _ws_write,
    find_files,
    load_workspace_rules,
    outside_workspace,
    resolve_workspace,
    search_files,
    shell_retry,
    shell_run,
    workspace_builtins,
)

# ── Helpers ───────────────────────────────────────────────────────────

def _mktmp(*subdirs):
    """Create a temp dir and return its path."""
    return os.path.join(tempfile.mkdtemp(), *subdirs)


def _write(path, content="x"):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as fh:
        fh.write(content)


# ── Containment ───────────────────────────────────────────────────────

class ShellRetry(unittest.TestCase):
    def test_runs_again_until_it_succeeds(self):
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch("harness.agent.workspace.time.sleep") as nap:
            script = os.path.join(folder, "once.py")
            with open(script, "w") as f:
                f.write("import os, sys\nif not os.path.exists('n'):\n    open('n', 'w').close()\n    sys.exit(1)\nprint('up')\n")
            command = f'"{sys.executable}" once.py'
            self.assertEqual(shell_retry(folder, command, 10), "up")
            nap.assert_called_once()

    def test_without_wait_it_runs_once_and_fails(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(ToolError):
            shell_retry(folder, "exit 1", 0)


class Containment(unittest.TestCase):
    def test_resolve_workspace_returns_realpath(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        resolved = resolve_workspace(folder)
        self.assertIsInstance(resolved, str)
        self.assertEqual(resolved, os.path.realpath(folder))

    def test_resolve_workspace_empty_returns_none(self):
        self.assertIsNone(resolve_workspace(""))
        self.assertIsNone(resolve_workspace(None))
        self.assertIsNone(resolve_workspace("   "))

    def test_resolve_workspace_not_a_dir_returns_none(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.unlink, path)
        self.assertIsNone(resolve_workspace(path))

    def test_outside_workspace_sees_dotdot_and_symlinks(self):
        folder = os.path.realpath(tempfile.mkdtemp())
        other = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, other, True)
        os.symlink(other, os.path.join(folder, "link"))
        self.assertFalse(outside_workspace(folder, "sub/a.txt"))
        self.assertTrue(outside_workspace(folder, os.path.join(other, "x.txt")))
        self.assertTrue(outside_workspace(folder, "../x.txt"))
        self.assertTrue(outside_workspace(folder, "link/x.txt"))


# ── Secrets ───────────────────────────────────────────────────────────

class Secrets(unittest.TestCase):
    def test_secret_names_and_ordinary_names(self):
        secret = (
            ".env", ".env.production", ".env.local",
            "server.key", "cert.pem", "my-key.key",
            "id_rsa", "id_ed25519", "id_dsa", ".netrc",
        )
        ordinary = (".env.example", ".env.template", "README.md", "note.txt", "data.csv")
        for name in secret:
            with self.subTest(name=name):
                self.assertTrue(_is_secret_name(name))
        for name in ordinary:
            with self.subTest(name=name):
                self.assertFalse(_is_secret_name(name))

    def test_secret_directories_are_denied(self):
        self.assertTrue(_is_secret_dir(".ssh"))
        self.assertTrue(_is_secret_dir(".gnupg"))
        self.assertTrue(_is_secret_dir(".aws"))
        self.assertFalse(_is_secret_dir("src"))
        self.assertFalse(_is_secret_dir(".git"))

    def test_is_secret_path_checks_subtree(self):
        self.assertTrue(_is_secret_path("/home/user/.ssh/id_rsa"))
        self.assertTrue(_is_secret_path("/home/user/.ssh/config"))
        self.assertTrue(_is_secret_path("/home/user/.aws/credentials"))
        self.assertFalse(_is_secret_path("/home/user/project/src/main.py"))

    def test_search_skips_secret_files(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "normal.txt"), "contains TOKEN")
        _write(os.path.join(folder, ".env"), "SECRET_TOKEN=abc")
        result = search_files(folder, "TOKEN")
        self.assertIn("normal.txt", result)
        self.assertNotIn(".env", result)

    def test_search_skips_secret_directories(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        ssh_dir = os.path.join(folder, ".ssh")
        os.makedirs(ssh_dir)
        _write(os.path.join(ssh_dir, "id_rsa"), "secret-key")
        _write(os.path.join(folder, "main.py"), "import config")
        result = search_files(folder, "secret-key")
        self.assertTrue(result.startswith("(no matches"))

    def test_list_dir_skips_secrets(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "a.txt"))
        _write(os.path.join(folder, ".env"))
        os.makedirs(os.path.join(folder, ".ssh"))
        listing = _ws_list(folder, folder)
        self.assertIn("a.txt", listing)
        self.assertNotIn(".env", listing)
        self.assertNotIn(".ssh", listing)

    def test_read_file_refuses_secrets(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, ".env"), "SECRET=abc")
        with self.assertRaises(ToolError):
            _ws_read(folder, ".env")


# ── Search ────────────────────────────────────────────────────────────

class SearchFiles(unittest.TestCase):
    def test_search_finds_text_in_file(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "a.txt"), "hello world\nfoo bar")
        result = search_files(folder, "world")
        self.assertIn("a.txt", result)
        self.assertIn("hello world", result)

    def test_search_returns_no_matches_when_absent(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "a.txt"), "hello")
        result = search_files(folder, "xyz")
        self.assertEqual(result, f"(no matches in {folder})")

    def test_search_can_look_in_another_folder_than_the_workspace(self):
        workspace, elsewhere = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, workspace, True)
        self.addCleanup(shutil.rmtree, elsewhere, True)
        _write(os.path.join(elsewhere, "a.txt"), "needle")
        self.assertIn("needle", search_files(workspace, "needle", path=elsewhere))
        self.assertIn("no matches", search_files(workspace, "needle"))

    def test_search_limit_is_respected(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        for i in range(20):
            _write(os.path.join(folder, f"f{i}.txt"), "MATCH")
        result = search_files(folder, "MATCH", limit=5)
        self.assertIn("MATCH", result)
        self.assertNotIn("f5.txt", result)

    @unittest.skipIf(os.name == "nt", "named pipes are POSIX")
    def test_search_skips_a_pipe_instead_of_blocking_on_it(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        os.mkfifo(os.path.join(folder, "a.pipe"))
        _write(os.path.join(folder, "b.txt"), "needle")
        self.assertIn("b.txt", search_files(folder, "needle"))

    def test_search_stops_at_its_time_budget_and_says_so(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "a.txt"), "hello")
        with unittest.mock.patch("harness.agent.workspace.SEARCH_SECONDS", -1):
            self.assertIn("search stopped", search_files(folder, "needle"))


# ── Safe walk ─────────────────────────────────────────────────────────

class GitInAnotherFolder(unittest.TestCase):
    def test_the_git_tools_read_the_repository_in_path_and_the_descriptions_do_not_claim_a_limit(self):
        repo, workspace = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, repo, True)
        self.addCleanup(shutil.rmtree, workspace, True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        _write(os.path.join(repo, "a.txt"), "x")
        tools = {tool.name: tool for tool in workspace_builtins(workspace, EditStore())}
        self.assertIn("a.txt", tools["git_status"].run({"path": repo}))
        with self.assertRaises(ToolError):
            tools["git_status"].run({})  # the working folder is not a repository
        for name, tool in tools.items():
            self.assertNotIn("inside the workspace", tool.description, name)

    def test_git_tools_say_where_they_looked_and_list_child_repos(self):
        workspace = tempfile.mkdtemp()
        child_repo = os.path.join(workspace, "myrepo")
        self.addCleanup(shutil.rmtree, workspace, True)
        os.makedirs(child_repo)
        subprocess.run(["git", "init", "-q"], cwd=child_repo, check=True)
        tools = {tool.name: tool for tool in workspace_builtins(workspace, EditStore())}
        with self.assertRaises(ToolError) as caught:
            tools["git_status"].run({})
        msg = str(caught.exception)
        self.assertIn(workspace, msg)
        self.assertIn("path", msg)
        self.assertIn(child_repo, msg)

    def test_a_missing_repo_lists_nearby_checkouts_not_a_fixed_projects_folder(self):
        parent = tempfile.mkdtemp()
        tried = os.path.join(parent, "notes")
        child = os.path.join(tried, "child-repo")
        sibling = os.path.join(parent, "sibling-repo")
        worktree = os.path.join(tried, "worktree-repo")
        decoy = os.path.join(os.environ["HOME"], "Projects", "secret-repo")
        self.addCleanup(shutil.rmtree, parent, True)
        self.addCleanup(shutil.rmtree, os.path.join(os.environ["HOME"], "Projects"), True)
        for path in (child, sibling, worktree, decoy):
            os.makedirs(path)
        subprocess.run(["git", "init", "-q"], cwd=child, check=True)
        subprocess.run(["git", "init", "-q"], cwd=sibling, check=True)
        subprocess.run(["git", "init", "-q"], cwd=decoy, check=True)
        with open(os.path.join(worktree, ".git"), "w", encoding="utf-8") as fh:
            fh.write("gitdir: /nowhere\n")
        tools = {tool.name: tool for tool in workspace_builtins(tried, EditStore())}
        with self.assertRaises(ToolError) as caught:
            tools["git_status"].run({})
        msg = str(caught.exception)
        self.assertIn(tried, msg)
        self.assertIn(child, msg)
        self.assertIn(sibling, msg)
        self.assertIn(worktree, msg)
        self.assertNotIn("secret-repo", msg)


class DeleteErrors(unittest.TestCase):
    def test_a_delete_that_cannot_happen_says_which_path_and_why(self):
        from harness.agent.tools import trash_file
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        missing, inner = os.path.join(folder, "gone.txt"), os.path.join(folder, "sub")
        os.makedirs(inner)
        with self.assertRaises(ToolError) as caught:
            trash_file(missing)
        self.assertEqual(str(caught.exception), f"{missing} does not exist")
        with self.assertRaises(ToolError) as caught:
            trash_file(inner)
        self.assertIn("is a folder", str(caught.exception))


class FindFiles(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        _write(os.path.join(self.folder, "Projects", "bot-widget", "README.md"), "x")
        _write(os.path.join(self.folder, "Projects", "other", "notes.txt"), "x")
        _write(os.path.join(self.folder, ".hidden", "bot-widget-copy", "a.txt"), "x")
        _write(os.path.join(self.folder, "node_modules", "bot-widget-dep", "a.txt"), "x")
        _write(os.path.join(self.folder, "Projects", ".env"), "TOKEN=1")

    def test_a_plain_word_finds_folders_and_files_by_name_anywhere_under_the_path(self):
        result = find_files("", "bot-widget", path=self.folder).splitlines()
        self.assertEqual(result, [os.path.join(self.folder, "Projects", "bot-widget") + "/"])

    def test_the_search_stops_at_the_first_level_with_a_match(self):
        _write(os.path.join(self.folder, "Projects", "bot-widget", "deep", "bot-widget-notes.txt"), "x")
        result = find_files("", "bot-widget", path=self.folder).splitlines()
        self.assertEqual(result, [os.path.join(self.folder, "Projects", "bot-widget") + "/"])

    def test_a_glob_is_used_as_given_and_case_is_ignored(self):
        self.assertIn("README.md", find_files("", "READ*.MD", path=self.folder))

    def test_secret_files_are_not_listed_and_nothing_found_says_where_it_looked(self):
        self.assertNotIn("Projects", find_files("", ".env", path=self.folder))
        self.assertIn(f"nothing named zzz in {os.path.realpath(self.folder)}", find_files("", "zzz", path=self.folder))

    def test_the_limit_and_the_time_budget_stop_the_walk(self):
        for name in ("a.md", "b.md", "c.md"):
            _write(os.path.join(self.folder, name), "x")
        self.assertEqual(len(find_files("", "*.md", limit=2, path=self.folder).splitlines()), 2)
        with unittest.mock.patch("harness.agent.workspace.SEARCH_SECONDS", -1):
            self.assertIn("search stopped", find_files("", "zzz", path=self.folder))


class SafeWalk(unittest.TestCase):
    def test_walk_skips_secret_dirs(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        ssh_dir = os.path.join(folder, ".ssh")
        os.makedirs(ssh_dir)
        _write(os.path.join(ssh_dir, "key"))
        results = list(_safe_walk(folder))
        for dirpath, files in results:
            self.assertNotIn(".ssh", dirpath)
            for f in files:
                self.assertNotIn("key", f)


# ── Write / Edit ──────────────────────────────────────────────────────

class Containment_Separators(unittest.TestCase):
    def test_a_windows_path_is_inside_with_backslashes_and_any_case_and_not_beside_it(self):
        import ntpath
        from unittest import mock

        from harness.agent import workspace
        with mock.patch.object(workspace.os, "path", ntpath):
            self.assertTrue(workspace._contains("C:\\Users\\Me\\work", "C:\\Users\\Me\\work\\sub\\a.txt"))
            self.assertTrue(workspace._contains("C:\\Users\\Me\\work", "c:\\users\\me\\WORK"))
            self.assertFalse(workspace._contains("C:\\Users\\Me\\work", "C:\\Users\\Me\\work-other\\a.txt"))
            self.assertFalse(workspace._contains("C:\\Users\\Me\\work", "D:\\work\\a.txt"))


class Delete(unittest.TestCase):
    def test_a_file_moves_to_the_trash_and_nothing_else_can_be_deleted(self):
        from unittest import mock

        from harness.agent import tools, workspace
        folder, trash = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, trash, True)
        with open(os.path.join(folder, "a.txt"), "w") as fh:
            fh.write("keep me")
        os.mkdir(os.path.join(folder, "sub"))
        with mock.patch.object(tools, "TRASH", trash):
            self.assertIn("Moved", workspace._ws_delete(folder, "a.txt"))
            self.assertFalse(os.path.exists(os.path.join(folder, "a.txt")))
            with open(os.path.join(trash, os.listdir(trash)[0])) as fh:
                self.assertEqual(fh.read(), "keep me")
            for bad in ("sub", "missing.txt"):
                with self.assertRaises(ToolError):
                    workspace._ws_delete(folder, bad)


class EditWrite(unittest.TestCase):
    def test_write_inside_workspace_works(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        result = _ws_write(folder, "note.txt", "hello")
        self.assertIn("Wrote", result)
        with open(os.path.join(folder, "note.txt")) as fh:
            self.assertEqual(fh.read(), "hello")

    def test_reading_and_listing_work_in_any_folder_but_not_in_private_ones(self):
        folder, other = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, other, True)
        _write(os.path.join(other, "a.txt"), "hi")
        os.mkdir(os.path.join(other, ".ssh"))
        self.assertEqual(_ws_read(folder, os.path.join(other, "a.txt")), "1: hi")
        self.assertIn("a.txt", _ws_list(folder, other))
        with self.assertRaises(ToolError):
            _ws_list(folder, os.path.join(other, ".ssh"))

    def test_write_outside_works_the_agent_asks_first(self):
        folder, other = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, other, True)
        _ws_write(folder, os.path.join(other, "x.txt"), "x")
        self.assertEqual(Path(os.path.join(other, "x.txt")).read_text(), "x")

    def test_write_secret_is_refused(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with self.assertRaises(ToolError):
            _ws_write(folder, ".env", "SECRET=abc")

    def test_edit_store_record_and_undo(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "a.txt")
        _write(path, "original")
        edit = EditStore()
        _ws_write(folder, "a.txt", "new content")
        with open(path) as fh:
            self.assertEqual(fh.read(), "new content")
        real = os.path.realpath(path)
        edit.record(real, b"original")
        edit.undo(real)
        with open(path) as fh:
            self.assertEqual(fh.read(), "original")

    def test_undo_missing_path_raises(self):
        edit = EditStore()
        with self.assertRaises(ToolError):
            edit.undo("/tmp/nope")

    def test_diff_shows_changes(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "a.txt"), "line1\nline2\n")
        diff = _ws_diff(folder, "a.txt", "line1\nchanged\n")
        self.assertIn("-", diff)
        self.assertIn("+", diff)
        self.assertIn("line2", diff)
        self.assertIn("changed", diff)


# ── Edit staleness guard ────────────────────────────────────────────

def _bump_mtime(path):
    info = os.stat(path)
    os.utime(path, (info.st_atime + 2, info.st_mtime + 2))


class EditStalenessGuard(unittest.TestCase):
    def _tools(self, folder, store):
        return {t.name: t for t in workspace_builtins(folder, EditStore(store), store)}

    def test_edit_after_external_change_is_refused_once_and_succeeds_after_reread(self):
        folder, store_dir = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, store_dir, True)
        path = os.path.join(folder, "a.txt")
        _write(path, "one\ntwo\n")
        tools = self._tools(folder, SessionStore(store_dir))
        self.assertIn("two", tools["read_file"].run({"path": "a.txt"}))
        _write(path, "one\nTWO\n")
        _bump_mtime(path)
        # A fresh EditStore on the same session store still knows the read state: it is in meta, not memory.
        tools = self._tools(folder, SessionStore(store_dir))
        refused = tools["edit"].run({"path": "a.txt", "old_string": "two", "new_string": "2"})
        self.assertTrue(refused.startswith("file changed since last read (mtime "), refused)
        self.assertIn("re-read before editing", refused)
        self.assertEqual(Path(path).read_text(), "one\nTWO\n")  # unchanged
        # Retrying without a fresh read is still stale.
        self.assertIn("file changed since last read", tools["edit"].run(
            {"path": "a.txt", "old_string": "TWO", "new_string": "2"}))
        tools["read_file"].run({"path": "a.txt"})
        out = tools["edit"].run({"path": "a.txt", "old_string": "TWO", "new_string": "2"})
        self.assertIn("+2", out)
        self.assertEqual(Path(path).read_text(), "one\n2\n")
        # A successful edit also refreshes the record: a later external change is guarded too.
        _write(path, "one\n2\nthree\n")
        _bump_mtime(path)
        self.assertIn("file changed since last read",
                      tools["edit"].run({"path": "a.txt", "old_string": "three", "new_string": "3"}))

    def test_edit_without_any_prior_read_is_unaffected(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "a.txt"), "one\ntwo\n")
        tools = {t.name: t for t in workspace_builtins(folder, EditStore())}
        out = tools["edit"].run({"path": "a.txt", "old_string": "two", "new_string": "2"})
        self.assertIn("+2", out)
        self.assertEqual(Path(os.path.join(folder, "a.txt")).read_text(), "one\n2\n")

    def test_the_refusal_counts_as_a_tool_result_not_an_exception(self):
        folder, store_dir = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.addCleanup(shutil.rmtree, store_dir, True)
        path = os.path.join(folder, "a.txt")
        _write(path, "one\ntwo\n")
        tools = self._tools(folder, SessionStore(store_dir))
        tools["read_file"].run({"path": "a.txt"})
        _write(path, "one\nTWO\n")
        _bump_mtime(path)
        result = tools["edit"].run({"path": "a.txt", "old_string": "two", "new_string": "2"})
        self.assertIsInstance(result, str)
        self.assertIn("file changed since last read", result)
        self.assertEqual(Path(path).read_text(), "one\nTWO\n")


# ── Git tools ─────────────────────────────────────────────────────────

class GitTools(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        # Init a repo. Not through os.system and a shell redirect: cmd on Windows has no /dev/null.
        _write(os.path.join(self.folder, "README.md"), "hello")
        for args in (["init", "-q"], ["config", "user.email", "test@test.com"], ["config", "user.name", "Test"],
                     ["add", "-A"], ["commit", "-m", "init"]):
            subprocess.run(["git", *args], cwd=self.folder, capture_output=True, check=True)

    def test_git_status_works(self):
        result = _git_run(self.folder, ["status"])
        self.assertIn("nothing to commit", result.lower())

    def test_git_log_works(self):
        result = _git_run(self.folder, ["log", "--max-count=1"])
        self.assertIn("init", result)

    def test_git_diff_on_clean_repo(self):
        result = _git_run(self.folder, ["diff"])
        self.assertIn("(clean)", result)

    def test_git_push_is_refused(self):
        with self.assertRaises(ToolError):
            _git_run(self.folder, ["push"])

    def test_git_reset_hard_is_refused(self):
        with self.assertRaises(ToolError):
            _git_run(self.folder, ["reset", "--hard"])

    def test_git_clean_is_refused(self):
        with self.assertRaises(ToolError):
            _git_run(self.folder, ["clean"])

    def test_git_checkout_dash_dash_is_refused(self):
        with self.assertRaises(ToolError):
            _git_run(self.folder, ["checkout", "--", "README.md"])


# ── Shell ─────────────────────────────────────────────────────────────

class ShellTools(unittest.TestCase):
    def test_shell_echo_works(self):
        result = shell_run(tempfile.gettempdir(), "echo hello")
        self.assertIn("hello", result)

    @unittest.skipIf(os.name == "nt", "process groups and sh are POSIX")
    def test_a_timeout_stops_what_the_command_started_and_says_where_long_commands_go(self):
        marker = tempfile.mktemp(prefix="bw-timeout-")
        self.addCleanup(lambda: os.path.exists(marker) and os.remove(marker))
        command = f"(sleep 2; echo late > {marker}) & sleep 30"
        with self.assertRaises(ToolError) as caught:
            shell_run(tempfile.gettempdir(), command, timeout=1)
        self.assertIn("shell_background", str(caught.exception))
        import time
        time.sleep(2.5)
        self.assertFalse(os.path.exists(marker), "the child of the shell was stopped as well")

    def test_shell_git_push_is_refused(self):
        with self.assertRaises(ToolError):
            shell_run("/tmp", "git push origin main")

    def test_shell_git_reset_is_refused(self):
        with self.assertRaises(ToolError):
            shell_run("/tmp", "git reset --hard HEAD")

    def test_shell_rm_rf_is_refused(self):
        with self.assertRaises(ToolError):
            shell_run("/tmp", "rm -rf /tmp")

    def test_a_long_failure_keeps_head_tail_and_spill_path(self):
        spills = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, spills, True)
        os.environ["HARNESS_SPILL_DIR"] = spills
        self.addCleanup(os.environ.pop, "HARNESS_SPILL_DIR", None)
        code = ("import sys; [print(f'line {i}', file=sys.stderr) for i in range(2000)]; "
                "print('FINAL-ERROR-LINE', file=sys.stderr); sys.exit(1)")
        with self.assertRaises(ToolError) as caught:
            shell_run(tempfile.gettempdir(), f"{sys.executable} -c \"{code}\"")
        text = str(caught.exception)
        self.assertTrue(text.startswith("shell failed (1): line 0"), text[:80])
        self.assertIn("FINAL-ERROR-LINE", text)
        self.assertIn("omitted", text)
        self.assertIn(spills, text)
        self.assertLess(len(text), 2000)
        paths = [os.path.join(spills, name) for name in os.listdir(spills)]
        self.assertEqual(len(paths), 1)
        with open(paths[0]) as fh:
            full = fh.read()
        self.assertIn("line 1999", full)
        self.assertIn("FINAL-ERROR-LINE", full)

    def test_a_short_failure_is_byte_identical(self):
        code = "import sys; sys.stderr.write('x' * 50); sys.exit(1)"
        with self.assertRaises(ToolError) as caught:
            shell_run(tempfile.gettempdir(), f"{sys.executable} -c \"{code}\"")
        self.assertEqual(str(caught.exception), "shell failed (1): " + "x" * 50)


# ── Context rules ─────────────────────────────────────────────────────

class WorkspaceRules(unittest.TestCase):
    def test_loads_agents_md(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "AGENTS.md"), "project rules here")
        rules = load_workspace_rules(folder)
        self.assertIn("AGENTS.md", rules)
        self.assertIn("project rules here", rules)

    def test_loads_claude_md_when_no_agents(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "CLAUDE.md"), "claude rules")
        rules = load_workspace_rules(folder)
        self.assertIn("claude rules", rules)

    def test_missing_file_is_fine(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        rules = load_workspace_rules(folder)
        self.assertEqual(rules, "")

    def test_does_not_load_secret_rules_file(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        # A file named .env.example is allowed, but .env is secret.
        _write(os.path.join(folder, ".env"), "SECRET=abc")
        rules = load_workspace_rules(folder)
        self.assertEqual(rules, "")

    def test_size_capped(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        big = "x" * 20000
        _write(os.path.join(folder, "AGENTS.md"), big)
        rules = load_workspace_rules(folder)
        # Should be capped at MAX_RULE_CHARS (8000) plus header.
        self.assertLess(len(rules), 20000)

    def test_subdir_rules_appear_labelled_and_depth_two_is_skipped(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "AGENTS.md"), "ROOT RULE")
        _write(os.path.join(folder, "api", "CLAUDE.md"), "API RULE")
        _write(os.path.join(folder, "web", "AGENTS.md"), "WEB RULE")
        _write(os.path.join(folder, "api", "deep", "AGENTS.md"), "DEEP RULE")
        rules = load_workspace_rules(folder)
        self.assertIn("# Project guidance (AGENTS.md):\nROOT RULE", rules)
        self.assertIn("# Project guidance (CLAUDE.md in api):\nAPI RULE", rules)
        self.assertIn("# Project guidance (AGENTS.md in web):\nWEB RULE", rules)
        self.assertLess(rules.index("ROOT RULE"), rules.index("API RULE"))
        self.assertLess(rules.index("API RULE"), rules.index("WEB RULE"))
        self.assertNotIn("DEEP RULE", rules)

    def test_subdir_rules_share_the_budget_most_specific_first(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _write(os.path.join(folder, "AGENTS.md"), "R" * 20)
        _write(os.path.join(folder, "api", "AGENTS.md"), "x" * 20)
        _write(os.path.join(folder, "web", "AGENTS.md"), "y" * 20)
        os.environ["HARNESS_RULES_MAX_CHARS"] = "45"
        self.addCleanup(os.environ.pop, "HARNESS_RULES_MAX_CHARS", None)
        rules = load_workspace_rules(folder)
        self.assertEqual(rules.count("x"), 20)
        self.assertEqual(rules.count("y"), 20)
        self.assertEqual(rules.count("R"), 5)

    def test_subdirs_without_rules_mean_unchanged_empty_output(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        os.makedirs(os.path.join(folder, "api"))
        self.assertEqual(load_workspace_rules(folder), "")


# ── Builtins ──────────────────────────────────────────────────────────

class WorkspaceBuiltins(unittest.TestCase):
    def test_tools_without_workspace_offer_no_file_tools(self):
        from harness.agent.tools import Tools
        tools = Tools()
        # Without a workspace, only the read-only builtins are offered; write_file requires permission.
        names = {t.name for t in tools.tools.values()}
        self.assertIn("read_file", names)
        self.assertIn("list_dir", names)
        self.assertIn("write_file", names)
        # No workspace-scoped tools (search, git, shell, edit, undo) without a workspace.
        self.assertNotIn("search", names)
        self.assertNotIn("git_status", names)
        self.assertNotIn("shell", names)
        self.assertNotIn("edit", names)

    def test_no_workspace_returns_empty(self):
        self.assertEqual(workspace_builtins(None, EditStore()), [])

    def test_workspace_returns_tools(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        tools = workspace_builtins(folder, EditStore())
        names = {t.name for t in tools}
        expected = {
            "list_dir", "read_file", "search", "find_files",
            "write_file", "edit", "delete_file", "undo_edit", "undo_last", "diff",
            "git_status", "git_log", "git_diff",
            "shell",
        }
        self.assertEqual(names, expected)

    def test_writes_flag_on_edit_tools(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        tools = workspace_builtins(folder, EditStore())
        write_names = {t.name for t in tools if t.writes}
        self.assertIn("write_file", write_names)
        self.assertIn("delete_file", write_names)
        self.assertIn("shell", write_names)
        self.assertNotIn("read_file", write_names)
        self.assertNotIn("list_dir", write_names)
        self.assertNotIn("search", write_names)


# ── No Stefan-specific paths ─────────────────────────────────────────

class NoUserPaths(unittest.TestCase):
    def test_source_has_no_home_stefan(self):
        src = Path(os.path.join(os.path.dirname(__file__),
                                "..", "harness", "agent", "workspace.py")).read_text()
        self.assertNotIn("/home/stefan", src, "no home/stefan path in source")
        self.assertNotIn("~/Projects", src, "no ~/Projects path in source")
        self.assertNotIn("~/dotfiles", src, "no ~/dotfiles path in source")
        self.assertNotIn("~/.config/botwidget/widget.json", src, "no widget.json path in source")

    def test_source_has_no_hardcoded_default_workspace(self):
        src = Path(os.path.join(os.path.dirname(__file__),
                                "..", "harness", "agent", "workspace.py")).read_text()
        # No DEFAULT_WORKSPACE constant.
        self.assertFalse(
            any("DEFAULT_WORKSPACE" in line for line in src.splitlines()))
        # No hardcoded path assignment to a workspace variable.
        for line in src.splitlines():
            stripped = line.strip()
            if re.match(r"^workspace\s*=", stripped):
                val = stripped.split("=", 1)[1].strip().strip("'\"")
                self.assertNotIn("/", val,
                                 "workspace should not default to a filesystem path")


# ── Integration with permission modes ─────────────────────────────────

class PermissionModes(unittest.TestCase):
    def test_modes_tuple_contains_expected_values(self):
        self.assertEqual(PERMISSION_MODES, ("ask", "allow", "allow_session", "allow_all"))


# ── Existing tests compatibility ──────────────────────────────────────

class ExistingTestsStillPass(unittest.TestCase):
    """Ensure the new module does not break existing patterns.

    The real integration tests live in test_harness_agent.py and
    test_harness_tools.py. This just checks imports and basic
    compatibility.
    """

    def test_module_imports_cleanly(self):
        import harness.agent.workspace
        self.assertTrue(hasattr(harness.agent.workspace, "workspace_builtins"))
        self.assertTrue(hasattr(harness.agent.workspace, "resolve_workspace"))

    def test_tool_error_is_still_available(self):
        from harness.agent.tools import ToolError
        with self.assertRaises(ToolError):
            raise ToolError("test")

    def test_write_file_description_says_content_is_written_exactly(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        tools = workspace_builtins(folder, EditStore())
        write_tool = next(t for t in tools if t.name == "write_file")
        self.assertIn("exactly", write_tool.description.lower())
        self.assertIn("newline", write_tool.description.lower())


if __name__ == "__main__":
    unittest.main()


class GitHelperHoldingThePipe(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "sh and process groups")
    def test_a_git_that_leaves_a_helper_on_the_pipes_ends_at_the_timeout(self):
        """subprocess.run waited for such a helper long after its timeout: the tool seemed to hang."""
        import time

        from harness.agent import workspace
        bin_dir = tempfile.mkdtemp()
        shim = os.path.join(bin_dir, "git")
        with open(shim, "w") as handle:
            handle.write("#!/bin/sh\nsleep 30 &\nsleep 30\n")
        os.chmod(shim, 0o755)
        started = time.monotonic()
        with unittest.mock.patch.dict(os.environ, {"PATH": bin_dir + os.pathsep + os.environ["PATH"]}), \
                unittest.mock.patch.object(workspace, "GIT_TIMEOUT_S", 1):
            with self.assertRaises(ToolError) as caught:
                workspace._git_run(bin_dir, ["status"])
        self.assertIn("1 seconds", str(caught.exception))
        self.assertLess(time.monotonic() - started, 10)
