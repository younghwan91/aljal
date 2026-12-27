"""The AI team's turn queue: every staff turn passes through the bot's state db, not through Discord.

A turn is one staff member answering one or more messages in one conversation (a thread). Every turn belongs to a
job, the conversation the person asked in: the turns handed on from it run in other threads and count for it
(bot/collab.py, bot/discussion.py). `Dispatcher.submit`
writes it to `turns` as `queued`; a pool of worker threads claims and runs them. The caps of the spec (§6) are
code here, not prompt text:

- one running turn per staff member, `TEAM_CONCURRENCY` per team (`TurnQueue.claim`);
- `MAX_TURNS_WITHOUT_PERSON` staff-made turns per job until a person writes again; past that the job is paused and
  later turns are refused without a second notice (`Dispatcher.submit`);
- a person's [계속] on a cap card raises that job's turn and budget limits (`job_limits`, `TurnQueue.extend`), and
  [멈춤] keeps it paused and ends what waits in it (`stop_job`, `Collab.end_job`); bot/reports.py makes the card.
  A person's stop word does the same without a card (`Collab.stop`); a turn either found running is not run again;
- the team's daily budget, the company's (all teams together) and the job's budget, checked before a turn
  starts against the estimated cost of this turn and of the other turns running against that budget (each budget is
  only known between requests, so it can be overshot by one turn each);
- queued turns become one only when the staff member, the conversation, the history, the kind, the source and the
  requester are the same and the kind is `ask` or `result`: a turn runs under one person's name. Results for another
  team's request (bot/collab.py) merge only with results of the same request;
- a paused job runs no staff turn (by the turn's `source`, whoever spoke its inputs) until a person writes
  (`pause`, set by the runner after `MAX_CONSECUTIVE_FAILURES`); a person's turn always runs.

The state db outlives restarts (§12): `recover` puts a turn that was running back in the queue when no tool with a
side effect had run and its answer had not started going out (`mark_answering`), and marks it `interrupted` (the
person is told) otherwise, or when it has already started MAX_ATTEMPTS times.
Turn events use OpenTelemetry GenAI span names and never carry prompt or answer text.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import secrets
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Callable

from .config import RESTART
from .statedb import StateDB

if TYPE_CHECKING:
    from .staff import Org

log = logging.getLogger(__name__)

MAX_TURNS_WITHOUT_PERSON = 30   # staff-made turns in one conversation before a person must write again
TEAM_CONCURRENCY = 2            # running turns per team
MAX_CONSECUTIVE_FAILURES = 3    # failed tool calls in a row of one staff member before the conversation pauses
REPEAT_LIMIT = 3                # the same tool with the same arguments this often in one turn ends the turn
TURN_COST_DEFAULT = 0.12        # USD; the estimate of a turn with no price (a Sonnet turn, spec §6)
EST_WINDOW = 20                 # finished turns of a staff member behind its cost estimate
MAX_ATTEMPTS = 3                # a turn the bot died in this often is not run again
TURN_READS_KEPT = 200           # names of opened files kept for a turn
CLAIM_RETRY = 5.0               # seconds before a worker tries again after a claim failed
MERGEABLE = ("ask", "result")   # kinds whose queued turns may run as one (never an ask with a result)
WEB = "web:"                    # the history key of a web turn starts with this: web:<job>
REQUEST_REF = "R"               # the `ref` of a turn working on another team's request: R<hand-off id>

NOTICES: dict[str, str] = {
    "budget_day": ("오늘 {team} 예산 ${budget:.2f} 중 ${spent:.2f}을 써서 이 일을 시작하지 않았어요. "
                   "내일 다시 맡기거나 aljal.toml의 `budget_usd_per_day`를 올리고 " + RESTART),
    "budget_company": ("오늘 AI 팀 전체 예산 ${budget:.2f} 중 ${spent:.2f}을 써서 이 일을 시작하지 않았어요. "
                       "내일 다시 맡기거나 aljal.toml `[company]`의 `budget_usd_per_day`를 올리고 " + RESTART),
    # one turn alone costs more than the day's budget: tomorrow it would be refused the same way
    "budget_day_small": ("{team} 하루 예산 ${budget:.2f}이 이 직원이 한 번 답하는 데 드는 비용보다 적어서 시작하지 않았어요. "
                         "aljal.toml의 `budget_usd_per_day`를 올리고 " + RESTART),
    "budget_company_small": ("AI 팀 전체 하루 예산 ${budget:.2f}이 이 직원이 한 번 답하는 데 드는 비용보다 적어서 시작하지 "
                             "않았어요. aljal.toml `[company]`의 `budget_usd_per_day`를 올리고 " + RESTART),
    "budget_conversation": ("이 일에 정한 비용 ${budget:.2f} 중 ${spent:.2f}을 써서 더 진행하지 않았어요. "
                            "계속하려면 이 스레드 밖, 채널에 새 글로 맡겨 주세요."),
    # one turn alone costs more than the job may: a new message would be refused the same way
    "budget_conversation_small": ("일 하나에 정한 비용 ${budget:.2f}이 이 직원이 한 번 답하는 데 드는 비용보다 적어서 시작하지 "
                                  "않았어요. aljal.toml의 `budget_usd_per_project`를 올리고 " + RESTART),
    # the same for a job with a project: a cap card with [계속] follows (bot/reports.py)
    "budget_conversation_card": ("이 일에 정한 비용 ${budget:.2f} 중 ${spent:.2f}을 써서 더 진행하지 않았어요. "
                                 "계속하려면 상한 도달 카드의 [계속]을 눌러 주세요."),
    "turn_cap": "사람 메시지 없이 {n}번 이어져서 멈췄어요. 계속하려면 이 스레드에 한마디 남겨 주세요.",
    # the same for a job with a project: a cap card with [계속] follows
    "turn_cap_card": "사람 메시지 없이 {n}번 이어져서 멈췄어요. 계속하려면 상한 도달 카드의 [계속]을 눌러 주세요.",
    "failures": "도구가 연속 {n}번 실패해서 멈췄어요. 막힌 내용은 위에 적었어요. 확인하고 다시 말씀해 주세요.",
    "interrupted": ("봇이 다시 시작되면서 하던 일이 끊겼어요. 이미 저장한 기록은 그대로예요. "
                    "이어서 하려면 다시 말씀해 주세요."),
    "interrupted_saved": ("봇이 다시 시작되면서 하던 일이 끊겼어요. 이미 저장한 기록({ids})은 그대로예요. "
                          "이어서 하려면 다시 말씀해 주세요."),
    # a hand-off's or a request's turn: the lead's result turn follows by itself, so nothing is asked of the person
    "interrupted_handoff": ("봇이 다시 시작되면서 맡은 일의 한 차례가 끊겼어요. 이미 저장한 기록은 그대로예요. "
                            "팀장이 이어서 알려 드려요."),
    "interrupted_handoff_saved": ("봇이 다시 시작되면서 맡은 일의 한 차례가 끊겼어요. 이미 저장한 기록({ids})은 그대로예요. "
                                  "팀장이 이어서 알려 드려요."),
    "interrupted_discuss": "봇이 다시 시작되면서 협의의 한 차례가 끊겼어요. 협의는 다음 차례로 이어져요.",
    "error": "처리하다가 문제가 생겨서 이 일을 시작하지 못했어요. 잠시 뒤에 다시 말씀해 주세요.",
}

TERMINAL = frozenset({"done", "failed", "loop", "refused_budget", "refused_cap", "interrupted", "merged"})
STATUSES = frozenset({"queued", "running"}) | TERMINAL
RAN = ("done", "failed", "loop", "interrupted")   # turns that called the model: they count as spent
_RAN_SQL = f"status IN ({', '.join(repr(s) for s in RAN)}) AND finished_at IS NOT NULL"
# Why a `failed` turn stopped (`turns.stop_reason`): codes only, never exception or model text. "" is unknown: a row
# from before the column. The other statuses that end a turn early say why themselves.
STOP_CODES = frozenset({
    "cost_limit", "web_limit", "output_limit", "max_turns",    # a cap of one turn (AgentRunner.loop)
    "max_tokens", "context_full", "refusal", "other_stop",     # how the model's answer ended; other: one we do not know
    "empty",                                                   # nothing said and nothing done
    "tool_failures",                                           # MAX_CONSECUTIVE_FAILURES
    "time_limit",                                              # the turn's time was up between two calls
    "api_timeout", "api_busy", "api_rejected", "api_failed",   # llm.failure_kind; a call has what is left of the time
    "post_failed",                                             # the answer was there and could not be posted
    "staff_gone",                                              # no longer in aljal.toml
    "code_error",                                              # any other exception
})
SPANS = frozenset({"invoke_agent", "chat", "execute_tool"})
PHASES = frozenset({"start", "end", "error"})
SOURCES = frozenset({"person", "staff"})


REPLY = "reply:"   # the conversation of a message no thread could be opened on: reply:<message id>


def asked_message(conversation: str) -> str | None:
    """The message a conversation without a thread began with."""
    message = conversation.removeprefix(REPLY)
    return message if message.isdigit() else None


def turn_id() -> str:
    return "T" + secrets.token_hex(6)


@dataclass(frozen=True)
class Said:
    """One message a turn answers: who said it (a handle), `person` or `staff`, their title, the text."""
    speaker: str
    kind: str                 # person | staff
    title: str
    text: str
    message: str = ""         # the messenger's message id
    at: float | None = None   # when it was said (epoch seconds)
    web: bool = False         # staff words written after outside text (the web, a file), or a person's with a paste:
                              # their reader has read it too


@dataclass
class Turn:
    id: str                   # "" until enqueued
    staff: str
    team: str
    conversation: str         # the thread id, also before the thread is there: Discord gives a thread the id of the
                              # message it is opened on (or reply:<message id> where none could be opened)
    channel: str
    thread: str | None
    source: str               # person | staff: who made this turn
    requester: str            # the person's handle the work is for
    requester_user: str       # their messenger user id
    inputs: list[Said]
    status: str = "queued"
    side_effects: int = 0
    cost_usd: float | None = None
    job: str = ""             # the root conversation; "" means `conversation` (rows from before jobs too)
    kind: str = "ask"         # ask | assign | result | request | discuss
    memory: str = ""          # the history key (staff history, pin, outside reads); "" means `conversation`
    ref: str = ""             # the hand-off or discussion this turn works on; R<id>: another team's request
    stop_reason: str = ""     # of a `failed` turn: one of STOP_CODES; "" when unknown

    @property
    def job_id(self) -> str:
        return self.job or self.conversation

    @property
    def history(self) -> str:
        """The history the turn writes. A discussion turn that reads a web history (`recall`) writes the discussion
        thread's: it has company context, which never goes into a web history."""
        return self.conversation if self.recall else self.memory or self.conversation

    @property
    def recall(self) -> str:
        """A web history a discussion turn reads beside its own; "" for any other turn."""
        return self.memory if self.kind == "discuss" and self.memory.startswith(WEB) else ""

    @property
    def web_turn(self) -> bool:
        """A turn with web tools and no company records, on a history of its own."""
        return self.memory.startswith(WEB) and self.kind != "discuss"


