"""Telegram Bot API channel: long-polling only, no public port and no webhook.

Allowed users chat with the local bot-widget agent through the widget's remote door
(`botwidget ask` / `reset`), and replies come back in the same Telegram chat.
The allowlist is mandatory: with no allowed user IDs the channel refuses to start,
and a message from any other user ID is dropped silently.
"""

import json
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

from harness.agent.netsafe import open_url

API_BASE = "https://api.telegram.org"
FACTORY_API = "http://127.0.0.1:8765/api"
FACTORY_ACT = "http://127.0.0.1:8765/act"
MAX_MESSAGE = 4096
DEFAULT_BOT = "acp:local"
ASK_WAIT_S = 300

HELP_TEXT = (
    "Commands:\n"
    "/help - list commands\n"
    "/status - local model and Software Factory status\n"
    "/task <repo> <text> - queue a task in the Software Factory\n"
    "/reset - start a fresh chat session\n"
    "Any other text goes to the local bot."
)


@dataclass(frozen=True)
class TelegramConfig:
    token: str
    allowed_user_ids: frozenset
    bot: str = DEFAULT_BOT


def parse_allowed(raw: str) -> frozenset:
    """Comma-separated numeric Telegram user IDs; non-numeric entries are skipped."""
    return frozenset(int(part) for part in (raw or "").split(",") if part.strip().isdigit())


def load_config(environ=None) -> TelegramConfig:
    """Config from the environment. Raises ValueError when the token or the allowlist is missing."""
    environ = os.environ if environ is None else environ
    token = (environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    allowed = parse_allowed(environ.get("TELEGRAM_ALLOWED_USER_IDS") or "")
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is not set")
    if not allowed:
        raise ValueError("TELEGRAM_ALLOWED_USER_IDS is empty: the allowlist is mandatory")
    return TelegramConfig(token=token, allowed_user_ids=allowed,
                          bot=(environ.get("TELEGRAM_BOT") or DEFAULT_BOT).strip() or DEFAULT_BOT)


class TelegramClient:
    """Bot API calls. The token travels in the URL, so the API stays on https and calls never follow a redirect."""

    def __init__(self, token: str, api_base: str = API_BASE, opener=open_url):
        if urllib.parse.urlsplit(api_base).scheme != "https":
            raise ValueError("Telegram API base must be https (the token travels in the URL)")
        self._api_base = api_base.rstrip("/")
        self._token = token
        self._opener = opener

    def _call(self, method: str, payload: dict, timeout: float) -> dict:
        request = urllib.request.Request(
            f"{self._api_base}/bot{self._token}/{method}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with self._opener(request, timeout=timeout) as response:
                data = json.load(response)
        except Exception as error:
            raise RuntimeError(f"Telegram {method} failed: {error}") from error
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {data.get('description', 'no ok')}")
        return data.get("result") or {}

    def get_updates(self, offset=None, timeout: int = 30) -> list:
        payload = {"timeout": timeout, "allowed_updates": ["message"]}
        if offset is not None:
            payload["offset"] = offset
        return self._call("getUpdates", payload, timeout=timeout + 10)

    def send_message(self, chat_id: int, text: str) -> None:
        self._call("sendMessage", {"chat_id": chat_id, "text": text}, timeout=30)


class LocalHttp:
    """Loopback calls to the model server and the Software Factory. No key is involved."""

    def get(self, url: str, timeout: float = 10) -> dict:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.load(response)

    def post(self, url: str, payload: dict, headers: dict | None = None, timeout: float = 10) -> dict:
        request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                          headers={"Content-Type": "application/json", **(headers or {})})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)


def chunk_text(text: str, limit: int = MAX_MESSAGE) -> list:
    """Split text into chunks under the limit, preferring paragraph, then line, then word boundaries.

    Pieces keep their original separator inside a chunk; a separator is dropped only at a chunk boundary.
    """
    if not text:
        return []
    pieces = []  # (piece, separator before it when joined into the same chunk)
    for para_index, paragraph in enumerate(text.split("\n\n")):
        for line_index, line in enumerate(paragraph.split("\n")):
            for word_index, word in enumerate(line.split(" ")):
                if word_index == 0:
                    sep = "" if (para_index == 0 and line_index == 0) else ("\n\n" if line_index == 0 else "\n")
                else:
                    sep = " "
                if len(word) <= limit:
                    pieces.append((word, sep))
                else:
                    pieces.append((word[:limit], sep))
                    for i in range(limit, len(word), limit):
                        pieces.append((word[i:i + limit], ""))
    chunks, current = [], ""
    for piece, sep in pieces:
        if not current:
            current = piece
        elif len(current) + len(sep) + len(piece) <= limit:
            current += sep + piece
        else:
            chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return chunks


