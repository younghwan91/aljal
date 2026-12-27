"""Conversation text leaves the bot's state dbs KEEP_DAYS after it is finished.

Every state db in `.aljal/` is swept, also one of a messenger or a team mode that is switched off now
(`sweep`; scheduler.py runs it at start and daily). The records (records/, git) are not touched.

What is finished:
- a job (the conversation a person asked in, with everything handed on from it) with no queued or running turn, no
  open hand-off, request or discussion, no result nobody has read, no work its project record still has to get, no
  report still to post, no 결정 필요 nobody has answered (a lead's report, `ask_team`'s to the sponsor, or a
  discussion that did not end in 합의: answered
  once a person writes in the job after it), no pause that waits for a person and no card a person can still press.
  A project a person set `done` or `dropped` ends the job's pause, question and cap card; one in `review` has a card
  to press;
- a staff member's memory of a conversation, once every job that used the conversation is finished;
- an offer, preview, proposal or routine that is no longer open; a meeting's triage card with no open item;
- a DM exchange, a day after it was answered (dm_context.KEEP_SECONDS).

The 30 days count from when it finished, which the rows keep only for a DM exchange and for a job that ended with
its last turn. A card, a job with a project and a stopped job keep no time of their end: they count from the first
sweep that sees them finished (`retention_marks`), so what was closed just before the first sweep is not blanked at
once. A thing a sweep saw open counts from that sweep at the earliest.

Rows that reports count stay (scripts/team_report.py reads turns, job_projects, person_asks, team_asks): their text
columns are blanked (BLANKED). Rows that are only text go (DELETED). KEPT lists every other table and why its text
columns are no conversation text; a test fails on a table or column that is in none of the three.

Deleted text is overwritten (`secure_delete`, statedb.py), and each sweep ends with VACUUM, for what was deleted
before, and a truncated write-ahead log.
"""
from __future__ import annotations

import datetime as dt
import logging
import threading
from collections import defaultdict
from pathlib import Path
from typing import Callable

from .dm_context import KEEP_SECONDS
from .statedb import StateDB

log = logging.getLogger(__name__)

KEEP_DAYS = 30
DAY = 86400.0
CLOSED_PROJECT = ("done", "dropped")
DECIDE = "결정 필요"   # reports.DECIDE and collab.DECIDE, without loading the team
AGREED = "합의"   # discussion.AGREED: any other conclusion asks the sponsor
NOT_READ = ("queued", "running", "refused_budget", "refused_cap", "interrupted")   # a result turn (collab.NOT_GIVEN)

# table -> {column that holds text: what it is set to}
BLANKED: dict[str, dict[str, str]] = {
    "turns": {"inputs": "[]"},                                     # what people and staff said
    "handoffs": dict.fromkeys(("task", "deliver", "materials", "bounds", "answer", "reason"), ""),
    "discussions": dict.fromkeys(("question", "needed", "text"), ""),
    "discussion_lines": {"text": ""},
    "reports": {"cells": "{}"},                                    # a lead's report (a cap row holds only numbers)
    "proactive_offers": {"text": ""},                              # the channel message offered to be recorded
    "thread_previews": {"items": "[]"},                            # the tasks read out of a thread
    "memory_proposals": {"entries": "[]"},                         # notes waiting on a card
    "routines": {"text": ""},
    "triage_items": dict.fromkeys(("title", "detail", "quote", "volunteer", "due_text"), ""),   # from a transcript
}
DELETED = ("staff_turns", "staff_pins", "staff_summaries", "thread_lines", "thread_heard",   # staff memory
           "job_words", "dm_exchanges",
           "turn_reads")   # file names, which people choose; only the report of an open job uses them
