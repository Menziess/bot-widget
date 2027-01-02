"""Workspace-scoped file access for harness bots.

Reads, listings, writes and read-only shell commands may use any folder, as in OpenCode, except private paths.
A write outside the workspace is labelled as such when it asks. When the workspace is empty (unclosed string), no filesystem tools are offered
at all.

Workspace
---------
HARNESS_WORKSPACE if set ("off" for none), else the folder the ACP client opened the session in,
else the home folder.

Permission modes
----------------
Reads, search and git-read are free in every mode. Writes (write_file, edit,
delete_file) and shell commands ask, except read-only shell commands and saved prefixes.
ask       – the default everywhere (form, config and agent): every one asks.
allow_session – an approved action is remembered until the process exits.
allow     – an approved action is remembered for good (write-allow.json in the bot's folder).
allow_all – nothing asks: every call is approved, except a command that uses a secret.

Secret filtering
----------------
Files: .env, .env.* (except .env.example), *.pem, *.key, id_*, .netrc
Directories: .ssh, .gnupg, .aws

These are never read, listed, or entered during search.

Containment
-----------
The workspace path is expanded and realpath'ed.  A target outside it, also through ``..`` or a symlink, is
labelled "(outside the workspace)" in the question for a write.

Git tools
---------
git_status, git_log, git_diff are read-only.  git push, git reset --hard,
git clean, git checkout --, rm/rmdir/unlink are always refused.

Shell
-----
Runs in the workspace directory.  Write-heavy commands (git push, git reset
--hard, git clean, git checkout --) are refused.

Edit / undo
-----------
After every successful write the previous bytes are kept so undo_edit can
restore them within the session.
"""

from __future__ import annotations

import ast
import fnmatch
import glob
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import time
from difflib import unified_diff

from harness.agent.procs import CANCEL, group_kwargs, stop
from harness.agent.spill import spill
from harness.agent.tools import Tool, ToolError, trash_file, wrote

# ── Defaults ──────────────────────────────────────────────────────────

MAX_RULE_CHARS = 8000  # size cap for rules injected into context

# ── Permission mode aliases ──────────────────────────────────────────

PERMISSION_MODES = ("ask", "allow", "allow_session", "allow_all")

# ── Diff mode aliases ────────────────────────────────────────────────



def _resolve(path: str) -> str:
    """Expanduser + realpath on *path*. Raises ToolError on a cycle."""
    try:
        return os.path.realpath(os.path.expanduser(str(path or ".")))
    except (OSError, ValueError) as error:
        raise ToolError("path cannot be resolved") from error


# ── Containment ───────────────────────────────────────────────────────

def resolve_workspace(path: str) -> str | None:
    """Return the realpath of *path*, or None when it is empty / missing."""
    if not path or not str(path).strip():
        return None
    resolved = _resolve(str(path))
    if not os.path.isdir(resolved):
        return None
    return resolved


def _contains(workspace: str, target: str) -> bool:
    """True when *target* lives inside *workspace* (or is the workspace itself)."""
    workspace, target = os.path.normcase(workspace), os.path.normcase(target)
    try:
        return os.path.commonpath([workspace, target]) == workspace
    except ValueError:  # another drive on Windows
        return False


# ── Secrets ───────────────────────────────────────────────────────────

# Patterns for denied filenames (matched against basename).
_SECRET_NAMES = (
    ".env",
    ".env.*",          # .env.production etc. – glob handled separately
    "*.pem",
    "*.key",
    "id_*",            # id_rsa, id_ed25519, …
    ".netrc",
)

# Directory basenames that are denied as subtrees.
_SECRET_DIRS = (".ssh", ".gnupg", ".aws")

# Allowed exceptions among .env.* files.
_ENV_ALLOW = {".env.example", ".env.template"}

# Precompiled patterns.
_SECRET_PATTERNS = tuple(re.compile(fnmatch.translate(p)).fullmatch for p in _SECRET_NAMES
                         if p not in (".env.*",))
_SECRET_ENV_PREFIX = re.compile(r"^\.env(?!\.example$|\.template$)")


def _is_secret_name(basename: str) -> bool:
    """Is *basename* a denied file name?"""
    if basename in (".", ".."):
        return True
    for pat_fn in _SECRET_PATTERNS:
        if pat_fn(basename):
            return True
    if _SECRET_ENV_PREFIX.match(basename):
        return basename not in _ENV_ALLOW
    return False


def _is_secret_dir(basename: str) -> bool:
    return basename in _SECRET_DIRS


def _is_secret_path(real_path: str) -> bool:
    """Return True when *real_path* hits a denied file or is inside a denied tree."""
    if not real_path:
        return False
    parts = real_path.replace("\\", "/").split("/")
    # Check every ancestor component.
    for part in parts:
        if _is_secret_dir(part):
            return True
    return _is_secret_name(parts[-1])


# ── Search (safe walk, skips secrets) ────────────────────────────────

def _safe_walk(workspace: str):
    """Yield (dirpath, filenames) skipping denied directories and files."""
    for dirpath, dirs, files in os.walk(workspace, followlinks=False):
        # Prune denied subdirectories in-place.
        dirs[:] = [d for d in dirs if not _is_secret_dir(d)]
        yield dirpath, files


SEARCH_SECONDS = 20  # a search over a huge tree stops here and says so, instead of hanging the turn
SEARCH_MAX_FILE_BYTES = 2_000_000


def search_files(workspace: str, pattern: str, limit: int = 100, path: str = "") -> str:
    """Search file contents using Python's re (ripgrep is preferred externally).

    Files/dirs that match secret rules are skipped entirely.  Returns
    match lines in *file:line* format.
    """
    matches: list[str] = []
    compiled = re.compile(pattern, re.IGNORECASE)
    root = _real_path(workspace, path) if path else workspace
    if _is_secret_path(root):
        raise ToolError("that path is private and is not searched")
    deadline = time.monotonic() + SEARCH_SECONDS
    note = ""
    for dirpath, files in _safe_walk(root):
        if time.monotonic() > deadline:
            note = f"\n(search stopped after {SEARCH_SECONDS} seconds; narrow the path)"
            break
        for fname in sorted(files):
            full = os.path.join(dirpath, fname)
            if _is_secret_name(fname):
                continue
            try:
                # open() on a pipe or socket blocks forever; only plain files are read.
                info = os.stat(full)
                if not stat.S_ISREG(info.st_mode) or info.st_size > SEARCH_MAX_FILE_BYTES:
                    continue
                with open(full, errors="replace") as fh:
                    for lineno, line in enumerate(fh, 1):
                        if compiled.search(line):
                            matches.append(f"{full}:{lineno}:{line.rstrip()}")
                            if len(matches) >= limit:
                                return "\n".join(matches)
            except OSError:
                continue
    if matches:
        return "\n".join(matches) + note
    return f"(no matches in {root}){note}"


SKIP_WHILE_FINDING = {"node_modules", "Library", "__pycache__"}  # shortcut: hidden folders and app bundles are skipped too; none hold projects