class RemoteAgent:
    """The local bot-widget agent, through the widget's remote door (botwidget ask / reset)."""

    def __init__(self, bot: str = DEFAULT_BOT):
        self.bot = bot

    def ask(self, text: str) -> str:
        from botwidget import remote
        try:
            before = len(remote._call(self.bot).get("messages", []))
            sent = remote._call("send", {"bot": self.bot, "text": text})
            if not sent.get("ok"):
                return sent.get("error") or "Not sent."
            deadline = time.monotonic() + ASK_WAIT_S
            chat = {}
            while time.monotonic() < deadline:
                time.sleep(1)
                chat = remote._call(self.bot)
                if chat.get("approvals") or not chat.get("active"):
                    break
            answers = [message.get("text", "") for message in chat.get("messages", [])[before + 1:]
                       if message.get("text")]
            if answers:
                return "\n".join(answers)
            if chat.get("approvals"):
                return "The bot needs approval in the widget."
            return chat.get("failed") or chat.get("note") or "The bot did not answer."
        except SystemExit:
            return "The widget is not running, or remote control is off."

    def reset(self) -> bool:
        from botwidget import remote
        try:
            return bool(remote._call("reset", {"bot": self.bot, "reset": True}).get("ok"))
        except SystemExit:
            return False


def _reply(client: TelegramClient, chat_id: int, text: str) -> None:
    for chunk in chunk_text(text):
        client.send_message(chat_id, chunk)


def model_status(http, environ=None) -> str:
    environ = os.environ if environ is None else environ
    base = (environ.get("HARNESS_MODEL_BASE_URL") or "http://127.0.0.1:8080/v1").rstrip("/")
    try:
        data = http.get(base + "/models")
        ids = [entry.get("id") for entry in data.get("data", []) if isinstance(entry, dict) and entry.get("id")]
        model = environ.get("HARNESS_MODEL") or "local"
        return f"Local model: reachable at {base} (model {model}" + (f"; server offers {', '.join(ids)}" if ids else "") + ")"
    except Exception as error:
        return f"Local model: unreachable at {base} ({error})"


def factory_status(http) -> str:
    try:
        data = http.get(FACTORY_API)
    except Exception as error:
        return f"Software Factory: unreachable at {FACTORY_API} ({error})"
    counts = [f"{key}: {len(value)}" for key, value in data.items() if isinstance(value, list)]
    return "Software Factory: reachable" + (f" ({', '.join(counts)})" if counts else "")


def queue_task(repo: str, text: str, http) -> str:
    try:
        http.post(FACTORY_ACT, {"name": "add-task", "arg": {"repo": repo, "text": text}},
                  headers={"X-Loop-Dashboard": "1"})
    except Exception as error:
        return f"Could not queue the task: {error}"
    return f"Queued task for {repo}: {text}"


def handle_update(update: dict, config: TelegramConfig, client, agent, http, environ=None) -> bool:
    """Handle one update. Returns False when the message is dropped (not allowed, or no text)."""
    message = update.get("message") or {}
    user = message.get("from") or {}
    chat = message.get("chat") or {}
    text = (message.get("text") or "").strip()
    if user.get("id") not in config.allowed_user_ids or not text or not chat.get("id"):
        return False
    chat_id = chat["id"]
    if text.startswith("/"):
        command, _, rest = text.partition(" ")
        name = command[1:].split("@", 1)[0].lower()
        if name == "help":
            _reply(client, chat_id, HELP_TEXT)
        elif name == "status":
            _reply(client, chat_id, model_status(http, environ) + "\n" + factory_status(http))
        elif name == "task":
            parts = rest.split(None, 1)
            if len(parts) < 2:
                _reply(client, chat_id, "Usage: /task <repo> <text>")
            else:
                _reply(client, chat_id, queue_task(parts[0], parts[1], http))
        elif name == "reset":
            _reply(client, chat_id, "Started a fresh chat session." if agent.reset()
                   else "Could not reset: the widget is not running, or remote control is off.")
        else:
            _reply(client, chat_id, f"Unknown command /{name}. /help lists commands.")
        return True
    _reply(client, chat_id, agent.ask(text) or "The bot did not answer.")
    return True


def process_updates(updates, config, client, agent, http, environ=None) -> int | None:
    """Handle a batch; return the next offset (highest update_id + 1), or None for an empty batch."""
    offset = None
    for update in updates:
        update_id = update.get("update_id")
        if isinstance(update_id, int):
            offset = update_id + 1 if offset is None else max(offset, update_id + 1)
        try:
            handle_update(update, config, client, agent, http, environ=environ)
        except Exception as error:
            print(f"telegram: update failed: {error}", flush=True)
    return offset


def run_loop(config: TelegramConfig, client=None, agent=None, http=None, sleep=time.sleep, environ=None):
    client = client or TelegramClient(config.token)
    agent = agent or RemoteAgent(config.bot)
    http = http or LocalHttp()
    offset = None
    while True:
        try:
            updates = client.get_updates(offset, timeout=30)
        except Exception as error:
            print(f"telegram: poll failed: {error}", flush=True)
            sleep(2)
            continue
        next_offset = process_updates(updates, config, client, agent, http, environ=environ)
        if next_offset is not None:
            offset = next_offset


def main(argv=None, environ=None) -> int:
    try:
        config = load_config(environ)
    except ValueError as error:
        print(f"telegram: {error}", flush=True)
        return 2
    try:
        run_loop(config, environ=environ)
    except KeyboardInterrupt:
        return 0
    return 0
