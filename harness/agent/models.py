"""A model through the Chat Completions shape, streaming: the one adapter every provider and every
local server speaks, from Ollama and LM Studio to DeepSeek and OpenAI.

Only the standard library is used, so the agent starts with nothing but python and its own code.
"""

import json
import logging
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager

from harness.agent.netsafe import key_may_travel, open_url, redact

log = logging.getLogger("harness.agent.models")


class ModelError(Exception):
    """The provider said no, or answered with something that is not a stream."""


class ParseError(ModelError):
    """The server failed to parse its own output (llama.cpp's peg-native grammar, say). Retried at the
    agent step, where the partial answer can be rolled back; never by changing model or sampling."""

    def __init__(self, message: str, request_id: str = ""):
        super().__init__(message)
        self.request_id = request_id


# A server-side output-parse failure (llama.cpp's peg-native grammar, say): the request itself is fine,
# a resend of the same request usually succeeds, so it is retried untouched — never by changing model
# or sampling. One shared list, matched case-insensitively, for HTTP bodies and in-stream errors alike.
PARSE_ERROR_MARKERS = ("peg-native", "peg native", "does not match the expected", "does not match",
                       "failed to parse", "could not parse", "cannot parse", "unable to parse",
                       "parse error", "parsing failed", "failed parsing")


def is_parse_error(text: str) -> bool:
    """Whether an error text is the server failing to parse its own output, not a refusal of the request."""
    low = str(text).lower()
    return any(marker in low for marker in PARSE_ERROR_MARKERS)


def _parse_failure(request_id: str = "") -> ParseError:
    # Short and clear, and honest: the user message is already stored, so resending loses nothing.
    return ParseError("The model server could not parse its output. Send your message again — it was not lost.",
                        request_id=request_id)


def _log_parse_error(request_id: str, attempt: int, detail: str, key: str = "") -> None:
    log.warning("model parse error request_id=%s attempt=%d: %s", request_id, attempt,
                redact(str(detail), key)[:200])


def _guard_key(base_url: str) -> None:
    if not key_may_travel(base_url):
        raise ModelError(f"The key is not sent to {base_url}: over the internet that needs https://, and the "
                         "address may not hold a user name or password.")


def tool_definitions_text(specs: list[dict]) -> str:
    """The tool definitions as one system-message body: stable JSON, so the same list
    renders byte-identically every turn."""
    return "Tool definitions:\n" + json.dumps(specs, indent=2)


def _before_conversation(messages: list[dict]) -> int:
    """The index of the first non-system message: tool definitions go just before it."""
    return next((index for index, message in enumerate(messages)
                 if message.get("role") != "system"), len(messages))


def coalesce_system_messages(messages: list[dict]) -> list[dict]:
    """One leading system message, or none. Qwen (and similar Jinja chat templates) raise
    'System message must be at the beginning' when a second role=system appears after the first
    turn, or when the first system is followed by another system before the first user turn.

    Context build, reminders, skill text, memories and earlier tool results can all insert extra
    system messages. This is the last stop on the OpenAI-compatible path, so every source is
    covered. System texts stay system (not rewritten as user notes) and keep their order, joined
    with a blank line. The input list is not changed, so a turn that is still appending tool
    results keeps its own copy.

    The cache flag rides along: the merged system message keeps cache: True only when every
    merged system message carried it, because per-turn text (a reminder, newest tool results)
    merged in would change the merged text on every turn, and a changing prefix is not worth
    caching.

    A system message marked ``tool_defs`` is not merged: the frozen tool list must stay
    byte-identical when a later message adds one tool, so the deferred definition stays its own
    system message, right after the merged prefix and before the conversation.
    """
    texts: list[str] = []
    rest: list[dict] = []
    deferred: list[dict] = []
    stable = True
    for message in messages:
        if message.get("role") == "system":
            if message.get("tool_defs"):
                deferred.append(message)
                continue
            stable = stable and bool(message.get("cache"))
            content = message.get("content") or ""
            if content:
                texts.append(content)
        else:
            rest.append(message)
    out: list[dict] = []
    if texts:
        merged = {"role": "system", "content": "\n\n".join(texts)}
        if stable:
            merged["cache"] = True
        out.append(merged)
    # Deferred definitions go on the wire as plain system messages: the internal
    # tool_defs/cache flags stay in the caller's list, not in the request body.
    return [*out, *({"role": "system", "content": message.get("content") or ""}
                    for message in deferred), *rest]


