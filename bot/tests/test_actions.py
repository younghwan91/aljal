import json
import unittest

from bot import cards
from bot.actions import Actions
from bot.config import load_app_config
from bot.people import People
from bot.slack_adapter import SlackMessenger, click, submission
from bot.store import RecordStore, State
from bot.tests import fakes

APPROVAL = {"type": "approval", "id": "APR-0001", "title": "노트북 구매", "date": "2026-12-07", "owner": "@seoyeon",
            "status": "requested", "created_by": "agent", "reviewed_by": "", "approver": "@minji",
            "amount": 1500000, "payment_method": "corp_card", "vendor": "애플"}
APPROVAL_BODY = "# 노트북 구매\n\n## 목적\n\n개발용 노트북\n\n## 품목\n\n| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n\n## 첨부\n\n- 없음\n"
EXPENSE = {"type": "expense", "id": "EXP-20261207-01", "title": "노트북", "date": "2026-12-07", "owner": "@seoyeon",
           "status": "needs_info", "created_by": "agent", "reviewed_by": "", "amount": 1490000, "merchant": "애플",
           "payment_method": "corp_card", "evidence": "card_slip", "category": "소모품비", "match_state": "unmatched",
           "approval": "APR-0001"}
TASK = {"type": "task", "id": "TASK-0001", "title": "견적서 보내기", "date": "2026-12-07", "owner": "@seoyeon",
        "status": "proposed", "created_by": "agent", "reviewed_by": "", "requested_by": "@minji",
        "due": "2026-12-11", "source": "slack"}

MINJI, JUN, SEO = "U0MINJI", "U0JUN", "U0SEO"


def press(action_id: str, doc_id: str, user: str, channel: str = "D0", ts: str = "111.1"):
    """A Slack button payload, as the Slack adapter hands it to actions.py."""
    return click({"actions": [{"action_id": action_id, "value": doc_id}], "user": {"id": user},
                  "channel": {"id": channel}, "message": {"ts": ts}, "trigger_id": "trig"})


def submit(callback_id: str, doc_id: str, user: str, text: str, ack=None):
    """A Slack modal submission, as the Slack adapter hands it to actions.py."""
    return submission({"user": {"id": user}, "view": {
        "callback_id": callback_id, "private_metadata": json.dumps({"id": doc_id, "channel": "D0", "ts": "111.1"}),
        "state": {"values": {"text": {"value": {"value": text}}}}}}, ack or Ack())


