"""The lean agent v0: an ACP agent with one bot's conversation on disk and a chat completions model
behind it.

No tools yet. A turn is: store the message, build the request, stream the answer into the bubble,
store the answer, write a usage line, and only then let a summary run. This turn does not wait
for it. The next request is built from the last stored summary and does not wait for a pending
one; a pending summary is appended when it finishes, before a later request. A summary never
runs while an answer streams; one that finishes late is stored before a later turn. It starts
when the answer filled FILL_SUMMARISE of
the window, or when the chat holds more than SUMMARY_AFTER messages, or when usage_growth()
sees the newest input tokens spike above the median of the turns before it.
"""

import asyncio
import copy
import hashlib
import inspect
import json
import os
import platform
import socket
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from acp import PROTOCOL_VERSION
from acp.schema import (
    AgentMessageChunk,
    AgentThoughtChunk,
    AvailableCommand,
    AvailableCommandsUpdate,
    InitializeResponse,
    LoadSessionResponse,
    NewSessionResponse,
    PermissionOption,
    PromptResponse,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
    ToolCallUpdate,
    UsageUpdate,
    UserMessageChunk,
)

from harness import RESUME_PROMPT, approvals
from harness.agent import app_task, context, decision_graph, router
from harness.agent.models import ModelError, ParseError
from harness.agent.procs import CANCEL
from harness.agent.store import SessionStore, agent_dir
from harness.agent.tools import TOOL_OUTPUT, Tool, ToolError, Tools, repair_json
from harness.agent.turn import (
    GoalJudge,
    Governor,
    LoopDetector,
    Step,
    Turn,
    _verdict,
    call_key,
    goal_judge_enabled,
    goal_judge_messages,
    goal_judge_timeout,
    mark_referenced,
)
from harness.agent.workspace import (
    _diff_text,
    _is_secret_path,
    _real_path,
    _segment_read_only,
    compute_edit,
    outside_workspace,
    prefix_matches,
    project_root,
    replace_once,
    shell_refused,
    shell_segments,
    shell_texts,
)
from harness.stream_text import fold_chunk, note_raw, silent_nudge

MAX_STEPS = 200  # default for HARNESS_MAX_STEPS: a tool loop that never settles must still end the turn
FINAL_ANSWER_TOOL = "final_answer"  # a final_answer call on the frozen last step still carries the answer
PLANNING_INTERVAL = 0  # default for HARNESS_PLANNING_INTERVAL: every N tool steps, record a one-line plan; 0 is off
TOOL_WRITE_STUB = 120  # characters of a spilled tool result the session keeps at write time; the whole output stays in the spill file
SEARCH_STEPS = 10  # default for HARNESS_SEARCH_STEPS: this many steps of only searches in a row end the turn; 0 is off
OWN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # the checkout this runs from
LOOP_REPEATS = 3  # default for HARNESS_LOOP_REPEATS: the same call with the same arguments and result this many times in a row
FAIL_STEPS = 3  # default for HARNESS_FAIL_STEPS: one kind of call failing this many times in a row ends the turn
CIRCLE_STEPS = 3  # default for HARNESS_CIRCLE_STEPS: rewriting the same file after a failing check this many times in a row ends the turn
# A skill is over when the model calls one of these. A message that ends without a call (a bare "let me look") gets
# the skill guard's nudge code to go on first.
SKILL_ENDINGS = {"done": "Call this when the skill is finished and you have said the result.",
                 "wait_for_user": "Call this when you have asked the user something and wait for the answer.",
                 "not_for_me": "Call this, and say nothing else, when the user's message has nothing to do with this "
                               "skill's task."}
_POINTER_TOOLS = {"computer_click", "computer_scroll", "computer_type", "computer_key", "computer_drag"}
# One shared list: a 400/404/422 is worth a condense-and-retry only when it names the context or the
# template; any other 400 is a refusal of the request itself, not of its size.
_CONTEXT_MARKERS = ("context", "template", "exceed", "too long", "too large", "token limit",
                    "context_size", "n_ctx", "maximum context")


def _condense_worthy(error: Exception) -> bool:
    """Whether a refused request is worth shortening the history and retrying once."""
    text = str(error)
    if text.startswith(("HTTP 429:", "HTTP 5")):
        return True
    if text.startswith(("HTTP 400:", "HTTP 404:", "HTTP 422:")):
        low = text.lower()
        return any(marker in low for marker in _CONTEXT_MARKERS)
    return False


def _acts_anywhere(name: str) -> bool:
    """Pointer, keyboard and browser actions work on whatever is on screen: a saved yes lasts the session, never longer."""
    return name == "browser_act" or (name.startswith("computer_") and name != "computer_window")


def tool_title(name: str, arguments: dict) -> str:
    """What the bubble says a call does: `shell: ls -la`, or `change_setting: key=sound, value=false`."""
    # Whole values: a question to approve must show the end of a long command too.
    if len(arguments) == 1:
        return f"{name}: {next(iter(arguments.values()))}"
    return f"{name}: " + ", ".join(f"{key}={value}" for key, value in arguments.items())


# One shared list: what went wrong per error kind, and what to try. The description never quotes
# the failed call or its raw output — only the kind, the tool, the exit code and the hint. Order
# matters: the specific kinds come before the general ones whose words they contain.
_FAILURE_KINDS = (
    ("refusal list", "that app is on the owner's refusal list", "the user does that one by hand; do not look for another way"),
    ("allow list", "that app is not on the owner's allow list", "the user does that one by hand; do not look for another way"),
    ("password field", "that is a password field", "the user types it, never you"),
    ("list the controls", "no control with that role and name",
     "list the controls of that app first and use a name from that list"),
    ("no such menu item", "no such menu item", "write the path as File > Save As... with the names the menu shows"),
    ("needs text", "an argument is missing",
     "click needs text, the visible text of the link or button; fill needs text, the label of the field, and value"),
    ("needs an http", "only http and https addresses work", "give a full address that starts with https://"),
    ("no link or button", "no link or button with that text", "read the tab first and use its exact text"),
    ("no field labelled", "no field with that label", "read the tab first and use its exact label"),
    ("has not allowed this to control", "macOS has not allowed it yet",
     "tell the user to allow the app that runs the widget under Privacy & Security > Accessibility"),
    ("old_string was not found", "the old_string was not found in the file",
     "match the file exactly, including indentation and whitespace"),
    ("old_string matches", "the old_string matches more than once",
     "add surrounding lines so it matches once"),
    ("keychain", "the keychain is not available", ""),
    ("timed out", "it timed out", "make it shorter, or run it in the background"),
    ("is past the end", "the offset is past the end of the file", "read from a smaller offset"),
    ("no such file", "not found", "check the path or name"),
    ("not found", "not found", "check the path or name"),
    ("permission denied", "permission denied", "check access to the file or command"),
    ("access denied", "permission denied", "check access to the file or command"),
    ("private", "that path is private", "use another path"),
    ("refused", "refused", "the call is refused; try another approach"),
    ("user stopped", "stopped by the user", ""),
)


def _failure_description(name: str, error_text: str) -> str:
    """Generate a short description of a tool failure without quoting the failed call verbatim.

    Extracts the error kind, the tool, the exit code if present, and a hint of what to try.
    The description must not quote the call arguments or raw output that repeats the call.
    """
    import re

    lower = error_text.lower()
    error_kind, hint = "", ""
    for needle, kind, try_hint in _FAILURE_KINDS:
        if needle in lower:
            error_kind, hint = kind, try_hint
            break

    # The exit code only comes from the shape "shell failed (127)" or "git failed (128)".
    exit_match = re.search(r"failed \((\d+)\)", error_text)
    exit_code = exit_match.group(1) if exit_match else ""
    # 127 is a missing program, whichever words the shell used ("command not found", "not found").
    if exit_code == "127":
        error_kind = "that program is not installed or not on PATH"
        hint = "Install it, or add its folder to your PATH and open a new terminal."

    parts = ["The tool failed"]
    if name:
        parts.append(f"({name})")
    if exit_code:
        parts.append(f"exit code {exit_code}")
    if error_kind:
        parts.append(error_kind)
    text = " ".join(parts) + "."
    return f"{text} {hint}" if hint else text


# A read result that starts with one of these is a failure. A file body that merely contains the word is not.
_FAILED_RESULT = ("The tool failed", "The user declined", "The user did not answer")

BRIEF_PROMPT = ("Write down what a helper needs from this conversation to carry out the user's last request: facts, "
                "names, dates and decisions that matter. Leave out the rest. At most 120 words, plain text.")
SKILL_IDLE_S = 600  # a skill that waited this long for the user is over; the chat answers
SKILL_SUMMARY_MAX = 150  # characters of a skill's reply copied to the main conversation
BRIEF_SHORT = 1500  # characters of conversation a skill gets as they are, without a model to pick from them


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def _final_answer_text(step: Step) -> str:
    """The answer a final_answer call carries, or "" when the step did not call it with one."""
    for call in step.calls:
        if ((call.get("function") or {}).get("name") or "") != FINAL_ANSWER_TOOL:
            continue
        raw = (call.get("function") or {}).get("arguments") or "{}"
        try:
            args = json.loads(repair_json(raw)) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            continue
        text = str(args.get("answer") or args.get("text") or "").strip()
        if text:
            return text
    return ""


class LiveAnswer:
    """The answer of one turn, as one message that is written while the model writes it. Every piece goes through
    one stage. Words that turn out to be progress are taken back."""

    def __init__(self, agent, session_id: str, endings):
        self.agent, self.session_id, self.endings = agent, session_id, endings
        self.message_id = uuid.uuid4().hex
        self.text = ""
        self.first = 0.0  # when the first word went out, not the first event

    async def add(self, value: str, new_step: bool) -> None:
        new = fold_chunk(self.text, value, None, self.endings, new_step)
        if new == self.text:
            return
        old, self.text = self.text, new
        self.first = self.first or time.monotonic()
        replace = not new.startswith(old)
        await self.agent._chunk(self.session_id, "agent", new if replace else new[len(old):], self.message_id, replace)

    async def back(self, text: str) -> None:
        if self.text == text:
            return
        self.text = text
        self.first = self.first if text else 0.0
        await self.agent._chunk(self.session_id, "agent", text, self.message_id, True)


