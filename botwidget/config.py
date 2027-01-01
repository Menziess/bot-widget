"""Fixed settings: paths, the bot id, window sizes and widget.json."""

import json
import os
import shutil

from botwidget.system.current import data_home

# The widget's own state (position, settings); separate from OpenBot.
APP_DIR = os.path.join(data_home(), "botwidget")

# The bot list comes from the local OpenBot store: the agent token of the automation only gives
# access to its own agent, not to the others.
OPENBOT_DIR = os.environ.get("BOT_WIDGET_OPENBOT_DIR") or os.path.join(data_home(), "OpenBot")
URL_FILE = os.path.join(OPENBOT_DIR, "automation", "url")
HEADERS_FILE = os.path.join(OPENBOT_DIR, "automation", "headers")
DB_FILE = os.path.join(OPENBOT_DIR, "openbot.db")

STATE_PATH = os.path.join(APP_DIR, "faces.json")

OPENBOT_URL = "https://openbot.run/"
GROKBOT_URL = "https://x.ai/bot"
HERMES_URL = "https://hermes-agent.nousresearch.com/"

# The face shown as long as none of the user's bots is found.
UNLINKED_ID = "unlinked"
UNLINKED_NAME = "Bot"


def read_file(path: str) -> str:
    """Read and strip whitespace from a config file; return '' on failure."""
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except (OSError, IOError):
        return ""


def _resolve_url() -> str:
    """Return the API base URL from the config file, falling back to a default."""
    url = read_file(URL_FILE)
    return url or "http://127.0.0.1:41673"


def api_url() -> str:
    """OpenBot's local API address. Read on every call: OpenBot writes the file when its
    automation server starts, which can be after this widget did."""
    return _resolve_url()


def automation_ready() -> bool:
    """Has OpenBot's automation server written its address and token yet?

    In OpenBot that is the per-agent switch "Local scripts"; until it is on, the files are
    missing and the local API is not listening at all.
    """
    return bool(read_file(URL_FILE)) and bool(read_file(HEADERS_FILE))

DOT_COLOR = "#FF4757"
UPDATE_COLOR = "#3A86FF"
WAKE_COLOR = "#2ECC71"  # wake word heard: listening for the utterance
# A message that did not go out: waiting for OpenBot, or refused.
WARN_COLOR = "#FFA502"
POLL_INTERVAL = 3  # seconds, when the bot is quiet
WORK_POLL_INTERVAL = 1  # second, while the turn is running


# Settings are separate from faces.json; no secrets go in here.
CONFIG_PATH = os.path.join(APP_DIR, "widget.json")


SETTING_KEYS = ("drafts", "queues", "save_battery", "sound", "quiet_hours", "all_desktops", "always_on_top", "check_updates", "auto_update", "login_default_applied", "unlinked_hint_shown", "variant",
                "local_command", "local_repo", "muted_bots", "glass_clear", "grokbot_target", "hermesbot_target",
                "outside_bots", "grok_relay",
                "acp_bots", "connections", "sources_off", "remote_control", "page_memory_s", "task_notify",
                "whisper_cli", "whisper_model", "whisper_language", "wake_word", "voice_hotkey")


# With quiet hours on, the sound stays off from this hour until the other, around midnight.
QUIET_FROM, QUIET_TO = 22, 8


def page_memory_s() -> float:
    """How long a menu page stays ready to reopen after the pointer leaves. Absent or unusable means 60."""
    raw = widget_config().get("page_memory_s", 60)
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return 60.0
    return seconds if seconds >= 0 else 60.0


def quiet_now(hour: int, enabled: bool) -> bool:
    return enabled and (hour >= QUIET_FROM or hour < QUIET_TO)


def all_desktops() -> bool:
    """On every desktop by default, so the face is there wherever you switch to."""
    return widget_config().get("all_desktops") is not False


def always_on_top() -> bool:
    """Above other windows by default, so the face is always visible."""
    return widget_config().get("always_on_top") is not False


def check_updates() -> bool:
    """By default ask once per start whether there is a newer version."""
    return widget_config().get("check_updates") is not False


def remote_control() -> bool:
    """Off unless the user switched it on: the commands of `botwidget bots|read|ask|approve|decline` need it."""
    return widget_config().get("remote_control") is True


def wake_word_enabled() -> bool:
    """Off by default: the mic button is the only voice input until the user switches "Hey Bot" on."""
    return widget_config().get("wake_word") is True


def save_battery() -> bool:
    """Fewer animations while the computer runs on its battery; on unless the user switched it off."""
    return widget_config().get("save_battery") is not False


def auto_update() -> bool:
    """By default stage updates ourselves and install them at the next start."""
    return widget_config().get("auto_update") is not False


def muted_bots() -> list:
    """The bots whose thinking is silenced, by id; they stay so until you unmute them."""
    muted = widget_config().get("muted_bots")
    return [item for item in muted if isinstance(item, str)] if isinstance(muted, list) else []


