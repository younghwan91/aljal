"""Someone who left (상태 `퇴사 YYYY-MM-DD` in INV-PEOPLE) with their chat ids still in the register: named where they
wrote or owned something, a stranger everywhere else (bot/people.py)."""
import datetime as dt
import unittest
from types import SimpleNamespace
from unittest import mock

from bot import cards, thread_tasks
from bot.actions import Actions
from bot.agent import PendingQuestions
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.messenger import Said
from bot.people import People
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
        ctx = SimpleNamespace(requester="@jun", requester_user=JUN, created=[], updated=[], settings=[],
                              open_items={"MTG-1": [{}]}, notes=["노트"], drafts=[])
        fakes.set_status(self.root, "@jun", LEFT)
        with mock.patch.object(self.actions.triage, "offer") as offer, \
                mock.patch("bot.main.team_notes.offer") as note:
            self.sec.finish_cards(ctx)
        offer.assert_not_called()
        note.assert_not_called()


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
