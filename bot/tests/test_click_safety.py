"""Ways around "only a person's click decides": a draft written as sent, stale cards, double and concurrent
clicks, forms that outlive their record."""
import contextlib
import threading
import unittest
from types import SimpleNamespace

from bot import cards, drafts
from bot.actions import Actions
from bot.config import load_app_config
from bot.hub import Inbox, PendingForms, Routed
from bot.messenger import Click, Form, Incoming
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes
from bot.tests.test_actions import (APPROVAL, APPROVAL_BODY, EXPENSE, JUN, MINJI, SEO, TASK, Ack, press, submit)
from bot.tests.test_hub import Recorder

MEETING = {"type": "meeting", "id": "MTG-20261207-01", "title": "주간 회의", "date": "2026-12-07", "owner": "@minji",
           "status": "draft", "created_by": "agent", "reviewed_by": "", "attendees": ["@minji", "@jun"], "tasks": []}
MEETING_BODY = "# 주간 회의\n\n## 논의\n\n- 견적서\n\n## 액션아이템\n\n- 없음\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        fakes.write_record(self.root, "expenses", dict(EXPENSE), "# 노트북\n\n## 용도\n\n개발\n")
        fakes.write_record(self.root, "tasks", dict(TASK), "# 견적서 보내기\n\n## 할 일\n\n견적서\n")
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.state = State(self.root / ".aljal/state.db")
        self.actions = Actions(self.store, self.people, SlackMessenger(self.slack), self.state,
                               lambda: load_app_config(self.root), clock=fakes.fixed_clock(hour=14))

    def doc(self, doc_id):
        return self.store.read(doc_id)[0]

    def drawn(self, doc_id, action_id) -> str:
        """The value of `action_id`'s button on the record's card as it is now."""
        found = self.actions.card_for(*self.store.read(doc_id))
        return next(b.value for b in found[1].buttons if b.action_id == action_id)


class DraftTests(unittest.TestCase):
    def test_a_draft_cannot_be_written_as_already_sent(self):
        root = fakes.make_repo()
        (root / "drafts").mkdir(exist_ok=True)
        for text in ("---\nstatus: draft\nstatus: sent\nsent_at: 2026-12-01 10:00\nto: a@b.c\nsubject: s\n---\n\n본문",
                     "---\nstatus: draft\nto: a@b.c\nsubject: s\rstatus: sent\rsent_at: x\n---\n\n본문"):
            with self.subTest(text=text):
                prepared, errors = drafts.prepare(text, "slack", "mail", owner="@seoyeon")
                if errors:
                    continue
                (root / "drafts" / "x-mail.md").write_text(prepared, encoding="utf-8")
                meta = drafts.read(root, "drafts/x-mail.md")[0]
                self.assertEqual((meta["status"], meta["owner"]), ("draft", "@seoyeon"))


class MessengerFailureTests(Base):
    """What a click wrote stands, and the rest of its work goes on, when a card edit or a DM fails."""

    def approve(self, user=MINJI):
        return self.actions.on_click(press(cards.APPROVAL_APPROVE, self.drawn("APR-0001", cards.APPROVAL_APPROVE), user))

    def test_final_approval_with_the_requesters_dms_closed(self):
        fakes.refuse(self.slack, "chat_postMessage", {"DU0JUN", "DU0SEO"})
        fakes.refuse(self.slack, "chat_update")
        self.assertEqual(self.approve(), "ok")
        self.assertEqual(self.doc("APR-0001")["status"], "approved")

    def test_first_approval_still_reaches_the_second_approver(self):
        self.assertTrue(self.store.update("APR-0001", {"amount": 3500000}).ok)
        fakes.refuse(self.slack, "chat_update")
        self.assertEqual(self.approve(), "ok")
        self.assertEqual(self.doc("APR-0001")["approver"], "@jun")
        self.assertTrue([p for p in self.slack.posts_to("DU0JUN") if p.get("blocks")])

    def test_first_approval_says_when_the_second_approver_got_no_card(self):
        self.assertTrue(self.store.update("APR-0001", {"amount": 3500000}).ok)
        fakes.refuse(self.slack, "chat_postMessage", {"DU0JUN"})
        self.assertEqual(self.approve(), "ok")
        self.assertIn("@jun에게 카드를 보내지 못했어요", self.slack.named("chat_postEphemeral")[-1]["text"])

    def test_a_correction_runs_when_the_card_cannot_be_redrawn(self):
        fixes = []
        self.actions.on_fix = lambda *a: fixes.append(a)
        fakes.refuse(self.slack, "chat_update")
        doc_id, owner = EXPENSE["id"], EXPENSE["owner"]
        user = self.people.user_for(owner)
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_EXPENSE_FIX, doc_id, user, "금액은 5만원", Ack())), "ok")
        self.assertEqual([f[0] for f in fixes], [doc_id])

    def test_an_error_nobody_expected_is_told(self):
        def broken(*_):
            raise RuntimeError("boom")
        self.store.read = broken
        click = press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)
        self.assertEqual(self.actions.on_click(click), "error")
        self.assertIn("기록 상태를 먼저 확인해 주세요", self.slack.named("chat_postEphemeral")[-1]["text"])
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_APPROVAL_REJECT, "APR-0001", MINJI, "비싸요", ack)),
                         "error")
        self.assertEqual(len(self.slack.named("chat_postEphemeral")), 2)


