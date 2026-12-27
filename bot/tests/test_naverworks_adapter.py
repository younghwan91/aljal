"""NAVER WORKS end to end with a fake API client: the adapter, hub's stand-ins, then the same core as every platform.

Callbacks go Receiver -> NaverWorksMessenger.incoming / on_click -> hub.Inbox -> Secretary.on_message or
Actions.on_click / on_form, the handlers every platform uses.
"""
import dataclasses
import hashlib
import json
import threading
import unittest
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from bot import approvals, cards
from bot.actions import Actions
from bot.agent import PendingQuestions, system_prompt
from bot.config import ApprovalRules, Settings, load_app_config, load_settings
from bot.hub import Inbox, Routed, wire
from bot.main import Secretary
from bot.messenger import Card, FileRef
from bot.naverworks import render, verify
from bot.naverworks.api import NaverWorksError
from bot.naverworks_adapter import (EDIT_WINDOW, WEBHOOK_PATH, CardStore, NaverWorksMessenger, Receiver, Spool,
                                    endpoint, private_key)
from bot.people import People
from bot.store import RecordStore, State
from bot.tests import fake_naverworks as fw
from bot.tests import fakes
from bot.tests.fakes import N_JUN, N_MINJI, N_SEO
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, TASK
from bot.tests.test_main import IMAGE, FakeAgent
from bot.webhooks import WebhookServer

ROOM = "300100200"
DM = render.DM_PREFIX


class Inline:
    """Workers that run at once, so tests see the result of a callback when event() returns."""

    def submit(self, fn, *args, block=False, timeout=None):
        fn(*args)
        return True


class Clock:
    def __init__(self, t=1_796_605_200.0):
        self.t = t

    def __call__(self):
        return self.t


class WorksBase(unittest.TestCase):
    root_factory = staticmethod(fakes.make_repo)

    def setUp(self):
        self.root = self.root_factory()
        self.store = RecordStore(self.root)
        self.people = People(self.root, platform="naverworks")
        self.config = lambda: load_app_config(self.root)
        self.api = fw.FakeWorksAPI(files={"F-receipt": (IMAGE, "image/png", "영수증.png")})
        db = self.root / ".aljal/state-naverworks.db"
        self.clock = Clock()
        self.nw = NaverWorksMessenger(self.api, CardStore(db), Spool(self.root / ".aljal/naverworks-files"),
                                      clock=self.clock)
        self.messenger = Routed(self.nw)
        self.messenger.people = self.people
        self.state = State(db)
        self.actions = Actions(self.store, self.people, self.messenger, self.state, self.config,
                               clock=fakes.fixed_clock(hour=14, minute=30))
        self.questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, self.config, self.questions)
        settings = Settings("", "", self.root, receipt_model="claude-haiku-5-5", messenger="naverworks")
        self.l1 = fakes.FakeL1(settings, {"receipt": fakes.expense_answer()})
        self.sec = Secretary(settings, self.store, self.people, self.messenger, self.agent, self.actions,
                             self.questions, self.config, l1_runner=self.l1)
        self.inbox = Inbox(SimpleNamespace(secretary=self.sec, actions=self.actions, people=self.people),
                           self.messenger)
        self.receiver = Receiver(self.nw, self.inbox, frozenset({ROOM}), messages=Inline(), clicks=Inline())
        self.outcomes = []
        for obj, name in ((self.inbox, "message"), (self.inbox, "_answer"), (self.receiver, "message")):
            def record(*args, orig=getattr(obj, name)):
                self.outcomes.append(orig(*args))
                return self.outcomes[-1]
            setattr(obj, name, record)
        orig_click = self.nw.on_click
        self.nw.on_click = lambda event, inbox: self.outcomes.append(orig_click(event, inbox))

    def send(self, body):
        """One callback through the receiver; the flow or click outcome it took."""
        self.assertTrue(self.receiver.event(body))
        return self.outcomes[-1] if self.outcomes else None

    def doc(self, doc_id):
        return self.store.read(doc_id)[0]


