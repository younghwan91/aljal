"""Telegram end to end with a fake Bot API: the adapter, hub's stand-ins, then the same core as Slack and Discord.

Updates go Receiver -> TelegramMessenger.incoming / on_callback -> hub.Inbox -> Secretary.on_message or
Actions.on_click / on_form, the handlers every platform uses.
"""
import asyncio
import datetime as dt
import hashlib
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from bot import cards
from bot.actions import Actions
from bot.agent import AgentOutcome, PendingQuestions, RunContext, Toolbox, system_prompt
from bot.config import Settings, load_app_config, load_settings
from bot.hub import Inbox, Routed, wire
from bot.main import Secretary
from bot.messenger import Card, FileRef
from bot.people import People
from bot.store import RecordStore, State
from bot.telegram_adapter import (CALLBACK_LIMIT, MAX_DOWNLOAD, CallbackStore, History, Receiver, TelegramError,
                                  TelegramMessenger, check_secret, chunks, decode, encode, poll, to_html)
from bot.tests import fake_telegram as ft
from bot.tests import fakes
from bot.tests.fakes import T_JUN, T_MINJI, T_SEO
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, TASK
from bot.tests.test_main import IMAGE, FakeAgent

GROUP = "-1001234567890"


class Inline:
    """Workers that run at once, so tests see the result of an update when update() returns."""

    def submit(self, fn, *args, block=False, timeout=None):
        fn(*args)
        return True


class TelegramBase(unittest.TestCase):
    root_factory = staticmethod(fakes.make_repo)

    def setUp(self):
        self.root = self.root_factory()
        self.store = RecordStore(self.root)
        self.people = People(self.root, platform="telegram")
        self.config = lambda: load_app_config(self.root)
        self.api = ft.FakeBotAPI(files={"receipt": IMAGE})
        db = self.root / ".aljal/state-telegram.db"
        self.tg = TelegramMessenger(self.api, CallbackStore(db), bot_id=ft.BOT_ID, username=ft.BOT_NAME)
        self.tg.name_of = self.people.handle_for
        self.messenger = Routed(self.tg)
        self.messenger.people = self.people
        self.state = State(db)
        self.actions = Actions(self.store, self.people, self.messenger, self.state, self.config,
                               clock=fakes.fixed_clock(hour=14, minute=30))
        self.questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, self.config, self.questions)
        settings = Settings("", "", self.root, receipt_model="claude-haiku-5-5", messenger="telegram")
        self.l1 = fakes.FakeL1(settings, {"receipt": fakes.expense_answer()})
        self.sec = Secretary(settings, self.store, self.people, self.messenger, self.agent, self.actions,
                             self.questions, self.config, l1_runner=self.l1)
        self.inbox = Inbox(SimpleNamespace(secretary=self.sec, actions=self.actions, people=self.people),
                           self.messenger)
        self.receiver = Receiver(self.tg, self.inbox, messages=Inline(), clicks=Inline())

    def send(self, update):
        """One message update through the adapter and the inbox; the flow it took."""
        return self.inbox.message(self.tg.incoming(update["message"]))

    def click(self, uid, data, chat, message_id):
        update = ft.callback(uid, data, chat, message_id)
        query = update["callback_query"]
        return self.tg.on_callback(query, self.inbox), query["id"]

    def answers(self, query_id):
        return [p for p in self.api.named("answerCallbackQuery") if p["callback_query_id"] == query_id]

    def doc(self, doc_id):
        return self.store.read(doc_id)[0]


class BusyTests(TelegramBase):
    def test_an_answer_someone_waits_for_does_not_queue_behind_the_runs(self):
        queued = []
        self.receiver.messages = SimpleNamespace(submit=lambda fn, *a, **kw: queued.append(a) or True)   # all busy
        asked = self.questions.ask(T_JUN, None, T_JUN)
        self.receiver.update(ft.message(T_SEO, "이번 주 지출 알려줘"))
        self.receiver.update(ft.message(T_JUN, "54000원"))
        self.assertEqual((asked.done() and asked.result(), len(queued)), ("54000원", 1))
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        self.actions.send_card("APR-0001")
        self.click(T_MINJI, "a::approval_reject:APR-0001", *self.state.card("APR-0001"))
        self.receiver.update(ft.message(T_MINJI, "예산 초과"))
        self.assertEqual((self.doc("APR-0001")["status"], len(queued)), ("rejected", 1))

    def test_what_is_written_right_after_an_answer_is_no_work_for_the_click_workers(self):
        ran = []
        self.receiver.clicks = SimpleNamespace(submit=lambda fn, *a, **kw: ran.append((fn, a)) or True)   # busy: later
        queued = []
        self.receiver.messages = SimpleNamespace(submit=lambda fn, *a, **kw: queued.append(a) or True)
        asked = self.questions.ask(T_JUN, None, T_JUN)
        self.receiver.update(ft.message(T_JUN, "54000원"))
        self.receiver.update(ft.message(T_JUN, "그리고 지난달 것도 알려줘"))
        for fn, a in ran:
            fn(*a)
        self.assertEqual((asked.result(0), len(queued), self.agent.runs), ("54000원", 1, []))


