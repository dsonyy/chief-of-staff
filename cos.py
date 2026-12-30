import fcntl
import html
import json
import logging
import os
import shlex
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = int(os.environ["TELEGRAM_CHAT_ID"])
GROUP_ID = int(os.environ["TELEGRAM_GROUP_ID"])
API = f"https://api.telegram.org/bot{TOKEN}"
MAX_BYTES = 20 * 1024 * 1024
FILES = Path.home() / ".cache/telegram-sessions/files"
CLAUDE_DIR = Path.home() / ".claude"
BRAIN = Path.home() / "brain"
STATE = Path.home() / ".local/state/meeting-bot"
MAIN = STATE / "main.json"
TOPICS = STATE / "topics.json"
LIMITS = STATE / "limits.json"
BOT_WINDOW = "main:=bot"
PROMPT = "Telegram (answer there with the telegram-messaging skill): "
COMPACT_AFTER = 55 * 60
COMPACT_TOKENS = 80_000
SWEEP_AFTER = 7 * 24 * 3600
TICK = 5
STUCK_AFTER = 5 * 60
USER_PRESENT = 10 * 60
STOP_TRIES = 5
BRIEF_HOURS = range(6, 23)
QUOTE_LIMIT = 1500
BRIEF_QUIET = 15 * 60
BRIEF_POSTPONE = 3600
BRIEF_MISSED = 10 * 60
WINDOWS = {"five_hour": "5-godzinnego", "seven_day": "tygodniowego"}
WARN_AT = (80, 95)
SAME_FAILURE = 3600
LOGIN_ERRORS = ("authentication_failed", "oauth_org_not_allowed")
DISARMED = Path.home() / ".alarm"
CAMERA_LOCK = Path("/tmp/camera.lock")
BROKER_INSTALLED = Path("/etc/sudo-broker.env")
BROKER_SOCKET = "/run/sudo-broker/socket"
CHROME_INSTALLED = Path.home() / ".config/systemd/user/chrome.service"
HERE = Path(__file__).resolve().parent

log = logging.getLogger("meetings")
NAMING: set[int] = set()



# IPv6 routes to Telegram intermittently blackhole on this network and urllib waits out the whole timeout
_getaddrinfo = socket.getaddrinfo
socket.getaddrinfo = lambda host, port, family=0, *args, **kwargs: _getaddrinfo(host, port, socket.AF_INET, *args, **kwargs)

def api(method: str, **params) -> dict:
    data = urllib.parse.urlencode(params).encode()
    for attempt in range(3):
        try:
            with urllib.request.urlopen(f"{API}/{method}", data, timeout=90) as resp:
                return json.load(resp)["result"]
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, ConnectionError) as e:
            if attempt == 2:
                raise
            log.info(f"{method} retried after {e}")
            time.sleep(2)


def updates_since(offset: int) -> list[dict]:
    if not BROKER_INSTALLED.exists():
        return api("getUpdates", offset=offset, timeout=60, allowed_updates=json.dumps(["message", "callback_query"]))
    # Telegram allows one poller per bot, and with the sudo broker installed that is the broker
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(90)
        s.connect(BROKER_SOCKET)
        s.sendall(json.dumps({"updates": offset}).encode() + b"\n")
        return json.loads(s.makefile().readline())


def download(file_id: str, target: Path) -> None:
    file_path = api("getFile", file_id=file_id)["file_path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(f"https://api.telegram.org/file/bot{TOKEN}/{file_path}", target)


def reply(text: str, markup: str | None = None, **params) -> None:
    body = f"<i>{markup or html.escape(text)}</i>"
    log.info(f"reply sent: {api('sendMessage', **{'chat_id': CHAT_ID} | params, text=body, parse_mode='HTML')['message_id']} {text}")


def find_file(msg: dict) -> tuple[str, dict] | None:
    if "photo" in msg:
        return "image", msg["photo"][-1]
    for kind in ("voice", "audio", "video", "video_note", "document"):
        if kind in msg:
            is_image = msg[kind].get("mime_type", "").startswith("image/")
            return "image" if is_image else kind.replace("document", "file"), msg[kind]
    return None


def live_pane(session: dict) -> str | None:
    pane, pid = session.get("tmux_pane"), session.get("claude_pid")
    comm = Path(f"/proc/{pid}/comm")
    if not pane or not comm.exists() or comm.read_text().strip() != "claude":
        return None
    shell = subprocess.run(["tmux", "display", "-p", "-t", pane, "#{pane_pid}"], capture_output=True, text=True).stdout.strip()
    parent = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1]
    return pane if shell == parent else None


