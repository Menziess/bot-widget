"""A small ACP client: spawn an agent, start a session, run a prompt, answer permissions.

Async, with no opinion about the widget: the caller decides what to do with what comes in, the widget adapter
turns it into the dictionary the bubble draws from.
"""

import asyncio
import inspect
import os
import shlex
import time
from dataclasses import dataclass, field

from acp import PROTOCOL_VERSION, RequestPermissionResponse, text_block
from acp.schema import PermissionOption, ToolCallUpdate
from acp.stdio import spawn_agent_process


@dataclass
class Update:
    """One thing that came in while a turn ran, already flattened to what a reader needs."""

    kind: str  # thought | text | tool | usage | user
    text: str = ""
    message_id: str = ""  # chunks with the same id are one message; empty when the agent sends none
    # Free-form extras: a tool call's status, a usage update's numbers.
    extra: dict = field(default_factory=dict)


@dataclass
class Turn:
    """How one prompt ended, and what it cost in wall time."""

    stop_reason: str = ""
    updates: list = field(default_factory=list)
    started: float = 0.0
    first_update: float = 0.0  # the first text chunk, not the first thing the agent pushes
    ended: float = 0.0
    error: str = ""
    resend: str = ""  # the user's message when the turn failed on a model parse error, kept for resend
    parse_failure: bool = False

    @property
    def first_update_ms(self) -> int:
        return round((self.first_update - self.started) * 1000) if self.first_update else 0

    @property
    def total_ms(self) -> int:
        return round((self.ended - self.started) * 1000) if self.ended else 0


def split_command(command: str) -> list[str]:
    """Split a command line. POSIX shlex treats \\ as an escape, which deletes a Windows path."""
    parts = shlex.split(command, posix=(os.name != "nt"))
    return [p[1:-1] if os.name == "nt" and len(p) > 1 and p[0] == p[-1] == '"' else p for p in parts]


def _option_for(options, allowed) -> str | None:
    """The option id a bubble answer selects. True picks allow once, or the only allow option when once was not offered."""
    if allowed == "allow_always":
        return next((option.option_id for option in options if option.kind == "allow_always"), None)
    if not allowed:
        return None
    once = next((option.option_id for option in options
                 if option.kind.startswith("allow") and option.kind != "allow_always"), None)
    if once:
        return once
    return next((option.option_id for option in options if option.kind.startswith("allow")), None)


def _text_of(content) -> str:
    if isinstance(content, list):
        return "".join(getattr(part, "text", "") for part in content)
    return getattr(content, "text", "") or ""