class RateLimitTests(TelegramBase):
    def setUp(self):
        super().setUp()
        self.slept = []
        patch = mock.patch("time.sleep", self.slept.append)
        patch.start()
        self.addCleanup(patch.stop)

    def limited(self, method, seconds, after=0, times=1):
        """The API refuses `times` calls of `method` after the first `after`."""
        real, left = self.api.call, [after, times]

        def call(name, http_timeout=None, **params):
            if name == method:
                if left[0]:
                    left[0] -= 1
                elif left[1]:
                    left[1] -= 1
                    raise TelegramError(name, f"Too Many Requests: retry after {seconds}", 429, seconds)
            return real(name, http_timeout, **params)
        self.api.call = call

    def test_an_answer_waits_the_limit_out_and_each_part_arrives_once(self):
        self.agent.run = lambda prompt, ctx, model=None: AgentOutcome(
            True, "\n".join(f"- 줄 {i} " + "가" * 50 for i in range(150)), [], [])
        self.limited("sendMessage", 7, after=1)
        self.assertEqual(self.send(ft.message(T_JUN, "지출 다 보여줘")), "ask")
        lines = "\n".join(m["text"] for m in self.api.sent_to(T_JUN)).split("\n")
        self.assertEqual((self.slept, [int(x.split()[2]) for x in lines]), ([7], list(range(150))))

    def test_a_card_edit_waits_and_a_progress_edit_does_not(self):
        self.limited("editMessageText", 2, times=2)
        self.tg.update(T_JUN, "5", Card("t", "t"))
        self.assertEqual((self.slept, len(self.api.named("editMessageText"))), ([2, 2], 1))
        self.limited("editMessageText", 2)
        with self.assertRaises(TelegramError):
            self.tg.edit_text(T_JUN, "5", "진행 중")
        self.assertEqual(self.slept, [2, 2])

    def test_the_wait_is_bounded(self):
        for seconds in (3600, 25):
            with self.subTest(seconds=seconds):
                self.slept.clear()
                self.limited("sendMessage", seconds, times=9)
                with self.assertRaises(TelegramError):
                    self.tg.send_dm(T_JUN, "답이에요")
                self.assertLessEqual(sum(self.slept), 60)


