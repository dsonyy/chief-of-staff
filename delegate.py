#!/usr/bin/env python3
import argparse
import html
import os
import sys
import time
from pathlib import Path

ENV_FILE = Path.home() / "repos/dotfiles/.env"

# a Claude session has no Telegram variables, or the ones of its own topic
for line in ENV_FILE.read_text().splitlines():
    key, sep, value = line.partition("=")
    if sep and key.startswith("TELEGRAM_"):
        os.environ[key.strip()] = value.strip().strip("\"'")

import cos


def chunks(text: str) -> list[str]:
    parts = []
    while text:
        # Telegram counts UTF-16 units
        part = text.encode("utf-16-le")[:8000].decode("utf-16-le", "ignore")
        if part != text and "\n" in part.strip("\n"):
            part = part[:part.rindex("\n")]
        parts.append(part)
        text = text[len(part):].strip("\n")
    return parts


def main() -> None:
    parser = argparse.ArgumentParser(description="Start a Claude agent on a brief in a new Control Center topic, print the topic link")
    parser.add_argument("name", help="topic name")
    parser.add_argument("brief", nargs="?", help="file with the brief, default stdin")
    args = parser.parse_args()
    brief = (Path(args.brief).read_text() if args.brief else sys.stdin.read()).strip()
    if not brief:
        sys.exit("empty brief")

    thread = str(cos.api("createForumTopic", chat_id=cos.GROUP_ID, name=args.name)["message_thread_id"])
    cos.store(thread, name=args.name, last_activity=time.time(), closed=False, delegated=True)
    for part in chunks(brief):
        cos.api("sendMessage", **cos.place(thread), text=f"<blockquote expandable>{html.escape(part)}</blockquote>", parse_mode="HTML")
    with cos.locked("start"):
        session = cos.start_claude([], thread, cos.PROMPT + brief)
        if session:
            cos.store(thread, **session)
    for _ in range(30):
        if session and "promptedAt" in cos.session_file(session):
            print(cos.link(thread))
            return
        time.sleep(1)
    sys.exit(f"the agent did not start on the brief, look at {cos.link(thread)}")


if __name__ == "__main__":
    main()
