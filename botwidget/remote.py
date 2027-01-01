"""Talk to the running widget's bots from a shell: `botwidget bots | read BOT | ask BOT TEXT | wake BOT TEXT | approve|decline BOT ID --as NAME | interrupt BOT | reset BOT | menu BOT COMMAND | voice BOT`.

The widget serves a few calls on localhost; the commands here are the client. The port and a token
are in a file only the owner can read, so another user on the machine cannot talk to your bots.
"""

import base64
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from botwidget import attachments

INFO = os.path.join(tempfile.gettempdir(), "bot_widget_remote.json")
ASK_WAIT_S = 300
# The one list of remote subcommands. The widget entry and the usage line read it from here.
COMMANDS = ("bots", "read", "ask", "wake", "reply", "approve", "decline", "interrupt", "reset", "menu", "voice",
            "voice-toggle")


IMAGE_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _store_images(raw):
    """Store dashboard-sent images (`[{name, data}]` data URLs, or bare data URLs) as local files; (files, error)."""
    if not raw:
        return [], None
    if not isinstance(raw, list):
        return None, "images must be a list"
    decoded = []
    for entry in raw:
        data = entry.get("data") or entry.get("data_url") if isinstance(entry, dict) else entry
        if not isinstance(data, str):
            return None, "image entries must be names or data URLs"
        header, _, encoded = data.partition(",")
        mime = header.removeprefix("data:").split(";")[0]
        ext = IMAGE_EXT.get(mime)
        if not header.startswith("data:image/") or ext is None or not encoded:
            return None, "only a PNG, JPEG, GIF or WebP image can be sent"
        try:
            payload = base64.b64decode(encoded, validate=True)
        except ValueError:
            return None, "the image could not be read"
        if len(payload) > MAX_IMAGE_BYTES:
            return None, "the image is over 5 MB"
        name = Path(str(entry.get("name") or "")).name if isinstance(entry, dict) else ""
        decoded.append((f"{Path(name).stem or uuid.uuid4().hex[:12]}{ext}", payload))
    return [attachments.store_bytes(name, payload) for name, payload in decoded], None


def serve(faces) -> ThreadingHTTPServer:
    """Answer the CLI from the widget's live links, on a thread of their own."""
    token = secrets.token_hex(16)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _reply(self, code: int, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _handle(self, bot: str, text, decision: dict | None = None, interrupt: bool = False, reset: bool = False,
                    wake: bool = False, images=None, menu=None, voice: bool = False, voice_toggle: bool = False):
            if self.headers.get("Authorization") != f"Bearer {token}":
                return self._reply(403, {"error": "bad token"})
            if bot == "":
                listed = [{"id": fid, "name": getattr(face, "bot_name", "") or fid}
                          for fid, face in faces.faces.items()]
                return self._reply(200, {"bots": list(faces.faces), "faces": listed})
            face = faces.faces.get(bot)
            if face is None or (face.link is None and not voice_toggle):
                return self._reply(404, {"error": f"no running bot {bot!r}", "bots": list(faces.faces)})
            if decision is not None:
                done = face.link.decide(decision["id"], decision["accept"], "cli", decision["by"])
                return self._reply(200 if done else 404, {"ok": done, "error": "" if done else "no such question waits"})
            if interrupt:
                face.stop_turn.emit()
                return self._reply(200, {"ok": True})
            if reset:
                face.reset_chat.emit()
                return self._reply(200, {"ok": True})
            if menu is not None:
                face.menu_command.emit(menu)
                return self._reply(200, {"ok": True})
            if voice_toggle:
                face.voice_toggle.emit()
                return self._reply(200, {"ok": True})
            if voice:
                face.offer_voice.emit()
                return self._reply(200, {"ok": True})
            if text is None:
                chat = face.link.chat()
                bubble = getattr(face, "bubble", None)
                return self._reply(200, {**chat, "active": face.link.active(), "note": face.link.note(),
                                         "bubble": getattr(bubble, "full_text", ""),
                                         "voice_setup": bool(getattr(face, "_voice_setup", False))})
            files, error = _store_images(images)
            if error:
                return self._reply(400, {"ok": False, "error": error})
            # Steer into a running turn instead of rejecting it; a link without steer
            # (and steer itself, when idle) falls back to a plain send.
            message = attachments.message_with(text, files)
            if hasattr(face.link, "steer"):
                ok, error = face.link.steer(message, wake=wake)
            else:
                try:
                    ok, error = face.link.send(message, wake=wake)
                except TypeError:  # a link whose send takes no wake flag
                    ok, error = face.link.send(message)
            self._reply(200 if ok else 409, {"ok": ok, "error": error})

        def do_GET(self):
            self._handle(self.path.removeprefix("/").strip(), None)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            decision = ({"id": str(body["id"]), "accept": bool(body["accept"]), "by": str(body["by"])}
                        if "accept" in body else None)
            # `bot` may ride in the path (voice-toggle) rather than the body.
            self._handle(str(body.get("bot") or self.path.removeprefix("/").strip()), str(body.get("text") or ""), decision, bool(body.get("interrupt")),
                         bool(body.get("reset")), bool(body.get("wake")), body.get("images") or body.get("files"),
                         body.get("menu"), bool(body.get("voice")), bool(body.get("voice_toggle")))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fd = os.open(INFO, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"port": server.server_address[1], "token": token}, fh)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def try_call(path: str, body: dict | None = None) -> dict | None:
    """The widget's answer, or None when it is not there. Never exits the process."""
    try:
        return _call(path, body)
    except SystemExit:
        return None