class MessageFlowTests(TelegramBase):
    def test_dm_receipt_becomes_an_expense_and_a_card_for_the_spender(self):
        photo = ft.message(T_JUN, "회의 커피", photo=True)
        self.assertTrue(self.receiver.update(photo))
        flow, prompt, model = self.l1.runs[0]
        self.assertEqual((flow, model), ("receipt", "claude-haiku-5-5"))
        self.assertIn("posted a receipt in Telegram on", prompt)
        self.assertEqual(self.l1.ctxs[0].attachment,
                         f"attachments/receipts/2026/12/{hashlib.sha256(IMAGE).hexdigest()}.jpg")
        self.assertEqual(self.api.named("getFile"), [{"file_id": "receipt"}])   # the largest size of the photo
        self.assertEqual(self.doc("EXP-20261207-01")["owner"], "@jun")
        reaction = self.api.named("setMessageReaction")[0]
        self.assertEqual((reaction["chat_id"], reaction["message_id"], reaction["reaction"][0]["emoji"]),
                         (T_JUN, photo["message"]["message_id"], "\N{EYES}"))
        card, reply = self.api.sent_to(T_JUN)[-2:]
        self.assertIn("<b>", card["text"])
        self.assertIn("EXP-20261207-01", card["text"])
        self.assertEqual((card["parse_mode"], [fakes.unstamped(b) for b in self.api.buttons(card)]),
                         ("HTML", ["a::expense_confirm:EXP-20261207-01", "a::expense_fix:EXP-20261207-01"]))
        self.assertIn("EXP-20261207-01</code> 카페 12,000원", reply["text"])
        self.assertNotIn("reply_parameters", reply)                              # a DM: no reply reference
        self.assertEqual(fakes.git_status(self.root), "")

    def test_dm_task_uses_handles_and_records_telegram_as_source(self):
        def make_task(tb):
            tb.create_record({"type": "task", "title": "견적서 보내기", "owner": "@seoyeon", "date": "2026-12-07",
                              "fields": {"due": "2026-12-11"}, "body": "## 할 일\n\n견적서"})
        self.agent.behaviour = make_task
        text = "서연 견적서 금요일까지"
        upd = ft.message(T_MINJI, text, entities=[ft.mention_entity(text, "서연", uid=T_SEO)])
        self.assertEqual(self.send(upd), "task")
        flow, prompt, _ = self.agent.runs[0]
        self.assertIn("@seoyeon 견적서 금요일까지", prompt)
        self.assertIn("source telegram", prompt)
        task = self.doc("TASK-0001")
        self.assertEqual((task["source"], task["requested_by"]), ("telegram", "@minji"))
        self.assertEqual(self.state.card("TASK-0001")[0], T_SEO)                # its private chat
        card = self.api.sent_to(T_SEO)[0]
        self.assertEqual(self.api.buttons(card)[0], "a::task_accept:TASK-0001")
        self.assertTrue(any("via Telegram for @minji" in line for line in fakes.git_log(self.root)))

    def test_unregistered_mention_is_refused_with_the_telegram_column(self):
        text = "누구 견적서 금요일까지"
        upd = ft.message(T_MINJI, text, entities=[ft.mention_entity(text, "누구", uid="6000000009")])
        self.assertEqual(self.send(upd), "task")
        self.assertEqual(self.agent.runs, [])
        self.assertIn("Telegram ID", self.api.sent_to(T_MINJI)[-1]["text"])

    def test_unknown_person_is_asked_to_register_and_start_tells_the_id(self):
        self.send(ft.message("6000000009", "안녕"))
        self.assertIn("<code>Telegram ID</code> 칸", self.api.sent_to("6000000009")[-1]["text"])
        self.receiver.update(ft.message("6000000009", "/start"))
        self.assertIn("<code>6000000009</code>", self.api.sent_to("6000000009")[-1]["text"])
        self.assertEqual(self.agent.runs, [])

    def test_group_needs_a_mention_and_gets_a_reply(self):
        plain = ft.message(T_JUN, "점심 뭐 먹지", chat=GROUP, kind="supergroup")
        self.assertIsNone(self.send(plain))
        text = f"@{ft.BOT_NAME} 지난달 회의비 얼마 썼어?"
        asked = ft.message(T_JUN, text, chat=GROUP, kind="supergroup",
                           entities=[ft.mention_entity(text, f"@{ft.BOT_NAME}")])
        self.assertEqual(self.send(asked), "ask")
        self.assertNotIn(ft.BOT_NAME, self.agent.runs[0][1])
        self.assertIn("지난달 회의비 얼마 썼어?", self.agent.runs[0][1])
        reply = self.api.sent_to(GROUP)[-1]
        self.assertEqual(reply["reply_parameters"]["message_id"], asked["message"]["message_id"])
        # a reply to one of the bot's messages counts as addressed too
        answer = ft.message(T_JUN, "그럼 이번 달은?", chat=GROUP, kind="supergroup",
                            reply_to={"message_id": 5, "from": {"id": int(ft.BOT_ID), "is_bot": True}})
        self.assertTrue(self.tg.incoming(answer["message"]).addressed)

    def test_bots_and_service_messages_are_ignored(self):
        self.assertIsNone(self.tg.incoming(ft.message("123456", "hi", bot=True)["message"]))
        self.assertIsNone(self.tg.incoming(ft.message(T_JUN, None)["message"]))      # e.g. a new member joined

    def test_ask_user_takes_the_next_dm_message_as_the_answer(self):
        ctx = RunContext(flow="receipt", requester="@jun", requester_user=T_JUN, channel=T_JUN, thread=None,
                         today=dt.date(2026, 12, 7), platform="telegram",
                         say=lambda text: self.sec.say(T_JUN, text))
        tb = Toolbox(self.store, self.people, self.config(), ctx, self.questions, ask_timeout=5)
        result = {}
        worker = threading.Thread(target=lambda: result.update(asyncio.run(tb.ask_user({"question": "결제 수단은요?"}))))
        worker.start()
        for _ in range(500):    # the question is registered just before it is posted: wait for both
            if self.questions.waiting(T_JUN, None, T_JUN) and self.api.sent_to(T_JUN):
                break
            time.sleep(0.01)
        self.assertIn('<a href="tg://user?id=5000000002">@jun</a> 결제 수단은요?', self.api.sent_to(T_JUN)[-1]["text"])
        self.assertEqual(self.send(ft.message(T_SEO, "저 아니에요")), "ask")      # someone else's DM: not the answer
        self.assertEqual(self.send(ft.message(T_JUN, "법인카드요")), "answer")
        worker.join(5)
        self.assertIn("@jun answered: 법인카드요", result["content"][0]["text"])

    def test_long_messages_are_split_for_telegram(self):
        text = "\n".join(f"- 줄 {i} " + "가" * 50 for i in range(200))
        self.sec.say(T_JUN, text)
        parts = self.api.sent_to(T_JUN)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p["text"]) <= 4096 for p in parts))
        self.assertEqual("\n".join(p["text"] for p in parts), text)

    def test_html_the_platform_refuses_goes_out_as_plain_text(self):
        self.api.fail["sendMessage"] = TelegramError("sendMessage", "Bad Request: can't parse entities")
        self.sec.say(T_JUN, "**굵게** 보내기")
        self.assertEqual(self.api.sent_to(T_JUN)[-1], {"chat_id": T_JUN, "text": "굵게 보내기",
                                                       "link_preview_options": {"is_disabled": True}})


