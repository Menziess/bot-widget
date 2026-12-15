"""Ask another bot and bring the reply back into the widget chat that asked.

A bot of this widget gets the question in its own chat. A name listed in widget.json
`outside_bots` is a Grok bot: gbot send goes first, and when that does not accept the
message the same question goes out through the wake webhook with a [reply:<id>] tag.
Any other name is refused. `botwidget reply <id> <text>` delivers a webhook answer
the same way `botwidget ask` does. The thread is read only when `gbot doctor`
reports gateway auth: without it, polling never sees the reply.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from botwidget import grokbot, openbot
from botwidget.config import UNLINKED_ID, named_text, widget_config

try:
    import fcntl
except ImportError:  # Windows has no flock; the read-modify-write is still one write.
    fcntl = None

# shortcut: a reply counts only when its text contains the correlation id, upgrade when
# a thread entry grows its own correlation field.
LIMIT = "40"
BACKOFF_START_S = 1.0
BACKOFF_CAP_S = 30.0
DEFAULT_TIMEOUT_S = 600.0


class Reply:
    """What came back, once `done` is set."""

    def __init__(self, correlation: str):
        self.correlation = correlation
        self.text = ""
        self.error = ""
        self.message_id = ""
        self.envelope_id = ""
        self.elapsed_s = 0.0
        self.route = ""  # "gbot" or "webhook", once the question has gone out
        self.done = threading.Event()


def new_correlation() -> str:
    """An id gbot accepts: 1-128 characters of letters, digits and _.:-"""
    return uuid.uuid4().hex


def origin_of(env: dict | None = None, config: dict | None = None) -> str:
    """The widget chat that should receive the reply.

    The face id of this bot (HARNESS_FACE) wins. Otherwise widget.json
    gbot_reply_origin. Empty means nobody is waiting.
    """
    source = os.environ if env is None else env
    face = source.get("HARNESS_FACE")
    if isinstance(face, str) and face.strip():
        return face.strip()
    data = widget_config() if config is None else config
    return named_text(data, "gbot_reply_origin", "")


def reply_timeout_s(config: dict | None = None) -> float:
    """How long to wait. widget.json gbot_reply_timeout_s, or ten minutes."""
    data = widget_config() if config is None else config
    raw = data.get("gbot_reply_timeout_s", DEFAULT_TIMEOUT_S)
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S
    return seconds if seconds > 0 else DEFAULT_TIMEOUT_S


def send_argv(bot: str, text: str, correlation: str) -> list:
    """The gbot send that stamps this question. Flags follow the subcommand."""
    return ["send", bot, "--json", "--reply-mode", "manual", "--correlation-id", correlation, "--", text]


def thread_argv(bot: str, after: str = "") -> list:
    """The gbot thread read. --after is the last entry already seen."""
    args = ["thread", bot, "--limit", LIMIT]
    if after:
        args += ["--after", after]
    args.append("--json")
    return args


def matching_reply(entries, correlation: str) -> str | None:
    """The bot's own text that carries this correlation id, or None.

    Messages to another agent, and anything that does not carry the id, are not it.
    """
    want = (correlation or "").strip()
    if not want:
        return None
    for message in grokbot.parse_entries(entries):
        text = message["text"]
        if want in text:
            return text
    return None


def timeout_line(bot: str, timeout_s: float, correlation: str) -> str:
    """What the chat shows when the other bot stays quiet."""
    return f"No reply from {bot} within {timeout_s:g}s (correlation {correlation})."


def outside_bots(config: dict | None = None) -> list[str]:
    """Grok bot names listed in widget.json `outside_bots`. Absent, or anything else, is nobody."""
    data = widget_config() if config is None else config
    raw = data.get("outside_bots")
    if not isinstance(raw, list):
        return []
    names = []
    seen: set[str] = set()
    for item in raw:
        text = item.strip() if isinstance(item, str) else ""
        if text and text.lower() not in seen:
            seen.add(text.lower())
            names.append(text)
    return names


def _keys(bots: list[dict]) -> set[str]:
    keys: set[str] = set()
    for bot in bots:
        keys.add(bot["id"].lower())
        keys.add(bot["name"].lower())
    return keys


def collect_faces(configured: list, running: list, origin: str) -> tuple[list[dict], dict | None]:
    """Other bots of this widget, and this face when `origin` is one of them.

    A Grok face is not one of them: that bot is reached only through `outside_bots`.
    The placeholder face is not a bot.
    """
    by_id: dict[str, dict] = {}
    order: list[str] = []
    for bot in list(configured) + list(running):
        if not isinstance(bot, dict):
            continue
        ident = str(bot.get("id") or "").strip()
        if not ident or grokbot.is_grok(ident) or ident == UNLINKED_ID:
            continue
        name = str(bot.get("name") or "").strip() or ident
        if ident not in by_id:
            order.append(ident)
            by_id[ident] = {"id": ident, "name": name}
        elif by_id[ident]["name"] == ident and name != ident:
            by_id[ident]["name"] = name
    faces = [by_id[ident] for ident in order]
    self_bot = next((bot for bot in faces if bot["id"] == origin), None)
    return [bot for bot in faces if bot["id"] != origin], self_bot


def _running_faces() -> list[dict]:
    """Faces the widget is serving. Empty unless remote control is on.

    That switch is the door a question goes through. With it off, the temp file of a
    widget that happens to be running is not this bot's list (a test would see it too).
    """
    from botwidget.config import remote_control
    if not remote_control():
        return []
    from botwidget import remote
    data = remote.try_call("")
    if not isinstance(data, dict):
        return []
    rows = data.get("faces")
    if isinstance(rows, list):
        found = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip():
                continue
            ident = row["id"].strip()
            name = row.get("name")
            label = name.strip() if isinstance(name, str) and name.strip() else ident
            found.append({"id": ident, "name": label})
        return found
    found = []
    for ident in data.get("bots") or []:
        if isinstance(ident, str) and ident.strip():
            ident = ident.strip()
            found.append({"id": ident, "name": ident})
    return found


def split_roster() -> tuple[list[dict], list[str], dict | None]:
    """(other bots of this widget, outside names, this face or None)."""
    from botwidget import acplink
    from botwidget.config import remote_control
    configured = [{"id": bot["id"], "name": bot["name"]} for bot in acplink.configured_bots()]
    running = _running_faces() if remote_control() else []
    others, self_bot = collect_faces(configured, running, origin_of())
    taken = _keys(others)
    if self_bot:
        taken |= _keys([self_bot])
    outside = [name for name in outside_bots() if name.lower() not in taken]
    return others, outside, self_bot


def _label(bot: dict, bots: list[dict]) -> str:
    name = bot["name"] or bot["id"]
    same = [other for other in bots if (other["name"] or other["id"]).lower() == name.lower()]
    if len(same) > 1:
        return f"{name} ({bot['id']})"
    return name


def _who(others: list[dict], outside: list[str]) -> str:
    parts = []
    if others:
        parts.append("bots of this widget: " + ", ".join(_label(bot, others) for bot in others))
    if outside:
        parts.append("outside bots: " + ", ".join(outside))
    return "; ".join(parts)


def wording_for(others: list[dict], outside: list[str]) -> tuple[str, str, str]:
    """Long description, the short one the model sees, and the context line.

    All three are empty when there is nobody to ask, so the tool and the line stay hidden together.
    """
    who = _who(others, outside)
    if not who:
        return "", "", ""
    short = (
        f"Ask another bot ({who}). A bot of this widget is asked in its own chat. An outside name is asked "
        "through gbot, then the wake webhook only if gbot does not accept it. Any other name is refused. "
        "The reply arrives in this chat. Needs permission."
    )
    description = short + " This turn does not wait. A bot cannot ask itself."
    line = f"To ask another bot, use ask_bot with its name ({who}). The reply comes back into this chat."
    return description, short, line


def ask_wording() -> tuple[str, str, str]:
    others, outside, _self = split_roster()
    return wording_for(others, outside)


def ask_context_line() -> str:
    """The system line that names ask_bot, or "" when the tool is not offered."""
    return ask_wording()[2]


def _find(name: str, bots: list[dict]) -> dict | None:
    key = name.strip().lower()
    by_id = [bot for bot in bots if bot["id"].lower() == key]
    if by_id:
        return by_id[0]
    by_name = [bot for bot in bots if bot["name"].lower() == key]
    if len(by_name) > 1:
        ids = ", ".join(bot["id"] for bot in by_name)
        raise ValueError(f"{name} names more than one bot ({ids}). Ask with the id.")
    if by_name:
        return by_name[0]
    return None


def _face_call(path: str, body: dict | None = None):
    from botwidget import remote
    return remote.try_call(path, body)


def deliver_to_face(bot: dict, text: str, origin: str, *, deliver=None, call=None, sleep=None,
                    now=None, timeout_s: float | None = None) -> None:
    """Put `text` in that face's chat and deliver what it answers back to `origin`."""
    send = deliver_ask if deliver is None else deliver
    call = _face_call if call is None else call
    sleep = time.sleep if sleep is None else sleep
    now = time.monotonic if now is None else now
    timeout = reply_timeout_s() if timeout_s is None else timeout_s
    label = bot.get("name") or bot["id"]
    ident = bot["id"]

    def tell(line: str) -> None:
        try:
            send(origin, line)
        except Exception:
            return

    snapshot = call(ident)
    if not isinstance(snapshot, dict) or "messages" not in snapshot:
        error = snapshot.get("error") if isinstance(snapshot, dict) else ""
        tell(error or f"Could not reach {label}. The widget is not running, or remote control is off.")
        return
    before = len(snapshot.get("messages") or [])
    sent = call("send", {"bot": ident, "text": text})
    if not isinstance(sent, dict) or sent.get("ok") is not True:
        error = sent.get("error") if isinstance(sent, dict) else ""
        tell(error or f"Could not ask {label}.")
        return
    start = now()
    while True:
        # Wait before the first read: send can return before the turn is marked active.
        remaining = timeout - (now() - start)
        if remaining <= 0:
            tell(f"No reply from {label} within {timeout:g}s.")
            return
        step = min(1.0, remaining)
        stamp = now()
        sleep(step)
        if now() <= stamp:
            start -= step
        chat = call(ident)
        if not isinstance(chat, dict) or "messages" not in chat:
            tell(f"Could not read the reply from {label}.")
            return
        if chat.get("approvals") or not chat.get("active"):
            break
    lines = []
    failed = str(chat.get("failed") or "").strip()
    if failed:
        lines.append(failed)
    for message in (chat.get("messages") or [])[before:]:
        if isinstance(message, dict) and message.get("role") == "bot":
            body = str(message.get("text") or "").strip()
            if body:
                lines.append(body)
    if chat.get("approvals"):
        lines.append(f"{label} is waiting for approval.")
    if not lines:
        note = str(chat.get("note") or "").strip()
        lines.append(note or f"No reply from {label}.")
    tell("\n".join(lines))


