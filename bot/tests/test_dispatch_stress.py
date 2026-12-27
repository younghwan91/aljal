"""The turn dispatcher under load: hundreds of messages through the real core (bot.main.build: Secretary, TeamDesk,
Dispatcher, TurnQueue, StaffRunner) with a fake Discord and a fake model, random failures, duplicate deliveries,
and the bot killed in the middle of its turns and started again on the same state db.

A kill is simulated: from one chosen step on, every state db of that process, its messenger and its model raise
`Killed` (not an Exception, so no handler sees it), and nothing it would have done later happens. What must hold
afterwards, whatever the threads did:

- every message is in exactly one turn, and no turn is left queued or running;
- no turn answers twice, also across kills, and every turn that says `done` answered once;
- every interrupted turn was told;
- one running turn per staff member.

`python -m bot.bench.dispatch_stress` runs the same with thousands of messages and many kills.
"""
import collections
import concurrent.futures
import contextlib
import datetime as dt
import json
import logging
import random
import sqlite3
import threading
import time
from unittest import mock

from bot import agent, main
from bot.config import Settings
from bot.discord_adapter import DiscordMessenger
from bot.dispatcher import (MAX_TURNS_WITHOUT_PERSON, NOTICES, TEAM_CONCURRENCY, Dispatcher, Said, Turn,
                            TurnQueue)
from bot.hub import Routed
from bot.statedb import StateDB
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_MINJI
from bot.tests.test_agent_loop import reply, text, tool_use, usage
from bot.tests.test_dispatcher import SEOUL, Base, org, team
from bot.tests.test_main import IMAGE
from bot.tests.test_team_mode import BOT, MKT_CHANNEL, OPS_CHANNEL, TEAMS, TeamBase, in_threads

WAIT = 20   # seconds for the queue to drain; reached only when something hangs


class Killed(BaseException):
    """The process is gone."""


class Process:
    """One run of the bot: what a kill takes away, and the step it happens at."""

    def __init__(self):
        self.dead = threading.Event()
        self.dbs: list[StateDB] = []
        self.countdown = 0          # steps until the kill; 0: not armed
        self.gate = threading.Event()   # model calls wait here while a batch of messages arrives
        self.gate.set()
        self._lock = threading.Lock()

    def step(self) -> None:
        with self._lock:
            if self.countdown:
                self.countdown -= 1
                if not self.countdown:
                    self.dead.set()
        self.check()

    def check(self) -> None:
        if self.dead.is_set():
            raise Killed


class Model:
    """A thread-safe model: by seeded chance it answers, fails, or calls a tool first."""

    def __init__(self, process: Process, rng: random.Random, lock: threading.Lock):
        self.process, self.rng, self.lock = process, rng, lock
        self.meter = None

    def stream(self, *, messages, tags=None, **kw):
        self.process.gate.wait(WAIT)
        self.process.step()
        last = messages[-1]["content"]
        answered = any(isinstance(b, dict) and b.get("type") == "tool_result" for b in last)
        with self.lock:
            chance = self.rng.random()
            query = "fail" if self.rng.random() < 0.3 else "노트북"
        time.sleep(chance / 500)
        if answered or chance >= 0.3:
            return reply(text("했어요")), usage()
        if chance < 0.08:
            raise RuntimeError("overloaded")
        if chance < 0.2:
            return reply(tool_use("s", "search", {"query": query}), stop="tool_use"), usage()
        return reply(tool_use("c", "create_record", {"type": "task", "title": "x", "owner": "@minji",
                                                     "date": "2026-12-21"}), stop="tool_use"), usage()

    def call(self, **kw):   # summaries of long histories
        return self.stream(**kw)


def _search(toolbox, args):
    failed = args.get("query") == "fail"
    return {"content": [{"type": "text", "text": "[]"}], "is_error": failed}


def _create_record(toolbox, args):
    return {"content": [{"type": "text", "text": "created TASK-0001"}]}


