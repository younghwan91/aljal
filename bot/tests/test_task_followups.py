"""Task follow-through (bot/task_followups.py) on Slack and Discord, against the real validate.py.

Owner: [하루 미루기] [기한 변경] [넘기기]. Requester: [3일 연장] [담당 변경] [취소], on the card that
goes out when a task is late or stuck. Each button refuses everyone else, writes due/owner/status
plus one `## 변경 기록` line, and the records still pass validate.
"""
import datetime as dt
import unittest

from bot import cards
from bot.actions import Actions
from bot.config import load_app_config
from bot.people import People
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger, blocks
from bot.store import RecordStore, State
from bot.task_followups import add_history, requester_card, resolve_due
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_MINJI, D_SEO
from bot.tests.test_actions import JUN, MINJI, SEO, Ack, press, submit
from bot.tests.test_discord import DiscordBase

TASK = {"type": "task", "id": "TASK-0001", "title": "견적서 보내기", "date": "2026-12-07", "owner": "@seoyeon",
        "status": "open", "created_by": "agent", "reviewed_by": "@seoyeon", "requested_by": "@minji",
        "due": "2026-12-11", "due_text": "금요일까지", "source": "slack"}
BODY = "# 견적서 보내기\n\n## 할 일\n\n견적서를 고객사에 보낸다.\n\n## 완료 기준\n\n- 고객사가 받았다고 답한다\n"
OWNER_BUTTONS = (cards.TASK_POSTPONE, cards.TASK_DUE, cards.TASK_HANDOFF)
REQUESTER_BUTTONS = (cards.TASK_EXTEND, cards.TASK_REASSIGN, cards.TASK_DROP)
TODAY = dt.date(2026, 12, 8)    # a Tuesday; the tests' clock says 14:30 KST


def action_ids(slack_blocks):
    return [e["action_id"] for b in slack_blocks if b["type"] == "actions" for e in b["elements"]]


def footer(slack_blocks):
    return next((b["elements"][0]["text"] for b in slack_blocks if b["type"] == "context"), "")