def find_files(workspace: str, name: str, limit: int = 50, path: str = "") -> str:
    """Files and folders whose name matches *name* (a glob; plain words match anywhere in the name), in the
    working folder or in *path*. The search goes one level deeper at a time and stops at the first level with a match. Secret files and
    folders are skipped. Stops at the search time budget and says so. With no working folder and no path, the home folder is the root."""
    pattern = (name if any(c in name for c in "*?[") else f"*{name}*").lower()
    root = _real_path(workspace, path) if path else (workspace or os.path.expanduser("~"))
    if _is_secret_path(root):
        raise ToolError("that path is private and is not searched")
    deadline = time.monotonic() + SEARCH_SECONDS
    found: list[str] = []
    level = [root]
    while level and not found:  # the shallowest places that match are the answer: deeper ones are not looked at
        deeper = []
        for directory in level:
            if time.monotonic() > deadline:
                found.append(f"(search stopped after {SEARCH_SECONDS} seconds; narrow the path)")
                return "\n".join(found)
            try:
                entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in entries:
                is_dir = entry.is_dir(follow_symlinks=False)
                if is_dir and (_is_secret_dir(entry.name) or entry.name.startswith(".")
                               or entry.name in SKIP_WHILE_FINDING or entry.name.endswith(".app")):
                    continue
                if not is_dir and _is_secret_name(entry.name):
                    continue
                if fnmatch.fnmatchcase(entry.name.lower(), pattern):
                    found.append(entry.path + ("/" if is_dir else ""))
                    if len(found) >= limit:
                        return "\n".join(found)
                if is_dir:
                    deeper.append(entry.path)
        level = deeper
    return "\n".join(found) or f"(nothing named {name} in {root})"


# ── File tools ────────────────────────────────────────────────────────

MAX_READ_CHARS = 5_000_000  # one read never loads more than this; large answers spill to a file


def _real_path(workspace: str, path: str) -> str:
    """The real path of a tool's path argument: relative to the workspace, any folder."""
    path = os.path.expanduser(path)
    return _resolve(path if os.path.isabs(path) else os.path.join(workspace, path))


def outside_workspace(workspace: str, path: str) -> bool:
    """A write there asks first, with a note that it leaves the workspace."""
    return bool(workspace and path) and not _contains(workspace, _real_path(workspace, path))


READ_PAGE_LINES = 2000  # one read_file page holds at most this many lines
READ_PAGE_BYTES = 51200  # ... or 50 KiB, whichever comes first


def _ws_read(workspace: str, path: str, offset: int = 0, limit: int = 0) -> str:
    """The file, one page at a time: each line as "<n>: <line>", numbered from 1.

    offset is the first line (from 1) and limit how many lines; either may be left out, and a page never
    holds more than READ_PAGE_LINES lines or READ_PAGE_BYTES bytes. When lines remain past the page, a
    notice names the offset for the next page."""
    real = _real_path(workspace, path)
    if _is_secret_path(real):
        raise ToolError("that path is private and is not read")
    try:
        with open(real, errors="replace") as fh:
            text = fh.read(MAX_READ_CHARS)
    except OSError as err:
        raise ToolError(f"cannot read {real}: {err.strerror}") from err
    lines = text.splitlines(keepends=True)
    start = max(int(offset or 1) - 1, 0)
    if start >= len(lines) and lines:
        raise ToolError(f"offset {offset} is past the end ({len(lines)} lines)")
    page_lines = min(max(int(limit or READ_PAGE_LINES), 1), READ_PAGE_LINES)
    end = min(start + page_lines, len(lines))
    shown: list[str] = []
    size = 0
    byte_capped = False
    for index in range(start, end):
        numbered = f"{index + 1}: {lines[index]}"
        if shown and size + len(numbered.encode()) > READ_PAGE_BYTES:
            byte_capped = True
            break
        shown.append(numbered)
        size += len(numbered.encode())
    text = "".join(shown)
    # A notice only when a page cap cut the read, not for an explicit smaller slice.
    if start + len(shown) < len(lines) and (byte_capped or page_lines == READ_PAGE_LINES):
        if not text.endswith("\n"):
            text += "\n"
        text += f"... (output truncated, use offset={start + len(shown) + 1} to continue)"
    return text


def _ws_list(workspace: str, path: str = ".") -> str:
    real = _real_path(workspace, path)
    if _is_secret_path(real):
        raise ToolError("that path is private and is not listed")
    try:
        names = sorted(
            n for n in os.listdir(real)
            if not _is_secret_dir(n) and not _is_secret_name(n)
        )
    except OSError as err:
        raise ToolError(f"cannot list {real}: {err.strerror}") from err
    return "\n".join(names) or "(empty)"


def _syntax_note(real: str, text: str) -> str:
    """Syntax-error note for a written .py file, or '' when valid or not .py."""
    if not real.endswith(".py"):
        return ""
    try:
        ast.parse(text, filename=real)
    except SyntaxError as err:
        note = f"\nSyntax error in {real}: line {err.lineno}: {err.msg}"
        return note + (f": {err.text.strip()}" if err.text else "")
    return ""


def _ws_write(workspace: str, path: str, content: str) -> str:
    real = _real_path(workspace, path)
    if _is_secret_path(real):
        raise ToolError("that path is private and is not written")
    try:
        parent = os.path.dirname(real) or "."
        os.makedirs(parent, exist_ok=True)
        with open(real, "w") as fh:
            fh.write(content)
    except OSError as err:
        raise ToolError(f"cannot write {real}: {err.strerror}") from err
    return wrote(content, real) + _syntax_note(real, content)


def _ws_delete(workspace: str, path: str) -> str:
    real = _real_path(workspace, path)
    if _is_secret_path(real):
        raise ToolError("that path is private and is not deleted")
    return trash_file(real)


# ── Edit / undo ───────────────────────────────────────────────────────

