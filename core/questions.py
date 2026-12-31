import html
import json
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from core.ports import Buttons, Chat, MessageId
from core.state import STATE, locked


def ask_socket(topic: str | None) -> Path:
    return STATE / f"ask-{topic or 'main'}.sock"


def tell_question(topic: str | None, **event) -> dict | None:
    # the process that asks listens here as long as its question is open
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10)
        try:
            s.connect(str(ask_socket(topic)))
            s.sendall(json.dumps(event).encode() + b"\n")
            return json.loads(s.makefile().readline() or "null")
        except OSError:
            return None


@contextmanager
def open_question(topic: str | None) -> Iterator[socket.socket]:
    path = ask_socket(topic)
    with locked(path.stem), socket.socket(socket.AF_UNIX) as server:
        path.unlink(missing_ok=True)
        server.bind(str(path))
        server.listen()
        try:
            yield server
        finally:
            path.unlink()


def events(server: socket.socket, message_id: MessageId) -> Iterator[dict]:
    while True:
        conn, _ = server.accept()
        with conn:
            event = json.loads(conn.makefile().readline())
            current = "text" in event or event.get("message_id") == message_id
            conn.sendall(json.dumps({"current": current}).encode() + b"\n")
        if current:
            yield event


def buttons(topic: str | None, labels: list[str], ticked: set[int], multi: bool) -> Buttons:
    rows = [[(f"☑ {label}" if i in ticked else label, f"ask:{topic or 'main'}:{i}")] for i, label in enumerate(labels)]
    if multi and ticked:
        rows.append([("Done", f"ask:{topic or 'main'}:done")])
    return rows


def ask(chat: Chat, server: socket.socket, topic: str | None, body: str, labels: list[str], multi: bool = False) -> tuple[list[str], str | None]:
    ticked, typed = set(), None
    message_id = chat.send(body, topic, buttons(topic, labels, ticked, multi))
    outcome = "Closed without an answer from here."
    try:
        for event in events(server, message_id):
            if "text" in event:
                typed = event["text"]
                break
            if event["tap"] == "done":
                break
            ticked ^= {int(event["tap"])}
            if not multi:
                break
            chat.edit(message_id, body, topic, buttons(topic, labels, ticked, multi))
        picked = [labels[i] for i in sorted(ticked)]
        outcome = "✅ " + ", ".join([*picked, *([typed] if typed else [])])
        return picked, typed
    finally:
        chat.edit(message_id, f"{body}\n\n<b>{html.escape(outcome[:500])}</b>", topic)