class MessageTests(WorksBase):
    def test_dm_question_runs_the_agent_and_answers_in_the_dm(self):
        self.assertEqual(self.send(fw.text(N_JUN, "지난달 회의비 얼마 썼어?")), "ask")
        flow, prompt, _ = self.agent.runs[0]
        self.assertEqual(flow, "ask")
        self.assertIn("지난달 회의비 얼마 썼어?", prompt)
        self.assertEqual(self.api.sent_to(N_JUN)[-1], {"type": "text", "text": "ask 끝"})

    def test_message_id_is_issued_time_and_user(self):
        body = fw.text(N_JUN, "안녕")
        msg = self.nw.incoming(render.parse_event(body))
        self.assertEqual((msg.id, msg.channel, msg.is_dm), (f"{body['issuedTime']}:{N_JUN}", DM + N_JUN, True))

    def test_room_messages_are_read_only_where_configured(self):
        self.assertIsNone(self.send(fw.text(N_JUN, "점심 뭐 먹지", channel="999")))
        self.assertEqual(self.agent.runs, [])
        self.assertEqual([s.text for s in self.messenger.read_channel("999", 0)], ["점심 뭐 먹지"])

    def test_unknown_person_is_asked_to_register_and_id_tells_the_id(self):
        stranger = "ffffffff-0000-4000-8000-000000000009"
        self.send(fw.text(stranger, "안녕"))
        self.assertIn("NAVER WORKS ID", self.api.texts(stranger)[-1])
        self.assertEqual(self.send(fw.text(stranger, "/id")), "id")
        self.assertIn(f"NAVER WORKS ID: {stranger}", self.api.texts(stranger)[-1])
        self.assertEqual(self.agent.runs, [])

    def test_long_messages_are_split(self):
        text = "\n".join(f"- 줄 {i} " + "가" * 50 for i in range(100))
        self.sec.say(DM + N_JUN, text)
        parts = self.api.texts(N_JUN)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 2000 for p in parts))
        self.assertEqual("\n".join(parts), text)

    def test_a_list_full_of_mentions_loses_nothing(self):
        lines = [f"- <@{N_SEO}> TASK-{i:04d} 확인" for i in range(120)]
        self.sec.say(ROOM, "\n".join(lines))
        sent = "\n".join(c["text"] for c in self.api.sent_to(ROOM))
        self.assertEqual(sent, "\n".join(lines).replace(f"<@{N_SEO}>", f'<m userId="{N_SEO}">'))

    def test_mentions_become_native(self):
        self.sec.say(ROOM, f"<@{N_SEO}> 확인해 주세요 **꼭**")
        self.assertEqual(self.api.sent_to(ROOM)[-1]["text"], f'<m userId="{N_SEO}"> 확인해 주세요 꼭')


    def test_an_answer_someone_waits_for_does_not_queue_behind_the_runs(self):
        queued = []
        self.receiver.messages = SimpleNamespace(submit=lambda fn, *a, **kw: queued.append(a) or True)   # all busy
        asked = self.questions.ask(DM + N_JUN, None, N_JUN)
        self.receiver.event(fw.text(N_SEO, "이번 주 지출 알려줘"))
        self.receiver.event(fw.text(N_JUN, "54000원"))
        self.assertEqual((asked.done() and asked.result(), len(queued)), ("54000원", 1))

    def test_what_is_written_right_after_an_answer_is_no_work_for_the_click_workers(self):
        ran = []
        self.receiver.clicks = SimpleNamespace(submit=lambda fn, *a, **kw: ran.append((fn, a)) or True)   # busy: later
        queued = []
        self.receiver.messages = SimpleNamespace(submit=lambda fn, *a, **kw: queued.append(a) or True)
        asked = self.questions.ask(DM + N_JUN, None, N_JUN)
        self.receiver.event(fw.text(N_JUN, "54000원"))
        self.receiver.event(fw.text(N_JUN, "그리고 지난달 것도 알려줘"))
        for fn, a in ran:
            fn(*a)
        self.assertEqual((asked.result(0), len(queued), self.agent.runs), ("54000원", 1, []))

    def test_record_text_calls_nobody(self):
        for name in ('<m userId="all">', '<**m userId="all">**', '<`m userId="all">`', "<@all>", "<`@ALL`>"):
            with self.subTest(name):
                self.nw.post(ROOM, Card("x", f"**품의** {name}", (f"구매처: {name}",), footer=name))
                self.nw.post(ROOM, f"구매처: {name}")
                for text in self.api.texts(ROOM)[-2:]:
                    self.assertNotIn("<m", text)


