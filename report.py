#!/usr/bin/env python3
import json
import os
import sys
import time

import env
import cos


def main() -> None:
    # Claude Code runs this as the StopFailure hook and as the status line command
    event = json.load(sys.stdin)
    if event.get("hook_event_name") == "StopFailure":
        failure = {"at": time.time(), "error": event["error"], "text": event.get("last_assistant_message", "")}
        cos.store(os.environ.get("TELEGRAM_THREAD_ID"), failure=failure)
    elif "rate_limits" in event:
        with cos.locked("state"):
            cos.save(cos.LIMITS, event["rate_limits"])


if __name__ == "__main__":
    main()