class AcpClient:
    """One agent process and one session in it.

    allow(title, options) decides a permission request. True allows it once, "allow_always"
    picks the option of that kind when one was offered, False declines, and a coroutine is
    awaited so a caller can wait for the user. The default declines everything, so a mistake
    cannot let an agent write something on its own.
    """

    def __init__(self, command: str, *args: str, cwd: str | None = None, env: dict | None = None,
                 allow=None, on_update=None, widget=None):
        self.command, self.args, self.cwd, self.env = command, args, cwd, env
        self.allow = allow or (lambda _title, _options=(): False)
        self.on_update = on_update or (lambda _update: None)
        self.widget = widget or (lambda _method, _params: {"error": "not available"})
        self.conn = None
        self.process = None
        self.session_id = ""
        self.started = 0.0
        self._open = None
        self._turn = None

    async def __aenter__(self):
        self.started = time.monotonic()
        # The agent needs the whole environment: PATH, HOME and its own provider keys live there.
        env = {**os.environ, **(self.env or {})}
        self._open = spawn_agent_process(self._client, self.command, *self.args, cwd=self.cwd, env=env)
        self.conn, self.process = await self._open.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self._open.__aexit__(*exc)

    @property
    def startup_ms(self) -> int:
        """Milliseconds from spawn to a session that can take a prompt."""
        return round((self._ready - self.started) * 1000) if getattr(self, "_ready", 0.0) else 0

    async def start(self, load: str = "") -> dict:
        """Initialize and open a session; returns what the agent says about itself.

        `load` is a session id from an earlier run: the agent then replays that conversation instead
        of starting an empty one. An agent that cannot load it gets a new session, never an error.
        """
        info = await self.conn.initialize(protocol_version=PROTOCOL_VERSION, client_capabilities={})
        session_id = ""
        interrupted = False
        if load:
            try:
                loaded = await self.conn.load_session(cwd=self.cwd or ".", session_id=load, mcp_servers=[])
                session_id = getattr(loaded, "session_id", "") or load
                interrupted = bool((getattr(loaded, "field_meta", None) or {}).get("interrupted"))
            except Exception:
                session_id = ""  # nothing stored, or an agent without load: a new session is fine
        if not session_id:
            session = await self.conn.new_session(cwd=self.cwd or ".", mcp_servers=[])
            session_id = session.session_id
        self.session_id = session_id
        self._ready = time.monotonic()
        return {"protocol": info.protocol_version,
                "name": getattr(getattr(info, "agent_info", None), "name", ""),
                "version": getattr(getattr(info, "agent_info", None), "version", ""),
                "session": self.session_id, "interrupted": interrupted}

    async def prompt(self, text: str, wake: bool = False) -> Turn:
        """Send one message and wait for the end of the turn, collecting what came in.

        `wake` marks a factory wake in the prompt's `_meta`, so the agent can tell it from a user message.
        """
        turn = Turn(started=time.monotonic())
        self._turn = turn
        try:
            reply = await self.conn.prompt(session_id=self.session_id, prompt=[text_block(text)],
                                           **({"wake": True} if wake else {}))
            turn.stop_reason = reply.stop_reason
            # An agent with something specific to say about the failure puts it here; a bear "refusal"
            # alone leaves the bubble guessing whether it was a 401 or a bad prompt.
            meta = getattr(reply, "field_meta", None) or {}
            turn.error = str(meta.get("error") or "")
            turn.resend = str(meta.get("resend") or "")
            turn.parse_failure = bool(meta.get("parse_failure"))
        except asyncio.CancelledError:
            # On Windows a cancel often arrives as CancelledError (and a WinError 10038
            # on the already-closed socket) instead of a PromptResponse(stop_reason="cancelled").
            # Catching it here is what makes the turn a cancel, not a leaked ERROR.
            turn.stop_reason = "cancelled"
        except Exception as error:  # a dead agent must read as a failed turn, not a traceback
            turn.error = f"{type(error).__name__}: {error}"
            turn.stop_reason = "error"
        finally:
            turn.ended = time.monotonic()
            self._turn = None
        return turn

    async def cancel(self) -> None:
        await self.conn.cancel(session_id=self.session_id)

    # ── the client half of ACP ──────────────────────────────────

    def _client(self, conn):
        self.conn = conn
        return self

    async def session_update(self, session_id: str, update, **kwargs) -> None:
        kind = getattr(update, "session_update", "")
        if kind in ("agent_thought_chunk", "agent_message_chunk", "user_message_chunk"):
            event = Update(kind={"agent_thought_chunk": "thought", "agent_message_chunk": "text",
                                 "user_message_chunk": "user"}[kind], text=_text_of(update.content),
                          message_id=getattr(update, "message_id", None) or "")
            if (getattr(update, "field_meta", None) or {}).get("replace"):
                event.extra["replace"] = True
        elif kind in ("tool_call", "tool_call_update"):
            title = getattr(update, "title", "") or ""
            # H6 fix: on tool_call_update, do not re-emit the same title as a new tool line
            # (AcpClient emits a "tool" update with the same title for both tool_call and
            # tool_call_update, so the transcript lists the title twice).
            if kind == "tool_call_update" and self._turn is not None:
                last_tool_title = None
                for u in reversed(self._turn.updates):
                    if u.kind == "tool" and u.text:
                        last_tool_title = u.text
                        break
                if last_tool_title == title:
                    # Same title as the last tool event: only store the status, don't add a line.
                    event = Update("tool", text="", extra={"status": getattr(update, "status", "") or ""})
                    turn = self._turn
                    if turn is not None:
                        turn.updates.append(event)
                    self.on_update(event)
                    return
            event = Update("tool", text=title,
                           extra={"status": getattr(update, "status", "") or ""})
        elif kind == "available_commands_update":
            event = Update("commands", extra={"commands": [
                (getattr(item, "name", "") or "", getattr(item, "description", "") or "")
                for item in (getattr(update, "available_commands", None) or ())
            ]})
        elif kind == "usage_update":
            meta = getattr(update, "field_meta", None) or {}
            extra = {name: getattr(update, name, None) for name in ("used", "size", "cost")}
            extra["compacted"] = bool(meta.get("compacted"))
            for key in ("jobs", "followup", "jobs_only", "job", "waking"):
                if key in meta:
                    extra[key] = meta[key]
            event = Update("usage", extra=extra)
        else:
            return
        turn = self._turn
        if turn is not None:
            # The number the face cares about is the first word of the answer; a usage update or a
            # tool call before it is not an answer.
            if not turn.first_update and event.kind == "text":
                turn.first_update = time.monotonic()
            turn.updates.append(event)
        self.on_update(event)

    async def ext_method(self, method: str, params: dict) -> dict:
        return self.widget(method, params)

    async def ask(self, method: str, params: dict) -> dict:
        """A question to the agent, over its own extension methods."""
        return await self.conn.ext_method(method, params)

    async def request_permission(self, session_id: str, tool_call: ToolCallUpdate,
                                 options: list[PermissionOption], **kwargs) -> RequestPermissionResponse:
        title = getattr(tool_call, "title", "") or "an action"
        allowed = self.allow(title, options)
        if inspect.isawaitable(allowed):
            allowed = await allowed
        if allowed == "timeout":
            return RequestPermissionResponse(outcome={"outcome": "cancelled"}, field_meta={"timeout": True})
        chosen = _option_for(options, allowed)
        outcome = {"outcome": "selected", "optionId": chosen} if chosen else {"outcome": "cancelled"}
        return RequestPermissionResponse(outcome=outcome)