class CardTests(TelegramBase):
    def test_neutral_markup_as_telegram_html(self):
        self.assertEqual(to_html(f"**굵게** `a<b>` <@{T_JUN}> & <@U0X>", self.people.handle_for),
                         '<b>굵게</b> <code>a&lt;b&gt;</code> <a href="tg://user?id=5000000002">@jun</a> &amp; '
                         '&lt;@U0X&gt;')
        self.assertEqual(to_html("`**코드**`"), "<code>**코드**</code>")         # nothing nests inside code

    def test_card_and_keyboard(self):
        sent = self.messenger.send_dm(T_MINJI, cards.approval_card(APPROVAL, APPROVAL_BODY))
        msg = self.api.sent_to(T_MINJI)[-1]
        self.assertEqual(sent.channel, T_MINJI)
        self.assertTrue(msg["text"].startswith("<b>품의 승인 요청 APR-0001 노트북 구매</b>"))
        self.assertIn("<b>1,500,000원</b>", msg["text"])
        self.assertEqual([fakes.unstamped(b) for b in self.api.buttons(msg)],
                         ["c::approval_approve:APR-0001", "a::approval_reject:APR-0001"])
        self.messenger.update(sent.channel, sent.message, cards.task_card(TASK).closed("완료 — 2026-12-08 10:00"))
        edit = self.api.named("editMessageText")[-1]
        self.assertEqual(edit["reply_markup"], {"inline_keyboard": []})        # closed: buttons removed
        self.assertTrue(edit["text"].endswith("<i>완료 — 2026-12-08 10:00</i>"))
        self.api.fail["editMessageText"] = TelegramError("editMessageText", "Bad Request: message is not modified")
        self.messenger.update(sent.channel, sent.message, cards.task_card(TASK))   # same text again: fine

    def test_edit_text_replaces_a_plain_message(self):
        """The progress message (progress.py): editMessageText with the text as HTML; "not modified" is fine."""
        sent = self.messenger.send_dm(T_MINJI, "접수했어요")
        self.messenger.edit_text(sent.channel, sent.message, "**끝**났어요")
        edit = self.api.named("editMessageText")[-1]
        self.assertEqual((edit["text"], edit["parse_mode"], edit["message_id"]), ("<b>끝</b>났어요", "HTML",
                                                                                 int(sent.message)))
        self.api.fail["editMessageText"] = TelegramError("editMessageText", "Bad Request: message is not modified")
        self.messenger.edit_text(sent.channel, sent.message, "**끝**났어요")

    def test_callback_data_fits_in_64_bytes(self):
        store = self.tg.callbacks
        short = encode(store, "a", "task_done", "TASK-0001")
        self.assertEqual(decode(store, short), ("a", "", "task_done", "TASK-0001"))
        value = "EXP-20261207-01|" + "x" * 80
        long = encode(store, "y", "calendar_fill", value, card="123456")
        self.assertLessEqual(len(long.encode()), CALLBACK_LIMIT)
        self.assertEqual(decode(store, long), ("y", "123456", "calendar_fill", value))
        self.assertEqual(decode(store, "a::triage_owner:MTG-1|3|@jun"), ("a", "", "triage_owner", "MTG-1|3|@jun"))
        self.assertIsNone(decode(store, "a::#unknown"))
        self.assertIsNone(decode(store, "other:thing"))
        # a forgotten token: the clicker is told, nothing runs
        outcome, qid = self.click(T_JUN, "a::#unknown", T_JUN, 5)
        self.assertEqual(outcome, "stale")
        self.assertIn("오래된 버튼", self.answers(qid)[0]["text"])

    def test_history_stands_in_for_reading_a_reply_chain(self):
        first = ft.message(T_JUN, "견적 언제 보내요?", chat=GROUP, kind="group", mid=11)
        second = ft.message(T_SEO, "금요일까지요", chat=GROUP, kind="group", mid=12,
                            reply_to={"message_id": 11, "from": ft.user(T_JUN)})
        for u in (first, second):
            self.tg.incoming(u["message"])
        said = self.messenger.read_conversation(GROUP, "reply:12")
        self.assertEqual([s.text for s in said], ["견적 언제 보내요?", "금요일까지요"])
        self.assertEqual([s.text for s in self.messenger.read_channel(GROUP, 0)], ["견적 언제 보내요?", "금요일까지요"])
        h = History(per_chat=2, chats=1)
        for n in range(3):
            h.add("a", SimpleNamespace(id=str(n), time=n), None)
        h.add("b", SimpleNamespace(id="x", time=1), None)
        self.assertEqual((h.since("a", -1, 10), [s.id for s in h.since("b", 0, 10)]), ([], ["x"]))

    def test_download_limits(self):
        self.assertEqual(self.tg.download(FileRef(id="receipt", size=10)), IMAGE)
        dest = self.root / "voice.ogg"
        self.messenger.download_to(FileRef(id="receipt"), dest, 100)               # the streaming path, via hub
        self.assertEqual(dest.read_bytes(), IMAGE)
        with self.assertRaises(ValueError):
            self.tg.download_to(FileRef(id="receipt", size=10), dest, 5)
        with self.assertRaises(ValueError):
            self.tg.download(FileRef(id="big", size=MAX_DOWNLOAD + 1))
        self.api.files["huge"] = b"x" * 10
        self.api.call = (lambda orig: lambda method, **kw: ({"file_path": "photos/huge.jpg", "file_size": MAX_DOWNLOAD + 1}
                                                            if method == "getFile" else orig(method, **kw)))(self.api.call)
        with self.assertRaises(ValueError):
            self.tg.download(FileRef(id="huge"))


