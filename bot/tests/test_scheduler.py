import unittest
from unittest import mock

from bot.config import load_app_config
from bot.people import People
from bot.scheduler import Scheduler, has_items
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes


def task(i, owner, due, status="open"):
    return {"type": "task", "id": f"TASK-{i:04d}", "title": f"일 {i}", "date": "2026-12-01", "owner": owner,
            "status": status, "created_by": "human", "reviewed_by": "", "requested_by": "@minji", "due": due,
            "source": "slack"}


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        fakes.write_record(self.root, "tasks", task(1, "@jun", "2026-12-08"))               # today
        fakes.write_record(self.root, "tasks", task(2, "@seoyeon", "2026-12-09"))           # tomorrow
        fakes.write_record(self.root, "tasks", task(3, "@jun", "2026-12-08", "done"))       # finished
        fakes.write_record(self.root, "tasks", task(4, "@jun", "2026-12-12"))               # later
        fakes.write_record(self.root, "tasks", task(5, "@hana", "2026-12-08"))              # no Slack ID
        self.slack = fakes.FakeSlack()
        self.state = State(self.root / ".aljal/state.db")

    def scheduler(self, **clock):
        return Scheduler(RecordStore(self.root), People(self.root), SlackMessenger(self.slack), self.state,
                         lambda: load_app_config(self.root), clock=fakes.fixed_clock(**clock))

    def test_due_reminders_are_sent_once(self):
        s = self.scheduler(hour=10)
        sent = s.remind_due()
        self.assertEqual(sorted(sent), ["due:TASK-0001:2026-12-08:today", "due:TASK-0002:2026-12-09:tomorrow"])
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), 1)
        self.assertIn("오늘 마감", self.slack.posts_to("DU0JUN")[0]["text"])
        self.assertIn("내일 마감", self.slack.posts_to("DU0SEO")[0]["text"])
        self.assertEqual(s.remind_due(), [])
        self.assertEqual(self.scheduler(hour=10, minute=30).remind_due(), [])   # a restart remembers too
        self.assertEqual(len(self.slack.named("chat_postMessage")), 2)
        # the next day the tomorrow-task is due today: one more reminder, once
        self.assertEqual(self.scheduler(day=9, hour=9).remind_due(), ["due:TASK-0002:2026-12-09:today"])

    def test_no_reminders_at_night(self):
        self.assertEqual(self.scheduler(hour=23).remind_due(), [])
        self.assertEqual(self.scheduler(hour=6).remind_due(), [])
        self.assertEqual(self.slack.calls, [])

    def test_brief_goes_to_channel_and_only_people_with_items(self):
        s = self.scheduler(hour=8, minute=30)                       # Tuesday
        self.assertEqual(s.morning_brief(), 2)
        self.assertEqual(len(self.slack.posts_to("#ops")), 1)
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), 1)   # the stand-in report has items for @jun only
        self.assertEqual(self.slack.posts_to("DU0SEO"), [])
        self.assertEqual(s.morning_brief(), 0)                      # once a day

    def test_a_brief_due_while_aljal_toml_has_a_typo_goes_out_once_it_is_fixed(self):
        good = load_app_config(self.root)
        path = self.root / "aljal.toml"
        text = path.read_text(encoding="utf-8")
        path.write_text("[approval]\napprover = @jun\n", encoding="utf-8")
        s = self.scheduler(hour=8, minute=30)
        s.config = lambda: good   # what the bot goes on with (main.build)
        with self.assertLogs("bot.scheduler", "WARNING"):
            self.assertEqual(s.morning_brief(), 0)
        path.write_text(text, encoding="utf-8")
        self.assertEqual(s.morning_brief(), 2)

    def test_without_a_channel_the_brief_goes_only_by_dm(self):
        cfg = self.root / "aljal.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace('channel = "#ops"', 'channel = ""'), encoding="utf-8")
        self.assertEqual(self.scheduler(hour=8, minute=30).morning_brief(), 1)
        self.assertEqual(self.slack.posts_to("#ops"), [])
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), 1)

    def test_without_a_channel_card_payments_nobody_explains_reach_the_approver_only(self):
        for channel, to in (("", "DU0MINJI"), ("#ops", "#ops")):
            with self.subTest(channel=channel):
                self.root, self.slack = fakes.real_repo(), fakes.FakeSlack()
                self.state = State(self.root / ".aljal/state.db")
                cfg = self.root / "aljal.toml"
                cfg.write_text(cfg.read_text(encoding="utf-8").replace('channel = "#ops"', f'channel = "{channel}"'),
                               encoding="utf-8")
                (self.root / "cards").mkdir()
                (self.root / "cards" / "a.csv").write_text("이용일자,가맹점명,이용금액\n2026-12-03,어딘가,5000\n",
                                                           encoding="utf-8")
                s = self.scheduler(hour=8, minute=30)
                self.assertEqual(s.morning_brief(), 1)   # nothing else is due for anybody
                sent = self.slack.named("chat_postMessage")
                self.assertEqual([(p["channel"], "어딘가" in p["text"]) for p in sent], [(to, True)])
                self.assertEqual(s.morning_brief(), 0)

    def test_no_brief_on_weekends(self):
        self.assertEqual(self.scheduler(day=12, hour=8, minute=30).morning_brief(), 0)
        self.assertEqual(self.slack.calls, [])

    def test_sync_failure_is_one_line_of_the_brief(self):
        s = self.scheduler(hour=8, minute=30)
        problem = "원격 동기화 실패: 원격 저장소에 기록을 올리지 못했어요."
        s.store.sync_problem = lambda: problem
        self.assertEqual(s.morning_brief(), 3)                       # the admin hears it even with nothing due
        self.assertTrue(self.slack.posts_to("#ops")[0]["text"].endswith(problem))
        self.assertIn(problem, self.slack.posts_to("DU0MINJI")[0]["text"])   # aljal.toml's approver
        self.assertNotIn(problem, self.slack.posts_to("DU0JUN")[0]["text"])

    def test_git_admin_gets_the_sync_line(self):
        s = self.scheduler(hour=8, minute=30)
        s.git_admin = "@jun"
        s.store.sync_problem = lambda: "원격 동기화 실패: x"
        s.morning_brief()
        self.assertEqual(self.slack.posts_to("DU0MINJI"), [])
        self.assertIn("원격 동기화 실패: x", self.slack.posts_to("DU0JUN")[0]["text"])

    def test_start_starts_the_git_sync(self):
        s = self.scheduler(hour=8, minute=30)
        with mock.patch.object(s.store, "start_sync") as start, \
                mock.patch("apscheduler.schedulers.background.BackgroundScheduler"):
            s.start()
        start.assert_called_once()

    def test_has_items(self):
        self.assertFalse(has_items({"today": "2026-12-08", "overdue": [], "upcoming": []}))
        self.assertTrue(has_items({"sections": {"overdue": [{"doc": "TASK-0001"}]}}))
        self.assertFalse(has_items({"counts": {"overdue": 0}}))


if __name__ == "__main__":
    unittest.main()