def http_error(error: urllib.error.HTTPError, key: str = "") -> ModelError:
    """The provider's refusal, with what it said (cut short). A chat template that cannot take tools or this message
    order comes back as a 400 about the template: that is a choice of model or server, so the message says so."""
    detail = getattr(error, "bw_body", None)
    if detail is None:
        detail = error.read().decode(errors="replace")
    detail = redact(detail, key)[:300]
    hint = ""
    if error.code == 400 and "template" in detail.lower():
        hint = ("\nThis model's chat template does not fit the request (tool calls, or the order of the messages). "
                "Use a model whose template supports tools, or start the server with one that does "
                "(llama.cpp: --jinja --chat-template-file).")
    return ModelError(f"HTTP {error.code}: {detail}{hint}")


@contextmanager
def _model_errors(model):
    """What goes wrong on the way to a model server, as a ModelError."""
    try:
        yield
    except urllib.error.HTTPError as error:
        raise http_error(error, model.api_key) from error
    except urllib.error.URLError as error:
        raise ModelError(f"cannot reach {model.base_url}: {error.reason}") from error
    except TimeoutError as error:
        raise ModelError(f"The model sent no data for {model.timeout:g} s") from error


def _error_text(failure) -> str:
    return str(failure.get("message") or failure) if isinstance(failure, dict) else str(failure)


def _json_complete(text: str) -> bool:
    """Whether the accumulated tool arguments are a whole JSON value already. For a JSON object a
    prefix parses only when it is the whole object, so a parse that succeeds is the finished call."""
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def _nearest_effort(wanted: str, refusal: str) -> str:
    """The level to ask for after a refusal that names the levels it takes: the highest one not above what was asked,
    else the lowest. Leaving the field off let a model think at its own maximum, for minutes on one step. Empty when the
    refusal names none."""
    _, found, listed = refusal.partition("supported levels:")
    levels = [level for level in EFFORTS if found and re.search(rf"\b{level}\b", listed.split('"')[0])]
    if not levels or wanted not in EFFORTS:
        return ""
    below = [level for level in levels if EFFORTS.index(level) <= EFFORTS.index(wanted)]
    return below[-1] if below else levels[0]


def _completion_limits(env) -> tuple[str, int]:
    """reasoning_effort and max_completion_tokens. Empty and 0 are left off the request.

    Unset uses the same values a local tool-calling setup sends. ``off``, ``none`` or ``0``
    sends nothing, so a provider that rejects the fields can be told to skip them.
    """
    reasoning = str(env.get("HARNESS_REASONING", "medium") or "").strip()
    if reasoning.lower() in ("", "off", "none", "0"):
        reasoning = ""
    raw = str(env.get("HARNESS_MAX_COMPLETION_TOKENS", "16384") or "").strip()
    if raw.lower() in ("", "off", "none"):
        tokens = 0
    else:
        try:
            tokens = int(raw)
        except ValueError:
            tokens = 0
    return reasoning, max(tokens, 0)


class _ToolsStabilizer:
    """Return the exact tools list already sent when the next one serialises identically.

    A stateless request knows a tool only from its tools array, so the array is never omitted;
    reusing the previous list object keeps an unchanged set byte-identical even when the caller
    rebuilt it. A changed set (a hide, a trim) is sent as-is, order included.
    """

    def __init__(self):
        self._fingerprint = ""
        self._tools = None

    def __call__(self, tools):
        try:
            fingerprint = json.dumps(tools)
        except (TypeError, ValueError):
            return tools
        if fingerprint == self._fingerprint:
            return self._tools
        self._fingerprint, self._tools = fingerprint, tools
        return tools


