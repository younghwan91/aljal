"""Someone who left (상태 `퇴사 YYYY-MM-DD` in INV-PEOPLE) with their chat ids still in the register: named where they
wrote or owned something, a stranger everywhere else (bot/people.py)."""
import datetime as dt
import re
import unittest
from types import SimpleNamespace
from unittest import mock

from bot import approvals, cards, thread_tasks
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext, Toolbox
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.messenger import Said
from bot.people import People
from bot.person_settings import SettingsDB
from bot.routines import Schedule
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes
from bot.tests.fakes import D_MINJI
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, TASK, press
from bot.tests.test_main import FakeAgent
from bot.tests.test_team_mode import TeamBase

MINJI, JUN, SEO, STRANGER = "U0MINJI", "U0JUN", "U0SEO", "U0STRANGER"
TODAY = dt.date(2026, 12, 8)
LEFT = "퇴사 2026-12-07"
FIRST = "\n> 1차 승인: @minji (2026-12-07 10:00)\n"


class PeopleTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo(with_git=False)
        self.people = People(self.root, today=lambda: TODAY)

    def may_use(self) -> set:
        """What each door says about @jun."""
        p = self.people
        return {p.by_user(JUN) is not None, p.is_person(JUN, "@jun"), p.user_for("@jun") is not None,
                p.address(p.by_handle("@jun")) is not None, p.home(p.by_handle("@jun")) is not None}

    def test_who_may_use_the_bot_by_status(self):
        for status, may in (("재직", True), ("", True), ("휴직", True), ("입사 예정", True), ("퇴사", False),
                            ("퇴사 2026-12-07", False), ("퇴사 2026-12-08", True), ("퇴사 2026-12-31", True),
                            ("퇴사 2026-02-31", False)):
            with self.subTest(status=status):
                fakes.set_status(self.root, "@jun", status)
                self.assertEqual(self.may_use(), {may})
                self.assertEqual(self.people.handle_for(JUN), "@jun")       # who it is stays readable
                self.assertEqual(self.people.by_handle("@jun").name, "박준")

    def test_a_person_who_came_back_on_a_new_row(self):
        path = self.root / "records/inventory/INV-PEOPLE.md"
        text = path.read_text(encoding="utf-8")
        row = next(x for x in text.split("\n") if x.startswith("| @jun |"))
        path.write_text(text.replace(row, f"{row.replace('재직', LEFT)}\n{row}"), encoding="utf-8")
        self.assertEqual(self.may_use(), {True})

    def test_a_leaver_is_still_named_in_a_thread(self):
        fakes.set_status(self.root, "@jun", LEFT)
        said = [Said(id="1", user=JUN, text=f"<@{JUN}> 견적서는 제가 보낼게요", time=None)]
        self.assertIn("@jun: @jun 견적서는", thread_tasks.transcript(said, self.people, dt.timezone.utc))


class LeaverBase(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root, today=lambda: TODAY)
        self.slack = fakes.FakeSlack()
        self.config = lambda: load_app_config(self.root)
        self.messenger = SlackMessenger(self.slack, "UBOT")
        self.state = State(self.root / ".aljal/state.db")
        self.clock = fakes.fixed_clock()
        self.actions = Actions(self.store, self.people, self.messenger, self.state, self.config, clock=self.clock)
        self.actions.background = lambda job: job()
        questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, self.config, questions)
        self.sec = Secretary(Settings("x", "y", self.root, proactive_channels=frozenset({"C9"})), self.store,
                             self.people, self.messenger, self.agent, self.actions, questions, self.config)
        self.n = 0

    def say(self, text, user=JUN, channel="C1"):
        self.n += 1
        dm = channel.startswith("D")
        e = {"type": "message" if dm or channel == "C9" else "app_mention", "channel": channel, "user": user,
             "text": text if dm or channel == "C9" else f"<@UBOT> {text}", "ts": f"1796605{self.n:03d}.000100"}
        if dm:
            e["channel_type"] = "im"
        return self.sec.on_message(self.messenger.incoming(e))