class ResolveDueTests(unittest.TestCase):
    def test_the_task_skill_table(self):
        cases = {
            "2026-12-18": "2026-12-18", "2026.12.18": "2026-12-18", "오늘": "2026-12-08", "오늘 6시까지": "2026-12-08",
            "내일": "2026-12-09", "모레": "2026-12-10", "3일 안에": "2026-12-11", "10일 뒤": "2026-12-18",
            "화요일까지": "2026-12-08", "금요일까지": "2026-12-11", "월요일": "2026-12-14",
            "이번 주 목요일": "2026-12-10", "이번 주": "2026-12-11", "다음 주": "2026-12-18",
            "다음 주 수요일까지": "2026-12-16", "15일까지": "2026-12-15", "5일까지": "2027-01-05",
            "12/20": "2026-12-20", "1월 4일": "2027-01-04", "월말": "2026-12-31", "이번 달": "2026-12-31",
            "연말 전": "2026-12-31", "금": "2026-12-11", "다음 주 금": "2026-12-18", "이번 주 월": "2026-12-07",
            "내일쯤": "2026-12-09", "금요일 전까지": "2026-12-11", "12-24": "2026-12-24", "2027.01.08": "2027-01-08",
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(resolve_due(text, TODAY), dt.date.fromisoformat(want))

    def test_words_outside_the_table_are_not_guessed(self):
        for text in ("빨리", "ASAP", "다음에", "주말", "", "2026-02-30", "13/40", "일", "아무때나"):
            with self.subTest(text=text):
                self.assertIsNone(resolve_due(text, TODAY))

    def test_history_is_appended_under_its_own_section(self):
        once = add_history(BODY, "2026-12-08 14:30 @seoyeon: 기한 a → b (하루 미루기)")
        self.assertTrue(once.endswith("## 변경 기록\n\n- 2026-12-08 14:30 @seoyeon: 기한 a → b (하루 미루기)\n"))
        twice = add_history(once + "\n## 메모\n\nx\n", "2 @jun: c")     # a section after it stays after it
        self.assertIn("- 2026-12-08 14:30 @seoyeon: 기한 a → b (하루 미루기)\n- 2 @jun: c\n\n## 메모", twice)


class SlackFollowupTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.real_repo()
        fakes.write_record(self.root, "tasks", dict(TASK), BODY)
        self.store = RecordStore(self.root)
        self.slack = fakes.FakeSlack()
        self.state = State(self.root / ".aljal/state.db")
        self.actions = Actions(self.store, People(self.root), SlackMessenger(self.slack), self.state,
                               lambda: load_app_config(self.root), clock=fakes.fixed_clock(hour=14, minute=30))
        self.assertEqual(self.actions.send_card("TASK-0001"), "sent")      # the owner's card in DU0SEO
        self.owner_card = self.state.card("TASK-0001")

    def doc(self):
        return self.store.read("TASK-0001")[0]

    def text(self):
        return self.store.path_of("TASK-0001").read_text(encoding="utf-8")

    def validate_all(self):
        proc = self.store.run_script("validate.py", "records")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertEqual(fakes.git_status(self.root), "")

    def updates_of(self, channel, ts):
        return [u for u in self.slack.named("chat_update") if (u["channel"], u["ts"]) == (channel, ts)]

    # ------------------------------------------------------------------ permissions

    def test_every_followup_button_refuses_the_wrong_person(self):
        self.assertEqual(set(OWNER_BUTTONS + REQUESTER_BUTTONS), set(cards.TASK_FOLLOWUP_IDS))
        before, commits = self.text(), fakes.git_log(self.root)
        for action in OWNER_BUTTONS:
            for user in (MINJI, JUN, "U0STRANGER"):
                with self.subTest(action=action, user=user):
                    self.assertEqual(self.actions.on_click(press(action, "TASK-0001", user)), "denied")
        for action in REQUESTER_BUTTONS:
            for user in (SEO, JUN):
                with self.subTest(action=action, user=user):
                    self.assertEqual(self.actions.on_click(press(action, "TASK-0001", user)), "denied")
        refusals = [kw["text"] for kw in self.slack.named("chat_postEphemeral")]
        self.assertEqual(len(refusals), 3 * 3 + 3 * 2)
        self.assertIn("이 버튼은 @seoyeon만 누를 수 있어요 (담당자).", refusals)
        self.assertIn("이 버튼은 @minji만 누를 수 있어요 (요청한 사람).", refusals)
        # a forged form submission is checked again
        for form, user, text in ((cards.VIEW_TASK_DUE, MINJI, "모레"), (cards.VIEW_TASK_HANDOFF, MINJI, "@jun"),
                                 (cards.VIEW_TASK_REASSIGN, SEO, "@jun")):
            with self.subTest(form=form):
                ack = Ack()
                self.assertEqual(self.actions.on_form(submit(form, "TASK-0001", user, text, ack)), "denied")
                self.assertEqual(ack.calls[0]["response_action"], "errors")
        self.assertEqual(self.text(), before)
        self.assertEqual(fakes.git_log(self.root), commits)
        self.assertEqual(self.slack.named("views_open"), [])
        self.assertEqual(self.slack.named("chat_update"), [])

    # ------------------------------------------------------------------ owner

    def test_postpone_moves_the_due_date_a_day_and_logs_it(self):
        self.assertEqual(self.actions.on_click(press(cards.TASK_POSTPONE, "TASK-0001", SEO, *self.owner_card)), "ok")
        d = self.doc()
        self.assertEqual((d["due"], d["status"], d["reviewed_by"]), ("2026-12-12", "open", "@seoyeon"))
        self.assertNotIn("due_text", d)                    # "금요일까지" no longer says the date
        self.assertIn("## 변경 기록\n\n- 2026-12-08 14:30 @seoyeon: 기한 2026-12-11 → 2026-12-12 (하루 미루기)\n",
                      self.text())
        self.assertIn("TASK-0001 postponed by @seoyeon", fakes.git_log(self.root)[0])
        card = self.updates_of(*self.owner_card)[-1]["blocks"]
        self.assertIn(cards.TASK_DONE, action_ids(card))   # the card keeps its buttons
        self.assertTrue(footer(card).startswith("하루 미루기 — 기한 2026-12-12"))
        self.assertIn("2026-12-11 → 2026-12-12", self.slack.posts_to("DU0MINJI")[-1]["text"])
        # a late task moves to tomorrow, not to a day that is still past
        self.store.update("TASK-0001", {"due": "2026-12-05"})
        self.assertEqual(self.actions.on_click(press(cards.TASK_POSTPONE, "TASK-0001", SEO)), "ok")
        self.assertEqual(self.doc()["due"], "2026-12-09")
        self.validate_all()

    def test_due_form_takes_a_date_or_words_and_refuses_the_past(self):
        self.assertEqual(self.actions.on_click(press(cards.TASK_DUE, "TASK-0001", SEO)), "modal")
        self.assertEqual(self.slack.named("views_open")[0]["view"]["callback_id"], cards.VIEW_TASK_DUE)
        for text, why in (("2026-12-01", "지난 날짜"), ("어제", "알아보지 못했어요"), ("금요일까지", "같아요")):
            with self.subTest(text=text):
                ack = Ack()
                self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_DUE, "TASK-0001", SEO, text, ack)),
                                 "invalid")
                self.assertIn(why, ack.calls[0]["errors"]["text"])
        self.assertEqual(self.doc()["due"], "2026-12-11")
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_DUE, "TASK-0001", SEO, "다음 주 수요일", ack)), "ok")
        self.assertEqual(ack.calls, [{}])
        d = self.doc()
        self.assertEqual((d["due"], d["due_text"]), ("2026-12-16", "다음 주 수요일"))
        self.assertIn("- 2026-12-08 14:30 @seoyeon: 기한 2026-12-11 → 2026-12-16 (기한 변경, 다음 주 수요일)", self.text())
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_DUE, "TASK-0001", SEO, "2026-12-20")), "ok")
        self.assertEqual(self.doc()["due"], "2026-12-20")
        self.assertNotIn("due_text", self.doc())
        self.validate_all()

    def test_handoff_gives_the_new_owner_a_fresh_card(self):
        self.store.update("TASK-0001", {"status": "blocked", "blocked_reason": "단가 미정"})
        self.assertEqual(self.actions.on_click(press(cards.TASK_HANDOFF, "TASK-0001", SEO)), "modal")
        self.assertEqual(self.slack.named("views_open")[0]["view"]["callback_id"], cards.VIEW_TASK_HANDOFF)
        for text, why in (("@seoyeon", "이미 @seoyeon"), ("@nobody", "없는 사람")):
            ack = Ack()
            self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_HANDOFF, "TASK-0001", SEO, text, ack)),
                             "invalid")
            self.assertIn(why, ack.calls[0]["errors"]["text"])
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_HANDOFF, "TASK-0001", SEO, "@jun")), "ok")
        d = self.doc()
        self.assertEqual((d["owner"], d["status"], d["reviewed_by"]), ("@jun", "proposed", "@seoyeon"))
        self.assertNotIn("blocked_reason", d)
        self.assertIn("- 2026-12-08 14:30 @seoyeon: 담당 @seoyeon → @jun (넘기기)", self.text())
        fresh = self.slack.posts_to("DU0JUN")[-1]["blocks"]
        self.assertEqual(action_ids(fresh)[0], cards.TASK_ACCEPT)
        self.assertEqual(self.state.card("TASK-0001")[0], "DU0JUN")
        for where in (("D0", "111.1"), self.owner_card):          # the card pressed and the one on record
            closed = self.updates_of(*where)[-1]["blocks"]
            self.assertEqual(action_ids(closed), [])
            self.assertTrue(footer(closed).startswith("넘김 — @jun에게"))
        self.assertIn("@jun에게 넘겼어요", self.slack.posts_to("DU0MINJI")[-1]["text"])
        self.assertEqual(self.actions.on_click(press(cards.TASK_POSTPONE, "TASK-0001", SEO)), "denied")
        self.validate_all()

    # ------------------------------------------------------------------ requester

    def test_extend_counts_three_days_from_today_when_late(self):
        self.store.update("TASK-0001", {"due": "2026-12-05", "title": "[홈택스](https://evil.example)"})
        self.assertEqual(self.actions.on_click(press(cards.TASK_EXTEND, "TASK-0001", MINJI, "DU0MINJI", "222.2")), "ok")
        d = self.doc()
        self.assertEqual((d["due"], d["reviewed_by"], d["owner"]), ("2026-12-11", "@minji", "@seoyeon"))
        self.assertIn("- 2026-12-08 14:30 @minji: 기한 2026-12-05 → 2026-12-11 (3일 연장)", self.text())
        mine = self.updates_of("DU0MINJI", "222.2")[-1]["blocks"]
        self.assertEqual(action_ids(mine), [])
        self.assertTrue(footer(mine).startswith("3일 연장 — 기한 2026-12-11"), footer(mine))
        self.assertIn("2026-12-11", self.updates_of(*self.owner_card)[-1]["text"])   # owner's card refreshed
        self.assertIn("3일 늘렸어요", self.slack.posts_to("DU0SEO")[-1]["text"])
        self.assertIn("[홈택스] (https://evil.example)", self.slack.posts_to("DU0SEO")[-1]["text"])   # no disguised link
        self.validate_all()

    def test_reassign_moves_the_task_to_someone_else(self):
        self.assertEqual(self.actions.on_click(press(cards.TASK_REASSIGN, "TASK-0001", MINJI)), "modal")
        self.assertEqual(self.slack.named("views_open")[0]["view"]["callback_id"], cards.VIEW_TASK_REASSIGN)
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_REASSIGN, "TASK-0001", MINJI, "준")), "ok")
        d = self.doc()
        self.assertEqual((d["owner"], d["status"], d["reviewed_by"]), ("@jun", "proposed", "@minji"))
        self.assertIn("- 2026-12-08 14:30 @minji: 담당 @seoyeon → @jun (담당 변경)", self.text())
        old = self.updates_of(*self.owner_card)[-1]["blocks"]
        self.assertEqual(action_ids(old), [])
        self.assertTrue(footer(old).startswith("담당 변경 — @jun (@minji)"), footer(old))
        self.assertIn("담당을 @jun(으)로 바꿨어요", self.slack.posts_to("DU0SEO")[-1]["text"])
        self.assertEqual(action_ids(self.slack.posts_to("DU0JUN")[-1]["blocks"])[0], cards.TASK_ACCEPT)
        self.validate_all()

    def test_cancel_asks_first_then_closes_both_cards(self):
        drop = blocks(requester_card(self.doc(), BODY))[1]["elements"][2]
        self.assertEqual((drop["action_id"], drop["confirm"]["title"]["text"]), (cards.TASK_DROP, "이 업무를 취소할까요?"))
        self.assertEqual(self.actions.confirm_for(cards.TASK_DROP, "TASK-0001", MINJI).yes, "업무 취소")
        for user in (SEO, "U0STRANGER", ""):                                # the owner, a stranger: not theirs to cancel
            self.assertIsNone(self.actions.confirm_for(cards.TASK_DROP, "TASK-0001", user))
        self.assertEqual(self.actions.on_click(press(cards.TASK_DROP, "TASK-0001", MINJI, "DU0MINJI", "222.2")), "ok")
        d = self.doc()
        self.assertEqual((d["status"], d["reviewed_by"]), ("dropped", "@minji"))
        self.assertIn("- 2026-12-08 14:30 @minji: 취소 (open → dropped)", self.text())
        self.assertTrue(footer(self.updates_of("DU0MINJI", "222.2")[-1]["blocks"]).startswith("취소함"))
        self.assertTrue(footer(self.updates_of(*self.owner_card)[-1]["blocks"]).startswith("취소됨 — @minji"))
        self.assertIn("취소했어요", self.slack.posts_to("DU0SEO")[-1]["text"])
        self.assertEqual(self.actions.on_click(press(cards.TASK_DROP, "TASK-0001", MINJI)), "stale")
        self.assertIsNone(self.actions.confirm_for(cards.TASK_DROP, "TASK-0001", MINJI))
        self.validate_all()

    def test_blocked_tells_the_requester_with_the_three_buttons(self):
        self.assertEqual(self.actions.on_click(press(cards.TASK_BLOCKED, "TASK-0001", SEO)), "modal")
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_BLOCKED, "TASK-0001", SEO, "고객 답장 대기")), "ok")
        told = self.slack.posts_to("DU0MINJI")[-1]
        self.assertIn("막혔어요: 고객 답장 대기", told["text"])
        self.assertEqual(action_ids(told["blocks"]), list(REQUESTER_BUTTONS))
        self.assertEqual(self.actions.on_click(press(cards.TASK_EXTEND, "TASK-0001", MINJI)), "ok")
        self.assertEqual((self.doc()["status"], self.doc()["due"]), ("blocked", "2026-12-14"))
        self.validate_all()


