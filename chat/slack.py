import html
import logging
import re
import time
import urllib.parse
import urllib.request
from collections import deque
from collections.abc import Callable
from functools import cached_property
from html.parser import HTMLParser
from pathlib import Path

from slack_sdk import WebClient
from slack_sdk.socket_mode.builtin import SocketModeClient
from slack_sdk.socket_mode.request import SocketModeRequest

from core.ports import Buttons, Message, Tap
from core.state import FILES

SECTION_LIMIT = 3000
LABEL_LIMIT = 75
FILE_HOST = "files.slack.com"
MARKS = {"b": "*", "strong": "*", "i": "_", "em": "_", "s": "~", "del": "~", "code": "`"}

log = logging.getLogger("cos")


class Mrkdwn(HTMLParser):
    def __init__(self):
        super().__init__()
        self.open: list[tuple[str, str]] = []
        self.parts = [""]

    def inside(self, *tags: str) -> bool:
        return any(tag in tags for tag, _ in self.open)

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in (*MARKS, "a", "pre", "blockquote") and not self.inside("pre"):
            self.open.append((tag, dict(attrs).get("href") or ""))
            self.parts.append("")

    def handle_endtag(self, tag: str) -> None:
        if not self.open or self.open[-1][0] != tag:
            return
        _, href = self.open.pop()
        text = self.parts.pop()
        if tag == "pre":
            text = f"```{text}```"
        elif tag == "a":
            text = f"<{href}|{text}>"
        elif tag == "blockquote":
            text = "\n".join(f">{line}" for line in text.split("\n"))
        else:
            # Slack does not carry a style over a line break
            text = re.sub(r"\S.*\S|\S", lambda line: MARKS[tag] + line[0] + MARKS[tag], text)
        self.parts[-1] += text

    def handle_data(self, data: str) -> None:
        text = html.escape(data, quote=False)
        if not self.inside("a", "code", "pre"):
            # marked, so that a style mark after a link does not become a part of it
            text = re.sub(r"https?://[^\s<>]*[^\s<>.,;:!?)]", r"<\g<0>>", text)
        self.parts[-1] += text


def mrkdwn(text: str) -> str:
    parser = Mrkdwn()
    parser.feed(text)
    parser.close()
    return "".join(parser.parts)


def plain(text: str) -> str:
    def link(match: re.Match) -> str:
        url, _, label = match[1].partition("|")
        return url if label in url else f"{label} ({url})"
    return html.unescape(re.sub(r"<([^>]+)>", link, text))


def sections(text: str) -> list[str]:
    parts = []
    while len(text) > SECTION_LIMIT:
        room = SECTION_LIMIT - 3
        cut = text.rfind("\n", 1, room)
        part, text = (text[:cut], text[cut + 1:]) if cut > 0 else (text[:room], text[room:])
        if part.count("```") % 2:
            part, text = part + "```", "```" + text
        parts.append(part)
    return [*parts, text]


def blocks(text: str, buttons: Buttons) -> list[dict]:
    if not buttons:
        return []
    texts = [{"type": "section", "text": {"type": "mrkdwn", "text": part}} for part in sections(text)]
    rows = [{"type": "actions", "elements": [
        {"type": "button", "action_id": data, "value": data, "text": {"type": "plain_text", "text": label if len(label) <= LABEL_LIMIT else label[:LABEL_LIMIT - 1] + "…"}}
        for label, data in row]} for row in buttons]
    return texts + rows


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # a redirect would carry the token to another host
    def redirect_request(self, *args) -> None:
        return None


