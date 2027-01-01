"""An ACP agent as a bot in the bubble: the same calls as the Grok and Hermes links, filled from
ACP events pushed by the agent instead of answers polled over HTTP.

The face never learns which backend it has. It sends, asks for the conversation, and asks
whether the bot is working; this class answers all three from one long-lived agent process that
runs asyncio in a background thread, so no Qt thread ever waits on the agent.
"""

import asyncio
import functools
import getpass
import json
import os
import re
import subprocess
import threading
import time

from botwidget.config import widget_config
from harness import RESUME_PROMPT, approvals
from harness.acp_client import AcpClient, split_command
from harness.agent.jobs import is_background_notice
from harness.agent.netsafe import key_file_problem
from harness.stream_text import collapse_repeats, fold_chunk, note_raw

PREFIX = "acp:"
DEFAULT_TARGET = "hermes-acp"
ACTIVITY_CHARS = 60
PERMISSION_WAIT_S = 600


def face_id(target: str = DEFAULT_TARGET) -> str:
    """The id of the face of an ACP bot."""
    return PREFIX + target


def is_acp(agent_id: str) -> bool:
    """Is this the id of a face that talks ACP?"""
    return isinstance(agent_id, str) and agent_id.startswith(PREFIX)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


# Markers, not a bare print: a login file may write a banner before the command, and an empty
# print must not be read as a PATH. shortcut: a PATH that itself contains the end marker is cut
# there; those characters are not a real PATH.
_PATH_START = "__BWPATH_START__"
_PATH_END = "__BWPATH_END__"
# Prepended when the login shell cannot be read, and only when the folder exists.
_FALLBACK_BINS = ("~/.local/bin", "~/bin", "/usr/local/bin", "~/.cargo/bin")


def _path_between(text: str) -> str | None:
    """The PATH between the markers, "" when the markers are there but empty, None when they are missing."""
    start = text.rfind(_PATH_START)
    if start < 0:
        return None
    start += len(_PATH_START)
    end = text.find(_PATH_END, start)
    if end < 0:
        return None
    return text[start:end]


def _fallback_path() -> str:
    """This process's PATH, with the usual user bins in front when they exist and are not already there."""
    current = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part]
    seen = set(current)
    extra = []
    for raw in _FALLBACK_BINS:
        folder = os.path.expanduser(raw)
        if folder not in seen and os.path.isdir(folder):
            extra.append(folder)
            seen.add(folder)
    return os.pathsep.join(extra + current)


