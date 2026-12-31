import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import env
from agent import claude
from chat import telegram
from core.background import Background
from core.desk import Desk
from core.inbox import Inbox
from core.state import MAIN, STATE, TOPICS, load
from tests import HOME
from tests.fakes import FakeServer, wait_for

ROOT = Path(env.__file__).parent


class EndToEndTest(unittest.TestCase):
    """Telegram, core and the Claude Code layer with a fake Telegram server and a fake claude in a tmux server of its own."""

    @classmethod
    def setUpClass(cls):
        shutil.rmtree(STATE, ignore_errors=True)
        (HOME / "brain").mkdir(exist_ok=True)
        (HOME / "bin").mkdir(exist_ok=True)
        shutil.copy(ROOT / "tests/fake_claude.py", HOME / "bin/claude")
        (HOME / ".tmux.conf").write_text(f'set -g default-shell /bin/bash\nset -g default-command "PATH={HOME}/bin:$PATH exec bash --norc --noprofile"\n')
        cls.addClassCleanup(subprocess.run, ["tmux", "kill-server"], capture_output=True)
        cls.updates: list[dict] = []
        cls.numbers = iter(range(1, 1000))
        cls.server = FakeServer({"sendMessage": lambda _: {"result": {"message_id": 1000 + next(cls.numbers)}},
                                 "createForumTopic": {"result": {"message_thread_id": 77}},
                                 "getUpdates": cls.poll} | dict.fromkeys(("setMessageReaction", "editMessageText", "answerCallbackQuery"), {"result": True}))
        cls.addClassCleanup(cls.server.http.server_close)
        cls.addClassCleanup(cls.server.http.shutdown)
        for name, value in (("API", cls.server.url), ("SUDO_BROKER", HOME / "no-broker")):
            patch = mock.patch.object(telegram, name, value)
            patch.start()
            cls.addClassCleanup(patch.stop)
        chat = telegram.Telegram("test", 1, -1002)
        cls.desk = Desk(chat, [], claude)
        inbox = Inbox(cls.desk, [])
        threading.Thread(target=chat.listen, args=(inbox.on_message, inbox.on_tap), daemon=True).start()

    @classmethod
    def poll(cls, params: dict) -> dict:
        cls.updates[:] = [u for u in cls.updates if u["update_id"] >= int(params["offset"])]
        time.sleep(0.05)
        return {"result": list(cls.updates)}

    def push(self, **update) -> None:
        self.updates.append({"update_id": next(self.numbers)} | update)

    def message(self, text: str, topic: int | None = None) -> None:
        place = {"chat": {"id": 1}} if topic is None else {"chat": {"id": -1002}, "is_topic_message": True, "message_thread_id": topic}
        self.push(message={"message_id": next(self.numbers), "date": int(time.time()), "from": {"id": 1}, "text": text} | place)

    def said(self, topic: str | None, text: str) -> dict | None:
        session = load(MAIN) if topic is None else load(TOPICS).get(topic, {})
        path = claude.transcript(session) if session.get("session_id") else None
        lines = [json.loads(line) for line in path.read_text().splitlines()] if path else []
        return next((line for line in lines if text in line["line"]), None)

    def script(self, name: str, *args: str, stdin: str = "", topic: str | None = None) -> subprocess.Popen:
        code = f"import sys, runpy; sys.argv = {[name, *args]!r}; sys.path.insert(0, {str(ROOT)!r}); from chat import telegram; telegram.API = {self.server.url!r}; runpy.run_path({str(ROOT / name)!r}, run_name='__main__')"
        extra = {} if topic is None else {"TELEGRAM_THREAD_ID": topic, "TELEGRAM_CHAT_ID": "-1002"}
        process = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=os.environ | extra)
        process.stdin.write(stdin)
        process.stdin.close()
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        return process

    def test_1_main_session_starts_answers_and_survives(self):
        self.message("hello")
        wait_for(lambda: self.said(None, "hello"))
        wait_for(lambda: self.server.called("setMessageReaction"))
        first = load(MAIN)
        self.message("again")
        wait_for(lambda: self.said(None, "again"))
        self.assertEqual({key: load(MAIN)[key] for key in ("session_id", "tmux_pane", "claude_pid")}, {key: first[key] for key in ("session_id", "tmux_pane", "claude_pid")})
        self.assertIn("send.py", (STATE / "prompt.md").read_text())
        subprocess.run(["tmux", "kill-pane", "-t", first["tmux_pane"]])
        wait_for(lambda: not claude.alive(first))
        self.message("after a crash")
        wait_for(lambda: self.said(None, "after a crash"))
        self.assertEqual(load(MAIN)["session_id"], first["session_id"])

    def test_2_scripts_send_to_their_conversation(self):
        for topic in (None, "77"):
            process = self.script("send.py", stdin="<b>result</b>\n", topic=topic)
            self.assertRegex(process.stdout.read(), r"^sent \d+ on Telegram\n$")
            sent = self.server.called("sendMessage")[-1]
            self.assertEqual((sent["text"], sent["chat_id"], sent.get("message_thread_id")), ("<b>result</b>", "1" if topic is None else "-1002", topic))

    def test_3_delegate_question_and_watcher(self):
        process = self.script("delegate.py", "garden", stdin="work on the garden\n")
        self.assertEqual(process.stdout.read(), "https://t.me/c/2/77\n")
        self.assertEqual(wait_for(lambda: self.said("77", "work on the garden"))["thread"], "77")

        question = {"question": "Which?", "options": [{"label": "a", "description": "first"}, {"label": "b", "description": "second"}]}
        hook = self.script("ask.py", stdin=json.dumps({"tool_name": "AskUserQuestion", "tool_input": {"questions": [question]}}), topic="77")
        sent = wait_for(lambda: next((call for call in self.server.called("sendMessage") if "Which?" in call["text"]), None))
        self.assertEqual(sent["message_thread_id"], "77")
        self.message("neither", 77)
        answer = json.loads(hook.stdout.read())["hookSpecificOutput"]["decision"]
        self.assertEqual(answer["updatedInput"]["answers"], {"Which?": "neither"})

        background = Background(self.desk)
        background.watch()
        self.assertFalse(self.said(None, "cos watcher"))
        claude.write(load(TOPICS)["77"], "done")
        wait_for(lambda: claude.status(load(TOPICS)["77"]) == "idle")
        with mock.patch("core.background.TICK", 0), mock.patch("core.background.USER_PRESENT", 0):
            background.watch()
        self.assertIn('agent "garden" finished its turn', wait_for(lambda: self.said(None, "cos watcher"))["line"])

    def test_4_permission_and_report(self):
        hook = self.script("ask.py", stdin=json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}))
        wait_for(lambda: any("Allow Bash?" in call["text"] for call in self.server.called("sendMessage")))
        self.message("not now")
        self.assertEqual(json.loads(hook.stdout.read())["hookSpecificOutput"]["decision"], {"behavior": "deny", "message": "not now"})
        self.script("report.py", stdin=json.dumps({"hook_event_name": "StopFailure", "error": "server_error", "last_assistant_message": "529"})).wait()
        with mock.patch("core.background.TICK", 0):
            Background(self.desk).report_failures()
        self.assertIn("Claude nie odpowiada", self.server.called("sendMessage")[-1]["text"])
        self.script("report.py", stdin=json.dumps({"rate_limits": {"five_hour": {"used_percentage": 96, "resets_at": time.time() + 900}}})).wait()
        Background(self.desk).warn()
        self.assertIn("Zużyte 96% limitu 5-godzinnego Claude.", self.server.called("sendMessage")[-1]["text"])