class Stress(TeamBase):
    """The harness; `run_stress` is called by the test below and by bot/bench/dispatch_stress.py."""

    team_toml = TEAMS.replace("budget_usd_per_day = ", "budget_usd_per_day = 100000.0 # ").replace(
        "budget_usd_per_project = ", "budget_usd_per_project = 100000.0 # ")

    def setUp(self):
        self.root = fakes.example_repo(self.team_toml)
        self.loop = fd.LoopThread()
        self.addCleanup(self.loop.stop)
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)
        self.addCleanup(self.pool.shutdown)
        self.client = fd.FakeClient()
        self.lock = threading.Lock()
        self.local = threading.local()
        self.answers: list[tuple[str, str]] = []     # (turn id, text) of every staff post that went out
        self.told: list[tuple[str, str]] = []        # (channel or thread, text) of every bot notice
        self.running: collections.Counter = collections.Counter()
        self.peak = 0
        self.process = None
        processes = self.processes = []
        real_init, real_db = StateDB.__init__, StateDB._db

        def init(db, path):
            real_init(db, path)
            processes[-1].dbs.append(db)

        @contextlib.contextmanager
        def dying_db(db):
            for process in processes:
                if process.dead.is_set() and db in process.dbs:
                    raise Killed
            with real_db(db) as connection:
                yield connection

        hook = threading.excepthook

        def quiet(args):
            if args.exc_type is not Killed:
                hook(args)

        for patch in (mock.patch.object(StateDB, "__init__", init), mock.patch.object(StateDB, "_db", dying_db),
                      mock.patch.object(threading, "excepthook", quiet),
                      mock.patch.object(agent.Toolbox, "search", _search),
                      mock.patch.object(agent.Toolbox, "create_record", _create_record)):
            patch.start()
            self.addCleanup(patch.stop)
        logging.disable(logging.CRITICAL)   # hundreds of injected failures, each with its traceback
        self.addCleanup(logging.disable, logging.NOTSET)

    # ------------------------------------------------------------------ one process

    def boot(self, rng: random.Random, post_failures: float = 0.05):
        process = Process()
        self.processes.append(process)
        messenger = DiscordMessenger(self.client, lib=fd.LIB, pool=self.pool, fetch=lambda url: IMAGE, timeout=10)
        messenger.bind(self.loop.loop, BOT)
        routed = Routed(messenger)
        real_post, real_post_as = routed.post, routed.post_as

        def flaky():
            with self.lock:
                if rng.random() < post_failures:
                    raise RuntimeError("discord is down")

        def post_as(channel, persona, body, thread=None):
            process.step()
            flaky()
            sent = real_post_as(channel, persona, body, thread)
            with self.lock:
                self.answers.append((self.local.turn, body))
            process.step()
            return sent

        def post(channel, content, reply_to=None):
            process.check()
            sent = real_post(channel, content, reply_to)
            with self.lock:
                self.told.append((str(channel), str(content)))
            return sent

        routed.post, routed.post_as = post, post_as
        model = Model(process, rng, self.lock)

        def fake_llm(meter=None):
            model.meter = meter
            return model
        with mock.patch.object(main, "LLM", fake_llm):
            bot = main.build(Settings("", "", self.root, messenger="discord"), routed)
        routed.people = bot.people
        dispatcher, run = bot.dispatcher, bot.dispatcher.run

        def tracked(turn):
            self.local.turn = turn.id
            with self.lock:
                self.running[turn.staff] += 1
                self.peak = max(self.peak, self.running[turn.staff])
            try:
                run(turn)
            finally:
                with self.lock:
                    self.running[turn.staff] -= 1

        dispatcher.run = tracked
        finish = dispatcher.queue.finish

        def finish_step(turn, status, cost, stop_reason=""):
            process.step()
            finish(turn, status, cost, stop_reason)

        dispatcher.queue.finish = finish_step
        dispatcher.start()
        self.addCleanup(dispatcher.stop, 3)
        self.bot, self.process, self.routed, self.messenger = bot, process, routed, messenger

    def deliver(self, messages) -> None:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as senders:
            list(senders.map(lambda m: self.bot.secretary.on_message(self.messenger.incoming(m)), messages))

    def kill(self) -> None:
        self.process.dead.set()
        self.bot.dispatcher.stop(WAIT)

    # ------------------------------------------------------------------ the run

    def run_stress(self, *, seed: int, messages: int, batches: int, threads: int) -> None:
        rng = random.Random(seed)
        sent: list = []
        clock = dt.datetime(2026, 12, 7, 1, 0, tzinfo=dt.timezone.utc)

        def message(channel, **kw):
            nonlocal clock
            clock += dt.timedelta(seconds=1)
            sent.append(fd.message(D_MINJI, f"일 {len(sent)}", channel=channel, guild=True, when=clock, **kw))
            return sent[-1]

        self.boot(rng)
        self.deliver([message(rng.choice((OPS_CHANNEL, MKT_CHANNEL))) for _ in range(threads)])
        opened = list(self.client.threads)
        self.assertEqual(len(opened), threads)
        per_batch = (messages - threads) // batches
        for batch in range(batches):
            self.process.gate.clear()
            batch_messages = []
            for _ in range(per_batch):
                thread = rng.choice(opened)
                batch_messages.append(message(thread.id, thread_of=thread.parent))
            again = rng.sample(batch_messages, per_batch // 10)   # delivered twice
            self.deliver(rng.sample(batch_messages + again, len(batch_messages) + len(again)))
            last = batch == batches - 1
            self.process.countdown = 0 if last else rng.randint(1, 2 * threads)
            self.process.gate.set()
            if last:
                break
            self.process.dead.wait(1)   # the step it dies at, or (fewer steps than that) once the work is done
            self.kill()
            self.boot(rng)
        self.assertTrue(self.bot.dispatcher.wait_idle(WAIT), "turns still queued or running")
        self.bot.dispatcher.stop(WAIT)
        self.check(sent)

    def check(self, sent) -> None:
        with contextlib.closing(sqlite3.connect(self.bot.settings.state_db)) as db:
            rows = db.execute("SELECT id, status, inputs, thread FROM turns").fetchall()
        statuses = collections.Counter(status for _, status, _, _ in rows)
        self.assertLessEqual(set(statuses), {"done", "failed", "loop", "interrupted", "merged"}, statuses)
        carried = collections.Counter(s["message"] for _, status, inputs, _ in rows if status != "merged"
                                      for s in json.loads(inputs))
        self.assertEqual(carried, collections.Counter(str(m.id) for m in sent))
        answers = collections.Counter(turn for turn, _ in self.answers)
        self.assertEqual({t: n for t, n in answers.items() if n > 1}, {}, "answered twice")
        self.assertEqual([t for t, status, _, _ in rows if status == "done" and answers[t] != 1], [])
        notice = NOTICES["interrupted"]
        told = collections.Counter(channel for channel, body in self.told if body.endswith(notice))
        interrupted = collections.Counter(thread for _, status, _, thread in rows if status == "interrupted")
        self.assertEqual(told, interrupted)
        self.assertEqual(self.peak, 1)


class DispatchStressTests(Stress):
    @in_threads
    def test_hundreds_of_messages_with_failures_duplicates_and_kills(self):
        self.run_stress(seed=20261223, messages=300, batches=6, threads=16)


class CapStressTests(Base):
    """The dispatcher alone, with more staff than one team may run at once, a budget that runs out and a
    conversation that only staff write in."""

    def test_caps_and_budget_hold_under_concurrent_submits(self):
        rng, lock = random.Random(20261223), threading.Lock()
        teams = ("A", "B", "Poor")
        cost, budget = 0.12, 1.0
        peak = {"team": 0, "staff": 0}
        running: list[Turn] = []

        def run(turn: Turn) -> None:
            with lock:
                running.append(turn)
                peak["team"] = max(peak["team"], sum(t.team == turn.team for t in running))
                peak["staff"] = max(peak["staff"], sum(t.staff == turn.staff for t in running))
                chance = rng.random()
            time.sleep(chance / 1000)
            with lock:
                running.remove(turn)
            if chance < 0.1:
                raise RuntimeError("boom")   # the dispatcher marks it failed (counted at the default estimate)
            if chance > 0.2:                 # else: a runner that forgot finish
                self.queue.finish(turn.id, "done", cost)

        the_org = org(team("A", 1000, 1000), team("B", 1000, 1000), team("Poor", budget, 1000))
        d = Dispatcher(self.queue, run, lambda: the_org, self.refuse, lambda: SEOUL, workers=8)
        self.addCleanup(self.stop, d)
        turns = []
        for i in range(600):
            name = rng.choice(teams)
            turns.append(Turn("", f"@{name}{rng.randrange(4)}", name, f"c{rng.randrange(40)}", "ch", None, "person",
                              "@minji", "u", [Said("@minji", "person", "사람", "일", f"m{i}", float(i))]))
        turns += [Turn("", "@A0", "A", "staff-only", "ch", None, "staff", "@minji", "u",
                       [Said("@A1", "staff", "Lead", "일", f"s{i}", float(i))]) for i in range(100)]
        rng.shuffle(turns)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        d.start()
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as senders:
            ids = list(senders.map(d.submit, turns))
        self.assertTrue(d.wait_idle(WAIT))

        self.assertLessEqual(peak["team"], TEAM_CONCURRENCY)   # that it is reached: test_dispatcher.py
        self.assertEqual(peak["staff"], 1)
        with self.queue._db() as db:
            rows = db.execute("SELECT status, conversation, team, inputs, cost_usd FROM turns").fetchall()
        self.assertEqual(len(rows), len(turns))
        self.assertLessEqual({r[0] for r in rows}, {"done", "failed", "merged", "refused_budget", "refused_cap"})
        carried = collections.Counter(s["message"] for status, _, _, inputs, _ in rows if status != "merged"
                                      for s in json.loads(inputs))
        self.assertEqual(set(carried.values()), {1})
        self.assertEqual(len([i for i, t in zip(ids, turns) if t.conversation == "staff-only" and i]),
                         MAX_TURNS_WITHOUT_PERSON)
        self.assertEqual(len([1 for _, body in self.refused
                              if body == NOTICES["turn_cap"].format(n=MAX_TURNS_WITHOUT_PERSON)]), 1)
        self.assertLessEqual(self.queue.spent_today("Poor", dt.datetime.now(SEOUL).date(), SEOUL), budget + 1e-9)
        self.assertIn("refused_budget", {r[0] for r in rows if r[2] == "Poor"})