def task(i, owner, due, status="open", requester="@minji"):
    return {"type": "task", "id": f"TASK-{i:04d}", "title": f"일 {i}", "date": "2026-12-01", "owner": owner,
            "status": status, "created_by": "human", "reviewed_by": "", "requested_by": requester, "due": due,
            "source": "slack"}


class OverdueReminderTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        fakes.write_record(self.root, "tasks", task(1, "@seoyeon", "2026-12-05"))                      # late
        fakes.write_record(self.root, "tasks", task(2, "@jun", "2026-12-07", "doing", "@jun"))         # late, own
        fakes.write_record(self.root, "tasks", task(3, "@seoyeon", "2026-12-01", "blocked"))           # told on block
        fakes.write_record(self.root, "tasks", task(4, "@seoyeon", "2026-12-01", "done"))
        fakes.write_record(self.root, "tasks", task(5, "@seoyeon", "2026-12-08"))                      # due today
        fakes.write_record(self.root, "tasks", task(6, "@seoyeon", "2026-12-01", requester="@hana"))   # no Slack ID
        self.slack = fakes.FakeSlack()
        self.state = State(self.root / ".aljal/state.db")

    def scheduler(self, **clock):
        return Scheduler(RecordStore(self.root), People(self.root), SlackMessenger(self.slack), self.state,
                         lambda: load_app_config(self.root), clock=fakes.fixed_clock(**clock))

    def test_once_a_day_to_the_requester_or_the_self_assigned_owner(self):
        self.assertEqual(self.scheduler(hour=9).remind_overdue(),
                         ["overdue:TASK-0001:2026-12-08", "overdue:TASK-0002:2026-12-08"])
        ask = self.slack.posts_to("DU0MINJI")
        self.assertEqual(len(ask), 1)
        self.assertIn("기한(2026-12-05)이 지났어요", ask[0]["text"])
        self.assertIn("(3일 지남)", ask[0]["blocks"][0]["text"]["text"])
        self.assertEqual(action_ids(ask[0]["blocks"]), list(REQUESTER_BUTTONS))
        own = self.slack.posts_to("DU0JUN")
        self.assertEqual(len(own), 1)
        self.assertIn("기한 지남", own[0]["text"])
        self.assertIn(cards.TASK_DUE, action_ids(own[0]["blocks"]))
        self.assertEqual(self.slack.posts_to("DU0SEO"), [])
        self.assertEqual(self.scheduler(hour=16).remind_overdue(), [])          # same day, also after a restart
        self.assertEqual(self.scheduler(day=9, hour=7).remind_overdue(), [])    # night: waits for 08:00
        self.assertEqual(self.scheduler(day=8, hour=22).remind_overdue(), [])
        self.assertEqual(self.scheduler(day=9, hour=8).remind_overdue(),       # the next day, again once
                         ["overdue:TASK-0001:2026-12-09", "overdue:TASK-0002:2026-12-09",
                          "overdue:TASK-0005:2026-12-09"])                        # due yesterday: now late too
        self.assertEqual(len(self.slack.named("chat_postMessage")), 5)