COLUMNS = ("id, staff, team, conversation, channel, thread, source, requester, requester_user, inputs, status, "
           "side_effects, cost_usd, job, kind, memory, ref, stop_reason")
ADDED = {"job": "''", "kind": "'ask'", "memory": "''", "ref": "''",   # columns a state db from before lacks
         "stop_reason": "''"}


def _turn(row) -> Turn:
    (tid, staff, team, conversation, channel, thread, source, requester, requester_user, inputs, status,
     side_effects, cost, job, kind, memory, ref, stop_reason) = row
    return Turn(tid, staff, team, conversation, channel, thread, source, requester, requester_user,
                [Said(**s) for s in json.loads(inputs)], status, side_effects, cost, job, kind, memory, ref,
                stop_reason)


def _inputs(inputs: list[Said]) -> str:
    return json.dumps([asdict(s) for s in inputs], ensure_ascii=False)


def _one_turn(turn: Turn) -> tuple[str, ...]:
    """Queued turns that may run as one: what a turn may do follows its source, requester, kind and history."""
    request = turn.ref if turn.ref.startswith(REQUEST_REF) else ""
    return turn.staff, turn.conversation, turn.history, turn.kind, turn.source, turn.requester, request


class TurnQueue(StateDB):
    """Turns, their events, and the per-staff and per-job counters the caps use (`conversation_state` is keyed by
    the job, which for a person's own thread is its conversation)."""

    TABLES = (
        "CREATE TABLE IF NOT EXISTS turns (id TEXT PRIMARY KEY, staff TEXT NOT NULL, team TEXT NOT NULL, "
        "conversation TEXT NOT NULL, channel TEXT NOT NULL, thread TEXT, source TEXT NOT NULL, "
        "requester TEXT NOT NULL, requester_user TEXT NOT NULL, inputs TEXT NOT NULL, status TEXT NOT NULL, "
        "side_effects INTEGER NOT NULL DEFAULT 0, cost_usd REAL, merged_into TEXT, created_at TEXT NOT NULL, "
        "started_at TEXT, finished_at TEXT)",
        "CREATE INDEX IF NOT EXISTS turns_status ON turns (status)",
        "CREATE INDEX IF NOT EXISTS turns_conversation ON turns (conversation)",
        "CREATE INDEX IF NOT EXISTS turns_team_finished ON turns (team, finished_at)",
        "CREATE INDEX IF NOT EXISTS turns_staff_finished ON turns (staff, finished_at)",
        "CREATE TABLE IF NOT EXISTS turn_events (id INTEGER PRIMARY KEY, turn TEXT NOT NULL, span TEXT NOT NULL, "
        "phase TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS staff_state (staff TEXT PRIMARY KEY, failures INTEGER NOT NULL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS conversation_state (conversation TEXT PRIMARY KEY, "
        "staff_turns INTEGER NOT NULL DEFAULT 0, paused TEXT NOT NULL DEFAULT '', "
        "person_said INTEGER NOT NULL DEFAULT 0, capped_by TEXT NOT NULL DEFAULT '')",
        "CREATE TABLE IF NOT EXISTS turns_answering (turn TEXT PRIMARY KEY)",
        # what a person's [계속] added to a job's limits, and whether they pressed [멈춤]
        "CREATE TABLE IF NOT EXISTS job_limits (job TEXT PRIMARY KEY, extra_turns INTEGER NOT NULL DEFAULT 0, "
        "extra_usd REAL NOT NULL DEFAULT 0, stopped INTEGER NOT NULL DEFAULT 0)",
        # the turns that ran when their job's work was ended: they hand out nothing more (`Collab.drop_waiting`)
        "CREATE TABLE IF NOT EXISTS stopped_turns (turn TEXT PRIMARY KEY)",
        # the records and drafts a turn wrote; `made`: it created them, it did not only change them
        "CREATE TABLE IF NOT EXISTS turn_records (turn TEXT NOT NULL, doc TEXT NOT NULL, "
        "made INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (turn, doc))",
        # what the runs of a turn had cost that a restart cut off and queued again (`recover`)
        "CREATE TABLE IF NOT EXISTS cut_runs (turn TEXT NOT NULL, cost_usd REAL NOT NULL, at TEXT NOT NULL)",
        # the files whose text a read tool returned to a turn (staff_runner.names_read): paths, never contents
        "CREATE TABLE IF NOT EXISTS turn_reads (turn TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY (turn, name))",
    )

    def __init__(self, path):
        super().__init__(path)
        with self._db() as db:
            have = {row[1] for row in db.execute("PRAGMA table_info(turns)")}
            for column, default in ADDED.items():
                if column not in have:
                    db.execute(f"ALTER TABLE turns ADD COLUMN {column} TEXT NOT NULL DEFAULT {default}")
            db.execute("CREATE INDEX IF NOT EXISTS turns_job ON turns (job)")
            have = {row[1] for row in db.execute("PRAGMA table_info(conversation_state)")}
            if "person_said" not in have:
                db.execute("ALTER TABLE conversation_state ADD COLUMN person_said INTEGER NOT NULL DEFAULT 0")
            if "capped_by" not in have:
                db.execute("ALTER TABLE conversation_state ADD COLUMN capped_by TEXT NOT NULL DEFAULT ''")
            if "made" not in {row[1] for row in db.execute("PRAGMA table_info(turn_records)")}:
                db.execute("ALTER TABLE turn_records ADD COLUMN made INTEGER NOT NULL DEFAULT 0")

    # ------------------------------------------------------------------ turns

    def enqueue(self, turn: Turn) -> str:
        """Write `turn` (a new id when it has none) as it is: `queued`, or already refused. Returns its id."""
        if turn.status not in STATUSES - {"running"}:
            raise ValueError(f"a new turn cannot be {turn.status!r}")
        if turn.source not in SOURCES:
            raise ValueError(f"turn source must be person or staff, not {turn.source!r}")
        tid, now = turn.id or turn_id(), self._now()
        with self._db() as db:
            db.execute(f"INSERT INTO turns ({COLUMNS}, created_at, finished_at) VALUES "
                       "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (tid, turn.staff, turn.team, turn.conversation, turn.channel, turn.thread, turn.source,
                        turn.requester, turn.requester_user, _inputs(turn.inputs), turn.status, turn.side_effects,
                        turn.cost_usd, turn.job, turn.kind, turn.memory, turn.ref,
                        turn.stop_reason, now,
                        now if turn.status in TERMINAL else None))
        return tid

    def get(self, turn: str) -> Turn | None:
        with self._db() as db:
            row = db.execute(f"SELECT {COLUMNS} FROM turns WHERE id = ?", (turn,)).fetchone()
        return _turn(row) if row else None

    def claim(self, busy_staff: set[str], busy_teams: dict[str, int]) -> Turn | None:
        """The oldest queued turn whose staff member is free and whose team runs fewer than TEAM_CONCURRENCY, now
        `running`, with the inputs of the later queued turns it may run as one with (`_one_turn`, a MERGEABLE kind;
        those become `merged`). One `BEGIN IMMEDIATE` transaction, so two claimers never get the same turn."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = [_turn(r) for r in db.execute(f"SELECT {COLUMNS} FROM turns WHERE status = 'queued' "
                                                 "ORDER BY rowid")]
            free = [i for i, t in enumerate(rows)
                    if t.staff not in busy_staff and busy_teams.get(t.team, 0) < TEAM_CONCURRENCY]
            if not free:
                return None
            turn = rows[free[0]]
            later = [t for t in rows[free[0] + 1:]
                     if turn.kind in MERGEABLE and _one_turn(t) == _one_turn(turn)]
            inputs = [s for t in (turn, *later) for s in t.inputs]
            if all(s.at is not None for s in inputs):   # two messages' handlers can finish out of order
                inputs.sort(key=lambda s: s.at)
            now = self._now()
            db.execute("UPDATE turns SET status = 'running', started_at = ?, inputs = ? WHERE id = ?",
                       (now, _inputs(inputs), turn.id))
            db.executemany("UPDATE turns SET status = 'merged', merged_into = ?, finished_at = ? WHERE id = ?",
                           [(turn.id, now, t.id) for t in later])
        return replace(turn, status="running", inputs=inputs)

    def event(self, turn: str, span: str, phase: str, name: str = "") -> None:
        """One turn event: span `invoke_agent` (the turn), `chat` (an LLM call) or `execute_tool` (a tool call, `name`
        its tool); phase `start`, `end` or `error`. No prompt or answer text."""
        if span not in SPANS:
            raise ValueError(f"span must be one of {sorted(SPANS)}, not {span!r}")
        if phase not in PHASES:
            raise ValueError(f"phase must be one of {sorted(PHASES)}, not {phase!r}")
        with self._db() as db:
            db.execute("INSERT INTO turn_events (turn, span, phase, name, at) VALUES (?, ?, ?, ?, ?)",
                       (turn, span, phase, name, self._now()))

    def mark_side_effect(self, turn: str) -> None:
        """Called before a tool that changes something runs: after a restart this turn is not run again."""
        with self._db() as db:
            db.execute("UPDATE turns SET side_effects = side_effects + 1 WHERE id = ?", (turn,))

    def made(self, turn: str, ids: list[str], *, new: set[str] | None = None) -> None:
        """The records and drafts a running turn has made or changed so far (`new`: those it made): their cards go
        out after its answer, so a restart that cuts the turn off needs them to send those cards itself."""
        with self._db() as db:
            db.executemany("INSERT OR IGNORE INTO turn_records (turn, doc, made) VALUES (?, ?, ?)",
                           [(turn, i, int(i in (new or ()))) for i in ids])

    def made_in(self, job: str) -> list[str]:
        """The records and drafts the job's turns made (not those they only changed), oldest first."""
        with self._db() as db:
            rows = db.execute("SELECT r.doc FROM turn_records r JOIN turns t ON t.id = r.turn WHERE r.made = 1 AND "
                              "(t.job = ? OR (t.job = '' AND t.conversation = ?)) ORDER BY r.rowid",
                              (job, job)).fetchall()
        return list(dict.fromkeys(r[0] for r in rows))

    def records_of(self, turn: str) -> list[str]:
        with self._db() as db:
            return [r[0] for r in db.execute("SELECT doc FROM turn_records WHERE turn = ? ORDER BY rowid", (turn,))]

    def wrote_in(self, job: str) -> list[str]:
        """The records and drafts the job's turns made or changed."""
        with self._db() as db:
            return [r[0] for r in db.execute("SELECT DISTINCT r.doc FROM turn_records r JOIN turns t ON t.id = r.turn "
                                             "WHERE t.job = ? OR (t.job = '' AND t.conversation = ?)", (job, job))]

    def read(self, turn: str, names: list[str]) -> None:
        """The files a read tool returned text of to a running turn; at most TURN_READS_KEPT a turn."""
        with self._db() as db:
            db.executemany("INSERT OR IGNORE INTO turn_reads (turn, name) SELECT ?, ? WHERE "
                           "(SELECT COUNT(*) FROM turn_reads WHERE turn = ?) < ?",
                           [(turn, name, turn, TURN_READS_KEPT) for name in names])

    def read_in(self, job: str) -> tuple[list[str], bool]:
        """(the files the job's turns opened, oldest first, whether a turn may have opened more than were kept)."""
        with self._db() as db:
            rows = db.execute("SELECT r.turn, r.name FROM turn_reads r JOIN turns t ON t.id = r.turn WHERE "
                              "t.job = ? OR (t.job = '' AND t.conversation = ?) ORDER BY r.rowid", (job, job)).fetchall()
        full = max(Counter(turn for turn, _ in rows).values(), default=0) >= TURN_READS_KEPT
        return list(dict.fromkeys(name for _, name in rows)), full

    def mark_answering(self, turn: str) -> None:
        """Called before the turn's answer is stored and posted: after a restart it is not run again, so the person
        does not get the answer twice."""
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO turns_answering (turn) VALUES (?)", (turn,))

    def spend(self, turn: str, cost_usd: float) -> None:
        """What the running turn has cost so far, kept after each call: `finish` writes it once more at the end, and a
        restart that cuts the turn off leaves it here."""
        with self._db() as db:
            db.execute("UPDATE turns SET cost_usd = ? WHERE id = ? AND status = 'running'", (cost_usd, turn))

    def finish(self, turn: str, status: str, cost_usd: float | None, stop_reason: str = "") -> None:
        """End the turn. `stop_reason`: why a `failed` one stopped, one of STOP_CODES."""
        if status not in TERMINAL:
            raise ValueError(f"a turn finishes as one of {sorted(TERMINAL)}, not {status!r}")
        if stop_reason and (status != "failed" or stop_reason not in STOP_CODES):
            raise ValueError(f"not a stop reason of a {status} turn: {stop_reason!r}")
        with self._db() as db:
            db.execute("UPDATE turns SET status = ?, cost_usd = ?, stop_reason = ?, finished_at = ? WHERE id = ?",
                       (status, cost_usd, stop_reason, self._now(), turn))
            db.execute("DELETE FROM turns_answering WHERE turn = ?", (turn,))   # only `recover` reads it

    def recover(self) -> tuple[list[Turn], list[Turn]]:
        """After a restart: (running turns put back in the queue, running turns now `interrupted`). A turn goes back
        only when no tool with a side effect had run and its answer had not started going out, so nothing is done
        twice, and only below MAX_ATTEMPTS starts, so a turn that takes the bot down does not loop (and spend).
        What the cut run of a turn put back had cost moves to `cut_runs`: its next run counts its own."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = [_turn(r) for r in db.execute(f"SELECT {COLUMNS} FROM turns WHERE status = 'running' "
                                                 "ORDER BY rowid")]
            done_for = {t.id for t in rows if t.side_effects or db.execute(
                "SELECT EXISTS (SELECT 1 FROM turns_answering WHERE turn = ?) OR (SELECT COUNT(*) FROM turn_events "
                "WHERE turn = ? AND span = 'invoke_agent' AND phase = 'start') >= ?",
                (t.id, t.id, MAX_ATTEMPTS)).fetchone()[0]}
            requeued = [replace(t, status="queued") for t in rows if t.id not in done_for]
            interrupted = [replace(t, status="interrupted") for t in rows if t.id in done_for]
            db.executemany("INSERT INTO cut_runs (turn, cost_usd, at) VALUES (?, ?, ?)",
                           [(t.id, t.cost_usd, self._now()) for t in requeued if t.cost_usd is not None])
            db.executemany("UPDATE turns SET status = 'queued', started_at = NULL, cost_usd = NULL WHERE id = ?",
                           [(t.id,) for t in requeued])
            db.executemany("UPDATE turns SET status = 'interrupted', finished_at = ? WHERE id = ?",
                           [(self._now(), t.id) for t in interrupted])
            db.executemany("DELETE FROM turns_answering WHERE turn = ?", [(t.id,) for t in interrupted])
        return requeued, interrupted

    def active(self) -> int:
        """Turns queued or running."""
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM turns WHERE status IN ('queued', 'running')").fetchone()[0]

    def owner_of(self, conversation: str) -> str | None:
        """The staff member of the conversation's first turn."""
        with self._db() as db:
            row = db.execute("SELECT staff FROM turns WHERE conversation = ? ORDER BY rowid LIMIT 1",
                             (conversation,)).fetchone()
        return row[0] if row else None

    def job_of(self, conversation: str) -> str:
        """The job of the turns already in `conversation`; "" when none says."""
        with self._db() as db:
            row = db.execute("SELECT job FROM turns WHERE conversation = ? AND job <> '' ORDER BY rowid LIMIT 1",
                             (conversation,)).fetchone()
        return row[0] if row else ""

    def first_in(self, conversation: str) -> Turn | None:
        with self._db() as db:
            row = db.execute(f"SELECT {COLUMNS} FROM turns WHERE conversation = ? ORDER BY rowid LIMIT 1",
                             (conversation,)).fetchone()
        return _turn(row) if row else None

    def set_thread(self, conversation: str, thread: str) -> None:
        """A thread was opened on the message this conversation began with: its turns answer there from now on."""
        with self._db() as db:
            db.execute("UPDATE turns SET thread = ? WHERE conversation = ? AND thread IS NULL", (thread, conversation))

    def before(self, turn: Turn, since: dt.datetime, limit: int) -> list[str]:
        """The newest `limit` conversations a person began in the turn's channel since `since`, before this turn, and
        that have no thread of their own, oldest first; none when the turn is not the first of its own."""
        after = since.astimezone(dt.timezone.utc).isoformat(timespec="seconds")
        with self._db() as db:
            if db.execute("SELECT 1 FROM turns WHERE conversation = ? AND rowid < (SELECT rowid FROM turns WHERE id = ?)",
                          (turn.conversation, turn.id)).fetchone():
                return []
            rows = db.execute("SELECT conversation FROM turns WHERE channel = ? AND thread IS NULL AND created_at >= ? "
                              "AND source = 'person' AND rowid < (SELECT rowid FROM turns WHERE id = ?) GROUP BY conversation "
                              "ORDER BY MAX(rowid) DESC LIMIT ?", (turn.channel, after, turn.id, limit)).fetchall()
        return [c for (c,) in reversed(rows)]

    def outcome_of(self, turn: str) -> str:
        """The turn's status, or that of the turn it was merged into; "" when there is no such turn."""
        with self._db() as db:
            while row := db.execute("SELECT status, merged_into FROM turns WHERE id = ?", (turn,)).fetchone():
                if row[0] != "merged" or not row[1]:
                    return row[0]
                turn = row[1]
        return ""

    def done_asks(self, job: str, staff: str) -> list[Turn]:
        """The staff member's turns of the job that ended `done`, or with an empty answer, on what was asked of it
        (`ask`, `request`), oldest first."""
        with self._db() as db:
            rows = db.execute(f"SELECT {COLUMNS} FROM turns WHERE (job = ? OR (job = '' AND conversation = ?)) "
                              "AND staff = ? AND kind IN ('ask', 'request') AND (status = 'done' OR stop_reason = 'empty') "
                              "ORDER BY rowid",
                              (job, job, staff)).fetchall()
        return [_turn(r) for r in rows]

    def last_history(self, job: str, staff: str) -> str:
        """The history (`Turn.memory`, else its conversation) of the staff member's latest turn in the job outside
        discussions; "" when it has had none."""
        with self._db() as db:
            row = db.execute("SELECT memory, conversation FROM turns WHERE (job = ? OR (job = '' AND conversation = ?)) "
                             "AND staff = ? AND kind <> 'discuss' AND status NOT IN "
                             "('refused_budget', 'refused_cap', 'merged') ORDER BY rowid DESC LIMIT 1",
                             (job, job, staff)).fetchone()
        return (row[0] or row[1]) if row else ""

    def turns_under(self, ref: str, staff: str) -> list[tuple[str, str]]:
        """(id, status) of the staff member's turns with `ref`, oldest first."""
        with self._db() as db:
            return db.execute("SELECT id, status FROM turns WHERE ref = ? AND staff = ? ORDER BY rowid",
                              (ref, staff)).fetchall()

    def person_since(self, job: str, turn: str) -> bool:
        """Whether a person has written in the job since `turn` was queued; False when there is no such turn."""
        with self._db() as db:
            return db.execute("SELECT 1 FROM turns WHERE (job = ? OR (job = '' AND conversation = ?)) "
                              "AND source = 'person' AND rowid > (SELECT rowid FROM turns WHERE id = ?)",
                              (job, job, turn)).fetchone() is not None

    def first_said(self, job: str, requester: str) -> Said | None:
        """The first thing `requester` said in the job."""
        return next(iter(self.said_by(job, requester)), None)

    def said_by(self, job: str, requester: str) -> list[Said]:
        """What `requester` said in the job's turns, oldest turn first."""
        with self._db() as db:
            rows = db.execute("SELECT inputs FROM turns WHERE job = ? OR (job = '' AND conversation = ?) "
                              "ORDER BY rowid", (job, job)).fetchall()
        return [Said(**s) for (inputs,) in rows for s in json.loads(inputs)
                if s["kind"] == "person" and s["speaker"] == requester]

    def person_lines(self, job: str) -> list[str]:
        """What people said in the turns of the job."""
        with self._db() as db:
            rows = db.execute("SELECT inputs FROM turns WHERE job = ? OR (job = '' AND conversation = ?)",
                              (job, job)).fetchall()
        return [s["text"] for (inputs,) in rows for s in json.loads(inputs) if s["kind"] == "person"]

    def recent(self, channel: str, since: dt.datetime, limit: int) -> list[tuple[Turn, str]]:
        """The newest `limit` turns of a channel (or of one thread) asked or finished since `since`, oldest first,
        each with when. A merged turn is left out: its messages are in the turn that answered them."""
        after = since.astimezone(dt.timezone.utc).isoformat(timespec="seconds")
        with self._db() as db:
            rows = db.execute(f"SELECT {COLUMNS}, COALESCE(finished_at, created_at) FROM turns "
                              "WHERE (channel = ? OR thread = ?) AND status <> 'merged' "
                              "AND COALESCE(finished_at, created_at) >= ? ORDER BY rowid DESC LIMIT ?",
                              (channel, channel, after, limit)).fetchall()
        return [(_turn(r[:-1]), r[-1]) for r in reversed(rows)]

    # ------------------------------------------------------------------ cost

    def _spent(self, where: str, args: tuple) -> float:
        """Cost of the finished turns that ran (an unpriced one counts as TURN_COST_DEFAULT: unpriced is not free), and
        of the runs a restart cut off."""
        with self._db() as db:
            row = db.execute(f"SELECT SUM(COALESCE(cost_usd, ?)) FROM turns WHERE {_RAN_SQL} AND {where}",
                             (TURN_COST_DEFAULT, *args)).fetchone()
            cut = db.execute("SELECT SUM(cost) FROM (SELECT c.cost_usd AS cost, c.at AS finished_at, t.team, t.job, "
                             f"t.conversation FROM cut_runs c JOIN turns t ON t.id = c.turn) WHERE {where}",
                             args).fetchone()
        return float(row[0] or 0.0) + float(cut[0] or 0.0)

    def spent_today(self, team: str | None, day: dt.date, tz: dt.tzinfo) -> float:
        """What `team`'s turns (every team's when None) finished on `day` (in `tz`) cost."""
        start = dt.datetime.combine(day, dt.time(), tzinfo=tz)
        end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), tzinfo=tz)
        utc = [t.astimezone(dt.timezone.utc).isoformat(timespec="seconds") for t in (start, end)]
        where = "finished_at >= ? AND finished_at < ?"
        if team is None:
            return self._spent(where, tuple(utc))
        return self._spent("team = ? AND " + where, (team, *utc))

    def spent_in(self, job: str) -> float:
        """What the job's finished turns cost so far, in every thread."""
        return self._spent("(job = ? OR (job = '' AND conversation = ?))", (job, job))

    def est_turn_cost(self, staff: str) -> float:
        """The mean cost of the staff member's last EST_WINDOW finished turns (unpriced ones at TURN_COST_DEFAULT);
        TURN_COST_DEFAULT before its first. Turns that cost nothing (they failed before the first answer) are left
        out: an outage would bring the estimate to 0 and the budget check would let anything start."""
        with self._db() as db:
            costs = [TURN_COST_DEFAULT if c is None else c for (c,) in db.execute(
                f"SELECT cost_usd FROM turns WHERE staff = ? AND {_RAN_SQL} AND (cost_usd IS NULL OR cost_usd > 0) "
                "ORDER BY finished_at DESC, rowid DESC LIMIT ?", (staff, EST_WINDOW))]
        return sum(costs) / len(costs) if costs else TURN_COST_DEFAULT

    # ------------------------------------------------------------------ counters

    def failures(self, staff: str) -> int:
        with self._db() as db:
            row = db.execute("SELECT failures FROM staff_state WHERE staff = ?", (staff,)).fetchone()
        return row[0] if row else 0

    def set_failures(self, staff: str, n: int) -> None:
        with self._db() as db:
            db.execute("INSERT INTO staff_state (staff, failures) VALUES (?, ?) "
                       "ON CONFLICT(staff) DO UPDATE SET failures = excluded.failures", (staff, n))

    def person_said(self, job: str) -> None:
        """A person wrote: the staff-turn count starts again (without the turns a [계속] added) and a pause ends.
        The money a [계속] added stays: what the job has spent stays too."""
        with self._db() as db:
            db.execute("INSERT INTO conversation_state (conversation, staff_turns, paused, person_said) "
                       "VALUES (?, 0, '', 1) ON CONFLICT(conversation) DO UPDATE SET staff_turns = 0, paused = '', "
                       "person_said = person_said + 1", (job,))
            db.execute("UPDATE job_limits SET extra_turns = 0, stopped = 0 WHERE job = ?", (job,))

    def limits(self, job: str) -> tuple[int, float, bool]:
        """(staff turns, USD) a person added to the job's limits, and whether they stopped it."""
        with self._db() as db:
            row = db.execute("SELECT extra_turns, extra_usd, stopped FROM job_limits WHERE job = ?",
                             (job,)).fetchone()
        return (row[0], row[1], bool(row[2])) if row else (0, 0.0, False)

    def extend(self, job: str, turns: int, usd: float, *, once: Callable | None = None) -> None:
        """Raise the job's limits and end its pause. `once(db)` runs in the same transaction and says whether this
        is the first time: a second press, or a press again after a restart, adds nothing."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if once is not None and not once(db):
                return
            db.execute("INSERT INTO job_limits (job, extra_turns, extra_usd) VALUES (?, ?, ?) ON CONFLICT(job) DO "
                       "UPDATE SET extra_turns = extra_turns + excluded.extra_turns, "
                       "extra_usd = extra_usd + excluded.extra_usd, stopped = 0", (job, turns, usd))
            db.execute("UPDATE conversation_state SET paused = '' WHERE conversation = ?", (job,))

    def stop_job(self, job: str, *, once: Callable | None = None) -> None:
        """Run no more staff turns of the job: a person's [멈춤] (`once` as for `extend`)."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if once is not None and not once(db):
                return
            db.execute("INSERT INTO job_limits (job, stopped) VALUES (?, 1) "
                       "ON CONFLICT(job) DO UPDATE SET stopped = 1", (job,))
            db.execute("INSERT INTO conversation_state (conversation, staff_turns, paused) VALUES (?, 0, 'stopped') "
                       "ON CONFLICT(conversation) DO UPDATE SET paused = 'stopped'", (job,))

    def stopped(self, turn: str) -> bool:
        """Whether a person ended the job's work while this turn ran."""
        with self._db() as db:
            return db.execute("SELECT 1 FROM stopped_turns WHERE turn = ?", (turn,)).fetchone() is not None

    def staff_turns(self, job: str) -> int:
        """Staff-made turns of the job since a person last wrote, a refused one included."""
        with self._db() as db:
            row = db.execute("SELECT staff_turns FROM conversation_state WHERE conversation = ?", (job,)).fetchone()
        return row[0] if row else 0

    def paused_jobs(self, *reasons: str) -> list[tuple[str, str]]:
        """(job, reason) of the jobs paused for one of `reasons`."""
        with self._db() as db:
            return db.execute("SELECT conversation, paused FROM conversation_state WHERE paused IN "
                              f"({', '.join('?' * len(reasons))})", reasons).fetchall()

    def times_said(self, job: str) -> int:
        """How often a person has written in the job (`person_said`)."""
        with self._db() as db:
            row = db.execute("SELECT person_said FROM conversation_state WHERE conversation = ?", (job,)).fetchone()
        return row[0] if row else 0

    def person_queued(self, job: str) -> bool:
        """Whether a person's message of the job waits for its turn."""
        with self._db() as db:
            return db.execute("SELECT 1 FROM turns WHERE (job = ? OR (job = '' AND conversation = ?)) "
                              "AND source = 'person' AND status = 'queued'", (job, job)).fetchone() is not None

    def note(self, job: str, staff: str, text: str) -> bool:
        """Put a line of code's under the person's message of the job that waits for `staff`. False: none waits."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id, inputs FROM turns WHERE (job = ? OR (job = '' AND conversation = ?)) AND "
                             "staff = ? AND source = 'person' AND status = 'queued' ORDER BY rowid DESC LIMIT 1",
                             (job, job, staff)).fetchone()
            if row:
                inputs = [Said(**s) for s in json.loads(row[1])]
                line = Said("@봇", "code", "안내", text, at=inputs[-1].at)
                db.execute("UPDATE turns SET inputs = ? WHERE id = ?", (_inputs([*inputs, line]), row[0]))
        return row is not None

    def uncount_staff_turn(self, job: str) -> None:
        """A counted turn that a cap refused never ran: a [계속] gives all the turns it says."""
        with self._db() as db:
            db.execute("UPDATE conversation_state SET staff_turns = staff_turns - 1 "
                       "WHERE conversation = ? AND staff_turns > 0", (job,))

    def count_staff_turn(self, job: str) -> int:
        """Count one more staff-made turn; returns the count since a person last wrote."""
        with self._db() as db:
            db.execute("INSERT INTO conversation_state (conversation, staff_turns, paused) VALUES (?, 1, '') "
                       "ON CONFLICT(conversation) DO UPDATE SET staff_turns = staff_turns + 1", (job,))
            return db.execute("SELECT staff_turns FROM conversation_state WHERE conversation = ?",
                              (job,)).fetchone()[0]

    def pause(self, job: str, reason: str, team: str = "") -> None:
        """Run no more staff turns of the job until a person writes. `reason`: the NOTICES key that told the person;
        `team`: whose budget refused, for a job-budget pause."""
        if not reason:
            raise ValueError("a pause needs a reason")
        with self._db() as db:
            db.execute("INSERT INTO conversation_state (conversation, staff_turns, paused, capped_by) "
                       "VALUES (?, 0, ?, ?) ON CONFLICT(conversation) DO UPDATE SET paused = excluded.paused, "
                       "capped_by = excluded.capped_by", (job, reason, team))

    def capped_by(self, job: str) -> str:
        """The team whose job budget paused the job, "" when none says."""
        with self._db() as db:
            row = db.execute("SELECT capped_by FROM conversation_state WHERE conversation = ?", (job,)).fetchone()
        return row[0] if row else ""

    def paused(self, job: str) -> str:
        """The pause reason, "" when the job is not paused."""
        with self._db() as db:
            row = db.execute("SELECT paused FROM conversation_state WHERE conversation = ?",
                             (job,)).fetchone()
        return row[0] if row else ""


class Dispatcher:
    """Worker threads that run queued turns under the caps. Every worker waits on one condition, notified when a
    turn is submitted and when one ends; claims happen under its lock (and in one SQLite transaction)."""

    def __init__(self, queue: TurnQueue, run: Callable[[Turn], None], org: Callable[[], Org],
                 refuse: Callable[[Turn, str], None], tz: Callable[[], dt.tzinfo], workers: int = 4):
        self.queue = queue
        self.run = run
        self.org = org
        self.refuse = refuse
        # the cards of what an interrupted turn had already saved; team_flow wires it
        self.recovered: Callable[[Turn, list[str]], None] = lambda turn, ids: None
        # queues what follows from the turns that ended (bot/collab.py); called after each turn and at start
        self.settle: Callable[[], None] = lambda: None
        # the job budget refused this turn: True when the job has a project, whose cap card follows (reports.py)
        self.capped: Callable[[Turn], bool] = lambda turn: False
        # whether a cap card with [계속] follows the turn cap's notice (reports.py)
        self.cards_turn_cap: Callable[[Turn], bool] = lambda turn: False
        # why a person's turn must not start: they left, or are no longer an owner (bot/collab.py); "" when it may
        self.barred: Callable[[Turn], str] = lambda turn: ""
        self._closing: set[str] = set()   # ids in `_running` whose turn has ended: they count against no budget
        self.tz = tz
        self.workers = workers
        self._cond = threading.Condition()
        self._running: dict[str, Turn] = {}
        self._threads: list[threading.Thread] = []
        self._start_lock = threading.Lock()   # one start at a time; held while it recovers
        self._started = False                 # set once workers run: a second recover would rerun their turns
        self._stopping = False

    def submit(self, turn: Turn) -> str | None:
        """Queue `turn`; its id, or None when it was refused (the person is told once)."""
        over = 0
        with self._cond:
            turn = replace(turn, id=turn.id or turn_id(), status="queued", job=turn.job_id)
            if turn.source == "person":
                self.queue.person_said(turn.job)
                self.queue.set_failures(turn.staff, 0)   # a person answered: the staff member starts fresh
            if turn.source == "staff" and self.queue.paused(turn.job):
                turn.status = "refused_cap"   # the pause already told the person
            elif turn.source == "staff" and (self.queue.count_staff_turn(turn.job)
                                             > (limit := MAX_TURNS_WITHOUT_PERSON + self.queue.limits(turn.job)[0])):
                self.queue.uncount_staff_turn(turn.job)
                self.queue.pause(turn.job, "turn_cap")
                turn.status, over = "refused_cap", limit
            self.queue.enqueue(turn)
            self._cond.notify_all()
        if turn.status == "queued":
            return turn.id
        if over:
            self._tell(turn, self._turn_cap_notice(turn, over))
        return None

    def _turn_cap_notice(self, turn: Turn, limit: int) -> str:
        """One instruction: the card's button when a card follows, else writing in the thread."""
        try:
            card = self.cards_turn_cap(turn)
        except Exception:   # the person is told all the same
            log.exception("turn %s: could not tell whether a cap card follows", turn.id)
            card = False
        return NOTICES["turn_cap_card" if card else "turn_cap"].format(n=limit)

    def _tell_interrupted(self, turn: Turn) -> None:
        try:
            ids = self.queue.records_of(turn.id)
            if turn.kind == "discuss":   # it writes nothing and goes on by itself: nobody has to ask again
                self._tell(turn, NOTICES["interrupted_discuss"])
                return
            handed = (turn.kind in ("assign", "request") and not self.queue.paused(turn.job_id)
                      and not self.queue.stopped(turn.id))
            key = "interrupted_handoff" if handed else "interrupted"
            self._tell(turn, NOTICES[f"{key}_saved"].format(ids=", ".join(ids)) if ids else NOTICES[key])
            if ids:
                self.recovered(turn, ids)
        except Exception:   # the workers still start
            log.exception("turn %s: could not report what it had saved", turn.id)

    def start(self) -> None:
        """Recover the turns a restart cut off, tell the people whose turn was interrupted, start the workers.
        Once workers run, later calls do nothing (Discord's on_ready comes again after a reconnect). When recovery
        fails nothing starts and the error is logged; the next call tries again."""
        with self._start_lock:
            if self._started or self._stopping:
                return
            try:
                requeued, interrupted = self.queue.recover()
            except Exception:
                log.exception("turn queue: recovery failed, no turn runs until start succeeds")
                return
            if requeued or interrupted:
                log.info("turn queue: %d turns queued again, %d interrupted after a restart", len(requeued),
                         len(interrupted))
            for turn in interrupted:
                self._tell_interrupted(turn)
            self._settle()
            for i in range(self.workers):
                thread = threading.Thread(target=self._work, daemon=True, name=f"aljal-turn-{i}")
                try:
                    thread.start()
                except RuntimeError:   # no more threads: run with the ones that started
                    log.exception("turn queue: started %d of %d workers", i, self.workers)
                    break
                with self._cond:
                    self._threads.append(thread)
                self._started = True   # a worker may claim now: never recover again

    def stop(self, timeout: float = 10) -> None:
        """Let the running turns end and stop the workers; queued turns stay for the next start."""
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
            threads = list(self._threads)
        deadline = time.monotonic() + timeout
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        if alive := [t.name for t in threads if t.is_alive()]:
            log.warning("turn workers still running after %ss: %s", timeout, ", ".join(alive))

    def wait_idle(self, timeout: float = 10) -> bool:
        """True once no turn is queued or running (within `timeout` seconds)."""
        with self._cond:
            return self._cond.wait_for(lambda: not self._running and not self.queue.active(), timeout)

    # ------------------------------------------------------------------ workers

    def _work(self) -> None:
        while True:
            with self._cond:
                claimed = None
                while not self._stopping and claimed is None:
                    retry = None
                    try:
                        claimed = self._claim()
                    except Exception:  # a db error must not end the worker, nor strand a queued turn
                        log.exception("claiming a turn failed")
                        retry = CLAIM_RETRY
                    if claimed is None:
                        self._cond.wait(retry)
                if claimed is None:
                    return
            turn, busy = claimed
            try:
                self._handle(turn, busy)
                with self._cond:
                    self._closing.add(turn.id)
                self._settle()   # before it leaves `_running`, so wait_idle sees what follows
            finally:
                with self._cond:
                    self._running.pop(turn.id, None)
                    self._closing.discard(turn.id)
                    self._cond.notify_all()

    def _settle(self) -> None:
        try:
            self.settle()
        except Exception:  # the next turn that ends tries again
            log.exception("queueing what follows from a finished turn failed")

    def _claim(self) -> tuple[Turn, tuple[int, int, int]] | None:
        """(turn, (running turns of its team, of its job, of all teams), each besides it) under the lock."""
        running = [t for t in self._running.values() if t.id not in self._closing]
        busy_teams = Counter(t.team for t in running)
        turn = self.queue.claim({t.staff for t in self._running.values()}, dict(busy_teams))
        if turn is None:
            return None
        in_job = sum(t.job_id == turn.job_id for t in running)
        self._running[turn.id] = turn
        return turn, (busy_teams[turn.team], in_job, len(running))

    def _handle(self, turn: Turn, busy: tuple[int, int, int]) -> None:
        started = False   # the runner tells the person about its own errors; before it, nobody else would
        try:
            if self.queue.stopped(turn.id):   # claimed just as a person stopped it, or queued again by a restart
                self.queue.finish(turn.id, "refused_cap", None)
                return
            if turn.source == "staff" and self.queue.paused(turn.job_id):
                self.queue.finish(turn.id, "refused_cap", None)   # paused while it waited; already told
                return
            if turn.kind == "result" and turn.staff not in self.org().staff:
                self.queue.finish(turn.id, "refused_cap", None)   # `settle` tells the person why, with the answers
                return
            if notice := self.barred(turn):
                self.queue.finish(turn.id, "refused_cap", None)
                self._tell(turn, notice)
                return
            if notice := self._over_budget(turn, *busy):
                # a speaking turn the job's budget stopped is given again after [계속], like one the turn cap refused
                again = turn.kind == "discuss" and self.queue.paused(turn.job_id) == "job_budget"
                self.queue.finish(turn.id, "refused_cap" if again else "refused_budget", None)
                self._tell(turn, notice)
                return
            started = True
            self.run(turn)
        except Exception:  # a failed turn must not end the worker
            log.exception("turn %s of %s failed", turn.id, turn.staff)
            if not started:
                self._tell(turn, NOTICES["error"])
        finally:
            self._close(turn)

    def _close(self, turn: Turn) -> None:
        """A turn its runner left `running` (it raised, or forgot `finish`) ends as `failed`, so a restart does not
        run it again."""
        try:
            got = self.queue.get(turn.id)
            if got and got.status == "running":
                log.warning("turn %s of %s ended without finish; marked failed", turn.id, turn.staff)
                self.queue.finish(turn.id, "failed", got.cost_usd, "code_error")
        except Exception:
            log.exception("closing turn %s failed", turn.id)

    def _over_budget(self, turn: Turn, team_running: int, job_running: int, running: int) -> str:
        """The refusal notice when what is left of a budget is below the estimated cost of this turn and of the other
        turns running against it (the team's and the company's day budget, the job's budget); "" when the
        turn may start."""
        org = self.org()
        team = org.teams.get(turn.team)
        if team is None:   # the team left aljal.toml: the runner finds no staff member and fails the turn
            return ""
        est = self.queue.est_turn_cost(turn.staff)
        tz = self.tz()
        today = dt.datetime.now(tz).date()
        spent = self.queue.spent_today(team.name, today, tz)
        if team.budget_usd_per_day - spent < est * (team_running + 1):
            kind = "budget_day_small" if team.budget_usd_per_day < est else "budget_day"
            return NOTICES[kind].format(team=team.name, budget=team.budget_usd_per_day, spent=spent)
        spent = self.queue.spent_today(None, today, tz)
        if org.budget_usd_per_day - spent < est * (running + 1):
            kind = "budget_company_small" if org.budget_usd_per_day < est else "budget_company"
            return NOTICES[kind].format(budget=org.budget_usd_per_day, spent=spent)
        spent = self.queue.spent_in(turn.job_id)
        budget = team.budget_usd_per_project + self.queue.limits(turn.job_id)[1]
        if budget - spent < est * (job_running + 1):
            return self._job_capped(turn, budget, spent, small=budget < est)
        return ""

    def _job_capped(self, turn: Turn, budget: float, spent: float, small: bool) -> str:
        """The notice of a turn the job's budget refused. With a project, the cap card follows, and a staff turn
        also pauses the job so that what waits is kept for [계속]."""
        card = False
        try:
            card = self.capped(turn)
            if card and turn.source == "staff":
                self.queue.uncount_staff_turn(turn.job_id)
                self.queue.pause(turn.job_id, "job_budget", turn.team)
        except Exception:   # the person is told all the same
            log.exception("turn %s: could not keep the cap report", turn.id)
        kind = "budget_conversation_card" if card else "budget_conversation_small" if small else "budget_conversation"
        return NOTICES[kind].format(budget=budget, spent=spent)

    def _tell(self, turn: Turn, text: str) -> None:
        """`refuse`, outside the lock (it posts to the messenger); a failed post is logged, never raised."""
        try:
            self.refuse(turn, text)
        except Exception:
            log.exception("telling the person about turn %s failed", turn.id)