class ManyButtonsTests(WorksBase):
    """A button template holds 10 buttons; a card with more goes out in several messages."""

    MTG = "MTG-20261207-01"

    def setUp(self):
        super().setUp()
        path = self.root / "records/inventory/INV-PEOPLE.md"
        lines = path.read_text(encoding="utf-8").rstrip("\n").split("\n")
        row = next(x for x in lines if x.startswith("| @jun |"))
        lines += [row.replace("@jun", f"@p{i}").replace("0a000000", f"0b00000{i}") for i in range(8)]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        fakes.write_record(self.root, "meetings", {
            "type": "meeting", "id": self.MTG, "title": "주간", "date": "2026-12-07", "owner": "@minji",
            "status": "draft", "created_by": "agent", "reviewed_by": "", "attendees": ["@minji"]})
        item = {"detail": "", "quote": "", "volunteer": "", "owner": "", "due": "", "due_text": "", "state": "open",
                "task": ""}
        self.actions.triage.offer(self.MTG, [{**item, "title": "견적 받기"}, {**item, "title": "장소 예약"}], "@minji",
                                  N_MINJI)

    def buttons(self):
        """label -> postback of every button now on the messages sent to @minji."""
        shown = {}
        ids = iter(range(10 ** 6))
        for name, p in self.api.calls:
            if name == "send_to_user" and p["user"] == N_MINJI:
                shown[self.first + next(ids)] = p["content"]
            elif name == "update_user_message":
                shown[int(p["message"])] = p["content"]
        return {a["label"]: a["postback"] for c in shown.values() for a in c.get("actions", [])
                if a["type"] == "message"}

    @property
    def first(self):
        return int(self.actions.triage.book.card(self.MTG)[1])

    def test_every_button_of_a_long_card_can_be_pressed(self):
        want = [b.label for b in self.actions.triage.card(self.MTG).buttons]
        self.assertGreater(len(want), 10)
        self.assertEqual(sorted(self.buttons()), sorted(want))
        self.assertTrue(all(len(c["actions"]) <= 10 for c in self.api.sent_to(N_MINJI)))
        sent = len(self.api.sent_to(N_MINJI))
        self.send(fw.press(N_MINJI, self.buttons()["@p7"]))
        self.assertEqual(self.actions.triage.book.item(self.MTG, 1).owner, "@p7")
        self.assertEqual(len(self.api.sent_to(N_MINJI)), sent)             # both messages edited, none added
        self.send(fw.press(N_MINJI, self.buttons()["버림"]))               # of the second message: the first card moves on
        self.assertEqual([i.state for i in self.actions.triage.book.items(self.MTG)], ["dropped", "open"])
        self.assertTrue(all("|2" in p for p in self.buttons().values()))   # every button is about the next item now
        self.send(fw.press(N_MINJI, self.buttons()["버림"]))
        self.assertEqual(self.buttons(), {})                               # nothing left to press anywhere


