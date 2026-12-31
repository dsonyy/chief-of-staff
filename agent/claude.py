import json
import shlex
import subprocess
import time
from pathlib import Path

from core.clock import local_time
from core.ports import AgentError, Limit
from core.state import STATE, load

ROOT = Path(__file__).resolve().parents[1]
CLAUDE_DIR = Path.home() / ".claude"
BRAIN = Path.home() / "brain"
LIMITS = STATE / "limits.json"
BOT_WINDOW = "main:=bot"
CHROME_INSTALLED = Path.home() / ".config/systemd/user/chrome.service"
HOOK_TIMEOUT = 7 * 24 * 3600
STUCK_AFTER = 5 * 60
SAME_FAILURE = 3600
WINDOWS = {"five_hour": "5-godzinnego Claude", "seven_day": "tygodniowego Claude"}
LOGIN_ERRORS = ("authentication_failed", "oauth_org_not_allowed")
COMPACT = "/compact"


def live_pane(session: dict) -> str | None:
    pane, process = session.get("tmux_pane"), Path(f"/proc/{session.get('claude_pid')}")
    try:
        comm, parent = (process / "comm").read_text().strip(), (process / "stat").read_text().rsplit(")", 1)[1].split()[1]
    except (FileNotFoundError, ProcessLookupError):
        return None
    if not pane or comm != "claude":
        return None
    shell = subprocess.run(["tmux", "display", "-p", "-t", pane, "#{pane_pid}"], capture_output=True, text=True).stdout.strip()
    return pane if shell == parent else None


def alive(session: dict) -> bool:
    return live_pane(session) is not None


def live_sessions() -> list[dict]:
    found = []
    for f in (CLAUDE_DIR / "sessions").glob("*.json"):
        s = json.loads(f.read_text())
        session = {"session_id": s["sessionId"], "tmux_pane": (s.get("tmux") or "").rpartition(".")[2] or None, "claude_pid": s["pid"]}
        if s.get("kind") == "interactive" and alive(session):
            found.append(session)
    return found


def session_file(session: dict) -> dict:
    return load(CLAUDE_DIR / "sessions" / f"{session.get('claude_pid')}.json")


def status(session: dict) -> str | None:
    return session_file(session).get("status") if alive(session) else None


def prompted(session: dict) -> bool:
    return "promptedAt" in session_file(session)


def place(session: dict) -> str:
    return f"tmux pane {session['tmux_pane']}"


def transcript(session: dict) -> Path | None:
    return next((CLAUDE_DIR / "projects").glob(f"*/{session.get('session_id', '')}.jsonl"), None)


def last_write(session: dict) -> float:
    path = transcript(session)
    return path.stat().st_mtime if path else 0