class StaleCardTests(Base):
    def test_approval_amount_changed_after_the_card(self):
        for action in (cards.APPROVAL_APPROVE, cards.APPROVAL_REJECT):
            with self.subTest(action=action):
                self.assertTrue(self.store.update("APR-0001", {"amount": 1500000}).ok)
                shown = self.drawn("APR-0001", action)
                self.assertTrue(self.store.update("APR-0001", {"amount": 2900000}).ok)
                updates = len(self.slack.named("chat_update"))
                self.assertEqual(self.actions.on_click(press(action, shown, MINJI)), "stale")
                self.assertEqual(self.doc("APR-0001")["status"], "requested")
                redrawn = self.slack.named("chat_update")[updates]
                self.assertIn("2,900,000원", str(redrawn["blocks"]))
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE,
                                                     self.drawn("APR-0001", cards.APPROVAL_APPROVE), MINJI)), "ok")
        self.assertEqual(self.doc("APR-0001")["approved_amount"], 2900000)

    def test_a_reject_form_opened_before_the_change(self):
        shown = self.drawn("APR-0001", cards.APPROVAL_REJECT)
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_REJECT, shown, MINJI)), "modal")
        meta_id = str(self.slack.named("views_open")[0]["view"]["private_metadata"])
        self.assertIn(shown, meta_id)
        self.assertTrue(self.store.update("APR-0001", {"amount": 2900000}).ok)
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_APPROVAL_REJECT, shown, MINJI, "비싸요", ack)), "stale")
        self.assertEqual(self.doc("APR-0001")["status"], "requested")

    def test_the_confirm_question_is_not_asked_for_a_stale_card(self):
        shown = self.drawn("APR-0001", cards.APPROVAL_APPROVE)
        self.assertIsNotNone(self.actions.confirm_for(cards.APPROVAL_APPROVE, shown, MINJI))
        self.assertTrue(self.store.update("APR-0001", {"amount": 2900000}).ok)
        self.assertIsNone(self.actions.confirm_for(cards.APPROVAL_APPROVE, shown, MINJI))

    def test_the_confirm_question_is_only_for_who_may_press(self):
        """Whoever is not asked is refused by the handler: no press may skip the question and still count."""
        fakes.write_record(self.root, "expenses", {**EXPENSE, "approval": None})
        for action, doc_id, who in ((cards.APPROVAL_APPROVE, "APR-0001", MINJI), (cards.TASK_DROP, "TASK-0001", MINJI),
                                    (cards.EXPENSE_LATE_APPROVAL, EXPENSE["id"], SEO)):
            for user in (MINJI, JUN, SEO, "U0STRANGER", ""):
                with self.subTest(action=action, user=user):
                    asked = self.actions.confirm_for(action, doc_id, user)
                    self.assertEqual(asked is not None, user == who)
                    if asked is None:
                        self.assertEqual(self.actions.on_click(press(action, doc_id, user)), "denied")

    def test_an_approved_amount_that_differs_is_on_the_card(self):
        self.assertTrue(self.store.update("APR-0001", {"approved_amount": 9000000}).ok)
        card = self.actions.card_for(*self.store.read("APR-0001"))[1]
        self.assertIn("9,000,000원", "\n".join(card.lines))
        self.assertIn("9,000,000원", card.buttons[0].confirm.text)

    def test_expense_amount_changed_after_the_card(self):
        shown = self.drawn("EXP-20261207-01", cards.EXPENSE_CONFIRM)
        self.assertTrue(self.store.update("EXP-20261207-01", {"amount": 14900000}).ok)
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, shown, SEO)), "stale")
        self.assertEqual(self.doc("EXP-20261207-01")["status"], "needs_info")
        fresh = self.drawn("EXP-20261207-01", cards.EXPENSE_CONFIRM)
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, fresh, SEO)), "ok")

    def test_the_wrong_person_learns_nothing_from_a_stale_card(self):
        shown = self.drawn("APR-0001", cards.APPROVAL_APPROVE)
        self.assertTrue(self.store.update("APR-0001", {"amount": 2900000}).ok)
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, shown, SEO)), "denied")
        self.assertEqual(self.slack.named("chat_update"), [])


