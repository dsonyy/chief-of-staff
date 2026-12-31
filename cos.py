import logging
import os
import threading

import env
from agent import claude
from chat.telegram import Telegram
from core.background import Background
from core.desk import Desk
from core.inbox import Inbox
from modules.camera import Camera

SLACK = ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_USER_ID")

telegram = Telegram(os.environ["TELEGRAM_BOT_TOKEN"], int(os.environ["TELEGRAM_CHAT_ID"]), int(os.environ["TELEGRAM_GROUP_ID"]))
others = []
if all(os.environ.get(key) for key in SLACK):
    from chat.slack import Slack
    others.append(Slack(*(os.environ[key] for key in SLACK)))
desk = Desk(telegram, others, claude)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    inbox = Inbox(desk, [Camera()])
    telegram.set_commands(inbox.commands(), inbox.TOPIC_COMMANDS)
    threading.Thread(target=Background(desk).run, daemon=True).start()
    for chat in others:
        threading.Thread(target=chat.listen, args=(inbox.on_message, inbox.on_tap), daemon=True).start()
    telegram.listen(inbox.on_message, inbox.on_tap)


if __name__ == "__main__":
    main()