def live_sessions() -> dict:
    found = {}
    for f in (CLAUDE_DIR / "sessions").glob("*.json"):
        s = json.loads(f.read_text())
        session = {"session_id": s["sessionId"], "tmux_pane": (s.get("tmux") or "").rpartition(".")[2] or None, "claude_pid": s["pid"]}
        if s.get("kind") == "interactive" and live_pane(session):
            found[s["sessionId"]] = session
    return found


def transcript(session_id: str) -> Path | None:
    return next((CLAUDE_DIR / "projects").glob(f"*/{session_id}.jsonl"), None)


def context_tokens(session_id: str) -> int:
    usage = {}
    for line in transcript(session_id).open():
        if '"type":"assistant"' in line:
            usage = json.loads(line)["message"].get("usage") or usage
    return sum(usage.get(k, 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def load(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def save(path: Path, data: dict) -> None:
    fresh = path.with_suffix(".new")
    fresh.write_text(json.dumps(data, indent=1))
    fresh.replace(path)


@contextmanager
def locked(name: str):
    # a file lock, because delegate.py changes the same state from its own process
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / f"{name}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def store(thread: str | None, **fields) -> dict:
    with locked("state"):
        if thread is None:
            path, data = MAIN, load(MAIN) | fields
            result = data
        else:
            path, data = TOPICS, load(TOPICS)
            data[thread] = result = data.get(thread, {}) | fields
        save(path, data)
    return result


def session_of(thread: str | None) -> dict:
    return load(MAIN) if thread is None else load(TOPICS)[thread]


def place(thread: str | None) -> dict:
    return {"chat_id": CHAT_ID} if thread is None else {"chat_id": GROUP_ID, "message_thread_id": thread}


def link(thread: str) -> str:
    return f"https://t.me/c/{str(GROUP_ID).removeprefix('-100')}/{thread}"


def ask_socket(thread: str | None) -> Path:
    return STATE / f"ask-{thread or 'main'}.sock"


def tell_question(thread: str | None, **event) -> dict | None:
    # ask.py listens here as long as its question is open
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10)
        try:
            s.connect(str(ask_socket(thread)))
            s.sendall(json.dumps(event).encode() + b"\n")
            return json.loads(s.makefile().readline() or "null")
        except OSError:
            return None


def box_args() -> list[str]:
    # claude keeps only the last --append-system-prompt-file, so everything goes into one file
    prompt = (HERE / "prompt.md").read_text().replace("{cos}", str(HERE))
    if BROKER_INSTALLED.exists():
        prompt += "\n" + (HERE / "sudo.md").read_text()
    (STATE / "prompt.md").write_text(prompt)
    hook = {"type": "command", "command": shlex.quote(str(HERE / "ask.py")), "timeout": SWEEP_AFTER}
    report = {"type": "command", "command": shlex.quote(str(HERE / "report.py"))}
    settings = json.dumps({"hooks": {"PermissionRequest": [{"hooks": [hook]}], "StopFailure": [{"hooks": [report]}]}, "statusLine": report})
    args = ["--effort", "high", "--append-system-prompt-file", str(STATE / "prompt.md"), "--settings", settings]
    if CHROME_INSTALLED.exists():
        args += ["--mcp-config", str(HERE / "chrome.json")]
    return args


def accept_trust(pane: str) -> None:
    screen = subprocess.run(["tmux", "capture-pane", "-p", "-t", pane], capture_output=True, text=True).stdout
    if "Trust this folder?" in screen and str(BRAIN) in [line.strip() for line in screen.splitlines()]:
        subprocess.run(["tmux", "send-keys", "-t", pane, "Enter" if "❯ Yes" in screen else "Down"])


def start_claude(args: list[str], thread: str | None, prompt: str | None = None) -> dict | None:
    if not BRAIN.is_dir():
        reply(f"{BRAIN} does not exist, is Obsidian Sync running?", **place(thread))
        return None
    if subprocess.run(["tmux", "list-panes", "-t", BOT_WINDOW], capture_output=True).returncode == 0:
        create = ["split-window", "-d", "-t", BOT_WINDOW]
    elif subprocess.run(["tmux", "has-session", "-t", "=main"], capture_output=True).returncode == 0:
        create = ["new-window", "-d", "-t", "main:", "-n", "bot"]
    else:
        create = ["new-session", "-d", "-s", "main", "-n", "bot"]
    window = subprocess.run(["tmux", *create, "-c", str(BRAIN), "-P", "-F", "#{pane_id}"], capture_output=True, text=True)
    if window.returncode:
        reply(f"Could not open a tmux pane: {window.stderr.strip()}", **place(thread))
        return None
    subprocess.run(["tmux", "select-layout", "-t", BOT_WINDOW, "tiled"])
    pane = window.stdout.strip()
    env = [] if thread is None else [f"TELEGRAM_CHAT_ID={GROUP_ID}", f"TELEGRAM_THREAD_ID={thread}"]
    line = shlex.join(["env", *env, "claude", *args, *box_args()])
    if prompt:
        file = STATE / f"prompt-{thread or 'main'}.md"
        file.write_text(prompt)
        line += f' -- "$(cat {shlex.quote(str(file))})"'
    subprocess.run(["tmux", "send-keys", "-t", pane, line, "Enter"])
    for _ in range(30):
        time.sleep(1)
        session = next((s for s in live_sessions().values() if s["tmux_pane"] == pane), None)
        if session:
            return session
        accept_trust(pane)
    reply(f"Claude in tmux pane {pane} did not start.", **place(thread))
    return None


def live(thread: str | None, prompt: str | None = None, quiet: bool = False) -> dict | None:
    session = session_of(thread)
    if live_pane(session):
        if prompt:
            type_into(session["tmux_pane"], prompt)
        return session
    args = ["--resume", session["session_id"]] if session.get("session_id") else []
    if args and not quiet:
        reply("Session not live, resuming it.", **place(thread))
    started = start_claude(args, thread, prompt)
    return started and store(thread, **started)


def type_into(pane: str, text: str) -> None:
    typed = " ".join("".join(c for c in text if c.isprintable() or c.isspace()).split())
    subprocess.run(["tmux", "send-keys", "-t", pane, "-l", typed])
    subprocess.run(["tmux", "send-keys", "-t", pane, "Enter"])


def deliver(thread: str | None, text: str, message_id: int, typed: str | None = None) -> None:
    with locked("start"):
        if not typed or not tell_question(thread, text=typed):
            if status(session_of(thread)) == "waiting":
                reply("The session waits for an answer in its terminal, so I did not type this in. /stop cancels the question.", **place(thread))
                return
            if not live(thread, text):
                return
    api("setMessageReaction", chat_id=place(thread)["chat_id"], message_id=message_id, reaction=json.dumps([{"type": "emoji", "emoji": "👀"}]))


def stop(thread: str | None) -> None:
    session = session_of(thread)
    if status(session) not in ("busy", "waiting"):
        reply("Nothing is running.", **place(thread))
        return
    for _ in range(STOP_TRIES):
        # a message queued during the stopped turn starts the next one, so one Escape may not be enough
        subprocess.run(["tmux", "send-keys", "-t", session["tmux_pane"], "Escape"])
        for _ in range(6):
            time.sleep(0.5)
            if status(session) not in ("busy", "waiting"):
                reply("Stopped.", **place(thread))
                return
    reply("Could not stop it, it is still running.", **place(thread))


def start_topic(thread: str) -> None:
    with locked("start"):
        session = live(thread)
    if session:
        reply(f"Session started in tmux pane {session['tmux_pane']}.", **place(thread))


def new_topic(name: str, private: bool) -> None:
    chat = CHAT_ID if private else GROUP_ID
    if not name:
        NAMING.add(chat)
        reply("Topic name?", chat_id=chat, reply_markup=json.dumps({"force_reply": True}))
        return
    NAMING.discard(chat)
    thread = str(api("createForumTopic", chat_id=GROUP_ID, name=name)["message_thread_id"])
    store(thread, name=name, last_activity=time.time(), closed=False)
    if private:
        reply(f"Topic {name}: {link(thread)}")
    threading.Thread(target=start_topic, args=(thread,)).start()


def session_file(session: dict) -> dict:
    return load(CLAUDE_DIR / "sessions" / f"{session.get('claude_pid')}.json")


def status(session: dict) -> str | None:
    return session_file(session).get("status") if live_pane(session) else None


def prompt_main(text: str) -> None:
    with locked("start"):
        if not live(None, text, quiet=True):
            return
    store(None, last_message=time.time(), compacted=False)


def next_slot(now: float) -> float:
    day = datetime.fromtimestamp(now).replace(minute=0, second=0, microsecond=0)
    slots = (day.replace(hour=hour) + timedelta(days=d) for d in (0, 1) for hour in BRIEF_HOURS)
    return next(slot.timestamp() for slot in slots if slot.timestamp() > now)


def clock() -> None:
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
        since = main.get("brief_sent", now - 24 * 3600)
        prompt_main((HERE / "brief.md").read_text().replace("{since}", str(int(since))))
        store(None, brief_sent=now)
        log.info("brief sent to the main session")


def muted() -> dict:
    return {key: until for key, until in load(MAIN).get("muted", {}).items() if until > time.time()}


def local_time(timestamp: float) -> str:
    moment = datetime.fromtimestamp(timestamp)
    return moment.strftime("%H:%M" if moment.date() == datetime.now().date() else "%d.%m %H:%M")


def warn() -> None:
    for window, name in WINDOWS.items():
        limit = load(LIMITS).get(window, {"used_percentage": 0, "resets_at": 0})
        used, reset = limit["used_percentage"], limit["resets_at"]
        passed = [f"{window} {level}" for level in WARN_AT if used >= level]
        # at 100% the failed turn tells the user
        if not passed or used >= 100 or reset < time.time() or passed[-1] in muted():
            continue
        reply(f"Zużyte {used:.0f}% limitu {name} Claude. Reset: {local_time(reset)}.")
        store(None, muted=muted() | dict.fromkeys(passed, reset))


def explain(failure: dict) -> tuple[str, str, float]:
    error, text = failure["error"], failure["text"]
    if error == "rate_limit" and "hit your" in text:
        resets = [limit["resets_at"] for limit in load(LIMITS).values() if limit["used_percentage"] >= 100 and limit["resets_at"] > time.time()]
        reset = max(resets, default=0)
        when = f" Reset: {local_time(reset)}." if reset else ""
        return "limit", f"Limit Claude się skończył, stoją wszystkie sesje.{when}", max(reset, time.time() + SAME_FAILURE)
    until = time.time() + SAME_FAILURE
    if error == "server_error":
        return "outage", "Claude nie odpowiada: awaria albo brak sieci. Inne sesje też mogły stanąć. Napisz tu za jakiś czas, żeby ruszyć dalej.", until
    if error in LOGIN_ERRORS:
        return "login", "Claude odrzuca logowanie, więc żadna sesja nie ruszy. Potrzebne jest /login w terminalu na serwerze.", until
    return text, "Claude przerwał pracę błędem. Napisz tu, żeby spróbować jeszcze raz.", until


def report_failures() -> None:
    for thread in (None, *load(TOPICS)):
        session = session_of(thread)
        failure = session.get("failure")
        # the status line brings the reset time a moment after the failure
        if not failure or failure["at"] == session.get("failure_seen") or time.time() - failure["at"] < TICK:
            continue
        problem, message, until = explain(failure)
        if problem not in muted():
            try:
                reply(f"{message}\n\n{failure['text']}", **place(thread))
            except urllib.error.HTTPError:
                log.exception(f"could not report a failure in {thread}")
            store(None, muted=muted() | {problem: until})
        store(thread, failure_seen=failure["at"])
        log.info(f"turn failed in {thread or 'main'}: {failure['error']} {failure['text']}")


def observe(topic: dict) -> list | None:
    if not live_pane(topic):
        return ["died", topic["claude_pid"]]
    session = session_file(topic)
    if "promptedAt" not in session:
        return None
    if session["status"] in ("idle", "waiting"):
        return [session["status"], session["statusUpdatedAt"]]
    path = transcript(session["sessionId"])
    # subagents write next to the transcript, in a directory named after the session
    files = [path, *path.with_suffix("").rglob("*.jsonl")] if path else []
    written = max([session["statusUpdatedAt"] / 1000, *(f.stat().st_mtime for f in files)])
    return ["stuck" if time.time() - written > STUCK_AFTER else "busy", session["promptedAt"]]


def watch() -> None:
    for thread, topic in load(TOPICS).items():
        if topic["closed"] or not topic.get("delegated") or not topic.get("claude_pid"):
            continue
        event, last = observe(topic), topic.get("event") or [None, None]
        if not event or event == last or event[0] == "busy" and last == ["stuck", event[1]]:
            continue
        # ask.py sends the question to the topic itself, report.py notes a failed turn, and both need a moment to start
        if event[0] in ("idle", "waiting") and time.time() - event[1] / 1000 < TICK:
            continue
        if event[0] == "waiting" and tell_question(thread):
            continue
        store(thread, event=event)
        in_talk = time.time() - topic.get("last_message", 0) < USER_PRESENT
        # report_failures already told the user; promptedAt does not help, it stays the same when a session continues after a limit
        failed = event[0] == "idle" and topic.get("failure", {}).get("at", 0) > event[1] / 1000 - TICK
        if event[0] == "busy" or event[0] == "died" and last[0] == "idle" or event[0] == "idle" and in_talk or failed:
            continue
        news = {
            "idle": "finished its turn. Read its last answer and tell the user the result, or what it asks for.",
            "waiting": "waits for an answer or a permission in its terminal. Look at the pane, then answer it or ask the user.",
            "stuck": "is busy but has written nothing for 5 minutes. Look whether it is stuck and tell the user if it is.",
            "died": "died before it finished. Read how far it got and tell the user. A message in the topic resumes it.",
        }[event[0]]
        prompt_main(f"cos watcher: agent \"{topic['name']}\" {news} Topic: {link(thread)} tmux pane: {topic['tmux_pane']} transcript: {transcript(topic['session_id'])}")
        log.info(f"main told about topic {thread}: {event[0]}")


def background() -> None:
    while True:
        # a line typed into an open question would answer it
        typing = () if status(load(MAIN)) == "waiting" else (clock, watch)
        for job in (report_failures, warn, *typing):
            try:
                job()
            except Exception:
                log.exception(f"{job.__name__} failed")
        time.sleep(TICK)


def maintain() -> None:
    main = load(MAIN)
    if main.get("last_message") and not main.get("compacted") and time.time() - main["last_message"] > COMPACT_AFTER and status(main) != "waiting":
        store(None, compacted=True)
        tokens = context_tokens(main["session_id"])
        if live_pane(main) and tokens > COMPACT_TOKENS:
            type_into(main["tmux_pane"], "/compact")
            log.info(f"main session compacted at {tokens} tokens")
    for thread, topic in load(TOPICS).items():
        path = transcript(topic.get("session_id", ""))
        idle = time.time() - max(topic["last_activity"], path.stat().st_mtime if path else 0)
        if topic["closed"] or idle < SWEEP_AFTER:
            continue
        try:
            api("closeForumTopic", chat_id=GROUP_ID, message_thread_id=thread)
        except urllib.error.HTTPError:
            log.info(f"topic {thread} was already closed")
        if live_pane(topic):
            subprocess.run(["tmux", "kill-pane", "-t", topic["tmux_pane"]])
        store(thread, closed=True)
        log.info(f"topic {thread} swept")


def alarm_status() -> tuple[str, str]:
    on = not DISARMED.exists()
    button = {"text": "Turn off" if on else "Turn on", "callback_data": "alarm:off" if on else "alarm:on"}
    photo = {"text": "Take photo", "callback_data": "photo"}
    return f"Alarm is {'on' if on else 'off'}.", json.dumps({"inline_keyboard": [[button, photo]]})


def show_alarm() -> None:
    text, markup = alarm_status()
    reply(text, reply_markup=markup)


def set_alarm(query: dict) -> None:
    DISARMED.touch() if query["data"] == "alarm:off" else DISARMED.unlink(missing_ok=True)
    text, markup = alarm_status()
    api("editMessageText", chat_id=CHAT_ID, message_id=query["message"]["message_id"], text=f"<i>{html.escape(text)}</i>", parse_mode="HTML", reply_markup=markup)
    log.info(f"alarm set: {text}")


def take_photo() -> bytes:
    # webcam-alarm holds the same lock while it opens the exclusive camera
    with CAMERA_LOCK.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-fflags", "nobuffer", "-f", "v4l2", "-input_format", "mjpeg",
             "-video_size", "1280x720", "-i", "/dev/video0", "-frames:v", "1", "-c:v", "copy", "-f", "mjpeg", "-"],
            capture_output=True, check=True,
        ).stdout


