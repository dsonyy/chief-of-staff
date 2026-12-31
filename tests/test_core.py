import shutil
import threading
import time
import unittest

from core.background import Background
from core.desk import Desk
from core.inbox import Inbox
from core.ports import Limit, Message, Tap
from core.questions import ask, open_question
from core.state import MAIN, STATE, TOPICS, load, store
from tests.fakes import FakeAgent, FakeChat, wait_for


class CoreTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(STATE, ignore_errors=True)
        self.telegram, self.slack, self.agent = FakeChat("Telegram"), FakeChat("Slack"), FakeAgent()
        self.desk = Desk(self.telegram, [self.slack], self.agent)
        self.inbox = Inbox(self.desk, [])
        self.background = Background(self.desk)
        store(None, session_id="session-main")

    def write(self, chat: FakeChat, text: str, **fields) -> Message:
        msg = Message(**{"id": 5, "text": text, "at": time.time()} | fields)
        self.inbox.on_message(chat, msg)
        return msg

    def test_both_chats_share_one_session_and_answers_follow_the_user(self):
        self.write(self.telegram, "one")
        wait_for(lambda: self.telegram.reactions)
        self.desk.notify("to telegram")
        self.write(self.slack, "two")
        wait_for(lambda: self.slack.reactions)
        self.desk.notify("to slack")
        self.assertEqual([session for session, _ in self.agent.written], ["session-main"] * 2)
        self.assertTrue(self.agent.written[0][1].startswith("Telegram (answer with "))
        self.assertTrue(self.agent.written[1][1].startswith("Slack (answer with "))
        self.assertEqual((self.telegram.sent, self.slack.sent), ([(None, "to telegram")], [(None, "to slack")]))
        self.assertFalse(self.agent.starts)

    def test_old_state_and_a_chat_that_is_gone_mean_telegram(self):
        self.assertIs(self.desk.chat(None), self.telegram)
        store(None, chat="Slack")
        self.assertIs(Desk(self.telegram, [], self.agent).chat(None), self.telegram)

    def test_a_late_message_does_not_move_the_user(self):
        self.write(self.slack, "new")
        self.write(self.telegram, "old", at=time.time() - 60)
        self.assertIs(self.desk.chat(None), self.slack)

    def test_a_dead_session_is_resumed(self):
        self.agent.dead.add("session-main")
        self.write(self.slack, "hi")
        wait_for(lambda: self.slack.reactions)
        self.assertEqual(self.slack.sent, [(None, "Session not live, resuming it.")])
        self.assertEqual(load(MAIN)["session_id"], "session-main")

    def test_topics_stay_on_their_chat(self):
        self.write(self.slack, "/new")
        self.write(self.slack, "garden")
        wait_for(lambda: self.telegram.sent)
        self.assertEqual(self.slack.sent, [(None, "Topic name?"), (None, "Topic garden: link/77")])
        self.assertEqual(self.telegram.sent, [("77", "Session started in pane.")])
        self.assertEqual(self.agent.starts[0][1], {"TELEGRAM_THREAD_ID": "77"})
        self.write(self.telegram, "hello", topic="77", quote="earlier", quotes_agent=True)
        wait_for(lambda: self.telegram.reactions)
        self.assertEqual(self.agent.written[0][0], "session-77")
        self.assertTrue(self.agent.written[0][1].endswith('[I reply to your message: "earlier"] hello'))
        self.write(self.telegram, "hello", topic="general")
        self.assertEqual(self.telegram.sent[-1], ("general", "Start a topic with /new &lt;name&gt;."))

    def test_stop_and_waiting(self):
        self.agent.state = "waiting"
        self.write(self.telegram, "hi")
        wait_for(lambda: self.telegram.sent)
        self.assertIn("waits for an answer in its terminal", self.telegram.sent[0][1])
        self.write(self.telegram, "/stop")
        wait_for(lambda: self.telegram.sent[-1][1] == "Stopped.")

    def ask(self, topic, multi):
        result = []

        def run():
            with open_question(topic) as server:
                result.append(ask(self.desk.chat(topic), server, topic, "Which?", ["a", "b"], multi))
        threading.Thread(target=run).start()
        wait_for(lambda: self.telegram.sent)
        return result

    def test_buttons_answer_a_question(self):
        result, toasts = self.ask("77", True), []
        self.assertEqual(self.telegram.buttons[0], [[("a", "ask:77:0")], [("b", "ask:77:1")]])
        for message_id, choice in ((9, "0"), (1, "1"), (1, "done")):
            self.inbox.on_tap(self.telegram, Tap(message_id, f"ask:77:{choice}", toasts.append))
        self.assertEqual(wait_for(lambda: result), [(["b"], None)])
        self.assertEqual(toasts, ["This question is already closed.", "", ""])
        self.assertIn("✅ b", self.telegram.edits[-1])

    def test_text_from_the_other_chat_answers_a_question(self):
        result = self.ask(None, False)
        self.agent.state = "waiting"
        self.write(self.slack, "neither")
        self.assertEqual(wait_for(lambda: result), [([], "neither")])
        self.assertFalse(self.agent.written)

    def test_watcher_tells_the_main_session_once(self):
        store("77", name="garden", last_activity=0, closed=False, delegated=True, session_id="session-77")
        self.agent.event = ["idle", (time.time() - 60) * 1000]
        self.background.watch()
        self.background.watch()
        self.assertEqual(len(self.agent.written), 1)
        self.assertIn('cos watcher: agent "garden" finished', self.agent.written[0][1])

    def test_alerts_go_where_the_user_is(self):
        store(None, chat="Slack", failure={"at": time.time() - 10, "error": "rate_limit", "text": "hit"})
        self.agent.known_limits = [Limit("five_hour", "5-godzinnego Claude", 83, time.time() + 1000)]
        for _ in range(2):
            self.background.warn()
            self.background.report_failures()
        self.assertEqual(len(self.slack.sent), 2)
        self.assertIn("Zużyte 83% limitu 5-godzinnego Claude.", self.slack.sent[0][1])
        self.assertFalse(self.telegram.sent)

    def test_brief(self):
        store(None, brief_at=time.time() - 1, brief_sent=100, user_wrote=time.time())
        self.background.brief()
        self.assertFalse(self.agent.written)
        store(None, brief_at=time.time() - 1, user_wrote=0)
        self.background.brief()
        self.assertIn("after:100", self.agent.written[0][1])
        self.assertGreater(load(MAIN)["brief_at"], time.time())

    def test_maintenance(self):
        store(None, last_message=time.time() - 4000, compacted=False)
        store("77", name="old", last_activity=0, closed=False, session_id="session-77")
        self.agent.used = 90_000
        self.background.maintain()
        self.assertEqual(self.agent.written, [("session-main", "/compact")])
        self.assertTrue(load(TOPICS)["77"]["closed"])
        self.assertIn("session-77", self.agent.dead)

    def test_delegate(self):
        self.assertEqual(self.desk.delegate("garden", "the brief"), ("77", True))
        self.assertTrue(load(TOPICS)["77"]["delegated"])
        self.assertTrue(self.agent.starts[0][2].endswith("the brief"))


if __name__ == "__main__":
    unittest.main()
