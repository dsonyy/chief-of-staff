import json
import re
import threading
import time
import urllib.parse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def wait_for(condition: Callable, seconds: float = 15):
    end = time.time() + seconds
    while time.time() < end:
        if found := condition():
            return found
        time.sleep(0.02)
    raise AssertionError("timed out")


class FakeServer:
    """An HTTP API that records the calls and answers from a table of methods."""

    def __init__(self, answers: dict):
        self.calls: list[tuple[str, dict]] = []
        self.answers = answers
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                method = urllib.parse.urlparse(self.path).path.rpartition("/")[2]
                if "json" in self.headers.get("Content-Type", ""):
                    params = json.loads(body)
                elif "multipart" in self.headers.get("Content-Type", ""):
                    params = {"multipart": body}
                else:
                    params = dict(urllib.parse.parse_qsl(body.decode(errors="replace")))
                outer.calls.append((method, params))
                answer = outer.answers.get(method, {})
                data = json.dumps(answer(params) if callable(answer) else answer).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST

            def log_message(self, *args) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def called(self, method: str) -> list[dict]:
        return [params for name, params in self.calls if name == method]


class FakeChat:
    GENERAL = "general"

    def __init__(self, name: str):
        self.name = name
        self.sent: list[tuple[str | None, str]] = []
        self.buttons: list = []
        self.edits: list[str] = []
        self.reactions: list = []

    def send(self, text, topic=None, buttons=[], expect_reply=False):
        self.sent.append((topic, re.sub(r"</?i>", "", text)))
        self.buttons.append(buttons)
        return len(self.sent)

    def edit(self, message_id, text, topic=None, buttons=[]):
        self.edits.append(text)

    def seen(self, message_id, topic=None):
        self.reactions.append((topic, message_id))

    def create_topic(self, name):
        return "77"

    def close_topic(self, topic):
        self.sent.append((topic, "closed"))

    def link(self, topic):
        return f"link/{topic}"

    def send_quote(self, text, topic):
        self.sent.append((topic, text))

    def topic_env(self, topic):
        return {"TELEGRAM_THREAD_ID": topic}


class FakeAgent:
    COMPACT = "/compact"

    def __init__(self):
        self.state = "idle"
        self.dead: set[str] = set()
        self.starts: list[tuple] = []
        self.written: list[tuple[str, str]] = []
        self.event = None
        self.known_limits: list = []
        self.used = 0

    def start(self, session, topic, env, system, prompt):
        session_id = session.get("session_id") or f"session-{topic or 'main'}"
        self.dead.discard(session_id)
        self.starts.append((topic, env, prompt))
        return {"session_id": session_id}

    def alive(self, session):
        return "session_id" in session and session["session_id"] not in self.dead

    def write(self, session, text):
        self.written.append((session["session_id"], text))

    def interrupt(self, session):
        self.state = "idle"

    def kill(self, session):
        self.dead.add(session["session_id"])

    def status(self, session):
        return self.state if self.alive(session) else None

    def prompted(self, session):
        return True

    def observe(self, session):
        return self.event

    def last_write(self, session):
        return 0

    def place(self, session):
        return "pane"

    def transcript(self, session):
        return None

    def tokens(self, session):
        return self.used

    def limits(self):
        return self.known_limits

    def explain(self, failure):
        return "limit", "limit reached", time.time() + 100
