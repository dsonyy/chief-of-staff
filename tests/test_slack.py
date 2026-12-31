import base64
import hashlib
import json
import socket
import threading
import time
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

from chat import slack
from tests.fakes import FakeServer, wait_for


class FakeSocketMode:
    """The server side of a WebSocket, just enough for one Slack connection at a time."""

    def __init__(self):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.url = f"ws://127.0.0.1:{self.server.getsockname()[1]}/link"
        self.connections: list[socket.socket] = []
        self.received = b""
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            request = conn.recv(4096).decode()
            key = next(line.split(": ")[1] for line in request.split("\r\n") if line.lower().startswith("sec-websocket-key"))
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            conn.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode())
            self.connections.append(conn)
            threading.Thread(target=self.read, args=(conn,), daemon=True).start()

    def read(self, conn: socket.socket) -> None:
        try:
            while frame := self.frame(conn):
                opcode, data = frame
                if opcode == 9:
                    conn.sendall(b"\x8a" + bytes([len(data)]) + data)
                self.received += data
        except OSError:
            pass

    @staticmethod
    def frame(conn: socket.socket) -> tuple[int, bytes] | None:
        head = conn.recv(2, socket.MSG_WAITALL)
        if len(head) < 2:
            return None
        size = head[1] & 127
        if size == 126:
            size = int.from_bytes(conn.recv(2, socket.MSG_WAITALL))
        mask = conn.recv(4, socket.MSG_WAITALL)
        data = conn.recv(size, socket.MSG_WAITALL) if size else b""
        return head[0] & 15, bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))

    def push(self, kind: str, payload: dict, envelope: str) -> None:
        data = json.dumps({"type": kind, "envelope_id": envelope, "payload": payload}).encode()
        self.connections[-1].sendall(b"\x81" + (bytes([len(data)]) if len(data) < 126 else b"\x7e" + len(data).to_bytes(2)) + data)


def event(**fields) -> dict:
    return {"event": {"type": "message", "channel_type": "im", "channel": "D1", "user": "U1", "ts": "100.5"} | fields}


