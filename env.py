import os
import sys
from pathlib import Path

ENV_FILE = Path.home() / "repos/dotfiles/.env"
# an agent session in a topic has this variable, the one in the main chat does not
TOPIC = os.environ.get("TELEGRAM_THREAD_ID")

# the environment of a session has the chat of its own topic, or no variables at all
for line in ENV_FILE.read_text().splitlines():
    key, sep, value = line.partition("=")
    if sep and key.startswith(("TELEGRAM_", "SLACK_")):
        os.environ[key.strip()] = value.strip().strip("\"'")

# sessions run the scripts with the system Python, and the libraries are in the virtual environment
sys.path += map(str, Path(__file__).resolve().parent.glob(".venv/lib/python*/site-packages"))