def _call(path: str, body: dict | None = None) -> dict:
    try:
        with open(INFO) as fh:
            info = json.load(fh)
        request = urllib.request.Request(f"http://127.0.0.1:{info['port']}/{path}",
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": f"Bearer {info['token']}"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        return json.load(error)
    except (OSError, ValueError):
        sys.exit('The widget is not running, or remote control is off: set "remote_control": true in widget.json and restart it.')


def main(args: list) -> None:
    """bots | read BOT | ask BOT TEXT: the answer of `ask` is printed once the bot is done."""
    command, rest = (args or ["bots"])[0], (args or ["bots"])[1:]
    if command == "bots":
        print("\n".join(_call("")["bots"]))
    elif command == "read" and len(rest) == 1:
        print(json.dumps(_call(rest[0]), indent=2, ensure_ascii=False))
    elif command == "reply" and len(rest) >= 2:
        from botwidget import gbot_reply
        error = gbot_reply.deliver_reply(rest[0], " ".join(rest[1:]))
        if error:
            sys.exit(error)
        print("ok")
    elif command in ("ask", "wake") and len(rest) == 2:
        from botwidget import gbot_reply
        bot, text = rest
        claimed = gbot_reply.claim_prefix(text)
        correlation = ""
        if isinstance(claimed, str):
            sys.exit(claimed)
        if claimed is not None:
            bot, text, correlation = claimed
        before = len(_call(bot).get("messages", []))
        sent = _call("send", {"bot": bot, "text": text, **({"wake": True} if command == "wake" else {})})
        if not sent.get("ok"):
            sys.exit(sent.get("error") or "not sent")
        if correlation:
            gbot_reply.drop(correlation)
        deadline = time.monotonic() + ASK_WAIT_S
        while time.monotonic() < deadline:
            time.sleep(1)
            chat = _call(bot)
            if chat["approvals"] or not chat["active"]:
                break
        for message in chat["messages"][before + 1:]:
            print(message["text"])
        for approval in chat["approvals"]:
            print(f"[waiting for approval: {approval['reason']} -- botwidget approve|decline {bot} {approval['requestId']} --as NAME]")
        if chat.get("failed") or chat.get("note"):
            print(f"[{chat.get('failed') or chat['note']}]", file=sys.stderr)
        if chat.get("resend"):
            print(f"[kept for resend: {chat['resend']}]", file=sys.stderr)
    elif command in ("approve", "decline") and len(rest) == 4 and rest[2] == "--as":
        bot, request_id, _, by = rest
        done = _call("decide", {"bot": bot, "id": request_id, "accept": command == "approve", "by": by})
        print("ok" if done.get("ok") else done.get("error", "failed"))
    elif command == "interrupt" and len(rest) == 1:
        done = _call("interrupt", {"bot": rest[0], "interrupt": True})
        print("ok" if done.get("ok") else done.get("error", "failed"))
    elif command == "reset" and len(rest) == 1:
        done = _call("reset", {"bot": rest[0], "reset": True})
        print("ok" if done.get("ok") else done.get("error", "failed"))
    elif command == "menu" and len(rest) == 2:
        done = _call("menu", {"bot": rest[0], "menu": rest[1]})
        print("ok" if done.get("ok") else done.get("error", "failed"))
    elif command == "voice" and len(rest) == 1:
        done = _call("voice", {"bot": rest[0], "voice": True})
        print("ok" if done.get("ok") else done.get("error", "failed"))
    elif command == "voice-toggle":
        faces = _call("")["faces"]
        if not faces:
            print("no running bot", file=sys.stderr)
            return
        done = _call(faces[0]["id"], {"voice_toggle": True})
        print("ok" if done.get("ok") else done.get("error", "failed"))
    else:
        sys.exit("usage: botwidget bots | read BOT | ask BOT TEXT | wake BOT TEXT | reply ID TEXT | "
                 "approve|decline BOT REQUEST_ID --as NAME | interrupt BOT | reset BOT | menu BOT COMMAND | voice BOT | voice-toggle")