class Slack:
    name = "Slack"

    def __init__(self, bot_token: str, app_token: str, user_id: str):
        self.client = WebClient(bot_token)
        self.app_token = app_token
        self.user_id = user_id
        self.handled: deque[str] = deque(maxlen=100)

    @cached_property
    def channel(self) -> str:
        return self.client.conversations_open(users=self.user_id)["channel"]["id"]

    def send(self, text: str, topic: str | None = None, buttons: Buttons = [], expect_reply: bool = False) -> str:
        text = mrkdwn(text)
        return self.client.chat_postMessage(channel=self.channel, text=text, blocks=blocks(text, buttons), unfurl_links=False, unfurl_media=False)["ts"]

    def edit(self, message_id: str, text: str, topic: str | None = None, buttons: Buttons = []) -> None:
        text = mrkdwn(text)
        self.client.chat_update(channel=self.channel, ts=message_id, text=text, blocks=blocks(text, buttons))

    def send_file(self, name: str, data: bytes, caption: str = "", topic: str | None = None) -> str:
        sent = self.client.files_upload_v2(filename=name, title=name, content=data, channel=self.channel, initial_comment=mrkdwn(caption) or None)
        return sent["file"]["id"]

    def seen(self, message_id: str | None, topic: str | None = None) -> None:
        # a slash command is not a message
        if message_id:
            self.client.reactions_add(channel=self.channel, timestamp=message_id, name="eyes")

    def listen(self, on_message: Callable, on_tap: Callable) -> None:
        while True:
            # one worker keeps the messages in order
            connection = SocketModeClient(self.app_token, web_client=self.client, concurrency=1)
            connection.socket_mode_request_listeners.append(lambda client, request: self.receive(client, request, on_message, on_tap))
            try:
                connection.connect()
                # the library reconnects in this thread, which dies when a new connection fails
                while connection.current_app_monitor.is_alive():
                    time.sleep(1)
            except Exception:
                log.exception("Slack connection failed")
            connection.close()
            time.sleep(10)

    def receive(self, client: SocketModeClient, request: SocketModeRequest, on_message: Callable, on_tap: Callable) -> None:
        client.send_socket_mode_response({"envelope_id": request.envelope_id})
        payload = request.payload
        try:
            if request.type == "events_api":
                self.receive_event(payload["event"], on_message)
            elif request.type == "slash_commands" and payload["user_id"] == self.user_id:
                on_message(self, Message(None, f"{payload['command']} {payload['text']}".strip(), time.time()))
            elif request.type == "interactive" and payload["type"] == "block_actions" and payload["user"]["id"] == self.user_id:
                on_tap(self, Tap(payload["message"]["ts"], payload["actions"][0]["value"], lambda text: text and self.send(f"<i>{html.escape(text)}</i>")))
        except Exception as e:
            log.exception("handling failed")
            self.report(e)

    def report(self, error: Exception) -> None:
        try:
            self.send(f"<i>{html.escape(f'Error: {error}')}</i>")
        except Exception:
            log.exception("could not report the error")

    def receive_event(self, event: dict, on_message: Callable) -> None:
        wanted = event["type"] == "message" and event.get("channel_type") == "im" and event.get("subtype") in (None, "file_share")
        # Slack sends an event again when the confirmation got lost
        if not wanted or event.get("user") != self.user_id or event["ts"] in self.handled:
            return
        self.handled.append(event["ts"])
        log.info(f"slack message {event['ts']}")
        files = [self.fetch_file(file) for file in event.get("files", [])]
        message = Message(event["ts"], " ".join([plain(event.get("text", "")), *files]).strip(), float(event["ts"]))
        if event.get("thread_ts", event["ts"]) != event["ts"]:
            target = self.client.conversations_replies(channel=event["channel"], ts=event["thread_ts"], limit=1)["messages"][0]
            message.quote = plain(target.get("text", ""))
            message.quotes_agent = bool(target.get("bot_id"))
        on_message(self, message)

    def fetch_file(self, file: dict) -> str:
        url = file.get("url_private_download", "")
        parsed = urllib.parse.urlparse(url)
        if (parsed.scheme, parsed.hostname) != ("https", FILE_HOST):
            raise ValueError(f"{file.get('name', 'the file')} is not stored on Slack")
        path = FILES / f"{file['id']}{Path(file['name']).suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.client.token}"})
        with urllib.request.build_opener(NoRedirect).open(request, timeout=600) as resp:
            path.write_bytes(resp.read())
        kind = file.get("mimetype", "").partition("/")[0]
        return f"[{kind if kind in ('image', 'audio', 'video') else 'file'}: {path}]"