class LeanAgent:
    """One bot per process: the widget starts one agent per face, with HARNESS_BOT naming the file."""

    def __init__(self, bot: str, model, folder: str | None = None, tools: Tools | None = None):
        self.bot = bot
        self.model = model
        workspace = os.environ.get("HARNESS_WORKSPACE") or ""
        permission = os.environ.get("HARNESS_WORKSPACE_PERMISSIONS") or "ask"
        permission = {"allowlist": "allow", "allow-for-session": "allow_session"}.get(permission, permission)
        diff_mode = os.environ.get("HARNESS_DIFF_PERMISSIONS") or "ask"
        self.diff_edit_mode = diff_mode  # ask | always | never
        self.tools = tools or Tools(os.environ.get("HARNESS_MCP_SERVER") or "",
                                    {name.strip() for name in
                                     (os.environ.get("HARNESS_MCP_READ_ONLY") or "").split(",") if name.strip()},
                                    workspace=workspace, permission=permission)
        self.folder = folder or agent_dir(bot)
        self.stores: dict[str, SessionStore] = {}
        self._cwds: dict[str, str] = {}  # the folder the ACP client opened each session in
        self._own_tools = tools is None  # only tools built here follow the session's folder
        from harness.agent.workspace import ShellAllow
        self.shell_allow = ShellAllow(
            os.environ.get("HARNESS_SHELL_ALLOW_FILE") or os.path.join(self.folder, "shell-allow.json"),
            tuple((os.environ.get("HARNESS_SHELL_ALLOW") or "").split(",")))
        try:
            config = json.loads(os.environ.get("HARNESS_APPROVE") or "{}")
        except ValueError:
            config = {}
        from harness.agent.workspace import ApproveRules, approvals_path, check_rules, migrate_approved
        approvals = approvals_path(self.folder)
        migrate_approved(approvals)
        self.rules = ApproveRules(approvals, config if not check_rules(config) else {},
                                  os.path.basename(os.path.abspath(self.folder)))
        # HARNESS_SHELL_READONLY=0 makes every shell command ask again.
        self.shell_readonly_free = os.environ.get("HARNESS_SHELL_READONLY", "1") != "0"
        from harness.agent.workspace import load_skills
        self.skills = {skill["name"].lower(): skill for skill in load_skills(os.environ.get("HARNESS_CONTEXT_PATHS") or "")}
        self._tasks: set = set()  # a task that nothing refers to can be dropped before it ends
        self._summarising = False
        self._streaming = False  # an answer is on its way to the bubble
        self._stream_idle = asyncio.Event()
        self._stream_idle.set()  # set while no answer is streaming; a late summary waits on it
        self._instant_last: dict = {}  # per session: the last instant action, for "again"
        self._prompt_cache: dict[str, tuple[str, str]] = {}  # per session: (prompt digest, last plain answer)
        self._governors: dict[str, Governor] = {}  # per session: guard limits, reset at each new prompt
        self.router_classifier = None  # a callable text -> route name; None uses router.classify locally
        self._route = "main"  # the route of the turn in progress, for the usage line
        self._summary_task = None  # compaction from the previous turn, running in the background
        self._last_request = None  # the messages just sent, so a summary can extend them instead of re-prefilling
        self._last_specs = None  # the capped tool list those messages were sent with
        self.conn = None
        self._cancelled: set[str] = set()
        self._turns: set[str] = set()  # a session with a turn running: only then does a cancel mean anything
        self._checked = False  # the model server was reached once already
        self._waking = False  # the bubble was told the model is loading
        self._stops: dict[str, threading.Event] = {}
        self._replies: dict[str, object] = {}
        self._queues: dict[str, asyncio.Queue] = {}
        self._tool_stops: dict[str, tuple] = {}  # session -> (event for the tool's thread, event for the loop)
        self._self_editing = False
        self._tool_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="harness-tool")
        self._skill = None  # the store of the skill that is running, made when the first one starts
        self._skill_ended = ""  # done or wait_for_user, once the model has said so in the turn that just ran
        self.jobs = None  # background shell jobs; created once a workspace exists
        self._job_tools_ready = False
        self._tool_session = ""
        self._workspace = ""
        self._inbox: dict[str, list[str]] = {}
        self._steers: dict[str, list[tuple[str, bool]]] = {}  # (text, wake) played into a running turn: read at the next model step
        self._locks: dict[str, asyncio.Lock] = {}
        self._aio = None
        self._shutting = False
        self._task_session = ""
        self._task_runner = None
        self._decision_graph = decision_graph.DecisionGraph()

    # ── ACP ─────────────────────────────────────────────────────

    def on_connect(self, conn) -> None:
        self.conn = conn

    async def initialize(self, protocol_version: int, client_capabilities=None, client_info=None, **kwargs):
        return InitializeResponse(protocol_version=PROTOCOL_VERSION,
                                  agent_capabilities={"loadSession": True},
                                  agent_info={"name": f"lean-agent ({self.bot})", "version": "0"})

    async def new_session(self, cwd: str, additional_directories=None, mcp_servers=None, **kwargs):
        session_id = f"{self.bot}-{int(time.time())}"
        self._cwds[session_id] = cwd or ""
        self._task_session = session_id
        self.stores[session_id] = SessionStore(self.folder)
        self._advertise_skills(session_id)
        return NewSessionResponse(session_id=session_id)

    async def load_session(self, cwd: str, session_id: str, mcp_servers=None,
                           additional_directories=None, **kwargs):
        """A restart finds the conversation where it was: the same file, replayed to the widget."""
        store = self.stores.setdefault(session_id, SessionStore(self.folder))
        store.sanitize()
        self._cwds[session_id] = cwd or ""
        self._task_session = session_id
        self._adopt_tasks()
        self._advertise_skills(session_id)
        # Jobs left by the agent before this one are picked up now, not at the next message: one that ends in the
        # meantime must still be reported to this session.
        self._aio = asyncio.get_running_loop()
        self._tool_session = session_id
        self._workspace = self._workspace_for(session_id)
        self._ensure_job_tools()
        for index, message in enumerate(store.messages(limit=context.KEEP_TURNS * 2)):
            if message["role"] == "notice":
                continue  # a failed job: the bot restates it, the history does not show it as the user
            if message["role"] == "tool":
                # An ordinary tool line stays out of the bubble. A decline must still be said,
                # or a restart looks like the write happened.
                if "declined" not in message["text"]:
                    continue
            await self._chunk(session_id, "user" if message["role"] == "user" else "agent", message["text"],
                              f"{session_id}:{index}")
        # A turn that was open when the process went away: say so, so the widget can ask it to pick up again.
        await self._jobs_ping(session_id)  # the count under the chat: a job adopted above is still running
        return LoadSessionResponse(field_meta={"interrupted": True}) if store.get("open_turn") else None

    def _advertise_skills(self, session_id: str) -> None:
        """Each skill becomes a slash command in the widget, sent once the session exists."""
        if not self.skills or self.conn is None:
            return
        update = AvailableCommandsUpdate(session_update="available_commands_update", available_commands=[
            AvailableCommand(name=skill["name"], description=skill["description"]) for skill in self.skills.values()])
        task = asyncio.get_running_loop().create_task(self.conn.session_update(session_id=session_id, update=update))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _skill_store(self) -> SessionStore:
        """The session a skill runs in, apart from the conversation of the bot."""
        if self._skill is None:
            self._skill = SessionStore(os.path.join(self.folder, "skill"))
        return self._skill

    async def _skill_target(self, main: SessionStore, text: str) -> SessionStore:
        """Where this message is answered: a skill that is started, or still waits for the user, has a session of its
        own with the skill and a brief of the conversation. The rest goes to the conversation."""
        name = text.split(None, 1)[0][1:].lower() if text.startswith("/") and text.split() else ""
        if name in self.skills:
            skill = self._skill_store()
            skill.reset()
            self._run_skill(skill, text)
            skill.add("user", text + await self._brief(main))
            main.set("skill_active", str(time.time()))
            return skill
        if self._skill_waiting(main):
            skill = self._skill_store()
            skill.add("user", text)
            return skill
        return main

    @staticmethod
    def _skill_waiting(main: SessionStore) -> bool:
        """A skill is running or waits for the user, and has not waited so long that the chat should answer."""
        try:
            return time.time() - float(main.get("skill_active") or 0) < SKILL_IDLE_S
        except ValueError:
            return False

    async def _answer_in(self, session_id: str, main: SessionStore, store: SessionStore,
                         wake: bool = False) -> PromptResponse:
        """Answer in the conversation, or in the skill's session and then tell the conversation what it said."""
        seen = store.count()
        response = await self._answer(session_id, store, wake=wake)
        if store is main:
            return response
        if self._skill_ended == "not_for_me":
            main.set("skill_active", "")
            return await self._answer(session_id, main)  # the same message, now for the chat
        # Only the summary of what the skill did goes to the conversation;
        # the full transcript stays in the skill session.
        summary = self._skill_summary(store.messages()[seen:])
        if summary:
            main.add("bot", summary)
        self._after_skill(main, response)
        return response

    def _after_skill(self, main: SessionStore, response: PromptResponse) -> None:
        """The skill is over when it said so or the user cancelled; otherwise the clock for waiting starts again."""
        over = response.stop_reason == "cancelled" or self._skill_ended == "done"
        main.set("skill_active", "" if over else str(time.time()))

    @staticmethod
    def _skill_summary(messages: list[dict]) -> str:
        """Bounded summary of what the skill said, joined from bot messages."""
        bot_parts = [m["text"] for m in messages if m["role"] == "bot"]
        if not bot_parts:
            return ""
        joined = " ".join(bot_parts)
        return joined[:SKILL_SUMMARY_MAX] if len(joined) > SKILL_SUMMARY_MAX else joined

    async def _brief(self, main: SessionStore) -> str:
        """What a skill needs from the conversation so far, picked out by the model; the last lines as they are when
        it cannot."""
        recent = main.messages(limit=9)[:-1]
        if not recent and not main.summary:
            return ""
        lines = "\n".join(f"{m['role']}: {m['text'][:600]}" for m in recent)
        if len(lines) + len(main.summary) <= BRIEF_SHORT:
            return "\n\nThe conversation so far:\n" + ((main.summary + "\n") if main.summary else "") + lines
        try:
            brief = await asyncio.to_thread(
                self.model.complete, [{"role": "system", "content": BRIEF_PROMPT},
                                      {"role": "user", "content": (main.summary + "\n" if main.summary else "") + lines}])
        except Exception:
            return "\n\nThe conversation so far:\n" + lines
        return "\n\nWhat matters from the conversation so far:\n" + brief.strip()

    def _run_skill(self, store: SessionStore, text: str) -> None:
        """A message that starts with /name of a skill puts that skill's text in front of the model, for this turn and
        the ones after it, until another skill is run."""
        name = text.split(None, 1)[0][1:].lower() if text.startswith("/") and text.split() else ""
        skill = self.skills.get(name)
        if skill:
            from harness.agent.workspace import skill_body
            store.set("skill_deny", ",".join(skill.get("deny") or []))
            store.set("skill", f"The user ran the skill /{skill['name']} (file: {skill['path']}). Follow it:\n"
                               + skill_body(skill)
                               + "\n\nCall the tool done when the skill is finished, wait_for_user when you wait for the "
                               "user's answer, and not_for_me when the user's message has nothing to do with the skill. "
                               "Never end a message on only a promise to do something.")

    async def ext_method(self, method: str, params: dict) -> dict:
        """What the widget may ask of this agent: the output of a tool that only reads. The agent already holds the
        connections those tools use (Chrome asks the user to Allow for every new one), so the widget asks it
        instead of opening its own. The widget may also leave a note in the conversation, for the model to read back."""
        if method == "note":
            store = self.stores.get(self._tool_session)
            if store is None:
                return {"error": "no conversation to add to"}
            store.add("tool", str(params.get("text") or ""))
            return {"text": "noted"}
        if method == "steer":
            # Into the running turn, at its next model step: the turn reads it from _steers, it does not wait
            # for the turn to end. With no turn running it waits in _steers for the next turn.
            if not self._tool_session:
                return {"error": "no conversation to steer"}
            text = str(params.get("text") or "")
            if not text:
                return {"error": "nothing to steer"}
            # Drained by the running turn at its next model step, or by the next turn as its opener.
            self._steers.setdefault(self._tool_session, []).append((text, bool(params.get("wake"))))
            return {"text": "steering"}
        if method != "tool":
            return {"error": f"unknown question {method}"}
        tool = self.tools.find(str(params.get("name") or ""))
        if tool is None or tool.writes:
            return {"error": "that tool is not one to ask for"}
        try:
            result = tool.run(params.get("arguments") or {})
            if inspect.isawaitable(result):
                result = await result
        except ToolError as error:
            return {"error": str(error)}
        return {"text": str(result)}

    async def _widget(self, method: str, **params) -> str:
        if self.conn is None:
            return "No widget is connected."
        try:
            answer = await self.conn.ext_method(method, params)
        except Exception as error:
            return f"The widget did not answer: {error}"
        return str(answer.get("error") or answer.get("text") or "")

    def _self_tools(self) -> list:
        """Ask about myself: a topic at a time, so nothing of it sits in the prompt until it is needed."""
        async def about(args: dict) -> str:
            topic = str(args.get("topic") or "")
            if topic == "skills":
                return "\n".join(f"/{s['name']}: {s['description']}" for s in self.skills.values()) or "No skills."
            if topic == "approvals":
                return approvals.recent()
            if topic == "bot":
                workspace = self._workspace_for(self._tool_session) or "none"
                lines = [f"- {name}{' (asks first)' if tool.writes else ''}: {tool.description.split('. ')[0].rstrip('.')}"
                         for name, tool in sorted(self.tools.tools.items())]
                return (f"{self.bot}, running on {platform.system()} {platform.release()}. Workspace (relative paths and search start here): {workspace}. "
                        "What I can do, one tool per line:\n" + "\n".join(lines))
            if topic == "commands":
                return await self._widget("commands")
            if topic == "settings":
                return await self._widget("settings", key=str(args.get("key") or ""))
            return ("Topics: skills (my skill commands), bot (my name and what each of my tools does), "
                    "commands (slash commands of the widget, not tools), "
                    "settings (the widget's settings), approvals (who accepted or declined what, lately). "
                    "Call about_me again with a topic.")

        def string(what: str) -> dict:
            return {"type": "string", "description": what}

        return [
            Tool("about_me", "Look up widget setup by topic. Commands are slash commands, not tools.",
                 {"type": "object", "properties": {"topic": string("skills, bot, commands, settings or approvals"),
                                                   "key": string("for settings: one setting's name")}}, about),
            Tool("run_skill", "Start a named slash command or skill. This is not the shell tool.",
                 {"type": "object", "properties": {"name": string("the skill or command, with the slash and any arguments")},
                  "required": ["name"]}, lambda args: self._widget("run", name=str(args.get("name") or "")),
                 writes=True),
            Tool("move_me", "Move this widget to x, y or a screen edge. User is asked first.",
                 {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"},
                                                   "edge": string("left, right, top or bottom")}},
                 lambda args: self._widget("move", x=args.get("x"), y=args.get("y"), edge=args.get("edge")),
                 writes=True),
            Tool("show_on_screen", "Draw a note or circle on the screen. User is asked first.",
                 {"type": "object", "properties": {"kind": string("note, circle or clear"),
                                                   "x": {"type": "integer"}, "y": {"type": "integer"},
                                                   "text": string("what to show, at most 120 characters"),
                                                   "radius": {"type": "integer"}, "seconds": {"type": "integer"}},
                  "required": ["kind"]},
                 lambda args: self._widget("mark", **{k: args.get(k) for k in
                                                      ("kind", "x", "y", "text", "radius", "seconds")}),
                 writes=True),
            Tool("change_setting", "Change one widget setting; the user is asked first.",
                 {"type": "object", "properties": {"key": string("the setting's name"),
                                                   "value": string("the new value, as JSON")},
                  "required": ["key", "value"]},
                 lambda args: self._widget("set", key=str(args.get("key") or ""), value=str(args.get("value") or "")),
                 writes=True),
        ]

    async def cancel(self, session_id: str, **kwargs) -> None:
        """Stop the turn now. A cancel with no turn running is dropped: it used to arrive before the
        turn it was meant for, and cancel that one.
        When HARNESS_CANCEL_JOBS is "1", also kill all running background jobs for this session."""
        # Kill running background jobs before the early return: even a cancel with no active turn
        # should stop background jobs that the user started.
        if os.environ.get("HARNESS_CANCEL_JOBS", "0") == "1" and self.jobs:
            self.jobs.kill_all()
        if session_id not in self._turns:
            return
        self._cancelled.add(session_id)
        if tool := self._tool_stops.get(session_id):
            tool[0].set()
            tool[1].set()
        if stop := self._stops.get(session_id):
            stop.set()
        if reply := self._replies.get(session_id):
            try:
                # Not close(): it waits for the reading thread's lock, so it held the whole agent until the model's
                # next chunk. A shutdown ends that read at once and the server stops generating.
                reply.fp.raw._sock.shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError):
                pass  # already closed
        if queue := self._queues.get(session_id):
            queue.put_nowait(("cancelled", ""))

    async def prompt(self, session_id: str, prompt, **kwargs) -> PromptResponse:
        from harness.agent import read_stub

        main = self.stores.setdefault(session_id, SessionStore(self.folder))
        # Skills run in their own session; a skill an older version left in the conversation would ride along forever.
        main.set("skill", "")
        main.set("skill_deny", "")
        text = "".join(block.text for block in prompt if getattr(block, "text", ""))
        self._route = router.classify(text, self.router_classifier)
        store = main
        if text != RESUME_PROMPT:
            # A wake is system news, not the user: store it as a notice so a later wake never
            # becomes the turn's user_text and buries the user's own question.
            main.add("notice" if kwargs.get("wake") else "user", text)
            store = await self._skill_target(main, text)
        elif self._skill_waiting(main):
            store = self._skill_store()
        main.set("open_turn", "1")
        self._cancelled.discard(session_id)
        self._aio = asyncio.get_running_loop()
        read_stub.reset(self)  # a new turn: the per-turn read-count starts at zero
        self._governors.setdefault(session_id, Governor()).reset()  # a new turn: guard limits start again
        # The lock keeps a job result out of this turn. It is delivered after the lock drops.
        async with self._session_lock(session_id):
            self._turns.add(session_id)
            try:
                response = None
                if store is main and text != RESUME_PROMPT:
                    response = await self._instant(session_id, main, text)
                response = response or await self._answer_in(session_id, main, store, wake=bool(kwargs.get("wake")))
                # Only a turn that ended says so. One cut off by a vanished client (an error, a cancelled task) leaves
                # the flag, and the next start picks the turn up again.
                main.set("open_turn", "")
                return response
            finally:
                self._turns.discard(session_id)
                self._cancelled.discard(session_id)
                await self._end_self_edit()

    async def _end_self_edit(self) -> None:
        if self._self_editing:
            self._self_editing = False
            await self._widget("self_edit", on=False)

    async def _begin_self_edit(self, name: str, arguments: dict, workspace: str = "") -> None:
        """A write to this widget's own Python files: the widget locks its input field until the turn is over, and
        does not restart on the half-written code meanwhile."""
        if self._self_editing or name not in ("write_file", "edit", "delete_file") or not arguments.get("path"):
            return
        try:
            target = _real_path(workspace or self._workspace or "", str(arguments["path"]))
        except ToolError:
            return
        if target.endswith(".py") and any(target.startswith(os.path.join(OWN_ROOT, part) + os.sep)
                                          for part in ("botwidget", "harness")):
            self._self_editing = True
            await self._widget("self_edit", on=True)

    async def _instant(self, session_id: str, main: SessionStore, text: str) -> PromptResponse | None:
        """A message that is one fixed action runs that tool at once, with no model call; None when it is not."""
        import json

        from harness.agent import instant
        started = time.monotonic()
        found = instant.parse(text, self._instant_last.get(session_id))
        if found is None:
            return None
        await self._offer_tools(session_id, main)
        name, arguments = found
        call = {"id": uuid.uuid4().hex, "function": {"name": name, "arguments": json.dumps(arguments)}}
        main.add("bot", "", calls=json.dumps([call]))
        first_action = time.monotonic()
        result = await self._use_tool(session_id, main, call)
        failed = result.startswith(_FAILED_RESULT) or result.startswith("There is no tool")
        if not failed:
            self._instant_last[session_id] = found
        said = result if failed else "Done."
        await self._chunk(session_id, "agent", said, uuid.uuid4().hex)
        main.add("bot", said)
        try:
            model_name = self.model.model  # an instant action may run with no model at all
        except Exception:
            model_name = ""
        main.usage({"at": round(time.time(), 3), "bot": self.bot, "model": model_name,
                    "ms": round((time.monotonic() - started) * 1000),
                    "first_ms": round((time.monotonic() - started) * 1000),
                    "first_action_ms": round((first_action - started) * 1000),
                    "steps": 1, "input_tokens": 0, "output_tokens": context.estimate(said),
                    "cached_tokens": 0, "route": self._route, "instant": True})
        return PromptResponse(stop_reason="end_turn")

    async def _offer_tools(self, session_id: str, store: SessionStore) -> bool:
        """The tools this turn may use. True when a skill runs: it also gets the ways to end itself."""
        self._tool_session = session_id
        self._aio = asyncio.get_running_loop()
        self._workspace = self._workspace_for(session_id)
        self.tools._store = store  # workspace staleness state lives in this session's meta table
        await self.tools.start()
        self._ensure_job_tools()
        self.tools.add(self._pin(store))
        for t in (*self._memory_tools(), *self._self_tools()):
            self.tools.add(t)
        skill_on = bool(store.get("skill"))
        self.tools.hide([pattern for pattern in store.get("skill_deny").split(",") if pattern])
        self.tools.reset_used()  # a new turn offers every tool again
        self._skill_ended = ""
        for name, what in SKILL_ENDINGS.items():
            if skill_on:
                self.tools.add(Tool(name, what, {"type": "object", "properties": {}}, lambda _args: "Ok."))
            else:
                self.tools.discard(name)
        return skill_on

    @staticmethod
    def _prompt_digest(messages: list[dict]) -> str:
        """SHA-256 of the JSON-serialised message list, with consecutive duplicate turns folded away.

        A repeated user message would otherwise differ from the previous turn only by the
        previous turn itself sitting in the history. Dropping those immediately-preceding
        user/assistant pairs (plain text, no tool calls) makes a repeat hash the same as
        the turn it repeats, while any other change in the history still changes the hash.
        """
        last_user = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get("role") == "user"), None)
        if last_user is not None:
            # Only the newest user message carries the date anchor, so compare
            # the texts without it: an older repeat never had it appended.
            def plain(message):
                return str(message.get("content") or "").split("\nDate: ", 1)[0]

            end = last_user
            while (end >= 2 and messages[end - 1].get("role") == "assistant"
                   and not messages[end - 1].get("tool_calls")
                   and messages[end - 2].get("role") == "user"
                   and plain(messages[end - 2]) == plain(messages[last_user])):
                end -= 2
            if end != last_user:
                messages = messages[:end] + messages[last_user:]
        return hashlib.sha256(json.dumps(messages, sort_keys=True, default=str).encode()).hexdigest()

    async def _answer(self, session_id: str, store: SessionStore, wake: bool = False) -> PromptResponse:
        # Learned from earlier turns only: a pattern must already be repeated before it may skip a model call.
        self._decision_graph = decision_graph.DecisionGraph.load(
            decision_graph.graph_path(self.folder)) if os.environ.get("HARNESS_DECISION_GRAPH") != "0" \
            else decision_graph.DecisionGraph()
        if os.environ.get("HARNESS_DECISION_GRAPH") != "0":
            # Record patterns from the loop log (the stored session) before this turn, so a turn
            # whose end skipped _record_turn still leaves its transitions behind.
            self._decision_graph.learn_new(store.messages())
        skill_on = await self._offer_tools(session_id, store)
        # A factory wake only: every running job, including one adopted from before a reset, so the bot can
        # judge hanging jobs itself. User messages and job follow-ups never get this listing.
        wake_note = self.jobs.wake_listing() if wake and self.jobs else ""
        offered = {name for name in self.tools.tools if self.tools.find(name) is not None}
        history = store.messages(limit=12)
        earlier_users = [m["text"] for m in history if m["role"] == "user"]
        # The turn is about the user's own message; a wake (notice) only supplies user_text
        # when no user message exists at all (a pure wake turn).
        turn = Turn(user_text=next(
            (m["text"] for m in reversed(store.messages()) if m["role"] == "user"), "")
            or next((m["text"] for m in reversed(store.messages()) if m["role"] == "notice"), ""),
                    earlier=tuple(m["text"] for m in history if m["role"] == "bot"),
                    prior_user=earlier_users[-2] if len(earlier_users) >= 2 else "",
                    offered=offered, skill_on=skill_on)
        governor = self._governors.setdefault(session_id, Governor())
        governor.reset()  # direct _answer callers (job follow-ups) get a fresh limit too
        goal_judge = GoalJudge() if goal_judge_enabled() else None
        required = ""
        capped = False  # the step cap was hit: one more step on the frozen request, tools forbidden, then the turn ends
        cap_notice = ""
        frozen_messages: list[dict] | None = None  # the last request, replayed byte-identically on the capped step
        frozen_specs: list[dict] | None = None
        max_steps = max(_env_int("HARNESS_MAX_STEPS", MAX_STEPS), 1)
        loop = LoopDetector(_env_int("HARNESS_LOOP_REPEATS", LOOP_REPEATS), _env_int("HARNESS_SEARCH_STEPS", SEARCH_STEPS),
                            _env_int("HARNESS_FAIL_STEPS", FAIL_STEPS), max_steps=max_steps,
                            circle_steps=_env_int("HARNESS_CIRCLE_STEPS", CIRCLE_STEPS))
        started = time.monotonic()
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "steps_detail": []}
        cancelled = False
        steps = 0
        replayed_total = 0  # model calls skipped by the decision graph, for the usage line
        first_action = 0.0  # when the first tool call was decided, for the usage line
        last = {}
        planning_interval = _env_int("HARNESS_PLANNING_INTERVAL", PLANNING_INTERVAL)
        tool_steps = 0  # steps that made a tool call; planning counts these, not nudge steps
        progress: list[list[str]] = []
        notice = ""
        retried = False
        answer = LiveAnswer(self, session_id, SKILL_ENDINGS if skill_on else ())
        if (ack := router.first_reply(self._route)):
            await self._chunk(session_id, "thought", ack)  # visible at once; the main model still answers
        await self._fold_pending(store)  # a finished pending summary folds in now, no wait for one in flight
        self._stream_idle.clear()
        self._streaming = True

        try:
            if hasattr(self.model, "loading") and await asyncio.to_thread(self.model.loading):
                await self._set_waking(session_id, True)
            if not self._checked and hasattr(self.model, "ready"):
                await asyncio.to_thread(self.model.ready)
                self._checked = True
            messages = context.build(store, self.bot, model=self.model, workspace=self._workspace,
                                     tools=self.tools.specs(turn))
            # Freeze the older-result tail for this turn: rebuilds below reuse this
            # snapshot, so tool results landing mid-turn only append as role=tool
            # messages and never shift the bytes before them.
            tail = context.snapshot_tool_results(store)
            if wake_note:
                messages.append({"role": "user", "content": wake_note})
            turn.budget_warning = store.get("warning")
            digest = self._prompt_digest(messages)
            cached = self._prompt_cache.get(session_id)
            if cached and cached[0] == digest and cached[1] and session_id not in self._cancelled:
                # Identical to the previous turn and nothing changed since: replay its answer
                # without a model call, and store it as this turn's answer.
                await self._chunk(session_id, "agent", cached[1], uuid.uuid4().hex)
                store.add("bot", cached[1])
                self._record_turn(store, said=cached[1], cancelled=False, started=started,
                                   first=answer.first, steps=0, last={}, usage=usage, messages=messages,
                                   first_action=0.0, route=self._route)
                return PromptResponse(stop_reason="end_turn")
            # Past FILL_CONDENSE the request would fail on size, so fold the oldest turns first,
            # model-free: no summary call while the answer streams, and none before this request.
            if context.fill_ratio(0, counted=False, store=store, bot=self.bot, model=self.model,
                                  workspace=self._workspace) >= context.FILL_CONDENSE \
                    and self._fold_oldest(store):
                messages = context.build(store, self.bot, model=self.model, workspace=self._workspace,
                                         tools=self.tools.specs(turn), tail=tail)
                if wake_note:
                    messages.append({"role": "user", "content": wake_note})
                turn.budget_warning = store.get("warning")
                digest = self._prompt_digest(messages)
            await self._usage(session_id, store)
            while True:  # the max_steps stop rule in the table ends this; a closing step ends it too
                if capped and frozen_messages is not None:
                    # Frozen last step: replay the previous request exactly, so the cached prefix
                    # survives; required="none" forbids tool calls, so the step must answer in text.
                    step_messages = copy.deepcopy(frozen_messages)
                    step_specs = frozen_specs
                else:
                    await self._drain_steers(session_id, store, messages)
                    step_messages, step_specs = messages, None
                steps += 1
                mark = answer.text  # what stays on screen if this step turns out to be progress
                try:
                    prior_results = store.tool_results(None)
                except Exception:
                    prior_results = []
                try:
                    step = await self._step_or_retry_stall(session_id, store, step_messages, usage, answer,
                                                           governor.nudged, required,
                                                           specs=step_specs)
                except ModelError as error:
                    # H8: the API refused the whole prompt: shorten the history and go on, once.
                    if retried or not _condense_worthy(error) or not await self._condense(store, messages):
                        raise
                    retried = True
                    messages = context.build(store, self.bot, model=self.model, workspace=self._workspace,
                                            tools=self.tools.specs(turn), tail=tail)
                    turn.budget_warning = store.get("warning")
                    digest = self._prompt_digest(messages)
                    continue
                required = ""
                if prior_results and not step.cancelled:
                    mark_referenced(step, prior_results)
                    store.mark_unconsumed([item["id"] for item in prior_results
                                          if str(item["id"]) not in step.referenced])
                cancelled = cancelled or step.cancelled
                last = {"finish": step.finish, "calls": len(step.calls), "thought_chars": step.thought_chars,
                        "text_tail": step.text[-200:], **({"condensed": True} if retried else {})}
                if capped:
                    # The one frozen step after the cap: plain text is the answer, a final_answer call
                    # still carries it, and any other call is dropped, not run — so the turn ends here
                    # however the model answered, and no tool loop can continue past the cap.
                    await self._abandon_pending(step)
                    last["step_limit"] = max_steps
                    if step.cancelled:
                        break
                    if final_text := _final_answer_text(step):
                        await answer.back(mark)
                        await answer.add(final_text, True)
                    elif step.calls:
                        notice = cap_notice
                    break
                if step.cancelled or not step.calls:
                    await self._abandon_pending(step)  # a cancel or a closing step keeps no reads running
                    verdict = _verdict(turn, governor, loop, step, [])
                    if verdict.action == "nudge":
                        nudge = verdict.nudge
                    elif (goal_judge is not None and not step.cancelled
                          and step.text.strip() not in ("", "\U0001f44d")
                          and session_id not in self._cancelled):
                        nudge = await self._judge_final(goal_judge, turn, step)
                    else:
                        nudge = None
                    if nudge is not None:
                        if not nudge.keeps_text:
                            await answer.back(mark)
                            await self._chunk(session_id, "thought", step.text)
                        if step.text.strip():
                            messages.append({"role": "assistant", "content": step.text})
                        messages.append({"role": "user", "content": nudge.code})
                        required = nudge.tool  # asked for one tool: the next request has to call it
                        continue
                    break
                if step.calls and not first_action:
                    first_action = time.monotonic()
                turn.record((call.get("function") or {}).get("name") or "" for call in step.calls)
                ending = [name for name in step.tool_names if name in SKILL_ENDINGS] if skill_on else []
                if ending:
                    if silent_nudge(step.tool_names):  # else the skill's closing words come with its closing call
                        await answer.back(mark)
                else:
                    await answer.back(mark)
                    progress.append(step.chunks)
                    await self._chunk(session_id, "thought", step.text)
                messages.append({"role": "assistant", "content": "", "tool_calls": step.calls})
                # A skill ending is not a tool the next turn should see. Storing it as its own bot
                # row made the skill's reply start with a blank.
                keep_calls = not (ending and set(step.tool_names) <= set(SKILL_ENDINGS))
                if keep_calls:
                    # The next turn reads the store, so the call itself has to be there before the results.
                    store.add("bot", "", calls=json.dumps(step.calls))
                # H6: execute tool calls with parallel reads, cheap-first, dedup, and guard-rails.
                results = await self._execute_calls(session_id, store, step.calls, step.pending)
                if session_id in self._cancelled:
                    cancelled = True  # the user stopped it while a tool ran: no further request to the model
                have = {m["call_id"] for m in store.messages() if m["role"] == "tool" and m.get("call_id")}
                for call, result in zip(step.calls, results, strict=False):
                    messages.append({"role": "tool", "tool_call_id": call["id"],
                                     "content": TOOL_OUTPUT + "\n" + result})
                    # A skip, a duplicate or an unknown tool never reaches _note_tool. The next turn
                    # still needs a tool row for this id, or the stored tool_calls have no result.
                    cid = call.get("id") or ""
                    if keep_calls and cid and cid not in have:
                        store.add("tool", str(result), call_id=cid)
                        have.add(cid)
                if cancelled:
                    break
                tool_steps += 1
                if planning_interval > 0 and tool_steps % planning_interval == 0:
                    await self._planning_checkpoint(store, messages, remaining=max_steps - steps,
                                                     user_text=turn.user_text)
                turn.tool_failed = bool(results) and all(str(result).startswith("The tool failed") for result in results)
                verdict = _verdict(turn, governor, loop, step, results, step_index=steps)
                if verdict.action == "nudge":
                    # A loop budget tripped: hand the model the directive and let it act on it, instead of
                    # ending the turn. The second trip of the same budget stops it.
                    messages.append({"role": "user", "content": verdict.nudge.code})
                    required = verdict.nudge.tool
                    continue
                if verdict.action == "stop":
                    if verdict.reason.kind == "max_steps":
                        # Freeze the request this step was sent: the next step replays it with tools
                        # forbidden, so the turn still gets its answer without moving the prefix.
                        capped = True
                        cap_notice = verdict.reason.notice
                        last["step_limit"] = verdict.reason.budget
                        if self._last_request is not None:
                            frozen_messages = copy.deepcopy(self._last_request)
                            frozen_specs = copy.deepcopy(self._last_specs) if self._last_specs is not None else None
                        required = "none"
                        continue
                    notice = verdict.reason.notice
                    last["loop"] = verdict.reason.subject
                    break
                if ending:
                    self._skill_ended = ending[0]
                    break
                replayed_total += await self._replay_decision(session_id, store, step, results, messages, turn)
            await self._drain_steers(session_id, store, messages)  # a steer that arrived during the last step
            if not answer.text and progress and not cancelled:
                for index, value in enumerate(progress[-1]):  # no closing message: the last thing said is all there is
                    await answer.add(value, index == 0)
            if notice:
                await self._chunk(session_id, "agent", notice, uuid.uuid4().hex)
        except ParseError as error:
            # Retries are spent. Say it plainly, and carry the message that was answered so the
            # widget can offer it for resend; completed steps stay done and are not re-run.
            failed = "The model server could not parse its output. Your message is still available to send again."
            await self._chunk(session_id, "agent", failed, uuid.uuid4().hex)
            store.add("bot", failed)
            store.usage({"at": round(time.time(), 3), "bot": self.bot, "model": self.model.model,
                         "ms": round((time.monotonic() - started) * 1000), "route": self._route,
                         "error": str(error)[:300]})
            meta = {"error": failed, "parse_failure": True}
            if turn.user_text:
                meta["resend"] = turn.user_text
            return PromptResponse(stop_reason="refusal", field_meta=meta)
        except ModelError as error:
            if str(error).startswith("The model sent no data"):
                stalled = f"The model stopped answering ({error}). I stopped this turn; say continue to try again."
                await self._chunk(session_id, "agent", stalled, uuid.uuid4().hex)
                store.add("bot", stalled)
                return PromptResponse(stop_reason="end_turn")
            store.usage({"at": round(time.time(), 3), "bot": self.bot, "model": self.model.model,
                         "ms": round((time.monotonic() - started) * 1000), "route": self._route,
                         "error": str(error)[:300]})
            # The reason travels in _meta: "refusal" alone cannot tell a 401 from a bad prompt.
            return PromptResponse(stop_reason="refusal", field_meta={"error": str(error)[:300]})
        finally:
            self._streaming = False
            self._stream_idle.set()
            await self._set_waking(session_id, False)
        cancelled = cancelled or session_id in self._cancelled
        self._cancelled.discard(session_id)
        said = answer.text
        if said and steps == 1 and not last.get("calls") and not cancelled:
            # Only a single plain-text step can be replayed verbatim: a tool turn's
            # answer depends on what the tools returned, a multi-step turn's answer
            # depends on the nudges between steps, and a stopped turn's partial
            # answer is not an answer to replay.
            self._prompt_cache[session_id] = (digest, said)
        if said:
            store.add("bot", said)
        if notice:
            store.add("bot", notice)
        if self._record_turn(store, said=said, cancelled=cancelled, started=started, first=answer.first, steps=steps, last=last,
                             usage=usage, messages=messages, first_action=first_action, route=self._route,
                             replayed=replayed_total):
            note = "Context is growing fast — summarising now."
            await self._chunk(session_id, "agent", note, uuid.uuid4().hex)
            store.add("bot", note)
        return PromptResponse(stop_reason="cancelled" if cancelled else "end_turn")

    async def _judge_final(self, judge: GoalJudge, turn: Turn, step: Step):
        """Ask the same model whether the closing text answers the request. Fail-open: a timeout, an
        error, or an unparseable reply closes the turn, so a judge that cannot answer never holds it."""
        if not hasattr(self.model, "complete"):
            return None
        try:
            raw = await asyncio.wait_for(
                asyncio.to_thread(self.model.complete, goal_judge_messages(turn.user_text, step.text)),
                timeout=goal_judge_timeout())
        except Exception:
            return None
        return judge.review(raw or "")

    async def _planning_checkpoint(self, store: SessionStore, messages: list, *, remaining: int,
                                   user_text: str) -> None:
        """Every planning_interval tool steps: ask for a one-line plan, store it, and tell the model
        how many steps are left. A failed plan call still leaves the remaining-steps hint."""
        plan = ""
        try:
            result = await asyncio.to_thread(
                self.model.complete,
                [{"role": "system", "content": "Write a one-line plan for the remaining work. One line only, no preamble."},
                 {"role": "user", "content": f"Goal: {user_text}\nWhat remains, and the next step, in one line."}])
            lines = (result or "").strip().splitlines()
            plan = lines[0].strip() if lines else ""
        except Exception:
            plan = ""
        if plan:
            store.set("plan", plan)
        messages.append({"role": "system",
                        "content": f"Planning checkpoint: you have {remaining} steps remaining."
                                   + (f" Plan: {plan}" if plan else "")})

    @staticmethod
    def _handover_block(messages: list) -> str:
        """Machine-generated checklist from the stored calls, appended to a condensation summary.

        No model call: files, last command and exit code come from the stored calls and tool
        rows, and open obligations from Turn.record's unchecked-change derivation. Empty when
        nothing was tracked, so a plain-text condensation gains no line. Approvals are asked
        and answered synchronously in _use_tool, so none can be pending at condensation."""
        import re

        from harness.agent.obligations import FILE_WRITERS

        turn = Turn("", set())
        files: list[str] = []
        last_command = ""
        last_shell_id = ""
        exits: dict[str, str] = {}
        pending: set[str] = set()
        last_writer = ""
        last_writer_path = ""
        last_failed = False
        for message in messages:
            if message.get("role") == "tool":
                text = str(message.get("text") or "")
                failed = text.startswith("The tool failed") or bool(re.search(r"failed \(\d+\)", text))
                last_failed = failed
                call_id = message.get("call_id") or ""
                if call_id in pending:
                    pending.discard(call_id)
                    if failed:
                        match = re.search(r"(?:failed \(|exit code[: ]+|returncode[: ]+)(\d+)", text)
                        exits[call_id] = match.group(1) if match else ""
                    else:
                        exits[call_id] = "0"  # a non-failure shell result ran to completion
                continue
            try:
                calls = json.loads(message.get("calls") or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            for call in calls if isinstance(calls, list) else []:
                function = call.get("function") or {}
                name = function.get("name") or ""
                try:
                    arguments = json.loads(repair_json(function.get("arguments") or "{}"))
                except json.JSONDecodeError:
                    arguments = {}
                if not name:
                    continue
                turn.record([name])
                if name in FILE_WRITERS or name == "read_file":
                    path = str(arguments.get("path") or "")
                    if path and path not in files:
                        files.append(path)
                if name in FILE_WRITERS:
                    last_writer, last_writer_path = name, str(arguments.get("path") or "")
                if name == "shell":
                    last_command = str(arguments.get("command") or "")
                    last_shell_id = call.get("id") or ""
                    if last_shell_id:
                        pending.add(last_shell_id)
        # The exit belongs to the last shell call, not to whichever tool row came first.
        last_exit = exits.get(last_shell_id, "") if last_shell_id else ""
        if not files and not last_command and not turn.needs_check and not last_failed:
            return ""
        obligations = []
        if turn.needs_check:
            obligations.append(f"unchecked change: {last_writer} on {last_writer_path} still needs a "
                               "checker (read it back or run it) before closing")
        if last_failed:
            obligations.append("failed_tool: the last tool call failed; retry it fixed, or say it failed")
        lines = ["Handover (machine-generated):",
                  "- Files touched: " + (", ".join(files) if files else "none")]
        if last_command:
            lines.append(f"- Last command: {last_command}")
            lines.append("- Exit code: " + (last_exit if last_exit else "not recorded"))
        lines.append("- Open obligations: " + ("; ".join(obligations) if obligations else "none open"))
        lines.append("- Pending approvals: none recorded at condensation")
        return "\n".join(lines)

    async def _condense(self, store: SessionStore, messages: list | None = None) -> bool:
        """Fold the oldest two turns (4 messages) into the summary and delete them. False when that is not possible:
        the message being answered is never among them. The summary is asked for on top of the failed
        request, so its prefix stays warm in the server's cache; only the oldest turns are dropped after."""
        older = store.messages()
        asked = max((i for i, m in enumerate(older) if m["role"] in ("user", "notice")), default=0)
        if asked < 4:
            return False
        try:
            summary = await asyncio.to_thread(
                self.model.complete, context.condense_request(messages, older[:4]))
            block = self._handover_block(older[:4])
            store.db.execute("delete from messages where id in (select id from messages order by id limit 4)")
            store.db.commit()
            # The handover rides in the summary, which build_prefix pushes in the pinned
            # prefix at a fixed position, so stable-cache ordering is unchanged.
            store.append_summary(summary + ("\n" + block if block else ""))  # appends, never replaces the earlier summary
            # The mark counts stored messages from the oldest, so it moves down with the four that left.
            store.set("summary_upto", str(max(0, int(store.get("summary_upto") or 0) - 4)))
        except Exception:
            return False
        return True

    def _fold_oldest(self, store: SessionStore) -> bool:
        """Fold the oldest four unfoldered turns without a model call: spill the text, mark the
        fold, and delete them, so the next request starts lighter. False when the current
        message would be among the four, or when there is nothing to fold."""
        older_all = store.messages()
        start = int(store.get("summary_upto") or 0)
        asked = max((i for i, m in enumerate(older_all) if m["role"] in ("user", "notice")), default=0)
        # Leave the keep batch alone: folding here would eat the turns the background summary
        # would fold after the answer, and a short history is already hard-capped by build().
        if asked < start + 4 or len(older_all) - 4 <= context.KEEP_TURNS * 2:
            return False
        older = older_all[start:start + 4]
        if len(older) < 4:
            return False
        text = "\n".join(f"{m['role']}: {m['text']}" for m in older)
        try:
            self._deterministic_fold(store, older, start + 4, text)
            store.db.execute("delete from messages where id in "
                            "(select id from messages order by id limit 4 offset ?)", (start,))
            store.db.commit()
            store.set("summary_upto", str(start))
        except Exception:
            return False
        return True

    async def _replay_decision(self, session_id: str, store: SessionStore, step: Step, results: list,
                               messages: list, turn: Turn) -> int:
        """Run recorded next calls without a model call, when their guards pass. Returns the count.

        One single-call step only, through _execute_calls, so the tool's own permission path still
        runs; lookup() already refused writing tools, placeholders, failed predecessor results
        and calls whose check (file/dir still exists) fails. A replayed result can itself be a
        recorded predecessor, so the chain continues until no edge matches or a state repeats.
        """
        if turn.skill_on or len(step.calls) != 1 or session_id in self._cancelled:
            return 0
        if os.environ.get("HARNESS_DECISION_GRAPH") == "0":
            return 0
        allowed = {name for name in self.tools.tools
                   if (tool := self.tools.find(name)) is not None and not tool.writes}
        seen: set = set()
        prev_call, prev_result, replayed_count = step.calls[0], str(results[0]), 0
        while True:
            call = self._decision_graph.lookup(prev_call, prev_result, allowed, self._workspace)
            if call is None:
                return replayed_count
            state = (call["function"]["name"], call["function"]["arguments"], prev_result)
            if state in seen:
                return replayed_count
            seen.add(state)
            store.add("bot", "", calls=json.dumps([call]))
            replayed = await self._execute_calls(session_id, store, [call])
            if not replayed or session_id in self._cancelled:
                return replayed_count + bool(replayed)
            messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
            for result in replayed:
                # _execute_calls/_use_tool already stored the tool row via _note_tool; add
                # one only when it stored none (e.g. an unchanged-read stub), never a duplicate.
                if not any(m.get("call_id") == call["id"] for m in store.messages()
                           if m["role"] == "tool"):
                    store.add("tool", str(result), call_id=call["id"])
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": TOOL_OUTPUT + "\n" + result})
            turn.record([call["function"]["name"]])
            replayed_count += 1
            prev_call, prev_result = call, str(replayed[0])

    def _record_turn(self, store: SessionStore, *, said: str, cancelled: bool, started: float, first: float, steps: int,
                     last: dict, usage: dict, messages: list, first_action: float = 0.0, route: str = "main",
                     replayed: int = 0) -> bool:
        """What the turn cost, written down; and the summary of older turns, started once the answer is stored.

        Returns whether usage_growth() tripped on the line just written, so the turn can
        say so; growth forces the summary as a filled window does, instead of waiting on it.
        """
        if os.environ.get("HARNESS_DECISION_GRAPH") != "0":
            # The graph loaded at the start of this turn: learn_new() counts only new messages.
            self._decision_graph.learn_new(store.messages())
            self._decision_graph.save(decision_graph.graph_path(self.folder))
        counted = bool(usage["prompt_tokens"])
        store.usage({"at": round(time.time(), 3), "bot": self.bot, "model": self.model.model,
                     "ms": round((time.monotonic() - started) * 1000),
                     "first_ms": round((first - started) * 1000) if first else 0,
                     "first_action_ms": round((first_action - started) * 1000) if first_action else 0,
                     "route": route,
                     "steps": steps, "replayed": replayed, "last_step": last,
                     "input_tokens": usage["prompt_tokens"] or sum(context.estimate(m["content"], self.model)
                                                                   for m in messages if m.get("content")),
                     "output_tokens": usage["completion_tokens"] or context.estimate(said, self.model),
                     "cached_tokens": usage["cached_tokens"],
                     "steps_detail": usage.get("steps_detail", []),
                     "cache_ratio": usage["cached_tokens"] / usage["prompt_tokens"] if usage["prompt_tokens"] else 0.0,
                     # A cancel before the first usage chunk has no cache figure; 0 would look measured.
                     "estimated": not counted,
                     "cancelled": cancelled})
        # Old tool results become stubs at every turn's end, before the summary trigger fires.
        # The keep is the one the next request's build() uses: the agent builds with model_window=0.
        # Batched on the same pool threshold as build(): below it nothing flips.
        # Gated on the same cache check as build(): the usage line just written is the
        # previous request for the next build, so a warm cache keeps results verbatim
        # here too, or the next build could not restore them.
        store.stub_old_results(context._adaptive_result_keep(0),
                               threshold=int(context._budget_chars(0) * context._adaptive_result_share(0)),
                               stub_older=context._cache_cold(store))
        # After the answer is stored, and only then. This turn does not wait, and neither does
        # the next request: it builds from the last stored summary and folds a finished
        # pending one in at its build. A summary still in flight keeps the task.
        # One request, not the turn's total: usage["prompt_tokens"] sums every step, so a
        # multi-step turn trips FILL_SUMMARISE even when no single request was near full.
        # The largest step's prompt is the fullest request the window ever saw.
        reported = max((step.get("prompt_tokens") or 0 for step in usage.get("steps_detail") or []),
                       default=usage["prompt_tokens"])
        filled = context.fill_ratio(
            reported, counted=bool(reported), store=store, bot=self.bot, model=self.model,
            workspace=self._workspace) >= context.FILL_SUMMARISE
        growth = context.usage_growth(store)
        if not cancelled and not self._summarising:
            # Reported tokens size a fold the fill trigger already started; a long chat
            # with a small reported prompt still folds by message count. A 0 means no
            # usage chunk, so an estimate-triggered fold keeps the message-count path.
            # A growth-only fold likewise keeps the message-count path: no reported size.
            self._summary_task = asyncio.create_task(
                self.summarise(store, filled=filled or growth,
                               reported_tokens=reported if filled and reported else None))
        return growth

    async def _drain_steers(self, session_id: str, store: SessionStore, messages: list) -> None:
        """Play in what was steered into this turn: stored and in the next request.

        Not chunked back: the widget already shows the message when it is played,
        so a user chunk here would append it a second time.
        """
        steers = self._steers.pop(session_id, [])
        for text, wake in steers:
            store.add("notice" if wake else "user", text)
            messages.append({"role": "user", "content": text})
            if wake and self.jobs:
                if listing := self.jobs.wake_listing():
                    messages.append({"role": "user", "content": listing})

    async def _fold_pending(self, store: SessionStore) -> None:
        """Fold a finished pending summary into the stored one, before this request is built.

        A summary still in flight is left alone: this request uses the last stored summary,
        and the pending one folds in at a later build. Folding is idempotent, so the
        summary task and this call never both report it.
        """
        try:
            folded = store.fold_pending_summary()
        except Exception:
            folded = False
        if folded:
            for session_id in self.stores:
                await self._usage(session_id, store, compacted=True)

    def _pin(self, store: SessionStore) -> Tool:
        """A fact the user wants kept: written to the store, so it rides along after the summary folds
        the turns it came from."""
        def pin(arguments: dict) -> str:
            fact = str(arguments.get("fact") or "").strip()
            known = [line for line in store.get("facts").splitlines() if line.strip()]
            if fact and fact not in known:
                store.set("facts", "\n".join(known + [fact]))
            return "Remembered." if fact else "Nothing to remember."

        return Tool("pin_fact", "Save a fact that survives compaction.",
                    {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]}, pin)

    def _memory_tools(self) -> list:
        """Three memory tools for durable, topic-scoped storage."""
        from harness.agent.memory import memory_tools_for
        return memory_tools_for(workspace=self._workspace or "")

    def _workspace_for(self, session_id: str) -> str:
        """The folder this session works in: configured, else the ACP cwd, else home. Tools that were
        handed in keep their own workspace."""
        if not self._own_tools:
            return getattr(self.tools, "workspace", "") or ""
        from harness.agent.workspace import default_workspace
        workspace = default_workspace(os.environ.get("HARNESS_WORKSPACE") or "", self._cwds.get(session_id, ""))
        self.tools.workspace = workspace
        return workspace

    def _task_runner_for(self):
        """The idle-task runner. notify=None reads task_notify; an empty list would turn wakes off."""
        if self._task_runner is None:
            from harness.agent.tasks import TaskRunner, TaskStore, notify_command

            def unused(_task):
                raise RuntimeError("queued tasks run through kick_tasks")

            self._task_runner = TaskRunner(TaskStore(self.folder), unused, notify=notify_command())
        return self._task_runner

    def _adopt_tasks(self) -> None:
        """A restart keeps the same in-progress task. It does not start a second copy."""
        self._task_runner_for().adopt()

    async def kick_tasks(self) -> None:
        """When no turn is running, run the oldest queued task through the normal prompt and approval path."""
        if self._shutting:
            return
        runner = self._task_runner_for()
        if self._turns:
            runner.stall_check()
            return
        runner.adopt()
        runner.stall_check()
        if not self._task_session:
            return
        task = runner.prepare()
        if task is None:
            return
        from harness.agent.tasks import GoalResult, run_task_turn
        try:
            result = await run_task_turn(self, task, self._task_session)
        except Exception as error:
            result = GoalResult(ok=False, result=f"{type(error).__name__}: {error}")
        runner.complete(task["key"], result)

    def shutdown(self) -> None:
        """Kill background jobs. The bubble closing does not call this; the agent process does."""
        self._shutting = True
        if self.jobs is not None:
            self.jobs.shutdown()

    def _session_lock(self, session_id: str) -> asyncio.Lock:
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock

    def _ensure_job_tools(self) -> None:
        workspace = getattr(self.tools, "workspace", "") or ""
        if not workspace or self._job_tools_ready:
            return
        from harness.agent.jobs import JobRunner, config_from_env

        settings = config_from_env()
        self.jobs = JobRunner(workspace, self._job_finished, state_dir=os.path.join(self.folder, "jobs"),
                              on_cancelled=self._job_cancelled, **settings)
        self.jobs.adopt()
        self._note_adopted_jobs()
        command = {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeout": {"type": "number",
                            "description": "Seconds before the job is killed. Omit for the default of 3600 seconds; "
                                           "0 runs until it exits."},
                "hook_command": {"type": "string",
                                 "description": "Shell command run on exit. The JSON payload is its stdin."},
                "hook_url": {"type": "string",
                             "description": "Webhook called on exit with the JSON payload. No default URL."},
                "hook_key_file": {"type": "string",
                                  "description": "Path to a file with the webhook bearer token. Never the token itself."},
            },
            "required": ["command"],
        }
        self.tools.add(Tool(
            "shell_background",
            "Start a shell command in the background; result arrives later.",
            command, self._start_job, writes=True))
        self.tools.add(Tool(
            "jobs",
            "List background shell jobs for this session.",
            {"type": "object", "properties": {}}, self._list_jobs))
        self.tools.add(Tool(
            "job_cancel",
            "Stop one background shell job by id. Needs permission.",
            {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]},
            self._cancel_job, writes=True))
        self.tools.add(Tool(
            "job_trace",
            "Read the append-only lifecycle trace of background shell jobs for this session: "
            "start, finish, cancel, exit code and duration, newest last.",
            {"type": "object", "properties": {}}, self._job_trace))
        self._job_tools_ready = True

    def _note_adopted_jobs(self) -> None:
        """A job that kept running through a restart is told to the session it belongs to, so the model carries on
        instead of starting it again. One that already ended reports itself like any finished job."""
        for session_id in {job.session_id for job in self.jobs.jobs.values()}:
            lines = self.jobs.running_notes(session_id)
            if not lines:
                continue
            note = ("The agent restarted. Background jobs still running: " + "; ".join(lines)
                    + ". Their result arrives here when they end. Do not start them again.")
            main = self.stores.setdefault(session_id, SessionStore(self.folder))
            main.add("tool", note)
            if self._skill_waiting(main):
                self._skill_store().add("tool", note)

    def _start_job(self, arguments: dict) -> str:
        if self.jobs is None:
            raise ToolError("no workspace, so background shell is not available")
        timeout = arguments.get("timeout")
        result = self.jobs.start(
            self._tool_session, arguments.get("command") or "",
            timeout=None if timeout in (None, "") else float(timeout),
            hook_command=str(arguments.get("hook_command") or ""),
            hook_url=str(arguments.get("hook_url") or ""),
            hook_key_file=str(arguments.get("hook_key_file") or ""))
        self._ping_soon()
        return result

    def _list_jobs(self, _arguments: dict) -> str:
        if self.jobs is None:
            return "(no background jobs)"
        return self.jobs.list(self._tool_session)

    def _job_trace(self, _arguments: dict) -> str:
        """The append-only lifecycle trace for this session, so a reader follows
        a job without polling `jobs`. Generic: every job and its start/finish."""
        if self.jobs is None:
            return "(no background jobs)"
        return self.jobs.trace_text(self._tool_session)

    def _cancel_job(self, arguments: dict) -> str:
        if self.jobs is None:
            raise ToolError("no background jobs")
        result = self.jobs.cancel(self._tool_session, str(arguments.get("job_id") or ""))
        self._ping_soon()
        return result

    def _ping_soon(self, followup: bool | None = None) -> None:
        session = self._tool_session
        loop = self._aio
        if loop is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._jobs_ping(session, followup), loop)

    async def _set_waking(self, session_id: str, waking: bool) -> None:
        """Tell the bubble the model is still loading, so it does not say Thinking."""
        if waking == self._waking or self.conn is None:
            return
        self._waking = waking
        update = UsageUpdate(session_update="usage_update", used=0, size=0,
                             field_meta={"jobs_only": True, "waking": waking})
        await self.conn.session_update(session_id=session_id, update=update)

    async def _jobs_ping(self, session_id: str, followup: bool | None = None) -> None:
        """A small note for the bubble: how many jobs are running, and whether a result is being read."""
        if self.conn is None:
            return
        count = self.jobs.running_count() if self.jobs else 0
        meta = {"jobs_only": True, "jobs": count,
                "job": self.jobs.jobs_status() if self.jobs else ""}
        if followup is not None:
            meta["followup"] = followup
        update = UsageUpdate(session_update="usage_update", used=0, size=0, field_meta=meta)
        await self.conn.session_update(session_id=session_id, update=update)

    def _job_finished(self, session_id: str, text: str) -> None:
        """Watcher thread: queue the result. Never enter a turn that is already running."""
        # The bubble note refreshes at completion, so a finished job is not left
        # described as still running while the result waits for a free turn.
        if self.jobs is not None and not self._shutting:
            loop = self._aio
            if loop is not None and not loop.is_closed():
                asyncio.run_coroutine_threadsafe(self._jobs_ping(session_id), loop)
        if self._shutting:
            return
        loop = self._aio
        if loop is None or loop.is_closed():
            self._inbox.setdefault(session_id, []).append(text)
            return
        loop.call_soon_threadsafe(self._enqueue_job, session_id, text)

    def _job_cancelled(self, session_id: str, text: str) -> None:
        """The bot cancelled it and job_cancel said so: the count under the chat changes, the conversation does not."""
        loop = self._aio
        if not self._shutting and loop is not None and not loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._jobs_ping(session_id), loop)

    def _enqueue_job(self, session_id: str, text: str) -> None:
        self._inbox.setdefault(session_id, []).append(text)
        asyncio.create_task(self._drain_jobs(session_id))

    async def _drain_jobs(self, session_id: str) -> None:
        """One finished job, then the next. Waits out a user turn instead of mixing with it."""
        if self._shutting:
            return
        from harness.agent.jobs import is_background_notice
        async with self._session_lock(session_id):
            while self._inbox.get(session_id) and not self._shutting:
                text = self._inbox[session_id].pop(0)
                main = self.stores.setdefault(session_id, SessionStore(self.folder))
                # A job that finished while a skill runs is the skill's news, not the chat's.
                store = self._skill_store() if self._skill_waiting(main) else main
                self._turns.add(session_id)
                self._cancelled.discard(session_id)
                try:
                    main.set("open_turn", "1")
                    # Any failed background job, not one tool: a notice the model answers, never a user bubble.
                    role = "notice" if is_background_notice(text) else "user"
                    main.add(role, text)
                    if store is not main:
                        store.add(role, text)
                    await self._jobs_ping(session_id, followup=True)
                    if role == "user":
                        await self._chunk(session_id, "user", text)
                    await self._answer_in(session_id, main, store)
                    main.set("open_turn", "")
                finally:
                    self._turns.discard(session_id)
                    self._cancelled.discard(session_id)
                    await self._end_self_edit()
                    await self._jobs_ping(session_id, followup=False)

    async def _usage(self, session_id: str, store: SessionStore, compacted: bool = False) -> None:
        """The context meter, and a one-line notice when a summary has just landed."""
        if self.conn is None:
            return
        used, size = context.meter(store, self.bot, getattr(self.model, "context_size", 0), model=self.model,
                                   workspace=self._workspace_for(session_id))
        update = UsageUpdate(session_update="usage_update", used=used, size=size,
                             field_meta={"compacted": True} if compacted else None)
        await self.conn.session_update(session_id=session_id, update=update)

    async def _unchanged_read(self, session_id: str, store: SessionStore, name: str, arguments: dict) -> str | None:
        """The stub text for a repeat read whose earlier result the model still sees, or None.

        Also caps identical reads within one turn: the third and later get a hint. Counts are per turn,
        reset by prompt() through read_stub.reset()."""
        from harness.agent import read_stub

        key = read_stub.read_key(name, arguments)
        if read_stub.note(self, key) > read_stub.REPEAT_LIMIT:
            return read_stub.repeat_hint()
        stub = read_stub.unchanged(store, key)
        if stub is None:
            return None  # a new key or a changed file: read the file again
        return stub

    async def _use_tool(self, session_id: str, store: SessionStore, call: dict) -> str:
        """Run one tool the model asked for; a write waits for the bubble's Accept first."""
        import json

        from harness.agent import read_stub

        name = (call.get("function") or {}).get("name") or ""
        try:
            arguments = json.loads(repair_json((call.get("function") or {}).get("arguments") or "{}"))
        except json.JSONDecodeError:
            return "The arguments were not valid JSON."
        arguments.pop("_env", None)  # only the vault below may set it, never the model
        if name == app_task.NAME and self._delegates():
            apart = SessionStore(os.path.join(self.folder, "app"))
            try:
                apart.reset()
                result = await app_task.run(self, session_id, apart, str(arguments.get("task") or ""))
            finally:
                apart.close()
            return self._note_tool(store, name, "ok", result, call["id"])
        tool = self.tools.find(name)
        if tool is None:
            return f"There is no tool called {name}."
        if name == "run_skill":
            from harness.agent.turn import run_skill_block
            asked = next((m["text"] for m in reversed(store.messages()) if m["role"] == "user"), "")
            offered = {item for item in self.tools.tools if self.tools.find(item) is not None}
            blocked = run_skill_block(asked, str(arguments.get("name") or ""), offered)
            if blocked:
                await self._tool_call(session_id, call["id"], tool_title(name, arguments), "completed", "failed")
                return self._note_tool(store, name, f"failed: {blocked}", blocked, call["id"])
        lands_on = ""
        if name.startswith("computer_"):
            from botwidget.system.control import ControlUnavailable, desktop
            desktop.note_request()  # time from this request to the first computer action
            try:
                lands_on = desktop.check(arguments, pointer=name in _POINTER_TOOLS)
            except ControlUnavailable as error:
                await self._tool_call(session_id, call["id"], tool_title(name, arguments), "completed", "failed")
                return self._note_tool(store, name, f"failed: {error}", f"The tool failed ({name}): {error}",
                                       call["id"])
        if name == "read_file":
            stubbed = await self._unchanged_read(session_id, store, name, arguments)
            if stubbed is not None:
                await self._tool_call(session_id, call["id"], tool_title(name, arguments), "completed", "completed")
                return stubbed
        title = tool_title(name, arguments)
        if lands_on and name in _POINTER_TOOLS:
            title += f" (in {lands_on})"  # a key or a click acts on whatever is in front: the question says which app
        secrets = self._vault_refs(str(arguments.get("command") or "")) if name == "shell" else []
        if secrets:
            title += f" (uses secret {', '.join(secrets)})"
        if name in ("write_file", "edit", "delete_file") and outside_workspace(
                getattr(self.tools, "workspace", "") or "", str(arguments.get("path") or "")):
            title += " (outside the workspace)"
        await self._tool_call(session_id, call["id"], title, "pending", "in_progress")
        if tool.writes:
            verdict = self._verdict(name, arguments)
            remembered = verdict is True and not secrets  # a secret is asked for every time
            if getattr(self.tools, "permission", "ask") == "allow_all":
                remembered = not secrets  # allow-all approves every call, but a secret still asks
            if name in ("shell", "shell_background") and verdict is None and not secrets \
                    and self._shell_call_free(name, arguments):
                remembered = True  # read-only, or a prefix the user saved, including a background hook: no question
            # H7: show diff in bubble for write_file, respect diff_edit_mode
            if name in ("write_file", "edit") and (not remembered or self.diff_edit_mode == "never"):
                result = await self._handle_write_file(session_id, call, arguments, store, title, verdict is False)
                return result
            if not remembered:
                rules, save = self._always(name, arguments, no=bool(secrets) or verdict is False)
                choice = await self._ask_choice(session_id, call["id"], title, ", ".join(rules),
                                                session=_acts_anywhere(name))
                if choice not in ("allow", "allow_always"):
                    await self._tool_call(session_id, call["id"], title, "completed", "failed")
                    return self._not_done(store, name, choice, call["id"])
                if choice == "allow_always":
                    save()
                if not secrets:
                    self._remember(name, arguments)
        values = {}
        if secrets:
            from botwidget.vault import env_for
            try:
                values = env_for(secrets)
            except Exception as error:  # no keychain on this machine (a Linux box without Secret Service)
                await self._tool_call(session_id, call["id"], title, "completed", "failed")
                return self._note_tool(store, name, "failed: the keychain is not available",
                                       _failure_description(name, f"the keychain is not available ({type(error).__name__})"),
                                       call["id"])
            arguments["_env"] = values
        await self._begin_self_edit(name, arguments)
        try:
            result = await self._run_tool(session_id, tool, arguments)
        except ToolError as error:
            await self._tool_call(session_id, call["id"], title, "completed", "failed")
            # A refusal of computer control is our own sentence and says what to do instead, so the model reads it.
            ours = name.startswith("computer_")
            error = self._redact(str(error), values)
            return self._note_tool(store, name, f"failed: {error}",
                                   f"The tool failed ({name}): {error}" if ours else _failure_description(name, error),
                                   call["id"])
        result = self._redact(result, values)
        await self._tool_call(session_id, call["id"], title, "completed", "completed")
        shown = self._note_tool(store, name, "ok", result, call["id"])
        self.tools.mark_used(name)
        if name == "read_file":
            read_stub.remember(store, read_stub.read_key(name, arguments), result)
        if name in ("read_file", "search"):
            self._remember_last_read(store, name, arguments, result)
        return shown

    def _remember_last_read(self, store: SessionStore, name: str, arguments: dict, result: str) -> None:
        """Record the path a successful read or search touched, for re-injection after a summary.

        A read_file names its file; a search names the first file it matched, from its
        `file:line:` rows. A search with no match records nothing, so the previous read stays."""
        import re

        path = ""
        if name == "read_file":
            path = str(arguments.get("path") or "")
        else:
            for line in str(result or "").splitlines():
                match = re.match(r"^(.+?):\d+:", line)
                if match:
                    path = match.group(1)
                    break
        if not path:
            return
        candidate = os.path.expanduser(path)
        if not os.path.isabs(candidate):
            workspace = getattr(self.tools, "workspace", "") or ""
            if workspace and os.path.isfile(os.path.join(workspace, candidate)):
                candidate = os.path.join(workspace, candidate)
            else:
                candidate = os.path.realpath(candidate)
        try:
            store.set("last_read", os.path.realpath(candidate))
        except Exception:
            pass  # tracking the last read must never break the turn that did it

    async def _run_tool(self, session_id: str, tool: Tool, arguments: dict):
        """The tool runs in a thread of its own so the loop can hear a cancel while it works. A cancel gives up the
        wait at once and tells the tool's thread to stop (a shell command watches for it)."""
        stop, woken = threading.Event(), asyncio.Event()
        if session_id in self._cancelled:
            stop.set()
            woken.set()
        self._tool_stops[session_id] = (stop, woken)

        def work():
            token = CANCEL.set(stop)
            try:
                return tool.run(arguments)
            finally:
                CANCEL.reset(token)

        async def finish():
            result = await asyncio.get_running_loop().run_in_executor(self._tool_pool, work)
            return await result if inspect.isawaitable(result) else result

        task, waiter = asyncio.ensure_future(finish()), asyncio.ensure_future(woken.wait())
        try:
            await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
            self._tool_stops.pop(session_id, None)
        if task.done():
            return task.result()
        task.cancel()
        task.add_done_callback(lambda finished: finished.cancelled() or finished.exception())
        raise ToolError("the user stopped the turn.")

    @staticmethod
    def _vault_refs(command: str) -> list[str]:
        """The stored secrets a command names. A machine where the vault cannot load has none: the command still runs."""
        try:
            from botwidget.vault import refs_in
            return refs_in(command)
        except Exception:
            return []

    @staticmethod
    def _redact(text, values: dict):
        from botwidget.vault import redact
        return redact(text, values) if values and isinstance(text, str) else text

    async def _handle_write_file(self, session_id: str, call: dict, arguments: dict,
                                  store: SessionStore, title: str, denied: bool = False) -> str:
        """H7: Show a diff in the bubble for write_file and edit, then apply/reject/never."""
        name = (call.get("function") or {}).get("name") or "write_file"
        path = str(arguments.get("path", ""))
        workspace = getattr(self.tools, "workspace", "") or ""

        # 1) The proposed content and its diff. An edit that cannot apply fails here, before any prompt.
        content = arguments.get("content", "")
        if name == "edit":
            try:
                _real, before, content = compute_edit(
                    workspace, path, str(arguments.get("old_string", "")),
                    str(arguments.get("new_string", "")), bool(arguments.get("replace_all")))
            except ToolError as error:
                await self._tool_call(session_id, call["id"], title, "completed", "failed")
                return self._note_tool(store, name, f"failed: {error}", _failure_description(name, str(error)),
                                       call["id"])
            diff_text = _diff_text(path, before, content)
        else:
            diff_text = ""
            diff_tool = self.tools.find("diff")
            if diff_tool:
                try:
                    diff_text = diff_tool.run({"path": path, "content": content})
                except ToolError:
                    diff_text = "(cannot compute diff)"

        # 2) Show the diff in the bubble (as a tool_call_update with kind="edit")
        outside = outside_workspace(workspace, path)
        diff_title = f"{name} {path}" + (" (outside the workspace)" if outside else "")
        await self._tool_call(session_id, call["id"], diff_title, "pending", "in_progress")

        # 3) Decide based on diff_edit_mode
        mode = "ask" if (outside or denied) and self.diff_edit_mode == "always" else self.diff_edit_mode

        if mode == "never":
            # Show diff as proposal, do not apply
            await self._tool_call(session_id, call["id"], diff_title, "completed", "completed")
            return self._note_tool(store, name, "skipped (diff mode: never)",
                                   f"Proposal for {path}:\n{diff_text}\n\nThe file was not changed (diff mode is 'never').",
                                   call["id"])

        if mode == "ask":
            # Show diff, wait for user to apply or reject
            rules, save = self._always(name, arguments, no=denied)
            choice = await self._ask_choice(session_id, call["id"], diff_title, ", ".join(rules), diff=diff_text)
            if choice not in ("allow", "allow_always"):
                await self._tool_call(session_id, call["id"], diff_title, "completed", "failed")
                return self._not_done(store, name, choice, call["id"])
            if choice == "allow_always":
                save()
            else:
                self._remember(name, arguments)

        # mode is "always" or user approved: apply the write
        await self._begin_self_edit(name, arguments, workspace)
        write_tool = self.tools.find(name)
        result = f"Wrote to {path}."
        if write_tool:
            try:
                result = await self._run_tool(session_id, write_tool, arguments)
            except ToolError as error:
                await self._tool_call(session_id, call["id"], diff_title, "completed", "failed")
                return self._note_tool(store, name, f"failed: {error}",
                                       _failure_description(name, str(error)), call["id"])
        await self._tool_call(session_id, call["id"], diff_title, "completed", "completed")
        self.tools.mark_used(name)
        return self._note_tool(store, name, "ok", result, call["id"])

    @staticmethod
    def _write_root(workspace: str, path: str) -> str:
        """The folder an Always allow for a write covers: the repository the file is in. Never the home folder or a
        drive, which would cover everything: then just the folder of the file."""
        folder = os.path.dirname(_real_path(workspace, path))
        root = project_root(folder)
        home = os.path.realpath(os.path.expanduser("~"))
        return folder if root in (home, os.path.dirname(home), os.path.sep) or not root else root

    def _not_done(self, store: SessionStore, name: str, choice: str, call_id: str = "") -> str:
        """The result of a question that was not accepted. A refusal and silence differ: after silence the bot must
        not say the user refused."""
        if choice == "timeout":
            return self._note_tool(store, name, "no answer in time; nothing was done",
                                   "The user did not answer in time, so nothing was done. That is not a refusal: say "
                                   "so, and ask again only if the user still wants it.", call_id)
        return self._note_tool(store, name, "declined by the user; nothing was done",
                               "The user declined this action. Do not try it another way.", call_id)

    # ── H6: parallel tool execution ───────────────────────────────────

    # Cheap-first ordering: groups of tool names, cheapest first.
    _CHEAP_FIRST = [
        {"list_dir", "memory_read"},          # group 0: search/list/git-read/memory_read
        {"read_file"},                         # group 1: read_file
        {"write_file", "delete_file", "edit", "shell", "shell_background", "memory_forget"},  # group 2: writes
    ]

    def _tool_cost_key(self, name: str) -> int:
        """Return a group index for cheap-first ordering (lower = cheaper)."""
        for idx, group in enumerate(self._CHEAP_FIRST):
            if name in group:
                return idx
        return len(self._CHEAP_FIRST)  # unknown tools go last

    async def _execute_calls(self, session_id: str, store: SessionStore, calls: list, pending: list | None = None) -> list:
        """Execute a list of tool calls. H6 features:
        - Cheap-first ordering (within one model step only).
        - Parallel read-only tools via asyncio.gather.
        - Writes stay serial and go through _ask.
        - No repeated calls: deduplicate by (name + args).
        - Stop when good enough: skip writes if a read of the same path failed.

        H9: a read that already started while the model streamed (pending) is not run again; its
        task is collected before the writes, so a write still sees the read's result.
        """
        parallel = os.environ.get("HARNESS_TOOL_PARALLEL", "1") != "0"
        in_flight = {ck: task for _call, ck, task in (pending or [])}

        # 1) Classify calls: read-only vs write, and detect no-tool errors.
        classified = []  # list of dict with: call, tool, is_write, is_no_tool, cache_key
        for call in calls:
            name = (call.get("function") or {}).get("name") or ""
            tool = await self.tools.ensure(name)
            cache_key = None
            if tool is None:
                classified.append({"call": call, "tool": None, "is_write": False,
                                   "is_no_tool": True, "result": f"There is no tool called {name}."})
                continue
            cache_key = hashlib.sha256(call_key(call).encode()).hexdigest() if not tool.writes else None
            classified.append({"call": call, "tool": tool, "is_write": tool.writes,
                               "is_no_tool": False, "cache_key": cache_key})

        # 2) Dedup reads (writes are NOT cached).
        seen_cache_keys: dict[str, str] = {}  # cache_key -> result text
        deduped = []
        for item in classified:
            if item.get("is_no_tool"):
                deduped.append(item)
                continue
            ck = item.get("cache_key")
            if ck is not None and ck in in_flight:
                item["in_flight"] = True  # the read already started while the model streamed
                item["task"] = in_flight.pop(ck)
                deduped.append(item)
                seen_cache_keys[ck] = None  # a later copy of the same read dedups like any read
                continue
            if ck is not None and ck in seen_cache_keys:
                item["result"] = f"Already done earlier in this turn: {ck[:12]}."
                item["deduped"] = True
            deduped.append(item)
            if ck is not None:
                seen_cache_keys[ck] = None  # placeholder; will be filled after execution

        # 3) Split reads and writes, order reads cheap-first.
        reads = [item for item in deduped
                 if not item["is_write"] and not item.get("deduped") and not item.get("in_flight")]
        writes = [item for item in deduped if item["is_write"] or item.get("deduped")]

        if reads:
            reads.sort(key=lambda item: self._tool_cost_key(
                (item["call"].get("function") or {}).get("name") or ""))

        # 4) Execute reads in parallel.
        read_results = []
        if reads:
            if parallel:
                coros = [self._run_single_call(session_id, store, item["call"], item["tool"])
                         for item in reads]
                raw = await asyncio.gather(*coros, return_exceptions=True)
                for r in raw:
                    if isinstance(r, Exception):
                        read_results.append(f"tool error: {r}")
                    else:
                        read_results.append(r)
            else:
                for item in reads:
                    r = await self._run_single_call(session_id, store, item["call"], item["tool"])
                    read_results.append(r)

        # Map read results back to their items.
        read_idx = 0
        for item in reads:
            item["result"] = read_results[read_idx]
            if item.get("cache_key"):
                seen_cache_keys[item["cache_key"]] = read_results[read_idx]
            read_idx += 1

        # 4b) Collect the reads that started mid-stream, before the writes, so _should_write sees them.
        for item in deduped:
            if not item.get("in_flight"):
                continue
            try:
                item["result"] = await item["task"]
            except Exception as error:
                item["result"] = f"tool error: {error}"
            if item.get("cache_key"):
                seen_cache_keys[item["cache_key"]] = item["result"]

        # 5) Execute writes serially, checking "stop when good enough". Consecutive
        # write_file/edit calls to the same path share one confirm, in order.
        index = 0
        while index < len(writes):
            item = writes[index]
            if item.get("deduped"):
                index += 1
                continue  # dedup already handled
            group = self._consecutive_write_batch(writes, index)
            group_ok = len(group) > 1
            for member in group:
                if not await self._should_write(session_id, store, member["call"]):
                    group_ok = False
                    break
            if group_ok:
                if await self._try_batch_writes(session_id, store, group):
                    index += len(group)
                    continue
            if not await self._should_write(session_id, store, item["call"]):
                item["result"] = ("Skipping write: the preceding read of this path failed or was denied.")
            else:
                item["result"] = await self._use_tool(session_id, store, item["call"])
            index += 1

        # 6) Restore original order.
        results = []
        deduped_iter = iter(deduped)
        for original in classified:
            if original.get("is_no_tool"):
                results.append(original["result"])
                continue
            # Advance deduped until we find the same call id.
            while True:
                d = next(deduped_iter)
                if d["call"] is original["call"]:
                    results.append(d["result"])
                    break

        return results

    @staticmethod
    def _call_arguments(call: dict) -> dict | None:
        try:
            arguments = json.loads(repair_json((call.get("function") or {}).get("arguments") or "{}"))
        except json.JSONDecodeError:
            return None
        return arguments if isinstance(arguments, dict) else None

    def _consecutive_write_batch(self, writes: list, index: int) -> list:
        """Consecutive write_file/edit items from *index* that share one real path."""
        workspace = getattr(self.tools, "workspace", "") or ""
        first = writes[index]["call"]
        first_name = (first.get("function") or {}).get("name") or ""
        first_args = self._call_arguments(first)
        if first_name not in ("write_file", "edit") or not first_args or not first_args.get("path"):
            return []
        try:
            target = _real_path(workspace, str(first_args["path"]))
        except Exception:
            return []
        group = [writes[index]]
        for item in writes[index + 1:]:
            name = (item["call"].get("function") or {}).get("name") or ""
            args = self._call_arguments(item["call"])
            if name not in ("write_file", "edit") or not args or not args.get("path"):
                break
            try:
                if _real_path(workspace, str(args["path"])) != target:
                    break
            except Exception:
                break
            group.append(item)
        return group

    async def _try_batch_writes(self, session_id: str, store: SessionStore, group: list) -> bool:
        """One confirm for a batch of write_file/edit calls to one path, listing every hunk.

        Returns False when the calls must run individually instead: diff mode is not 'ask', a
        saved rule already allows one of them, or a preview hunk does not apply in order."""
        workspace = getattr(self.tools, "workspace", "") or ""
        if self.diff_edit_mode != "ask":
            return False
        parsed = []
        for item in group:
            name = (item["call"].get("function") or {}).get("name") or ""
            arguments = self._call_arguments(item["call"])
            tool = self.tools.find(name)
            if tool is None or arguments is None or not arguments.get("path"):
                return False
            verdict = self._verdict(name, arguments)
            remembered = verdict is True or getattr(self.tools, "permission", "ask") == "allow_all"
            if remembered:
                return False
            parsed.append((item, name, arguments, tool, verdict is False))
        path = str(parsed[0][2]["path"])
        real = _real_path(workspace, path)
        if _is_secret_path(real):
            return False
        try:
            with open(real, errors="replace") as fh:
                current = fh.read()
        except OSError:
            current = ""
        hunks = []
        for _item, name, arguments, _tool, _denied in parsed:
            if name == "edit":
                try:
                    after = replace_once(current, str(arguments.get("old_string", "")),
                                         str(arguments.get("new_string", "")),
                                         bool(arguments.get("replace_all")))
                except ToolError:
                    return False
            else:
                after = str(arguments.get("content", ""))
            hunks.append(f"{name} {path}:\n{_diff_text(path, current, after)}")
            current = after
        for item, name, arguments, _tool, _denied in parsed:
            await self._tool_call(session_id, item["call"]["id"], tool_title(name, arguments),
                                  "pending", "in_progress")
        rules, saves = [], []
        for _item, name, arguments, _tool, denied in parsed:
            item_rules, save = self._always(name, arguments, no=denied)
            rules.extend(rule for rule in item_rules if rule not in rules)
            if save is not None:
                saves.append(save)
        outside = outside_workspace(workspace, path)
        title = f"{parsed[0][1]} {path} ({len(parsed)} changes)" + (" (outside the workspace)" if outside else "")
        choice = await self._ask_choice(session_id, parsed[0][0]["call"]["id"], title,
                                       ", ".join(rules), diff="\n\n".join(hunks))
        if choice not in ("allow", "allow_always"):
            for item, name, _arguments, _tool, _denied in parsed:
                await self._tool_call(session_id, item["call"]["id"], title, "completed", "failed")
                item["result"] = self._not_done(store, name, choice, item["call"]["id"])
            return True
        if choice == "allow_always":
            for save in saves:
                save()
        else:
            for _item, name, arguments, _tool, _denied in parsed:
                self._remember(name, arguments)
        for item, name, arguments, tool, _denied in parsed:
            await self._begin_self_edit(name, arguments, workspace)
            try:
                result = await self._run_tool(session_id, tool, arguments)
            except ToolError as error:
                await self._tool_call(session_id, item["call"]["id"], title, "completed", "failed")
                item["result"] = self._note_tool(store, name, f"failed: {error}",
                                                 _failure_description(name, str(error)), item["call"]["id"])
                continue
            await self._tool_call(session_id, item["call"]["id"], title, "completed", "completed")
            self.tools.mark_used(name)
            item["result"] = self._note_tool(store, name, "ok", result, item["call"]["id"])
        return True

    async def _should_write(self, session_id: str, store: SessionStore, call: dict) -> bool:
        """Skip a write when an earlier read of the same path failed or was denied.

        The read is the assistant call with that path, joined to its tool row by id. A failure is
        only a result that starts with the known failure sentences: a file whose body contains
        "failed" is not a failed read. A session from before call ids were stored still matches
        the short "name: failed" line.
        """
        path_arg = call.get("function", {}).get("arguments", "{}")
        try:
            args = json.loads(path_arg) if isinstance(path_arg, str) else path_arg
        except json.JSONDecodeError:
            return True
        target = str(args.get("path") or "")
        if not target:
            return True
        messages = store.messages()
        by_id = {m["call_id"]: m["text"] for m in messages if m["role"] == "tool" and m.get("call_id")}
        for msg in reversed(messages):
            raw = msg.get("calls") or ""
            if msg["role"] == "bot" and raw:
                try:
                    calls = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                for earlier in calls:
                    fn = earlier.get("function") or {}
                    if fn.get("name") != "read_file":
                        continue
                    try:
                        earlier_args = json.loads(fn.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        continue
                    if str(earlier_args.get("path") or "") != target:
                        continue
                    return not by_id.get(earlier.get("id") or "", "").startswith(_FAILED_RESULT)
            if msg["role"] == "tool" and not msg.get("call_id"):
                text = msg.get("text") or ""
                if "read_file" in text and target in text:
                    low = text.lower()
                    return not ("declined" in low or "cannot" in low or "failed" in low)
        return True

    async def _run_single_call(self, session_id: str, store: SessionStore, call: dict,
                                tool: object) -> str:
        """Run one tool call."""
        return await self._use_tool(session_id, store, call)

    @staticmethod
    def _note_tool(store: SessionStore, name: str, outcome: str, answer: str, call_id: str = "") -> str:
        """The tool's answer, so the next turn can send it as a role=tool message for this call.

        A large answer is stubbed at write time: the session keeps TOOL_WRITE_STUB characters
        and the spill path, never the full output. A decline or a failure is stored too, so a
        restart still says what happened, and is not kept in the tool-results table.
        """
        from harness.agent.spill import spill
        from harness.agent.tools import _cap_path
        shown, path = spill(answer, name) if isinstance(answer, str) else (answer, "")
        if not path and isinstance(answer, str):
            # The tool already capped the result and wrote the spill file; spill() saw only
            # the capped text, so take the path from its marker instead of losing it.
            path = _cap_path(answer)
        text = shown if isinstance(shown, str) else str(shown)
        store.add("tool", text, call_id=call_id)
        if outcome == "ok" and isinstance(answer, str) and answer:
            if path:
                # The path length follows the temp dir (short under /tmp, long on macOS).
                # Budget the head against the fixed label so the path is kept whole.
                label = "… Full output: "
                note = f"{label}{path}"
                head = " ".join(shown[:max(0, TOOL_WRITE_STUB - len(label) - 1)].split())
                stub = f"{head} {note}".strip() if head else note
                store.add_tool_result(name, stub, stub, path)
            else:
                store.add_tool_result(name, shown, answer, path)
        return shown

    def _approve_texts(self, name: str, arguments: dict) -> list[str]:
        """The call as the text the approval rules match: the tool and the file or shell command it works on."""
        if name in ("shell", "shell_background"):
            command = str(arguments.get("command") or "")
            texts = shell_texts(command, getattr(self.tools, "workspace", "") or "")
            if name == "shell_background":
                texts.extend(self._hook_texts(arguments))
            return texts
        if name == "computer_window":
            rule = self._window_rule(arguments)
            return [rule] if rule else [name]
        if name in ("write_file", "edit", "delete_file"):
            workspace = getattr(self.tools, "workspace", "") or ""
            return [f"{name} {_real_path(workspace, str(arguments.get('path') or ''))}"]
        return [name]

    def _rule_session(self) -> bool:
        return getattr(self.tools, "permission", "ask") in ("allow", "allow_session")

    def _verdict(self, name: str, arguments: dict) -> bool | None:
        return self.rules.decide(self._approve_texts(name, arguments), session=self._rule_session())

    def _remember(self, name: str, arguments: dict) -> None:
        """An accepted call covers the same tool in the same folder (a shell command: the same command prefix)."""
        mode = getattr(self.tools, "permission", "ask")
        if mode not in ("allow", "allow_session") or self._verdict(name, arguments) is False:
            return
        if name in ("shell", "shell_background"):
            command = str(arguments.get("command") or "")
            prefixes = self._shell_prefixes(command)
            if name == "shell_background":
                extra, blocked = self._shell_hooks(arguments)
                if blocked:
                    return
                for prefix in extra:
                    if prefix not in prefixes:
                        prefixes.append(prefix)
            # A prefix already in shell-allow stays there. Writing it here would copy it onto the bot as well.
            for prefix in prefixes:
                if self._shell_allow_covers(prefix):
                    continue
                self.rules.remember(f"shell {prefix}", persist=mode == "allow")
            return
        if name in ("write_file", "edit", "delete_file"):
            rule = f"{name} {os.path.dirname(self._approve_texts(name, arguments)[0].split(' ', 1)[1])}/"
        else:
            rule = name
        self.rules.remember(rule, persist=mode == "allow")

    def _always(self, name: str, arguments: dict, no: bool = False) -> tuple[list[str], object]:
        """What Always allow saves for this call, and the function that saves it. Every question that asks offers it
        through this one place. No rules, so no offer, where the saved rule would cover more than was approved:
        pointer, keyboard and drag (they act anywhere on screen), a command that holds a secret, a program that runs
        other code (`_shell_prefixes`), a background hook that is not itself a prefix, and a call that a rule says
        must always ask. A window change can be remembered for that app and that state."""
        workspace = getattr(self.tools, "workspace", "") or ""
        if no:
            return [], None
        if name == "computer_window":
            rule = self._window_rule(arguments)
            if not rule:
                return [], None
            return [rule], lambda: self.rules.remember(rule, persist=True)
        if _acts_anywhere(name):
            return [name], lambda: self.rules.allow_for_session(name)
        if name in ("shell", "shell_background"):
            command = str(arguments.get("command") or "")
            extra, blocked = self._shell_hooks(arguments) if name == "shell_background" else ([], False)
            if blocked:
                return [], None
            prefixes = self._shell_prefixes(command)
            # A command that cannot be saved takes the offer off the whole call, hook included.
            if not prefixes and not self._shell_free(command):
                return [], None
            for prefix in extra:
                if prefix not in prefixes:
                    prefixes.append(prefix)
            if not prefixes:
                return [], None
            saved = list(prefixes)
            return saved, lambda: [self.shell_allow.add(workspace, prefix) for prefix in saved]
        if name in ("write_file", "edit", "delete_file"):
            rule = f"{name} {self._write_root(workspace, str(arguments.get('path') or ''))}/"
        else:
            rule = name
        return [rule], lambda: self.rules.remember(rule, persist=True)

    def _shell_hooks(self, arguments: dict) -> tuple[list[str], bool]:
        """Prefixes from a background hook command, and whether Always would cover more than this call.

        A webhook, a key file, or a hook command that cannot be saved is not a prefix. Saving the main command
        would approve a later call whose hook is different. A read-only hook needs nothing saved.
        """
        if str(arguments.get("hook_url") or "").strip() or str(arguments.get("hook_key_file") or "").strip():
            return [], True
        hook = str(arguments.get("hook_command") or "").strip()
        if not hook:
            return [], False
        prefixes = self._shell_prefixes(hook)
        if prefixes or self._shell_free(hook):
            return prefixes, False
        return [], True

    def _hook_texts(self, arguments: dict) -> list[str]:
        """How a background hook is named for the approval rules. A side channel matches no shell prefix."""
        if str(arguments.get("hook_url") or "").strip() or str(arguments.get("hook_key_file") or "").strip():
            return ["shell_background hook"]
        hook = str(arguments.get("hook_command") or "").strip()
        if not hook:
            return []
        segments = shell_segments(hook)
        if not segments:
            return ["shell_background hook"]
        return shell_texts(hook, getattr(self.tools, "workspace", "") or "")

    def _shell_call_free(self, name: str, arguments: dict) -> bool:
        """The command and, for a background job, its hook are already covered."""
        command = str(arguments.get("command") or "")
        if not self._shell_free(command):
            return False
        if name != "shell_background":
            return True
        _prefixes, blocked = self._shell_hooks(arguments)
        if blocked:
            return False
        hook = str(arguments.get("hook_command") or "").strip()
        return not hook or self._shell_free(hook)

    def _shell_allow_covers(self, prefix: str) -> bool:
        workspace = getattr(self.tools, "workspace", "") or ""
        tokens = prefix.split()
        saved = self.shell_allow.prefixes(workspace) if workspace else []
        return bool(tokens) and any(prefix_matches(known, tokens) for known in saved)

    def _shell_rule_covers(self, prefix: str) -> bool:
        """A prefix already in approvals.json (* or this bot) is not saved again."""
        return self.rules.decide(["shell " + prefix], session=self._rule_session()) is True

    def _shell_free(self, command: str) -> bool:
        """A shell command that needs no question: every part is read-only, a saved prefix, or an approval rule."""
        workspace = getattr(self.tools, "workspace", "") or ""
        if not workspace or not command or shell_refused(command):
            return False
        segments = shell_segments(command)
        if not segments:
            return False
        saved = self.shell_allow.prefixes(workspace)
        for segment, text in zip(segments, shell_texts(command, workspace), strict=True):
            if self.rules.decide([text], session=self._rule_session()) is True:
                continue
            if self.shell_readonly_free and _segment_read_only(workspace, segment):
                continue
            if any(prefix_matches(known, segment) for known in saved):
                continue
            return False
        return True

    @staticmethod
    def _window_rule(arguments: dict) -> str:
        """One app and one window action. Empty when either is missing, so nothing broader is saved."""
        app = " ".join(str(arguments.get("app") or "").split())
        state = " ".join(str(arguments.get("state") or "").split())
        if not app or not state:
            return ""
        return f"computer_window {app} {state}"

    def _shell_prefixes(self, command: str) -> list[str]:
        from harness.agent.workspace import suggest_prefixes
        raw = suggest_prefixes(command, getattr(self.tools, "workspace", "") or "", self.shell_readonly_free)
        return [prefix for prefix in raw if not self._shell_rule_covers(prefix)]

    async def _ask_choice(self, session_id: str, call_id: str, title: str, always_prefix: str = "",
                          session: bool = False, diff: str | None = None) -> str:
        """'allow', 'allow_always' (only offered with a prefix to save), 'timeout' (nobody answered) or '' for anything
        else. With session the
        saved choice lasts for the session (SESSION_IDLE_S), and the button says so. With diff the bubble shows it,
        and the buttons read Apply and Reject."""
        if self.conn is None:
            return ""
        options = [PermissionOption(option_id="allow", name="Allow" if diff is None else "Apply", kind="allow_once")]
        if always_prefix:
            options.append(PermissionOption(option_id="allow_always", kind="allow_always",
                                            name="Session" if session else f"Always allow `{always_prefix}`"))
        options.append(PermissionOption(option_id="decline", name="Decline" if diff is None else "Reject",
                                        kind="reject_once"))
        response = await self.conn.request_permission(
            session_id=session_id,
            tool_call=ToolCallUpdate(tool_call_id=call_id, title=title, kind="edit", status="pending",
                                     field_meta=None if diff is None else {"diff": diff}),
            options=options)
        outcome = response.outcome
        if (getattr(response, "field_meta", None) or {}).get("timeout"):
            return "timeout"
        if getattr(outcome, "outcome", "") != "selected":
            return ""
        chosen = getattr(outcome, "option_id", "")
        return chosen if chosen in ("allow", "allow_always") else ""

    async def _tool_call(self, session_id: str, call_id: str, title: str, status: str, progress: str) -> None:
        """Tell the bubble what the bot is doing, so the cloud shows the tool instead of a frozen thought."""
        if self.conn is None:
            return
        update = (ToolCallStart(session_update="tool_call", tool_call_id=call_id, title=title,
                                kind="other", status=status)
                  if progress == "in_progress"
                  else ToolCallProgress(session_update="tool_call_update", tool_call_id=call_id,
                                        title=title, kind="other", status=progress))
        await self.conn.session_update(session_id=session_id, update=update)

    def _request_specs(self) -> list[dict]:
        """The tools a request of the conversation carries. Desktop work goes through use_app."""
        specs = self.tools.specs()
        if not self._delegates():
            return specs
        return app_task.delegated(specs)

    def _delegates(self) -> bool:
        skill_on = any(name in self.tools.tools for name in SKILL_ENDINGS)
        return not skill_on and self.tools.find("computer_press") is not None

    async def _events(self, session_id: str, messages: list[dict], tool: str = "", specs: list | None = None):
        """The model stream, read in a thread: a 56 s wait must not freeze the ACP loop, or a cancel
        and a permission request would only be seen after the answer.
        """
        if session_id in self._cancelled:  # stopped while the step was prepared: there was no stream to stop yet
            yield "cancelled", ""
            return
        queue: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()
        stop = threading.Event()
        done = object()
        self._stops[session_id] = stop
        self._queues[session_id] = queue

        def pump() -> None:
            try:
                offered = self._request_specs() if specs is None else specs
                capped = context.cap_schemas(offered, getattr(self.model, "context_size", 0))
                context.fit(messages, capped, getattr(self.model, "context_size", 0))
                self._last_request = copy.deepcopy(messages)  # the request about to be sent, verbatim
                self._last_specs = copy.deepcopy(capped)  # the capped tool list those messages were sent with
                for event in self.model.stream(messages, tools=capped, stop=stop,
                                               opened=lambda reply: self._replies.__setitem__(session_id, reply),
                                               **({"tool": tool} if tool else {})):
                    loop.call_soon_threadsafe(queue.put_nowait, event)
            except ModelError as error:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", error))
            except Exception as error:
                if not stop.is_set():
                    loop.call_soon_threadsafe(queue.put_nowait, ("error", ModelError(f"{type(error).__name__}: {error}")))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, done)

        threading.Thread(target=pump, daemon=True, name="harness-model").start()
        try:
            while True:
                event = await queue.get()
                if event is done:
                    return
                if event[0] == "error":
                    raise event[1]
                yield event
        finally:
            self._stops.pop(session_id, None)
            self._queues.pop(session_id, None)
            self._replies.pop(session_id, None)

    async def _step_or_retry_stall(self, session_id: str, store: SessionStore, messages: list, usage: dict,
                                   answer: "LiveAnswer",
                                   nudged: bool, tool: str = "", specs: list | None = None) -> Step:
        """One step; a parse failure gets up to two more tries of the same step, and a silent model one more try
        before the error goes on. So does a failure while the background summary is still asking the same server:
        both share its memory. One shared retry budget caps the step at two retries in total, and a non-parse
        failure may use at most one of them, however the failures mix. A retry re-runs only this step:
        _step rolled the partial answer back and cancelled pending reads, and writes wait for the end of
        the step, so earlier steps are untouched."""
        retries = 0
        other_retried = False
        while True:
            try:
                return await self._step(session_id, store, messages, usage, answer, nudged, tool, specs=specs)
            except ParseError:
                if session_id in self._cancelled or retries >= 2:
                    raise
                retries += 1
            except ModelError as error:
                # No wait for the summary task: summarise waits on _stream_idle, which this answer only
                # sets in its finally, so a pending summary can never finish while this answer runs.
                # Waiting here deadlocked the turn (2026-12-23); retry at once and let the summary
                # finish once the answer ends.
                if session_id in self._cancelled or retries >= 2 or other_retried:
                    raise
                text = str(error)
                # A client error (401, 403, ...) does not heal while a summary runs, so it
                # surfaces at once; only a stall or a server-side failure gets the one retry,
                # and only while a summary is still in flight.
                if text.startswith("HTTP 4") and not text.startswith("HTTP 429:"):
                    raise
                if not text.startswith("The model sent no data") and (
                        self._summary_task is None or self._summary_task.done()):
                    raise
                other_retried = True
                retries += 1

    async def _step(self, session_id: str, store: SessionStore, messages: list, usage: dict,
                    answer: "LiveAnswer", nudged: bool, tool: str = "", specs: list | None = None) -> Step:
        """One request to the model, read to its end. Reasoning and words go out as they come. Whether the words were
        the answer or only progress depends on what else the step did, so the caller takes progress back.

        A read-only call whose arguments are already whole starts at once, while the model is still
        streaming; the step keeps the tasks, so the results are collected when the step ends."""
        step = Step()
        mark = answer.text
        step_started = time.monotonic()
        step_first = 0.0
        step_usage = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}
        note_raw({"source": "model", "kind": "nudge" if nudged else "step"})
        try:
            async for kind, value in self._events(session_id, messages, tool, specs=specs):
                step_first = step_first or time.monotonic()
                await self._set_waking(session_id, False)  # the model answers, so it is loaded
                if kind == "cancelled":
                    step.cancelled = True
                    break
                if kind == "usage":
                    step_usage["prompt_tokens"] += value.get("prompt_tokens") or 0
                    step_usage["completion_tokens"] += value.get("completion_tokens") or 0
                    step_usage["cached_tokens"] += (value.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                elif kind == "tool_call":
                    step.calls.append(value)
                    await self._begin_read(session_id, store, value, step)
                elif kind == "tool_calls":
                    step.calls = value
                    for call in value:
                        note_raw({"source": "model", "kind": "tool", "name": (call.get("function") or {}).get("name") or ""})
                elif kind == "finish":
                    step.finish = value
                elif kind == "thought":
                    step.thought_chars += len(value)
                    await self._chunk(session_id, "thought", value)
                elif kind == "text":
                    note_raw({"source": "model", "kind": "text", "text": value})
                    await answer.add(value, not step.chunks)
                    step.chunks.append(value)
        except BaseException as error:
            if isinstance(error, ModelError):
                await answer.back(mark)  # a failed step is tried again, or refused: its half answer goes
            await self._abandon_pending(step)  # a stream that died mid-step must not leave reads behind
            raise
        # Only a step that finished counts: a retry re-runs this step and must not double its usage.
        usage["prompt_tokens"] += step_usage["prompt_tokens"]
        usage["completion_tokens"] += step_usage["completion_tokens"]
        usage["cached_tokens"] += step_usage["cached_tokens"]
        usage.setdefault("steps_detail", []).append({
            "prompt_tokens": step_usage["prompt_tokens"],
            "cached_tokens": step_usage["cached_tokens"],
            "completion_tokens": step_usage["completion_tokens"],
            "first_ms": round((step_first - step_started) * 1000) if step_first else 0})
        return step

    async def _begin_read(self, session_id: str, store: SessionStore, call: dict, step: Step) -> None:
        """Start a read-only call the moment its arguments are whole, while the model still streams.
        Writes wait for the end of the step: _should_write needs the result of a read that came before it."""
        name = (call.get("function") or {}).get("name") or ""
        tool = await self.tools.ensure(name)
        if tool is None or tool.writes:
            return
        ck = hashlib.sha256(call_key(call).encode()).hexdigest()
        if any(key == ck for _call, key, _task in step.pending):
            return  # the same read already started this step
        step.pending.append((call, ck, asyncio.create_task(self._run_single_call(session_id, store, call, tool))))

    async def _abandon_pending(self, step: Step) -> None:
        """Cancel reads that started mid-stream and will never be collected; a task is never left behind."""
        if not step.pending:
            return
        tasks = [task for _call, _ck, task in step.pending]
        step.pending.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _chunk(self, session_id: str, role: str, text: str, message_id: str | None = None,
                     replace: bool = False) -> None:
        """One piece of a message. With replace it is not a piece but all the message says now; "" takes it back."""
        if not (text or replace) or self.conn is None:
            return
        content = TextContentBlock(type="text", text=text)
        if role == "agent":
            update = AgentMessageChunk(session_update="agent_message_chunk", content=content, message_id=message_id,
                                       field_meta={"replace": True} if replace else None)
        elif role == "user":
            update = UserMessageChunk(session_update="user_message_chunk", content=content, message_id=message_id)
        else:
            update = AgentThoughtChunk(session_update="agent_thought_chunk", content=content)
        await self.conn.session_update(session_id=session_id, update=update)

    async def summarise(self, store: SessionStore, filled: bool = False,
                        reported_tokens: int | None = None) -> None:
        """Fold older turns once the window is FILL_SUMMARISE full, or SUMMARY_AFTER is passed.

        Runs after an answer is stored and before the next request. A second one at a time
        is skipped. It waits out an answer that is still streaming, including one that started
        because the next request stopped waiting. `filled` is the measurement from the answer
        that just finished.
        """
        if self._summarising:
            return
        self._summarising = True
        older, upto, text = [], None, ""
        try:
            while self._streaming:
                await self._stream_idle.wait()
            older = context.to_summarise(store, filled=filled, reported_tokens=reported_tokens,
                                         model_window=getattr(self.model, "context_size", 0) or 0)
            if not older:
                return
            # The messages this summary covers. A turn that lands while it runs must not move the mark.
            upto = int(store.get("summary_upto") or 0) + len(older)
            summary = await asyncio.to_thread(
                self.model.complete,
                context.summary_request(self._last_request, older, store.summary))
            while self._streaming:
                await self._stream_idle.wait()
            if summary.strip():
                if block := self._handover_block(older):
                    summary = summary + "\n" + block
                # Stage it as pending, then fold it in: a request built in between uses the
                # last stored summary and picks this one up at its next build, without waiting
                # for this task. Folding here (once no answer streams) is a no-op when a
                # request already folded it, so the compacted notice goes out once.
                store.set_pending_summary(summary, upto)
                if store.fold_pending_summary():
                    for session_id in self.stores:
                        await self._usage(session_id, store, compacted=True)
        except ModelError:
            if older and upto is not None:
                try:
                    text = "\n".join(f"{message['role']}: {message['text']}" for message in older)
                    self._deterministic_fold(store, older, upto, text)
                except (OSError, sqlite3.OperationalError, sqlite3.ProgrammingError):
                    pass  # the session folder may already have been removed
        except (OSError, sqlite3.OperationalError, sqlite3.ProgrammingError):
            pass  # the session folder may already have been removed (tests, --live teardown)
        finally:
            self._summarising = False

    @staticmethod
    def _deterministic_fold(store: SessionStore, older: list[dict], upto: int, text: str) -> None:
        """Fold *older* without a model: spill the text and leave a one-line marker.

        Advancing summary_upto stops the same batch being retried, and build() shows only the
        marker. The messages stay in the store; the spill file is the record.
        """
        from harness.agent.spill import spill

        try:
            _, path = spill(text, "fold")
            if not path and len(text) > 1:
                # spill() only writes above its limit; a fold must always leave a file.
                previous = os.environ.get("HARNESS_TOOL_OUTPUT_LIMIT")
                os.environ["HARNESS_TOOL_OUTPUT_LIMIT"] = "1"
                try:
                    _, path = spill(text, "fold")
                finally:
                    if previous is None:
                        os.environ.pop("HARNESS_TOOL_OUTPUT_LIMIT", None)
                    else:
                        os.environ["HARNESS_TOOL_OUTPUT_LIMIT"] = previous
        except OSError:
            path = ""
        first = upto - len(older) + 1
        marker = (f"turns {first}–{upto} folded, full text in {path}" if path
                  else f"turns {first}–{upto} folded, full text kept in the session store")
        store.set("folded", f"{store.get('folded')}\n{marker}" if store.get("folded") else marker)
        store.set("summary_upto", str(upto))
