"""Hermes Bot through the hermes CLI: one bot's thread and what it answers.

Uses the hermes chat --format stream-json command for non-interactive
single-query mode, with the same thread model as Grok Bot.
"""

import json
import subprocess
import time

from botwidget.cli_json import (
    Result,
    finish_cli,
)
from botwidget.cli_json import (
    stop_group as _stop_group,
)
from botwidget.config import named_text, widget_config
from botwidget.link_poll import PolledLink

PREFIX = "hermes:"
DEFAULT_TARGET = "Hermes"


HERMES_CLI = "hermes"

# `hermes --version` takes about 0.2 s. The arc asks on the drag path, so the answer is kept a while.
INSTALLED_TTL_S = 300.0
_installed_cache: tuple | None = None  # (when, answer)


def is_hermes_installed() -> bool:
    """Check if the hermes CLI is installed and available; asked again after INSTALLED_TTL_S."""
    global _installed_cache
    now = time.monotonic()
    if _installed_cache is not None and now - _installed_cache[0] < INSTALLED_TTL_S:
        return _installed_cache[1]
    try:
        result = subprocess.run([HERMES_CLI, "--version"], capture_output=True, timeout=5)
        installed = result.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        installed = False
    _installed_cache = (now, installed)
    return installed

def face_id(target: str = DEFAULT_TARGET) -> str:
    """The id of the face of a Hermes Bot bot."""
    return PREFIX + target


def is_hermes(agent_id: str) -> bool:
    """Is this the id of a Hermes Bot face?"""
    return isinstance(agent_id, str) and agent_id.startswith(PREFIX)


def target() -> str:
    """The Hermes Bot the widget talks to."""
    return named_text(widget_config(), "hermesbot_target", DEFAULT_TARGET)


def run(query: str, timeout: float) -> Result:
    """Ask hermes something and keep what it said.

    Uses the hermes chat --oneshot --format stream-json command for
    non-interactive mode. The output is JSON-lines with turn data.
    """
    try:
        proc = subprocess.Popen(
            [HERMES_CLI, "chat", "-q", query, "--oneshot", "--format", "stream-json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, text=True, start_new_session=True,
        )
    except OSError as err:
        return Result(127, None, str(err))
    return finish_cli(proc, timeout, "hermes gave no answer", _stop_group)


# 127 means hermes is not found.
STOPPED = (127,)


def parse_message(stdout: str) -> str:
    """Extract the bot's answer from stream-json output."""
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            # stream-json emits { "type": "response", "content": "..." } or similar
            content = obj.get("content") or obj.get("text") or obj.get("message")
            if isinstance(content, str) and content.strip():
                return content.strip()
            # Fallback: try deeper nesting
            data = obj.get("data")
            if isinstance(data, dict):
                content = data.get("content") or data.get("text")
                if isinstance(content, str) and content.strip():
                    return content.strip()
    return ""


def _answer_text(data: dict) -> str:
    """The first answer hermes put in a JSON object."""
    text = parse_message(data.get("stdout", "") or "")
    if text:
        return text
    message = data.get("message", "")
    if message:
        return message
    for key in ("response", "content", "answer", "output"):
        value = data.get(key, "")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


class HermesLink(PolledLink):
    """One Hermes Bot bot: its thread and what it answered. The answer comes with the send; nothing is polled."""

    WAIT_MAX_S = 300
    KEEP = 100
    TIMEOUT_S = 120
    UNSURE_MARK = " (?)"

    def _gave_up(self) -> str:
        return f"No answer from {self.target} yet; try again later."

    def send(self, text: str) -> tuple[bool, str]:
        """Send a message to the bot.

        Hermes uses --oneshot mode: it answers immediately and returns.
        A send that timed out may have gone out.
        """
        result = run(text, timeout=self.TIMEOUT_S)
        if result.rc is None:
            with self._lock:
                self._sent(text + self.UNSURE_MARK)
                self.unsure = "No answer from hermes; the message may or may not have gone out."
            return True, ""
        if result.rc in STOPPED:
            with self._lock:
                self.stopped = True
                self.waiting_since = None
                self.status = "Hermes Bot: hermes is not installed or not found"
            return False, self.status
        if result.rc == 0 and result.data:
            with self._lock:
                self._sent(text)
                self.unsure = ""
                self.status = ""
            # The answer comes back immediately — store it.
            text = _answer_text(result.data)
            if text:
                with self._lock:
                    self.messages.append({"role": "bot", "text": text})
                    del self.messages[:-self.KEEP]
                    # The answer came back with the send itself, so the wait is over.
                    self.waiting_since = None
            return True, ""
        return False, f"Hermes Bot: {result.note or f'exit {result.rc}'}"
