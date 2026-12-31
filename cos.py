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

telegram = Telegram(os.environ["TELEGRAM_BOT_TOKEN"], int(os.environ["TELEGRAM_CHAT_ID"]), int(os.environ["TELEGRAM_GROUP_ID"]))
desk = Desk(telegram, [], claude)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    inbox = Inbox(desk, [Camera()])
    telegram.set_commands(inbox.commands(), inbox.TOPIC_COMMANDS)
    threading.Thread(target=Background(desk).run, daemon=True).start()
    telegram.listen(inbox.on_message, inbox.on_tap)


if __name__ == "__main__":
    main()
