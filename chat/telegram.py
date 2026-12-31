import html
import json
import logging
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from core.ports import Buttons, Message, Tap
from core.prompts import SUDO_BROKER
from core.state import FILES

API = "https://api.telegram.org"
MAX_DOWNLOAD = 20 * 1024 * 1024
MAX_UPLOAD = 50 * 1024 * 1024
PHOTO_SIDE = 1280
BROKER_SOCKET = "/run/sudo-broker/socket"

log = logging.getLogger("cos")

# IPv6 routes to Telegram intermittently blackhole on this network and urllib waits out the whole timeout
_getaddrinfo = socket.getaddrinfo
socket.getaddrinfo = lambda host, port, family=0, *args, **kwargs: _getaddrinfo(host, port, socket.AF_INET, *args, **kwargs)


def survives_as_photo(data: bytes) -> bool:
    # Telegram turns photos into JPEGs of at most 1280 px; an embedded thumbnail has its own, smaller frame header
    frames = re.findall(rb"\xff[\xc0-\xc2]\x00\x11\x08(..)(..)", data, re.S) if data.startswith(b"\xff\xd8") else []
    sides = [int.from_bytes(side, "big") for frame in frames for side in frame]
    return bool(sides) and max(sides) <= PHOTO_SIDE


def chunks(text: str) -> list[str]:
    parts = []
    while text:
        # Telegram counts UTF-16 units
        part = text.encode("utf-16-le")[:8000].decode("utf-16-le", "ignore")
        if part != text and "\n" in part.strip("\n"):
            part = part[:part.rindex("\n")]
        parts.append(part)
        text = text[len(part):].strip("\n")
    return parts


def find_file(msg: dict) -> tuple[str, dict] | None:
    if "photo" in msg:
        return "image", msg["photo"][-1]
    for kind in ("voice", "audio", "video", "video_note", "document"):
        if kind in msg:
            is_image = msg[kind].get("mime_type", "").startswith("image/")
            return "image" if is_image else kind.replace("document", "file"), msg[kind]
    return None


def markup(buttons: Buttons) -> dict:
    if not buttons:
        return {}
    return {"reply_markup": json.dumps({"inline_keyboard": [[{"text": text, "callback_data": data} for text, data in row] for row in buttons]})}