class EditStore:
    """Keeps a stack of edits so undo_edit restores the last applied edit first.

    Each entry is (real_path, previous_bytes).  Undo pops the most
    recent entry whose path matches, writes previous_bytes, and returns the text
    that was restored.
    """

    def __init__(self, store=None):
        self._stack: list[tuple[str, bytes]] = []  # (path, previous bytes)
        self._cache: dict[str, bytes] = {}  # real_path -> bytes before last edit (for undo_edit tool)
        self.store = store  # SessionStore: the per-path read state lives in its meta table
        self._seen: dict[str, tuple[int, int]] = {}  # fallback when no store: real_path -> (mtime_ns, size)

    def _seen_key(self, real_path: str) -> str:
        return f"file_seen:{real_path}"

    def seen(self, real_path: str) -> tuple[int, int] | None:
        if self.store is not None:
            raw = self.store.get(self._seen_key(real_path))
            try:
                mtime_ns, size = raw.split(":", 1)
                return int(mtime_ns), int(size)
            except (ValueError, AttributeError):
                return None
        return self._seen.get(real_path)

    def remember(self, real_path: str) -> None:
        """Record the file's mtime and size as last seen by a successful read or edit."""
        try:
            info = os.stat(real_path)
        except OSError:
            return
        pair = (info.st_mtime_ns, info.st_size)
        if self.store is not None:
            self.store.set(self._seen_key(real_path), f"{pair[0]}:{pair[1]}")
        else:
            self._seen[real_path] = pair

    def stale_notice(self, real_path: str) -> str | None:
        """A refusal line when the file changed since it was last seen, else None."""
        old = self.seen(real_path)
        if old is None:
            return None
        try:
            current = os.stat(real_path).st_mtime_ns
        except OSError:
            return None
        if current == old[0]:
            return None
        return f"file changed since last read (mtime {old[0]} → {current}); re-read before editing"

    def record(self, real_path: str, previous: bytes) -> None:
        """Keep the bytes a write replaced."""
        self._cache[real_path] = previous
        self._stack.append((real_path, previous))

    def write(self, workspace: str, path: str, apply) -> str:
        """Run *apply*, a write to *path*, and record it for undo when it succeeds."""
        real = _real_path(workspace, path)
        try:
            with open(real, "rb") as fh:
                previous = fh.read()
        except OSError:
            previous = b""
        result = apply()
        self.record(real, previous)
        return result

    def undo(self, real_path: str) -> str:
        """Restore the bytes recorded before the last write. Returns the text."""
        raw = self._cache.pop(real_path, None)
        if raw is None:
            raise ToolError("nothing to undo for this file")
        try:
            with open(real_path, "wb") as fh:
                fh.write(raw)
            return raw.decode(errors="replace")
        except OSError as err:
            raise ToolError(f"cannot restore {real_path}: {err.strerror}") from err

    def undo_last(self) -> tuple[str, str] | None:
        """Undo the most recent applied edit (LIFO), restoring its previous bytes.

        Returns ``(real_path, restored_text)`` or None if the stack is empty.
        Skips entries with no meaningful previous content (new files).
        """
        while self._stack:
            real_path, prev_bytes = self._stack.pop()
            if prev_bytes:
                try:
                    with open(real_path, "wb") as fh:
                        fh.write(prev_bytes)
                    return real_path, prev_bytes.decode(errors="replace")
                except OSError:
                    continue
        return None


# ── Exact-replace edit ────────────────────────────────────────────────

def _miss_hint(text: str, old: str) -> str:
    """Numbered lines closest to the first line of *old*, so the model need not re-read the file."""
    from difflib import get_close_matches
    wanted = next((ln.strip() for ln in old.splitlines() if ln.strip()), "")
    lines = text.splitlines()
    stripped = [ln.strip() for ln in lines]
    if not wanted or not lines:
        return ""
    close = get_close_matches(wanted, stripped, n=3, cutoff=0.6)
    if not close:
        return ""
    found = []
    for hit in close:
        at = stripped.index(hit)
        found.append(f"{at + 1}: {lines[at]}")
    return "\nClosest lines:\n" + "\n".join(found)


def replace_once(text: str, old: str, new: str, replace_all: bool = False) -> str:
    """Return *text* with *old* replaced by *new*. *old* must match exactly and, unless
    *replace_all*, exactly once; otherwise ToolError says why."""
    if not old:
        raise ToolError("old_string is empty; use write_file to create or replace a whole file")
    if old == new:
        raise ToolError("old_string and new_string are identical; nothing to change")
    count = text.count(old)
    if count == 0:
        raise ToolError("old_string was not found in the file (it must match exactly, including "
                        "whitespace)." + _miss_hint(text, old))
    if count > 1 and not replace_all:
        raise ToolError(f"old_string matches {count} places; add surrounding lines so it matches once, "
                        "or set replace_all")
    return text.replace(old, new) if replace_all else text.replace(old, new, 1)


def compute_edit(workspace: str, path: str, old: str, new: str, replace_all: bool = False) -> tuple[str, str, str]:
    """Check an edit and return ``(real_path, before_text, after_text)`` without writing."""
    real = _real_path(workspace, path)
    if _is_secret_path(real):
        raise ToolError("that path is private and is not edited")
    try:
        with open(real, errors="replace") as fh:
            before = fh.read()
    except OSError as err:
        raise ToolError(f"cannot read {real}: {err.strerror}") from err
    return real, before, replace_once(before, old, new, replace_all)


def _diff_text(path: str, before: str, after: str) -> str:
    diff = unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                        fromfile=path, tofile=path, lineterm="")
    return "\n".join(diff) or "(no diff)"


def _ws_edit(workspace: str, path: str, old: str, new: str, replace_all: bool = False) -> str:
    real, before, after = compute_edit(workspace, path, old, new, replace_all)
    try:
        with open(real, "w") as fh:
            fh.write(after)
    except OSError as err:
        raise ToolError(f"cannot write {real}: {err.strerror}") from err
    return f"Edited {real}.\n" + _diff_text(path, before, after) + _syntax_note(real, after)


# ── Git (read-only) ───────────────────────────────────────────────────

_GIT_WRITE_COMMANDS = (
    "push",
    "reset",    # --hard etc.
    "clean",
    "checkout", "--",
    "rm",
    "rmdir",
    "shred",
    "del",
)

# Commands that are always refused (write).
_REFUSED_GIT = frozenset({"push", "reset", "clean", "checkout"})
_REFUSED_OPS = frozenset({"--hard", "--", "-f", "--force"})


def _git_refused(args: list[str]) -> bool:
    """Should we refuse this git invocation?"""
    for arg in args:
        if arg in _REFUSED_GIT:
            return True
        if arg in _REFUSED_OPS:
            return True
    return False


def _git_folder(workspace: str, arguments: dict) -> str:
    return _real_path(workspace, arguments["path"]) if arguments.get("path") else workspace


def _git_repo_candidates(tried: str) -> list[str]:
    """Up to 5 checkouts next to the folder git tried: its children, then its siblings.

    `.git` is a directory in a clone and a file in a worktree. A fixed Projects path is not
    consulted: the folder that failed already says where to look."""
    found: list[str] = []

    def scan(directory: str) -> None:
        if len(found) >= 5:
            return
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            return
        for entry in entries:
            if len(found) >= 5:
                return
            if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                continue
            if os.path.exists(os.path.join(entry.path, ".git")) and entry.path not in found:
                found.append(entry.path)

    scan(tried)
    parent = os.path.dirname(os.path.abspath(tried))
    if parent != os.path.abspath(tried):
        scan(parent)
    return found


GIT_TIMEOUT_S = 30


def _git_run(workspace: str, args: list[str]) -> str:
    """Run git; refuse writes; return stdout or raise."""
    if _git_refused(args):
        raise ToolError("git write is refused: " + " ".join(args[:3]))
    # Popen in a group of its own: a helper git leaves running (the fsmonitor daemon, auto maintenance) keeps the
    # pipes open, and subprocess.run then waits for that helper long after its own timeout.
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        proc = subprocess.Popen(["git"] + args, cwd=workspace, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env, **group_kwargs())
    except FileNotFoundError as error:
        raise ToolError("git is not installed") from error
    stop_event = CANCEL.get()
    deadline = time.monotonic() + GIT_TIMEOUT_S
    while True:
        try:
            out, err = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if time.monotonic() > deadline or (stop_event is not None and stop_event.is_set()):
                stop(proc)
                raise ToolError(f"git took more than {GIT_TIMEOUT_S} seconds (a very large working tree, or a slow disk or mount); "
                                "try git_log, or the shell with `git status -uno` in a smaller folder") from None
    if proc.returncode != 0:
        msg = err.strip() or out.strip()
        if "not a git repository" in msg.lower():
            candidates = _git_repo_candidates(workspace)
            hint = ""
            if candidates:
                hint = "\nPossible repos found:\n" + "\n".join(candidates)
            raise ToolError(
                f"git failed ({proc.returncode}): {msg[:300]}\n"
                f"Tried folder: {workspace}\n"
                "The repository is somewhere else. Set the path argument to the repo folder."
                + hint
            )
        raise ToolError(f"git failed ({proc.returncode}): {msg[:300]}")
    return (out or "").strip() or "(clean)"