def tokens(session: dict) -> int:
    usage = {}
    for line in transcript(session).open():
        if '"type":"assistant"' in line:
            usage = json.loads(line)["message"].get("usage") or usage
    return sum(usage.get(k, 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def arguments(system: str) -> list[str]:
    # claude keeps only the last --append-system-prompt-file, so everything goes into one file
    (STATE / "prompt.md").write_text(system)
    hook = {"type": "command", "command": shlex.quote(str(ROOT / "ask.py")), "timeout": HOOK_TIMEOUT}
    report = {"type": "command", "command": shlex.quote(str(ROOT / "report.py"))}
    settings = json.dumps({"hooks": {"PermissionRequest": [{"hooks": [hook]}], "StopFailure": [{"hooks": [report]}]}, "statusLine": report})
    args = ["--effort", "high", "--append-system-prompt-file", str(STATE / "prompt.md"), "--settings", settings]
    if CHROME_INSTALLED.exists():
        args += ["--mcp-config", str(ROOT / "chrome.json")]
    return args


def accept_trust(pane: str) -> None:
    screen = subprocess.run(["tmux", "capture-pane", "-p", "-t", pane], capture_output=True, text=True).stdout
    if "Trust this folder?" in screen and str(BRAIN) in [line.strip() for line in screen.splitlines()]:
        subprocess.run(["tmux", "send-keys", "-t", pane, "Enter" if "❯ Yes" in screen else "Down"])


def open_pane() -> str:
    if subprocess.run(["tmux", "list-panes", "-t", BOT_WINDOW], capture_output=True).returncode == 0:
        create = ["split-window", "-d", "-t", BOT_WINDOW]
    elif subprocess.run(["tmux", "has-session", "-t", "=main"], capture_output=True).returncode == 0:
        create = ["new-window", "-d", "-t", "main:", "-n", "bot"]
    else:
        create = ["new-session", "-d", "-s", "main", "-n", "bot"]
    window = subprocess.run(["tmux", *create, "-c", str(BRAIN), "-P", "-F", "#{pane_id}"], capture_output=True, text=True)
    if window.returncode:
        raise AgentError(f"Could not open a tmux pane: {window.stderr.strip()}")
    subprocess.run(["tmux", "select-layout", "-t", BOT_WINDOW, "tiled"])
    return window.stdout.strip()


def start(session: dict, topic: str | None, env: dict[str, str], system: str, prompt: str | None) -> dict:
    if not BRAIN.is_dir():
        raise AgentError(f"{BRAIN} does not exist, is Obsidian Sync running?")
    pane = open_pane()
    resume = ["--resume", session["session_id"]] if session.get("session_id") else []
    line = shlex.join(["env", *(f"{key}={value}" for key, value in env.items()), "claude", *resume, *arguments(system)])
    if prompt:
        file = STATE / f"prompt-{topic or 'main'}.md"
        file.write_text(prompt)
        line += f' -- "$(cat {shlex.quote(str(file))})"'
    subprocess.run(["tmux", "send-keys", "-t", pane, line, "Enter"])
    for _ in range(30):
        time.sleep(1)
        started = next((s for s in live_sessions() if s["tmux_pane"] == pane), None)
        if started:
            return started
        accept_trust(pane)
    raise AgentError(f"Claude in tmux pane {pane} did not start.")


def write(session: dict, text: str) -> None:
    typed = " ".join("".join(c for c in text if c.isprintable() or c.isspace()).split())
    subprocess.run(["tmux", "send-keys", "-t", session["tmux_pane"], "-l", typed])
    subprocess.run(["tmux", "send-keys", "-t", session["tmux_pane"], "Enter"])


def interrupt(session: dict) -> None:
    subprocess.run(["tmux", "send-keys", "-t", session["tmux_pane"], "Escape"])


def kill(session: dict) -> None:
    if alive(session):
        subprocess.run(["tmux", "kill-pane", "-t", session["tmux_pane"]])


def observe(session: dict) -> list | None:
    if not alive(session):
        return ["died", session["claude_pid"]]
    state = session_file(session)
    if "promptedAt" not in state:
        return None
    if state["status"] in ("idle", "waiting"):
        return [state["status"], state["statusUpdatedAt"]]
    path = transcript({"session_id": state["sessionId"]})
    # subagents write next to the transcript, in a directory named after the session
    files = [path, *path.with_suffix("").rglob("*.jsonl")] if path else []
    written = max([state["statusUpdatedAt"] / 1000, *(f.stat().st_mtime for f in files)])
    # promptedAt stays the same when a session continues after a limit
    return ["stuck" if time.time() - written > STUCK_AFTER else "busy", state["promptedAt"]]


def limits() -> list[Limit]:
    known = load(LIMITS)
    return [Limit(key, name, known[key]["used_percentage"], known[key]["resets_at"]) for key, name in WINDOWS.items() if key in known]


def explain(failure: dict) -> tuple[str, str, float]:
    error, text, until = failure["error"], failure["text"], time.time() + SAME_FAILURE
    if error == "rate_limit" and "hit your" in text:
        reset = max((limit["resets_at"] for limit in load(LIMITS).values() if limit["used_percentage"] >= 100 and limit["resets_at"] > time.time()), default=0)
        when = f" Reset: {local_time(reset)}." if reset else ""
        return "limit", f"Limit Claude się skończył, stoją wszystkie sesje.{when}", max(reset, until)
    if error == "server_error":
        return "outage", "Claude nie odpowiada: awaria albo brak sieci. Inne sesje też mogły stanąć. Napisz tu za jakiś czas, żeby ruszyć dalej.", until
    if error in LOGIN_ERRORS:
        return "login", "Claude odrzuca logowanie, więc żadna sesja nie ruszy. Potrzebne jest /login w terminalu na serwerze.", until
    return text, "Claude przerwał pracę błędem. Napisz tu, żeby spróbować jeszcze raz.", until