def ask_bot(bot: str, text: str, *, block: bool = False, deliver=None, call=None, sleep=None, now=None,
            timeout_s: float | None = None, roster=None, deliver_inside=None, outside_ask=None) -> str:
    """Ask `bot` and return at once. The reply arrives in this chat later.

    Another bot of this widget is asked in its own chat. A name in `outside_bots` goes
    through gbot. A bot cannot ask itself, and an unknown name is not sent anywhere.
    """
    name = str(bot or "").strip()
    question = str(text or "").strip()
    if not name or not question:
        raise ValueError("bot and text are required")
    origin = origin_of()
    if not origin:
        raise ValueError("This chat has no id to receive the reply.")
    others, outside, self_bot = split_roster() if roster is None else roster
    if _find(name, [self_bot] if self_bot else []) is not None:
        raise ValueError("A bot cannot ask itself.")
    inside = _find(name, others)
    if inside is not None:
        if deliver_inside is not None:
            deliver_inside(inside, question, origin)
        else:
            opts = {}
            if deliver is not None:
                opts["deliver"] = deliver
            if call is not None:
                opts["call"] = call
            if sleep is not None:
                opts["sleep"] = sleep
            if now is not None:
                opts["now"] = now
            if timeout_s is not None:
                opts["timeout_s"] = timeout_s

            def go():
                deliver_to_face(inside, question, origin, **opts)

            if block:
                go()
            else:
                threading.Thread(target=go, name="ask-bot", daemon=True).start()
        return f"Asked {inside['name']}. The reply will arrive in this chat."
    canonical = next((item for item in outside if item.lower() == name.lower()), None)
    if canonical is None:
        who = _who(others, outside)
        if who:
            raise ValueError(f"No bot named {name} is available. ask_bot reaches {who}.")
        raise ValueError(f"No bot named {name} is available.")
    send = ask if outside_ask is None else outside_ask
    kwargs = {"origin": origin, "block": block}
    if deliver is not None:
        kwargs["deliver"] = deliver
    send(canonical, question, **kwargs)
    return f"Asked {canonical}. The reply will arrive in this chat."


