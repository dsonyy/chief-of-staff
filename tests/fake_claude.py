#!/usr/bin/python3
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
session_id = args[args.index("--resume") + 1] if "--resume" in args else f"id-{os.getpid()}"
sessions = Path.home() / ".claude/sessions"
transcript = Path.home() / f".claude/projects/brain/{session_id}.jsonl"
for directory in (sessions, transcript.parent):
    directory.mkdir(parents=True, exist_ok=True)


def note(line: str, status: str) -> None:
    with transcript.open("a") as f:
        f.write(json.dumps({"line": line, "thread": os.environ.get("TELEGRAM_THREAD_ID")}) + "\n")
    now = int(time.time() * 1000)
    fresh = sessions / f"{os.getpid()}.new"
    fresh.write_text(json.dumps({"sessionId": session_id, "pid": os.getpid(), "kind": "interactive", "tmux": f"main:0.{os.environ['TMUX_PANE']}",
                                 "status": status, "statusUpdatedAt": now, "promptedAt": now}))
    fresh.replace(sessions / f"{os.getpid()}.json")


note(args[-1] if "--" in args else "", "idle")
for line in sys.stdin:
    note(line.strip(), "busy" if "work" in line else "idle")