# ── Shell ─────────────────────────────────────────────────────────────

_REFUSED_SHELL = re.compile(
    r"^\s*(git\s+(push|reset|clean|checkout)\s|"
    r"rm\s+(-rf?|-r|/)\s|"
    r"rmdir\s|"
    r"unlink\s|"
    r"shred\s|"
    r"del\s)",
    re.IGNORECASE,
)


def shell_refused(command: str) -> bool:
    """True when shell must not run this command. Background jobs use the same list."""
    return bool(_REFUSED_SHELL.search(command or ""))


def shell_run(workspace: str, command: str, timeout: int = 30, env: dict | None = None) -> str:
    """Run a shell command inside the workspace.  Write-heavy patterns are refused."""
    if shell_refused(command):
        raise ToolError("shell command refused: " + command[:120])
    # Its own session, so a timeout can stop the command and everything it started. subprocess.run only killed the
    # shell and left the rest running, which is how a second booking process came to run beside the first.
    try:
        proc = subprocess.Popen(command, shell=True, cwd=workspace, env={**os.environ, **env} if env else None, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, **group_kwargs())
    except FileNotFoundError as error:
        raise ToolError("shell not found") from error
    cancel = CANCEL.get()
    deadline = time.monotonic() + timeout
    while True:
        try:
            stdout, stderr = proc.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired as error:
            if cancel is not None and cancel.is_set():
                stop(proc)
                proc.communicate()
                raise ToolError("shell stopped: the user stopped the turn.") from error
            if time.monotonic() >= deadline:
                stop(proc)
                proc.communicate()
                raise ToolError(f"shell timed out after {timeout} seconds and was stopped. A command that takes "
                                "longer belongs in shell_background.") from error
    if proc.returncode != 0:
        msg = stderr.strip() or stdout.strip()
        # Long failures keep the head and the tail (the decisive cause is at the end) with the full
        # output spilled to a file; short failures stay byte-identical.
        shown, _path = spill(msg, "shell", head_chars=150, tail_chars=150, threshold=300)
        raise ToolError(f"shell failed ({proc.returncode}): {shown}")
    return (stdout or "").strip()[:MAX_READ_CHARS]  # a long answer is spilled to a file by the agent


def shell_retry(workspace: str, command: str, wait_s: int, env: dict | None = None) -> str:
    """shell_run again every 2 seconds until it succeeds; the last failure is raised after wait_s (at most 120)."""
    deadline = time.monotonic() + min(max(wait_s, 0), 120)
    while True:
        try:
            return shell_run(workspace, command, env=env)
        except ToolError:
            if time.monotonic() + 2 > deadline:
                raise
            cancel = CANCEL.get()
            if cancel is not None and cancel.wait(2):
                raise
            if cancel is None:
                time.sleep(2)


# ── Read-only shell commands and saved prefixes ───────────────────────

# Commands that only read. Anything else asks, unless a saved prefix covers it.
READONLY_COMMANDS = frozenset({
    "ls", "cat", "head", "tail", "wc", "pwd", "echo", "rg", "grep", "find", "tree", "stat", "file",
    "which", "diff", "du", "df", "date", "whoami", "uname", "basename", "dirname", "realpath",
    "readlink", "nl", "true", "cd",
})
READONLY_GIT = frozenset({
    "status", "log", "diff", "show", "ls-files", "rev-parse", "blame", "shortlog", "describe",
    "grep", "ls-tree", "cat-file",
})
_FIND_WRITES = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0",
                          "-fprintf", "-fls"})
_NEVER_SAVED = frozenset({"sudo", "su", "sh", "bash", "zsh", "env", "xargs", "eval", "exec", "ssh",
                          "curl", "wget", "rm", "dd", "chmod", "chown", "mv", "cp", "nohup", "time", "watch"})
# Whatever runs other code, in any version (python3.12.5, node18), or runs the command it is given: saving one
# would approve everything behind it. A kill names a process that is gone by the next time.
_NEVER_SAVED_FAMILIES = re.compile(
    r"^(python|pypy|ipython|node|nodejs|perl|ruby|php|lua)[\d.]*$"
    r"|^(deno|bun|npx|uv|uvx|pipx|pwsh|powershell|osascript|ksh|dash|fish|csh|tcsh|setsid|command|builtin|source)$"
    r"|^(timeout|gtimeout|nice|ionice|stdbuf|caffeinate|kill|pkill|killall)$")


def never_saved(head: str) -> bool:
    """True for a program that an 'always allow' must not save: it runs other code or other commands."""
    name = os.path.basename(head or "").lower()
    name = name[:-4] if name.endswith(".exe") else name
    return name in _NEVER_SAVED or bool(_NEVER_SAVED_FAMILIES.match(name))
_OPERATORS = frozenset({"&&", "||", ";", "|"})


def _without_quiet_redirects(tokens: list[str]) -> list[str]:
    """Drop 2>&1 and a redirect to /dev/null: they merge or discard output and write no file."""
    kept: list[str] = []
    i = 0
    while i < len(tokens):
        if tokens[i:i + 3] == ["2", ">&", "1"]:
            i += 3
        elif tokens[i] in (">", "&>", ">>") and tokens[i + 1:i + 2] == ["/dev/null"]:
            if kept and kept[-1] in ("1", "2"):
                kept.pop()
            i += 2
        else:
            kept.append(tokens[i])
            i += 1
    return kept


def shell_segments(command: str) -> list[list[str]] | None:
    """Split *command* into simple commands at && || ; |. None when it holds anything that could do more
    than it says: a redirect, a background &, a substitution, a newline or an unbalanced quote."""
    import shlex

    text = command or ""
    if not text.strip() or "\n" in text or "\r" in text or "`" in text or "$(" in text:
        return None
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[list[str]] = [[]]
    for token in _without_quiet_redirects(tokens):
        if token in _OPERATORS:
            if not segments[-1]:
                return None
            segments.append([])
        elif token and set(token) <= set("&|;<>()"):
            return None  # redirects, background, subshell
        else:
            segments[-1].append(token)
    if not segments[-1]:
        return None
    return segments


def _args_not_private(workspace: str, args: list[str]) -> bool:
    for arg in args:
        if "$" in arg:
            return False
        if arg.startswith("-") and "/" not in arg and "~" not in arg:
            continue
        base = os.path.basename(arg.rstrip("/"))
        if any(ch in base for ch in "*?[") and base.startswith("."):
            return False
        if _is_secret_name(base) and base not in ("", ".", ".."):
            return False
        if any(_is_secret_dir(part) for part in arg.replace("\\", "/").split("/")):
            return False
        if arg.startswith(("/", "~")) or ".." in arg.split("/"):
            # Relative paths resolve against the workspace, not the process cwd.
            target = arg if arg.startswith(("/", "~")) else os.path.join(workspace, arg)
            if _is_secret_path(_resolve(target)):
                return False
    return True