class AskingTests(LeaverBase):
    def test_a_leaver_gets_the_notice_a_stranger_gets_in_a_channel(self):
        fakes.set_status(self.root, "@jun", LEFT)
        for text in ("지난달 회의비 얼마 썼어?", "내 할 일", "반복 목록", "기억 목록", "놓친 거",
                     f"<@{SEO}> 견적서 금요일까지", f"<@{STRANGER}> 견적서 금요일까지"):
            with self.subTest(text=text):
                self.say(text)
                left = self.slack.posts_to("C1")[-1]["text"]
                self.say(text, STRANGER)
                unknown = self.slack.posts_to("C1")[-1]["text"]
                self.assertEqual(left.replace(JUN, "X"), unknown.replace(STRANGER, "X"))
                self.assertIn("아직 몰라요", left)
                for word in ("퇴사", "INV-PEOPLE", "scripts/", "`"):
                    self.assertNotIn(word, left)
        self.assertEqual(self.agent.runs, [])
        self.assertEqual({p["channel"] for p in self.slack.named("chat_postMessage")}, {"C1"})   # and no DM

    def test_in_a_dm_a_stranger_reads_how_to_register_and_a_leaver_does_not(self):
        fakes.set_status(self.root, "@jun", LEFT)
        self.say("안녕", STRANGER, "D9")
        self.assertIn(f"`records/inventory/INV-PEOPLE.md`의 `Slack ID` 칸에 `{STRANGER}`",
                      self.slack.posts_to("D9")[-1]["text"])
        self.say("안녕", JUN, "D1")
        text = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("아직 몰라요", text)
        self.assertNotIn("INV-PEOPLE", text)
        self.assertNotIn("퇴사", text)

    def test_the_last_working_day_still_works(self):
        fakes.set_status(self.root, "@jun", "퇴사 2026-12-08")
        self.assertEqual(self.say("지난달 회의비 얼마 썼어?"), "ask")
        self.assertEqual(len(self.agent.runs), 1)

    def test_the_home_tab_of_a_leaver_shows_no_work(self):
        fakes.set_status(self.root, "@jun", LEFT)
        self.assertEqual(self.sec.mywork.home_opened(JUN), "unknown")

    def test_a_leavers_message_is_not_offered_and_nobody_unregistered_presses_an_offer(self):
        self.say(f"<@{JUN}> 견적서 금요일까지 보내 주세요", MINJI, "C9")
        fakes.set_status(self.root, "@jun", LEFT)
        for button in (cards.PROACTIVE_TASK, cards.PROACTIVE_IGNORE):
            self.assertEqual(self.actions.on_click(press(button, "1", JUN, channel="C9")), "denied")
        self.assertEqual(self.agent.runs, [])
        shown = len(self.slack.posts_to("C9"))
        self.say(f"<@{SEO}> 견적서 금요일까지 보내 주세요", JUN, "C9")
        self.assertEqual(len(self.slack.posts_to("C9")), shown)

    def test_offers_of_a_run_that_ends_after_the_person_left_are_not_sent(self):
        ctx = SimpleNamespace(requester="@jun", requester_user=JUN, created=[], updated=[], handed={}, settings=[],
                              open_items={"MTG-1": [{}]}, notes=["노트"], drafts=[])
        fakes.set_status(self.root, "@jun", LEFT)
        with mock.patch.object(self.actions.triage, "offer") as offer, \
                mock.patch("bot.main.team_notes.offer") as note:
            self.sec.finish_cards(ctx)
        offer.assert_not_called()
        note.assert_not_called()


class OwnerChangedTests(LeaverBase):
    def test_a_task_given_to_someone_else_brings_them_its_card(self):
        fakes.write_record(self.root, "tasks", {**TASK, "owner": "@jun", "status": "proposed", "created_by": "agent"},
                           "# 견적서 보내기\n\n## 할 일\n\n견적서\n")
        self.assertEqual(self.actions.send_card("TASK-0001"), "sent")
        ctx = RunContext(flow="ask", requester="@minji", requester_user=MINJI, channel="D2", thread=None, today=TODAY)
        r = Toolbox(self.store, self.people, self.config(), ctx).update_record(
            {"id": "TASK-0001", "fields": {"owner": "@seoyeon"}})
        self.assertNotIn("is_error", r)
        self.assertEqual(self.sec._send_cards(ctx), [])
        self.assertEqual(len([p for p in self.slack.posts_to("DU0SEO") if p.get("blocks")]), 1)
        (old,) = self.slack.named("chat_update")
        self.assertEqual((old["channel"], [b for b in old["blocks"] if b["type"] == "actions"]), ("DU0JUN", []))
        self.assertIn("담당이 @seoyeon", str(old["blocks"]))


