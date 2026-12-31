#!/usr/bin/env python3
import argparse
import sys
import urllib.error
from pathlib import Path

import env
import cos


def main() -> None:
    parser = argparse.ArgumentParser(description="Send a message to the user: to the topic of this session, or where they wrote last")
    parser.add_argument("--file", type=Path, help="file to send, the text becomes its caption")
    parser.add_argument("text", nargs="*", help="message, default stdin")
    args = parser.parse_args()
    chat, text = cos.desk.chat(env.TOPIC), " ".join(args.text)
    try:
        if args.file:
            sent = chat.send_file(args.file.name, args.file.read_bytes(), text, env.TOPIC)
        else:
            sent = chat.send((text or sys.stdin.read()).strip(), env.TOPIC)
    except urllib.error.HTTPError as e:
        sys.exit(e.read().decode())
    except (OSError, ValueError) as e:
        sys.exit(str(e))
    print("sent", sent, "on", chat.name)


if __name__ == "__main__":
    main()
