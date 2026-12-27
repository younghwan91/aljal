"""Conversation text leaves the state dbs 30 days after it is finished (bot/retention.py)."""
import contextlib
import datetime as dt
import importlib
import pkgutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apscheduler.schedulers.background import BackgroundScheduler

import bot
from bot import retention
from bot.calendars import CalendarDB
from bot.collab import Collab
from bot.config import load_app_config
from bot.discussion import Discussions
from bot.dev_start import DevJobs
from bot.dispatcher import Said, Turn, TurnQueue
from bot.dm_context import RecentDMs
from bot.mywork import HomeMessages
from bot.naverworks_adapter import CardStore
from bot.people import People
from bot.person_settings import SettingsDB
from bot.proactive import OfferBook
from bot.projects import Projects
from bot.reports import Reports
from bot.restart import OpenWork
from bot.routines import RoutineDB, parse
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.staff_memory import StaffTurns
from bot.statedb import StateDB
from bot.store import RecordStore, State
from bot.team_memory import Entry, Proposals
from bot.team_notes import OutsideReads
from bot.teams_adapter import TeamsStore
from bot.telegram_adapter import CallbackStore
from bot.tests import fakes
from bot.thread_tasks import ThreadBook
from bot.triage import TriageBook
from scripts import team_report

SECRET = "비밀대화zzQ7"          # every text written below holds it
START = dt.datetime(2026, 10, 1, 9, 0, tzinfo=dt.timezone.utc)


def text(what: str = "") -> str:
    return f"{SECRET} {what}"


