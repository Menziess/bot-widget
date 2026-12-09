"""Ask a Grok Bot and bring the reply back into the widget chat that asked.

gbot can stamp a send with --correlation-id and --reply-mode manual, and the thread
can be read with --after. A reply counts when its text contains that id. The wait
runs off the caller, then the reply is handed to the same send as `botwidget ask`.
"""

import os
import threading
import time
import uuid

from botwidget import grokbot
from botwidget.config import named_text, widget_config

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


def ask_bot(bot: str, text: str) -> str:
    """Ask `bot` and return at once. The reply arrives in this chat later."""
    name = str(bot or "").strip()
    question = str(text or "").strip()
    if not name or not question:
        raise ValueError("bot and text are required")
    origin = origin_of()
    if not origin:
        raise ValueError("This chat has no id to receive the reply.")
    ask(name, question, origin=origin, block=False)
    return f"Asked {name}. The reply will arrive in this chat."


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
        block: bool = False, deliver=None, run=None, sleep=None, now=None) -> Reply:
    """Send `text` to `bot` and deliver the reply into `origin`.

    With block False the wait is a background thread, so the caller is not stuck.
    `deliver` defaults to the running widget. It is called with (origin, text) and
    returns whether the chat accepted the line.
    """
    if not origin:
        raise ValueError("no chat is set to receive the reply")
    reply = Reply(correlation or new_correlation())
    timeout = reply_timeout_s() if timeout_s is None else timeout_s
    deliver = deliver_ask if deliver is None else deliver
    run = _run if run is None else run
    sleep = time.sleep if sleep is None else sleep
    now = time.monotonic if now is None else now

    def work():
        t0 = None
        try:
            snap = run(thread_argv(bot), timeout=grokbot.GrokLink.TIMEOUT_S, wake=False)
            after = ""
            if snap.rc == 0 and isinstance(snap.data, dict):
                after = grokbot.last_id(grokbot._entries(snap.data))
            t0 = time.monotonic()
            sent = run(send_argv(bot, text, reply.correlation), timeout=grokbot.GrokLink.TIMEOUT_S, wake=True)
            if isinstance(sent.data, dict):
                message_id = sent.data.get("messageId")
                envelope_id = sent.data.get("envelopeId")
                reply.message_id = message_id if isinstance(message_id, str) else ""
                reply.envelope_id = envelope_id if isinstance(envelope_id, str) else ""
            if sent.rc != 0 or not grokbot.accepted(sent.data):
                reply.error = grokbot._error(sent.data, sent.note, sent.rc)
                deliver(origin, reply.error)
                return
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