def tagged_message(text: str, correlation: str, python: str) -> str:
    """The question, the reply tag, and one line that tells the bot the answer command."""
    command = f'{python} -m botwidget reply {correlation} "<answer>"'
    return f"{text}\n[reply:{correlation}]\nAnswer with: {command}"


def pending_path() -> str:
    """Where a waiting reply id is written so another process can answer it."""
    override = os.environ.get("BOTWIDGET_REPLIES", "").strip()
    if override:
        return override
    return os.path.join(tempfile.gettempdir(), "botwidget-replies.json")


def _read_pending(fd: int) -> dict:
    os.lseek(fd, 0, os.SEEK_SET)
    raw = os.read(fd, 1_000_000)
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw.decode())
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_pending(fd: int, data: dict) -> None:
    blob = json.dumps(data).encode()
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    os.write(fd, blob)


def _with_pending(change):
    """Read the reply file, let change mutate it, and write it back. Returns change's result."""
    path = pending_path()
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        data = _read_pending(fd)
        result = change(data)
        _write_pending(fd, data)
        return result
    finally:
        os.close(fd)


def register(correlation: str, origin: str, bot: str, expires: float) -> None:
    """Remember that this id is waiting for an answer in origin, until expires (wall time)."""
    def change(data):
        data[correlation] = {"origin": origin, "bot": bot, "expires": expires}
    _with_pending(change)


