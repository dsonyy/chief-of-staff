"""What core needs from a chat platform and from an agent. Text is HTML with the tags Telegram allows."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Protocol

type MessageId = int | str
type Buttons = list[list[tuple[str, str]]]


@dataclass
class Message:
    id: MessageId | None
    text: str
    at: float
    # None is the direct chat with the user
    topic: str | None = None
    quote: str = ""
    quotes_agent: bool = False


@dataclass
class Tap:
    message_id: MessageId
    data: str
    answer: Callable[[str], None]


class Limit(NamedTuple):
    key: str
    name: str
    used: float
    resets_at: float


class AgentError(Exception):
    pass


class Chat(Protocol):
    name: str

    def send(self, text: str, topic: str | None = None, buttons: Buttons = [], expect_reply: bool = False) -> MessageId: ...
    def edit(self, message_id: MessageId, text: str, topic: str | None = None, buttons: Buttons = []) -> None: ...
    def send_file(self, name: str, data: bytes, caption: str = "", topic: str | None = None) -> MessageId: ...
    def seen(self, message_id: MessageId, topic: str | None = None) -> None: ...
    def listen(self, on_message: Callable[["Chat", Message], None], on_tap: Callable[["Chat", Tap], None]) -> None: ...


class TopicChat(Chat, Protocol):
    GENERAL: str

    def create_topic(self, name: str) -> str: ...
    def close_topic(self, topic: str) -> None: ...
    def link(self, topic: str) -> str: ...
    def send_quote(self, text: str, topic: str) -> None: ...
    def topic_env(self, topic: str) -> dict[str, str]: ...


class Agent(Protocol):
    """A session is the conversation record from the state, with the fields that start() returned."""

    COMPACT: str

    def start(self, session: dict, topic: str | None, env: dict[str, str], system: str, prompt: str | None) -> dict: ...
    def alive(self, session: dict) -> bool: ...
    def write(self, session: dict, text: str) -> None: ...
    def interrupt(self, session: dict) -> None: ...
    def kill(self, session: dict) -> None: ...
    def status(self, session: dict) -> str | None: ...
    def prompted(self, session: dict) -> bool: ...
    def observe(self, session: dict) -> list | None:
        """The state and a mark that changes with every new event, for idle and waiting the time in milliseconds."""

    def last_write(self, session: dict) -> float: ...
    def place(self, session: dict) -> str: ...
    def transcript(self, session: dict) -> Path | None: ...
    def tokens(self, session: dict) -> int: ...
    def limits(self) -> list[Limit]: ...
    def explain(self, failure: dict) -> tuple[str, str, float]: ...