class DiscordFollowupTests(DiscordBase):
    root_factory = staticmethod(fakes.real_repo)

    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "tasks", dict(TASK), BODY)
        self.assertEqual(self.actions.send_card("TASK-0001"), "sent")
        self.channel, self.msg = self.state.card("TASK-0001")

    def text(self):
        return self.store.path_of("TASK-0001").read_text(encoding="utf-8")

    def validate_all(self):
        proc = self.store.run_script("validate.py", "records")
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def requester_card(self):
        """The late-task card in the requester's DM: (channel, message)."""
        self.messenger.send_dm(D_MINJI, requester_card(self.doc("TASK-0001"), BODY, "overdue", TODAY))
        sent = self.client.posts_to(fd.dm_of(D_MINJI))[-1]
        return fd.dm_of(D_MINJI), str(sent.id)

    def test_buttons_refuse_the_wrong_person(self):
        before = self.text()
        click = self.interact(fd.FakeInteraction("aljal:task_postpone:TASK-0001", D_MINJI, self.channel, self.msg))
        self.assertEqual(click.calls[0][0], "defer")
        self.assertIn("@seoyeon만", click.named("followup")[0]["content"])
        form = self.interact(fd.FakeInteraction("aljal:task_handoff:TASK-0001", D_JUN, self.channel, self.msg))
        self.assertEqual(form.named("send_modal"), [])                      # no form for someone else
        self.assertIn("@seoyeon만", form.named("send_message")[0]["content"])
        ch, m = self.requester_card()
        ext = self.interact(fd.FakeInteraction("aljal:task_extend:TASK-0001", D_SEO, ch, m))
        self.assertEqual(ext.named("followup")[0]["content"], "이 버튼은 @minji만 누를 수 있어요 (요청한 사람).")
        ask = self.interact(fd.FakeInteraction("aljal-ask:task_drop:TASK-0001", D_SEO, ch, m))
        self.assertEqual(ask.named("send_message"), [])                     # no question: it has the title
        self.assertIn("@minji만", ask.named("followup")[0]["content"])
        self.assertEqual(self.text(), before)

    def test_due_form_round_trip(self):
        opened = self.interact(fd.FakeInteraction("aljal:task_due:TASK-0001", D_SEO, self.channel, self.msg))
        modal = opened.named("send_modal")[0]["modal"]
        self.assertEqual(modal.custom_id, f"aljal-form:task_due_date:TASK-0001:{self.channel}:{self.msg}")
        forged = self.interact(fd.modal_submit(modal.custom_id, D_MINJI, self.channel, "모레", self.msg))
        self.assertEqual(forged.named("send_message")[0]["content"], "@seoyeon만 바꿀 수 있어요.")
        past = self.interact(fd.modal_submit(modal.custom_id, D_SEO, self.channel, "2026-12-01", self.msg))
        self.assertIn("지난 날짜", past.named("send_message")[0]["content"])
        done = self.interact(fd.modal_submit(modal.custom_id, D_SEO, self.channel, "모레", self.msg))
        self.assertEqual(done.calls[0][0], "defer")
        d = self.doc("TASK-0001")
        self.assertEqual((d["due"], d["due_text"]), ("2026-12-10", "모레"))
        edit = self.client.edits[-1]
        self.assertEqual(str(edit.id), self.msg)
        self.assertTrue(edit.embed.footer.startswith("기한 변경, 모레 — 기한 2026-12-10"), edit.embed.footer)
        self.assertIn("2026-12-11 → 2026-12-10", self.client.posts_to(fd.dm_of(D_MINJI))[-1].content)
        self.validate_all()

    def test_handoff_then_reassign_back(self):
        opened = self.interact(fd.FakeInteraction("aljal:task_handoff:TASK-0001", D_SEO, self.channel, self.msg))
        cid = opened.named("send_modal")[0]["modal"].custom_id
        self.interact(fd.modal_submit(cid, D_SEO, self.channel, "jun", self.msg))
        self.assertEqual((self.doc("TASK-0001")["owner"], self.doc("TASK-0001")["status"]), ("@jun", "proposed"))
        self.assertEqual(self.client.posts_to(fd.dm_of(D_JUN))[-1].view.children[0].custom_id,
                         "aljal:task_accept:TASK-0001")
        ch, m = self.requester_card()
        asked = self.interact(fd.FakeInteraction("aljal:task_reassign:TASK-0001", D_MINJI, ch, m))
        cid = asked.named("send_modal")[0]["modal"].custom_id
        self.assertTrue(cid.startswith("aljal-form:task_reassign_to:TASK-0001:"))
        forged = self.interact(fd.modal_submit(cid, D_JUN, ch, "@jun", m))
        self.assertEqual(forged.named("send_message")[0]["content"], "@minji만 바꿀 수 있어요.")
        self.interact(fd.modal_submit(cid, D_MINJI, ch, "서연", m))
        d = self.doc("TASK-0001")
        self.assertEqual((d["owner"], d["status"], d["reviewed_by"]), ("@seoyeon", "proposed", "@minji"))
        self.assertIn("- 2026-12-08 14:30 @seoyeon: 담당 @seoyeon → @jun (넘기기)\n"
                      "- 2026-12-08 14:30 @minji: 담당 @jun → @seoyeon (담당 변경)", self.text())
        self.validate_all()

    def test_requester_extends_and_cancels_with_the_ephemeral_confirm(self):
        ch, m = self.requester_card()
        ext = self.interact(fd.FakeInteraction("aljal:task_extend:TASK-0001", D_MINJI, ch, m))
        self.assertEqual(ext.calls[0][0], "defer")
        self.assertEqual(self.doc("TASK-0001")["due"], "2026-12-14")
        ch, m = self.requester_card()
        ask = self.interact(fd.FakeInteraction("aljal-ask:task_drop:TASK-0001", D_MINJI, ch, m))
        prompt = ask.named("send_message")[0]
        self.assertTrue(prompt["ephemeral"])
        self.assertIn("이 업무를 취소할까요?", prompt["content"])
        yes_id = prompt["view"].children[0].custom_id
        self.assertEqual(yes_id, f"aljal-yes:task_drop:TASK-0001:{ch}:{m}")
        self.assertEqual(self.doc("TASK-0001")["status"], "open")             # asking writes nothing
        yes = self.interact(fd.FakeInteraction(yes_id, D_MINJI, ch, 1))
        self.assertEqual(yes.named("edit_original")[0]["content"], "처리했어요.")
        d = self.doc("TASK-0001")
        self.assertEqual((d["status"], d["reviewed_by"]), ("dropped", "@minji"))
        closed = {str(e.id): e for e in self.client.edits}
        self.assertTrue(closed[m].embed.footer.startswith("취소함"))
        self.assertIsNone(closed[m].view)
        self.assertTrue(closed[self.msg].embed.footer.startswith("취소됨 — @minji"))
        self.assertIn("취소했어요", self.client.posts_to(fd.dm_of(D_SEO))[-1].content)
        self.validate_all()

    def test_overdue_reminder_reaches_the_requester_by_discord_id(self):
        self.store.update("TASK-0001", {"due": "2026-12-05"})
        sched = Scheduler(self.store, self.people, self.messenger, self.state, self.config,
                          clock=fakes.fixed_clock(hour=9))
        self.assertEqual(sched.remind_overdue(), ["overdue:TASK-0001:2026-12-08"])
        card = self.client.posts_to(fd.dm_of(D_MINJI))[-1]
        self.assertEqual([fakes.unstamped(c.custom_id) for c in card.view.children],
                         ["aljal:task_extend:TASK-0001", "aljal:task_reassign:TASK-0001",
                          "aljal-ask:task_drop:TASK-0001"])


if __name__ == "__main__":
    unittest.main()