class FileTests(WorksBase):
    def test_dm_image_is_downloaded_first_then_becomes_an_expense(self):
        self.assertEqual(self.send(fw.file(N_JUN, "F-receipt")), "receipt")
        flow, prompt, model = self.l1.runs[0]
        self.assertEqual((flow, model), ("receipt", "claude-haiku-5-5"))
        self.assertEqual(self.l1.ctxs[0].attachment,
                         f"attachments/receipts/2026/12/{hashlib.sha256(IMAGE).hexdigest()}.png")
        self.assertEqual(self.api.named("download_to"), [{"file": "F-receipt"}])   # once, before classifying
        self.assertEqual(self.api.named("download"), [])                          # the core read the spool
        self.assertEqual(self.doc("EXP-20261207-01")["owner"], "@jun")
        self.assertEqual(list((self.root / ".aljal/naverworks-files").iterdir()), [])   # spool cleaned
        card = self.api.sent_to(N_JUN)[-2]
        self.assertEqual(card["type"], "button_template")
        self.assertIn("EXP-20261207-01", card["contentText"])
        self.assertEqual([fakes.unstamped(p.split(":", 2)[2]) for p in self.api.postbacks(card)],
                         ["expense_confirm:EXP-20261207-01", "expense_fix:EXP-20261207-01"])

    def test_file_type_is_known_only_after_download(self):
        self.api.files["F-doc"] = (b"WEBVTT\n\n00:00.000 --> 00:01.000\n\xeb\xaf\xbc\xec\xa7\x80: hi\n", "text/vtt",
                                   "회의.vtt")
        refs = self.nw.fetch_files(render.parse_event(fw.file(N_JUN, "F-doc", kind="file")))
        self.assertEqual((refs[0].name, refs[0].mimetype, refs[0].filetype), ("회의.vtt", "text/vtt", "vtt"))
        dest = self.root / "copy.vtt"
        self.messenger.download_to(refs[0], dest, 1000)
        self.assertEqual(dest.read_bytes(), self.api.files["F-doc"][0])
        with self.assertRaises(ValueError):
            self.nw.download_to(refs[0], dest, 5)
        self.nw.spool.drop("F-doc")
        self.assertEqual(self.nw.download(FileRef(id="F-doc")), self.api.files["F-doc"][0])   # not spooled: the API

    def test_files_of_people_not_in_the_register_are_not_downloaded(self):
        stranger = "ffffffff-0000-4000-8000-000000000009"
        self.send(fw.file(stranger, "F-receipt"))
        self.assertIn("아직 몰라요", self.api.texts(stranger)[-1])
        self.send(fw.file(stranger, "F-receipt", channel=ROOM))
        fakes.set_status(self.root, "@jun", "퇴사 2020-01-01")
        self.send(fw.file(N_JUN, "F-receipt"))
        self.assertIn("아직 몰라요", self.api.texts(N_JUN)[-1])
        self.assertEqual(self.api.named("download_to") + self.api.named("download"), [])

    def test_room_files_outside_receipt_channels_are_not_downloaded(self):
        self.assertIsNone(self.send(fw.file(N_JUN, "F-receipt", channel="999")))
        self.assertEqual(self.api.named("download_to"), [])