def drop(correlation: str) -> bool:
    """Forget this id. False when it was not waiting."""
    found = {"ok": False}

    def change(data):
        found["ok"] = correlation in data
        data.pop(correlation, None)
    _with_pending(change)
    return found["ok"]


def lookup(correlation: str, now: float) -> tuple[dict | None, str]:
    """The waiting row, or ("", error). An expired id is forgotten."""
    box: dict = {}

    def change(data):
        row = data.get(correlation)
        if not isinstance(row, dict):
            box["error"] = f"unknown reply {correlation}"
            return
        expires = row.get("expires")
        if isinstance(expires, (int, float)) and not isinstance(expires, bool) and now >= float(expires):
            data.pop(correlation, None)
            box["error"] = f"reply {correlation} expired"
            return
        box["row"] = dict(row)
    _with_pending(change)
    if "error" in box:
        return None, box["error"]
    return box.get("row"), ""


def deliver_reply(correlation: str, text: str, now: float | None = None, deliver=None) -> str:
    """Match a waiting id and put the answer in that chat. The error sentence, or ""."""
    moment = time.time() if now is None else now
    row, error = lookup(correlation, moment)
    if error:
        return error
    if not row or not isinstance(row.get("origin"), str) or not row["origin"]:
        return f"unknown reply {correlation}"
    send = deliver_ask if deliver is None else deliver
    if not send(row["origin"], text):
        return "the widget did not take the reply (it is not running, or remote control is off)"
    drop(correlation)
    return ""


def claim_prefix(text: str, now: float | None = None):
    """An ask whose text is `<id> <answer>` for a waiting id.

    None when the first word is not a waiting id, so a normal question is left alone.
    The error sentence when the id has expired. Otherwise (origin, answer, id).
    """
    correlation, sep, answer = (text or "").partition(" ")
    if not sep or not correlation:
        return None
    _row, error = lookup(correlation, time.time() if now is None else now)
    if error.startswith("unknown"):
        return None
    if error:
        return error
    if not _row or not isinstance(_row.get("origin"), str):
        return None
    return _row["origin"], answer, correlation


