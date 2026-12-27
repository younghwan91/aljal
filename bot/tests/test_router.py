import unittest

from bot.messenger import FileRef
from bot.router import classify as classify_message, file_kind
from bot.slack_adapter import incoming

BOT = "UBOT"


def classify(event, *, bot_user_id, **kw):
    """A Slack event through the Slack adapter, then the neutral router."""
    msg = incoming(event, bot_user_id)
    return classify_message(msg, **kw) if msg else None


def dm(text="", files=None, **kw):
    e = {"type": "message", "channel": "D123", "channel_type": "im", "user": "U0JUN", "text": text, "ts": "1.1"}
    if files:
        e["files"], e["subtype"] = files, "file_share"
    e.update(kw)
    return e


def mention(text, files=None, **kw):
    e = {"type": "app_mention", "channel": "C1", "user": "U0JUN", "text": f"<@{BOT}> {text}", "ts": "2.2"}
    if files:
        e["files"] = files
    e.update(kw)
    return e


IMG = {"id": "F1", "name": "IMG_1.jpg", "mimetype": "image/jpeg", "filetype": "jpg"}
PDF = {"id": "F2", "name": "invoice.pdf", "mimetype": "application/pdf", "filetype": "pdf"}
TXT = {"id": "F3", "name": "weekly.txt", "mimetype": "text/plain", "filetype": "text"}
VTT = {"id": "F4", "name": "meet.vtt", "mimetype": "text/vtt", "filetype": "vtt"}
M4A = {"id": "F5", "name": "meet.m4a", "mimetype": "audio/x-m4a", "filetype": "m4a"}
ZIP = {"id": "F6", "name": "a.zip", "mimetype": "application/zip", "filetype": "zip"}
CSV = {"id": "F7", "name": "card-2026-12.csv", "mimetype": "text/csv", "filetype": "csv"}
EML = {"id": "F8", "name": "Fwd 12월 청구서.eml", "mimetype": "message/rfc822", "filetype": "email"}