# table -> the text columns that stay: ids, names, codes, times and addresses, nothing anybody wrote in a conversation
KEPT: dict[str, str] = {
    "turns": "id staff team conversation channel thread source requester requester_user status merged_into "
             "created_at started_at finished_at job kind memory ref stop_reason",
    "turn_events": "turn span phase name at",                      # names of tools
    "turns_answering": "turn",
    "turn_records": "turn doc",                                    # record ids and draft paths
    "stopped_turns": "turn",
    "cut_runs": "turn at",
    "staff_state": "staff",
    "conversation_state": "conversation paused capped_by",
    "job_limits": "job",
    "handoffs": "job kind from_turn from_staff to_staff back state turn outcome outputs result thread",
    "job_threads": "job team channel thread",
    "forwarded": "channel thread",
    "person_asks": "job kind person at answered_at ref",
    "team_asks": "job from_team to_team kind at",
    "dropped_projects": "prj",
    "discussions": "job from_turn requester requester_user chair channel thread back back_channel back_thread "
                   "speakers state outcome",
    "discussion_lines": "turn staff",
    "job_projects": "job prj from_turn",
    "project_work": "key job",
    "earlier_projects": "prj job",
    "reports": "job prj kind turn capkey state answer",
    "proactive_offers": "channel message author mentions thread reply_to conversation kinds card_channel "
                        "card_message state",
    "thread_previews": "asker channel conversation thread reply_to card_channel card_message state at",
    "memory_proposals": "handle kind state at team",
    "routines": "handle channel kind time state at activated_at",
    "triage_meetings": "meeting uploader channel message",
    "triage_items": "meeting owner due state task",
    "person_settings": "handle key value at",                      # saved preferences: codes and times
    "setting_proposals": "handle key value state at",              # the same
    "calendars": "handle url at",                                  # a connection the person keeps until they remove it
    "home_messages": "handle channel message at",
    "staff_web_reads": "staff conversation at",
    "sent": "key at",                                              # which reminder went out
    "cards": "doc_id channel ts at",
    "photo_waits": "user doc_id at",
    "open_work": "platform key kind user channel reply_to docs ref run at",   # ids and codes, gone when the work ends
    "naverworks_cards": "key channel message kind origin",
    "telegram_callbacks": "token action value at",                 # button values: record ids
    "telegram_prompts": "chat message user card action value at",  # the same, for the open questions
    "teams_conversations": "id service_url tenant_id kind at",
    "teams_users": "user conversation service_url tenant_id at",
    "teams_cards": "conversation value message at",
    "retention_marks": "key",
    "dev_jobs": "id task repo user channel message thread state",   # work started from a task card
}

_LOCK = threading.Lock()   # one sweep at a time: several messengers share these files (hub.py)


def sweep(folder: Path, now: dt.datetime, project_status: Callable[[str], str]) -> int:
    """Remove finished text from every state db in `folder`; the number of rows changed. `project_status` gives a
    project record's status. A db that fails is logged and tried again the next day."""
    total = 0
    with _LOCK:
        for path in sorted(Path(folder).glob("state*.db")):
            try:
                total += Retention(path).forget(now.timestamp(), project_status)
            except Exception:
                log.exception("could not remove old conversation text from %s", path.name)
    return total


class Retention(StateDB):
    TABLES = ("CREATE TABLE IF NOT EXISTS retention_marks (key TEXT PRIMARY KEY, at REAL NOT NULL)",)

    def forget(self, now: float, project_status: Callable[[str], str]) -> int:
        with self._db() as db:
            prjs = {r["prj"] for table in ("job_projects", "reports") for r in _rows(db, table, "prj")}
        status = {}   # the records are read outside the write lock
        for prj in prjs:
            try:
                status[prj] = project_status(prj)
            except Exception:
                log.exception("could not read %s; its job's text stays", prj)
                status[prj] = "review"
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")   # nothing is queued or opened between the look and the removal
            changed = _Sweep(db, now, status).run()
        with self._db() as db:
            db.execute("VACUUM")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return changed


def _rows(db, table: str, *columns: str) -> list[dict]:
    """The rows of `table` with `rowid` and those of `columns` it has: none when the db has no such table, and a db
    from before a column was added lacks it."""
    have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    columns = [c for c in columns if c in have]
    if not columns:
        return []
    return [dict(zip(("rowid", *columns), r))
            for r in db.execute(f"SELECT rowid, {', '.join(columns)} FROM {table}")]