def send_photo() -> None:
    try:
        jpeg = take_photo()
    except subprocess.CalledProcessError as e:
        reply(f"Camera failed: {e.stderr.decode().strip()}")
        return
    boundary = os.urandom(16).hex()
    body = f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="cam.jpg"\r\n\r\n'.encode()
    body += jpeg + f"\r\n--{boundary}--\r\n".encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    with urllib.request.urlopen(urllib.request.Request(f"{API}/sendPhoto?chat_id={CHAT_ID}", body, headers), timeout=90) as resp:
        log.info(f"photo sent: {json.load(resp)['result']['message_id']}")


def answer(query: dict, text: str = "") -> None:
    try:
        api("answerCallbackQuery", callback_query_id=query["id"], text=text)
    except urllib.error.HTTPError:
        log.info("callback query expired")


def tap(query: dict) -> None:
    _, thread, choice = query["data"].split(":")
    told = tell_question(thread, tap=choice, message_id=query["message"]["message_id"])
    answer(query, "" if told and told["current"] else "This question is already closed.")


def command(text: str) -> tuple[str, str]:
    head, _, arg = text.partition(" ")
    return head.partition("@")[0], arg.strip()


def forward(msg: dict) -> None:
    name, arg = command(msg["text"])
    if name == "/alarm":
        show_alarm()
        return
    if name == "/new" or CHAT_ID in NAMING and not name.startswith("/"):
        new_topic(arg if name == "/new" else msg["text"].strip(), private=True)
        return
    if name == "/compact":
        threading.Thread(target=deliver, args=(None, "/compact", msg["message_id"])).start()
        return
    if name == "/stop":
        threading.Thread(target=stop, args=(None,)).start()
        return
    main = store(None, last_message=time.time(), compacted=False)
    topics = load(TOPICS)
    owner = next((t for t in topics if topics[t].get("session_id") == main.get("session_id")), None)
    if owner:
        reply(f"This session lives in topic {topics[owner]['name']}: {link(owner)}")
        return
    threading.Thread(target=deliver, args=(None, PROMPT + quoted(msg), msg["message_id"], msg["text"])).start()