def _segment_read_only(workspace: str, tokens: list[str]) -> bool:
    name, args = tokens[0], tokens[1:]
    if name == "git":
        if not args or args[0] not in READONLY_GIT:
            return False
        if any(a == "-c" or a.startswith(("--output", "--ext-diff", "--exec-path", "--open-files")) for a in args):
            return False
        return _args_not_private(workspace, args[1:])
    if name not in READONLY_COMMANDS:
        return False
    if name == "find" and any(a in _FIND_WRITES for a in args):
        return False
    if name in ("rg", "grep") and any(a.startswith(("--pre", "--hostname-bin")) for a in args):
        return False
    return _args_not_private(workspace, args)


def is_read_only_command(workspace: str, command: str) -> bool:
    """True when every part of *command* is a known read-only command that stays inside the workspace."""
    segments = shell_segments(command)
    if not segments or shell_refused(command):
        return False
    return all(_segment_read_only(workspace, seg) for seg in segments)


def suggest_prefixes(command: str, workspace: str = "", skip_read_only: bool = False) -> list[str]:
    """The prefixes an 'always allow' would save for *command*, one per part, or [] when it should not be offered:
    one part that cannot be saved takes the offer away from the whole chain. A part that is read-only needs no
    saving when *skip_read_only*. A program by absolute path counts, unless it sits in the workspace, where the
    bot could rewrite it."""
    segments = shell_segments(command)
    if not segments or shell_refused(command):
        return []
    found: list[str] = []
    for tokens in segments:
        if skip_read_only and _segment_read_only(workspace, tokens):
            continue
        head = tokens[0]
        if never_saved(head) or ("/" in head and (
                not head.startswith("/") or not workspace or not outside_workspace(workspace, head))):
            return []
        if len(tokens) >= 2 and not tokens[1].startswith("-") and not any(c in tokens[1] for c in "$*?/~"):
            prefix = f"{tokens[0]} {tokens[1]}"
        else:
            prefix = tokens[0]
        if prefix not in found:
            found.append(prefix)
    return found


def prefix_matches(prefix: str, tokens: list[str]) -> bool:
    parts = prefix.split()
    return bool(parts) and tokens[:len(parts)] == parts


class ShellAllow:
    """Saved 'always allow this prefix' choices, one JSON file per bot, keyed by workspace.

    The key ``*`` holds prefixes that count in every workspace of the bot. HARNESS_SHELL_ALLOW
    (comma list) adds fixed prefixes without touching the file.
    """

    def __init__(self, path: str, fixed: tuple[str, ...] = ()):
        self.path = path
        self.fixed = tuple(p.strip() for p in fixed if p.strip())

    def _load(self) -> dict:
        try:
            with open(self.path) as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def prefixes(self, workspace: str) -> list[str]:
        data = self._load()
        found = list(self.fixed)
        for key in ("*", workspace):
            found += [p for p in data.get(key) or [] if isinstance(p, str)]
        return found

    def add(self, workspace: str, prefix: str, everywhere: bool = False) -> bool:
        prefix = " ".join((prefix or "").split())
        if not prefix or never_saved(prefix.split()[0]):
            return False
        data = self._load()
        key = "*" if everywhere else workspace
        known = [p for p in data.get(key) or [] if isinstance(p, str)]
        if prefix not in known:
            known.append(prefix)
        data[key] = known
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "w") as fh:
                json.dump(data, fh, indent=2)
        except OSError:
            return False
        return True

    def allows(self, workspace: str, command: str, read_only: bool = True) -> bool:
        """Every part of *command* is read-only (when *read_only*) or starts with a saved prefix."""
        segments = shell_segments(command)
        if not segments or shell_refused(command):
            return False
        saved = self.prefixes(workspace)
        for seg in segments:
            if read_only and _segment_read_only(workspace, seg):
                continue
            if not any(prefix_matches(p, seg) for p in saved):
                return False
        return True


# ── Approval rules ────────────────────────────────────────────────────

_REGEX_KEY = re.compile(r"^/(.+)/(i?)$")


CWD_MARK = "\x00"  # ends a shell part's text; what follows is the folder it runs in
_ABS_PATH = re.compile(r"(?:~|/)[^\s'\"`;|&<>()]*")
_DRIVE = re.compile(r"[A-Za-z]:/")


def _posix(path: str) -> str:
    """A path with forward slashes only, so a rule key and a Windows path compare the same way."""
    return posixpath.normpath(os.path.expanduser(path).replace("\\", "/"))


def _is_abs(path: str) -> bool:
    return path.startswith("/") or bool(_DRIVE.match(path))


def shell_texts(command: str, workspace: str = "") -> list[str]:
    """One approval text per part of *command*. A part carries the folder it runs in: the workspace, or where an
    earlier ``cd`` went, which only a ``prog @ folder`` rule reads."""
    cwd, texts = _posix(workspace) if workspace else "", []
    for tokens in shell_segments(command) or []:
        text = "shell " + " ".join(tokens)
        texts.append(text + CWD_MARK + cwd if cwd else text)
        if tokens[0] == "cd" and len(tokens) <= 2:
            target = _posix(tokens[1] if len(tokens) == 2 else "~")
            cwd = target if _is_abs(target) else (posixpath.normpath(posixpath.join(cwd, target)) if cwd else "")
    return texts


def _under(folder: str, path: str) -> bool:
    folder = _posix(folder)
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _runs_in(text: str, cwd: str, folder: str) -> bool:
    """A shell part runs in *folder* when its script is there, or, with no script (-m, a bare word), when its
    folder is. For -c, the paths its code names must all be there."""
    args = text.split()[2:]
    if args[:1] == ["-c"]:
        paths = [_posix(p) for p in _ABS_PATH.findall(" ".join(args[1:]))]
        if paths:
            return all(_under(folder, p) for p in paths)
    else:
        first = next((a for a in args if not a.startswith("-")), "") if args[:1] != ["-m"] else ""
        if "/" in first or first.endswith((".py", ".sh", ".js")):
            path = _posix(first)
            return _under(folder, path if _is_abs(path) else posixpath.normpath(posixpath.join(cwd, path)))
    return bool(cwd) and _under(folder, cwd)


def rule_matches(pattern: str, text: str) -> bool:
    """A key of /regex/ or /regex/i is searched in *text*; any other key matches the start of it, up to a
    word end (so ``shell git status`` covers ``shell git status -s`` but ``mkdir`` not ``mkdirx``).
    ``shell python3 @ /a/b/`` covers that program when it runs a script in /a/b/ or below, or runs in that folder."""
    text, _, cwd = text.partition(CWD_MARK)
    if " @ " in pattern and not _REGEX_KEY.match(pattern):
        command, folder = pattern.split(" @ ", 1)
        return rule_matches(command, text) and _runs_in(text, cwd, folder.strip())
    regex = _REGEX_KEY.match(pattern)
    if regex:
        try:
            return bool(re.search(regex.group(1), text, re.IGNORECASE if regex.group(2) else 0))
        except re.error:
            return False
    # A remembered folder is stored with a trailing slash. Windows paths use backslash.
    pattern, text = pattern.replace("\\", "/"), text.replace("\\", "/")
    return text == pattern or (text.startswith(pattern) and (pattern.endswith("/") or text[len(pattern)] in " /"))