class ChatCompletions:
    def __init__(self, base_url: str, model: str, api_key: str = "", timeout: float = 300,
                 reasoning: str = "medium", max_completion_tokens: int = 16384):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.reasoning = "" if str(reasoning or "").strip().lower() in ("", "off", "none", "0") else str(reasoning)
        self.max_completion_tokens = max(int(max_completion_tokens or 0), 0)
        self.context_size = 0
        self.vision = None  # whether the model reads pictures, when the server says; None when it does not
        self.audio = None  # whether the model takes audio input, when the server says; None when it does not
        self.reported_model = ""
        self.model_owned_by = ""
        self._stable_tools = _ToolsStabilizer()

    def _request(self, messages: list[dict], stream: bool, tools: list[dict] | None = None, tool: str = ""):
        # Tool definitions ride as system messages, not payload["tools"]: a tools field
        # that changes invalidates the provider's cached prefix, while a frozen definition
        # message after the merged prefix does not move it. Callers that already froze the
        # list (the agent) pass tools=None and the definitions are already in `messages`.
        wire = list(messages)
        if tools:
            text = tool_definitions_text(tools)
            if not any(message.get("tool_defs") and message.get("content") == text for message in wire):
                wire.insert(_before_conversation(wire),
                            {"role": "system", "tool_defs": True, "content": text})
        payload: dict = {"model": self.model}
        # A named tool_choice needs a tools array: strict endpoints reject it alone,
        # and the agent path carries definitions as messages instead (tools is None).
        if tool and tools:
            payload["tool_choice"] = {"type": "function", "function": {"name": tool}}
        payload["messages"] = coalesce_system_messages(wire)
        if any(message.get("cache") is True for message in payload["messages"]):
            # A cache-marked stable prefix (context.build(cached=True)): ask the provider to
            # cache it. The merged system message loses the flag when per-turn system text
            # joins it, so the conversation flags carry the signal then.
            payload["prompt_caching"] = True
        payload["stream"] = stream
        if stream:
            payload["stream_options"] = {"include_usage": True}
        # A provider that rejects these is retried once without them (_drop_rejected).
        if self.reasoning:
            payload["reasoning_effort"] = self.reasoning
        if self.max_completion_tokens:
            payload["max_completion_tokens"] = self.max_completion_tokens
        body = json.dumps(payload).encode()
        return urllib.request.Request(f"{self.base_url}/chat/completions", data=body,
                                      headers=self._headers({"Content-Type": "application/json"}))

    @staticmethod
    def _body_of(error: urllib.error.HTTPError) -> str:
        """The error body, read once: an HTTPError stream can only be read a single time."""
        detail = getattr(error, "bw_body", None)
        if detail is None:
            detail = error.read().decode(errors="replace")
            error.bw_body = detail
        return detail

    def _drop_rejected(self, error: urllib.error.HTTPError) -> bool:
        """A 400 that names reasoning_effort or max_completion_tokens: leave that field off and retry."""
        detail = self._body_of(error)
        if error.code != 400:
            return False
        low = detail.lower()
        dropped = False
        if self.reasoning and "reasoning_effort" in low:
            self.reasoning = _nearest_effort(self.reasoning, low)
            dropped = True
        if self.max_completion_tokens and "max_completion_tokens" in low:
            self.max_completion_tokens = 0
            dropped = True
        return dropped

    def _open(self, messages: list[dict], stream: bool, tools: list[dict] | None, tool: str,
             request_id: str = "", parse_retry: bool = True):
        """The response. One retry without a completion field the server refused, and up to two retries
        of the same request when a 5xx says the server failed to parse its own output (a transient
        server glitch: resending the identical request, model and sampling untouched, usually works).
        With parse_retry off (a streamed step), the parse failure goes out as a ParseError at once:
        the agent retries that step, which is the one place the partial answer can be rolled back."""
        request_id = request_id or uuid.uuid4().hex[:12]
        tried = False
        parse_retries = 0
        while True:
            request = self._request(messages, stream, tools, tool)
            try:
                return open_url(request, timeout=self.timeout)
            except urllib.error.HTTPError as error:
                detail = self._body_of(error)
                if error.code >= 500 and is_parse_error(detail):
                    _log_parse_error(request_id, parse_retries + 1, detail, self.api_key)
                    if parse_retry and parse_retries < 2:
                        parse_retries += 1
                        continue
                    raise _parse_failure(request_id) if parse_retry else ParseError(
                        f"The model server failed: {redact(detail, self.api_key)[:300]}",
                        request_id=request_id) from error
                if tried or not self._drop_rejected(error):
                    raise http_error(error, self.api_key) from error
                tried = True

    def _headers(self, headers: dict | None = None) -> dict:
        """llama.cpp (--api-key) answers 401 on /models and /props without the Bearer key, and the
        meter then falls back to a made-up window."""
        headers = dict(headers or {})
        if self.api_key:
            _guard_key(self.base_url)
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def ready(self, timeout: float = 3.0, wait: float = 30.0) -> None:
        """Answer now whether anything is at the base URL, so a missing server is a sentence instead
        of a three-minute hang. Any answer at all counts: a bad key is the turn's error, not this one.
        Then ask the server how large its context is, if it tells (llama.cpp does).

        Connection refused fails at once. A port that accepts and then stays quiet is a model still
        loading behind the proxy, so try again until wait seconds.
        """
        deadline = time.monotonic() + max(wait, timeout)
        while True:
            slice_s = deadline - time.monotonic()
            if slice_s <= 0:
                self._missing(TimeoutError("timed out"))
            try:
                self._probe(min(timeout, slice_s))
                return
            except (urllib.error.URLError, OSError) as error:
                reason = getattr(error, "reason", error)
                if not isinstance(reason, TimeoutError) or time.monotonic() >= deadline:
                    self._missing(reason, error)
                self._refused(timeout, error)

    def _refused(self, timeout: float, error: BaseException) -> None:
        """A quiet port may be a model still loading, or on Windows a closed one: a refusal there takes about two
        seconds, longer than the probe waits. Only a refusal says nothing is listening."""
        parts = urllib.parse.urlsplit(self.base_url)
        try:
            socket.create_connection((parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)),
                                     timeout=max(timeout, 4.0)).close()
        except ConnectionRefusedError as refused:
            self._missing(refused, error)
        except OSError:
            pass

    def loading(self, timeout: float = 2.0) -> bool:
        """Whether the next request first has to wait for the model to load: the server says it sleeps, is loading or
        has not loaded it, or it stays quiet (a proxy holds the connection until the model is up). Asking wakes nothing."""
        root = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
        query = urllib.parse.urlencode({"model": self.model, "autoload": "false"})
        try:
            with open_url(urllib.request.Request(f"{root}/props?{query}", headers=self._headers()),
                          timeout=timeout) as reply:
                return json.loads(reply.read()).get("is_sleeping") is True
        except urllib.error.HTTPError as error:
            return error.code == 503 or "not loaded" in error.read().decode(errors="replace")
        except (urllib.error.URLError, OSError) as error:
            return isinstance(getattr(error, "reason", error), TimeoutError)
        except (ValueError, AttributeError):
            return False  # not a llama.cpp server

    def _missing(self, reason, error: BaseException | None = None) -> None:
        # strerror is "Connection refused". str(reason) is the long "[Errno 111] ..." line.
        detail = "Connection refused" if isinstance(reason, ConnectionRefusedError) else (
            getattr(reason, "strerror", None) or reason)
        raise ModelError(f"no model server at {self.base_url} ({detail}). Start it, or change "
                         f"the address in Connections.") from error

    def _apply_models_payload(self, payload) -> None:
        """Record the model id and owner the server lists. Only what it returned, never a guess."""
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return
        chosen = None
        wanted = (self.model or "").strip()
        for row in rows:
            if isinstance(row, dict) and wanted and row.get("id") == wanted:
                chosen = row
                break
        if chosen is None:
            listed = [row for row in rows if isinstance(row, dict) and row.get("id")]
            if len(listed) == 1:
                chosen = listed[0]
            elif wanted:
                return
            elif listed:
                chosen = listed[0]
        if not chosen:
            return
        self.reported_model = str(chosen.get("id") or "")
        self.model_owned_by = str(chosen.get("owned_by") or "")

    def _probe(self, timeout: float) -> None:
        request = urllib.request.Request(f"{self.base_url}/models", headers=self._headers())
        try:
            with open_url(request, timeout=timeout) as reply:
                body = reply.read()
        except urllib.error.HTTPError:
            return self._read_props(timeout)
        try:
            self._apply_models_payload(json.loads(body))
        except (ValueError, TypeError):
            pass
        self._read_props(timeout)

    def _read_props(self, timeout: float) -> None:
        """The model's own window, so the context meter is not a made-up 32000."""
        root = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
        try:
            with open_url(urllib.request.Request(f"{root}/props", headers=self._headers()),
                                         timeout=timeout) as reply:
                props = json.loads(reply.read())
        except Exception:
            return  # not a llama.cpp server, or an old one: the guess stays
        settings = props.get("default_generation_settings") or {}
        self.context_size = int(settings.get("n_ctx") or props.get("n_ctx") or 0)
        vision = (props.get("modalities") or {}).get("vision")
        if isinstance(vision, bool):
            self.vision = vision
        audio = (props.get("modalities") or {}).get("audio")
        if isinstance(audio, bool):
            self.audio = audio

    @staticmethod
    def _usage(source: dict) -> dict:
        """One usage shape: the cache read under prompt_tokens_details, wherever the server put it.

        llama.cpp's streaming usage may omit the details, and DeepSeek-style servers report the
        hit at the top level (cached_tokens, or prompt_cache_hit_tokens). The agent reads only
        prompt_tokens_details.cached_tokens, so fold the top-level figure into it here.
        """
        details = dict(source.get("prompt_tokens_details") or {})
        cached = details.get("cached_tokens")
        if cached is None:
            cached = source.get("cached_tokens")
        if cached is None:
            cached = source.get("prompt_cache_hit_tokens")
        if cached is not None:
            details["cached_tokens"] = cached
        return {**source, "prompt_tokens_details": details}

    def stream(self, messages: list[dict], tools: list[dict] | None = None, stop=None, opened=None, tool: str = ""):
        """Yield events: ("text", str), ("thought", str), ("usage", dict), ("finish", str),
        ("tool_call", dict) and ("tool_calls", list).

        tool names the one tool the model must call in this step.

        A tool call streams in pieces too, so the pieces are joined by index. ("tool_call", slot)
        goes out as soon as a call's arguments are whole, while the model may still be streaming;
        the same slots are handed over once more at the end of the stream as ("tool_calls", list).

        stop is a threading.Event: once set, the stream ends at the next chunk, so a turn that was
        cancelled stops paying for the rest of the answer. opened receives the response, so the
        caller can close the socket from another thread.
        """
        # A parse failure goes out as a ParseError at once, even after reasoning or words streamed:
        # the agent retries the step and rolls the partial answer back there, so restarting here
        # would duplicate what already went out.
        request_id = uuid.uuid4().hex[:12]
        calls: dict[int, dict] = {}
        complete: set[int] = set()
        with _model_errors(self):
            with self._open(messages, True, tools, tool, request_id=request_id, parse_retry=False) as reply:
                if opened is not None:
                    opened(reply)
                for raw in reply:
                    if stop is not None and stop.is_set():
                        break
                    line = raw.decode().strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    if failure := chunk.get("error"):
                        # llama.cpp reports a failure inside the stream, after the 200: dropping it left an empty answer.
                        detail = redact(_error_text(failure), self.api_key)[:300]
                        if is_parse_error(detail):
                            _log_parse_error(request_id, 1, detail, self.api_key)
                            raise ParseError(f"The model server failed: {detail}", request_id=request_id)
                        raise ModelError(f"The model server failed: {detail}")
                    if usage := chunk.get("usage"):
                        yield "usage", self._usage(usage)
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if choice.get("finish_reason"):
                            yield "finish", choice["finish_reason"]
                        if delta.get("reasoning_content"):
                            yield "thought", delta["reasoning_content"]
                        if delta.get("content"):
                            yield "text", delta["content"]
                        for part in delta.get("tool_calls") or []:
                            index = part.get("index", 0)
                            slot = calls.setdefault(index,
                                                     {"id": "", "type": "function",
                                                      "function": {"name": "", "arguments": ""}})
                            if part.get("id"):
                                slot["id"] = part["id"]
                            function = part.get("function") or {}
                            slot["function"]["name"] += function.get("name") or ""
                            slot["function"]["arguments"] += function.get("arguments") or ""
                            if index not in complete and _json_complete(slot["function"]["arguments"]):
                                complete.add(index)
                                yield "tool_call", slot
        if calls:
            yield "tool_calls", [calls[index] for index in sorted(calls)]

    def complete(self, messages: list[dict]) -> str:
        """The whole answer at once; for a background summary, where streaming buys nothing."""
        with _model_errors(self):
            with self._open(messages, False, None, "") as reply:
                body = json.loads(reply.read())
        choices = body.get("choices") or []
        return (choices[0].get("message") or {}).get("content", "") if choices else ""