def group(msg: dict) -> None:
    msg = with_file(msg)
    if "text" not in msg:
        return
    name, arg = command(msg["text"])
    if name == "/new" or GROUP_ID in NAMING and not name.startswith("/"):
        new_topic(arg if name == "/new" else msg["text"].strip(), private=False)
        return
    thread = str(msg["message_thread_id"]) if msg.get("is_topic_message") else None
    if thread not in load(TOPICS):
        reply("Start a topic with /new <name>.", **(place(thread) if thread else {"chat_id": GROUP_ID}))
        return
    store(thread, last_activity=time.time(), last_message=time.time(), closed=False)
    if name == "/stop":
        threading.Thread(target=stop, args=(thread,)).start()
        return
    threading.Thread(target=deliver, args=(thread, PROMPT + quoted(msg), msg["message_id"], msg["text"])).start()


def quoted(msg: dict) -> str:
    target = msg.get("reply_to_message")
    # every message in a topic replies to the one that created the topic
    if not target or "forum_topic_created" in target:
        return msg["text"]
    text = (msg.get("quote") or {}).get("text") or target.get("text") or target.get("caption") or ""
    if not text and (found := find_file(target)):
        text = f"[{found[0]}]"
    author = "your" if target.get("from", {}).get("is_bot") else "my own"
    return f'[I reply to {author} message: "{text[:QUOTE_LIMIT]}"] {msg["text"]}'