class PressingTests(LeaverBase):
    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "approvals", {**APPROVAL, "approver": "@jun"}, APPROVAL_BODY)
        fakes.write_record(self.root, "tasks", {**TASK, "owner": "@jun", "due": "2026-12-08", "status": "open"},
                           "# 견적서 보내기\n\n## 할 일\n\n견적서\n")

    def test_buttons_of_a_leaver(self):
        self.assertIsNotNone(self.actions.confirm_for(cards.APPROVAL_APPROVE, "APR-0001", JUN))
        fakes.set_status(self.root, "@jun", LEFT)
        self.assertIsNone(self.actions.confirm_for(cards.APPROVAL_APPROVE, "APR-0001", JUN))
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", JUN)), "denied")
        self.assertEqual(self.actions.on_click(press(cards.TASK_DONE, "TASK-0001", JUN)), "denied")
        self.assertEqual(self.store.read("APR-0001")[0]["status"], "requested")
        self.assertEqual(self.store.read("TASK-0001")[0]["status"], "open")

    def test_the_card_a_leaver_has_is_not_updated(self):
        self.assertEqual(self.actions.send_card("TASK-0001"), "sent")
        self.assertEqual(self.actions.send_card("TASK-0001"), "updated")
        fakes.set_status(self.root, "@jun", LEFT)
        edits = len(self.slack.named("chat_update"))
        self.assertEqual(self.actions.send_card("TASK-0001"), "no_id:@jun")
        self.assertEqual(len(self.slack.named("chat_update")), edits)

    def test_what_waits_on_a_leaver_is_noted_and_reaches_nobody(self):
        fakes.set_status(self.root, "@jun", LEFT)
        self.assertEqual(self.actions.send_card("APR-0001"), "no_id:@jun")
        self.assertEqual(self.actions.send_card("TASK-0001"), "no_id:@jun")
        self.assertFalse(self.actions.notify("@jun", "x"))
        routines = self.actions.routines
        rid = routines.propose("@jun", "", Schedule("daily", 0, "10:00"), "x")
        routines.activate(rid, self.clock() - dt.timedelta(days=1))
        sched = Scheduler(self.store, self.people, self.messenger, self.state, self.config, clock=self.clock)
        sched.background = lambda job: job()
        sched.run_routine = self.sec.run_routine
        self.assertEqual((sched.remind_due(), sched.remind_approvals(), sched.run_routines()), ([], [], []))
        sched.morning_brief()
        self.sec.run_routine(routines.get(rid))
        self.assertEqual(self.agent.runs, [])
        self.assertEqual(self.slack.posts_to(JUN) + self.slack.posts_to(f"D{JUN}"), [])