def wake_script() -> str:
    """The wake-bot script, or "" when this machine has none."""
    for path in (
        os.path.expanduser("~/dotfiles/agents/skills/gbot/scripts/wake-bot"),
        os.path.expanduser("~/.agents/skills/gbot/scripts/wake-bot"),
    ):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def _safe_note(text: str) -> str:
    """The first line of a wake failure, without a URL or a header."""
    line = ""
    for part in (text or "").splitlines():
        if part.strip():
            line = part.strip()
            break
    lowered = line.lower()
    if "http://" in lowered or "https://" in lowered or "authorization" in lowered or "bearer " in lowered:
        return "webhook failed"
    return (line[:200] or "webhook failed")


def wake_bot(bot: str, text: str) -> tuple[bool, str]:
    """Hand the question to wake-bot. The name is the bot that was asked, not a fixed one."""
    script = wake_script()
    if not script:
        return False, "wake script is not installed"
    try:
        done = subprocess.run([script, bot, text], capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, _safe_note(str(error))
    if done.returncode == 0:
        return True, ""
    return False, _safe_note(done.stderr or done.stdout)


_gateway: bool | None = None


def gateway_auth() -> bool:
    """True when `gbot doctor` reports gateway auth. Cached for this process."""
    global _gateway
    if _gateway is None:
        _gateway = _doctor_says_gateway()
    return _gateway


def _doctor_says_gateway() -> bool:
    try:
        done = subprocess.run(
            [openbot.GBOT, "doctor"], capture_output=True, text=True, timeout=20,
            stdin=subprocess.DEVNULL, env={**os.environ, "GBOT_NO_WAKE": "1"})
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "gateway auth: present" in f"{done.stdout}\n{done.stderr}"


def _arm_timeout(correlation: str, origin: str, bot: str, timeout_s: float, deliver) -> None:
    """One wait, not a poll: say so in the chat if the reply never comes.

    Tests set BOTWIDGET_REPLY_ARM=0 so a suite does not fire this against a fake clock.
    """
    if os.environ.get("BOTWIDGET_REPLY_ARM") == "0":
        return

    def fire():
        time.sleep(timeout_s)
        if drop(correlation):
            try:
                deliver(origin, timeout_line(bot, timeout_s, correlation))
            except Exception:
                return
    threading.Thread(target=fire, name="gbot-reply-timeout", daemon=True).start()


def _stamp(reply: Reply, data: dict) -> None:
    message_id = data.get("messageId")
    envelope_id = data.get("envelopeId")
    reply.message_id = message_id if isinstance(message_id, str) else ""
    reply.envelope_id = envelope_id if isinstance(envelope_id, str) else ""


def deliver_ask(origin: str, text: str) -> bool:
    """Put text into the running widget the way `botwidget ask ORIGIN TEXT` does.

    False when the widget is not there or the bot is busy. The token file is never logged.
    """
    from botwidget import remote
    try:
        sent = remote._call("send", {"bot": origin, "text": text})
    except (SystemExit, OSError, ValueError):
        return False
    return isinstance(sent, dict) and sent.get("ok") is True


def _run(args, timeout, wake=False):
    return grokbot.run(args, timeout, wake=wake)


def _cursor_of(data, previous: str) -> str:
    if not isinstance(data, dict):
        return previous
    return grokbot._cursor(data, grokbot._entries(data), previous)


def _poll(bot: str, correlation: str, after: str, timeout_s: float, run, sleep, now) -> tuple[str, str]:
    """The reply text, or the timeout sentence. The second value is the error, or ""."""
    cursor = after
    delay = BACKOFF_START_S
    start = now()
    while True:
        result = run(thread_argv(bot, cursor), timeout=grokbot.GrokLink.TIMEOUT_S, wake=False)
        if result.rc == 0 and isinstance(result.data, dict):
            found = matching_reply(grokbot._entries(result.data), correlation)
            cursor = _cursor_of(result.data, cursor)
            if found:
                return found, ""
        elapsed = now() - start
        if elapsed >= timeout_s:
            return timeout_line(bot, timeout_s, correlation), ""
        step = min(delay, timeout_s - elapsed)
        stamp = now()
        sleep(step)
        if now() <= stamp:
            # A sleep that does not move the clock must still use up the wait.
            start -= step
        delay = min(BACKOFF_CAP_S, delay * 2)


def ask(bot: str, text: str, *, origin: str, correlation: str = "", timeout_s: float | None = None,
        block: bool = False, deliver=None, run=None, sleep=None, now=None,
        gateway: bool | None = None, wake=None, wall=None) -> Reply:
    """Send `text` to `bot` and deliver the reply into `origin`.

    With block False the wait is a background thread, so the caller is not stuck.
    `deliver` defaults to the running widget. It is called with (origin, text) and
    returns whether the chat accepted the line. `gateway` None asks `gbot doctor`.
    Without gateway auth the thread is not read: a failed send uses the wake webhook
    and the answer comes back through `botwidget reply`.
    """
    if not origin:
        raise ValueError("no chat is set to receive the reply")
    reply = Reply(correlation or new_correlation())
    timeout = reply_timeout_s() if timeout_s is None else timeout_s
    deliver = deliver_ask if deliver is None else deliver
    run = _run if run is None else run
    sleep = time.sleep if sleep is None else sleep
    now = time.monotonic if now is None else now
    wake = wake_bot if wake is None else wake
    wall = time.time if wall is None else wall
    has_gateway = gateway_auth() if gateway is None else gateway

    def fail(sent) -> None:
        reply.error = grokbot._error(sent.data, sent.note, sent.rc)
        deliver(origin, reply.error)

    def fallback(sent, body: str) -> bool:
        """True when the webhook took the question. A send that timed out is not sent again."""
        if sent.rc is None:
            fail(sent)
            return False
        ok, note = wake(bot, body)
        if not ok:
            reply.error = grokbot._error(sent.data, sent.note, sent.rc) or note
            deliver(origin, reply.error)
            return False
        reply.route = "webhook"
        register(reply.correlation, origin, bot, wall() + timeout)
        _arm_timeout(reply.correlation, origin, bot, timeout, deliver)
        return True

    def accept_cli() -> None:
        reply.route = "gbot"
        register(reply.correlation, origin, bot, wall() + timeout)
        _arm_timeout(reply.correlation, origin, bot, timeout, deliver)

    def work():
        t0 = None
        try:
            if not has_gateway:
                body = tagged_message(text, reply.correlation, sys.executable)
                t0 = time.monotonic()
                sent = run(send_argv(bot, body, reply.correlation), timeout=grokbot.GrokLink.TIMEOUT_S, wake=True)
                if isinstance(sent.data, dict):
                    _stamp(reply, sent.data)
                if sent.rc == 0 and grokbot.accepted(sent.data):
                    accept_cli()
                    return
                fallback(sent, body)
                return
            snap = run(thread_argv(bot), timeout=grokbot.GrokLink.TIMEOUT_S, wake=False)
            after = ""
            if snap.rc == 0 and isinstance(snap.data, dict):
                after = grokbot.last_id(grokbot._entries(snap.data))
            t0 = time.monotonic()
            sent = run(send_argv(bot, text, reply.correlation), timeout=grokbot.GrokLink.TIMEOUT_S, wake=True)
            if isinstance(sent.data, dict):
                _stamp(reply, sent.data)
            if sent.rc != 0 or not grokbot.accepted(sent.data):
                fallback(sent, tagged_message(text, reply.correlation, sys.executable))
                return
            reply.route = "gbot"
            reply.text, reply.error = _poll(bot, reply.correlation, after, timeout, run, sleep, now)
            if reply.text:
                _hand(deliver, origin, reply.text, timeout, sleep, now)
        except Exception as error:
            reply.error = str(error)
        finally:
            if t0 is not None:
                reply.elapsed_s = time.monotonic() - t0
            reply.done.set()

    if block:
        work()
    else:
        threading.Thread(target=work, name="gbot-reply", daemon=True).start()
    return reply


def _hand(deliver, origin: str, text: str, timeout_s: float, sleep, now) -> None:
    """Keep offering the line until the chat takes it or the wait is over."""
    deadline = now() + timeout_s
    while True:
        if deliver(origin, text):
            return
        if now() >= deadline:
            return
        step = min(BACKOFF_START_S, deadline - now())
        stamp = now()
        sleep(step)
        if now() <= stamp:
            deadline -= step