def set_muted(agent_id: str, muted: bool):
    others = [item for item in muted_bots() if item != agent_id]
    save_widget_config(muted_bots=others + [agent_id] if muted else others)


def draft(agent_id: str) -> str:
    """What you had typed for a bot and not sent, as it was when the widget last ran."""
    drafts = widget_config().get("drafts")
    text = drafts.get(agent_id) if isinstance(drafts, dict) else None
    return text if isinstance(text, str) else ""


def set_draft(agent_id: str, text: str):
    drafts = {k: v for k, v in (widget_config().get("drafts") or {}).items() if k != agent_id and isinstance(v, str)}
    if text:
        drafts[agent_id] = text
    save_widget_config(drafts=drafts)


def _clean_queue(items) -> list:
    """Queued messages as stored: only well-formed items, in order, files as strings."""
    if not isinstance(items, list):
        return []
    cleaned = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not isinstance(item.get("id"), str) or not item["id"]:
            continue
        files = item.get("files")
        if not isinstance(files, list):
            continue
        cleaned.append({"text": item["text"], "files": [str(file) for file in files], "id": item["id"]})
    return cleaned


def queued_messages(agent_id: str) -> list:
    """Messages waiting in a bot's queue, as they were when the widget last ran."""
    queues = widget_config().get("queues")
    return _clean_queue(queues.get(agent_id)) if isinstance(queues, dict) else []


def set_queued_messages(agent_id: str, items: list):
    raw = widget_config().get("queues")
    queues = {k: _clean_queue(v) for k, v in raw.items() if k != agent_id} if isinstance(raw, dict) else {}
    cleaned = _clean_queue(items)
    if cleaned:
        queues[agent_id] = cleaned
    save_widget_config(queues=queues)


_config_read: list = [None, {}]


def named_text(data: dict, key: str, default: str) -> str:
    """A non-empty string under key, or the default."""
    configured = data.get(key)
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return default


def widget_config() -> dict:
    """widget.json, or empty if the file is missing or broken."""
    # Read on every animation frame by some callers, so only again when the file changed.
    try:
        stat = os.stat(CONFIG_PATH)
        stamp = (CONFIG_PATH, stat.st_mtime_ns, stat.st_size)
        if _config_read[0] != stamp:
            with open(CONFIG_PATH) as fh:
                _config_read[:] = [stamp, json.load(fh)]
    except (OSError, ValueError):
        _config_read[:] = [None, {}]
        return {}
    data = _config_read[1]
    return dict(data) if isinstance(data, dict) else {}


def _read_config() -> dict | None:
    """The file as it is now. None when it is missing-but-broken: a later save must not replace it."""
    try:
        with open(CONFIG_PATH) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _remember(data: dict) -> None:
    try:
        stat = os.stat(CONFIG_PATH)
        stamp = (CONFIG_PATH, stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = None
    _config_read[:] = [stamp, data]


def _store(data: dict) -> bool:
    """Replace widget.json in one step. A failed write leaves the previous file in place."""
    try:
        folder = os.path.dirname(CONFIG_PATH)
        os.makedirs(folder or ".", exist_ok=True)
        temporary = CONFIG_PATH + ".tmp"
        with open(temporary, "w") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, CONFIG_PATH)
    except OSError:
        return False
    _remember(data)
    return True


def save_widget_config(**values) -> dict:
    """Update widget.json from the file on disk, not from a copy kept in memory.

    A setting saved at exit would otherwise write back whatever was read at startup and drop a bot
    added since. A file that cannot be read is left as it is. Only known keys are written.
    """
    data = _read_config()
    if data is None:
        return widget_config()
    data.update({key: value for key, value in values.items() if key in SETTING_KEYS})
    _store(data)
    return data


def replace_widget_config(data: dict) -> str:
    """Save the whole document from the JSON editor. The previous file is kept beside it as .bak."""
    try:
        if os.path.exists(CONFIG_PATH):
            shutil.copy2(CONFIG_PATH, CONFIG_PATH + ".bak")
    except OSError as error:
        return f"Could not keep a backup of widget.json ({error.strerror})."
    if not _store(data):
        return "Could not save widget.json."
    return ""


def sources_off() -> set[str]:
    """Built-in sources the user turned off on /connections. Missing means all stay on."""
    raw = widget_config().get("sources_off") or []
    if not isinstance(raw, list):
        return set()
    return {str(item) for item in raw if item}


def source_enabled(name: str) -> bool:
    """True unless the user turned this source off. Installation is a separate fact."""
    return name not in sources_off()


def set_source_enabled(name: str, on: bool) -> dict:
    """Persist on/off for a built-in source (openbot, grokbot, hermesbot) in widget.json."""
    off = sources_off()
    if on:
        off.discard(name)
    else:
        off.add(name)
    return save_widget_config(sources_off=sorted(off))
