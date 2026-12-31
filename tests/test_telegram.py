import json
import unittest
from pathlib import Path
from unittest import mock

from chat import telegram
from tests.fakes import FakeServer

JPEG = b"\xff\xd8\xff\xc0\x00\x11\x08" + (720).to_bytes(2) + (1280).to_bytes(2)
USER, GROUP = 1, -1002


class TelegramTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer(dict.fromkeys(("sendMessage", "sendPhoto", "sendDocument"), {"result": {"message_id": 8}})
                                 | {"createForumTopic": {"result": {"message_thread_id": 77}}, "getFile": {"result": {"file_path": "voice/1.oga"}}}
                                 | dict.fromkeys(("setMessageReaction", "editMessageText", "answerCallbackQuery"), {"result": True}))
        self.addCleanup(self.server.http.server_close)
        self.addCleanup(self.server.http.shutdown)
        patch = mock.patch.object(telegram, "API", self.server.url)
        patch.start()
        self.addCleanup(patch.stop)
        self.chat = telegram.Telegram("test", USER, GROUP)
        self.messages, self.taps = [], []

    def receive(self, **update):
        self.chat.receive({"update_id": 1} | update, lambda chat, msg: self.messages.append(msg), lambda chat, tap: self.taps.append(tap))

    def message(self, chat=USER, sender=USER, **fields):
        self.receive(message={"message_id": 5, "date": 100, "chat": {"id": chat}, "from": {"id": sender}} | fields)

    def test_places(self):
        self.chat.send("a")
        self.chat.send("b", "77", [[("Yes", "ask:77:0")]])
        self.chat.send("c", "general", expect_reply=True)
        main, topic, general = self.server.called("sendMessage")
        self.assertEqual((main["chat_id"], main["parse_mode"], "message_thread_id" in main), ("1", "HTML", False))
        self.assertEqual((topic["chat_id"], topic["message_thread_id"]), ("-1002", "77"))
        self.assertEqual(json.loads(topic["reply_markup"]), {"inline_keyboard": [[{"text": "Yes", "callback_data": "ask:77:0"}]]})
        self.assertEqual((general["chat_id"], "message_thread_id" in general, json.loads(general["reply_markup"])), ("-1002", False, {"force_reply": True}))
        self.assertEqual(self.chat.link("77"), "https://t.me/c/2/77")

    def test_files(self):
        self.chat.send_file("a.jpg", JPEG, "caption", "77")
        self.chat.send_file("a.pdf", b"pdf")
        photo, document = self.server.called("sendPhoto")[0]["multipart"], self.server.called("sendDocument")[0]["multipart"]
        self.assertIn(b'name="message_thread_id"\r\n\r\n77', photo)
        self.assertIn(b'name="photo"; filename="a.jpg"', photo)
        self.assertIn(b'name="document"; filename="a.pdf"', document)

    def test_messages(self):
        self.message(text="hi", reply_to_message={"text": "before", "from": {"is_bot": True}})
        self.message(GROUP, text="in topic", is_topic_message=True, message_thread_id=77, reply_to_message={"forum_topic_created": {}})
        self.message(GROUP, text="in general")
        self.message(sender=2, text="stranger")
        self.message(chat=3, text="other chat")
        self.assertEqual([(m.text, m.topic, m.quote, m.quotes_agent) for m in self.messages],
                         [("hi", None, "before", True), ("in topic", "77", "", False), ("in general", "general", "", False)])

    def test_voice(self):
        self.message(voice={"file_id": "x", "file_unique_id": "u1"}, caption="listen")
        text = self.messages[0].text
        self.assertRegex(text, r"^listen \[voice: .*/u1\.ogg\]$")
        self.assertTrue(Path(text.split(": ")[1][:-1]).exists())
        with self.assertRaisesRegex(ValueError, "the limit is 20 MB"):
            self.message(document={"file_id": "x", "file_unique_id": "u2", "file_size": 30 * 1024 * 1024})

    def test_tap(self):
        self.receive(callback_query={"id": "q", "data": "alarm:on", "from": {"id": USER}, "message": {"message_id": 9, "chat": {"id": USER}}})
        self.taps[0].answer("closed")
        self.assertEqual((self.taps[0].message_id, self.taps[0].data), (9, "alarm:on"))
        self.assertEqual(self.server.called("answerCallbackQuery"), [{"callback_query_id": "q", "text": "closed"}])

    def test_an_error_does_not_stop_listening(self):
        updates = [[{"update_id": 7, "message": {"message_id": 5, "date": 1, "chat": {"id": USER}, "from": {"id": USER}, "text": text}} for text in ("bad", "good")]]
        seen = []

        def on_message(chat, msg):
            seen.append(msg.text)
            if msg.text == "bad":
                raise ValueError("broken")
        with mock.patch.object(self.chat, "updates_since", lambda offset: updates.pop()), self.assertRaises(SystemExit), \
                mock.patch.object(telegram.time, "sleep", side_effect=SystemExit):
            self.chat.listen(on_message, None)
        self.assertEqual(seen, ["bad", "good"])
        self.assertEqual(self.server.called("sendMessage")[0]["text"], "<i>Error: broken</i>")

    def test_long_quote_is_split_at_lines(self):
        self.chat.send_quote("line of text\n" * 800, "77")
        sent = [call["text"] for call in self.server.called("sendMessage")]
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(len(text) < 4096 and text.count("line of text") > 0 for text in sent))
        self.assertEqual(sum(text.count("line of text") for text in sent), 800)
