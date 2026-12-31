import logging
import time
from datetime import datetime, timedelta

from core import prompts
from core.clock import local_time
from core.desk import Desk
from core.questions import tell_question
from core.state import MAIN, TOPICS, conversation, load, store

log = logging.getLogger("cos")
TICK = 5
MAINTAIN_EVERY = 60
COMPACT_AFTER = 55 * 60
COMPACT_TOKENS = 80_000
SWEEP_AFTER = 7 * 24 * 3600
USER_PRESENT = 10 * 60
BRIEF_HOURS = range(6, 23)
BRIEF_QUIET = 15 * 60
BRIEF_POSTPONE = 3600
BRIEF_MISSED = 10 * 60
WARN_AT = (80, 95)


def next_slot(now: float) -> float:
    day = datetime.fromtimestamp(now).replace(minute=0, second=0, microsecond=0)
    slots = (day.replace(hour=hour) + timedelta(days=d) for d in (0, 1) for hour in BRIEF_HOURS)
    return next(slot.timestamp() for slot in slots if slot.timestamp() > now)


def muted() -> dict:
    return {key: until for key, until in load(MAIN).get("muted", {}).items() if until > time.time()}


class Background:
    def __init__(self, desk: Desk):
        self.desk = desk
        self.agent = desk.agent
        self.maintained = 0.0

    def run(self) -> None:
        while True:
            # a line typed into an open question would answer it
            typing = () if self.agent.status(load(MAIN)) == "waiting" else (self.brief, self.watch)
            for job in (self.report_failures, self.warn, *typing, self.maintain):
                try:
                    job()
                except Exception:
                    log.exception(f"{job.__name__} failed")
            time.sleep(TICK)

    def brief(self) -> None:
        now, main = time.time(), load(MAIN)
        due = main.get("brief_at")
        if due and now < due:
            return
        if due and now - due < BRIEF_MISSED and now - main.get("user_wrote", 0) < BRIEF_QUIET:
            store(None, brief_at=due + BRIEF_POSTPONE)
            log.info("brief postponed, the user is writing")
            return
        store(None, brief_at=next_slot(now))
        if due and now - due < BRIEF_MISSED:
            self.desk.prompt_main(prompts.brief(main.get("brief_sent", now - 24 * 3600)))
            store(None, brief_sent=now)
            log.info("brief sent to the main session")

    def warn(self) -> None:
        for limit in self.agent.limits():
            passed = [f"{limit.key} {level}" for level in WARN_AT if limit.used >= level]
            # at 100% the failed turn tells the user
            if not passed or limit.used >= 100 or limit.resets_at < time.time() or passed[-1] in muted():
                continue
            self.desk.notify(f"Zużyte {limit.used:.0f}% limitu {limit.name}. Reset: {local_time(limit.resets_at)}.")
            store(None, muted=muted() | dict.fromkeys(passed, limit.resets_at))

    def report_failures(self) -> None:
        for topic in (None, *load(TOPICS)):
            session = conversation(topic)
            failure = session.get("failure")
            # the reset time comes a moment after the failure
            if not failure or failure["at"] == session.get("failure_seen") or time.time() - failure["at"] < TICK:
                continue
            problem, message, until = self.agent.explain(failure)
            if problem not in muted():
                try:
                    self.desk.notify(f"{message}\n\n{failure['text']}", topic)
                except Exception:
                    log.exception(f"could not report a failure in {topic}")
                store(None, muted=muted() | {problem: until})
            store(topic, failure_seen=failure["at"])
            log.info(f"turn failed in {topic or 'main'}: {failure['error']} {failure['text']}")

    def watch(self) -> None:
        for topic, record in load(TOPICS).items():
            if record["closed"] or not record.get("delegated") or not record.get("session_id"):
                continue
            event, last = self.agent.observe(record), record.get("event") or [None, None]
            if not event or event == last or event[0] == "busy" and last == ["stuck", event[1]]:
                continue
            # a question goes to the topic from its own process and a failed turn is noted by a hook, both need a moment to start
            if event[0] in ("idle", "waiting") and time.time() - event[1] / 1000 < TICK:
                continue
            if event[0] == "waiting" and tell_question(topic):
                continue
            store(topic, event=event)
            in_talk = time.time() - record.get("last_message", 0) < USER_PRESENT
            # report_failures already told the user
            failed = event[0] == "idle" and record.get("failure", {}).get("at", 0) > event[1] / 1000 - TICK
            if event[0] == "busy" or event[0] == "died" and last[0] == "idle" or event[0] == "idle" and in_talk or failed:
                continue
            news = {
                "idle": "finished its turn. Read its last answer and tell the user the result, or what it asks for.",
                "waiting": "waits for an answer or a permission in its terminal. Look at the pane, then answer it or ask the user.",
                "stuck": "is busy but has written nothing for 5 minutes. Look whether it is stuck and tell the user if it is.",
                "died": "died before it finished. Read how far it got and tell the user. A message in the topic resumes it.",
            }[event[0]]
            self.desk.prompt_main(f"cos watcher: agent \"{record['name']}\" {news} Topic: {self.desk.topics.link(topic)} {self.agent.place(record)}, transcript: {self.agent.transcript(record)}")
            log.info(f"main told about topic {topic}: {event[0]}")

    def maintain(self) -> None:
        if time.time() - self.maintained < MAINTAIN_EVERY:
            return
        self.maintained = time.time()
        main = load(MAIN)
        if main.get("last_message") and not main.get("compacted") and time.time() - main["last_message"] > COMPACT_AFTER and self.agent.status(main) != "waiting":
            store(None, compacted=True)
            tokens = self.agent.tokens(main)
            if self.agent.alive(main) and tokens > COMPACT_TOKENS:
                self.agent.write(main, self.agent.COMPACT)
                log.info(f"main session compacted at {tokens} tokens")
        for topic, record in load(TOPICS).items():
            if record["closed"] or time.time() - max(record["last_activity"], self.agent.last_write(record)) < SWEEP_AFTER:
                continue
            self.desk.topics.close_topic(topic)
            self.agent.kill(record)
            store(topic, closed=True)
            log.info(f"topic {topic} swept")