class Ack:
    def __init__(self):
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        fakes.write_record(self.root, "expenses", dict(EXPENSE), "# 노트북\n\n## 용도\n\n개발\n")
        fakes.write_record(self.root, "tasks", dict(TASK), "# 견적서 보내기\n\n## 할 일\n\n견적서\n")
        self.store = RecordStore(self.root)
        self.slack = fakes.FakeSlack()
        self.fixed = []
        self.actions = Actions(self.store, People(self.root), SlackMessenger(self.slack), State(self.root / ".aljal/state.db"),
                               lambda: load_app_config(self.root),
                               on_fix=lambda *a: self.fixed.append(a), clock=fakes.fixed_clock(hour=14, minute=30))

    def doc(self, doc_id):
        return self.store.read(doc_id)[0]

    def text(self, doc_id):
        return self.store.path_of(doc_id).read_text(encoding="utf-8")

    # ------------------------------------------------------------------ permissions

    def test_every_button_refuses_the_wrong_person(self):
        intruder = {cards.APPROVAL_APPROVE: ("APR-0001", SEO), cards.APPROVAL_REJECT: ("APR-0001", JUN),
                    cards.EXPENSE_CONFIRM: ("EXP-20261207-01", MINJI), cards.EXPENSE_FIX: ("EXP-20261207-01", JUN),
                    cards.TASK_ACCEPT: ("TASK-0001", MINJI), cards.TASK_DONE: ("TASK-0001", MINJI),
                    cards.TASK_BLOCKED: ("TASK-0001", JUN), cards.EXPENSE_LATE_APPROVAL: ("EXP-20261207-01", MINJI),
                    cards.EXPENSE_PHOTO: ("EXP-20261207-01", MINJI), cards.EXPENSE_NO_RECEIPT: ("EXP-20261207-01", JUN),
                    cards.EXPENSE_MATCH_YES: ("EXP-20261207-01", MINJI), cards.EXPENSE_MATCH_NO: ("EXP-20261207-01", JUN)}
        # the follow-through buttons are refused in test_task_followups.py (owner's and requester's),
        # the triage buttons in test_triage.py, the thread preview's in test_thread_tasks.py, the mail draft's
        # in test_mail_followup.py, the settings buttons in test_person_settings.py, the calendar's in test_calendars.py,
        # the routine card's in test_routines.py, the team memory's in test_team_memory.py, the proactive offer's in
        # test_proactive.py, the AI team's report and cap cards in test_collab_report.py
        self.assertEqual(set(intruder) | {cards.TASK_RESUME} | set(cards.TASK_FOLLOWUP_IDS) | set(cards.TRIAGE_IDS)
                         | set(cards.THREAD_IDS) | set(cards.DRAFT_IDS) | set(cards.SETTING_IDS)
                         | set(cards.CALENDAR_IDS) | set(cards.ROUTINE_IDS) | set(cards.MEMORY_IDS)
                         | set(cards.PROACTIVE_IDS) | set(cards.PROJECT_IDS)
                         | {cards.DEV_ASK, cards.DEV_GO, cards.DEV_CANCEL},   # test_dev_start.py
                         set(cards.ACTION_IDS))
        before = {i: self.text(i) for i in ("APR-0001", "EXP-20261207-01", "TASK-0001")}
        commits = fakes.git_log(self.root)
        for action, (doc_id, user) in intruder.items():
            with self.subTest(action=action):
                self.assertEqual(self.actions.on_click(press(action, doc_id, user)), "denied")
        # resume needs a blocked task; block it by hand, then try as the requester
        self.store.update("TASK-0001", {"status": "blocked", "blocked_reason": "대기"})
        self.assertEqual(self.actions.on_click(press(cards.TASK_RESUME, "TASK-0001", MINJI)), "denied")
        self.assertEqual(self.text("APR-0001"), before["APR-0001"])
        self.assertEqual(self.text("EXP-20261207-01"), before["EXP-20261207-01"])
        self.assertEqual(len(fakes.git_log(self.root)), len(commits) + 1)  # only the hand edit
        self.assertEqual(len(self.slack.named("chat_postEphemeral")), len(intruder) + 1)
        self.assertEqual(self.slack.named("views_open"), [])
        self.assertEqual(self.slack.named("chat_update"), [])

    def test_unregistered_person_is_refused(self):
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", "U0STRANGER")), "denied")

    def test_modal_submit_checks_the_person_again(self):
        ack = Ack()
        out = self.actions.on_form(submit(cards.VIEW_TASK_BLOCKED, "TASK-0001", MINJI, "대기", ack))
        self.assertEqual(out, "denied")
        self.assertEqual(ack.calls[0]["response_action"], "errors")
        self.assertEqual(self.doc("TASK-0001")["status"], "proposed")

    def move_on(self) -> dict[str, str]:
        """Every record confirmed, approved or done by its own person; who that was, by record."""
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261207-01", SEO)), "ok")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "ok")
        self.assertEqual(self.actions.on_click(press(cards.TASK_DONE, "TASK-0001", SEO)), "ok")
        return {"EXP-20261207-01": SEO, "APR-0001": MINJI, "TASK-0001": SEO}

    def test_every_button_says_who_may_press_it_and_when_it_is_too_late(self):
        """The refusal names the person and their part; a card of a record that moved on says its state."""
        def note():
            return self.slack.named("chat_postEphemeral")[-1]["text"]
        who = {cards.EXPENSE_CONFIRM: ("EXP-20261207-01", MINJI, "@seoyeon만 누를 수 있어요 (쓴 사람)"),
               cards.EXPENSE_FIX: ("EXP-20261207-01", MINJI, "@seoyeon만 누를 수 있어요 (쓴 사람)"),
               cards.EXPENSE_LATE_APPROVAL: ("EXP-20261207-01", MINJI, "@seoyeon만 누를 수 있어요 (쓴 사람)"),
               cards.EXPENSE_PHOTO: ("EXP-20261207-01", MINJI, "@seoyeon만 누를 수 있어요 (쓴 사람)"),
               cards.EXPENSE_NO_RECEIPT: ("EXP-20261207-01", MINJI, "@seoyeon만 누를 수 있어요 (쓴 사람)"),
               cards.APPROVAL_APPROVE: ("APR-0001", SEO, "@minji만 누를 수 있어요 (승인자)"),
               cards.APPROVAL_REJECT: ("APR-0001", SEO, "@minji만 누를 수 있어요 (승인자)"),
               cards.TASK_ACCEPT: ("TASK-0001", MINJI, "@seoyeon만 누를 수 있어요 (담당자)"),
               cards.TASK_DONE: ("TASK-0001", MINJI, "@seoyeon만 누를 수 있어요 (담당자)"),
               cards.TASK_BLOCKED: ("TASK-0001", MINJI, "@seoyeon만 누를 수 있어요 (담당자)"),
               cards.TASK_RESUME: ("TASK-0001", MINJI, "@seoyeon만 누를 수 있어요 (담당자)"),   # asked before the state
               cards.TASK_POSTPONE: ("TASK-0001", MINJI, "@seoyeon만 누를 수 있어요 (담당자)"),
               cards.TASK_DUE: ("TASK-0001", MINJI, "@seoyeon만 누를 수 있어요 (담당자)"),
               cards.TASK_HANDOFF: ("TASK-0001", MINJI, "@seoyeon만 누를 수 있어요 (담당자)"),
               cards.TASK_EXTEND: ("TASK-0001", SEO, "@minji만 누를 수 있어요 (요청한 사람)"),
               cards.TASK_REASSIGN: ("TASK-0001", SEO, "@minji만 누를 수 있어요 (요청한 사람)"),
               cards.TASK_DROP: ("TASK-0001", SEO, "@minji만 누를 수 있어요 (요청한 사람)")}
        requesters = (cards.TASK_EXTEND, cards.TASK_REASSIGN, cards.TASK_DROP)
        for action, (doc_id, user, text) in who.items():
            with self.subTest(action=action, case="denied"):
                self.assertEqual(self.actions.on_click(press(action, doc_id, user)), "denied")
                self.assertEqual(note(), f"이 버튼은 {text}.")
            with self.subTest(action=action, case="missing"):   # no such record, or one of another type
                other = "TASK-0001" if doc_id != "TASK-0001" else "APR-0001"
                for gone in (doc_id[:-1] + "9", other):
                    self.assertEqual(self.actions.on_click(press(action, gone, user)), "missing")
                    self.assertEqual(note(), f"`{gone}` 기록을 찾을 수 없어요.")
        owner = self.move_on()   # the cards left behind are stale
        for action, (doc_id, _, _) in who.items():
            with self.subTest(action=action, case="stale"):
                user = MINJI if action in requesters else owner[doc_id]
                self.assertEqual(self.actions.on_click(press(action, doc_id, user)), "stale")
                late = action == cards.EXPENSE_LATE_APPROVAL   # works on a confirmed expense, not on one with a 품의
                self.assertEqual(note(), f"`{doc_id}`에는 이미 품의 `APR-0001`가 연결돼 있어요." if late else
                                 f"`{doc_id}`는 이미 처리됐어요 (지금 상태: {self.doc(doc_id)['status']}).")
        self.assertEqual(self.slack.named("views_open"), [])

    def test_every_form_checks_the_person_and_the_state_again_in_its_own_words(self):
        """A form can be forged or outlive its card. Each refuses with its own sentence and writes nothing."""
        forms = {   # form: (record, someone else, the refusal for them, the refusal once the record moved on)
            cards.VIEW_EXPENSE_FIX: ("EXP-20261207-01", JUN, "@seoyeon만 고칠 수 있어요.", "이미 확정된 기록이에요."),
            cards.VIEW_NO_RECEIPT: ("EXP-20261207-01", JUN, "@seoyeon만 적을 수 있어요.", "이미 확정된 기록이에요."),
            cards.VIEW_APPROVAL_REJECT: ("APR-0001", SEO, "@minji만 반려할 수 있어요.",
                                         "이미 처리된 품의예요 (지금 상태: {status})."),
            cards.VIEW_TASK_BLOCKED: ("TASK-0001", MINJI, "@seoyeon만 바꿀 수 있어요.",
                                      "지금 상태({status})에서는 바꿀 수 없어요."),
            cards.VIEW_TASK_DUE: ("TASK-0001", MINJI, "@seoyeon만 바꿀 수 있어요.",
                                  "지금 상태({status})에서는 바꿀 수 없어요."),
            cards.VIEW_TASK_HANDOFF: ("TASK-0001", MINJI, "@seoyeon만 바꿀 수 있어요.",
                                      "지금 상태({status})에서는 바꿀 수 없어요."),
            cards.VIEW_TASK_REASSIGN: ("TASK-0001", SEO, "@minji만 바꿀 수 있어요.",
                                       "지금 상태({status})에서는 바꿀 수 없어요."),
        }
        records = ("APR-0001", "EXP-20261207-01", "TASK-0001")

        def refused(form, doc_id, user):
            ack = Ack()
            outcome = self.actions.on_form(submit(form, doc_id, user, "내일", ack))
            self.assertEqual(len(ack.calls), 1)
            self.assertEqual(ack.calls[0].get("response_action"), "errors")
            return outcome, ack.calls[0]["errors"]["text"]
        before = {i: self.text(i) for i in records}
        commits = fakes.git_log(self.root)
        for form, (doc_id, intruder, denied, _) in forms.items():
            with self.subTest(form=form, case="denied"):
                self.assertEqual(refused(form, doc_id, intruder), ("denied", denied))
            with self.subTest(form=form, case="missing"):   # no such record, or one of another type
                other = "TASK-0001" if doc_id != "TASK-0001" else "APR-0001"
                for gone in (doc_id[:-1] + "9", other, ""):
                    self.assertEqual(refused(form, gone, intruder), ("missing", "기록을 찾을 수 없어요."))
        self.assertEqual({i: self.text(i) for i in records}, before)
        self.assertEqual(fakes.git_log(self.root), commits)
        self.assertEqual((self.fixed, self.slack.named("chat_update")), ([], []))
        owner = self.move_on()   # a form opened before that is too late
        after = {i: self.text(i) for i in records}
        for form, (doc_id, _, _, stale) in forms.items():
            with self.subTest(form=form, case="stale"):
                user = MINJI if form == cards.VIEW_TASK_REASSIGN else owner[doc_id]
                self.assertEqual(refused(form, doc_id, user),
                                 ("stale", stale.format(status=self.doc(doc_id)["status"])))
        self.assertEqual({i: self.text(i) for i in records}, after)
        self.assertEqual(self.fixed, [])

    def test_each_task_button_works_only_from_the_states_its_card_shows_it_in(self):
        def stale(action):
            self.assertEqual(self.actions.on_click(press(action, "TASK-0001", SEO)), "stale", action)
        stale(cards.TASK_RESUME)                                                    # proposed
        self.assertTrue(self.store.update("TASK-0001", {"status": "open"}).ok)
        stale(cards.TASK_RESUME)
        stale(cards.TASK_ACCEPT)
        self.assertTrue(self.store.update("TASK-0001", {"status": "blocked", "blocked_reason": "대기"}).ok)
        stale(cards.TASK_ACCEPT)
        stale(cards.TASK_BLOCKED)
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_BLOCKED, "TASK-0001", SEO, "대기", ack)), "stale")
        self.assertEqual(ack.calls[0]["errors"]["text"], "지금 상태(blocked)에서는 바꿀 수 없어요.")
        self.assertEqual(self.doc("TASK-0001")["status"], "blocked")
        self.assertEqual(self.slack.named("views_open"), [])

    # ------------------------------------------------------------------ approval

    def test_approve_writes_the_decision(self):
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "ok")
        d = self.doc("APR-0001")
        self.assertEqual(d["status"], "approved")
        self.assertEqual(d["decided_by"], "@minji")
        self.assertEqual(d["decided_at"], "2026-12-08 14:30")
        self.assertEqual(d["approved_amount"], 1500000)
        self.assertEqual(d["reviewed_by"], "@minji")
        self.assertIn('decided_at: "2026-12-08 14:30"', self.text("APR-0001"))
        self.assertIn("approved_amount: 1500000", self.text("APR-0001"))
        self.assertIn("APR-0001 approved by @minji", fakes.git_log(self.root)[0])
        update = self.slack.named("chat_update")[0]
        self.assertEqual((update["channel"], update["ts"]), ("D0", "111.1"))
        self.assertFalse(any(b["type"] == "actions" for b in update["blocks"]))   # buttons gone
        notice = self.slack.posts_to("DU0SEO")
        self.assertEqual(len(notice), 1)
        self.assertIn("승인됐어요", notice[0]["text"])
        # pressing again does nothing
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "stale")

    def test_reject_asks_the_reason_and_tells_the_requester(self):
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_REJECT, "APR-0001", MINJI)), "modal")
        self.assertEqual(self.slack.named("views_open")[0]["view"]["callback_id"], cards.VIEW_APPROVAL_REJECT)
        self.assertEqual(self.doc("APR-0001")["status"], "requested")        # opening the form writes nothing
        # someone else submitting the form (a forged payload) is refused by the same submit handler
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_APPROVAL_REJECT, "APR-0001", SEO, "싫어요", ack)),
                         "denied")
        self.assertEqual(ack.calls[0]["response_action"], "errors")
        self.assertEqual(self.doc("APR-0001")["status"], "requested")
        ack = Ack()
        out = self.actions.on_form(submit(cards.VIEW_APPROVAL_REJECT, "APR-0001", MINJI,
                                          "다음 분기\n예산으로 미뤄 주세요", ack))
        self.assertEqual((out, ack.calls), ("ok", [{}]))
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"], d["reviewed_by"]), ("rejected", "@minji", "@minji"))
        self.assertNotIn("approved_amount", d)
        self.assertIn("> 반려: @minji (2026-12-08 14:30) 다음 분기 예산으로 미뤄 주세요", self.text("APR-0001"))
        notice = self.slack.posts_to("DU0SEO")[0]["text"]
        self.assertIn("반려됐어요", notice)
        self.assertIn("사유: 다음 분기 예산으로 미뤄 주세요", notice)
        update = self.slack.named("chat_update")[0]
        self.assertEqual((update["channel"], update["ts"]), ("D0", "111.1"))
        self.assertFalse(any(b["type"] == "actions" for b in update["blocks"]))
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_REJECT, "APR-0001", MINJI)), "stale")

    def test_two_step_approval_over_second_threshold(self):
        self.store.update("APR-0001", {"amount": 5000000})
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "ok")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["approver"]), ("requested", "@jun"))
        self.assertIn("> 1차 승인: @minji (2026-12-08 14:30)", self.text("APR-0001"))
        card = self.slack.posts_to("DU0JUN")
        self.assertEqual(len(card), 1)
        self.assertTrue(any(b["type"] == "actions" for b in card[0]["blocks"]))
        self.assertEqual(self.doc("APR-0001")["slack_ts"], self.actions.state.card("APR-0001")[1])
        # the first approver cannot press again; the second one decides
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "denied")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", JUN)), "ok")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"], d["approver"]), ("approved", "@jun", "@jun"))

    # ------------------------------------------------------------------ expense

    def test_expense_confirm_records_and_links_the_approval(self):
        self.store.update("APR-0001", {"status": "approved", "decided_by": "@minji", "decided_at": "2026-12-07 10:00",
                                       "approved_amount": 1500000, "reviewed_by": "@minji"})
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261207-01", SEO)), "ok")
        e = self.doc("EXP-20261207-01")
        self.assertEqual((e["status"], e["reviewed_by"]), ("recorded", "@seoyeon"))
        a = self.doc("APR-0001")
        self.assertEqual((a["status"], a["expenses"]), ("purchased", ["EXP-20261207-01"]))
        self.assertIn("EXP-20261207-01 confirmed by @seoyeon", fakes.git_log(self.root)[0])
        self.assertEqual(fakes.git_status(self.root), "")

    def test_expense_fix_opens_modal_and_hands_to_agent(self):
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_FIX, "EXP-20261207-01", SEO)), "modal")
        self.assertEqual(self.slack.named("views_open")[0]["view"]["callback_id"], cards.VIEW_EXPENSE_FIX)
        ack = Ack()
        out = self.actions.on_form(submit(cards.VIEW_EXPENSE_FIX, "EXP-20261207-01", SEO, "금액은 1,480,000원", ack))
        self.assertEqual((out, ack.calls), ("ok", [{}]))
        self.assertEqual(self.fixed, [("EXP-20261207-01", "@seoyeon", SEO, "금액은 1,480,000원", "D0")])

    # ------------------------------------------------------------------ task

    def test_task_flow(self):
        self.assertEqual(self.actions.on_click(press(cards.TASK_ACCEPT, "TASK-0001", SEO)), "ok")
        self.assertEqual((self.doc("TASK-0001")["status"], self.doc("TASK-0001")["reviewed_by"]), ("open", "@seoyeon"))
        self.assertEqual(self.actions.on_click(press(cards.TASK_BLOCKED, "TASK-0001", SEO)), "modal")
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_BLOCKED, "TASK-0001", SEO,
                                                     "고객 답장 대기", ack)), "ok")
        d = self.doc("TASK-0001")
        self.assertEqual((d["status"], d["blocked_reason"]), ("blocked", "고객 답장 대기"))
        self.assertIn("막혔어요", self.slack.posts_to("DU0MINJI")[-1]["text"])
        self.assertEqual(self.actions.on_click(press(cards.TASK_RESUME, "TASK-0001", SEO)), "ok")
        d = self.doc("TASK-0001")
        self.assertEqual(d["status"], "doing")
        self.assertNotIn("blocked_reason", d)
        self.assertEqual(self.actions.on_click(press(cards.TASK_DONE, "TASK-0001", SEO)), "ok")
        d = self.doc("TASK-0001")
        self.assertEqual((d["status"], d["done_at"], d["reviewed_by"]), ("done", "2026-12-08", "@seoyeon"))
        self.assertIn("끝냈어요", self.slack.posts_to("DU0MINJI")[-1]["text"])
        self.assertEqual(self.actions.on_click(press(cards.TASK_DONE, "TASK-0001", SEO)), "stale")

    def test_empty_modal_text_is_refused(self):
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_BLOCKED, "TASK-0001", SEO, "  ", ack)), "invalid")
        self.assertEqual(ack.calls[0]["response_action"], "errors")

    # ------------------------------------------------------------------ cards

    def test_send_card_goes_to_the_right_person_once(self):
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        self.assertEqual(len(self.slack.posts_to("DU0MINJI")), 1)
        self.assertEqual(self.actions.send_card("APR-0001"), "updated")   # same card refreshed, not reposted
        self.assertEqual(len(self.slack.posts_to("DU0MINJI")), 1)
        self.assertEqual(self.actions.send_card("EXP-20261207-01"), "sent")
        self.assertEqual(len(self.slack.posts_to("DU0SEO")), 1)
        self.store.update("TASK-0001", {"owner": "@hana"})              # no Slack ID in INV-PEOPLE
        self.assertEqual(self.actions.send_card("TASK-0001"), "no_id:@hana")


if __name__ == "__main__":
    unittest.main()