class ButtonTests(TelegramBase):
    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        fakes.write_record(self.root, "tasks", dict(TASK), "# 견적서 보내기\n\n## 할 일\n\n견적서\n")
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        self.card_chat, self.card_message = self.state.card("APR-0001")
        self.assertEqual(self.card_chat, T_MINJI)

    def approve(self, uid):
        """Press [승인] on the card, then [승인] on the "승인할까요?" message, as `uid`."""
        outcome, qid = self.click(uid, "c::approval_approve:APR-0001", self.card_chat, self.card_message)
        self.assertEqual(outcome, "asked")
        prompt = self.api.sent_to(self.card_chat)[-1]
        self.assertIn("승인할까요?", prompt["text"])
        self.assertEqual(prompt["reply_parameters"]["message_id"], int(self.card_message))
        yes, no = self.api.buttons(prompt)
        self.assertEqual((yes, no), (f"y:{self.card_message}:approval_approve:APR-0001", "n:"))
        self.assertEqual(self.answers(qid), [{"callback_query_id": qid}])   # the spinner stops, nothing written
        return self.click(uid, yes, self.card_chat, self.api.messages[-1]["message_id"])

    def test_wrong_person_is_refused_by_actions(self):
        before = self.store.path_of("APR-0001").read_text(encoding="utf-8")
        sent = len(self.api.named("sendMessage"))
        outcome, qid = self.click(T_SEO, "c::approval_approve:APR-0001", self.card_chat, self.card_message)
        self.assertEqual(outcome, "denied")
        self.assertEqual(len(self.api.named("sendMessage")), sent)            # no question, so no amount shown
        self.assertEqual(self.api.named("editMessageText"), [])
        alert = self.answers(qid)[0]
        self.assertEqual((alert["text"], alert["show_alert"]), ("이 버튼은 @minji만 누를 수 있어요 (승인자).", True))
        self.assertEqual(self.store.path_of("APR-0001").read_text(encoding="utf-8"), before)
        # skipping the question (a hand-made callback) is refused the same way
        outcome, _ = self.click(T_SEO, "a::approval_approve:APR-0001", self.card_chat, self.card_message)
        self.assertEqual(outcome, "denied")
        outcome, qid = self.click(T_MINJI, "a::task_accept:TASK-0001", T_SEO, 5)
        self.assertIn("@seoyeon만", self.answers(qid)[0]["text"])
        self.assertEqual(self.doc("TASK-0001")["status"], "proposed")

    def test_approver_click_sets_decided_by_through_the_same_handler(self):
        outcome, qid = self.approve(T_MINJI)
        self.assertEqual(outcome, "ok")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"], d["decided_at"], d["reviewed_by"]),
                         ("approved", "@minji", "2026-12-08 14:30", "@minji"))
        self.assertIn("APR-0001 approved by @minji", fakes.git_log(self.root)[0])
        card_edit = next(e for e in self.api.named("editMessageText") if e["message_id"] == int(self.card_message))
        self.assertEqual(card_edit["reply_markup"], {"inline_keyboard": []})
        self.assertIn("승인됨 — @minji", card_edit["text"])
        self.assertEqual(self.api.named("editMessageText")[-1]["text"], "처리했어요.")
        self.assertIn("승인됐어요", self.api.sent_to(T_SEO)[-1]["text"])
        self.assertEqual(len(self.answers(qid)), 1)                           # answered exactly once
        # the card's button again: the record moved on, so there is nothing to confirm and the handler says so
        outcome, qid = self.click(T_MINJI, "c::approval_approve:APR-0001", self.card_chat, self.card_message)
        self.assertEqual(outcome, "stale")
        self.assertIn("이미 처리됐어요", self.answers(qid)[0]["text"])

    def test_cancel_on_the_confirm_message(self):
        prompt = self.ask()
        outcome, _ = self.click(T_MINJI, "n:", self.card_chat, prompt)
        self.assertEqual(outcome, "cancelled")
        self.assertEqual(self.api.named("editMessageText")[-1], {"chat_id": self.card_chat, "message_id": prompt,
                                                                 "text": "취소했어요.",
                                                                 "reply_markup": {"inline_keyboard": []}})
        self.assertEqual(self.doc("APR-0001")["status"], "requested")

    def ask(self):
        """@minji presses [승인]: the message id of the question."""
        self.assertEqual(self.click(T_MINJI, "c::approval_approve:APR-0001", self.card_chat, self.card_message)[0], "asked")
        return self.api.messages[-1]["message_id"]

    def test_yes_and_no_count_only_on_a_question_and_for_the_person_asked(self):
        yes = f"y:{self.card_message}:approval_approve:APR-0001"
        for user in (T_MINJI, T_SEO, "6000000009"):                           # the card itself is no question
            for data in ("n:", yes):
                self.assertEqual(self.click(user, data, self.card_chat, self.card_message)[0], "stale")
        prompt = self.ask()
        for user in (T_SEO, "6000000009"):
            for data in ("n:", yes):
                outcome, qid = self.click(user, data, self.card_chat, prompt)
                self.assertEqual(outcome, "denied")
                self.assertTrue(self.answers(qid)[0]["text"])
        self.assertEqual(self.api.named("editMessageText"), [])
        self.assertEqual(self.doc("APR-0001")["status"], "requested")
        # what was asked is what counts, whatever the callback says, and it counts once
        self.assertEqual(self.click(T_MINJI, "y:1:task_drop:TASK-0001", self.card_chat, prompt)[0], "ok")
        self.assertEqual((self.doc("APR-0001")["status"], self.doc("TASK-0001")["status"]), ("approved", "proposed"))
        self.assertEqual(self.click(T_MINJI, "n:", self.card_chat, prompt)[0], "stale")
        self.assertEqual(self.api.named("editMessageText")[-1]["text"], "처리했어요.")

    def test_a_question_survives_a_restart(self):
        prompt = self.ask()
        self.tg.callbacks = CallbackStore(self.tg.callbacks.path)
        self.assertEqual(self.click(T_MINJI, "n:", self.card_chat, prompt)[0], "cancelled")

    def test_a_stranger_in_a_group_reads_nothing_through_the_question(self):
        for data in ("c::task_drop:TASK-0001", "c::approval_approve:APR-0001"):
            self.assertEqual(self.click("6000000009", data, GROUP, 5)[0], "denied")
        self.assertEqual(self.api.sent_to(GROUP), [])

    def test_reject_reason_is_asked_in_a_message(self):
        outcome, qid = self.click(T_MINJI, "a::approval_reject:APR-0001", self.card_chat, self.card_message)
        self.assertEqual(outcome, "modal")
        prompt = self.api.sent_to(self.card_chat)[-1]
        self.assertIn("<b>왜 반려하나요?</b>", prompt["text"])
        self.assertEqual(prompt["reply_parameters"]["message_id"], int(self.card_message))
        self.assertEqual(self.send(ft.message(T_MINJI, "예산 초과, 다음 분기에")), "form")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"]), ("rejected", "@minji"))
        self.assertIn("반려됨 — @minji", self.api.named("editMessageText")[-1]["text"])
        self.assertIn("반려됐어요", self.api.sent_to(T_SEO)[-1]["text"])
        self.assertEqual(self.send(ft.message(T_MINJI, "고마워요")), "ask")     # the next message is a message again

    def test_blocked_form_round_trip_only_takes_the_clickers_answer(self):
        self.assertEqual(self.actions.send_card("TASK-0001"), "sent")
        chat, msg = self.state.card("TASK-0001")
        self.click(T_SEO, "a::task_blocked:TASK-0001", chat, msg)
        self.assertIn("무엇이 막혔나요?", self.api.sent_to(chat)[-1]["text"])
        # someone else pressing it is refused, and their next message stays a message: forms wait per clicker
        outcome, qid = self.click(T_MINJI, "a::task_blocked:TASK-0001", chat, msg)
        self.assertEqual(outcome, "denied")
        self.assertIn("@seoyeon만", self.answers(qid)[0]["text"])
        self.assertEqual(self.send(ft.message(T_MINJI, "대기")), "ask")
        self.assertEqual(self.doc("TASK-0001")["status"], "proposed")
        self.assertEqual(self.send(ft.message(T_SEO, "고객 답장 대기")), "form")
        d = self.doc("TASK-0001")
        self.assertEqual((d["status"], d["blocked_reason"]), ("blocked", "고객 답장 대기"))
        self.assertIn("막힌 이유: 고객 답장 대기", self.api.sent_to(T_MINJI)[-1]["text"])