class ButtonTests(WorksBase):
    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        fakes.write_record(self.root, "tasks", dict(TASK), "# 견적서 보내기\n\n## 할 일\n\n견적서\n")
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        self.card_chat, self.card_message = self.state.card("APR-0001")

    def card(self):
        return next(c for c in self.api.sent_to(N_MINJI) if "APR-0001" in c.get("contentText", ""))

    def approve(self, user):
        """Press [승인] on the card, then [승인] on the "승인할까요?" template, as `user`."""
        ask, reject = self.api.postbacks(self.card())
        self.assertTrue(ask.startswith("aljal-ask:") and fakes.unstamped(ask).endswith(":approval_approve:APR-0001"))
        self.assertTrue(reject.startswith("aljal:") and fakes.unstamped(reject).endswith(":approval_reject:APR-0001"))
        self.assertEqual(self.send(fw.press(user, ask, label="승인")), "asked")
        prompt = self.api.sent_to(N_MINJI)[-1]
        self.assertEqual(prompt["type"], "button_template")
        self.assertIn("승인할까요?", prompt["contentText"])
        yes, no = self.api.postbacks(prompt)
        self.assertTrue(yes.startswith("aljal-yes:") and no.startswith("aljal-no:"))
        self.prompt_message = self.api.named("send_to_user")[-1]
        return self.send(fw.press(user, yes, label="승인"))

    def test_card_goes_to_the_approvers_naverworks_id(self):
        self.assertEqual(self.card_chat, DM + N_MINJI)
        self.assertEqual([p["user"] for p in self.api.named("send_to_user")], [N_MINJI])

    def test_wrong_person_is_refused_by_actions(self):
        before = self.store.path_of("APR-0001").read_text(encoding="utf-8")
        sent = len(self.api.sent_to(N_MINJI))
        ask = self.api.postbacks(self.card())[0]
        self.assertEqual(self.send(fw.press(N_SEO, ask, label="승인")), "denied")
        self.assertEqual(len(self.api.sent_to(N_MINJI)), sent)               # no question
        self.assertEqual(self.api.texts(N_SEO)[-1], "이 버튼은 @minji만 누를 수 있어요 (승인자).")   # by DM
        self.assertEqual(self.store.path_of("APR-0001").read_text(encoding="utf-8"), before)
        # a hand-made "click" payload with the right card key is refused the same way
        key = self.api.postbacks(self.card())[0].split(":")[1]
        self.assertEqual(self.send(fw.press(N_SEO, f"aljal:{key}:approval_approve:APR-0001")), "denied")

    def test_approver_click_sets_decided_by_and_edits_the_card(self):
        self.assertEqual(self.approve(N_MINJI), "ok")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"], d["reviewed_by"]), ("approved", "@minji", "@minji"))
        edit = next(e for e in self.api.named("update_user_message") if e["message"] == self.card_message)
        self.assertEqual(edit["content"]["type"], "button_template")      # same type as sent
        self.assertIn("승인됨 — @minji", edit["content"]["contentText"])
        self.assertEqual(edit["content"]["actions"], [{"type": "copy", "label": "ID 복사", "copyText": "APR-0001"}])
        self.assertIn("승인됐어요", self.api.texts(N_SEO)[-1])
        # the card's button again: nothing left to confirm, the handler says so
        ask = self.api.postbacks(self.card())[0]
        self.assertEqual(self.send(fw.press(N_MINJI, ask)), "stale")
        self.assertIn("이미 처리됐어요", self.api.texts(N_MINJI)[-1])

    def test_cancel_on_the_confirm_template(self):
        ask = self.api.postbacks(self.card())[0]
        self.send(fw.press(N_MINJI, ask))
        no = self.api.postbacks(self.api.sent_to(N_MINJI)[-1])[1]
        self.assertEqual(self.send(fw.press(N_MINJI, no, label="취소")), "cancelled")
        self.assertIn("취소했어요.", self.api.named("update_user_message")[-1]["content"]["contentText"])
        self.assertEqual(self.doc("APR-0001")["status"], "requested")

    def test_unknown_card_key_is_stale(self):
        self.assertEqual(self.send(fw.press(N_MINJI, "aljal:nope:approval_approve:APR-0001")), "stale")
        self.assertIn("오래된 버튼", self.api.texts(N_MINJI)[-1])
        self.assertEqual(self.doc("APR-0001")["status"], "requested")

    def test_reject_reason_is_asked_and_taken_from_the_next_message(self):
        reject = self.api.postbacks(self.card())[1]
        self.assertEqual(self.send(fw.press(N_MINJI, reject, label="반려")), "modal")
        self.assertIn("왜 반려하나요?", self.api.texts(N_MINJI)[-1])
        self.assertEqual(self.send(fw.text(N_SEO, "저도 한마디")), "ask")        # someone else: a message
        self.assertEqual(self.send(fw.text(N_MINJI, "예산 초과, 다음 분기에")), "form")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"]), ("rejected", "@minji"))
        self.assertIn("반려됨 — @minji", self.api.named("update_user_message")[-1]["content"]["contentText"])
        self.assertEqual(self.send(fw.text(N_MINJI, "고마워요")), "ask")         # the next one is a message again

    def test_cards_older_than_a_day_and_text_messages_are_sent_again_not_edited(self):
        self.clock.t += EDIT_WINDOW
        self.messenger.update(self.card_chat, self.card_message, cards.task_card(TASK).closed("완료"))
        self.assertEqual(self.api.named("update_user_message"), [])
        self.assertIn("완료", self.api.texts(N_MINJI)[-1])
        sent = self.messenger.send_dm(N_JUN, Card("알림", "**알림**"))           # plain text: never editable
        self.messenger.update(sent.channel, sent.message, Card("알림", "**알림**").closed("끝"))
        self.assertEqual(self.api.named("update_user_message"), [])
        self.assertEqual(self.api.texts(N_JUN)[-1], "알림\n\n끝")

    def test_a_reminder_sends_the_new_card_only(self):
        """The old card is more than a day old, so closing it would be a second message under the new one."""
        self.state.set_card("APR-0001", self.card_chat, self.card_message, at=fakes.fixed_clock(day=7, hour=9)())
        self.clock.t += EDIT_WINDOW
        before = len(self.api.sent_to(N_MINJI))
        now = fakes.fixed_clock(day=8, hour=10)()
        self.assertTrue(approvals.remind_waiting(self.store, self.people, self.messenger, self.state, now, ApprovalRules()))
        (card,) = self.api.sent_to(N_MINJI)[before:]
        self.assertIn("다시 보내요", card["contentText"])

    def test_a_refused_edit_falls_back_to_a_new_message(self):
        self.api.fail["update_user_message"] = NaverWorksError("HTTP 400", 400)
        self.messenger.update(self.card_chat, self.card_message, cards.task_card(TASK).closed("완료"))
        self.assertIn("완료", self.api.texts(N_MINJI)[-1])