def check_rules(rules) -> str:
    """Why *rules* is not a usable {pattern: true|false} map, or ''."""
    if not isinstance(rules, dict):
        return "approve has to be an object."
    for pattern, allowed in rules.items():
        if not isinstance(allowed, bool):
            return f"approve: {pattern!r} has to be true or false."
        regex = _REGEX_KEY.match(pattern)
        if regex:
            try:
                re.compile(regex.group(1))
            except re.error as error:
                return f"approve: {pattern!r} is not a valid regular expression ({error})."
    return ""


GLOBAL_RULES = "*"  # a bot folder is never called this, so it cannot clash with a bot's name


def approvals_path(folder: str) -> str:
    """approvals.json sits next to the bots' folder (harness/agent/<bot>); a folder elsewhere keeps its own.
    HARNESS_APPROVALS_FILE names another file."""
    if os.environ.get("HARNESS_APPROVALS_FILE"):
        return os.path.expanduser(os.environ["HARNESS_APPROVALS_FILE"])
    folder = os.path.abspath(os.path.expanduser(folder))
    parent = os.path.dirname(folder)
    return os.path.join(os.path.dirname(parent) if os.path.basename(parent) == "agent" else folder, "approvals.json")


def shared_approvals_path() -> str:
    """The approvals.json that the bots in the default folder use."""
    return approvals_path(os.path.join("~/.local/share/botwidget/harness/agent", "_"))


def load_approvals(path: str) -> dict:
    """{"*": rules for every bot, "<bot>": rules for that bot}, each a {pattern: true|false} map."""
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {bot: rules for bot, rules in data.items() if isinstance(rules, dict)} if isinstance(data, dict) else {}


def check_approvals(data) -> str:
    """Why *data* is not a usable approvals.json, or ''."""
    if not isinstance(data, dict):
        return "approvals.json has to be a JSON object."
    for bot, rules in data.items():
        error = check_rules(rules)
        if error:
            return f"{bot}: {error}"
    return ""


def save_approvals(path: str, data: dict) -> str:
    """Write the file, keeping the one before as .bak. The reason it failed, or ''."""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.path.exists(path):
            shutil.copy2(path, path + ".bak")
        with open(path, "w") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
    except OSError as error:
        return f"Could not save approvals.json ({error.strerror})."
    return ""


def migrate_approved(path: str) -> None:
    """The approved.json of each bot (a list of prefixes) becomes that bot's true rules in approvals.json."""
    legacy = sorted(glob.glob(os.path.join(os.path.dirname(path), "agent", "*", "approved.json")))
    if not legacy:
        return
    data = load_approvals(path)
    for old in legacy:
        try:
            with open(old) as fh:
                prefixes = [p for p in json.load(fh) if isinstance(p, str)]
        except (OSError, ValueError, TypeError):
            prefixes = []
        rules = data.setdefault(os.path.basename(os.path.dirname(old)), {})
        for prefix in prefixes:
            rules.setdefault(prefix, True)
        os.replace(old, old + ".migrated")
    save_approvals(path, data)


SESSION_IDLE_S = 3600  # a "Session" approval ends after this long without a call it covered


class ApproveRules:
    """What a tool call may do without asking, in the style of Copilot's autoApprove.

    A call is described as text: ``shell git status``, ``write_file /home/me/proj/a.py`` or just the tool's
    name. *config* (the bot's ``approve`` in widget.json), the ``*`` rules and this bot's rules in approvals.json
    map keys (see rule_matches) to true (no question) or false (always ask, which wins).
    What a user accepted is remembered as a prefix rule on top of that, for the session or for good.
    """

    def __init__(self, path: str, config: dict | None = None, bot: str = ""):
        self.path = path
        self.bot = bot
        self.config = config or {}
        self.session: list[str] = []
        self.chosen: dict[str, float] = {}  # rule -> when it last covered a call: what "Session" was chosen for

    def allow_for_session(self, rule: str) -> None:
        self.chosen[rule] = time.monotonic()

    def _rules(self) -> dict:
        data = load_approvals(self.path)  # an edit made in the widget counts at once
        return {**self.config, **data.get(GLOBAL_RULES, {}), **data.get(self.bot, {})}

    def decide(self, texts: list[str], session: bool) -> bool | None:
        """False when a rule says ask, True when every part is covered, else None (the user decides)."""
        if not texts:
            return None
        rules = self._rules()
        if any(allowed is False and rule_matches(pattern, text)
               for pattern, allowed in rules.items() for text in texts):
            return False
        now = time.monotonic()
        self.chosen = {p: seen for p, seen in self.chosen.items() if now - seen < SESSION_IDLE_S}
        covering = [p for p, allowed in rules.items() if allowed is True] + (self.session if session else []) \
            + list(self.chosen)
        if not all(any(rule_matches(p, text) for p in covering) for text in texts):
            return None
        for p in self.chosen:
            if any(rule_matches(p, text) for text in texts):
                self.chosen[p] = now
        return True

    def remember(self, prefix: str, persist: bool) -> None:
        if not prefix:
            return
        if persist:
            data = load_approvals(self.path)
            data.setdefault(self.bot, {})[prefix] = True
            if not save_approvals(self.path, data):
                return
        self.session.append(prefix)  # until the agent stops


# ── Context rules ─────────────────────────────────────────────────────

_RULE_FILES = ("AGENTS.md", "CLAUDE.md", ".clinerules")


def default_workspace(configured: str = "", cwd: str = "") -> str:
    """Which folder a session works in. HARNESS_WORKSPACE wins ("off" turns the workspace off),
    then the folder the ACP client started the session in, then the home folder."""
    configured = (configured or "").strip()
    if configured.lower() in ("off", "none", "(none)") and configured:
        return ""
    for candidate in (configured, cwd, "~"):
        resolved = resolve_workspace(candidate) if candidate and candidate != "/" else None
        if resolved and resolved != os.path.sep:
            return resolved
    return ""