class Base(unittest.TestCase):
    """A state db written through the bot's own classes, on a clock the test moves."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / ".aljal"
        self.path = self.folder / "state-discord.db"
        self.now = START
        clock = mock.patch.object(StateDB, "_now",
                                  staticmethod(lambda: self.now.isoformat(timespec="seconds")))
        clock.start()
        self.addCleanup(clock.stop)
        self.queue = TurnQueue(self.path)
        self.memory = StaffTurns(self.path)
        self.collab = Collab(self.path, queue=self.queue, dispatcher=None, org=None, desk=None)
        self.projects: dict[str, str] = {}      # project id -> status, as the records say

    def later(self, days: float) -> None:
        self.now += dt.timedelta(days=days)

    def sweep(self) -> int:
        return retention.sweep(self.folder, self.now, lambda prj: self.projects.get(prj, ""))

    def sql(self, statement: str, *args) -> list[tuple]:
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(statement, args).fetchall()

    def insert(self, table: str, **values) -> None:
        self.sql(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                 *values.values())

    def holding(self) -> list[str]:
        """`table.column` of every value that still holds the secret."""
        found = []
        for (table,) in self.sql("SELECT name FROM sqlite_master WHERE type = 'table'"):
            columns = [r[1] for r in self.sql(f"PRAGMA table_info({table})")]
            for row in self.sql(f"SELECT * FROM {table}"):
                found += [f"{table}.{c}" for c, v in zip(columns, row) if SECRET in str(v)]
        return sorted(set(found))

    def assert_gone_from_disk(self) -> None:
        for path in self.folder.iterdir():
            self.assertNotIn(SECRET.encode(), path.read_bytes(), path.name)

    def turn(self, tid: str, job: str = "J1", conversation: str = "", *, status: str = "done", memory: str = "",
             source: str = "person", cost: float = 0.25) -> None:
        self.queue.enqueue(Turn(id=tid, staff="@lead", team="개발", conversation=conversation or job, channel="C",
                                thread=None, source=source, requester="@minji", requester_user="1",
                                inputs=[Said("@minji", "person", "사람", text(tid))], job=job, memory=memory))
        if status != "queued":
            self.sql("UPDATE turns SET status = ?, cost_usd = ?, finished_at = ? WHERE id = ?",
                     status, cost, self.queue._now(), tid)

    def said_in(self, conversation: str, staff: str = "@lead") -> None:
        self.memory.pin(staff, conversation, text("pin"))
        self.memory.append(staff, conversation, "T", [{"role": "user", "content": [{"type": "text",
                                                                                     "text": text("history")}]}])
        self.memory.set_summary(staff, conversation, 0, text("summary"))
        self.memory.said(conversation, "@minji", text("line"))
        self.memory.heard_up_to(staff, conversation, 1)

    def handoff(self, hid: int = 1, job: str = "J1", **over) -> None:
        self.insert("handoffs", **{
            "id": hid, "job": job, "kind": "assign", "from_turn": "T1", "from_staff": "@lead", "to_staff": "@dev",
            "back": job, "task": text("task"), "deliver": text("deliver"), "materials": text("materials"),
            "bounds": text("bounds"), "browse": 0, "web": 0, "state": "delivered", "outcome": "done",
            "answer": text("answer"), "reason": text("reason"), **over})

    def discussion(self, did: int = 1, job: str = "J1", state: str = "closed") -> None:
        self.insert("discussions", id=did, job=job, from_turn="", requester="@minji", requester_user="1",
                    chair="@lead", channel="L", thread=f"D{did}", back=job, back_channel="C", question=text("question"),
                    needed=text("needed"), speakers="[]", state=state, text=text("conclusion"))
        self.insert("discussion_lines", discussion=did, turn=f"D{did}-1", staff="@lead", text=text("point"), web=0,
                    ok=1)

    def report(self, job: str = "J1", **over) -> None:
        self.insert("reports", **{"job": job, "prj": "PRJ-0001", "kind": "완료",
                                  "cells": f'{{"done": "{SECRET}"}}', "state": "sent", **over})

    def finished_job(self, job: str = "J1") -> None:
        self.turn("T1", job)
        self.turn("T2", job, f"{job}-thread", memory=job, source="staff")
        self.said_in(job)
        self.said_in(f"{job}-thread", "@dev")
        self.handoff(job=job)
        self.discussion(job=job)
        self.report(job=job)
        self.collab.keep_words(job, "@dev", text("words"), speaker="@minji", message="m1")

    def settled(self, days: float = 31) -> None:
        """A sweep, `days` later another: what keeps no time of its end counts from the first."""
        self.sweep()
        self.later(days)
        self.sweep()

    def kept(self) -> bool:
        return SECRET in str(self.sql("SELECT inputs FROM turns"))


class FinishedTextTests(Base):
    def test_a_job_finished_31_days_ago_loses_its_text_and_keeps_its_numbers(self):
        self.finished_job()
        self.later(31)
        self.assertGreater(self.sweep(), 0)
        self.assertEqual(self.holding(), [])
        self.assert_gone_from_disk()
        self.assertEqual(self.sql("SELECT id, status, cost_usd, job FROM turns ORDER BY id"),
                         [("T1", "done", 0.25, "J1"), ("T2", "done", 0.25, "J1")])
        self.assertEqual(self.sql("SELECT state, outcome, to_staff FROM handoffs"), [("delivered", "done", "@dev")])
        self.assertEqual(self.queue.get("T1").inputs, [])
        self.assertEqual(self.memory.messages("@lead", "J1"), [])
        self.assertEqual(self.sweep(), 0)        # nothing is removed twice

    def test_the_names_of_opened_files_go_with_the_jobs_text(self):
        self.finished_job()
        self.turn("T9", "J2", status="queued")
        for turn in ("T1", "T9"):
            self.queue.read(turn, ["attachments/a.txt"])
        self.later(29)
        self.sweep()
        self.assertEqual(self.sql("SELECT turn FROM turn_reads ORDER BY turn"), [("T1",), ("T9",)])
        self.later(2)
        self.sweep()
        self.assertEqual(self.sql("SELECT turn FROM turn_reads"), [("T9",)])     # open work keeps its own

    def test_29_days_keeps_everything(self):
        self.finished_job()
        before = self.holding()
        self.later(29)
        self.assertEqual(self.sweep(), 0)
        self.assertEqual(self.holding(), before)

    def test_nothing_stays_readable_in_a_write_ahead_log_either(self):
        keep = sqlite3.connect(self.path)     # an open connection keeps the log file in place
        self.addCleanup(keep.close)
        keep.execute("PRAGMA journal_mode = WAL")
        keep.execute("SELECT name FROM sqlite_master").fetchall()
        self.finished_job()
        self.later(31)
        self.sweep()
        self.assertTrue((self.folder / "state-discord.db-wal").exists())
        self.assert_gone_from_disk()

    def test_text_an_earlier_delete_left_in_free_pages_goes_too(self):
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA secure_delete = OFF")
            db.execute("CREATE TABLE old (t TEXT)")
            db.executemany("INSERT INTO old VALUES (?)", [(text("x" * 500),)] * 50)
            db.execute("DROP TABLE old")
        self.assertIn(SECRET.encode(), self.path.read_bytes())
        self.sweep()
        self.assert_gone_from_disk()

    def test_every_connection_of_the_bot_overwrites_what_it_deletes(self):
        with self.memory._db() as db:
            self.assertEqual(db.execute("PRAGMA secure_delete").fetchone()[0], 1)

    def test_a_conversation_active_within_30_days_keeps_its_memory(self):
        self.finished_job()
        self.later(40)
        self.turn("T3")
        self.later(5)
        self.assertEqual(self.sweep(), 0)
        self.assertTrue(self.memory.messages("@lead", "J1"))
        self.assertTrue(self.memory.messages("@dev", "J1-thread"))
        self.assertEqual(self.memory.pinned("@lead", "J1"), text("pin"))

    def test_the_team_report_reads_the_same_numbers_afterwards(self):
        self.finished_job()
        self.insert("job_projects", job="J1", prj="PRJ-0001")
        self.projects["PRJ-0001"] = "done"
        self.collab.person_asked("J1", "report", "@minji")
        self.collab.team_asked("J1", "개발", "영업", "요청")
        before = team_report.read_state(self.root)
        self.later(31)
        self.settled()
        self.assertEqual(self.holding(), [])
        self.assertEqual(team_report.read_state(self.root), before)

    def test_dm_context_goes_after_a_day(self):
        dms = RecentDMs(self.path, lambda: self.now.timestamp())
        dms.add("@minji", "D", text("ask"), text("answer"), [])
        self.later(0.9)
        self.sweep()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM dm_exchanges"), [(1,)])
        self.later(0.2)
        self.sweep()
        self.assertEqual(self.sql("SELECT COUNT(*) FROM dm_exchanges"), [(0,)])
        self.assert_gone_from_disk()


class OpenWorkTests(Base):
    """Nothing of open work goes, however old."""

    def assert_kept(self) -> None:
        before = self.holding()
        self.later(100)
        self.sweep()
        self.later(1)
        self.sweep()
        self.assertEqual(self.holding(), before)

    def test_a_queued_turn(self):
        self.finished_job()
        self.turn("T3", status="queued")
        self.assert_kept()

    def test_a_running_turn(self):
        self.finished_job()
        self.turn("T3", status="running")
        self.assert_kept()

    def test_an_open_hand_off_or_request(self):
        for state in ("new", "running", "done"):
            with self.subTest(state=state):
                self.sql("DELETE FROM handoffs")
                self.sql("DELETE FROM turns")
                self.turn("T1")
                self.handoff(state=state)
                self.assert_kept()

    def test_a_result_the_lead_has_not_read(self):
        self.turn("T1")
        self.turn("X1", status="refused_budget", source="staff")
        self.handoff(result="X1")
        self.assert_kept()

    def test_an_open_discussion(self):
        self.turn("T1")
        self.discussion(state="open")
        self.assert_kept()

    def test_a_paused_job(self):
        self.finished_job()
        self.queue.pause("J1", "turn_cap")
        self.assert_kept()

    def test_a_cap_card_a_person_can_still_press(self):
        self.finished_job()
        self.report(kind="cap", cells="{}")
        self.assert_kept()

    def test_a_report_card_a_person_can_still_press(self):
        self.finished_job()
        self.insert("job_projects", job="J1", prj="PRJ-0001")
        self.projects["PRJ-0001"] = "review"
        self.assert_kept()

    def test_a_report_not_posted_yet(self):
        self.finished_job()
        self.report(state="new")
        self.assert_kept()

    def test_work_its_project_record_still_has_to_get(self):
        self.finished_job()
        self.insert("project_work", key="H1", job="J1")
        self.assert_kept()

    def test_a_project_that_cannot_be_read_counts_as_open(self):
        self.finished_job()
        self.insert("job_projects", job="J1", prj="PRJ-0001")
        self.later(31)
        with self.assertLogs("bot.retention", "ERROR"):
            retention.sweep(self.folder, self.now, mock.Mock(side_effect=ValueError("broken record")))
        self.assertTrue(self.kept())


class UnansweredQuestionTests(Base):
    """A 결정 필요 nobody has answered is open; once a person writes in the job, the 30 days apply."""

    def report_asked(self) -> None:
        self.turn("T1")
        self.said_in("J1")
        self.insert("job_projects", job="J1", prj="PRJ-0001")
        self.projects["PRJ-0001"] = "active"
        self.report(kind="결정 필요", turn="T1", id=7)

    def decision_asked(self) -> None:
        self.turn("T1")
        self.said_in("J1")
        self.handoff(kind="decision", from_turn="T1", state="delivered", outcome="", answer="")

    def assert_open_then_finished_after(self, answer) -> None:
        self.later(100)
        self.sweep()
        self.later(31)
        self.sweep()
        self.assertTrue(self.kept())
        self.assertTrue(self.memory.messages("@lead", "J1"))
        answer()
        self.later(29)
        self.sweep()
        self.assertTrue(self.kept())
        self.later(3)
        self.sweep()
        self.assertEqual(self.holding(), [])

    def test_a_report_that_asks_the_person(self):
        self.report_asked()
        self.assert_open_then_finished_after(lambda: self.turn("T9"))

    def test_a_decision_asked_of_the_sponsor(self):
        self.decision_asked()
        self.assert_open_then_finished_after(lambda: self.turn("T9"))

    def test_a_discussion_that_left_the_decision_to_a_person(self):
        for outcome in ("사람 결정 필요", "합의 못 함"):
            with self.subTest(outcome):
                for table in ("turns", "discussions", "discussion_lines", "retention_marks"):
                    if self.sql("SELECT 1 FROM sqlite_master WHERE name = ?", table):
                        self.sql(f"DELETE FROM {table}")
                self.turn("D1-1", source="staff")
                self.said_in("J1")
                self.discussion()
                self.sql("UPDATE discussions SET outcome = ?", outcome)
                self.assert_open_then_finished_after(lambda: self.turn("T9"))

    def test_an_answer_that_made_no_turn_counts(self):
        """A message that opens a discussion queues no turn: the ask it answers says so."""
        for name, asked, ref, kind in (("report", self.report_asked, "R7:text", "report"),
                                       ("decision", self.decision_asked, "", "sponsor")):
            with self.subTest(name):
                for table in ("turns", "reports", "handoffs", "person_asks", "job_projects", "retention_marks"):
                    if self.sql("SELECT 1 FROM sqlite_master WHERE name = ?", table):
                        self.sql(f"DELETE FROM {table}")
                asked()
                self.collab.person_asked("J1", kind, "@minji", ref=ref)
                self.assert_open_then_finished_after(lambda: self.collab.person_answered("J1", "@minji"))

    def test_what_a_person_wrote_before_the_question_does_not_answer_it(self):
        self.turn("T0")
        self.later(1)
        self.turn("T1", source="staff")
        self.handoff(kind="decision", from_turn="T1", state="delivered", outcome="", answer="")
        self.later(100)
        self.settled()
        self.assertTrue(self.kept())

    def test_a_replaced_report_asks_nothing(self):
        self.report_asked()
        self.sql("UPDATE reports SET answer = 'superseded'")
        self.settled()
        self.later(31)
        self.sweep()
        self.assertEqual(self.holding(), [])

    def test_a_project_a_person_closed_ends_the_question(self):
        self.report_asked()
        self.handoff(kind="decision", from_turn="T1", state="delivered", outcome="", answer="")
        self.projects["PRJ-0001"] = "dropped"
        self.settled()
        self.assertEqual(self.holding(), [])


class EndedWorkTests(Base):
    def test_a_job_a_person_stopped_is_finished(self):
        self.finished_job()
        self.queue.stop_job("J1")
        self.settled()
        self.assertEqual(self.holding(), [])

    def test_a_pause_or_a_card_of_a_closed_project_holds_nothing(self):
        for status in ("done", "dropped"):
            with self.subTest(status=status):
                self.sql("DELETE FROM turns")
                self.turn("T1")
                self.queue.pause("J1", "turn_cap")
                self.report(kind="cap", cells="{}")
                self.sql("INSERT OR REPLACE INTO job_projects (job, prj) VALUES ('J1', 'PRJ-0001')")
                self.projects["PRJ-0001"] = status
                self.settled()
                self.assertFalse(self.kept())

    def test_a_cap_card_of_an_earlier_closed_project_holds_nothing(self):
        self.finished_job()
        self.report(kind="cap", cells="{}", prj="PRJ-0001")
        self.insert("job_projects", job="J1", prj="PRJ-0002")
        self.projects.update({"PRJ-0001": "done", "PRJ-0002": "active"})
        self.settled()
        self.assertEqual(self.holding(), [])

    def test_what_ended_before_the_first_sweep_and_keeps_no_time_of_it_counts_from_that_sweep(self):
        def closed_project():
            self.insert("job_projects", job="J1", prj="PRJ-0001")
            self.projects["PRJ-0001"] = "done"
        for name, ended in (("closed project", closed_project), ("stopped", lambda: self.queue.stop_job("J1"))):
            with self.subTest(name):
                for table in ("turns", "job_projects", "conversation_state", "job_limits", "retention_marks"):
                    self.sql(f"DELETE FROM {table}") if self.sql(
                        "SELECT 1 FROM sqlite_master WHERE name = ?", table) else None
                self.turn("T1")
                self.said_in("J1")
                ended()
                self.later(60)          # deployed long after the last turn, maybe just after the close
                self.sweep()
                self.assertTrue(self.kept())
                self.assertTrue(self.memory.messages("@lead", "J1"))
                self.later(29)
                self.sweep()
                self.assertTrue(self.kept())
                self.later(2)
                self.sweep()
                self.assertFalse(self.kept())
                self.assertEqual(self.memory.messages("@lead", "J1"), [])

    def test_30_days_count_from_when_the_work_ended_not_from_its_last_turn(self):
        self.finished_job()
        self.queue.pause("J1", "turn_cap")
        self.later(50)
        self.sweep()                     # seen open today
        self.queue.stop_job("J1")        # ... and ended today
        self.later(29)
        self.sweep()
        self.assertTrue(self.kept())
        self.later(3)
        self.sweep()
        self.assertFalse(self.kept())

    def test_a_discussion_that_never_had_a_turn_is_counted_from_when_it_is_first_seen(self):
        self.discussion()
        self.sweep()
        self.assertTrue(self.holding())
        self.later(31)
        self.sweep()
        self.assertEqual(self.holding(), [])


class CardTests(Base):
    """Cards outside the team: open ones keep their text, closed ones lose it 30 days later."""

    def write(self) -> None:
        offers, previews = OfferBook(self.path), ThreadBook(self.path)
        proposals, routines = Proposals(self.path), RoutineDB(self.path)
        for message in ("open", "closed"):
            offers.add({"channel": "C", "message": message, "author": "1", "mentions": [], "text": text("offer"),
                        "kinds": ["task"]}, self.now.timestamp())
            previews.add("@minji", "C", message, None, None, [{"title": text("item")}])
            proposals.propose("@minji", "add", [Entry(text("note"), "@minji", "2026-10-01")])
            routines.propose("@minji", "", parse("매주 월요일 9시에 할 일 알려줘")[0], text("routine"))
        TriageBook(self.path).save("MTG-1", "@minji", [{"title": text("open"), "quote": text("q"), "state": "open"}])
        TriageBook(self.path).save("MTG-2", "@minji", [{"title": text("done"), "quote": text("q"), "state": "done"}])

    def close(self) -> None:
        OfferBook(self.path).set(2, state="ignored")
        ThreadBook(self.path).set(2, state="dropped")
        Proposals(self.path).close("2", "skipped")
        RoutineDB(self.path).close("1", "cancelled")
        RoutineDB(self.path).activate("2", self.now)

    def test_a_card_closed_before_the_first_sweep_keeps_its_text_30_days_from_that_sweep(self):
        """A card keeps no time of its close: a routine cancelled the day before deploy is not blanked at once."""
        self.write()
        self.later(60)
        self.close()
        self.sweep()
        texts = ("SELECT text FROM proactive_offers WHERE id = 2", "SELECT items FROM thread_previews WHERE id = 2",
                 "SELECT entries FROM memory_proposals WHERE id = 2", "SELECT text FROM routines WHERE id = 1")
        for statement in texts:
            self.assertIn(SECRET, str(self.sql(statement)), statement)
        self.later(29)
        self.sweep()
        for statement in texts:
            self.assertIn(SECRET, str(self.sql(statement)), statement)
        self.later(2)
        self.sweep()
        for statement in texts:
            self.assertNotIn(SECRET, str(self.sql(statement)), statement)

    def test_open_cards_keep_their_text_and_closed_ones_lose_it(self):
        self.write()
        self.close()
        self.later(31)
        self.sweep()            # a triage meeting keeps no time: it counts from here
        self.later(31)
        self.sweep()
        held = {t: [SECRET in str(row) for row in self.sql(f"SELECT * FROM {t} ORDER BY rowid")]
                for t in ("proactive_offers", "thread_previews", "memory_proposals", "routines", "triage_items")}
        self.assertEqual(held, {"proactive_offers": [True, False], "thread_previews": [True, False],
                                "memory_proposals": [True, False], "routines": [False, True],
                                "triage_items": [True, False]})

    def test_a_card_closed_late_keeps_its_text_30_days_from_then(self):
        self.write()
        self.later(60)
        self.sweep()
        self.close()
        self.later(29)
        self.sweep()
        self.assertIn(SECRET, str(self.sql("SELECT text FROM proactive_offers WHERE id = 2")))
        self.later(3)
        self.sweep()
        self.assertNotIn(SECRET, str(self.sql("SELECT text FROM proactive_offers WHERE id = 2")))


class ModeTests(Base):
    def test_every_state_db_is_swept_and_a_broken_one_stops_nothing(self):
        (self.folder / "state-broken.db").write_bytes(b"not a database" * 100)
        RecentDMs(self.folder / "state.db", lambda: self.now.timestamp()).add("@minji", "D", text(), text(), [])
        self.finished_job()
        self.later(31)
        with self.assertLogs("bot.retention", "ERROR"):
            self.sweep()
        (self.folder / "state-broken.db").unlink()
        self.assert_gone_from_disk()

    def test_a_state_db_from_before_jobs_is_swept_too(self):
        old = self.folder / "state-slack.db"
        with contextlib.closing(sqlite3.connect(old)) as db, db:
            db.execute("CREATE TABLE turns (id TEXT PRIMARY KEY, conversation TEXT, inputs TEXT, status TEXT, "
                       "created_at TEXT, finished_at TEXT)")
            db.execute("INSERT INTO turns VALUES ('T', 'c', ?, 'done', ?, ?)",
                       (text(), self.queue._now(), self.queue._now()))
        self.later(31)
        self.sweep()
        self.assert_gone_from_disk()


class SchedulerTests(unittest.TestCase):
    """Every messenger's scheduler sweeps once at start and then daily, team mode or not."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.state = State(self.root / ".aljal/state.db")
        self.scheduler = Scheduler(RecordStore(self.root), People(self.root), SlackMessenger(fakes.FakeSlack()),
                                   self.state, lambda: load_app_config(self.root),
                                   clock=lambda: dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=31))

    def start(self):
        real = BackgroundScheduler.start
        with mock.patch.object(BackgroundScheduler, "start", lambda s, paused=False: real(s, paused=True)), \
                mock.patch.object(self.scheduler.store, "start_sync"):
            sched = self.scheduler.start()
        self.addCleanup(sched.shutdown, wait=False)
        return sched

    def test_the_sweep_runs_at_start_and_daily(self):
        before = dt.datetime.now(dt.timezone.utc)
        job = self.start().get_job("retention")
        self.assertLess(job.next_run_time - before, dt.timedelta(minutes=1))
        self.assertEqual(job.trigger.interval, dt.timedelta(days=1))

    def test_it_reads_the_clock_and_the_project_records(self):
        RecentDMs(self.state.path).add("@minji", "D", text(), text(), [])
        self.assertEqual(self.scheduler.forget_old_text(), 1)
        self.assertEqual(self.scheduler.project_status("PRJ-0001"), "")
        fakes.write_record(self.root, "projects", {"type": "project", "id": "PRJ-0001", "title": "t",
                                                   "date": "2026-10-01", "owner": "@minji", "status": "review",
                                                   "created_by": "agent"})
        self.scheduler.store = RecordStore(self.root)
        self.assertEqual(self.scheduler.project_status("PRJ-0001"), "review")

    def test_a_failure_is_logged_and_the_bot_goes_on(self):
        with mock.patch.object(retention.Retention, "forget", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs("bot.retention", "ERROR"):
            self.assertEqual(self.scheduler.forget_old_text(), 0)


class InventoryTests(unittest.TestCase):
    """A new table or text column of the state db cannot be added without saying whether it holds text."""

    def test_every_table_and_text_column_is_removed_or_listed_as_kept(self):
        for info in pkgutil.walk_packages(bot.__path__, "bot."):
            if not info.name.startswith(("bot.tests", "bot.bench")):
                importlib.import_module(info.name)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "state.db"
        built = [cls(path) for cls in (
            TurnQueue, StaffTurns, State, RecentDMs, OfferBook, ThreadBook, TriageBook, Proposals, SettingsDB,
            RoutineDB, CalendarDB, HomeMessages, OutsideReads, CardStore, TeamsStore, CallbackStore, DevJobs,
            retention.Retention)]
        built.append(Collab(path, queue=None, dispatcher=None, org=None, desk=None))
        built += [cls(path, None) for cls in (Discussions, Projects, Reports)]
        built.append(OpenWork(path, "slack"))

        def subclasses(cls):
            for sub in cls.__subclasses__():
                yield sub
                yield from subclasses(sub)
        features = {c for c in subclasses(StateDB) if sys.modules[c.__module__].__name__.startswith("bot.")
                    and not c.__module__.startswith("bot.tests")}
        self.assertEqual(features, {type(x) for x in built}, "build the new class above")

        with contextlib.closing(sqlite3.connect(path)) as db:
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite%'")]
            for table in tables:
                if table in retention.DELETED:
                    continue
                self.assertIn(table, retention.KEPT, f"{table}: list it in bot/retention.py")
                columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})") if r[2] == "TEXT"}
                removed = set(retention.BLANKED.get(table, ()))
                kept = set(retention.KEPT[table].split())
                self.assertEqual(columns - removed - kept, set(), f"{table}: removed or kept?")
                self.assertEqual(removed & kept, set(), table)


if __name__ == "__main__":
    unittest.main()