class BriefTests(TelegramBase):
    root_factory = staticmethod(fakes.real_repo)

    def test_brief_dms_mention_people_by_telegram_id(self):
        from bot.scheduler import Scheduler
        cfg = self.root / "aljal.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace('channel = "#ops"', f'channel = "{GROUP}"'),
                       encoding="utf-8")
        ctx = RunContext(flow="t", requester="@minji", requester_user=T_MINJI, channel=T_MINJI, thread=None,
                         today=dt.date(2026, 12, 7), platform="telegram")
        r = Toolbox(self.store, self.people, self.config(), ctx).create_record({
            "type": "task", "title": "견적서를 고객사에 보내기", "owner": "@seoyeon", "date": "2026-12-07",
            "fields": {"due": "2026-12-08"}, "body": "## 할 일\n\n견적서\n\n## 완료 기준\n\n발송"})
        self.assertNotIn("is_error", r, r)
        sched = Scheduler(self.store, self.people.own(), self.messenger, self.state, self.config,
                          clock=fakes.fixed_clock(day=8, hour=8, minute=30))
        self.assertGreaterEqual(sched.morning_brief(), 2)
        team = self.api.sent_to(GROUP)[0]["text"]
        mine = self.api.sent_to(T_SEO)[0]["text"]
        self.assertTrue(team.startswith("<b>아침 브리핑 "), team[:200])
        self.assertIn('<a href="tg://user?id=5000000003">@seoyeon</a> TASK-0001', mine)
        self.assertNotIn("U0SEO", mine)
        self.assertEqual(sched.remind_due(), ["due:TASK-0001:2026-12-08:today"])
        self.assertEqual(self.api.buttons(self.api.sent_to(T_SEO)[-1])[0], "a::task_accept:TASK-0001")