def with_file(msg: dict) -> dict:
    found = find_file(msg)
    if "text" in msg or not found:
        return msg
    kind, file = found
    if file.get("file_size", 0) > MAX_BYTES:
        raise ValueError(f"the file has {file['file_size'] / 1024 / 1024:.0f} MB, the limit is 20 MB")
    default = {"image": "photo.jpg", "voice": "voice.ogg", "video": "video.mp4", "video_note": "video.mp4"}.get(kind, "")
    path = FILES / f"{file['file_unique_id']}{Path(file.get('file_name') or default).suffix}"
    download(file["file_id"], path)
    return msg | {"text": f"{msg.get('caption', '')} [{kind}: {path}]".strip()}


def handle(msg: dict) -> None:
    msg = with_file(msg)
    if "text" in msg:
        forward(msg)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    new = {"command": "new", "description": "Start a session in a new topic"}
    compact = {"command": "compact", "description": "Compact the main session"}
    stop_turn = {"command": "stop", "description": "Stop what the agent is doing now"}
    alarm = {"command": "alarm", "description": "Turn the camera alarm on or off"}
    api("setMyCommands", commands=json.dumps([alarm, new, compact, stop_turn]), scope=json.dumps({"type": "all_private_chats"}))
    api("setMyCommands", commands=json.dumps([new, stop_turn]), scope=json.dumps({"type": "chat", "chat_id": GROUP_ID}))
    threading.Thread(target=background, daemon=True).start()
    offset = 0
    while True:
        try:
            maintain()
        except Exception:
            log.exception("maintenance failed")
        try:
            updates = updates_since(offset)
        except Exception:
            log.exception("getUpdates failed")
            time.sleep(10)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            msg = update.get("message")
            query = update.get("callback_query")
            log.info(f"update {update['update_id']}: {sorted(msg or update)}")
            chat = (msg or (query or {}).get("message") or {}).get("chat", {}).get("id")
            if (msg or query or {}).get("from", {}).get("id") != CHAT_ID or chat not in (CHAT_ID, GROUP_ID):
                continue
            if msg:
                store(None, user_wrote=msg["date"])
            try:
                if query:
                    if query["data"].startswith("ask:"):
                        tap(query)
                        continue
                    answer(query)
                    if query["data"] == "photo":
                        send_photo()
                    elif query["data"].startswith("alarm:"):
                        set_alarm(query)
                elif chat == GROUP_ID:
                    group(msg)
                else:
                    handle(msg)
            except Exception as e:
                log.exception("handling failed")
                reply(f"Error: {e}")


if __name__ == "__main__":
    main()
