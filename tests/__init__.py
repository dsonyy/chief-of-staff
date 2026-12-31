import atexit
import logging
import os
import shutil
import tempfile
from pathlib import Path

HOME = Path(tempfile.mkdtemp(prefix="cos-test-"))
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
# everything cos reads or writes, and the tmux server it talks to, is under the home directory of the test
os.environ.update(HOME=str(HOME), TMUX_TMPDIR=str(HOME))
os.environ.pop("TMUX", None)
os.environ.pop("TELEGRAM_THREAD_ID", None)
(HOME / "repos/dotfiles").mkdir(parents=True)
(HOME / "repos/dotfiles/.env").write_text("TELEGRAM_BOT_TOKEN=test\nTELEGRAM_CHAT_ID=1\nTELEGRAM_GROUP_ID=-1002\n")
logging.disable(logging.CRITICAL)
