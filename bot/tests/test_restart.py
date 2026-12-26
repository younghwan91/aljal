"""The process is killed in the middle of work a person asked for: after the next start they hear about it once, or
get their card back, and no model runs again by itself. Each cut is a real one: a forked child does the work and
exits at the given call."""
import os
import time
import sqlite3
import time
import unittest
from unittest import mock

from bot import cards, restart
from bot.config import Settings
from bot.main import build
from bot.slack_adapter import SlackMessenger
from bot.tests import fakes
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, EXPENSE, JUN, MINJI, SEO, TASK, press, submit
from bot.tests.test_main import BOT, IMAGE, RECEIPT, dm_photo
from bot.tests.test_thread_tasks import SLACK_THREAD, THREAD_TS

ITEMS = [{"title": title, "detail": "", "owner": owner, "due": "2099-12-18", "due_text": "", "quote": "", "owner_name": "",
          "task": ""} for title, owner in (('견적서 "보내기"', "@jun"), ("회의실 예약하기", "@seoyeon"))]


@unittest.skipUnless(hasattr(os, "fork"), "needs fork")
class RestartTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        fakes.write_record(self.root, "expenses", dict(EXPENSE), "# 노트북\n\n## 용도\n\n개발\n")
        fakes.write_record(self.root, "tasks", dict(TASK), "# 견적서 보내기\n\n## 할 일\n\n견적서\n")
        self.start()

    def start(self):
        """A new process: everything built again on the same files. `slack` holds what it sends."""
        self.slack = fakes.FakeSlack()
        self.slack.threads[("C1", THREAD_TS)] = [dict(m) for m in SLACK_THREAD]
        settings = Settings("xoxb-test", "xapp-test", self.root)
        self.bot = build(settings, SlackMessenger(self.slack, BOT, fetch=lambda url: IMAGE))
        self.actions, self.sec, self.store = self.bot.actions, self.bot.secretary, self.bot.store
        self.actions.background = lambda job: job()
        self.sec.l1 = fakes.FakeL1(settings, {"receipt": RECEIPT})
        self.sec.agent = mock.Mock()

    def restart(self) -> list[tuple[str, str]]:
        """What the next process says: (channel, text) of every message and redrawn card."""
        self.start()
        self.bot.scheduler.recover()
        self.sec.agent.run.assert_not_called()
        self.assertEqual(self.sec.l1.runs, [])
        return [(kw["channel"], kw["text"]) for name in ("chat_postMessage", "chat_update") for kw in self.slack.named(name)]

    def cut(self, where, name: str, work):
        """`work` in a process that is gone the moment it calls `where.name`."""
        pid = os.fork()
        if pid == 0:
            try:
                restart.OpenWork.RUN = "earlier"
                setattr(where, name, lambda *a, **k: os._exit(9))
                work()
            finally:
                os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)

    def doc(self, doc_id: str) -> dict:
        return self.store.read(doc_id)[0]

    def approve(self):
        value = next(b.value for b in self.actions.card_for(*self.store.read("APR-0001"))[1].buttons
                     if b.action_id == cards.APPROVAL_APPROVE)
        return self.actions.on_click(press(cards.APPROVAL_APPROVE, value, MINJI))

    # ------------------------------------------------------------------ buttons

    def test_the_requester_hears_of_an_approval_once(self):
        self.cut(self.actions, "_close_card", self.approve)
        said = self.restart()
        self.assertEqual(self.doc("APR-0001")["status"], "approved")
        self.assertEqual([c for c, _ in said], ["DU0SEO"])
        self.assertIn("`APR-0001` 노트북 구매 품의가 승인됐어요 (@minji)", said[0][1])
        self.assertEqual(self.restart(), [])

    def test_a_finished_press_is_not_told_again(self):
        self.assertEqual(self.approve(), "ok")
        with mock.patch.object(restart.OpenWork, "RUN", "next"):
            self.assertEqual(self.restart(), [])

    def test_a_press_that_wrote_nothing_is_not_told(self):
        self.cut(self.store, "update", self.approve)
        self.assertEqual(self.restart(), [])
        self.assertEqual(self.doc("APR-0001")["status"], "requested")

    def test_the_second_approver_gets_the_card(self):
        self.store.update("APR-0001", {"amount": 4000000})
        self.actions.state.set_card("APR-0001", "DU0MINJI", "1.1")
        self.cut(self.actions, "_close_card", self.approve)
        said = dict(self.restart())
        self.assertEqual(self.doc("APR-0001")["approver"], "@jun")
        self.assertEqual(sorted(said), ["DU0JUN", "DU0SEO"])
        self.assertTrue(self.slack.posts_to("DU0JUN")[0]["blocks"])
        self.assertIn("1차 승인됐어요. @jun의 승인을 기다려요", said["DU0SEO"])

    def test_the_requester_of_a_finished_task_hears(self):
        self.cut(self.actions, "redraw", lambda: self.actions.on_click(press(cards.TASK_DONE, "TASK-0001", SEO)))
        said = self.restart()
        self.assertEqual([c for c, _ in said], ["DU0MINJI"])
        self.assertIn("`TASK-0001` 견적서 보내기: 완료", said[0][1])

    def test_a_correction_brings_the_card_back(self):
        self.actions.state.set_card("EXP-20261207-01", "DU0SEO", "111.1")
        self.cut(self.actions, "on_fix", lambda: self.actions.on_form(
            submit(cards.VIEW_EXPENSE_FIX, "EXP-20261207-01", SEO, "금액은 1,480,000원")))
        said = self.restart()
        card = self.slack.named("chat_update")[0]
        self.assertEqual((card["channel"], card["ts"], card["blocks"][-1]["type"]), ("DU0SEO", "111.1", "actions"))
        self.assertIn("[고칠게요]를 다시 눌러 주세요", said[0][1])
        self.assertEqual(self.restart(), [])

    def test_a_correction_cut_while_the_model_works_brings_the_card_back(self):
        """The run is in a thread of its own: the press returned long ago."""
        for view, text in ((cards.VIEW_EXPENSE_FIX, "금액은 1,480,000원"), (cards.VIEW_NO_RECEIPT, "영수증을 잃어버렸어요")):
            with self.subTest(view):
                self.start()
                self.actions.state.set_card("EXP-20261207-01", "DU0SEO", "111.1")
                if view == cards.VIEW_NO_RECEIPT:
                    res = self.store.update("EXP-20261207-01", {"match_state": "matched", "match_ref": "cards/a.csv#2"},
                                            body="## 용도\n\n누구와 썼는지 (확인 필요)\n")   # left for the agent
                    self.assertTrue(res.ok, res.errors)

                def work():
                    later = []
                    self.actions.background = later.append   # the thread gets to run once the press is over
                    self.actions.on_form(submit(view, "EXP-20261207-01", SEO, text))
                    later[0]()
                self.cut(self.sec.agent, "run", work)
                said = self.restart()
                self.assertIn("[고칠게요]를 다시 눌러 주세요", str(said))
                self.assertEqual(self.slack.named("chat_update")[0]["blocks"][-1]["type"], "actions")
                self.assertEqual(self.restart(), [])

    def test_a_finished_correction_is_not_told(self):
        self.sec.agent.run.return_value = mock.Mock(text="고쳤어요")
        self.actions.on_form(submit(cards.VIEW_EXPENSE_FIX, "EXP-20261207-01", SEO, "금액은 1,480,000원"))
        self.sec.agent.run.assert_called_once()
        with mock.patch.object(restart.OpenWork, "RUN", "next"):
            self.assertEqual(self.restart(), [])

    # ------------------------------------------------------------------ 기록할까요?

    def offer(self) -> str:
        route = mock.Mock(channel="C1", id="9.9", user=JUN, mentions=[], text="견적서는 제가 금요일까지 보낼게요",
                          thread=None, reply_to=None, conversation="c")
        return self.actions.proactive.offer(route, ("task",))

    def test_an_offer_can_be_pressed_again(self):
        oid = self.offer()
        self.cut(self.actions.proactive, "record", lambda: self.actions.on_click(press(cards.PROACTIVE_TASK, oid, JUN)))
        self.restart()
        card = self.slack.named("chat_update")[-1]
        self.assertIn("다시 눌러 주세요", str(card["blocks"]))
        self.assertTrue([b for b in card["blocks"] if b["type"] == "actions"])
        self.actions.proactive.record = mock.Mock()
        self.assertEqual(self.actions.on_click(press(cards.PROACTIVE_TASK, oid, JUN)), "ok")

    def test_an_offer_whose_record_was_made_is_not_offered_again(self):
        oid = self.offer()

        def record(prompt, ctx, model=None):
            self.sec.toolbox(ctx).create_record({
                "type": "task", "title": "견적서 보내기", "owner": "@jun", "date": "2026-12-08", "body": "x",
                "fields": {"due": "2026-12-20"}})
        self.sec.agent.run = record
        self.cut(self.sec, "finish", lambda: self.actions.on_click(press(cards.PROACTIVE_TASK, oid, JUN)))
        said = self.restart()
        self.assertEqual([c for c, _ in said], ["DU0JUN", "C1"])   # the task's card, then the line in the channel
        self.assertIn("`TASK-0002`", said[1][1])
        self.assertEqual(self.actions.on_click(press(cards.PROACTIVE_TASK, oid, JUN)), "stale")

    # ------------------------------------------------------------------ messages

    def photo(self):
        self.sec.on_message(self.sec.messenger.incoming(dm_photo()))

    def test_a_receipt_recorded_before_the_stop_gets_its_card(self):
        self.cut(self.actions, "send_card", self.photo)
        said = self.restart()
        doc_id = next(e["id"] for e in self.store.all_of("expense") if e.get("sha256"))
        self.assertEqual([c for c, _ in said], ["DU0JUN", "D1"])
        self.assertTrue(self.slack.posts_to("DU0JUN")[0]["blocks"])
        self.assertIn(f"`{doc_id}`까지는 기록했고", said[1][1])
        self.assertEqual(self.restart(), [])

    def test_drafts_from_a_statement_or_a_tax_list_get_their_cards(self):
        statement = ("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.12.03,****4821,가게,9000,1\n"
                     "2026.12.04,****4821,서점,7000,2\n")
        taxes = ("작성일자,승인번호,공급자사업자등록번호,상호,합계금액,공급가액,세액,품목명\n"
                 "2026-12-03,20261203-41000001-12345671,101-81-00001,가게,9900,9000,900,비품\n"
                 "2026-12-04,20261204-41000002-12345672,102-81-00001,서점,7700,7000,700,책\n")
        for name, text in (("statement", statement), ("taxes", taxes)):
            with self.subTest(name):
                self.root = fakes.real_repo()
                self.start()
                self.sec.chase.ask = self.sec.invoices.ask = lambda route, q: "@jun"
                self.sec.messenger.fetch = lambda url: text.encode()
                self.cut(self.actions, "notify", lambda: self.sec.on_message(self.sec.messenger.incoming(
                    {"type": "message", "subtype": "file_share", "channel": "D1", "channel_type": "im", "user": MINJI,
                     "text": "", "ts": "1796605200.000100", "files": [{"id": "F1", "name": "a.csv", "mimetype": "text/csv",
                                                                     "filetype": "csv", "url_private": "https://x/1"}]})))
                said = self.restart()
                self.assertEqual([c for c, _ in said], ["DU0JUN", "DU0JUN", "D1"])
                self.assertIn("지출 초안 2건은 만들었고", said[-1][1])
                self.assertIn("같은 파일을 다시 보내", said[-1][1])

    def test_a_draft_made_after_a_no_gets_its_card(self):
        self.root = fakes.real_repo()
        (self.root / "cards").mkdir(exist_ok=True)
        (self.root / "cards/a.csv").write_text("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.12.03,****4821,가게,9000,1\n",
                                               encoding="utf-8")
        for i, no in (("EXP-20261203-01", "2"), ("EXP-20261101-01", "3")):
            fakes.write_record(self.root, "expenses", {
                "type": "expense", "id": i, "title": "점심", "date": f"2026-{i[8:10]}-{i[10:12]}", "owner": "@jun",
                "status": "recorded", "created_by": "human", "reviewed_by": "@jun", "amount": 9000, "merchant": "가게",
                "payment_method": "corp_card", "card_last4": "4821", "approval_no": no, "evidence": "card_slip",
                "category": "복리후생비", "match_state": "unmatched",
                "match_ref": "cards/a.csv#2" if no == "2" else ""}, "# 점심\n\n## 용도\n\n점심\n")
        self.start()
        self.cut(self.actions, "try_card", lambda: self.sec.chase.refused("cards/a.csv#2", "@jun"))
        self.assertEqual([c for c, _ in self.restart()], ["DU0JUN"])
        self.assertEqual(self.restart(), [])

    def test_a_receipt_cut_while_it_was_read_is_asked_for_again(self):
        self.cut(self.sec.l1, "run", self.photo)
        said = self.restart()
        self.assertEqual([c for c, _ in said], ["D1"])
        self.assertIn("영수증 읽기", said[0][1])
        self.assertIn("다시 보내 주세요", said[0][1])

    def waiting(self):
        """@jun's card payment from a statement, with [사진 보낼게요] pressed."""
        fakes.write_record(self.root, "expenses", {
            "type": "expense", "id": "EXP-20261203-01", "title": "카페", "date": "2026-12-03", "owner": "@jun",
            "status": "needs_info", "created_by": "agent", "reviewed_by": "", "amount": 12000, "merchant": "카페",
            "payment_method": "corp_card", "evidence": "none", "category": "복리후생비", "match_state": "matched",
            "match_ref": "cards/c.csv#2"}, "# 카페\n\n## 용도\n\n커피\n")
        self.actions.state.set_card("EXP-20261203-01", "DU0JUN", "5.5")
        self.actions.state.wait_photo(JUN, "EXP-20261203-01")
        self.sec.l1.answers["receipt_attach"] = {**RECEIPT, "date": "2026-12-03", "amount": 12000}

    def test_a_photo_cut_while_it_was_read_is_still_waited_for(self):
        self.waiting()
        self.cut(self.sec.l1, "run", self.photo)
        self.assertIsNone(self.actions.state.photo_wait(JUN))
        self.assertIn("다시 보내 주세요", self.restart()[0][1])
        self.assertEqual(self.actions.state.photo_wait(JUN), "EXP-20261203-01")   # not a second expense

    def test_a_photo_attached_before_the_stop_brings_the_new_card(self):
        for name in ("redraw", "send_card"):
            with self.subTest(name):
                self.setUp()
                self.waiting()
                self.cut(self.actions, name, self.photo)
                said = self.restart()
                self.assertTrue(self.doc("EXP-20261203-01")["attachment"])
                self.assertEqual([c for c, _ in said], ["DU0JUN", "D1"])
                self.assertIn("`EXP-20261203-01`까지는 기록했고", said[1][1])
                self.assertIsNone(self.actions.state.photo_wait(JUN))

    def test_a_finished_message_is_not_told(self):
        self.photo()
        with mock.patch.object(restart.OpenWork, "RUN", "next"):
            self.assertEqual(self.restart(), [])

    # ------------------------------------------------------------------ [모두 만들기]

    def preview(self) -> str:
        return self.actions.threads.offer("@minji", "C1", "c", None, None, [dict(x) for x in ITEMS])

    def create(self, pid: str) -> str:
        return self.actions.on_click(press(cards.THREAD_CREATE, pid, MINJI))

    def new_tasks(self) -> list[str]:
        return [t["id"] for t in self.store.all_of("task") if t["id"] != "TASK-0001"]

    def test_tasks_made_before_the_stop_are_not_made_again(self):
        pid = self.preview()
        self.cut(self.actions.threads.book, "set", lambda: self.create(pid))
        self.start()
        self.assertEqual(self.new_tasks(), ["TASK-0002", "TASK-0003"])
        self.assertEqual(self.create(pid), "ok")
        self.assertEqual(self.new_tasks(), ["TASK-0002", "TASK-0003"])
        self.assertEqual([len(self.slack.posts_to(c)) for c in ("DU0JUN", "DU0SEO")], [1, 1])
        other = self.preview()                       # the same words asked for again: new tasks, as before
        self.assertEqual(self.create(other), "ok")
        self.assertEqual(len(self.new_tasks()), 4)

    def test_tasks_whose_cards_were_cut_get_them_at_start(self):
        pid = self.preview()
        self.cut(self.actions, "try_card", lambda: self.create(pid))
        self.assertEqual(sorted(c for c, _ in self.restart()), ["DU0JUN", "DU0SEO"])
        self.assertEqual(self.create(pid), "stale")

    def test_a_locked_state_db_does_not_stop_the_work(self):
        import sqlite3
        with mock.patch.object(restart.OpenWork, "_db", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(self.approve(), "ok")
        self.assertEqual(len(self.slack.posts_to("DU0SEO")), 1)

    def test_a_locked_state_db_does_not_hold_up_a_press(self):
        work = self.actions.work
        blocker = sqlite3.connect(work.path, isolation_level=None, check_same_thread=False)
        self.addCleanup(blocker.close)
        blocker.execute("BEGIN IMMEDIATE")
        began = time.monotonic()
        with self.assertLogs("bot.restart", "WARNING"), work.during("button", "button:APR-0001", user=MINJI):
            pass
        self.assertLess(time.monotonic() - began, 2)
        blocker.execute("ROLLBACK")

    def test_a_row_that_could_not_be_removed_goes_with_the_next_one(self):
        work = self.actions.work
        work.begin("button", "button:APR-0001", user=MINJI, docs=("APR-0001",))
        blocker = sqlite3.connect(work.path, isolation_level=None)
        self.addCleanup(blocker.close)
        blocker.execute("BEGIN IMMEDIATE")
        with self.assertLogs("bot.restart", "WARNING"):
            work.end("button:APR-0001")
        blocker.execute("ROLLBACK")
        work.begin("ask", "message:1", user=MINJI)
        with mock.patch.object(work, "RUN", "next"):
            self.assertEqual([r["key"] for r in work.cut()], ["message:1"])


if __name__ == "__main__":
    unittest.main()
