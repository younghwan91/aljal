"""Approval follow-ups (bot/approvals.py) on both platforms: the daily reminder, the spending line,
the reject reason, and [사후 품의 올리기]. Slack runs through SlackMessenger and a recording client,
Discord through DiscordMessenger and fake discord objects; both reach the same Actions handlers."""
import datetime as dt
import unittest

from bot import approvals, cards
from bot.actions import Actions
from bot.config import load_app_config
from bot.people import People
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_MINJI, D_SEO
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, EXPENSE, MINJI, SEO, press, submit
from bot.tests.test_discord import DiscordBase

KST = dt.timezone(dt.timedelta(hours=9))
LATE = {**{k: v for k, v in EXPENSE.items() if k != "approval"}, "id": "EXP-20261207-02", "title": "하늘전자 · 모니터",
        "amount": 450000, "merchant": "하늘전자", "attachment": "attachments/receipts/2026/12/m.jpg"}
LATE_BODY = "# 하늘전자 · 모니터\n\n## 용도\n\n디자인 검수용 모니터\n"
SMALL = {**LATE, "id": "EXP-20261207-03", "amount": 45000, "title": "문구"}


def at(day, hour, minute=0):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=KST)


class SlackFollowupTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        fakes.write_record(self.root, "expenses", dict(EXPENSE), "# 노트북\n\n## 용도\n\n개발\n")
        fakes.write_record(self.root, "expenses", dict(LATE), LATE_BODY)
        fakes.write_record(self.root, "expenses", dict(SMALL), LATE_BODY)
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.messenger = SlackMessenger(self.slack)
        self.state = State(self.root / ".aljal/state.db")
        self.config = lambda: load_app_config(self.root)
        self.actions = Actions(self.store, self.people, self.messenger, self.state, self.config,
                               clock=fakes.fixed_clock(hour=14, minute=30))

    def doc(self, doc_id):
        return self.store.read(doc_id)[0]

    def scheduler(self, when):
        return Scheduler(self.store, self.people, self.messenger, self.state, self.config, clock=lambda: when)

    def card_buttons(self, post):
        return [e["action_id"] for b in post["blocks"] if b["type"] == "actions" for e in b["elements"]]

    # ------------------------------------------------------------------ reminder

    def test_waiting_approval_is_sent_again_once_a_day(self):
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        first = self.state.card("APR-0001")
        self.state.set_card("APR-0001", *first, at=at(7, 10))           # the card went out Monday 10:00
        self.assertEqual(self.scheduler(at(8, 9, 30)).remind_approvals(), [])   # 23.5 hours
        self.assertEqual(self.scheduler(at(8, 10)).remind_approvals(), ["approval-wait:APR-0001:2026-12-08"])
        posts = self.slack.posts_to("DU0MINJI")
        self.assertEqual(len(posts), 2)
        self.assertEqual(self.card_buttons(posts[1]), [cards.APPROVAL_APPROVE, cards.APPROVAL_REJECT])
        self.assertIn("요청한 지 1일, 아직 승인 대기 중이라 다시 보내요.", str(posts[1]["blocks"]))
        closed = self.slack.named("chat_update")[0]                       # the old card keeps no buttons
        self.assertEqual((closed["channel"], closed["ts"]), first)
        self.assertEqual(self.card_buttons(closed), [])
        self.assertIn("다시 보냈어요", str(closed["blocks"]))
        self.assertNotEqual(self.state.card("APR-0001"), first)        # the new card is the live one
        # once a day, and a restart remembers
        self.assertEqual(self.scheduler(at(8, 16)).remind_approvals(), [])
        self.assertEqual(self.scheduler(at(9, 9, 30)).remind_approvals(), [])   # 23.5 hours after the reminder
        self.assertEqual(self.scheduler(at(9, 10)).remind_approvals(), ["approval-wait:APR-0001:2026-12-09"])
        self.assertEqual(len(self.slack.posts_to("DU0MINJI")), 3)
        # decided: no more reminders
        channel, ts = self.state.card("APR-0001")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI, channel, ts)), "ok")
        self.assertEqual(self.scheduler(at(10, 11)).remind_approvals(), [])

    def test_no_reminder_at_night_on_weekends_or_without_an_id(self):
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        self.state.set_card("APR-0001", *self.state.card("APR-0001"), at=at(3, 10))
        self.assertEqual(self.scheduler(at(8, 22)).remind_approvals(), [])
        self.assertEqual(self.scheduler(at(8, 7)).remind_approvals(), [])
        self.assertEqual(self.scheduler(at(12, 10)).remind_approvals(), [])     # Saturday
        self.store.update("APR-0001", {"approver": "@hana"})                  # no Slack ID
        self.assertEqual(self.scheduler(at(8, 10)).remind_approvals(), [])
        self.assertEqual(len(self.slack.posts_to("DU0MINJI")), 1)

    def test_without_a_card_on_record_the_request_day_counts(self):
        # the state db was lost: requested on 12-07, so 24 hours from the end of that day
        self.assertEqual(self.scheduler(at(8, 20)).remind_approvals(), [])
        self.assertEqual(self.scheduler(at(9, 8)).remind_approvals(), ["approval-wait:APR-0001:2026-12-09"])
        self.assertIn("요청한 지 2일", str(self.slack.posts_to("DU0MINJI")[0]["blocks"]))

    # ------------------------------------------------------------------ spending

    def test_spending_on_the_approval_card_and_the_receipt(self):
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        channel, ts = self.state.card("APR-0001")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI, channel, ts)), "ok")
        self.assertEqual(self.doc("APR-0001")["status"], "approved")          # the receipt is not confirmed yet
        decided = self.slack.named("chat_update")[-1]
        self.assertIn("집행 현황: 승인 150만 / 집행 149만 / 잔액 1만 (확인 전 149만 포함)", str(decided["blocks"]))
        self.assertIn("연결된 지출까지 승인 150만", self.slack.posts_to("DU0SEO")[-1]["text"])
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261207-01", SEO, "DU0SEO", "9.9")),
                         "ok")
        receipt, refreshed = self.slack.named("chat_update")[-1], self.slack.named("chat_update")[-2]
        self.assertEqual(receipt["ts"], "9.9")
        self.assertIn("`APR-0001` 승인 150만 / 집행 149만 / 잔액 1만", str(receipt["blocks"]))
        self.assertEqual((refreshed["channel"], refreshed["ts"]), (channel, ts))
        self.assertIn("집행 현황: 승인 150만 / 집행 149만 / 잔액 1만", str(refreshed["blocks"]))
        self.assertNotIn("확인 전", str(refreshed["blocks"]))
        self.assertEqual(self.doc("APR-0001")["status"], "purchased")

    # ------------------------------------------------------------------ after the fact

    def test_late_button_only_over_the_threshold_without_an_approval(self):
        self.assertEqual(self.actions.send_card("EXP-20261207-02"), "sent")
        self.assertEqual(self.actions.send_card("EXP-20261207-03"), "sent")   # 45,000: under the threshold
        self.assertEqual(self.actions.send_card("EXP-20261207-01"), "sent")   # names APR-0001
        late, small, linked = self.slack.posts_to("DU0SEO")
        self.assertEqual(self.card_buttons(late), [cards.EXPENSE_CONFIRM, cards.EXPENSE_FIX, cards.EXPENSE_LATE_APPROVAL])
        self.assertIn("@minji에게 승인 카드를 보냅니다", str(late["blocks"]))     # the confirm names the approver
        self.assertEqual(self.card_buttons(small), [cards.EXPENSE_CONFIRM, cards.EXPENSE_FIX])
        self.assertEqual(self.card_buttons(linked), [cards.EXPENSE_CONFIRM, cards.EXPENSE_FIX])

    def test_late_button_refuses_anyone_but_the_spender(self):
        before = fakes.git_log(self.root)
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, "EXP-20261207-02", MINJI)), "denied")
        self.assertIn("@seoyeon만", self.slack.named("chat_postEphemeral")[0]["text"])
        self.assertEqual(fakes.git_log(self.root), before)
        self.assertIsNone(self.store.read("APR-0002"))
        self.assertNotIn("approval", self.doc("EXP-20261207-02"))

    def test_late_approval_is_created_requested_and_sent_to_the_approver(self):
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, "EXP-20261207-02", SEO)), "ok")
        apr, body = self.store.read("APR-0002")
        self.assertEqual({k: apr.get(k) for k in ("title", "date", "owner", "status", "created_by", "approver",
                                                  "amount", "vendor", "payment_method", "expenses")},
                         {"title": "하늘전자 · 모니터 (사후 품의)", "date": "2026-12-08", "owner": "@seoyeon",
                          "status": "requested", "created_by": "human", "approver": "@minji", "amount": 450000,
                          "vendor": "하늘전자", "payment_method": "corp_card", "expenses": ["EXP-20261207-02"]})
        self.assertIn("## 목적\n\n디자인 검수용 모니터\n\n사후 품의: 2026-12-07에 이미 결제했다 (`EXP-20261207-02`).", body)
        self.assertIn("| 하늘전자 · 모니터 | 1 | 450,000 | 450,000 |", body)
        self.assertIn("- 영수증: `EXP-20261207-02` (attachments/receipts/2026/12/m.jpg)", body)
        self.assertEqual(self.doc("EXP-20261207-02")["approval"], "APR-0002")
        log = [line.split("|")[1] for line in fakes.git_log(self.root)[:3]]
        self.assertEqual(log, ["records: note Slack card of APR-0002", "records: link EXP-20261207-02 to APR-0002",
                               "records: add APR-0002 (approval after the fact for EXP-20261207-02) by @seoyeon"])
        self.assertEqual(fakes.git_status(self.root), "")
        card = self.slack.posts_to("DU0MINJI")
        self.assertEqual(len(card), 1)
        self.assertEqual(self.card_buttons(card[0]), [cards.APPROVAL_APPROVE, cards.APPROVAL_REJECT])
        # the spender's card: the late button is gone, the approval is named, the other buttons stay
        mine = self.slack.named("chat_update")[-1]
        self.assertEqual((mine["channel"], mine["ts"]), ("D0", "111.1"))
        self.assertEqual(self.card_buttons(mine), [cards.EXPENSE_CONFIRM, cards.EXPENSE_FIX])
        self.assertIn("사후 품의 `APR-0002` 올림 — @minji 승인 대기", str(mine["blocks"]))
        # twice does nothing
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, "EXP-20261207-02", SEO)), "stale")
        self.assertIsNone(self.store.read("APR-0003"))
        # confirm the receipt, then approve: the purchase is already made
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261207-02", SEO)), "ok")
        self.assertEqual(self.doc("APR-0002")["status"], "requested")
        channel, ts = self.state.card("APR-0002")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0002", MINJI, channel, ts)), "ok")
        apr = self.doc("APR-0002")
        self.assertEqual((apr["status"], apr["decided_by"], apr["approved_amount"]), ("purchased", "@minji", 450000))
        self.assertIn("승인 45만 / 집행 45만 / 잔액 0", self.slack.posts_to("DU0SEO")[-1]["text"])

    def test_a_confirmed_expense_can_still_ask_for_its_approval(self):
        exp = "EXP-20261207-02"
        self.assertEqual(self.actions.send_card(exp), "sent")
        channel, ts = self.state.card(exp)

        def mine():
            return [c for c in self.slack.named("chat_update") if c["ts"] == ts][-1]
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, exp, SEO, channel, ts)), "ok")
        self.assertEqual(self.card_buttons(mine()), [cards.EXPENSE_LATE_APPROVAL])   # the way out stays
        self.assertIn("확인됨 — @seoyeon", str(mine()["blocks"]))
        self.assertIsNotNone(self.actions.confirm_for(cards.EXPENSE_LATE_APPROVAL, exp, SEO))
        self.assertIsNone(self.actions.confirm_for(cards.EXPENSE_LATE_APPROVAL, exp, MINJI))
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, exp, MINJI, channel, ts)), "denied")
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, exp, SEO, channel, ts)), "ok")
        doc = self.doc(exp)
        self.assertEqual((doc["status"], doc["reviewed_by"], doc["approval"]), ("recorded", "@seoyeon", "APR-0002"))
        self.assertEqual((self.doc("APR-0002")["status"], self.doc("APR-0002")["expenses"]), ("requested", [exp]))
        self.assertEqual(self.card_buttons(mine()), [])
        self.assertIn("사후 품의 `APR-0002` 올림", str(mine()["blocks"]))
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, exp, SEO, channel, ts)), "stale")
        self.assertIsNone(self.store.read("APR-0003"))
        # turned down: the confirmed card offers it again
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_APPROVAL_REJECT, "APR-0002", MINJI, "필요 없음")), "ok")
        self.assertEqual(self.card_buttons(mine()), [cards.EXPENSE_LATE_APPROVAL])
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, exp, SEO, channel, ts)), "ok")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0003", MINJI)), "ok")
        self.assertEqual((self.doc("APR-0003")["status"], self.doc(exp)["status"]), ("purchased", "recorded"))

    def test_an_unspent_approval_is_named_before_a_second_one_is_made(self):
        exp = "EXP-20261207-02"
        for status, shown, how in (("needs_info", "승인 대기", f"`{exp}는 APR-0005로 산 거야`"),
                                   ("recorded", "승인됨", f"`records/expenses/{exp}.md`의 `approval`")):
            with self.subTest(status):
                self.setUp()
                self.assertEqual(self.actions.send_card(exp), "sent")
                channel, ts = self.state.card(exp)
                fakes.write_record(self.root, "approvals", dict(APPROVAL, id="APR-0005", amount=900000, status=(
                    "requested" if status == "needs_info" else "approved")), APPROVAL_BODY)   # after the card went out
                if status == "recorded":
                    self.assertTrue(self.store.update(exp, {"status": status, "reviewed_by": "@seoyeon"}).ok)
                late = lambda value: self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, value, SEO, channel, ts))
                self.assertEqual(late(exp), "stale")
                self.assertEqual(len(self.store.all_of("approval")), 2)
                card = self.slack.named("chat_update")[-1]
                for part in ("`APR-0005`", shown, how, "올리지 마세요"):
                    self.assertIn(part, str(card["blocks"]))
                value = next(e["value"] for b in card["blocks"] if b["type"] == "actions" for e in b["elements"]
                             if e["action_id"] == cards.EXPENSE_LATE_APPROVAL)
                self.assertIsNotNone(self.actions.confirm_for(cards.EXPENSE_LATE_APPROVAL, value, SEO))
                self.assertEqual(late(value), "ok")   # another purchase after all
                self.assertEqual([a["expenses"] for a in self.store.all_of("approval") if "사후 품의" in a["title"]], [[exp]])

    def test_an_approval_that_cannot_be_this_purchase_is_not_named(self):
        doc = self.doc("EXP-20261207-02")
        for other in (dict(amount=409000), dict(owner="@jun"), dict(status="draft"), dict(expenses=["EXP-20261207-03"])):
            with self.subTest(other):
                fakes.write_record(self.root, "approvals", {**APPROVAL, "id": "APR-0005", "amount": 900000, **other}, APPROVAL_BODY)
                self.assertEqual(approvals.unspent_for(self.store, doc), [])

    def test_an_approval_the_price_may_go_over_by_a_tenth_is_named(self):
        fakes.write_record(self.root, "approvals", {**APPROVAL, "id": "APR-0005", "amount": 410000}, APPROVAL_BODY)
        self.assertEqual([a["id"] for a in approvals.unspent_for(self.store, self.doc("EXP-20261207-02"))], ["APR-0005"])

    def test_late_approver_follows_the_company_rules(self):
        rules = self.config().approval
        self.assertEqual(approvals.late_approver(self.store, rules, self.doc("EXP-20261207-02")), "@minji")
        self.assertEqual(approvals.late_approver(self.store, rules, self.doc("EXP-20261207-03")), "")
        self.assertEqual(approvals.late_approver(self.store, rules, self.doc("EXP-20261207-01")), "")
        # named only from the approval's side still counts as linked
        self.store.update("APR-0001", {"expenses": ["EXP-20261207-02"]})
        self.assertEqual(approvals.late_approver(self.store, rules, self.doc("EXP-20261207-02")), "")

    def test_a_rejected_approval_lets_the_spender_ask_again(self):
        self.assertEqual(self.actions.send_card("EXP-20261207-02"), "sent")
        channel, ts = self.state.card("EXP-20261207-02")
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, "EXP-20261207-02", SEO, channel, ts)), "ok")
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_APPROVAL_REJECT, "APR-0002", MINJI, "필요 없음")), "ok")
        redrawn = [c for c in self.slack.named("chat_update") if c["ts"] == ts][-1]
        self.assertEqual(self.card_buttons(redrawn),
                         [cards.EXPENSE_CONFIRM, cards.EXPENSE_FIX, cards.EXPENSE_LATE_APPROVAL])
        self.assertIn("연결된 품의가 반려되거나 취소됐어요", str(redrawn["blocks"]))
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, "EXP-20261207-02", SEO, channel, ts)), "ok")
        self.assertEqual((self.doc("EXP-20261207-02")["approval"], self.doc("APR-0003")["status"]),
                         ("APR-0003", "requested"))
        self.store.update("APR-0003", {"status": "cancelled"})
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261207-02", SEO)), "ok")   # never a block

    def test_zero_approved_by_hand_is_recorded_as_shown(self):
        self.store.update("APR-0001", {"approved_amount": 0})
        self.assertIn("승인 금액: **0원**", "\n".join(cards.approval_card(*self.store.read("APR-0001")).lines))
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "ok")
        self.assertEqual(self.doc("APR-0001")["approved_amount"], 0)

    def test_reject_reason_is_refused_when_empty(self):
        from bot.tests.test_actions import Ack
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_APPROVAL_REJECT, "APR-0001", MINJI, "  ", ack)),
                         "invalid")
        self.assertEqual(ack.calls[0]["response_action"], "errors")
        self.assertEqual(self.doc("APR-0001")["status"], "requested")


