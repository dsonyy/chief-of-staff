import html
import logging
import threading
import time

from core import prompts
from core.ports import Agent, AgentError, Chat, Message, TopicChat
from core.questions import tell_question
from core.state import conversation, locked, store

log = logging.getLogger("cos")
STOP_TRIES = 5


class Desk:
    """The conversations: one main conversation shared by all chats, and topics, which live on one of them."""

    def __init__(self, topics: TopicChat, others: list[Chat], agent: Agent):
        self.topics = topics
        self.chats = {chat.name: chat for chat in (topics, *others)}
        self.agent = agent

    def chat(self, topic: str | None) -> Chat:
        if topic is not None:
            return self.topics
        return self.chats.get(conversation(None).get("chat"), self.topics)

    def notify(self, text: str, topic: str | None = None, **params) -> None:
        message_id = self.chat(topic).send(f"<i>{html.escape(text)}</i>", topic, **params)
        log.info(f"notice sent: {message_id} {text}")

    def start(self, topic: str | None, session: dict, prompt: str | None = None) -> dict | None:
        env = {} if topic is None else self.topics.topic_env(topic)
        try:
            return store(topic, **self.agent.start(session, topic, env, prompts.system(), prompt))
        except AgentError as e:
            self.notify(str(e), topic)
            return None

    def live(self, topic: str | None, prompt: str | None = None, quiet: bool = False) -> dict | None:
        session = conversation(topic)
        if self.agent.alive(session):
            if prompt:
                self.agent.write(session, prompt)
            return session
        if session.get("session_id") and not quiet:
            self.notify("Session not live, resuming it.", topic)
        return self.start(topic, session, prompt)

    def deliver(self, chat: Chat, msg: Message, prompt: str, typed: str | None) -> None:
        with locked("start"):
            if not typed or not tell_question(msg.topic, text=typed):
                if self.agent.status(conversation(msg.topic)) == "waiting":
                    self.notify("The session waits for an answer in its terminal, so I did not type this in. /stop cancels the question.", msg.topic)
                    return
                if not self.live(msg.topic, prompt):
                    return
        chat.seen(msg.id, msg.topic)

    def prompt_main(self, text: str) -> None:
        with locked("start"):
            if not self.live(None, text, quiet=True):
                return
        store(None, last_message=time.time(), compacted=False)

    def stop(self, topic: str | None) -> None:
        session = conversation(topic)
        if self.agent.status(session) not in ("busy", "waiting"):
            self.notify("Nothing is running.", topic)
            return
        for _ in range(STOP_TRIES):
            # a message queued during the stopped turn starts the next one, so one interrupt may not be enough
            self.agent.interrupt(session)
            for _ in range(6):
                time.sleep(0.5)
                if self.agent.status(session) not in ("busy", "waiting"):
                    self.notify("Stopped.", topic)
                    return
        self.notify("Could not stop it, it is still running.", topic)

    def new_topic(self, name: str) -> str:
        topic = self.topics.create_topic(name)
        store(topic, name=name, last_activity=time.time(), closed=False)
        threading.Thread(target=self.start_topic, args=(topic,)).start()
        return topic

    def start_topic(self, topic: str) -> None:
        with locked("start"):
            session = self.live(topic)
        if session:
            self.notify(f"Session started in {self.agent.place(session)}.", topic)

    def delegate(self, name: str, brief: str) -> tuple[str, bool]:
        topic = self.topics.create_topic(name)
        store(topic, name=name, last_activity=time.time(), closed=False, delegated=True)
        self.topics.send_quote(brief, topic)
        with locked("start"):
            session = self.start(topic, {}, prompts.from_user(self.topics.name, brief))
        for _ in range(30):
            if session and self.agent.prompted(session):
                return topic, True
            time.sleep(1)
        return topic, False
