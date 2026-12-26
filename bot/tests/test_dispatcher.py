import collections
import contextlib
import datetime as dt
import re
import sqlite3
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from bot import dispatcher
from bot.dispatcher import NOTICES, Dispatcher, Said, Turn, TurnQueue
from bot.staff import Org, Team, org_script

SEOUL = ZoneInfo("Asia/Seoul")
OPS = "Secretary"
MKT = "Marketing"
WAIT = 2   # seconds a test waits for something that should happen at once


def team(name: str = OPS, day: float = 10.0, project: float = 10.0) -> Team:
    return Team(name, f"ch-{name}", "@daon", "@minji", day, project, (), ())


def org(*teams: Team) -> Org:
    teams = teams or (team(),)
    return Org(("@minji",), "ch-leads", {t.name: t for t in teams}, {})


def make(staff: str = "@daon", conversation: str = "th1", source: str = "person", text: str = "일 부탁해요",
         team_name: str = OPS) -> Turn:
    speaker, kind, title = ("@minji", "person", "사람") if source == "person" else ("@daon", "staff", "Lead")
    return Turn(id="", staff=staff, team=team_name, conversation=conversation, channel=f"ch-{team_name}",
                thread=conversation, source=source, requester="@minji", requester_user="u-minji",
                inputs=[Said(speaker, kind, title, text, "m1", 1766300000.0)])


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.db"
        self.queue = TurnQueue(self.path)
        self.refused: list[tuple[Turn, str]] = []
        self.ran: list[Turn] = []
        self.lock = threading.Lock()
        self.was_refused = threading.Event()
        self.was_run = threading.Event()
        self.releases: list[threading.Event] = []   # blocked runs, let go before a dispatcher stops

    def refuse(self, turn: Turn, text: str) -> None:
        with self.lock:
            self.refused.append((turn, text))
        self.was_refused.set()

    def record(self, turn: Turn) -> None:
        with self.lock:
            self.ran.append(turn)
        self.queue.finish(turn.id, "done", 0.01)
        self.was_run.set()

    def dispatcher(self, run=None, the_org: Org | None = None, workers: int = 4, queue: TurnQueue | None = None):
        the_org = the_org or org()
        d = Dispatcher(queue or self.queue, run or self.record, lambda: the_org, self.refuse, lambda: SEOUL,
                       workers=workers)
        self.addCleanup(self.stop, d)
        return d

    def stop(self, d: Dispatcher) -> None:
        for release in self.releases:
            release.set()
        d.stop(3)

    def status(self, turn_id: str) -> str:
        return self.queue.get(turn_id).status

    def spend(self, staff: str = "@bora", cost: float | None = 0.5, conversation: str = "old",
              team_name: str = OPS, status: str = "done") -> str:
        """A finished turn (finished now) that cost `cost`."""
        tid = self.queue.enqueue(make(staff, conversation, team_name=team_name))
        self.queue.finish(tid, status, cost)
        return tid

    def set_finished_at(self, turn_id: str, at: str) -> None:
        with self.queue._db() as db:
            db.execute("UPDATE turns SET finished_at = ? WHERE id = ?", (at, turn_id))