class DiscordFollowupTests(DiscordBase):
    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        fakes.write_record(self.root, "expenses", dict(EXPENSE), "# 노트북\n\n## 용도\n\n개발\n")   # spends it
        fakes.write_record(self.root, "expenses", dict(LATE), LATE_BODY)

    def scheduler(self, when):
        return Scheduler(self.store, self.people, self.messenger, self.state, self.config, clock=lambda: when)

    def test_waiting_approval_is_sent_again_once_a_day(self):
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        first = self.state.card("APR-0001")
        self.state.set_card("APR-0001", *first, at=at(7, 10))
        self.assertEqual(self.scheduler(at(8, 9)).remind_approvals(), [])
        self.assertEqual(self.scheduler(at(8, 10, 30)).remind_approvals(), ["approval-wait:APR-0001:2026-12-08"])
        self.assertEqual(self.scheduler(at(8, 11)).remind_approvals(), [])
        posts = self.client.posts_to(fd.dm_of(D_MINJI))
        self.assertEqual(len(posts), 2)
        self.assertEqual([fakes.unstamped(b.custom_id) for b in posts[1].view.children],
                         ["aljal-ask:approval_approve:APR-0001", "aljal:approval_reject:APR-0001"])
        self.assertIn("다시 보내요", posts[1].embed.footer)
        old = self.client.edits[-1]
        self.assertEqual((str(old.channel), str(old.id)), first)
        self.assertIsNone(old.view)
        self.assertEqual(self.state.card("APR-0001"), (fd.dm_of(D_MINJI), str(posts[1].id)))

    def ask_and_confirm(self, custom_id, user, channel, message):
        ask = self.interact(fd.FakeInteraction(custom_id, user, channel, message))
        prompt = ask.named("send_message")[0]
        self.assertTrue(prompt["ephemeral"])
        return self.interact(fd.FakeInteraction(prompt["view"].children[0].custom_id, user, channel, 1))

    def test_late_button_refuses_anyone_but_the_spender(self):
        self.assertEqual(self.actions.send_card("EXP-20261207-02"), "sent")
        channel, message = self.state.card("EXP-20261207-02")
        card = self.client.posts_to(channel)[0]
        self.assertEqual([b.custom_id for b in card.view.children][-1], "aljal-ask:expense_late_approval:EXP-20261207-02")
        ask = self.interact(fd.FakeInteraction("aljal-ask:expense_late_approval:EXP-20261207-02", D_MINJI, channel, message))
        self.assertEqual(ask.named("send_message"), [])                     # refused before the question
        self.assertEqual(ask.named("followup")[0]["content"], "이 버튼은 @seoyeon만 누를 수 있어요 (쓴 사람).")
        self.assertIsNone(self.store.read("APR-0002"))

    def test_late_approval_is_created_and_sent_to_the_approver(self):
        self.assertEqual(self.actions.send_card("EXP-20261207-02"), "sent")
        channel, message = self.state.card("EXP-20261207-02")
        yes = self.ask_and_confirm("aljal-ask:expense_late_approval:EXP-20261207-02", D_SEO, channel, message)
        self.assertEqual(yes.named("edit_original")[0]["content"], "처리했어요.")
        apr = self.doc("APR-0002")
        self.assertEqual((apr["status"], apr["owner"], apr["approver"], apr["amount"], apr["expenses"]),
                         ("requested", "@seoyeon", "@minji", 450000, ["EXP-20261207-02"]))
        self.assertEqual(self.doc("EXP-20261207-02")["approval"], "APR-0002")
        card = self.client.posts_to(fd.dm_of(D_MINJI))[-1]
        self.assertIn("APR-0002", card.embed.title)
        mine = self.client.edits[-1]
        self.assertEqual((str(mine.channel), str(mine.id)), (channel, message))
        self.assertEqual([fakes.unstamped(b.custom_id) for b in mine.view.children],
                         ["aljal:expense_confirm:EXP-20261207-02", "aljal:expense_fix:EXP-20261207-02"])
        self.assertIn("사후 품의 `APR-0002` 올림", mine.embed.footer)

    def test_reject_reason_form_round_trip(self):
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        channel, message = self.state.card("APR-0001")
        opened = self.interact(fd.FakeInteraction("aljal:approval_reject:APR-0001", D_MINJI, channel, message))
        modal = opened.named("send_modal")[0]["modal"]
        self.assertEqual(modal.custom_id, f"aljal-form:approval_reject_reason:APR-0001:{channel}:{message}")
        forged = self.interact(fd.modal_submit(modal.custom_id, D_SEO, channel, "싫어요", message))
        self.assertEqual(forged.named("send_message")[0]["content"], "@minji만 반려할 수 있어요.")
        self.assertEqual(self.doc("APR-0001")["status"], "requested")
        done = self.interact(fd.modal_submit(modal.custom_id, D_MINJI, channel, "다음 분기 예산으로", message))
        self.assertEqual(done.calls[0][0], "defer")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"]), ("rejected", "@minji"))
        edit = self.client.edits[-1]
        self.assertEqual((str(edit.channel), str(edit.id)), (channel, message))
        self.assertIsNone(edit.view)
        self.assertIn("반려됨 — @minji", edit.embed.footer)
        notice = self.client.posts_to(fd.dm_of(D_SEO))[-1].content
        self.assertIn("사유: 다음 분기 예산으로", notice)


if __name__ == "__main__":
    unittest.main()