class ReceivingTests(TelegramBase):
    def test_webhook_secret(self):
        verify = check_secret("s" * 32)
        self.assertTrue(verify({"x-telegram-bot-api-secret-token": "s" * 32}, b"{}"))
        self.assertFalse(verify({"X-Telegram-Bot-Api-Secret-Token": "nope"}, b"{}"))
        self.assertFalse(verify({}, b"{}"))

    def test_long_polling_hands_updates_over_in_order(self):
        stop = threading.Event()
        seen = []
        self.receiver.update = lambda u, block=False, timeout=None: seen.append(u["update_id"]) or stop.set() or True
        self.api.updates = [[{"update_id": 41, "message": {}}, {"update_id": 42, "message": {}}]]
        poll(self.api, self.receiver, stop, seconds=0)
        self.assertEqual(seen, [41, 42])
        self.assertEqual(self.api.calls[0], ("deleteWebhook", {"drop_pending_updates": False}))
        self.assertEqual(self.api.named("getUpdates")[0]["allowed_updates"], ["message", "callback_query"])

    def test_polling_backs_off_on_errors(self):
        stop = threading.Event()
        self.api.fail["getUpdates"] = TelegramError("getUpdates", "Conflict: terminated by other getUpdates", 409, 0)
        self.api.call = (lambda orig: lambda method, **kw: (stop.set() if method == "getUpdates"
                                                            and len(self.api.named("getUpdates")) else None)
                         or orig(method, **kw))(self.api.call)
        with self.assertLogs("bot.telegram_adapter", "WARNING"):
            poll(self.api, self.receiver, stop, seconds=0)

    def test_full_pool_says_so(self):
        busy = Receiver(self.tg, self.inbox, messages=SimpleNamespace(submit=lambda *a, **k: False))
        self.assertFalse(busy.update(ft.message(T_JUN, "안녕")))
        self.assertTrue(busy.update({"update_id": 1, "edited_message": {}}))     # not ours: nothing to do


class SettingsTests(unittest.TestCase):
    def test_telegram_and_several_messengers(self):
        root = fakes.make_repo(with_git=False)
        env = {"MESSENGER": "slack, Telegram", "SLACK_BOT_TOKEN": "x", "SLACK_APP_TOKEN": "y",
               "TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_WEBHOOK_SECRET": "a" * 32, "RECORDS_DIR": str(root),
               "ANTHROPIC_API_KEY": "k", "TELEGRAM_WEBHOOK_URL": "https://bot.example.com/hooks/telegram"}
        s = load_settings(env)
        self.assertEqual((s.messenger, s.platforms, s.telegram_bot_token), ("slack", ("slack", "telegram"), "123:abc"))
        self.assertEqual((s.webhook_port, s.telegram_webhook_secret), (8080, "a" * 32))
        self.assertNotIn("TELEGRAM_BOT_TOKEN", env)
        self.assertNotIn("TELEGRAM_WEBHOOK_SECRET", env)
        import dataclasses
        self.assertEqual(dataclasses.replace(s, messenger="telegram").state_db.name, "state-telegram.db")
        base = {"RECORDS_DIR": str(root), "TELEGRAM_BOT_TOKEN": "1:a"}
        for bad in ({"MESSENGER": "slack,telegram"},                               # Slack tokens missing
                    {"MESSENGER": "telegram,teams"},
                    {"MESSENGER": "telegram", "TELEGRAM_WEBHOOK_URL": "http://insecure"},
                    {"MESSENGER": "telegram", "TELEGRAM_WEBHOOK_SECRET": "short"}):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                load_settings({**base, **bad})
        self.assertEqual(load_settings({**base, "MESSENGER": "telegram"}).platforms, ("telegram",))

    def test_prompt_names_telegram(self):
        p = system_prompt("telegram")
        self.assertIn("inside a Telegram bot", p)
        self.assertIn("**bold**", p)

    def test_agent_may_not_read_the_telegram_state_db(self):
        from bot import repo_tools
        root = fakes.make_repo()
        (root / ".aljal").mkdir(exist_ok=True)
        for name in ("state-telegram.db", "state-telegram.db-journal", "state-telegram.db-wal"):
            (root / ".aljal" / name).write_text("secret")
            self.assertIsNone(repo_tools.resolve(root, f".aljal/{name}"))
            self.assertTrue(repo_tools.read_file(root, {"path": f".aljal/{name}"}).get("is_error"))


