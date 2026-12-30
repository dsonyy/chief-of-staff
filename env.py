import os
from pathlib import Path

ENV_FILE = Path.home() / "repos/dotfiles/.env"

# a Claude session has no Telegram variables, or the ones of its own topic
for line in ENV_FILE.read_text().splitlines():
    key, sep, value = line.partition("=")
    if sep and key.startswith("TELEGRAM_"):
        os.environ[key.strip()] = value.strip().strip("\"'")