class QueueTests(Base):
    def test_enqueue_gives_a_turn_id_and_keeps_every_field(self):
        tid = self.queue.enqueue(make())
        self.assertRegex(tid, r"^T[0-9a-f]{12}$")
        got = self.queue.get(tid)
        self.assertEqual(got, Turn(tid, "@daon", OPS, "th1", f"ch-{OPS}", "th1", "person", "@minji", "u-minji",
                                   [Said("@minji", "person", "사람", "일 부탁해요", "m1", 1766300000.0)]))
        self.assertIsNone(self.queue.get("Tmissing"))

    def test_claim_respects_busy_staff_and_team_concurrency(self):
        a = self.queue.enqueue(make("@daon", "c1"))
        b = self.queue.enqueue(make("@bora", "c2"))
        c = self.queue.enqueue(make("@nari", "c3", team_name=MKT))
        self.assertEqual(self.queue.claim({"@daon"}, {}).id, b)
        self.assertEqual(self.queue.claim(set(), {OPS: dispatcher.TEAM_CONCURRENCY}).id, c)
        self.assertIsNone(self.queue.claim({"@daon"}, {}))
        got = self.queue.claim(set(), {OPS: dispatcher.TEAM_CONCURRENCY - 1})
        self.assertEqual((got.id, got.status), (a, "running"))
        self.assertEqual(self.status(a), "running")
        self.assertIsNone(self.queue.claim(set(), {}))

    def test_claim_is_atomic_across_threads(self):
        ids = {self.queue.enqueue(make(f"@s{i}", f"c{i}", team_name=f"team{i}")) for i in range(8)}
        start, claimed = threading.Barrier(16), []

        def claim():
            start.wait()
            if turn := self.queue.claim(set(), {}):
                with self.lock:
                    claimed.append(turn.id)

        threads = [threading.Thread(target=claim) for _ in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(WAIT * 5)
        self.assertEqual(sorted(claimed), sorted(ids))

    def test_finish_takes_only_terminal_statuses(self):
        tid = self.queue.enqueue(make())
        for bad in ("queued", "running", "bogus"):
            with self.assertRaises(ValueError):
                self.queue.finish(tid, bad, None)
        for status in ("done", "failed", "loop", "refused_budget", "refused_cap", "interrupted", "merged"):
            self.queue.finish(tid, status, 0.1)
            self.assertEqual(self.status(tid), status)

    def test_events_use_span_names(self):
        tid = self.queue.enqueue(make())
        self.queue.event(tid, "invoke_agent", "start")
        self.queue.event(tid, "chat", "end")
        self.queue.event(tid, "execute_tool", "error", "search")
        for span, phase in (("tool", "start"), ("agent", "end"), ("chat", "begin"), ("execute_tool", "done")):
            with self.assertRaises(ValueError):
                self.queue.event(tid, span, phase, "x")
        with self.queue._db() as db:
            rows = db.execute("SELECT turn, span, phase, name FROM turn_events ORDER BY id").fetchall()
        self.assertEqual(rows, [(tid, "invoke_agent", "start", ""), (tid, "chat", "end", ""),
                                (tid, "execute_tool", "error", "search")])

    def test_side_effects_failures_and_owner(self):
        first = self.queue.enqueue(make("@bora", "c1"))
        self.queue.enqueue(make("@daon", "c1"))
        self.queue.mark_side_effect(first)
        self.queue.mark_side_effect(first)
        self.assertEqual(self.queue.get(first).side_effects, 2)
        self.assertEqual(self.queue.owner_of("c1"), "@bora")
        self.assertIsNone(self.queue.owner_of("nowhere"))
        self.assertEqual(self.queue.failures("@daon"), 0)
        self.queue.set_failures("@daon", 2)
        self.assertEqual(self.queue.failures("@daon"), 2)

    def test_pause_and_person_said(self):
        self.assertEqual(self.queue.paused("c1"), "")
        self.assertEqual([self.queue.count_staff_turn("c1") for _ in range(3)], [1, 2, 3])
        self.queue.pause("c1", "failures")
        self.assertEqual(self.queue.paused("c1"), "failures")
        self.queue.person_said("c1")
        self.assertEqual(self.queue.paused("c1"), "")
        self.assertEqual(self.queue.count_staff_turn("c1"), 1)

    def test_unpriced_turns_count_at_the_default_estimate(self):
        self.assertEqual(self.queue.est_turn_cost("@daon"), dispatcher.TURN_COST_DEFAULT)
        old = self.spend("@daon", 10.0)
        self.set_finished_at(old, "2026-01-01T00:00:00+00:00")
        for _ in range(20):
            self.spend("@daon", None)
        self.assertEqual((dispatcher.TURN_COST_DEFAULT, org_script.TURN_USD), (0.12, 0.12))
        self.assertAlmostEqual(self.queue.est_turn_cost("@daon"), 0.12)
        self.spend("@bora", 0.20)
        self.spend("@bora", None)
        self.assertAlmostEqual(self.queue.est_turn_cost("@bora"), (0.20 + 0.12) / 2)

    def test_spent_today_counts_the_local_day_and_only_turns_that_ran(self):
        inside = self.spend(cost=0.30)
        unpriced = self.spend(cost=None)
        before = self.spend(cost=5.0)
        other_team = self.spend("@nari", 7.0, team_name=MKT)
        for status in ("refused_budget", "refused_cap", "merged"):
            self.spend(cost=None, status=status)
        self.spend(cost=0.40, status="interrupted")
        # 2026-12-21 in Seoul is 2026-12-20T15:00Z .. 2026-12-21T15:00Z
        self.set_finished_at(inside, "2026-12-20T15:00:00+00:00")
        self.set_finished_at(unpriced, "2026-12-21T14:59:59+00:00")
        self.set_finished_at(before, "2026-12-20T14:59:59+00:00")
        self.set_finished_at(other_team, "2026-12-21T01:00:00+00:00")
        with self.queue._db() as db:
            db.execute("UPDATE turns SET finished_at = '2026-12-21T02:00:00+00:00' WHERE status != 'done'")
        day = dt.date(2026, 12, 21)
        self.assertAlmostEqual(self.queue.spent_today(OPS, day, SEOUL), 0.30 + 0.12 + 0.40)
        self.assertAlmostEqual(self.queue.spent_today(OPS, day, dt.timezone.utc), 0.12 + 0.40)
        self.assertAlmostEqual(self.queue.spent_today(MKT, day, SEOUL), 7.0)
        self.assertEqual(self.queue.spent_today("없는팀", day, SEOUL), 0.0)

    def test_spent_in_a_conversation(self):
        self.spend(cost=0.30, conversation="c1")
        self.spend("@daon", None, conversation="c1")
        self.spend(cost=0.50, conversation="c1", status="merged")
        self.spend(cost=9.0, conversation="c2")
        self.assertAlmostEqual(self.queue.spent_in("c1"), 0.42)
        self.assertEqual(self.queue.spent_in("c3"), 0.0)

    def test_recover_requeues_or_interrupts_running_turns(self):
        clean = self.queue.enqueue(make("@daon", "c1"))
        touched = self.queue.enqueue(make("@bora", "c2"))
        self.queue.enqueue(make("@nari", "c3", team_name=MKT))
        self.queue.claim(set(), {})
        self.queue.claim(set(), {})
        self.queue.mark_side_effect(touched)
        requeued, interrupted = self.queue.recover()
        self.assertEqual(([t.id for t in requeued], [t.id for t in interrupted]), ([clean], [touched]))
        self.assertEqual((self.status(clean), self.status(touched)), ("queued", "interrupted"))
        self.assertEqual(self.queue.recover(), ([], []))


class DispatcherTests(Base):
    def blocking(self):
        """A run that waits for `release`; `started` counts runs that began; the peak counts are recorded."""
        release, started = threading.Event(), threading.Semaphore(0)
        running: list[Turn] = []
        peak = {"staff": 0, "team": 0}
        self.releases.append(release)

        def run(turn: Turn) -> None:
            with self.lock:
                running.append(turn)
                self.ran.append(turn)
                peak["staff"] = max(peak["staff"], max(collections.Counter(t.staff for t in running).values()))
                peak["team"] = max(peak["team"], max(collections.Counter(t.team for t in running).values()))
            started.release()
            release.wait(WAIT * 5)
            with self.lock:
                running.remove(turn)
            self.queue.finish(turn.id, "done", 0.01)

        return run, release, started, peak

    def test_one_turn_per_staff_two_per_team(self):
        run, release, started, peak = self.blocking()
        d = self.dispatcher(run)
        for staff, conversation in (("@daon", "c1"), ("@daon", "c2"), ("@bora", "c3"), ("@seri", "c4")):
            self.assertIsNotNone(d.submit(make(staff, conversation)))
        d.start()
        self.assertTrue(started.acquire(timeout=WAIT))
        self.assertTrue(started.acquire(timeout=WAIT))
        self.assertFalse(started.acquire(timeout=0.2))   # the team is at its cap: no third turn starts
        release.set()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(len(self.ran), 4)
        self.assertEqual(peak, {"staff": 1, "team": dispatcher.TEAM_CONCURRENCY})

    def test_claim_merges_queued_inputs(self):
        d = self.dispatcher()
        ids = [d.submit(make("@daon", "c1", text=text)) for text in ("하나", "둘", "셋")]
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(len(self.ran), 1)
        self.assertEqual(self.ran[0].id, ids[0])
        self.assertEqual([s.text for s in self.ran[0].inputs], ["하나", "둘", "셋"])
        self.assertEqual([self.status(i) for i in ids], ["done", "merged", "merged"])
        with self.queue._db() as db:
            merged_into = [r for (r,) in db.execute("SELECT merged_into FROM turns WHERE status = 'merged'")]
        self.assertEqual(merged_into, [ids[0], ids[0]])

    def test_turns_of_different_people_or_sources_are_not_merged(self):
        """A turn runs under one person's name and one source: what someone else said, or a staff member, is a turn
        of its own."""
        d = self.dispatcher()
        d.submit(make("@daon", "c1", text="하나"))
        d.submit(replace(make("@daon", "c1", text="둘"), requester="@jun", requester_user="u-jun"))
        d.submit(make("@daon", "c1", source="staff", text="셋"))
        d.submit(make("@daon", "c1", text="넷"))
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual([(t.requester, t.source, [s.text for s in t.inputs]) for t in self.ran],
                         [("@minji", "person", ["하나", "넷"]), ("@jun", "person", ["둘"]),
                          ("@minji", "staff", ["셋"])])

    def test_turn_cap(self):
        d = self.dispatcher()
        for _ in range(dispatcher.MAX_TURNS_WITHOUT_PERSON):
            self.assertIsNotNone(d.submit(make(source="staff")))
        self.assertEqual(self.refused, [])
        self.assertIsNone(d.submit(make(source="staff")))
        self.assertEqual([text for _, text in self.refused], [NOTICES["turn_cap"].format(n=30)])
        self.assertTrue(self.refused[0][1].startswith("사람 메시지 없이 30번 이어져서 멈췄어요."))
        self.assertEqual(self.status(self.refused[0][0].id), "refused_cap")
        self.assertIsNone(d.submit(make(source="staff")))
        self.assertEqual(len(self.refused), 1)   # no notice twice
        self.queue.person_said("th1")
        self.assertIsNotNone(d.submit(make(source="staff")))

    def test_person_turn_clears_the_pause_and_the_failure_count(self):
        d = self.dispatcher()
        self.queue.pause("th1", "failures")
        self.queue.set_failures("@daon", 3)
        self.assertIsNone(d.submit(make(source="staff")))
        self.assertEqual(self.refused, [])   # the pause already told the person
        self.assertIsNotNone(d.submit(make(source="person")))
        self.assertEqual(self.queue.paused("th1"), "")
        self.assertEqual(self.queue.failures("@daon"), 0)

    def test_a_staff_turn_queued_before_a_pause_does_not_run(self):
        d = self.dispatcher()
        tid = d.submit(make(source="staff"))
        self.queue.pause("th1", "failures")   # meanwhile another turn there failed three times and said so
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual((self.ran, self.refused, self.status(tid)), ([], [], "refused_cap"))

    def test_budget_day(self):
        self.spend("@bora", 0.90)
        d = self.dispatcher(the_org=org(team(day=1.0)))
        tid = d.submit(make("@daon", "c1"))
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(self.ran, [])
        self.assertEqual([text for _, text in self.refused],
                         [NOTICES["budget_day"].format(team=OPS, budget=1.0, spent=0.90)])
        self.assertTrue(self.refused[0][1].startswith("오늘 Secretary 예산 $1.00 중 $0.90을 써서"))
        self.assertEqual(self.status(tid), "refused_budget")

    def test_the_company_day_budget_stops_every_team(self):
        self.assertEqual(org().budget_usd_per_day, 10.0)
        self.spend("@bora", 0.90)   # one team spent it: the other has its own $10 untouched
        d = self.dispatcher(the_org=replace(org(team(), team(MKT)), budget_usd_per_day=1.0))
        ops = d.submit(make("@daon", "c1"))
        mkt = d.submit(make("@nari", "c2", team_name=MKT))
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual((self.ran, [self.status(ops), self.status(mkt)]), ([], ["refused_budget"] * 2))
        self.assertEqual({text for _, text in self.refused}, {NOTICES["budget_company"].format(budget=1.0, spent=0.90)})

    def test_the_company_day_budget_counts_the_running_turns_of_every_team(self):
        self.spend("@seri", 0.85)   # 0.15 left: one turn at the 0.12 estimate fits, two do not
        run, release, started, _ = self.blocking()
        d = self.dispatcher(run, the_org=replace(org(team(), team(MKT)), budget_usd_per_day=1.0))
        first = d.submit(make("@bora", "c1"))
        d.start()
        self.assertTrue(started.acquire(timeout=WAIT))
        second = d.submit(make("@nari", "c2", team_name=MKT))
        self.assertTrue(self.was_refused.wait(WAIT))
        release.set()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual((self.status(first), self.status(second)), ("done", "refused_budget"))

    def test_budget_conversation(self):
        self.spend("@bora", 0.45, conversation="c1")
        d = self.dispatcher(the_org=org(team(project=0.50)))
        tid = d.submit(make("@daon", "c1"))
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(self.ran, [])
        self.assertEqual([text for _, text in self.refused],
                         [NOTICES["budget_conversation"].format(budget=0.50, spent=0.45)])
        self.assertTrue(self.refused[0][1].startswith("이 일에 정한 비용 $0.50 중 $0.45을 써서"))
        self.assertIn("이 스레드 밖, 채널에 새 글로", self.refused[0][1])   # in the thread it is the same job again
        self.assertEqual(self.status(tid), "refused_budget")

    def test_a_job_budget_below_one_turn_says_to_raise_it(self):
        """A new message would be refused just the same."""
        self.spend("@daon", 0.60, conversation="c1")
        d = self.dispatcher(the_org=org(team(project=0.50)))
        d.submit(make("@daon", "c2"))
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        ((_, text),) = self.refused
        self.assertIn("`budget_usd_per_project`를 올리고 봇을 다시 시작", text)
        self.assertNotIn("새 글로", text)

    def test_a_day_budget_below_one_turn_says_to_raise_it(self):
        """Tomorrow it would be refused just the same."""
        self.spend("@daon", 0.60)
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:   # yesterday: nothing is spent today
            db.execute("UPDATE turns SET finished_at = '2026-01-01T00:00:00+00:00'")
        for the_org in (org(team(day=0.50)), replace(org(team()), budget_usd_per_day=0.50)):
            self.refused.clear()
            d = self.dispatcher(the_org=the_org)
            d.submit(make("@daon", "c2"))
            d.start()
            self.assertTrue(d.wait_idle(WAIT))
            ((_, text),) = self.refused
            self.assertIn("`budget_usd_per_day`를 올리고 봇을 다시 시작", text)
            self.assertNotIn("내일", text)
            self.assertNotIn("$0.00", text)

    def test_budget_conversation_reserves_only_for_turns_of_that_conversation(self):
        self.spend("@old", 0.15, conversation="c2")   # 0.15 of 0.30 left: one 0.12 turn fits, two do not
        self.spend("@old", 0.15, conversation="c3")   # (each turn below is a new staff member's: 0.12 estimate)
        run, release, started, _ = self.blocking()
        d = self.dispatcher(run, the_org=org(team(project=0.30)))
        elsewhere = d.submit(make("@bora", "c1"))
        d.start()
        self.assertTrue(started.acquire(timeout=WAIT))
        fits = d.submit(make("@daon", "c2"))   # @bora runs in another conversation: it reserves nothing here
        self.assertTrue(started.acquire(timeout=WAIT))
        release.set()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(self.refused, [])
        release.clear()
        same = d.submit(make("@hana", "c3"))
        self.assertTrue(started.acquire(timeout=WAIT))
        over = d.submit(make("@jun", "c3"))     # @hana runs in this conversation: 2 x 0.12 > 0.15
        self.assertTrue(self.was_refused.wait(WAIT))
        release.set()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual([text for _, text in self.refused],
                         [NOTICES["budget_conversation"].format(budget=0.30, spent=0.15)])
        self.assertEqual([self.status(t) for t in (elsewhere, fits, same, over)],
                         ["done", "done", "done", "refused_budget"])

    def test_budget_counts_the_running_turns_of_the_team(self):
        self.spend("@seri", 0.85)   # 0.15 left: one turn at the 0.12 estimate fits, two do not
        run, release, started, _ = self.blocking()
        d = self.dispatcher(run, the_org=org(team(day=1.0)))
        first = d.submit(make("@bora", "c1"))
        d.start()
        self.assertTrue(started.acquire(timeout=WAIT))
        second = d.submit(make("@daon", "c2"))
        self.assertTrue(self.was_refused.wait(WAIT))   # refused while the first one still runs
        release.set()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual([t.id for t in self.ran], [first])
        self.assertEqual((self.status(first), self.status(second)), ("done", "refused_budget"))

    def test_recover(self):
        clean = self.queue.enqueue(make("@daon", "c1"))
        touched = self.queue.enqueue(make("@bora", "c2"))
        self.queue.claim(set(), {})
        self.queue.claim(set(), {})
        self.queue.mark_side_effect(touched)
        d = self.dispatcher(queue=TurnQueue(self.path))   # the bot started again
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual([t.id for t in self.ran], [clean])
        self.assertEqual([(t.id, text) for t, text in self.refused], [(touched, NOTICES["interrupted"])])
        self.assertEqual((self.status(clean), self.status(touched)), ("done", "interrupted"))

    def test_an_interrupted_turn_s_records_are_named_and_carded(self):
        tid = self.queue.enqueue(make("@bora", "c2"))
        self.queue.claim(set(), {})
        self.queue.mark_side_effect(tid)
        self.queue.made(tid, ["TASK-0009", "TASK-0009"])
        self.queue.made(tid, ["APR-0003"])
        carded = []
        d = self.dispatcher(queue=TurnQueue(self.path))
        d.recovered = lambda turn, ids: carded.append((turn.id, ids))
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(carded, [(tid, ["TASK-0009", "APR-0003"])])
        ((_, text),) = self.refused
        self.assertIn("(TASK-0009, APR-0003)", text)

    def test_start_after_a_failed_recovery_tries_again(self):
        cut_off = self.queue.enqueue(make("@daon", "c1"))
        self.queue.claim(set(), {})
        waiting = self.queue.enqueue(make("@bora", "c2"))
        queue = TurnQueue(self.path)   # the bot started again
        real, calls = queue.recover, []

        def recover():
            calls.append(1)
            if len(calls) == 1:
                raise sqlite3.OperationalError("database is locked")
            return real()

        queue.recover = recover
        d = self.dispatcher(queue=queue)
        with self.assertLogs("bot.dispatcher", "ERROR") as logs:
            d.start()
        self.assertIn("database is locked", "\n".join(logs.output))
        self.assertFalse(d.wait_idle(0.01))   # no worker runs the waiting turn
        self.assertEqual((self.status(cut_off), self.status(waiting)), ("running", "queued"))
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(sorted(t.id for t in self.ran), sorted([cut_off, waiting]))
        self.assertEqual(len(calls), 2)

    def test_start_twice_does_not_recover_running_turns(self):
        run, release, started, _ = self.blocking()
        d = self.dispatcher(run)
        tid = d.submit(make())
        d.start()
        self.assertTrue(started.acquire(timeout=WAIT))
        d.start()   # Discord sends on_ready again after a reconnect
        self.assertEqual(self.status(tid), "running")
        release.set()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(len(self.ran), 1)

    def test_a_run_that_raises_does_not_stop_the_worker(self):
        def run(turn: Turn) -> None:
            with self.lock:
                self.ran.append(turn)
            if turn.inputs[0].text == "터짐":
                raise RuntimeError("boom")

        d = self.dispatcher(run, workers=1)
        bad = d.submit(make("@daon", "c1", text="터짐"))
        left = d.submit(make("@bora", "c2", text="그냥 끝남"))
        with self.assertLogs("bot.dispatcher", "ERROR") as logs:
            d.start()
            self.assertTrue(d.wait_idle(WAIT))
        self.assertIn("boom", "\n".join(logs.output))
        self.assertEqual(len(self.ran), 2)
        self.assertEqual((self.status(bad), self.status(left)), ("failed", "failed"))

    def test_a_refuse_that_raises_does_not_stop_the_worker(self):
        def refuse(turn: Turn, text: str) -> None:
            raise RuntimeError("discord is down")

        self.spend("@bora", 0.95)
        the_org = org(team(day=1.0), team(MKT))
        d = Dispatcher(self.queue, self.record, lambda: the_org, refuse, lambda: SEOUL, workers=1)
        self.addCleanup(self.stop, d)
        refused = d.submit(make("@daon", "c1"))
        then = d.submit(make("@nari", "c2", team_name=MKT))
        with self.assertLogs("bot.dispatcher", "ERROR"):
            d.start()
            self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual((self.status(refused), self.status(then)), ("refused_budget", "done"))

    def test_wait_idle_and_stop(self):
        d = self.dispatcher()
        self.assertTrue(d.wait_idle(0.01))
        tid = d.submit(make())
        self.assertFalse(d.wait_idle(0.01))   # queued, no workers yet
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(self.status(tid), "done")
        d.stop(WAIT)
        self.assertFalse([t for t in threading.enumerate() if re.match(r"aljal-turn-\d+$", t.name)])
        later = d.submit(make(conversation="c9"))
        self.assertFalse(d.wait_idle(0.01))   # stopped: it waits for the next start
        self.assertEqual(self.status(later), "queued")


class HardeningTests(Base):
    """Races, crash loops and budget holes found in the 2026-12-23 review."""

    def test_a_pause_set_while_a_person_message_is_submitted_does_not_drop_it(self):
        real = self.queue.person_said

        def person_said_then_a_running_turn_pauses(conversation: str) -> None:
            real(conversation)
            self.queue.pause(conversation, "failures")

        self.queue.person_said = person_said_then_a_running_turn_pauses
        d = self.dispatcher()
        self.assertIsNotNone(d.submit(make(source="person")))

    def test_a_person_message_after_a_staff_turn_is_its_own_turn_and_runs_despite_a_pause(self):
        d = self.dispatcher()
        head = d.submit(make(source="staff"))
        person = d.submit(make(source="person", text="사람이 덧붙임"))
        self.queue.pause("th1", "failures")   # a turn elsewhere in the thread failed after the person wrote
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(([t.id for t in self.ran], self.status(head)), ([person], "refused_cap"))

    def test_a_pause_is_judged_by_the_turn_s_source_not_by_who_spoke(self):
        d = self.dispatcher()
        called = make(source="staff")
        called.inputs = make(source="person").inputs   # a person called a member: still a staff turn
        tid = d.submit(called)
        self.queue.pause("th1", "failures")
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual((self.ran, self.status(tid)), ([], "refused_cap"))

    def test_merged_inputs_keep_the_order_the_messages_were_said_in(self):
        later, earlier = make(text="둘"), make(text="하나")
        later.inputs = [replace(later.inputs[0], at=200.0)]
        earlier.inputs = [replace(earlier.inputs[0], at=100.0)]
        self.queue.enqueue(later)     # the second message's handler was quicker
        self.queue.enqueue(earlier)
        self.assertEqual([s.text for s in self.queue.claim(set(), {}).inputs], ["하나", "둘"])

    def test_turns_that_never_called_the_model_do_not_lower_the_estimate(self):
        for _ in range(dispatcher.EST_WINDOW):   # an outage: every turn failed before its first answer
            self.spend("@daon", 0.0, status="failed")
        self.assertEqual(self.queue.est_turn_cost("@daon"), dispatcher.TURN_COST_DEFAULT)
        d = self.dispatcher(the_org=org(team(day=0.0)))   # a team switched off by its budget stays off
        tid = d.submit(make("@daon", "c1"))
        d.start()
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual((self.ran, self.status(tid)), ([], "refused_budget"))

    def test_a_turn_that_keeps_dying_with_the_bot_is_not_run_forever(self):
        tid = self.queue.enqueue(make())
        for attempt in range(1, dispatcher.MAX_ATTEMPTS + 1):
            self.assertEqual(self.queue.claim(set(), {}).id, tid)
            self.queue.event(tid, "invoke_agent", "start")   # the runner started, then the process died
            requeued, interrupted = self.queue.recover()
            if attempt < dispatcher.MAX_ATTEMPTS:
                self.assertEqual(([t.id for t in requeued], interrupted), ([tid], []))
        self.assertEqual((requeued, [t.id for t in interrupted]), ([], [tid]))

    def test_a_claim_that_fails_is_tried_again_without_another_message(self):
        real, calls = self.queue.claim, []

        def claim(*args):
            calls.append(1)
            if len(calls) == 1:
                raise sqlite3.OperationalError("database is locked")
            return real(*args)

        self.queue.claim = claim
        d = self.dispatcher(workers=1)
        tid = d.submit(make())
        with mock.patch.object(dispatcher, "CLAIM_RETRY", 0.01), self.assertLogs("bot.dispatcher", "ERROR"):
            d.start()
            self.assertTrue(self.was_run.wait(WAIT))
        self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual(self.status(tid), "done")

    def test_a_turn_that_dies_before_its_runner_is_not_silent(self):
        def broken_tz():
            raise ValueError("aljal.toml: bad timezone")

        d = Dispatcher(self.queue, self.record, lambda: org(), self.refuse, broken_tz)
        self.addCleanup(self.stop, d)
        tid = d.submit(make())
        with self.assertLogs("bot.dispatcher", "ERROR"):
            d.start()
            self.assertTrue(d.wait_idle(WAIT))
        self.assertEqual([(t.id, text) for t, text in self.refused], [(tid, NOTICES["error"])])
        self.assertEqual((self.status(tid), self.queue.get(tid).stop_reason), ("failed", "code_error"))


class StopReasonTests(Base):
    def test_only_a_failed_turn_takes_a_reason_and_only_a_known_one(self):
        tid = self.queue.enqueue(make())
        for status, reason in (("failed", "Traceback: boom"), ("done", "cost_limit"), ("loop", "cost_limit")):
            with self.subTest(status=status, reason=reason), self.assertRaises(ValueError):
                self.queue.finish(tid, status, 0.1, reason)
        self.assertEqual(self.status(tid), "queued")
        self.queue.finish(tid, "failed", 0.1, "cost_limit")
        self.assertEqual(self.queue.get(tid).stop_reason, "cost_limit")

    def test_a_state_db_from_before_opens_and_its_rows_have_no_reason(self):
        path = self.path.with_name("old.db")
        ref = "job TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'ask', memory TEXT NOT NULL DEFAULT '', " \
              "ref TEXT NOT NULL DEFAULT ''"
        with contextlib.closing(sqlite3.connect(path)) as db:   # the turns table as v0.3.1 leaves it
            db.execute(TurnQueue.TABLES[0][:-1] + f", {ref})")
            db.execute("INSERT INTO turns (id, staff, team, conversation, channel, source, requester, requester_user, "
                       "inputs, status, cost_usd, created_at, finished_at, job, ref) VALUES ('Told', '@daon', ?, 'th1', "
                       "'ch', 'person', '@minji', 'u', '[]', 'failed', 0.2, '2026-12-20', '2026-12-20', 'th1', '7')",
                       (OPS,))
            db.commit()
        for _ in range(2):   # the second start finds the column there
            queue = TurnQueue(path)
        old = queue.get("Told")
        self.assertEqual((old.status, old.cost_usd, old.ref, old.stop_reason), ("failed", 0.2, "7", ""))
        tid = queue.enqueue(make())
        queue.finish(tid, "failed", 0.1, "refusal")
        self.assertEqual(queue.get(tid).stop_reason, "refusal")


if __name__ == "__main__":
    unittest.main()
