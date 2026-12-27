"""The timed jobs against the clock and against each other: midnight, weekends, a suspended host, one failing send,
a record that changes while the others go out. 2026-12-08 is a Tuesday, 2026-12-11 a Friday."""
import datetime as dt
import threading
import unittest
from unittest import mock

from apscheduler.schedulers.background import BackgroundScheduler

from bot.config import load_app_config
from bot.people import People
from bot.person_settings import SettingsDB
from bot.routines import Schedule, parse
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes

KST = dt.timezone(dt.timedelta(hours=9))


def task(i, owner, due, status="open", requested_by="@minji"):
    return {"type": "task", "id": f"TASK-{i:04d}", "title": f"일 {i}", "date": "2026-12-01", "owner": owner,
            "status": status, "created_by": "human", "reviewed_by": "", "requested_by": requested_by, "due": due,
            "source": "slack"}


class Base(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.slack = fakes.FakeSlack()
        self.state = State(self.root / ".aljal/state.db")
        self.prefs = SettingsDB(self.state.path)

    def scheduler(self, **clock):
        return Scheduler(RecordStore(self.root), People(self.root), SlackMessenger(self.slack), self.state,
                         lambda: load_app_config(self.root), clock=fakes.fixed_clock(**clock))

    def fail_sends_to(self, scheduler, user):
        real = scheduler.messenger.send_dm

        def send_dm(to, content):
            if to == user:
                raise RuntimeError("cannot send messages to this user")
            return real(to, content)

        scheduler.messenger.send_dm = send_dm


class BriefAcrossMidnightTests(Base):
    def test_a_brief_quiet_hours_hold_overnight_goes_out_the_next_morning(self):
        self.prefs.set("@jun", "brief_time", "23:00")
        self.prefs.set("@jun", "quiet_hours", "22:00-07:00")
        self.scheduler(day=8, hour=23).morning_brief()
        self.assertEqual(self.slack.posts_to("DU0JUN"), [])
        self.scheduler(day=9, hour=6, minute=59).morning_brief()
        self.assertEqual(self.slack.posts_to("DU0JUN"), [])
        self.assertEqual(self.scheduler(day=9, hour=7).morning_brief(), 1)
        self.assertEqual(self.scheduler(day=9, hour=7, minute=1).morning_brief(), 0)
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), 1)

    def test_fridays_held_brief_goes_out_on_saturday_and_saturday_has_none_of_its_own(self):
        self.prefs.set("@jun", "brief_time", "23:00")
        self.prefs.set("@jun", "quiet_hours", "22:00-07:00")
        self.assertEqual(self.scheduler(day=12, hour=7).morning_brief(), 1)
        self.assertEqual(self.scheduler(day=13, hour=7).morning_brief(), 0)

    def test_a_late_evening_brief_missed_over_midnight_still_goes_out(self):
        cfg = self.root / "aljal.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace('time = "08:30"', 'time = "23:30"'), encoding="utf-8")
        self.assertEqual(self.scheduler(day=9, hour=0, minute=15).morning_brief(), 2)   # the team post and jun's
        self.assertEqual(len(self.slack.posts_to("#ops")), 1)
        self.assertEqual(self.scheduler(day=9, hour=0, minute=16).morning_brief(), 0)
        self.assertEqual(self.scheduler(day=9, hour=23, minute=30).morning_brief(), 2)   # Wednesday's own


class StartedJobsTests(Base):
    def start(self, scheduler):
        real = BackgroundScheduler.start
        with mock.patch.object(BackgroundScheduler, "start", lambda s, paused=False: real(s, paused=True)), \
                mock.patch.object(scheduler.store, "start_sync"):
            sched = scheduler.start()
        self.addCleanup(sched.shutdown, wait=False)
        return sched

    def test_the_brief_is_checked_every_day(self):
        # which day it is comes from the company clock at run time (held briefs run into Saturday; the timezone in
        # aljal.toml can change under a running bot), not from a weekday filter fixed at start
        trigger = self.start(self.scheduler()).get_job("brief").trigger
        saturday = dt.datetime(2026, 12, 12, 7, 0, tzinfo=KST)
        self.assertEqual(trigger.get_next_fire_time(None, saturday), saturday)

    def test_checks_missed_while_the_host_slept_run_on_waking(self):
        s = self.scheduler()
        ran = {}
        for job, name in (("due", "remind_due"), ("overdue", "remind_overdue"), ("approvals", "remind_approvals"),
                          ("mail_replies", "remind_mail_replies")):
            ran[job] = event = threading.Event()

            def fake(event=event):
                event.set()

            fake.__name__ = name
            setattr(s, name, fake)
        s.morning_brief, s.run_routines = (lambda: 0), (lambda: [])
        s.morning_brief.__name__, s.run_routines.__name__ = "morning_brief", "run_routines"
        sched = self.start(s)
        slept = dt.datetime.now(KST) - dt.timedelta(minutes=25)   # due 25 minutes ago, the next one in 5
        for job in ran:
            sched.modify_job(job, next_run_time=slept)
        sched.resume()
        for job, event in ran.items():
            with self.subTest(job=job):
                self.assertTrue(event.wait(5))


