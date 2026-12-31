import fcntl
import json
from contextlib import contextmanager
from pathlib import Path

STATE = Path.home() / ".local/state/meeting-bot"
MAIN = STATE / "main.json"
TOPICS = STATE / "topics.json"
FILES = Path.home() / ".cache/telegram-sessions/files"


def load(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def save(path: Path, data: dict) -> None:
    fresh = path.with_suffix(".new")
    fresh.write_text(json.dumps(data, indent=1))
    fresh.replace(path)


@contextmanager
def locked(name: str):
    # a file lock, because delegate.py and the hooks change the same state from their own processes
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / f"{name}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def store(topic: str | None, **fields) -> dict:
    with locked("state"):
        if topic is None:
            path, data = MAIN, load(MAIN) | fields
            result = data
        else:
            path, data = TOPICS, load(TOPICS)
            data[topic] = result = data.get(topic, {}) | fields
        save(path, data)
    return result


def conversation(topic: str | None) -> dict:
    return load(MAIN) if topic is None else load(TOPICS)[topic]