class RouterTests(unittest.TestCase):
    def kind(self, event, **kw):
        r = classify(event, bot_user_id=BOT, **kw)
        return r.kind if r else None

    def test_files(self):
        self.assertEqual(self.kind(dm(files=[IMG])), "receipt")
        self.assertEqual(self.kind(dm(files=[PDF])), "invoice")
        self.assertEqual(self.kind(dm(files=[EML])), "invoice")
        self.assertEqual(self.kind(dm(files=[TXT])), "transcript")
        self.assertEqual(self.kind(dm(files=[VTT])), "transcript")
        self.assertEqual(self.kind(dm(files=[M4A])), "audio")
        self.assertEqual(self.kind(dm(files=[ZIP])), "unsupported")
        self.assertEqual(self.kind(mention("영수증", files=[IMG])), "receipt")
        self.assertEqual(file_kind(FileRef(name="x.srt")), "transcript")

    def test_card_statements(self):
        self.assertEqual(self.kind(dm(files=[CSV])), "card_statement")       # text/csv is not a transcript
        self.assertEqual(self.kind(mention("카드 내역", files=[CSV])), "card_statement")
        self.assertEqual(file_kind(FileRef(name="신한.xlsx")), "card_statement")   # the flow asks for CSV
        self.assertEqual(file_kind(FileRef(name="x", mimetype="text/csv")), "card_statement")   # Discord: type only
        self.assertEqual(self.kind(dm(files=[CSV, IMG])), "receipt")

    def test_documents(self):
        # PDFs and forwarded mail go to the invoice flow, whatever each platform calls them
        self.assertEqual(file_kind(FileRef(name="세금계산서.pdf")), "invoice")
        self.assertEqual(file_kind(FileRef(name="x", mimetype="application/pdf")), "invoice")      # Discord
        self.assertEqual(file_kind(FileRef(name="mail.eml", filetype="text", mimetype="text/plain")), "invoice")
        self.assertEqual(file_kind(FileRef(name="x", mimetype="message/rfc822")), "invoice")
        # photos sent with a document ride along; the invoice flow hands them to the receipt flow
        r = classify(dm(files=[IMG, TXT, PDF]), bot_user_id=BOT)
        self.assertEqual((r.kind, [f.id for f in r.files]), ("invoice", ["F1", "F2"]))
        plain = {"type": "message", "subtype": "file_share", "channel": "C1", "channel_type": "channel",
                 "user": "U0JUN", "text": "", "ts": "3.3", "files": [PDF]}
        self.assertEqual(self.kind(plain, receipt_channels={"C1"}), "invoice")
        self.assertIsNone(self.kind(plain))

    def test_receipt_wins_and_only_its_files_are_kept(self):
        r = classify(dm(files=[TXT, IMG]), bot_user_id=BOT)
        self.assertEqual((r.kind, [f.id for f in r.files]), ("receipt", ["F1"]))

    def test_text_intents(self):
        self.assertEqual(self.kind(dm("노트북 150만원 품의 올려줘")), "approval")
        self.assertEqual(self.kind(mention("모니터 사도 될까요? 40만원")), "approval")
        self.assertEqual(self.kind(mention("<@U0SEO> 견적서 금요일까지 보내 주세요")), "task")
        self.assertEqual(self.kind(mention("<@U0SEO> 12/18까지 계약서 검토")), "task")
        self.assertEqual(self.kind(mention("지난달 회의비 얼마 썼어?")), "ask")
        self.assertEqual(self.kind(mention("<@U0SEO> 어제 회의 어땠어?")), "ask")  # a person but no deadline
        self.assertEqual(self.kind(mention("")), "help")
        self.assertEqual(self.kind(mention("노트 목록")), "notes")
        self.assertEqual(self.kind(mention("노트 지워: 한빛정밀 정리")), "notes")
        self.assertEqual(self.kind(mention("노트북 품의 목록 보여줘")), "approval")

    def test_channel_messages_need_a_mention(self):
        plain = {"type": "message", "channel": "C1", "channel_type": "channel", "user": "U0JUN", "text": "점심 뭐 먹지",
                 "ts": "3.3"}
        self.assertIsNone(self.kind(plain))
        photo = dict(plain, files=[IMG], subtype="file_share")
        self.assertIsNone(self.kind(photo))
        self.assertEqual(self.kind(photo, receipt_channels={"C1"}), "receipt")
        # the message event of a mention is dropped; the app_mention event carries it
        self.assertIsNone(self.kind(dict(plain, text=f"<@{BOT}> 안녕")))

    def test_ignored(self):
        self.assertIsNone(self.kind(dm("hi", bot_id="B1")))
        self.assertIsNone(self.kind(dm("hi", subtype="message_changed")))
        self.assertIsNone(self.kind(dm("hi", user=BOT)))
        self.assertIsNone(self.kind({"type": "message", "channel": "D1", "channel_type": "im", "text": "x"}))

    def test_answers_to_pending_questions(self):
        waiting = lambda channel, thread, user: (channel, thread, user) in {("C1", "2.2", "U0JUN"), ("D123", None, "U0JUN")}
        reply = {"type": "message", "channel": "C1", "channel_type": "channel", "user": "U0JUN", "text": "법인카드요",
                 "ts": "2.5", "thread_ts": "2.2"}
        self.assertEqual(self.kind(reply, waiting=waiting), "answer")
        self.assertEqual(self.kind(dm("12,000원이요"), waiting=waiting), "answer")
        self.assertEqual(self.kind(dict(reply, user="U0SEO"), waiting=waiting), None)  # someone else in the thread

    def test_reply_target_and_mentions(self):
        r = classify(mention(f"<@U0SEO> <@{BOT}> 내일까지 정리"), bot_user_id=BOT)
        self.assertEqual((r.thread, r.reply_to), ("2.2", "2.2"))   # channel: reply in the message's thread
        self.assertEqual(r.mentions, ["U0SEO"])
        self.assertNotIn(BOT, r.text)
        self.assertIsNone(classify(dm("안녕"), bot_user_id=BOT).reply_to)  # DM: reply at top level


if __name__ == "__main__":
    unittest.main()