class MultiMessengerTests(unittest.TestCase):
    """MESSENGER=slack,telegram: one store, a core per platform, DMs to each person's first messenger."""

    def setUp(self):
        from bot.main import build
        from bot.slack_adapter import SlackMessenger
        self.root = fakes.make_repo()
        path = self.root / "records/inventory/INV-PEOPLE.md"   # @seoyeon is on Telegram only
        path.write_text(path.read_text(encoding="utf-8").replace("| U0SEO |", "| |"), encoding="utf-8")
        self.slack_api, self.tg_api = fakes.FakeSlack(), ft.FakeBotAPI()
        own = {"slack": SlackMessenger(self.slack_api, "UBOT"),
               "telegram": TelegramMessenger(self.tg_api, CallbackStore(self.root / ".aljal/state-telegram.db"),
                                             bot_id=ft.BOT_ID, username=ft.BOT_NAME)}
        self.routed = {n: Routed(m) for n, m in own.items()}
        wire(self.routed)
        settings = Settings("x", "y", self.root, messengers=("slack", "telegram"))
        store = RecordStore(self.root)
        self.bots = {}
        for name in ("slack", "telegram"):
            import dataclasses
            self.bots[name] = build(dataclasses.replace(settings, messenger=name), self.routed[name], store=store,
                                    order=settings.platforms)
            self.routed[name].people = self.bots[name].people
            self.bots[name].actions.clock = fakes.fixed_clock(hour=14, minute=30)
        self.assertIs(self.bots["slack"].store, self.bots["telegram"].store)
        self.assertEqual(self.bots["telegram"].state.path.name, "state-telegram.db")

    def test_telegram_request_reaches_the_slack_approver_and_back(self):
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)   # @seoyeon asks, @minji approves
        tg = self.bots["telegram"]
        self.assertEqual(tg.actions.send_card("APR-0001"), "sent")
        channel, message = tg.state.card("APR-0001")
        self.assertEqual(channel, "slack:DU0MINJI")                    # @minji's first messenger is Slack
        self.assertEqual(self.tg_api.named("sendMessage"), [])
        posted = self.slack_api.named("chat_postMessage")[-1]
        self.assertEqual(posted["channel"], "DU0MINJI")
        # the approver presses [승인] in Slack: the Slack core checks her Slack ID and writes
        from bot.messenger import Click
        outcome = self.bots["slack"].actions.on_click(Click("approval_approve", "APR-0001", "U0MINJI", "DU0MINJI",
                                                            message))
        self.assertEqual(outcome, "ok")
        self.assertEqual(self.bots["slack"].store.read("APR-0001")[0]["decided_by"], "@minji")
        # the requester hears it on Telegram, the only messenger she has
        self.assertIn("승인됐어요", self.tg_api.sent_to(T_SEO)[-1]["text"])
        # a Telegram id never passes a check in the Slack core
        self.assertFalse(self.bots["slack"].people.is_person(T_MINJI, "@minji"))

    def test_each_scheduler_reaches_only_its_own_people(self):
        self.assertEqual([p.handle for p in self.bots["slack"].scheduler.people.reachable()],
                         ["@minji", "@jun"])
        self.assertEqual([p.handle for p in self.bots["telegram"].scheduler.people.reachable()], ["@seoyeon"])

    def test_closing_a_routed_card_edits_it_where_it_is(self):
        tg = self.routed["telegram"]
        sent = tg.send_dm("slack:U0MINJI", Card("x", "**x**"))
        tg.update(sent.channel, sent.message, Card("x", "**x**").closed("끝"))
        self.assertEqual(self.slack_api.named("chat_update")[-1]["channel"], "DU0MINJI")


if __name__ == "__main__":
    unittest.main()