def _epoch(value) -> float:
    """A stored time (epoch seconds or ISO) as epoch seconds; 0 when there is none."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return dt.datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return 0.0


class _Sweep:
    """One pass over one db, inside its write transaction. `status`: project id -> its record's status."""

    def __init__(self, db, now: float, status: dict[str, str]):
        self.db, self.now, self.status = db, now, status
        self.old = now - KEEP_DAYS * DAY
        self.marks = dict(db.execute("SELECT key, at FROM retention_marks").fetchall())
        self.open_marks: set[str] = set()
        self.changed = 0

    def gone(self, key: str, holds: bool, at: float = 0.0, *, timed: bool = False) -> bool:
        """Whether `key` finished KEEP_DAYS ago. `holds`: it is open; `at`: its newest time, 0 when it keeps none;
        `timed`: `at` is when it finished. Else its end counts from the first sweep that saw it finished."""
        if holds:
            self.open_marks.add(key)
            self.mark(key, self.now + DAY)   # it may close any time before the next sweep
            return False
        if not (timed and at) and key not in self.marks:
            self.mark(key, self.now)
            return False
        return max(at, self.marks.get(key, 0.0)) < self.old

    def mark(self, key: str, at: float) -> None:
        self.db.execute("INSERT OR REPLACE INTO retention_marks (key, at) VALUES (?, ?)", (key, at))

    def blank(self, table: str, rowids: list[int]) -> None:
        have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
        values = {c: v for c, v in BLANKED[table].items() if c in have}
        if not rowids or not values:
            return
        assign = ", ".join(f"{c} = ?" for c in values)
        differs = " OR ".join(f"{c} <> ?" for c in values)
        self.changed += self.db.executemany(f"UPDATE {table} SET {assign} WHERE rowid = ? AND ({differs})",
                                            [(*values.values(), i, *values.values()) for i in rowids]).rowcount

    def delete(self, table: str, rowids: list[int]) -> None:
        if rowids:
            self.changed += self.db.executemany(f"DELETE FROM {table} WHERE rowid = ?",
                                                [(i,) for i in rowids]).rowcount

    def run(self) -> int:
        self.team()
        self.cards()
        self.delete("dm_exchanges", [r["rowid"] for r in _rows(self.db, "dm_exchanges", "at")
                                     if r["at"] < self.now - KEEP_SECONDS])
        for key, at in self.marks.items():
            if at < self.old and key not in self.open_marks:
                self.db.execute("DELETE FROM retention_marks WHERE key = ? AND at < ?", (key, self.old))
        return self.changed

    # ------------------------------------------------------------------ the team: jobs and staff memory

    def team(self) -> None:
        db = self.db
        at: dict[str, float] = defaultdict(float)        # job -> its newest time; its keys are all jobs seen
        open_: set[str] = set()
        jobs_of: dict[str, set[str]] = defaultdict(set)  # conversation or history key -> jobs that use it

        def seen(job: str, holds: bool = False, when: float = 0.0, *conversations) -> None:
            at[job] = max(at[job], when)
            if holds:
                open_.add(job)
            for key in conversations:
                if key:
                    jobs_of[key].add(job)

        status = {r["job"]: self.status.get(r["prj"], "") for r in _rows(db, "job_projects", "job", "prj")}
        closed = {job for job, state in status.items() if state in CLOSED_PROJECT}
        turns = _rows(db, "turns", "id", "job", "conversation", "memory", "source", "status", "merged_into",
                      "created_at", "started_at", "finished_at")
        by_id = {t["id"]: t for t in turns}

        def outcome(tid: str) -> str:
            while (turn := by_id.get(tid)) is not None:
                if turn["status"] != "merged" or not turn.get("merged_into"):
                    return turn["status"]
                tid = turn["merged_into"]
            return ""

        for t in turns:
            job = t.get("job") or t["conversation"]
            when = max(_epoch(t.get(c)) for c in ("created_at", "started_at", "finished_at"))
            seen(job, t["status"] in ("queued", "running"), when, t["conversation"], t.get("memory"))
        written: dict[str, float] = defaultdict(float)   # job -> when a person last wrote in it with a turn
        for t in turns:
            if t.get("source") == "person":
                job = t.get("job") or t["conversation"]
                written[job] = max(written[job], _epoch(t.get("created_at")))
        answered = [a for a in _rows(db, "person_asks", "job", "kind", "at", "answered_at", "ref") if a["answered_at"]]

        def unanswered(job: str, turn: str, is_its_ask: Callable[[dict], bool]) -> bool:
            """Whether nobody has written in `job` since `turn` asked a person there. A message that opens a
            discussion makes no turn: then the ask's own row says it was answered."""
            asked = by_id.get(turn) or {}
            return (written[job] <= _epoch(asked.get("finished_at"))
                    and not any(a["job"] == job and is_its_ask(a) for a in answered))

        handoffs = _rows(db, "handoffs", "job", "kind", "from_turn", "back", "thread", "state", "result")
        for h in handoffs:
            holds = h["state"] != "delivered" or outcome(h.get("result") or "") in NOT_READ
            if h.get("kind") == "decision" and h["job"] not in closed:   # `delivered` from the start: nothing runs
                since = _epoch((by_id.get(h["from_turn"]) or {}).get("created_at"))
                holds = holds or unanswered(h["job"], h["from_turn"],
                                            lambda a: a["kind"] == "sponsor" and _epoch(a["at"]) >= since)
            seen(h["job"], holds, 0.0, h.get("back"), h.get("thread"))
        discussions = _rows(db, "discussions", "id", "job", "back", "thread", "state", "outcome", "from_turn")
        spoken = _rows(db, "discussion_lines", "discussion", "turn")
        for d in discussions:
            holds = d["state"] != "closed"
            if not holds and d.get("outcome") not in ("", AGREED) and d["job"] not in closed:   # it asked the sponsor
                turns_of = [line["turn"] for line in spoken if line["discussion"] == d["id"]] or [d.get("from_turn")]
                last = max(turns_of, key=lambda tid: _epoch((by_id.get(tid) or {}).get("finished_at")))
                since = _epoch((by_id.get(last) or {}).get("created_at"))
                holds = unanswered(d["job"], last, lambda a: _epoch(a["at"]) >= since)
            seen(d["job"], holds, 0.0, d["back"], d["thread"])
        for r in _rows(db, "job_threads", "job", "thread"):
            seen(r["job"], False, 0.0, r["thread"])
        words = _rows(db, "job_words", "job")
        for r in words:
            seen(r["job"])
        for r in _rows(db, "person_asks", "job", "at", "answered_at"):
            seen(r["job"], False, max(_epoch(r["at"]), _epoch(r["answered_at"])))
        stopped = set()
        for r in _rows(db, "conversation_state", "conversation", "paused"):
            if r["paused"] == "stopped":
                stopped.add(r["conversation"])
            elif r["paused"] and r["conversation"] not in closed:
                seen(r["conversation"], True)
        for r in _rows(db, "project_work", "job", "closed"):
            if not r["closed"]:
                seen(r["job"], True)
        reports = _rows(db, "reports", "id", "job", "prj", "kind", "turn", "state", "answer")
        for r in reports:   # one still to post, or a cap card or question nobody has answered
            if r["answer"] or self.status.get(r["prj"], "") in CLOSED_PROJECT:
                seen(r["job"])
                continue
            seen(r["job"], r["state"] in ("new", "sending") or r["kind"] == "cap" or (
                r["kind"] == DECIDE and unanswered(r["job"], r.get("turn") or "",
                                                   lambda a: str(a["ref"]).startswith(f"R{r['id']}:"))))
        for job, state in status.items():
            if state == "review":
                seen(job, True)

        done = {job for job, when in list(at.items())   # a project and a [멈춤] keep no time of the end they made
                if self.gone(f"job:{job}", job in open_, when, timed=job not in status and job not in stopped)}
        self.blank("turns", [t["rowid"] for t in turns if (t.get("job") or t["conversation"]) in done])
        self.blank("handoffs", [h["rowid"] for h in handoffs if h["job"] in done])
        self.delete("job_words", [r["rowid"] for r in words if r["job"] in done])
        ended = {t["id"] for t in turns if (t.get("job") or t["conversation"]) in done}
        self.delete("turn_reads", [r["rowid"] for r in _rows(db, "turn_reads", "turn") if r["turn"] in ended])
        closing = [d for d in discussions if d["job"] in done]
        self.blank("discussions", [d["rowid"] for d in closing])
        ids = {d["id"] for d in closing}
        self.blank("discussion_lines", [r["rowid"] for r in _rows(db, "discussion_lines", "discussion")
                                        if r["discussion"] in ids])
        self.blank("reports", [r["rowid"] for r in reports if r["job"] in done and r["kind"] != "cap"])
        self.memory(at, open_, done, jobs_of)

    def memory(self, at: dict[str, float], open_: set[str], done: set[str], jobs_of: dict[str, set[str]]) -> None:
        rows: dict[str, list[tuple[str, int]]] = defaultdict(list)   # conversation -> (table, rowid)
        newest: dict[str, float] = defaultdict(float)
        for table in ("staff_turns", "staff_pins", "staff_summaries", "thread_lines", "thread_heard"):
            for r in _rows(self.db, table, "conversation", "at"):
                rows[r["conversation"]].append((table, r["rowid"]))
                newest[r["conversation"]] = max(newest[r["conversation"]], _epoch(r.get("at")))
        gone: dict[str, list[int]] = defaultdict(list)
        for key, found in rows.items():
            jobs = jobs_of.get(key, set()) | ({key} if key in at else set())
            when = max([newest[key], *(at[j] for j in jobs)])
            if self.gone(f"conversation:{key}", bool(jobs & open_), when, timed=True) and jobs <= done:
                for table, rowid in found:
                    gone[table].append(rowid)
        for table, rowids in gone.items():
            self.delete(table, rowids)

    # ------------------------------------------------------------------ cards outside the team

    def cards(self) -> None:
        for table, still_open in (("proactive_offers", ("open",)), ("thread_previews", ("open", "fixing")),
                                  ("memory_proposals", ("open",)), ("routines", ("proposed", "active"))):
            self.blank(table, [r["rowid"] for r in _rows(self.db, table, "state")
                               if self.gone(f"{table}:{r['rowid']}", r["state"] in still_open)])
        meetings: dict[str, list[dict]] = defaultdict(list)
        for r in _rows(self.db, "triage_items", "meeting", "state"):
            meetings[r["meeting"]].append(r)
        for meeting, items in meetings.items():
            if self.gone(f"triage:{meeting}", any(i["state"] == "open" for i in items)):
                self.blank("triage_items", [i["rowid"] for i in items])