class SecondApproverTests(Base):
    def test_a_changed_first_approver_does_not_skip_the_second(self):
        """The request went to @minji; aljal.toml then names @seoyeon first and @jun second."""
        cfg = load_app_config(self.root)
        self.actions.config = lambda: cfg.__class__(**{**cfg.__dict__, "approval": cfg.approval.__class__(
            threshold=300000, approver="@seoyeon", second_approver="@jun", second_over=1000000)})
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "ok")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["approver"]), ("requested", "@jun"))
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", JUN)), "ok")
        self.assertEqual(self.doc("APR-0001")["status"], "approved")


class DoubleClickTests(Base):
    def test_postpone_pressed_twice_on_one_card_moves_one_day(self):
        shown = self.drawn("TASK-0001", cards.TASK_POSTPONE)
        self.assertEqual(self.actions.on_click(press(cards.TASK_POSTPONE, shown, SEO)), "ok")
        self.assertEqual(self.actions.on_click(press(cards.TASK_POSTPONE, shown, SEO)), "stale")
        self.assertEqual(self.doc("TASK-0001")["due"], "2026-12-12")

    def test_extend_pressed_twice_on_one_card_adds_three_days_once(self):
        from bot.task_followups import requester_buttons
        shown = next(b.value for b in requester_buttons(self.doc("TASK-0001")) if b.action_id == cards.TASK_EXTEND)
        self.assertEqual(self.actions.on_click(press(cards.TASK_EXTEND, shown, MINJI)), "ok")
        self.assertEqual(self.actions.on_click(press(cards.TASK_EXTEND, shown, MINJI)), "stale")
        self.assertEqual(self.doc("TASK-0001")["due"], "2026-12-14")

    def test_every_button_of_a_record_waits_for_the_same_lock(self):
        """A value like "EXP-…|<event>" or "MTG-…|1|@jun" is about one record: its buttons must queue."""
        for action, record, value in (
                (cards.CALENDAR_FILL, "EXP-20261207-01", "EXP-20261207-01|abc"),
                (cards.TRIAGE_OWNER, "MTG-20261207-01", "MTG-20261207-01|1|@jun"),
                (cards.TRIAGE_DROP, "MTG-20261207-01", "MTG-20261207-01|1"),
                (cards.MEMORY_FORGET, "7", "7|2")):
            with self.subTest(action=action):
                done = threading.Event()
                click = Click(action, value, SEO, "D0", "1")
                thread = threading.Thread(target=lambda: (self.actions.on_click(click), done.set()))
                with self.store.doc_lock(record):
                    thread.start()
                    early = done.wait(timeout=0.3)
                thread.join(timeout=10)
                self.assertFalse(early)

    def test_two_picks_at_once_make_one_task(self):
        fakes.write_record(self.root, "meetings", dict(MEETING), MEETING_BODY)
        self.actions.triage.offer(MEETING["id"], [{"title": "견적서 보내기", "owner": "@jun", "volunteer": "@jun"}],
                                  "@seoyeon", SEO)
        self.assertEqual(self.actions.on_click(press(cards.TRIAGE_OWNER, f"{MEETING['id']}|1|@jun", SEO)), "ok")
        both = threading.Barrier(2)
        find = self.actions.triage.book.item

        def slow(*a):
            item = find(*a)
            with contextlib.suppress(threading.BrokenBarrierError):
                both.wait(timeout=0.5)
            return item
        self.actions.triage.book.item = slow
        outcomes = []
        threads = [threading.Thread(target=lambda d=d: outcomes.append(
            self.actions.on_click(press(cards.TRIAGE_DUE, f"{MEETING['id']}|1|{d}", SEO))))
            for d in ("2026-12-11", "2026-12-18")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        self.assertEqual(sorted(outcomes), ["ok", "stale"])
        self.assertEqual(len(self.store.all_of("task")), 2)   # TASK-0001 of setUp and one new

    def test_a_busy_record_says_so(self):
        self.store.locks.timeout = 0.1
        held, release = threading.Event(), threading.Event()

        def hold():
            with self.store.doc_lock("APR-0001"):
                held.set()
                release.wait(10)
        thread = threading.Thread(target=hold)
        thread.start()
        held.wait(5)
        try:
            self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "busy")
            self.assertIn("다시", self.slack.named("chat_postEphemeral")[0]["text"])
            ack = Ack()
            self.assertEqual(self.actions.on_form(
                submit(cards.VIEW_APPROVAL_REJECT, "APR-0001", MINJI, "비싸요", ack)), "busy")
            self.assertIn("다시", str(ack.calls))
        finally:
            release.set()
            thread.join(10)