class OneFailedSendTests(Base):
    def test_due_reminders(self):
        fakes.write_record(self.root, "tasks", task(1, "@jun", "2026-12-08"))
        fakes.write_record(self.root, "tasks", task(2, "@seoyeon", "2026-12-08"))
        s = self.scheduler(hour=10)
        self.fail_sends_to(s, "U0JUN")
        with self.assertLogs("bot.scheduler", "ERROR"):
            self.assertEqual(s.remind_due(), ["due:TASK-0002:2026-12-08:today"])
        self.assertEqual(self.scheduler(hour=10, minute=30).remind_due(), ["due:TASK-0001:2026-12-08:today"])

    def test_overdue_reminders(self):
        fakes.write_record(self.root, "tasks", task(1, "@jun", "2026-12-04"))                            # to minji
        fakes.write_record(self.root, "tasks", task(2, "@jun", "2026-12-04", requested_by="@seoyeon"))
        s = self.scheduler(hour=10)
        self.fail_sends_to(s, "U0MINJI")
        with self.assertLogs("bot.task_followups", "ERROR"):
            self.assertEqual(s.remind_overdue(), ["overdue:TASK-0002:2026-12-08"])
        self.assertEqual(self.scheduler(hour=10, minute=30).remind_overdue(), ["overdue:TASK-0001:2026-12-08"])

    def test_mail_reply_questions(self):
        (self.root / "drafts").mkdir()
        for name, owner in (("a", "@jun"), ("b", "@seoyeon")):
            (self.root / "drafts" / f"slack-20261201-{name}-mail.md").write_text(
                f'---\nowner: "{owner}"\nstatus: sent\nsent_at: "2026-12-01 10:00"\n---\n\n본문\n', encoding="utf-8")
        s = self.scheduler(hour=10)
        self.fail_sends_to(s, "U0JUN")
        with self.assertLogs("bot.mail_followup", "ERROR"):
            self.assertEqual(s.remind_mail_replies(), ["mail_reply:slack-20261201-b-mail"])
        self.assertEqual(self.scheduler(hour=10, minute=30).remind_mail_replies(),
                         ["mail_reply:slack-20261201-a-mail"])


class ChangedWhileSendingTests(Base):
    """The list is read once; sending takes a while, and people keep working meanwhile."""

    def change_after_first_send(self, scheduler, fields):
        real = scheduler.messenger.send_dm

        def send_dm(to, content):
            scheduler.messenger.send_dm = real
            sent = real(to, content)
            fakes.write_record(self.root, "tasks", fields, commit=False)
            return sent

        scheduler.messenger.send_dm = send_dm

    def test_a_task_finished_or_moved_meanwhile_gets_no_due_reminder(self):
        for changed in (task(2, "@seoyeon", "2026-12-08", "done"), task(2, "@seoyeon", "2026-12-20")):
            with self.subTest(changed=(changed["status"], changed["due"])):
                self.setUp()
                fakes.write_record(self.root, "tasks", task(1, "@jun", "2026-12-08"))
                fakes.write_record(self.root, "tasks", task(2, "@seoyeon", "2026-12-08"))
                s = self.scheduler(hour=10)
                self.change_after_first_send(s, changed)
                self.assertEqual(s.remind_due(), ["due:TASK-0001:2026-12-08:today"])

    def test_a_task_finished_meanwhile_gets_no_overdue_reminder(self):
        fakes.write_record(self.root, "tasks", task(1, "@jun", "2026-12-04"))
        fakes.write_record(self.root, "tasks", task(2, "@seoyeon", "2026-12-04"))
        s = self.scheduler(hour=10)
        self.change_after_first_send(s, task(2, "@seoyeon", "2026-12-04", "done"))
        self.assertEqual(s.remind_overdue(), ["overdue:TASK-0001:2026-12-08"])


class NightHourTests(unittest.TestCase):
    def test_bam_before_six_is_after_midnight(self):
        for text, time in (("매일 밤 1시에 x", "01:00"), ("매일 밤 4시에 x", "04:00"), ("매일 밤 11시에 x", "23:00"),
                           ("매일 밤 12시에 x", "00:00"), ("매일 저녁 6시에 x", "18:00")):
            with self.subTest(text=text):
                self.assertEqual(parse(text), (Schedule("daily", 0, time), "x"))


if __name__ == "__main__":
    unittest.main()