class SlackTest(unittest.TestCase):
    def setUp(self):
        self.ws = FakeSocketMode()
        self.addCleanup(self.ws.server.close)
        self.server = FakeServer({
            "apps.connections.open": lambda _: {"ok": True, "url": self.ws.url},
            "conversations.open": {"ok": True, "channel": {"id": "D1"}},
            "chat.postMessage": {"ok": True, "ts": "200.1"},
            "chat.update": {"ok": True},
            "reactions.add": {"ok": True},
            "conversations.replies": {"ok": True, "messages": [{"text": "before &amp; after", "bot_id": "B1"}]},
            "files.getUploadURLExternal": lambda _: {"ok": True, "upload_url": f"{self.server.url}/upload", "file_id": "F1"},
            "files.completeUploadExternal": {"ok": True, "files": [{"id": "F1"}]},
        })
        self.addCleanup(self.server.http.server_close)
        self.addCleanup(self.server.http.shutdown)
        self.chat = slack.Slack("xoxb-test", "xapp-test", "U1")
        self.chat.client.base_url = f"{self.server.url}/"
        self.messages, self.taps = [], []

    def receive(self, kind: str, payload: dict) -> None:
        request = mock.Mock(type=kind, payload=payload, envelope_id="E1")
        self.chat.receive(mock.Mock(), request, lambda chat, msg: self.messages.append(msg), lambda chat, tap: self.taps.append(tap))

    def test_formatting(self):
        for source, expected in {
            "<b>bold</b> and <i>it</i>, 1 &lt; 2 &amp; 3": "*bold* and _it_, 1 &lt; 2 &amp; 3",
            '<a href="https://x.com/a?b=1&amp;c=2">here</a>': "<https://x.com/a?b=1&c=2|here>",
            "<i>first\n\nTopic: https://t.me/c/1/2</i>": "_first_\n\n_Topic: <https://t.me/c/1/2>_",
            "<pre>a &lt; b\n<code>c</code></pre>": "```a &lt; b\nc```",
            "<blockquote expandable>one\n<b>two</b></blockquote>": ">one\n>*two*",
            "see https://x.com/a.": "see <https://x.com/a>.",
        }.items():
            self.assertEqual(slack.mrkdwn(source), expected)
        self.assertEqual(slack.plain("a &lt; b <https://x.com|x.com> <https://y.com|docs> <@U2>"), "a < b https://x.com docs (https://y.com) @U2")

    def test_long_question_fits_the_blocks(self):
        text = slack.mrkdwn("<b>Allow?</b>\n<pre>" + "command\n" * 700 + "</pre>")
        *texts, actions = slack.blocks(text, [[("Always allow " + "x" * 100, "ask:main:1")]])
        self.assertTrue(all(len(block["text"]["text"]) <= 3000 and block["text"]["text"].count("```") % 2 == 0 for block in texts))
        self.assertEqual(sum(block["text"]["text"].count("command") for block in texts), 700)
        self.assertEqual(len(actions["elements"][0]["text"]["text"]), 75)

    def test_sending(self):
        self.assertEqual(self.chat.send("<b>Which?</b>", buttons=[[("a", "ask:main:0")], [("b", "ask:main:1")]]), "200.1")
        self.chat.edit("200.1", "done")
        self.chat.seen("100.5")
        self.chat.seen(None)
        self.assertEqual(self.chat.send_file("a.txt", b"text", "<b>caption</b>"), "F1")
        sent, edited = self.server.called("chat.postMessage")[0], self.server.called("chat.update")[0]
        self.assertEqual((sent["channel"], sent["text"], [block["type"] for block in sent["blocks"]]), ("D1", "*Which?*", ["section", "actions", "actions"]))
        self.assertEqual((edited["ts"], edited["blocks"]), ("200.1", []))
        self.assertEqual(len(self.server.called("reactions.add")), 1)
        self.assertEqual(self.server.called("files.completeUploadExternal")[0]["initial_comment"], "*caption*")
        self.assertEqual(len(self.server.called("conversations.open")), 1)

    def test_only_messages_of_the_user_in_the_direct_chat_count(self):
        for fields in ({"text": "hi"}, {"text": "hi"}, {"user": "U2", "ts": "101.1"}, {"channel_type": "channel", "ts": "101.2"},
                       {"subtype": "message_changed", "ts": "101.3"}, {"text": "reply", "ts": "102.1", "thread_ts": "99.1"}):
            self.receive("events_api", event(**fields))
        self.receive("slash_commands", {"user_id": "U2", "command": "/stop", "text": ""})
        self.receive("slash_commands", {"user_id": "U1", "command": "/new", "text": "garden"})
        self.assertEqual([(m.id, m.text, m.quote, m.quotes_agent) for m in self.messages],
                         [("100.5", "hi", "", False), ("102.1", "reply", "before & after", True), (None, "/new garden", "", False)])

    def test_tap(self):
        for user in ("U2", "U1"):
            self.receive("interactive", {"type": "block_actions", "user": {"id": user}, "message": {"ts": "200.1"}, "actions": [{"value": "ask:main:0"}]})
        self.assertEqual([(tap.message_id, tap.data) for tap in self.taps], [("200.1", "ask:main:0")])

    def test_files(self):
        shared = {"id": "F9", "name": "a.png", "mimetype": "image/png", "url_private_download": "https://files.slack.com/a.png"}
        with mock.patch.object(slack.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"png"
            self.receive("events_api", event(subtype="file_share", text="look", files=[shared]))
        self.assertRegex(self.messages[0].text, r"^look \[image: .*/F9\.png\]$")
        self.assertEqual(Path(self.messages[0].text.split(": ")[1][:-1]).read_bytes(), b"png")
        self.receive("events_api", event(ts="103.1", files=[shared | {"url_private_download": "https://files.slack.com.example.com/a.png"}]))
        self.assertEqual(len(self.messages), 1)
        self.assertIn("is not stored on Slack", self.server.called("chat.postMessage")[0]["text"])

    def test_connection_comes_back(self):
        for name, value in ((slack.time, "sleep"), lambda seconds, nap=time.sleep: nap(min(seconds, 0.05))), ((slack, "SocketModeClient"), partial(slack.SocketModeClient, ping_interval=0.2)):
            patch = mock.patch.object(*name, value)
            patch.start()
            self.addCleanup(patch.stop)
        threading.Thread(target=self.chat.listen, args=(lambda chat, msg: self.messages.append(msg.text), None), daemon=True).start()
        wait_for(lambda: self.ws.connections)
        self.ws.push("events_api", event(text="one"), "E1")
        wait_for(lambda: self.messages == ["one"])
        wait_for(lambda: b'"envelope_id": "E1"' in self.ws.received)
        self.server.answers["apps.connections.open"] = {"ok": False, "error": "internal_error"}
        opened = len(self.server.called("apps.connections.open"))
        self.ws.connections[-1].shutdown(socket.SHUT_RDWR)
        wait_for(lambda: len(self.server.called("apps.connections.open")) > opened + 2)
        connections = len(self.ws.connections)
        self.server.answers["apps.connections.open"] = {"ok": True, "url": self.ws.url}
        wait_for(lambda: len(self.ws.connections) > connections)
        time.sleep(0.3)
        self.ws.push("events_api", event(text="two", ts="104.1"), "E2")
        wait_for(lambda: self.messages == ["one", "two"])