def project_root(cwd: str) -> str:
    """The nearest folder at or above *cwd* with a .git; *cwd* itself when there is none."""
    here = cwd
    while True:
        if os.path.exists(os.path.join(here, ".git")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return cwd
        here = parent


def _rules_in(folder: str) -> tuple[str, str] | None:
    for name in _RULE_FILES:
        path = os.path.join(folder, name)
        if os.path.isfile(path) and not _is_secret_path(path):
            return name, path
    return None


def _child_rule_folders(workspace: str) -> list[str]:
    """Immediate subdirectories of *workspace*, sorted, that may hold rules: real directories only,
    so a symlink cannot pull rules from outside the workspace."""
    try:
        entries = sorted(os.scandir(workspace), key=lambda entry: entry.name)
    except OSError:
        return []
    folders = []
    for entry in entries:
        if entry.name.startswith(".") or entry.name in SKIP_WHILE_FINDING or _is_secret_dir(entry.name):
            continue
        try:
            if entry.is_dir(follow_symlinks=False):
                folders.append(entry.path)
        except OSError:
            continue
    return folders


def load_workspace_rules(workspace: str) -> str:
    """Rules files from the project root down to *workspace*, then the immediate subdirectories of
    *workspace* (depth 1, sorted), root first, so the nearest folder reads last and wins. One file
    per folder (AGENTS.md, else CLAUDE.md, else .clinerules). The total is capped at
    HARNESS_RULES_MAX_CHARS (default MAX_RULE_CHARS); when it does not fit, the most specific files
    (subdirectories, then *workspace*) are kept."""
    try:
        limit = int(os.environ.get("HARNESS_RULES_MAX_CHARS") or MAX_RULE_CHARS)
    except ValueError:
        limit = MAX_RULE_CHARS
    # Reversed, so the final reversed(parts) prints subdirectories in sorted order after the ancestors.
    folders = list(reversed(_child_rule_folders(workspace)))
    here = workspace
    root = project_root(workspace)
    while True:
        folders.append(here)
        if here == root or os.path.dirname(here) == here:
            break
        here = os.path.dirname(here)
    parts: list[str] = []
    left = limit
    for folder in folders:  # nearest first, so the cap cuts the far end
        found = _rules_in(folder)
        if not found or left <= 0:
            continue
        name, path = found
        try:
            with open(path, errors="replace") as fh:
                text = fh.read(left)
        except OSError:
            continue
        left -= len(text)
        where = "" if folder == workspace else f" in {os.path.relpath(folder, workspace)}"
        parts.append(f"\n# Project guidance ({name}{where}):\n{text}")
    return "".join(reversed(parts))


def in_git_repo(folder: str) -> bool:
    """True when *folder* sits in a git checkout."""
    root = project_root(folder)
    return os.path.exists(os.path.join(root, ".git"))


def _rule_limit() -> int:
    try:
        return int(os.environ.get("HARNESS_RULES_MAX_CHARS") or MAX_RULE_CHARS)
    except ValueError:
        return MAX_RULE_CHARS


def load_agent_rules(path: str = "") -> str:
    """Global agent rules from HARNESS_AGENT_RULES (a file, or a folder with AGENTS.md). Empty when unset."""
    raw = (path or os.environ.get("HARNESS_AGENT_RULES") or "").strip()
    if not raw:
        return ""
    path = os.path.realpath(os.path.expanduser(raw))
    if os.path.isfile(path) and not _is_secret_path(path):
        found = (os.path.basename(path), path)
    elif os.path.isdir(path):
        found = _rules_in(path)
    else:
        return ""
    if not found:
        return ""
    try:
        with open(found[1], errors="replace") as fh:
            text = fh.read(_rule_limit())
    except OSError:
        return ""
    return f"\n# Agent rules ({found[1]}):\n{text}" if text else ""


def load_turn_rules(workspace: str) -> str:
    """Workspace rules, and when that folder is a git repo the global agent rules too.

    Each source is capped on its own: a long AGENTS.md in the repo must not push the global rules out.
    """
    text = load_workspace_rules(workspace) if workspace else ""
    if workspace and in_git_repo(workspace):
        text += load_agent_rules()
    return text


def rules_fingerprint(workspace: str) -> tuple:
    """Cache key: the folders and the mtime of every rules file that load_turn_rules would read."""
    extra = os.environ.get("HARNESS_CONTEXT_PATHS") or ""
    agent = os.environ.get("HARNESS_AGENT_RULES") or ""
    stamps = []

    def add(path: str) -> None:
        try:
            st = os.stat(path)
            stamps.append((path, st.st_mtime_ns, st.st_size))
        except OSError:
            stamps.append((path, 0, 0))

    if workspace:
        here = workspace
        root = project_root(workspace)
        while True:
            found = _rules_in(here)
            if found:
                add(found[1])
            if here == root or os.path.dirname(here) == here:
                break
            here = os.path.dirname(here)
        for child in _child_rule_folders(workspace):
            found = _rules_in(child)
            if found:
                add(found[1])
        if in_git_repo(workspace) and agent:
            resolved = os.path.realpath(os.path.expanduser(agent))
            if os.path.isdir(resolved):
                found = _rules_in(resolved)
                if found:
                    add(found[1])
            else:
                add(resolved)
    for entry in extra.split(os.pathsep):
        path = os.path.realpath(os.path.expanduser(entry.strip())) if entry.strip() else ""
        if path:
            add(path)
    return (workspace, extra, agent, tuple(stamps))


def _skill(skill_md: str) -> dict | None:
    """name, description and path from the front matter of a SKILL.md, or None when it has no name."""
    try:
        with open(skill_md, errors="replace") as fh:
            head = fh.read(2000)
    except OSError:
        return None
    block = head.split("---", 2)[1] if head.startswith("---") and head.count("---") >= 2 else ""
    name = re.search(r"^name:\s*(.+)$", block, re.M)
    description = re.search(r"^description:\s*(.*?)(?=^\S|\Z)", block, re.M | re.S)
    if not name:
        return None
    text = " ".join(re.sub(r"^[>|][-+]?", "", (description.group(1) if description else "").strip()).split())
    deny = re.search(r"^deny-tools:\s*(.+)$", block, re.M)  # tools this skill must not get, as names or globs
    return {"name": name.group(1).strip().strip("\"'"), "description": text.strip("\"'")[:300], "path": skill_md,
            "deny": [part.strip() for part in deny.group(1).split(",") if part.strip()] if deny else []}


def load_skills(paths: str) -> list[dict]:
    """The skills in a HARNESS_CONTEXT_PATHS list: a folder's own SKILL.md and that of each folder inside it."""
    found: list[dict] = []
    for entry in (paths or "").split(os.pathsep):
        path = os.path.realpath(os.path.expanduser(entry.strip())) if entry.strip() else ""
        if not os.path.isdir(path):
            continue
        for skill_md in [os.path.join(path, "SKILL.md"), *sorted(glob.glob(os.path.join(path, "*", "SKILL.md")))]:
            skill = _skill(skill_md) if os.path.isfile(skill_md) else None
            if skill and skill["path"] not in {known["path"] for known in found}:
                found.append(skill)
    return found


def skill_body(skill: dict, limit: int = 20000) -> str:
    """The SKILL.md without its front matter."""
    try:
        with open(skill["path"], errors="replace") as fh:
            text = fh.read(limit)
    except OSError:
        return ""
    return text.split("---", 2)[2].strip() if text.startswith("---") and text.count("---") >= 2 else text


def load_context_paths(paths: str) -> str:
    """Extra instructions and skills from HARNESS_CONTEXT_PATHS, a list of paths separated like PATH.

    A file is read as instructions. A folder gives its AGENTS.md (or CLAUDE.md, .clinerules) as instructions, and
    its own SKILL.md and that of each folder inside it as skills. A skill is only listed by name, description and
    path; the bot reads the SKILL.md only when it judges the request clearly matches, with read_file, which reads in any folder.
    """
    try:
        limit = int(os.environ.get("HARNESS_RULES_MAX_CHARS") or MAX_RULE_CHARS)
    except ValueError:
        limit = MAX_RULE_CHARS
    texts: list[str] = []
    for entry in (paths or "").split(os.pathsep):
        path = os.path.realpath(os.path.expanduser(entry.strip())) if entry.strip() else ""
        if os.path.isfile(path):
            found = (os.path.basename(path), path)
        elif os.path.isdir(path):
            found = _rules_in(path)
        else:
            continue
        if found and not _is_secret_path(found[1]):
            try:
                with open(found[1], errors="replace") as fh:
                    texts.append(f"\n# Instructions ({found[1]}):\n{fh.read(limit)}")
            except OSError:
                pass
    out = "".join(texts)[:limit]
    skills = [f"- {s['name']}: {s['description']} ({s['path']})" for s in load_skills(paths)]
    if skills:
        out += ("\n# Skills. Judge from the request itself whether a skill's description clearly matches it; "
                 "only then read its SKILL.md first. If the match is not clear, do not read any SKILL.md.\n"
                 + "\n".join(skills)[:4000])
    return out


# ── Tool builders ─────────────────────────────────────────────────────

def workspace_builtins(workspace: str, edit: EditStore, store=None) -> list[Tool]:
    """Return the repo-scoped tools for *workspace* (str or None realpath).

    When workspace is None (off) the list is empty. *store* binds the session
    store whose meta table holds the per-path read state for the staleness guard.
    """
    if workspace is None:
        return []
    if store is not None:
        edit.store = store

    def _read(a):
        result = _ws_read(workspace, a["path"], int(a.get("offset") or 0), int(a.get("limit") or 0))
        edit.remember(_real_path(workspace, a["path"]))
        return result

    def _edit(a):
        real = _real_path(workspace, a["path"])
        notice = edit.stale_notice(real)
        if notice:
            return notice  # a tool result, not an exception: the model re-reads, then retries
        result = edit.write(workspace, a["path"], lambda: _ws_edit(
            workspace, a["path"], a["old_string"], a.get("new_string", ""), bool(a.get("replace_all"))))
        edit.remember(real)
        return result

    return [
        # ── read ──
        Tool("list_dir", "List directory names in the workspace. Read-only.",
             {"type": "object",
              "properties": {"path": {"type": "string"}},
              "required": ["path"]},
             lambda a: _ws_list(workspace, a.get("path", "."))),
        Tool("read_file", "Read a text file. Read-only. Numbered lines, paged at 2000 lines / 50 KiB.",
             {"type": "object",
              "properties": {"path": {"type": "string"},
                             "offset": {"type": "integer", "description": "First line to read, from 1. Default: 1."},
                             "limit": {"type": "integer", "description": "How many lines. Default: 2000, at most 2000 lines or 50 KiB per page."}},
              "required": ["path"]},
             _read),
        # ── search ──
        Tool("search", "Search file contents by regex in the workspace. Read-only.",
             {"type": "object",
              "properties": {
                  "pattern": {"type": "string"},
                  "path": {"type": "string", "description": "Folder to search. Default: the workspace."},
                  "limit": {"type": "integer"},
              },
              "required": ["pattern"]},
             lambda a: search_files(workspace, a["pattern"], int(a.get("limit") or 100), str(a.get("path") or ""))),
        # ── edit ──
        Tool("find_files", "Find files by name in the working folder. Read-only.",
             {"type": "object",
              "properties": {"name": {"type": "string"}, "path": {"type": "string"}, "limit": {"type": "integer"}},
              "required": ["name"]},
             lambda a: find_files(workspace, a["name"], int(a.get("limit") or 50), str(a.get("path") or ""))),
        Tool("write_file", "Write exactly, newline. Independent, different files one step; same one confirm.",
             {"type": "object",
              "properties": {
                  "path": {"type": "string"},
                  "content": {"type": "string"},
              },
              "required": ["path", "content"]},
             lambda a: edit.write(workspace, a["path"], lambda: _ws_write(workspace, a["path"], a["content"])),
             writes=True),
        Tool("edit", "Edit exact text. Independent, different files one step; same file one confirm.",
             {"type": "object",
              "properties": {
                  "path": {"type": "string"},
                  "old_string": {"type": "string"},
                  "new_string": {"type": "string"},
                  "replace_all": {"type": "boolean"},
              },
              "required": ["path", "old_string"]},
             _edit,
             writes=True),
        Tool("delete_file", "Delete a file to trash. Needs permission.",
             {"type": "object",
              "properties": {"path": {"type": "string"}},
              "required": ["path"]},
             lambda a: _ws_delete(workspace, a["path"]),
             writes=True),
        Tool("undo_edit", "Undo the last write to a specific file. Needs permission.",
             {"type": "object",
              "properties": {"path": {"type": "string"}},
              "required": ["path"]},
             lambda a: edit.undo(_real_path(workspace, a["path"])),
             writes=True),
        # ── diff (read-only, before write) ──
        Tool("diff", "Show a unified diff for a file path. Read-only.",
             {"type": "object",
              "properties": {
                  "path": {"type": "string"},
                  "content": {"type": "string"},
              },
              "required": ["path", "content"]},
             lambda a: _ws_diff(workspace, a["path"], a["content"])),
        # ── git (read-only) ──
        Tool("undo_last", "Undo the most recent write across all files. Needs permission.",
             {"type": "object",
              "properties": {},
              "required": []},
             lambda _a: _undo_last(edit),
             writes=True),
        Tool("git_status", "Git status of the repository. Read-only.",
             {"type": "object", "properties": {"path": {"type": "string"}}},
             lambda a: _git_run(_git_folder(workspace, a), ["status"])),
        Tool("git_log", "Git log of the repository. Read-only.",
             {"type": "object", "properties": {"limit": {"type": "integer"}, "path": {"type": "string"}}},
             lambda a: _git_run(_git_folder(workspace, a), ["log", f"--max-count={int(a.get('limit') or 20)}"])),
        Tool("git_diff", "Git diff of the repository. Read-only.",
             {"type": "object", "properties": {"path": {"type": "string"}}},
             lambda a: _git_run(_git_folder(workspace, a), ["diff"])),
        # ── shell ──
        Tool("shell", "Run a shell command. Shell tool, not run_skill or slash command.",
             {"type": "object",
              "properties": {"command": {"type": "string"}, "wait_s": {"type": "integer"}},
              "required": ["command"]},
             lambda a: shell_retry(workspace, a["command"], int(a.get("wait_s") or 0), env=a.get("_env")),
             writes=True),
    ]


def _ws_diff(workspace: str, path: str, content: str) -> str:
    real = _real_path(workspace, path)
    if _is_secret_path(real):
        raise ToolError("that path is private")
    try:
        with open(real, errors="replace") as fh:
            old = fh.read()
    except OSError:
        old = ""
    old_lines = old.splitlines(keepends=True)
    new_lines = content.splitlines(keepends=True)
    diff = unified_diff(old_lines, new_lines, fromfile=path, tofile=path, lineterm="")
    return "\n".join(diff) or "(no diff)"


def _undo_last(edit: EditStore) -> str:
    """Undo the most recent applied edit (LIFO)."""
    result = edit.undo_last()
    if result is None:
        raise ToolError("nothing to undo")
    real_path, restored = result
    return f"Restored {real_path}."