@functools.cache
def login_path() -> tuple[str, str]:
    """(PATH for the agent, why the login shell was not used).

    Login (`-l`), not interactive (`-i`). An interactive startup file can replace the shell
    before `-c` runs, and the command then never prints: exit 0, no PATH. A miss keeps this
    process's PATH plus the usual user bins that exist.
    """
    if os.name == "nt":
        return "", ""
    shell = os.environ.get("SHELL") or "/bin/sh"
    script = f'printf "{_PATH_START}%s{_PATH_END}" "$PATH"'
    problem = ""
    try:
        done = subprocess.run([shell, "-lc", script], capture_output=True, text=True, timeout=5,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        problem = "timed out"
    except OSError as error:
        problem = error.strerror or str(error)
    else:
        found = _path_between(done.stdout)
        if found:
            return found, ""
        problem = ("login shell PATH was empty" if found == ""
                   else f"no PATH printed (exit {done.returncode})")
    return _fallback_path(), problem


def use_login_path(env: dict) -> None:
    """Give the agent the login PATH. A miss is logged and never put in the bubble."""
    path, problem = login_path()
    if path:
        env.setdefault("PATH", path)
    if problem:
        from botwidget.lifecycle import note
        note(f"login shell PATH unavailable ({problem}); using a fallback")


def _connections(config: dict) -> dict:
    """id -> connection. A bot that names one takes its address, model and key file from here."""
    rows = config.get("connections")
    found = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and str(row.get("id") or "").strip():
            found[str(row["id"])] = row
    return found


def configured_bots() -> list[dict]:
    """The ACP faces in widget.json, one entry each: name, command, HARNESS_* env and a key file.

    The key itself is never in widget.json: `key_file` names a file the link reads at start.
    A bot that names a connection uses that connection's address, model and key file.
    """
    config = widget_config()
    entries = config.get("acp_bots")
    links = _connections(config)
    bots = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        name, command = str(entry.get("name") or "").strip(), str(entry.get("command") or "").strip()
        if not name or not command:
            continue
        env = {key: str(value) for key, value in (entry.get("env") or {}).items()
               if str(key).startswith("HARNESS_") and str(key) != "HARNESS_MODEL_API_KEY"}
        if isinstance(entry.get("approve"), dict):
            env["HARNESS_APPROVE"] = json.dumps(entry["approve"])
        key_file = str(entry.get("key_file") or "")
        conn = links.get(str(entry.get("connection") or ""))
        if isinstance(conn, dict) and conn.get("enabled") is False:
            continue  # the connection is off: its bots are not running, and the row stays in the file
        if isinstance(conn, dict):
            base, model = str(conn.get("base_url") or "").strip(), str(conn.get("model") or "").strip()
            key = str(conn.get("key_file") or "").strip()
            if base:
                env["HARNESS_MODEL_BASE_URL"] = base
            if model:
                env["HARNESS_MODEL"] = model
            if key:
                key_file = key
        stored = str(entry.get("id") or "").strip()
        if stored.startswith(PREFIX):
            stored = stored[len(PREFIX):]
        ident = stored or _slug(name)
        if any(bot["id"] == PREFIX + ident for bot in bots):
            continue  # the same id twice would be one face with two agents
        bots.append({"id": PREFIX + ident, "name": name, "command": command, "env": env,
                     "key_file": key_file, "connection": str(entry.get("connection") or ""),
                     "face": str(entry.get("face") or ""), "color": str(entry.get("color") or ""),
                      "debug_launch": entry.get("debug_launch") is True})
    return bots


def target_for(agent_id: str) -> str:
    """The agent command for this face: a configured bot's own command, else the settings or the id."""
    for bot in configured_bots():
        if bot["id"] == agent_id:
            return bot["command"]
    configured = widget_config().get("acp_target")
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return agent_id[len(PREFIX):] or DEFAULT_TARGET


def options_for(agent_id: str) -> dict:
    """The rest of a configured face: its env, its own folder, and the key file it reads at start."""
    bot = next((bot for bot in configured_bots() if bot["id"] == agent_id), None)
    if bot is None:
        return {}
    return {"face": agent_id, "name": bot["name"], "env": bot["env"],
            "key_file": bot["key_file"], "debug_launch": bot.get("debug_launch", False)}


SELF_EDIT_NOTE = "Editing my code…"


def _append_message(messages: list, role: str, text: str, fold: bool, message_id: str = "") -> None:
    """Add one piece to the conversation. Bot text is folded so a repeated final chunk is not shown twice.

    Pieces with one message id are one message. A piece with another id starts a new one; an agent that sends no
    ids keeps the old way, consecutive pieces of one role are one message."""
    previous = messages[-1] if messages else None
    if previous and message_id and previous.get("id") and previous["id"] != message_id:
        previous = None
    if fold:
        if previous and previous["role"] == role:
            messages[-1]["text"] = fold_chunk(messages[-1]["text"], text)
            if not messages[-1]["text"]:
                messages.pop()
            return
        text = fold_chunk("", text)
        if not text:
            return
    elif previous and previous["role"] == role:
        previous["text"] += text
        return
    messages.append({"role": role, "text": text, "ts": time.time(), **({"id": message_id} if message_id else {})})


def _bubble_line(text: str) -> str:
    """One short line for the cloud: the line a thought is on, cut between words and not in one."""
    lines = [" ".join(line.split()) for line in (text or "").splitlines()]
    line = next((line for line in reversed(lines) if line), "")
    if len(line) > ACTIVITY_CHARS:
        line = line[:ACTIVITY_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return line


class AcpLink:
    """One bot on an ACP agent: a session that stays open, and one turn at a time."""

    def __init__(self, target: str, face: str = "", name: str = "", env: dict | None = None, key_file: str = "",
                 now=time.monotonic, debug_launch: bool = False):
        self.target = target
        self.debug_launch = bool(debug_launch)
        self.face = face or face_id(target)
        self._name = name or target
        self.env = dict(env or {})
        self.key_file = key_file
        self.now = now
        self.messages = []
        self.stopped = False
        self.failed = ""
        self._resend = ""  # the message a parse-failed turn answered, kept for resend
        # Read by the face; guarded by the lock because the agent's thread writes them.
        self._lock = threading.Lock()
        self._activity = ""
        self._thought = ""  # what has come in of the thought that is going by; it arrives in pieces
        self._note = ""
        self._context = ""
        self._sending = False
        self._followup = False  # a background job finished and the bot is reading the result
        self._jobs = 0
        self._job_line = ""  # the command still running; a bare count is not shown
        self._tool = False  # a tool is running: the last thing the agent said was a tool, not a thought
        self._tool_name = ""  # which one, for the line under the face
        self._waking = False  # the model is still loading for this turn
        self._halted = False  # the user stopped this turn: nothing of it shows as busy while it winds down
        self._live = False  # the last thing that came was a word of the answer: the chat shows while it is written
        self.jobs_finished = 0  # counts up when a background job ends, so the face can react to the change
        self._said = False  # did this turn put any text in the bubble
        self._pending_text: list = []  # answer pieces while a turn runs: shown only when the turn ends
        self._loading = False  # replaying a stored session: that text goes in front of the new message
        self._history: list[dict] = []
        self._asks = 0
        self._approvals = {}
        self._always = {}  # request id -> label of the allow_always button the prompt offered
        self._decisions = {}  # request id -> (future on the agent's loop, title)
        self._commands = ()  # (name, description) from available_commands_update
        self._client = None
        self._interrupted = False
        self.self_editing = False  # the agent is rewriting this widget's own code: nothing can be typed until it is done
        self.widget = None  # the face sets it: answers what the agent asks about commands and settings
        self.on_change = None  # the face sets it: a new message or question must wake it, even when it sleeps
        self._closed = False
        self._epoch = 0  # a reset bumps it: a turn of an older one must not write into the new chat
        self._booting = True  # history loads at start, before the first message
        self._gate = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._gate = asyncio.Lock()
        self._loop.call_soon(lambda: self._loop.create_task(self._boot()))
        try:
            self._loop.run_forever()
        finally:
            self._loop.close()  # a loop left open keeps its selector and sockets for as long as the process lives

    async def _boot(self) -> None:
        """Load the saved session as the widget starts. A failure here is reported on the first send."""
        try:
            await self._ensure()
        except Exception:
            return
        with self._lock:
            resume = self._interrupted and not self._sending
            if resume:
                self._sending = True
                self._live = False
                self._said = False
                self._activity = "Picking up where it stopped…"
        if resume:
            self._changed()
            await self._turn(RESUME_PROMPT)

    # ── the calls the face knows ────────────────────────────────

    def send(self, text: str, wake: bool = False) -> tuple[bool, str]:
        """Hand the message to the agent. True once it is on its way; a slow start is not an error.

        H8 block 5: a 👍 (thumbs up) is the user's way of saying "this is fine" — no model
        call, no turn. The message is recorded in the chat but the agent is never started.

        While a turn (or a follow-up turn the agent started itself) runs, the message is
        steered into it and read at the next model step instead of rejected: a caller that
        cannot queue (the remote door) then reaches a bot that keeps waking on background
        jobs. Only a stopped turn or an agent that has not started yet still refuses.
        """
        steer_it = False
        with self._lock:
            # H8: 👍 is the user approving the last answer — no model call.
            if text.strip() == "\U0001f44d":
                self.messages.append({"role": "user", "text": text, "ts": time.time()})
                self._changed()
                return True, ""
            if (self._sending or self._followup) and self._client is not None and not self._halted:
                steer_it = True
            elif self._sending or self._followup:
                return False, "still answering the last message"
            else:
                self._sending = True
                self._resend = ""
                self._halted = self._live = False
                self._note = ""
                self.failed = ""
                self.messages.append({"role": "user", "text": text, "ts": time.time()})
                self._said = False
                # Off by default: the raw launch command stays out of the bubble unless asked for.
                # Only a cold start wakes the agent; an agent that is up just starts thinking.
                woken = f"Waking (target: {self.target})" if self.debug_launch else f"Waking {self._name}…"
                self._activity = woken if self._client is None else ""
        if steer_it:
            return self.steer(text, wake=wake)
        asyncio.run_coroutine_threadsafe(self._turn(text, wake=wake), self._loop)
        self._changed()
        return True, ""

    def steer(self, text: str, wake: bool = False) -> tuple[bool, str]:
        """Play a queued message into the running turn instead of waiting for it to end.

        The agent reads it at its next model step. With no turn running it is just a send.
        (send delegates here while a turn runs, so remote callers get the same behaviour.)
        """
        with self._lock:
            running = self._sending or self._followup
            client = self._client
            if running and self._halted:
                return False, "still answering the last message"
            if running and client is None:
                return False, "the agent is not running"
        if not running:
            return self.send(text, wake=wake)
        # Wait for the agent's ack: only then is the message in the chat, so a lost
        # steer reports False instead of looking delivered.
        try:
            result = asyncio.run_coroutine_threadsafe(self._steer(client, text, wake=wake), self._loop).result(30)
        except Exception as error:
            return False, f"{type(error).__name__}: {error}"
        if isinstance(result, dict) and result.get("error"):
            return False, str(result["error"])
        with self._lock:
            self.messages.append({"role": "user", "text": text, "ts": time.time()})
        self._changed()
        return True, ""

    async def _steer(self, client, text: str, wake: bool = False) -> dict:
        return await client.ask("steer", {"text": text, **({"wake": True} if wake else {})})

    def chat(self) -> dict:
        """The conversation so far, one line of activity, and any approval that waits."""
        with self._lock:
            messages = [dict(message) for message in self.messages]
            busy = self._running()
            activity = "" if self._halted else self._activity
            return {"messages": messages, "activity": SELF_EDIT_NOTE if self.self_editing else activity,
                    "thought": "" if self._halted else self._thought, "failed": self.failed,
                    "resend": self._resend,
                    "turn": busy, "approvals": self._approval_rows(),
                    "live": self._live and busy,
                    "waking": busy and (self._waking or activity.startswith("Waking")),
                    "tool": self._tool_name if self._tool and busy else ""}

    def _running(self) -> bool:
        """A turn to show as busy: one is under way and the user has not stopped it. Call with the lock held."""
        return (self._sending or self._followup) and not self._halted

    def available_commands(self) -> tuple:
        """Skill commands the agent advertised, as (name, description). Empty until an update arrives."""
        with self._lock:
            return self._commands

    def ask_agent(self, method: str, params: dict, timeout: float = 30) -> dict:
        """A question to the agent from any thread; its answer, or {"error": ...}."""
        client, loop = self._client, getattr(self, "_loop", None)
        if client is None or loop is None:
            return {"error": "the agent is not running"}
        try:
            return asyncio.run_coroutine_threadsafe(client.ask(method, params), loop).result(timeout)
        except Exception as error:
            return {"error": f"{type(error).__name__}: {error}"}

    def attention(self) -> dict:
        """What waits for you, in the shape the bubble already draws buttons from."""
        with self._lock:
            return {"prompts": [], "browserTakeovers": [], "approvals": self._approval_rows()}

    def _approval_rows(self) -> list:
        """Caller holds the lock. always is true only when the agent offered to remember the command."""
        return [{"requestId": rid, "reason": title, "always": self._always.get(rid, "")}
                for rid, title in self._approvals.items()]

    def _changed(self) -> None:
        if self.on_change:
            self.on_change()

    def decide(self, request_id: str, accept: bool | str, source: str = "bubble", by: str = "") -> bool:
        """Answer a permission request. True accepts once, 'allow_always' remembers it, anything else declines.

        False when nothing with this id waits.
        """
        with self._lock:
            pending = self._decisions.pop(request_id, None)
            if pending is None:
                return False
            self._approvals.pop(request_id, None)
            self._always.pop(request_id, None)
        future, title = pending
        if accept == "allow_always":
            decision, result = "allow_always", "allow_always"
        else:
            decision, result = ("accepted", True) if accept else ("declined", False)
        approvals.record(title, decision, source, by or getpass.getuser())
        self._loop.call_soon_threadsafe(lambda: future.done() or future.set_result(result))
        return True

    def tool_running(self) -> bool:
        """The agent last reported a tool, and has said nothing since: the face works rather than thinks."""
        with self._lock:
            return self._tool and self._sending

    def active(self) -> bool:
        """Is a turn running? The face then keeps looking, so a pushed answer is drawn at once."""
        with self._lock:
            return self._sending or self._booting or self._followup

    def due(self) -> bool:
        """Nothing to poll: the agent pushes its updates."""
        return False

    @property
    def is_polling(self) -> bool:
        return False

    def poll(self) -> None:
        """Nothing to poll."""

    def request_fetch(self) -> None:
        """Nothing to fetch: the pushed updates are already here."""

    def resume(self) -> None:
        """A new message is a fresh attempt: the old note no longer stands."""
        with self._lock:
            self.stopped = False
            self._note = ""

    def trouble(self) -> str:
        """Why the link cannot answer, or "". A cancel, the context meter and a job count are notes, not trouble."""
        with self._lock:
            return self.failed

    def note(self) -> str:
        """A grey line under the conversation: why it stopped, that a send is unsure, or how full the
        context is. A background job adds the command that is still running, and nothing else."""
        with self._lock:
            base = self._note or self._context
            # A number alone ("1 background job") stays after the process is gone and says nothing
            # the user can act on. The line is the command while it runs, and the
            # "reading the result" line while a finished job waits to be picked up.
            line = self._job_line if self._job_line and (self._jobs or self._job_line.startswith("Background job")) else ""
            if base and line:
                return f"{base} · {line}"
            return base or line

    def cancel(self) -> None:
        """Stop the turn that is answering. Starting up is not a turn: a cancel then would end the next one."""
        with self._lock:
            if not (self._sending or self._followup):
                return
            self._halted, self._live = True, False
        self._changed()
        if self._client is not None:
            asyncio.run_coroutine_threadsafe(self._client.cancel(), self._loop)

    def interrupt(self) -> None:
        """Decline what waits for an answer and stop the turn, so a new message can go out."""
        with self._lock:
            waiting = list(self._decisions)
        for request_id in waiting:
            self.decide(request_id, False)
        self.cancel()

    def reset(self) -> None:
        """Forget the conversation: the turn stops, the agent and its saved session go, and the next message starts a
        fresh one. Also what gets a stuck agent going again."""
        self.interrupt()
        with self._lock:
            self._epoch += 1
            self._booting = True  # the face keeps looking until the old agent is gone
        asyncio.run_coroutine_threadsafe(self._restart(), self._loop)

    async def _restart(self) -> None:
        async with self._gate:
            client, self._client = self._client, None
            if client is not None:
                try:
                    await client.__aexit__(None, None, None)
                except Exception:
                    pass
            try:
                os.remove(os.path.join(self.room(), "session.json"))
            except OSError:
                pass
            self._clear_session_store()
            with self._lock:
                self.messages, self._history = [], []
                self._activity = self._thought = self._note = self._context = self.failed = self._resend = ""
                self._sending = self._said = self._followup = self._interrupted = self.stopped = False
                self._pending_text = []
                self._jobs = 0
                self._job_line = ""
                self._booting = False
        self._changed()

    def close(self, wait: float = 0) -> None:
        """Stop the agent process and the loop behind it. A widget that is quitting waits a moment for it, or the agent
        outlives the widget."""
        if self._closed:
            return
        self._closed = True

        async def shutdown():
            if self._client is not None:
                try:
                    await self._client.__aexit__(None, None, None)
                except Exception:
                    pass
            # Boot and the connection's reader tasks outlive a quick close otherwise.
            rest = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
            for task in rest:
                task.cancel()
            await asyncio.gather(*rest, return_exceptions=True)

        # Not waited for: closing runs on the Qt thread, and an agent that is slow to stop froze every animation.
        stop = lambda _future=None: self._loop.call_soon_threadsafe(self._loop.stop)
        try:
            asyncio.run_coroutine_threadsafe(asyncio.wait_for(shutdown(), 5), self._loop).add_done_callback(stop)
        except Exception:
            stop()  # a dead agent has nothing left to close
        if wait:
            self._thread.join(wait)

    # ── the agent, in the background ────────────────────────────

    async def _turn(self, text: str, wake: bool = False) -> None:
        epoch = self._epoch
        try:
            client = await self._ensure()
            with self._lock:
                if self._halted and epoch == self._epoch:  # stopped while the agent was starting
                    self._activity, self._note, self._sending = "", "Cancelled.", False
                    return
            turn = await client.prompt(text, **({"wake": True} if wake else {}))
        except Exception as error:
            with self._lock:
                if epoch != self._epoch:
                    return
                self.stopped = True
                if isinstance(error, FileNotFoundError):
                    # Windows names no file in the error: the first word of the command is the program.
                    program = error.filename or (split_command(self.target) or [""])[0]
                    error = (f"the program {program!r} does not exist. If its path has a space "
                             f"(like /Applications/Bot Widget.app), put the path in quotes in the bot's command.")
                self.failed = f"{self.target} did not start: {error}"
                self._note = self.failed
                self._activity = ""
                self._thought = ""
                self._sending = False
                if self._pending_text:
                    self._flush_pending_text()
            self.self_editing = False
            from botwidget.dev import note_tool
            note_tool(False)
            return
        with self._lock:
            if epoch != self._epoch:
                return
            self._activity = ""
            self._thought = ""
            self._sending = False
            self._tool = False
            if self._pending_text:
                self._flush_pending_text()
            # A failed turn's line must not linger under a later successful answer.
            self.failed = ""
            self._note = ""
            self._resend = turn.resend if turn.parse_failure else ""
            if self.messages and self.messages[-1]["role"] == "bot":
                self.messages[-1]["text"] = collapse_repeats(self.messages[-1]["text"])
            if turn.error:
                self.stopped = True
                self.failed = turn.error
                self._note = turn.error
            elif turn.stop_reason == "refusal":
                self.failed = turn.error or "The model refused to answer."
                self._note = self.failed
            elif turn.stop_reason == "cancelled":
                self._note = "Cancelled."
            elif not self._said:
                # Nothing was said: better a line than a bubble that waits forever.
                self._note = f"The turn ended ({turn.stop_reason or 'no reason given'}) with no answer."
        self.self_editing = False
        from botwidget.dev import note_tool
        note_tool(False)

    def agent_dir(self) -> str:
        """Where the lean agent's session.sqlite for this face lives (not widget.json)."""
        from harness.agent.store import agent_dir as _agent_dir
        merged = {**os.environ, **(self.env or {})}
        return _agent_dir(merged.get("HARNESS_BOT") or "bot", merged)

    def _clear_session_store(self) -> None:
        """Empty the session store in memory and on disk. session.json alone is not enough:
        every new session for this bot reopens the same session.sqlite."""
        from harness.agent.store import SessionStore
        folder = self.agent_dir()
        for path in (folder, os.path.join(folder, "skill")):
            sqlite = os.path.join(path, "session.sqlite")
            if not os.path.exists(sqlite) and not os.path.isdir(path):
                continue
            store = SessionStore(path)
            try:
                store.reset()
            finally:
                store.close()

    def room(self) -> str:
        """This face's own folder: one session file and a usage log per bot, also after a restart."""
        return os.path.expanduser(f"~/.local/share/botwidget/harness/{_slug(self.face[len(PREFIX):])}")

    def _saved_session(self) -> str:
        try:
            with open(os.path.join(self.room(), "session.json")) as fh:
                return str(json.load(fh).get("session") or "")
        except (OSError, ValueError):
            return ""

    def _save_session(self, session_id: str) -> None:
        try:
            os.makedirs(self.room(), exist_ok=True)
            with open(os.path.join(self.room(), "session.json"), "w") as fh:
                json.dump({"session": session_id}, fh)
        except OSError:
            pass  # the conversation still works; it just starts empty next time

    def _environment(self) -> dict:
        """The face's own HARNESS_* values, plus the key read from its file: never from widget.json."""
        env = dict(self.env)
        # Replies to ask_bot come back to this face, whichever bot it is.
        env["HARNESS_FACE"] = self.face
        # The agent process does not inherit the widget environment. The replay log is the exception.
        replay_log = os.environ.get("BOTWIDGET_REPLAY_LOG", "").strip()
        if replay_log:
            env["BOTWIDGET_REPLAY_LOG"] = replay_log
        if self.key_file:
            try:
                with open(os.path.expanduser(self.key_file)) as fh:
                    env["HARNESS_MODEL_API_KEY"] = fh.read().strip()
                if problem := key_file_problem(self.key_file):
                    with self._lock:
                        self._note = problem
            except OSError as error:
                raise RuntimeError(f"cannot read the key file {self.key_file}: {error.strerror}") from error
        return env

    async def _ensure(self):
        """Start the agent on first use, then keep it: a session that stays open is what makes a
        second message cheap."""
        try:
            async with self._gate:
                return await self._open()
        finally:
            with self._lock:
                self._booting = False

    def _ask_widget(self, method: str, params: dict) -> dict:
        if method == "self_edit":
            self.self_editing = bool(params.get("on"))
            self._changed()
            return {"text": "ok"}
        return self.widget(method, params) if self.widget else {}

    async def _open(self):
        if self._client is not None:
            return self._client
        room = self.room()
        os.makedirs(room, exist_ok=True)
        env = self._environment()
        await asyncio.to_thread(use_login_path, env)
        client = AcpClient(*split_command(self.target), cwd=room, env=env,
                           allow=self._ask, on_update=self._updated,
                           widget=self._ask_widget)
        await client.__aenter__()
        with self._lock:
            self._loading = True
        try:
            info = await client.start(load=self._saved_session())
        except BaseException:
            await client.__aexit__(None, None, None)  # a half-started agent still owns a process
            raise
        finally:
            with self._lock:
                self._loading = False
                # The replayed history belongs before the message that woke the agent.
                if self._history:
                    self.messages[:0] = self._history
                    self._history = []
        self._save_session(info["session"])
        self._interrupted = bool(info.get("interrupted"))
        self._client = client
        with self._lock:
            self._booting = False
            # A send that is already waiting keeps the waking line; a startup load stays quiet.
            if self._sending:
                self._activity = (f"Waking (target: {self.target})" if self.debug_launch
                                  else f"{info['name'] or self.target} is awake")
        return client

    async def _ask(self, title: str, options=()) -> bool | str:
        """A permission request: Accept and Decline in the bubble, and Always allow when it was offered.

        The wait is a future on the agent's loop, not a sleeping thread, so the agent's other
        events keep flowing while the question stands. The result is True, False, 'allow_always' or 'timeout' (nobody answered).
        """
        request_id = f"acp-{self._asks}-{round(time.time() * 1000)}"
        self._asks += 1
        future = self._loop.create_future()
        offered = next((option for option in options or () if getattr(option, "kind", "") == "allow_always"), None)
        with self._lock:
            self._approvals[request_id] = title
            if offered is not None:
                self._always[request_id] = "Session" if getattr(offered, "name", "") == "Session" else "Always allow"
            self._decisions[request_id] = (future, title)
        self._changed()
        try:
            return await asyncio.wait_for(future, PERMISSION_WAIT_S)
        except asyncio.TimeoutError:
            with self._lock:
                self._decisions.pop(request_id, None)
                self._approvals.pop(request_id, None)
                self._always.pop(request_id, None)
                self._note = "No answer in time, so the action was declined."
            approvals.record(title, "declined", "timeout", "")
            return "timeout"

    def _apply_replace(self, text, message_id):
        """Replace the message with this id, or append when it is not in the chat yet."""
        for index in range(len(self.messages) - 1, -1, -1):
            if self.messages[index].get("id") == message_id:
                if text:
                    self.messages[index]["text"] = text
                else:
                    del self.messages[index]
                return
        if text:
            _append_message(self.messages, "bot", text, fold=True, message_id=message_id)

    def _flush_pending_text(self):
        """The turn is over: buffered answer pieces go to the chat, in order, so the normal bubble appears whole."""
        pending, self._pending_text = self._pending_text, []
        for text, message_id, is_replace in pending:
            if is_replace:
                self._apply_replace(text, message_id)
            elif text:
                self._tool = False
                self._thought = ""
                self._said = True
                note_raw({"source": "acp", "kind": "text", "text": text})
                _append_message(self.messages, "bot", text, fold=True, message_id=message_id)
                self._live = True

    def _updated(self, update) -> None:
        """One pushed update: a thought is the activity, answer text is the answer, a tool is its title."""
        if update.kind == "commands":
            with self._lock:
                self._commands = tuple(
                    (str(name or ""), str(description or ""))
                    for name, description in (update.extra.get("commands") or ()))
            return
        wake = False
        tool = False
        with self._lock:
            if self._loading and update.kind in ("text", "user") and update.text:
                if update.kind == "user" and is_background_notice(update.text):
                    return  # a failed background job: the bot restates it, the history does not
                role = "user" if update.kind == "user" else "bot"
                _append_message(self._history, role, update.text, fold=role == "bot", message_id=update.message_id)
                return
            # A lone space is a piece of the thought: without it "November 26" read "November26".
            running = self._running()  # a late thought after the turn ended would leave the cloud up for good
            if update.kind == "thought" and not running:
                pass
            elif update.kind == "thought" and (update.text.strip() or (self._thought and update.text)):
                self._tool = self._live = False
                self._thought += update.text
                self._activity = _bubble_line(self._thought)
            elif update.kind == "tool" and not running:
                pass
            elif update.kind == "tool":
                # The cloud holds thoughts only; what tool runs is told by its name under the face.
                self._tool, self._live = True, False
                self._thought = ""
                named = re.match(r"\w+", update.text or "")  # an update of a running call has no title
                if named:
                    self._tool_name = named[0]
                if self._activity.startswith("Waking"):
                    self._activity = ""
                tool = wake = True
            elif update.kind == "usage":
                if update.extra.get("jobs_only"):
                    if "waking" in update.extra:
                        self._waking = bool(update.extra.get("waking"))
                    # A job count must not wipe the context meter.
                    if "job" in update.extra:
                        self._job_line = str(update.extra.get("job") or "")
                    if update.extra.get("jobs") is not None:
                        running = int(update.extra.get("jobs") or 0)
                        self.jobs_finished += max(0, self._jobs - running)
                        self._jobs = running
                        # A finished job's line ("reading the result") must stay while it is
                        # being picked up; the result delivery clears it via followup=False.
                        if not running and not update.extra.get("job"):
                            self._job_line = ""
                    if update.extra.get("followup") is not None:
                        self._followup = bool(update.extra.get("followup"))
                        if self._followup:
                            self._halted = False
                        self._live = False
                        if not self._followup:
                            # A turn the agent started itself (a finished job) ends here; nothing else clears its thought.
                            self._activity = self._thought = ""
                            self._tool = False
                            if self._pending_text:
                                self._flush_pending_text()
                    wake = True
                else:
                    used, size = update.extra.get("used") or 0, update.extra.get("size") or 0
                    if update.extra.get("compacted"):
                        self._context = "Compacted older turns."
                    elif size:
                        percent = used * 100 / size
                        # Only show a percentage note when the window is at least half full.
                        if percent >= 50:
                            shown = "<1" if percent < 1 else str(int(percent))
                            self._context = f"Context {shown}% full."
                        else:
                            self._context = ""
                    else:
                        self._context = ""
            elif update.kind == "user" and update.text and not is_background_notice(update.text):
                self.messages.append({"role": "user", "text": update.text, "ts": time.time()})
                wake = True
            elif update.kind == "text" and update.extra.get("replace"):
                if running:
                    self._pending_text.append((update.text, update.message_id, True))
                else:
                    self._apply_replace(update.text, update.message_id)
                self._live = bool(update.text and not running)
                wake = True
            elif update.kind == "text" and update.text and not self._halted:
                if running:
                    self._pending_text.append((update.text, update.message_id, False))
                else:
                    self._tool = False
                    self._thought = ""
                    self._said = True
                    note_raw({"source": "acp", "kind": "text", "text": update.text})
                    _append_message(self.messages, "bot", update.text, fold=True, message_id=update.message_id)
                    self._live = True
                wake = True
        if tool:
            from botwidget.dev import note_tool
            note_tool(True)
        if wake:
            self._changed()