class Telegram:
    name = "Telegram"
    GENERAL = "general"

    def __init__(self, token: str, user_id: int, group_id: int):
        self.token = token
        self.user_id = user_id
        self.group_id = group_id

    def api(self, method: str, **params):
        return self.request(method, urllib.parse.urlencode(params).encode())

    def request(self, method: str, body: bytes, timeout: int = 90, **headers):
        for attempt in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(f"{API}/bot{self.token}/{method}", body, headers), timeout=timeout) as resp:
                    return json.load(resp)["result"]
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, ConnectionError) as e:
                if attempt == 2:
                    raise
                log.info(f"{method} retried after {e}")
                time.sleep(2)

    def place(self, topic: str | None) -> dict:
        if topic is None:
            return {"chat_id": self.user_id}
        return {"chat_id": self.group_id} | ({} if topic == self.GENERAL else {"message_thread_id": topic})

    def send(self, text: str, topic: str | None = None, buttons: Buttons = [], expect_reply: bool = False) -> int:
        extra = {"reply_markup": json.dumps({"force_reply": True})} if expect_reply else markup(buttons)
        preview = json.dumps({"is_disabled": True})
        return self.api("sendMessage", **self.place(topic), text=text, parse_mode="HTML", link_preview_options=preview, **extra)["message_id"]

    def send_quote(self, text: str, topic: str) -> None:
        for part in chunks(text):
            self.send(f"<blockquote expandable>{html.escape(part)}</blockquote>", topic)

    def edit(self, message_id: int, text: str, topic: str | None = None, buttons: Buttons = []) -> None:
        self.api("editMessageText", chat_id=self.place(topic)["chat_id"], message_id=message_id, text=text, parse_mode="HTML", **markup(buttons))

    def send_file(self, name: str, data: bytes, caption: str = "", topic: str | None = None) -> int:
        if len(data) > MAX_UPLOAD:
            raise ValueError(f"{name} has {len(data) / 1024 / 1024:.1f} MB, a Telegram bot can send at most 50 MB")
        kind = "photo" if survives_as_photo(data) else "document"
        boundary = os.urandom(16).hex()
        start = f"--{boundary}\r\nContent-Disposition: form-data; name="
        fields = "".join(f'{start}"{key}"\r\n\r\n{value}\r\n' for key, value in (self.place(topic) | {"caption": caption, "parse_mode": "HTML"}).items())
        head = f'{fields}{start}"{kind}"; filename="{name.replace(chr(34), "%22")}"\r\n\r\n'
        body = head.encode() + data + f"\r\n--{boundary}--\r\n".encode()
        return self.request(f"send{kind.capitalize()}", body, 600, **{"Content-Type": f"multipart/form-data; boundary={boundary}"})["message_id"]

    def seen(self, message_id: int, topic: str | None = None) -> None:
        self.api("setMessageReaction", chat_id=self.place(topic)["chat_id"], message_id=message_id, reaction=json.dumps([{"type": "emoji", "emoji": "👀"}]))

    def create_topic(self, name: str) -> str:
        return str(self.api("createForumTopic", chat_id=self.group_id, name=name)["message_thread_id"])

    def close_topic(self, topic: str) -> None:
        try:
            self.api("closeForumTopic", chat_id=self.group_id, message_thread_id=topic)
        except urllib.error.HTTPError:
            log.info(f"topic {topic} was already closed")

    def link(self, topic: str) -> str:
        return f"https://t.me/c/{str(self.group_id).removeprefix('-100')}/{topic}"

    def topic_env(self, topic: str) -> dict[str, str]:
        return {"TELEGRAM_CHAT_ID": str(self.group_id), "TELEGRAM_THREAD_ID": topic}

    def set_commands(self, main: dict[str, str], topics: dict[str, str]) -> None:
        for commands, scope in ((main, {"type": "all_private_chats"}), (topics, {"type": "chat", "chat_id": self.group_id})):
            listed = [{"command": name, "description": text} for name, text in commands.items()]
            self.api("setMyCommands", commands=json.dumps(listed), scope=json.dumps(scope))

    def updates_since(self, offset: int) -> list[dict]:
        if not SUDO_BROKER.exists():
            return self.api("getUpdates", offset=offset, timeout=60, allowed_updates=json.dumps(["message", "callback_query"]))
        # Telegram allows one poller per bot, and with the sudo broker installed that is the broker
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(90)
            s.connect(BROKER_SOCKET)
            s.sendall(json.dumps({"updates": offset}).encode() + b"\n")
            return json.loads(s.makefile().readline())

    def listen(self, on_message: Callable, on_tap: Callable) -> None:
        offset = 0
        while True:
            try:
                updates = self.updates_since(offset)
            except Exception:
                log.exception("getUpdates failed")
                time.sleep(10)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    self.receive(update, on_message, on_tap)
                except Exception as e:
                    log.exception("handling failed")
                    self.report(e)

    def report(self, error: Exception) -> None:
        try:
            self.send(f"<i>{html.escape(f'Error: {error}')}</i>")
        except Exception:
            log.exception("could not report the error")

    def receive(self, update: dict, on_message: Callable, on_tap: Callable) -> None:
        msg, query = update.get("message"), update.get("callback_query")
        log.info(f"update {update['update_id']}: {sorted(msg or update)}")
        chat = (msg or (query or {}).get("message") or {}).get("chat", {}).get("id")
        if (msg or query or {}).get("from", {}).get("id") != self.user_id or chat not in (self.user_id, self.group_id):
            return
        if query:
            on_tap(self, Tap(query["message"]["message_id"], query["data"], lambda text: self.answer(query, text)))
        else:
            on_message(self, self.message(msg))

    def message(self, msg: dict) -> Message:
        topic = None
        if msg["chat"]["id"] == self.group_id:
            topic = str(msg["message_thread_id"]) if msg.get("is_topic_message") else self.GENERAL
        message = Message(msg["message_id"], msg.get("text") or self.fetch_file(msg), msg["date"], topic)
        target = msg.get("reply_to_message")
        # every message in a topic replies to the one that created the topic
        if target and "forum_topic_created" not in target:
            found = find_file(target)
            message.quote = (msg.get("quote") or {}).get("text") or target.get("text") or target.get("caption") or (f"[{found[0]}]" if found else "")
            message.quotes_agent = target.get("from", {}).get("is_bot", False)
        return message

    def fetch_file(self, msg: dict) -> str:
        found = find_file(msg)
        if not found:
            return ""
        kind, file = found
        if file.get("file_size", 0) > MAX_DOWNLOAD:
            raise ValueError(f"the file has {file['file_size'] / 1024 / 1024:.0f} MB, the limit is 20 MB")
        default = {"image": "photo.jpg", "voice": "voice.ogg", "video": "video.mp4", "video_note": "video.mp4"}.get(kind, "")
        path = FILES / f"{file['file_unique_id']}{Path(file.get('file_name') or default).suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        file_path = self.api("getFile", file_id=file["file_id"])["file_path"]
        urllib.request.urlretrieve(f"{API}/file/bot{self.token}/{file_path}", path)
        return f"{msg.get('caption', '')} [{kind}: {path}]".strip()

    def answer(self, query: dict, text: str) -> None:
        try:
            self.api("answerCallbackQuery", callback_query_id=query["id"], text=text)
        except urllib.error.HTTPError:
            log.info("callback query expired")