class ApproverLeftTests(LeaverBase):
    """A requested approval whose approver left: the requester hears once, and asking again reaches who approves now."""

    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "approvals", {**APPROVAL, "approver": "@jun"}, APPROVAL_BODY)
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        fakes.set_status(self.root, "@jun", LEFT)

    def remind(self, day=10, hour=10):
        clock = fakes.fixed_clock(day=day, hour=hour)
        self.state.set_card("APR-0001", *self.state.card("APR-0001"), at=clock() - dt.timedelta(days=2))
        return Scheduler(self.store, self.people, self.messenger, self.state, self.config, clock=clock).remind_approvals()

    def told(self):
        return [p["text"] for p in self.slack.posts_to(f"D{SEO}")]

    def raise_again(self, **fields):
        ctx = RunContext(flow="approval", requester="@seoyeon", requester_user=SEO, channel="D1", thread=None,
                         today=TODAY, private=True)
        box = Toolbox(self.store, self.people, self.config(), ctx, PendingQuestions(), ask_timeout=1)
        r = box.update_record({"id": "APR-0001", "fields": {"status": "requested", **fields}})
        return r, self.sec._send_cards(ctx)

    def test_the_requester_is_told_once_how_to_ask_again(self):
        self.assertEqual(self.remind(), ["approval-left:APR-0001:@jun"])
        (text,) = self.told()
        for word in ("APR-0001", "@jun", "`APR-0001 품의 다시 올려줘`"):
            self.assertIn(word, text)
        self.assertNotIn("aljal.toml", text)
        self.assertEqual((self.remind(), self.remind(day=11)), ([], []))
        self.assertEqual(len(self.told()), 1)
        self.assertEqual(self.slack.posts_to("DU0MINJI"), [])

    def test_settings_that_still_name_the_leaver_come_first(self):
        path = self.root / "aljal.toml"
        path.write_text(path.read_text(encoding="utf-8").replace('approver = "@minji"', 'approver = "@jun"', 1), encoding="utf-8")
        self.remind()
        self.assertIn("aljal.toml", self.told()[0])

    def second_left(self, second="@jun"):
        """5,000,000 won, approved by @minji, waits for the second approver @jun, who left."""
        path = self.root / "aljal.toml"
        path.write_text(re.sub('second_approver = ".*"', f'second_approver = "{second}"', path.read_text(encoding="utf-8")),
                        encoding="utf-8")
        self.store.update("APR-0001", {"approver": "@jun", "amount": 5000000}, body=APPROVAL_BODY + FIRST)

    def test_a_second_approver_who_left_and_is_still_in_the_settings_comes_first(self):
        self.second_left()
        self.remind()
        (text,) = self.told()
        self.assertIn("aljal.toml", text)
        r, notes = self.raise_again()
        self.assertTrue(r.get("is_error"))
        why = approvals.settings_first(self.people, self.config().approval, 5000000)
        self.assertIn("@jun", why)
        self.assertIn(why, text)
        self.assertIn(why, r["content"][0]["text"])
        doc, body = self.store.read("APR-0001")
        self.assertEqual((doc["approver"], body.count("1차 승인"), self.slack.posts_to("DU0MINJI")), ("@jun", 1, []))

    def test_a_new_round_has_its_own_first_approval_and_its_own_notice(self):
        self.second_left()
        self.remind()
        self.second_left("@seoyeon")
        self.assertNotIn("is_error", self.raise_again()[0])
        doc, body = self.store.read("APR-0001")
        self.assertEqual((doc["approver"], body.count("1차 승인")), ("@minji", 0))   # starts over
        self.assertIn("개발용 노트북", body)
        path = self.root / "aljal.toml"   # @jun is named again before the first approver presses
        path.write_text(path.read_text(encoding="utf-8").replace('"@seoyeon"', '"@jun"'), encoding="utf-8")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "ok")
        self.assertEqual(self.store.read("APR-0001")[1].count("1차 승인"), 1)
        self.state.set_card("APR-0001", "D", "1")
        self.assertEqual(self.remind(day=11), ["approval-left:APR-0001:@jun"])

    def test_quiet_hours_of_the_requester_hold_it(self):
        SettingsDB(self.state.path).set("@seoyeon", "quiet_hours", "09:00-11:00")
        self.assertEqual(self.remind(), [])
        self.assertEqual(self.remind(hour=12), ["approval-left:APR-0001:@jun"])

    def test_an_approver_who_only_has_no_chat_id_did_not_leave(self):
        self.store.update("APR-0001", {"approver": "@hana"})
        self.assertEqual((self.remind(), self.told()), ([], []))

    def test_the_words_of_the_notice_are_an_approval_request(self):
        self.say("APR-0001 품의 다시 올려줘", SEO, "D1")
        self.assertEqual(self.agent.runs[-1][0], "approval")

    def test_asking_again_sends_a_card_to_who_approves_now(self):
        r, notes = self.raise_again()
        self.assertNotIn("is_error", r)
        self.assertEqual(notes, [])
        self.assertEqual(self.store.read("APR-0001")[0]["approver"], "@minji")
        self.assertEqual(len(self.slack.posts_to("DU0MINJI")), 1)
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", MINJI)), "ok")

    def test_a_request_changed_as_a_draft_first_still_reaches_who_approves_now(self):
        self.assertNotIn("is_error", self.raise_again(status="draft", amount=1600000)[0])
        self.assertEqual(self.slack.posts_to("DU0MINJI"), [])
        self.assertNotIn("is_error", self.raise_again()[0])
        self.assertEqual(len(self.slack.posts_to("DU0MINJI")), 1)

    def test_asking_again_works_for_one_the_agent_may_not_change(self):
        """[사후 품의 올리기] made it (created_by human), or its first approver has approved it."""
        for name, fields, body in (("late", {"created_by": "human"}, APPROVAL_BODY),
                                   ("second", {}, APPROVAL_BODY + FIRST)):
            with self.subTest(name):
                self.store.update("APR-0001", {"approver": "@jun", "created_by": "agent", **fields}, body=body)
                r, _ = self.raise_again(vendor="다른 곳")
                self.assertTrue(r.get("is_error"))   # nothing else about it changes
                r, notes = self.raise_again()
                self.assertNotIn("is_error", r, r)
                doc = self.store.read("APR-0001")[0]
                self.assertEqual((doc["approver"], doc["vendor"], doc["status"], notes), ("@minji", "애플", "requested", []))
                before, cards_sent = self.store.read("APR-0001"), len(self.slack.posts_to("DU0MINJI"))
                self.raise_again()   # who it waits for now is here: nothing changes
                self.assertEqual((self.store.read("APR-0001"), len(self.slack.posts_to("DU0MINJI"))), (before, cards_sent))


class TeamTests(TeamBase):
    def test_an_owner_who_left_gives_no_work(self):
        self.build()
        fakes.set_status(self.root, "@minji", "퇴사 2020-01-01")
        self.send(self.leads("@aljal 노트북 두 대 품의 올려줘"))
        self.settle()
        self.assertEqual(self.turns(), [])
        denied = []
        with mock.patch.object(self.bot.actions, "_deny", lambda *a: denied.append(a)):
            self.assertEqual(self.bot.actions.reports._owner(SimpleNamespace(user=D_MINJI)), "")
        self.assertEqual(len(denied), 1)

    def test_the_company_calendar_day_counts(self):
        bot = self.build()
        cfg = self.bot.scheduler.config()
        fakes.set_status(self.root, "@minji", f"퇴사 {cfg.today()}")
        self.assertIsNotNone(bot.people.by_user(D_MINJI))
        fakes.set_status(self.root, "@minji", f"퇴사 {cfg.today() - dt.timedelta(days=1)}")
        self.assertIsNone(bot.people.by_user(D_MINJI))


if __name__ == "__main__":
    unittest.main()