class BriefTests(WorksBase):
    root_factory = staticmethod(fakes.real_repo)

    def test_brief_dms_mention_people_natively_and_no_standing_view(self):
        from bot.agent import RunContext, Toolbox
        from bot.scheduler import Scheduler
        import datetime as dt
        cfg = self.root / "aljal.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace('channel = "#ops"', f'channel = "{ROOM}"'),
                       encoding="utf-8")
        ctx = RunContext(flow="t", requester="@minji", requester_user=N_MINJI, channel=DM + N_MINJI, thread=None,
                         today=dt.date(2026, 12, 7), platform="naverworks")
        r = Toolbox(self.store, self.people, self.config(), ctx).create_record({
            "type": "task", "title": "견적서를 고객사에 보내기", "owner": "@seoyeon", "date": "2026-12-07",
            "fields": {"due": "2026-12-08"}, "body": "## 할 일\n\n견적서\n\n## 완료 기준\n\n발송"})
        self.assertNotIn("is_error", r, r)
        sched = Scheduler(self.store, self.people.own(), self.messenger, self.state, self.config,
                          clock=fakes.fixed_clock(day=8, hour=8, minute=30))
        self.assertGreaterEqual(sched.morning_brief(), 2)
        self.assertTrue(self.api.texts(ROOM)[0].startswith("아침 브리핑 "))
        self.assertIn(f'<m userId="{N_SEO}"> TASK-0001', "\n".join(self.api.texts(N_SEO)))
        self.assertEqual(sched.refresh_homes(), [])     # edits expire: no standing 내 할 일 DM