def _anthropic_content(message: dict) -> list[dict]:
    """One stored message in the shape the Anthropic API reads, tool calls and results included."""
    role, content = message["role"], message.get("content") or ""
    if role == "tool":
        return [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": content}]
    blocks: list[dict] = [{"type": "text", "text": content}] if content else []
    for call in message.get("tool_calls") or []:
        try:
            arguments = json.loads((call.get("function") or {}).get("arguments") or "{}")
        except json.JSONDecodeError:
            arguments = {}
        blocks.append({"type": "tool_use", "id": call["id"],
                       "name": (call.get("function") or {}).get("name", ""), "input": arguments})
    return blocks


class AnthropicMessages:
    """The Anthropic Messages API, with a cache mark on the stable prefix and on the newest turn.

    Anthropic caches only what a request marks, and it charges a quarter for a cached read, so the
    system block (which never changes), the tool definitions (identical on every turn, and one mark
    on the last tool caches them all) and the last message (which makes the whole history a
    cacheable prefix next time) carry the mark.
    """

    version = "2023-06-01"

    def __init__(self, model: str, api_key: str, base_url: str = "https://api.anthropic.com",
                 timeout: float = 300, max_tokens: int = 4096):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_tokens = max_tokens
        self._stable_tools = _ToolsStabilizer()
        self.context_size = 0  # filled from the server's /props, when it has one

    def _body(self, messages: list[dict], stream: bool, tools: list[dict] | None, tool: str = "") -> dict:
        system, conversation = [], []
        for message in messages:
            if message.get("tool_defs"):
                continue  # OpenAI-path definition messages; Anthropic uses the tools array
            if message["role"] == "system":
                block: dict = {"type": "text", "text": message["content"]}
                if message.get("cache") is not False:  # a volatile block must not poison the cached prefix
                    block["cache_control"] = {"type": "ephemeral"}
                system.append(block)
                continue
            blocks = _anthropic_content(message)
            role = "assistant" if message["role"] == "assistant" else "user"
            if conversation and conversation[-1]["role"] == role:
                conversation[-1]["content"].extend(blocks)
            else:
                conversation.append({"role": role, "content": blocks})
        if conversation:
            conversation[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        body = {"model": self.model, "max_tokens": self.max_tokens, "system": system,
                "messages": conversation, "stream": stream}
        if tools:
            tools = self._stable_tools(tools)
            body["tools"] = []
            for spec in tools:
                function = spec["function"]
                converted = {"name": function["name"], "description": function["description"],
                             "input_schema": function["parameters"]}
                if function.get("defer_loading"):
                    converted["defer_loading"] = True
                body["tools"].append(converted)
            # One mark on the last tool caches the whole tools array; the API caps breakpoints at four.
            body["tools"][-1]["cache_control"] = {"type": "ephemeral"}
            if tool:
                body["tool_choice"] = {"type": "tool", "name": tool}
        return body

    def _request(self, body: dict) -> urllib.request.Request:
        headers = {"Content-Type": "application/json", "anthropic-version": self.version}
        if self.api_key:
            _guard_key(self.base_url)
            headers["x-api-key"] = self.api_key
        return urllib.request.Request(f"{self.base_url}/v1/messages", data=json.dumps(body).encode(),
                                      headers=headers)

    @staticmethod
    def _usage(source: dict) -> dict:
        """The same numbers every adapter reports, so the usage log reads the same for both."""
        return {"prompt_tokens": (source.get("input_tokens") or 0) + (source.get("cache_read_input_tokens") or 0)
                                + (source.get("cache_creation_input_tokens") or 0),
                "completion_tokens": source.get("output_tokens") or 0,
                "prompt_tokens_details": {"cached_tokens": source.get("cache_read_input_tokens") or 0}}

    def stream(self, messages: list[dict], tools: list[dict] | None = None, stop=None, opened=None, tool: str = ""):
        """The same events as the Chat Completions adapter, from Anthropic's SSE shape."""
        request = self._request(self._body(messages, True, tools, tool))
        calls: dict[int, dict] = {}
        complete: set[int] = set()
        with _model_errors(self):
            with open_url(request, timeout=self.timeout) as reply:
                if opened is not None:
                    opened(reply)
                for raw in reply:
                    if stop is not None and stop.is_set():
                        break
                    line = raw.decode().strip()
                    if not line.startswith("data:"):
                        continue
                    event = json.loads(line[5:].strip())
                    kind = event.get("type")
                    if kind == "message_start":
                        yield "usage", self._usage((event.get("message") or {}).get("usage") or {})
                    elif kind == "content_block_start":
                        block = event.get("content_block") or {}
                        if block.get("type") == "tool_use":
                            calls[event.get("index", 0)] = {"id": block.get("id", ""), "type": "function",
                                                            "function": {"name": block.get("name", ""),
                                                                         "arguments": ""}}
                    elif kind == "content_block_delta":
                        delta = event.get("delta") or {}
                        if delta.get("type") == "text_delta":
                            yield "text", delta.get("text", "")
                        elif delta.get("type") == "thinking_delta":
                            yield "thought", delta.get("thinking", "")
                        elif delta.get("type") == "input_json_delta":
                            index = event.get("index", 0)
                            slot = calls.setdefault(index,
                                                    {"id": "", "type": "function",
                                                     "function": {"name": "", "arguments": ""}})
                            slot["function"]["arguments"] += delta.get("partial_json") or ""
                            if index not in complete and _json_complete(slot["function"]["arguments"]):
                                complete.add(index)
                                yield "tool_call", slot
                    elif kind == "message_delta":
                        yield "usage", self._usage(event.get("usage") or {})
                if calls:
                    yield "tool_calls", [calls[index] for index in sorted(calls)]

    def complete(self, messages: list[dict]) -> str:
        request = self._request(self._body(messages, False, None))
        with _model_errors(self):
            with open_url(request, timeout=self.timeout) as reply:
                body = json.loads(reply.read())
        return "".join(block.get("text", "") for block in body.get("content") or []
                       if block.get("type") == "text")


ANTHROPIC_URL = "https://api.anthropic.com"


def api_kind(base_url: str, declared: str = "") -> str:
    """"anthropic" for the Messages API, "chat" for Chat Completions. A bot says so with HARNESS_MODEL_PROVIDER;
    otherwise the address tells: Anthropic's own host speaks Messages, every other address Chat Completions."""
    if declared.strip().lower() in ("anthropic", "chat"):
        return declared.strip().lower()
    return "anthropic" if urllib.parse.urlsplit(base_url or "").hostname == "api.anthropic.com" else "chat"


def from_environment(env=None):
    """The model this bot uses: Chat Completions for every provider that speaks it, or Anthropic. The model name is
    always the bot's own: none is built in."""
    import os
    env = env or os.environ
    # Idle read timeout, so also the wait for the first token. 120s cut off a cold prefill of a
    # long local context (and the one retry cut it off again). 300s is the previous wait.
    stall = float(env.get("HARNESS_STALL_SECONDS") or 300)
    if api_kind(env.get("HARNESS_MODEL_BASE_URL") or "", env.get("HARNESS_MODEL_PROVIDER") or "") == "anthropic":
        return AnthropicMessages(env.get("HARNESS_MODEL") or "", env.get("HARNESS_MODEL_API_KEY") or "",
                                 env.get("HARNESS_MODEL_BASE_URL") or ANTHROPIC_URL, timeout=stall)
    # The default is the llama.cpp server the README starts: port 8081, model name "local". A bot
    # that points elsewhere sets HARNESS_MODEL_BASE_URL; the precheck then says plainly when nothing
    # answers there, instead of a turn that hangs.
    base = env.get("HARNESS_MODEL_BASE_URL") or "http://127.0.0.1:8081/v1"
    reasoning, tokens = _completion_limits(env)
    return ChatCompletions(base, env.get("HARNESS_MODEL") or "local",
                           env.get("HARNESS_MODEL_API_KEY") or "", timeout=stall,
                           reasoning=reasoning, max_completion_tokens=tokens)
