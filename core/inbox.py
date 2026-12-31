import logging
import threading
import time
from typing import Protocol

from core import prompts
from core.desk import Desk
from core.ports import Chat, Message, Tap
from core.questions import tell_question
from core.state import MAIN, TOPICS, load, store

log = logging.getLogger("cos")


class Module(Protocol):
    """Extra commands of the main chat, and the buttons they send, by the part of the data before the colon."""

    commands: dict[str, str]
    taps: tuple[str, ...]

    def on_command(self, chat: Chat) -> None: ...
    def on_tap(self, chat: Chat, tap: Tap) -> None: ...


class Inbox:
    TOPIC_COMMANDS = {"new": "Start a session in a new topic", "stop": "Stop what the agent is doing now"}
    COMMANDS = {"new": TOPIC_COMMANDS["new"], "compact": "Compact the main session", "stop": TOPIC_COMMANDS["stop"]}

    def __init__(self, desk: Desk, modules: list[Module]):
        self.desk = desk
        self.modules = modules
        # places that were asked for a topic name: the main chat or the topics group
        self.naming: set[str | None] = set()

    def commands(self) -> dict[str, str]:
        extra = {name: text for module in self.modules for name, text in module.commands.items()}
        return extra | self.COMMANDS

    def on_message(self, chat: Chat, msg: Message) -> None:
        if msg.at >= load(MAIN).get("user_wrote", 0):
            store(None, user_wrote=msg.at, chat=chat.name)
        if not msg.text:
            return
        head, _, arg = msg.text.partition(" ")
        name = head.partition("@")[0]
        place = None if msg.topic is None else self.desk.topics.GENERAL
        if name == "/new" or place in self.naming and not name.startswith("/"):
            self.new_topic(chat, place, arg.strip() if name == "/new" else msg.text.strip())
        elif msg.topic is None:
            self.main_message(chat, msg, name)
        else:
            self.topic_message(chat, msg, name)

    def new_topic(self, chat: Chat, place: str | None, name: str) -> None:
        if not name:
            self.naming.add(place)
            chat.send("<i>Topic name?</i>", place, expect_reply=True)
            return
        self.naming.discard(place)
        topic = self.desk.new_topic(name)
        if place is None:
            self.desk.notify(f"Topic {name}: {self.desk.topics.link(topic)}")

    def main_message(self, chat: Chat, msg: Message, name: str) -> None:
        module = next((m for m in self.modules if name.removeprefix("/") in m.commands and name.startswith("/")), None)
        if module:
            module.on_command(chat)
            return
        if name == "/compact":
            self.deliver(chat, msg, self.desk.agent.COMPACT)
            return
        if name == "/stop":
            threading.Thread(target=self.desk.stop, args=(None,)).start()
            return
        main = store(None, last_message=time.time(), compacted=False)
        topics = load(TOPICS)
        owner = next((t for t in topics if topics[t].get("session_id") == main.get("session_id")), None)
        if owner:
            self.desk.notify(f"This session lives in topic {topics[owner]['name']}: {self.desk.topics.link(owner)}")
            return
        self.deliver(chat, msg, self.prompt(chat, msg), msg.text)

    def topic_message(self, chat: Chat, msg: Message, name: str) -> None:
        if msg.topic not in load(TOPICS):
            chat.send("<i>Start a topic with /new &lt;name&gt;.</i>", msg.topic)
            return
        store(msg.topic, last_activity=time.time(), last_message=time.time(), closed=False)
        if name == "/stop":
            threading.Thread(target=self.desk.stop, args=(msg.topic,)).start()
            return
        self.deliver(chat, msg, self.prompt(chat, msg), msg.text)

    def prompt(self, chat: Chat, msg: Message) -> str:
        return prompts.from_user(chat.name, msg.text, msg.quote, msg.quotes_agent)

    def deliver(self, chat: Chat, msg: Message, prompt: str, typed: str | None = None) -> None:
        threading.Thread(target=self.desk.deliver, args=(chat, msg, prompt, typed)).start()

    def on_tap(self, chat: Chat, tap: Tap) -> None:
        store(None, chat=chat.name)
        kind, _, rest = tap.data.partition(":")
        if kind == "ask":
            topic, choice = rest.split(":")
            # the main conversation is "main" in button data, and the socket has the same name
            told = tell_question(topic, tap=choice, message_id=tap.message_id)
            tap.answer("" if told and told["current"] else "This question is already closed.")
            return
        tap.answer("")
        module = next((m for m in self.modules if kind in m.taps), None)
        if module:
            module.on_tap(chat, tap)