class PendingFormTests(unittest.TestCase):
    """Platforms without modals: a refusal no new answer can fix must not keep eating the person's messages."""

    def test_a_form_for_a_record_already_decided_is_dropped(self):
        own = Recorder()
        routed = Routed(own, PendingForms())
        messages = []

        def on_form(sub):
            sub.reject("이미 처리된 품의예요.")
            return "stale"
        bot = SimpleNamespace(actions=SimpleNamespace(on_form=on_form),
                              secretary=SimpleNamespace(on_message=lambda m: messages.append(m) or "ask"))
        inbox = Inbox(bot, routed)
        routed.open_form(Click("approval_reject", "APR-0001", MINJI, "C1", "m1"),
                         Form(cards.VIEW_APPROVAL_REJECT, "왜?", "사유", "", {"id": "APR-0001"}))
        inbox.message(Incoming(user=MINJI, channel="C1", id="1", text="비싸요"))
        self.assertEqual(len(routed.forms), 0)
        self.assertNotIn("다시 적어", own.calls[-1][2])
        inbox.message(Incoming(user=MINJI, channel="C1", id="2", text="오늘 할 일 알려줘"))
        self.assertEqual(len(messages), 1)


class MailFollowupRaceTests(unittest.TestCase):
    def test_replied_pressed_while_the_follow_up_is_written_stays_replied(self):
        root = fakes.make_repo()
        store = RecordStore(root)
        slack = fakes.FakeSlack()
        actions = Actions(store, People(root), SlackMessenger(slack), State(root / ".aljal/state.db"),
                          lambda: load_app_config(root), clock=fakes.fixed_clock(hour=10))
        (root / "drafts").mkdir(exist_ok=True)
        head = "---\nsource: slack\nstatus: {}\nowner: \"@minji\"\nsubject: 견적서\n---\n\n본문\n"
        (root / "drafts" / "a-mail.md").write_text(head.format("sent"), encoding="utf-8")
        store.commit(["drafts/a-mail.md"], "drafts: a")
        jobs = []
        actions.background = jobs.append

        def write(rel, meta, user, channel):
            (root / "drafts" / "b-mail.md").write_text(head.format("draft"), encoding="utf-8")
            return "drafts/b-mail.md"
        actions.mail.write = write
        self.assertEqual(actions.on_click(press(cards.DRAFT_FOLLOWUP, "a-mail", MINJI)), "ok")
        self.assertEqual(actions.on_click(press(cards.DRAFT_REPLIED, "a-mail", MINJI)), "ok")
        jobs[0]()
        meta = drafts.read(root, "drafts/a-mail.md")[0]
        self.assertEqual(meta["status"], "replied")
        self.assertNotIn("followup", meta)
        self.assertEqual(drafts.read(root, "drafts/b-mail.md")[0]["follows"], "drafts/a-mail.md")


if __name__ == "__main__":
    unittest.main()
