#!/usr/bin/env python3
import argparse
import sys
from pathlib import Path

import env
import cos


def main() -> None:
    parser = argparse.ArgumentParser(description="Start an agent on a brief in a new Control Center topic, print the topic link")
    parser.add_argument("name", help="topic name")
    parser.add_argument("brief", nargs="?", help="file with the brief, default stdin")
    args = parser.parse_args()
    brief = (Path(args.brief).read_text() if args.brief else sys.stdin.read()).strip()
    if not brief:
        sys.exit("empty brief")
    topic, started = cos.desk.delegate(args.name, brief)
    if not started:
        sys.exit(f"the agent did not start on the brief, look at {cos.telegram.link(topic)}")
    print(cos.telegram.link(topic))


if __name__ == "__main__":
    main()