class ReceivingTests(unittest.IsolatedAsyncioTestCase):
    """endpoint(): the route on the shared webhook server, the signature check, events once the core is up."""

    async def asyncSetUp(self):
        self.root = fakes.make_repo(with_git=False)
        self.api = fw.FakeWorksAPI()
        import bot.naverworks_adapter as adapter
        self._orig = adapter.NaverWorksAPI
        adapter.NaverWorksAPI = lambda **kw: self.api
        self.addCleanup(setattr, adapter, "NaverWorksAPI", self._orig)
        self.settings = Settings("", "", self.root, messenger="naverworks", naverworks_bot_id=fw.BOT_ID,
                                 naverworks_bot_secret="bot-secret", naverworks_client_id="c",
                                 naverworks_client_secret="s", naverworks_service_account="sa@x",
                                 naverworks_private_key="-----BEGIN PRIVATE KEY-----\\nx\\n-----END PRIVATE KEY-----")
        self.web = WebhookServer()
        self.ep = endpoint(self.settings, self.web)
        self.got, self.done = [], threading.Event()
        inbox = SimpleNamespace(bot=SimpleNamespace(scheduler=SimpleNamespace(start=lambda: None)),
                                receive=lambda msg, clicks, messages: self.got.append(msg) or self.done.set() or True,
                                confirm_for=lambda a, v, u: None, click=lambda c: "ok")
        self.ep.serve(inbox)
        self.client = TestClient(TestServer(self.web.app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def post(self, body, secret="bot-secret", bot_id=fw.BOT_ID):
        data = json.dumps(body).encode()
        return await self.client.post(WEBHOOK_PATH, data=data, headers={
            "X-WORKS-Signature": verify.sign(data, secret), "X-WORKS-BotId": bot_id, "Content-Type": "application/json"})

    async def test_signed_callback_reaches_the_core(self):
        self.assertEqual(self.api.named("token"), [{}])          # credentials checked at start
        resp = await self.post(fw.text(N_JUN, "안녕"))
        self.assertEqual(resp.status, 200)
        self.assertTrue(self.done.wait(5))
        self.assertEqual((self.got[0].user, self.got[0].text), (N_JUN, "안녕"))

    async def test_bad_signature_or_other_bot_is_refused(self):
        with self.assertLogs("bot.webhooks", "WARNING"):
            self.assertEqual((await self.post(fw.text(N_JUN, "x"), secret="nope")).status, 401)
            self.assertEqual((await self.post(fw.text(N_JUN, "x"), bot_id="999")).status, 401)
        self.assertEqual(self.got, [])


class SettingsTests(unittest.TestCase):
    ENV = {"NAVERWORKS_BOT_ID": "2000001", "NAVERWORKS_BOT_SECRET": "bs", "NAVERWORKS_CLIENT_ID": "cid",
           "NAVERWORKS_CLIENT_SECRET": "cs", "NAVERWORKS_SERVICE_ACCOUNT": "sa@example.com",
           "NAVERWORKS_PRIVATE_KEY": "/keys/private.key"}

    def test_naverworks_settings_and_secrets_scrubbed(self):
        root = fakes.make_repo(with_git=False)
        env = {"MESSENGER": "naverworks", "RECORDS_DIR": str(root), "ANTHROPIC_API_KEY": "k", **self.ENV}
        s = load_settings(env)
        self.assertEqual((s.platforms, s.naverworks_bot_id, s.naverworks_service_account),
                         (("naverworks",), "2000001", "sa@example.com"))
        for key in ("NAVERWORKS_BOT_SECRET", "NAVERWORKS_CLIENT_SECRET", "NAVERWORKS_PRIVATE_KEY"):
            self.assertNotIn(key, env)
        self.assertEqual(dataclasses.replace(s, messenger="naverworks").state_db.name, "state-naverworks.db")
        partial = {k: v for k, v in self.ENV.items() if k != "NAVERWORKS_CLIENT_SECRET"}
        with self.assertRaises(SystemExit):
            load_settings({"MESSENGER": "naverworks", "RECORDS_DIR": str(root), **partial})

    def test_private_key_from_text_or_file(self):
        pem = "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"
        self.assertEqual(private_key(pem.replace("\n", "\\n")), pem)
        root = fakes.make_repo(with_git=False)
        (root / "k.pem").write_text(pem, encoding="utf-8")
        self.assertEqual(private_key(str(root / "k.pem")), pem)
        with self.assertRaises(SystemExit):
            private_key(str(root / "missing.pem"))

    def test_prompt_and_state_kept_from_the_agent(self):
        from bot.repo_tools import BLOCKED_DIRS
        self.assertIn("inside a NAVER WORKS bot", system_prompt("naverworks"))
        self.assertIn(".aljal", BLOCKED_DIRS)     # the state db, card keys and the file spool live there

    def test_people_column(self):
        root = fakes.make_repo(with_git=False)
        people = People(root, platform="naverworks")
        self.assertEqual(people.handle_for(N_MINJI), "@minji")
        self.assertTrue(people.is_person(N_MINJI, "@minji"))
        self.assertFalse(people.is_person(fakes.T_MINJI, "@minji"))     # another platform's id never passes
        self.assertEqual(people.user_for("@seoyeon"), N_SEO)


class MultiMessengerTests(unittest.TestCase):
    """MESSENGER=slack,naverworks: one store, a core per platform, DMs to each person's first messenger."""

    def setUp(self):
        from bot.main import build
        from bot.slack_adapter import SlackMessenger
        self.root = fakes.make_repo()
        path = self.root / "records/inventory/INV-PEOPLE.md"   # @seoyeon is on NAVER WORKS only
        path.write_text(path.read_text(encoding="utf-8").replace("| U0SEO |", "| |"), encoding="utf-8")
        self.slack_api, self.nw_api = fakes.FakeSlack(), fw.FakeWorksAPI()
        db = self.root / ".aljal/state-naverworks.db"
        own = {"slack": SlackMessenger(self.slack_api, "UBOT"),
               "naverworks": NaverWorksMessenger(self.nw_api, CardStore(db), Spool(self.root / ".aljal/nw-files"))}
        self.routed = {n: Routed(m) for n, m in own.items()}
        wire(self.routed)
        settings = Settings("x", "y", self.root, messengers=("slack", "naverworks"))
        store = RecordStore(self.root)
        self.bots = {}
        for name in ("slack", "naverworks"):
            self.bots[name] = build(dataclasses.replace(settings, messenger=name), self.routed[name], store=store,
                                    order=settings.platforms)
            self.routed[name].people = self.bots[name].people
            self.bots[name].actions.clock = fakes.fixed_clock(hour=14, minute=30)

    def test_naverworks_request_reaches_the_slack_approver_and_back(self):
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)   # @seoyeon asks, @minji approves
        nw = self.bots["naverworks"]
        self.assertEqual(nw.actions.send_card("APR-0001"), "sent")
        channel, message = nw.state.card("APR-0001")
        self.assertEqual(channel, "slack:DU0MINJI")
        from bot.messenger import Click
        self.assertEqual(self.bots["slack"].actions.on_click(Click("approval_approve", "APR-0001", "U0MINJI",
                                                                   "DU0MINJI", message)), "ok")
        self.assertIn("승인됐어요", self.nw_api.texts(N_SEO)[-1])                # her only messenger
        self.assertEqual(self.nw_api.named("send_to_user")[-1]["user"], N_SEO)

    def test_mentions_are_rewritten_for_naverworks(self):
        self.routed["slack"].send_dm(f"naverworks:{N_SEO}", "<@U0JUN> 님이 요청했어요")
        self.assertEqual(self.nw_api.texts(N_SEO)[-1], f'<m userId="{N_JUN}"> 님이 요청했어요')

    def test_each_scheduler_reaches_only_its_own_people(self):
        self.assertEqual([p.handle for p in self.bots["naverworks"].scheduler.people.reachable()], ["@seoyeon"])


if __name__ == "__main__":
    unittest.main()
