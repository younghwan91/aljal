"""The lead's report to the person, and the buttons a person answers it with (spec §5, §6).

`report` (the lead's tool, bot/collab_tools.py) only checks and keeps a row. `settle`, run at the end of
`Collab.settle()`, posts it once the turn that made it has ended: a line under the project's 보고, the seven cells in
the person's thread under the lead, the bot's card with the buttons, a link in the work thread. A `완료` report sets
the project `review`; only an owner's [승인] sets `done` (`Buttons`).

Refused while something is unread or unfinished, and a `완료` one while a work line is unchecked, validate.py fails or
`done` names something that does not exist, so a lead cannot call work finished while it is not.

A `완료` report opens with the person's words, and its card counts the files staff opened: both are written by code.
The count is on the card because the bot posts it: the report goes out under the lead's name, like anything a lead says.

A job that hit the turn cap or its budget gets a 상한 도달 report code writes from the project, with [계속] [멈춤]:
one per cap. `settle` finds it from the paused job, so a restart between the pause and the row loses nothing.

A row is marked `sending` before anything is posted. One found so was cut off: it is not posted again (the person is
told what to do), so there are never two reports or two cap cards. A post that fails sends the card to the owner's DM,
and when that fails too the row is tried again after the next turn.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from . import cards, textguard
from . import dispatcher as limits
from .collab import ANSWERED, NOT_GIVEN, STATES, quoted, retried
from .discussion import KIND as DISCUSS
from .projects import FILE_PATH, FINAL, ProjectError, work_lines
from .projects import _content as section_lines   # a section's lines, without hidden comments
from .statedb import StateDB

if TYPE_CHECKING:
    from .actions import Actions
    from .collab import Collab
    from .dispatcher import Turn
    from .messenger import Card, Click
    from .staff import Staff

log = logging.getLogger(__name__)

DONE, DECIDE, CAP = "완료", "결정 필요", "상한 도달"
KINDS = (DONE, DECIDE)                              # what the tool takes; 상한 도달 is code's
SIGNALS = ("순조", "위험", "막힘")
YES, NO = "예", "아니오"
NONE = "없음"
CELLS = (("kind", "종류: 완료 또는 결정 필요"), ("status", "상태 신호: 순조, 위험 or 막힘"), ("done", "한 일·산출물"),
         ("not_done", "하지 않은 것"), ("next", "다음"), ("risks", "막힌 것·위험"))
ASKS = (("question", "사람에게 묻는 것"), ("options", "선택지 2개 이상, a list"), ("recommend", "추천"),
        ("reversible", "되돌릴 수 있는지: 예 또는 아니오"), ("needed_by", "언제까지: YYYY-MM-DD"))
CELL_CHARS = 600
LINE_CHARS = 200            # a report's words on its 보고 line
CARD_TEXT = 80              # a work line's text on a card: the lists must fit Discord's 4,096 characters
CARD_LINES = 10             # work lines listed per heading on a card
MAX_OPTIONS = 5
REQUEST_CHARS = 300         # the person's words above a 완료 report; the project holds more of them
REQUEST_LINES = 6
READS_SHOWN = 3             # opened files named on a card, and cited ones nobody opened
NAME_CHARS = 60
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
NAMES = "|".join(name for name, _ in (*CELLS, *ASKS))
OPENS = re.compile(rf'<parameter name="(\w+)">|<({NAMES})>')
TAG = re.compile(rf"</?parameter\b|</?(?:{NAMES}|invoke)>")
BY_CAP = (STATES["refused_cap"], STATES["refused_budget"])   # why a line was closed: the cap kept it from starting

FAILED = ("{prj} 보고를 올리지 못했어요. records/projects/{prj}.md를 확인한 뒤 이 스레드에 '다시 보고해 줘'라고 말씀해 "
          "주세요.")
CUT_OFF = ("{prj} 보고를 올리는 중에 봇이 다시 시작됐어요. 보고나 버튼 카드가 보이지 않으면 이 스레드에 한마디 남겨 "
           "주세요.")
STOPPED = ("a person stopped this work while you were answering, so it is not reported. Do not call report again: end "
           "your turn.")
WROTE = "{prj} 완료 보고는 그 뒤에 새로 쓰신 글이 있어서 올리지 않았어요. "
WROTE_READ = "팀장이 그 글부터 읽어요."
WROTE_ASK = "보고가 필요하면 이 스레드에 '다시 보고해 줘'라고 말씀해 주세요."
WROTE_LEAD = ("방금 낸 {prj} 완료 보고는 사람이 그 뒤에 쓴 글(위)이 있어서 올라가지 않았어요. 그 글을 먼저 처리하고, 보고가 "
              "그대로 맞으면 report를 다시 부르세요.")
GREW = "{prj} 완료 보고는 그 사이에 할 일이 더 생겨서 올리지 않았어요."


@dataclass(frozen=True)
class Row:
    id: int
    job: str
    prj: str
    kind: str           # 완료 | 결정 필요 | 상한 도달
    turn: str           # the lead's turn that made it ("" for a cap)
    cells: dict
    web: bool
    capkey: str         # which cap: one card for each
    persons: int        # how often a person had written in the job when the row was made
    state: str          # new | sending | sent | unsure (cut off while being sent)
    said: bool          # the seven cells are posted
    answer: str         # "" | continued | stopped | superseded


COLUMNS = "id, job, prj, kind, turn, cells, web, capkey, persons, state, said, answer"


def _row(values) -> Row:
    values = list(values)
    values[5], values[6], values[10] = json.loads(values[5]), bool(values[6]), bool(values[10])
    return Row(*values)


def _cell(value) -> str:
    return textguard.visible(str(value or "")).strip()


def _given(value) -> bool:
    return bool(value) and value.rstrip(".。 ") != NONE


def _unmerged(args: dict) -> dict:
    """`args` with the cells a model wrote inside another one as cells of their own. Haiku often closes a cell in its
    text and goes on with the next as tags (`…</done>\\n<parameter name="next">…`), and sends the same again when told.
    A text that cannot be split for sure keeps its tags, which `_cells` refuses."""
    out = dict(args)
    for name, value in args.items():
        if not isinstance(value, str) or not TAG.search(value):
            continue
        head, *rest = OPENS.split(value)   # head, then for each cell: its name in one of two groups, its text
        parts = [(name, head), *((a or b, text) for a, b, text in zip(*[iter(rest)] * 3))]
        found = {n: re.sub(rf"\s*(?:</(?:{n}|parameter)>\s*(?:</invoke>\s*)?)?$", "", text) for n, text in parts}
        own = {n: _cell(args.get(n)) for n in found if n != name}
        if (len(found) == len(parts) and set(found) <= set(NAMES.split("|")) and not any(map(TAG.search, found.values()))
                and all(given in ("", _cell(found[n])) for n, given in own.items())):
            out.update(found)
    return out


def _options(value) -> list[str]:
    """The choices: a list, also as its JSON text, or one string with a choice on each line."""
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    items = value.split("\n") if isinstance(value, str) else value if isinstance(value, list) else []
    return list(dict.fromkeys(x for v in items if _given(x := _cell(v))))[:MAX_OPTIONS]


def _under(value: str) -> str:
    """A cell in the report's list: its later lines are indented, so none reads as a line code wrote."""
    return value.replace("\n", "\n  ")


def _shown_names(names: list[str]) -> str:
    """The first of `names`, each on one line in a code span (people and staff choose file names)."""
    def one(name: str) -> str:
        name = " ".join(textguard.redact(name).replace("`", "").split())
        return f"`{name if len(name) <= NAME_CHARS else name[:NAME_CHARS] + '…'}`"
    more = f" 외 {len(names) - READS_SHOWN}개" if len(names) > READS_SHOWN else ""
    return ", ".join(map(one, names[:READS_SHOWN])) + more


def _is_date(value: str) -> bool:
    if not DATE.fullmatch(value):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


class Reports(StateDB):
    TABLES = (
        "CREATE TABLE IF NOT EXISTS reports (id INTEGER PRIMARY KEY, job TEXT NOT NULL, prj TEXT NOT NULL, "
        "kind TEXT NOT NULL, turn TEXT NOT NULL DEFAULT '', cells TEXT NOT NULL DEFAULT '{}', "
        "web INTEGER NOT NULL DEFAULT 0, capkey TEXT NOT NULL DEFAULT '', persons INTEGER NOT NULL DEFAULT 0, "
        "state TEXT NOT NULL DEFAULT 'new', said INTEGER NOT NULL DEFAULT 0, answer TEXT NOT NULL DEFAULT '')",
        "CREATE INDEX IF NOT EXISTS reports_job ON reports (job)",
    )

    def __init__(self, path, collab: Collab):
        super().__init__(path)
        self.collab = collab
        self._lock = threading.RLock()   # one writer of a cap row: never two for one cap

    @property
    def store(self):
        return self.collab.desk.sec.store

    # ------------------------------------------------------------------ reading

    def _rows(self, where: str, args: tuple = ()) -> list[Row]:
        with self._db() as db:
            rows = db.execute(f"SELECT {COLUMNS} FROM reports WHERE {where} ORDER BY id", args).fetchall()
        return [_row(r) for r in rows]

    def get(self, rid: int) -> Row | None:
        found = self._rows("id = ?", (rid,))
        return found[0] if found else None

    def filed_in(self, turn: str) -> bool:
        """Whether this turn has made a report: it hands out no more work."""
        return bool(turn) and bool(self._rows("turn = ?", (turn,)))

    def _update(self, rid: int, **fields) -> None:
        with self._db() as db:
            db.execute(f"UPDATE reports SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                       (*fields.values(), rid))

    def claim(self, rid: int, answer: str) -> Callable:
        """For `TurnQueue.extend` and `stop_job`: take the cap's answer in their transaction, once."""
        return lambda db: db.execute("UPDATE reports SET answer = ? WHERE id = ? AND answer = ''",
                                     (answer, rid)).rowcount == 1

    @staticmethod
    def stopped(db, job: str) -> None:
        """A person's stop, in its transaction: an open cap card counts as answered with [멈춤], and a report
        not posted yet is not posted."""
        db.execute("UPDATE reports SET answer = 'stopped' WHERE job = ? AND kind = ? AND answer = ''", (job, CAP))
        db.execute("UPDATE reports SET answer = 'superseded' WHERE job = ? AND state = 'new' AND answer = ''", (job,))

    def progress(self, member: Staff, turn: Turn) -> str:
        """The line under a lead's reply while the work it leads is not reported: how many work lines are checked."""
        try:
            if not member.is_lead or turn.kind == DISCUSS or self.filed_in(turn.id):
                return ""
            prj = self.collab.projects.of_job(turn.job_id)
            loaded = self.store.read(prj) if prj else None
            if not loaded or loaded[0].get("status") != "active" or loaded[0].get("lead") != member.handle:
                return ""
            boxes = [x.box for x in work_lines(loaded[1])]
            total = len(boxes) - boxes.count('-')
            if total == 0:
                return ""
            return f"프로젝트 {prj} · 작업 줄 {boxes.count('x')}/{total} 체크"
        except Exception:   # the reply goes out without it
            log.warning("turn %s: could not count the work lines", turn.id, exc_info=True)
            return ""

    # ------------------------------------------------------------------ the tool

    def file(self, turn: Turn, member: Staff, args: dict, web: bool) -> str:
        """Check a lead's report and keep it for `settle`; the project's id. Raises ProjectError with what to do."""
        job, projects = turn.job_id, self.collab.projects
        prj = projects.of_job(job)
        if not prj:
            raise ProjectError("this work has no project record (one opens at its first hand-off or discussion), so "
                               "there is nothing to report. Answer the person in your reply instead.")
        self.collab._record(job)   # the lines of what has ended are written before they are counted
        loaded = self.store.read(prj)
        if not loaded or loaded[0].get("status") in FINAL:
            raise ProjectError("a person closed this project, so nothing is reported in it. Say it in your reply "
                               "instead.")
        doc, body = loaded
        if doc.get("lead") != member.handle:
            lead = self.collab.org().staff.get(doc.get("lead"))
            raise ProjectError(f"only {lead.name if lead else doc.get('lead')}, who leads this work, reports it. Say "
                               "it in your reply instead.")
        if self.collab.queue.stopped(turn.id):
            raise ProjectError(STOPPED)
        if self.filed_in(turn.id):
            raise ProjectError("you already reported this work in this turn. Do not report again: end your turn.")
        with self.collab._lock:   # `settle` queues a result turn before it marks what that turn got
            waiting = self._waiting(job)
        if waiting:
            raise ProjectError(waiting)
        persons = self.collab.queue.times_said(job)
        if self.collab.queue.person_queued(job):
            raise ProjectError("the person has written again in this work and you have not read it. Do not call report "
                               "again now: end your turn. Their message comes to you next; report after it if it is "
                               "still right.")
        if names := self.collab.named_in(turn, member):
            who = ", ".join(self.collab.org().staff[h].name for h in names)
            raise ProjectError(f"the person asked for {who} by name and their words are not handed over yet. Call "
                               "assign (or end your turn and the bot hands them over), and report after the result.")
        kind, cells = self._cells(args)
        cells = self._scrubbed(member, cells)
        if kind == DONE:
            self._finished(job, member, body, cells)
            cells["reads"] = self._reads(job, prj, body, cells["done"])   # as of now: a later press shows the same
        with self._db() as db:   # an earlier report that never went out is replaced by this one
            db.execute("BEGIN IMMEDIATE")
            # again, with the insert: the checks above take long enough for a person to stop the work meanwhile
            if db.execute("SELECT 1 FROM stopped_turns WHERE turn = ?", (turn.id,)).fetchone():
                raise ProjectError(STOPPED)
            db.execute("UPDATE reports SET answer = 'superseded' WHERE job = ? AND kind <> ? AND state = 'new' AND "
                       "answer = ''", (job, CAP))
            db.execute("INSERT INTO reports (job, prj, kind, turn, cells, web, persons) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (job, prj, kind, turn.id, json.dumps(cells, ensure_ascii=False), int(web), persons))
        return prj

    def _waiting(self, job: str) -> str:
        """Why the lead cannot report yet: something it has not been given the end of; "" when nothing."""
        unread = ("queued", *NOT_GIVEN)   # a result is `delivered` once its turn is queued, not once it is read
        open_ = [h for h in self.collab._where("job = ? AND (state IN ('new', 'running', 'done') OR "
                                               "(state = 'delivered' AND result <> ''))", (job,))
                 if h.state != "delivered" or self.collab.queue.outcome_of(h.result) in unread]
        staff = self.collab.org().staff
        names = dict.fromkeys(staff[h.to_staff].name if h.to_staff in staff else h.to_staff
                              for h in open_ if h.kind in ("assign", "request"))
        if names:
            return (f"{', '.join(names)}: not finished, or you have not had the result yet. Do not call report again "
                    "now: end your turn. The results come to you as a message; report after them.")
        if open_ or self.collab.discussions.unfinished(job):
            return ("a discussion in this work is not concluded, or you have not had its conclusion. Do not call "
                    "report again now: end your turn; report after it.")
        return ""

    def _cells(self, args: dict) -> tuple[str, dict]:
        """(kind, the other cells), or the refusal that names every cell still to be filled."""
        args = _unmerged(args)
        if merged := [name for name, _ in (*CELLS, *ASKS) if TAG.search(str(args.get(name) or ""))]:
            raise ProjectError(f"not reported. The text of {', '.join(merged)} holds tags such as </done> or <parameter "
                               "name=...>, so other cells ended up inside it. Call report again: each cell is its own "
                               "argument, in plain words without tags.")
        cells = {name: _cell(args.get(name)) for name, _ in (*CELLS, *ASKS) if name != "options"}
        cells["options"] = _options(args.get("options"))
        kind = cells.pop("kind")
        bad = {"kind"} if kind not in KINDS else set()
        if cells["status"] not in SIGNALS:
            bad.add("status")
        bad |= {name for name in ("done", "not_done", "next", "risks") if not cells[name]}
        if kind == DECIDE:
            bad |= {name for name in ("question", "recommend") if not _given(cells[name])}
            if len(cells["options"]) < 2:
                bad.add("options")
            if cells["reversible"] not in (YES, NO):
                bad.add("reversible")
            if not _is_date(cells["needed_by"]):
                bad.add("needed_by")
        if bad:
            missing = ", ".join(f"{name} ({label})" for name, label in (*CELLS, *ASKS) if name in bad)
            raise ProjectError(f"not reported. Call report again with every cell filled; missing: {missing}. Write "
                               "없음 in done, not_done, next or risks when there is nothing.")
        if kind == DONE:
            if _given(cells["question"]):
                raise ProjectError("a 완료 report asks the person nothing. Call report again with question=없음, or with "
                                   "kind=결정 필요 (and options, recommend, reversible, needed_by).")
            cells.update(question=NONE, options=[], recommend="", reversible="", needed_by="")
        return kind, cells

    def _scrubbed(self, member: Staff, cells: dict) -> dict:
        """The cells as they may leave the team: no team-note lines, no secrets, not endless."""
        def clean(name: str, text: str) -> str:
            if not text:
                return text
            text = textguard.redact(self.collab.scrub(member.team.name, text))
            if self.collab.nothing_left(text):
                raise ProjectError(f"{name} is only team-note lines, which cannot leave your team. Call report again "
                                   "in your own words, without the team note.")
            return text if len(text) <= CELL_CHARS else text[:CELL_CHARS].rstrip() + " …"
        return {k: [clean(k, x) for x in v] if isinstance(v, list) else clean(k, v) for k, v in cells.items()}

    def _finished(self, job: str, member: Staff, body: str, cells: dict) -> None:
        """What a 완료 report needs, all of it checked here."""
        lines = work_lines(body)
        if unchecked := [(n, x) for n, x in enumerate(lines, 1) if x.box == " "]:
            done = {f"H{h.id}" for h in self.collab._where("job = ? AND outcome IN ('done', ?)", (job, ANSWERED))}
            staff = self.collab.org().staff
            how = []
            for n, x in unchecked:
                who = staff.get(x.who)
                if x.who == member.handle or (who is not None and who.team.name == member.team.name):
                    evidence = x.mark if x.mark in done else "a record id or drafts/ path made in this work"
                    how.append(f"line {n} ({x.who}): board_check(line={n}, evidence={evidence})")
                elif x.mark in done:   # another team's, finished: the lead of the work may check it with that number
                    how.append(f"line {n} ({x.who}): board_check(line={n}, evidence={x.mark})")
                else:
                    how.append(f"line {n} ({x.who}): not yours to check, put it to the person with kind=결정 필요")
            raise ProjectError(f"not finished: {len(unchecked)} work line(s) are not checked. {'; '.join(how)}. Check "
                               "only what is really done, then call report again. If something is not done, do not "
                               "report 완료: hand it out again or report kind=결정 필요.")
        if self.collab.projects.behind(job):
            raise ProjectError("the project record could not be brought up to date, so this cannot be reported as 완료. "
                               "Do not call report again: tell the person in your reply.")
        if errors := self.store.check_all():
            first = "; ".join(f"{self.store.rel(p)}: {e[0]}" for p, e in list(errors.items())[:3])
            raise ProjectError(f"validate.py fails, so this cannot be reported as 완료: {first}. Fix what you made "
                               "with update_record and call report again; if it is not yours, tell the person.")
        if missing := self.collab.projects.missing(cells["done"]):
            raise ProjectError(f"done names what does not exist: {', '.join(missing)}. Call report again with only "
                               "ids and paths that exist.")

    def _reads(self, job: str, prj: str, body: str, done: str) -> str:
        """The card's line on what the job's staff opened, and what `done` cites that nobody opened, made or changed.
        A clue for the person, so it refuses nothing: "" when it cannot be told."""
        try:
            queue, ids = self.collab.queue, self.collab.projects._id_regex()

            def named(name: str) -> str:   # a record by its id, however it was named
                name = textguard.visible(name)
                stem = name.rsplit("/", 1)[-1].removesuffix(".md")
                return stem if name.startswith("records/") and ids.fullmatch(stem) else name
            opened, full = queue.read_in(job)
            opened = list(dict.fromkeys(map(named, opened)))
            line = f"직원이 열거나 검색해 본 자료 {len(opened)}개{' 이상' if full else ''}"
            line += (f": {_shown_names(opened)}" if opened else "") + ". 내용을 확인했다는 뜻은 아니에요."
            if full:   # what is missing from the list may have been opened
                return line
            # code gives every turn its project, and writes a discussion's decision into it
            known = {*opened, *map(named, queue.wrote_in(job)), prj, *ids.findall("\n".join(section_lines(body, "결정")))}
            cited = [*FILE_PATH.findall(done), *ids.findall(FILE_PATH.sub(" ", done))]
            missing = [x for x in dict.fromkeys(map(named, cited)) if x not in known]
            return line + (f" 보고에 적혔지만 열지 않은 자료: {_shown_names(missing)}" if missing else "")
        except Exception:
            log.warning("job %s: could not tell what its staff opened", job, exc_info=True)
            return ""

    # ------------------------------------------------------------------ caps

    def capped(self, turn: Turn) -> bool:
        """The job budget refused this turn: keep the cap's report when the job has a project."""
        return self._cap(turn.job_id, "job_budget", turn.team)

    def cards_turn_cap(self, turn: Turn) -> bool:
        """Whether the turn cap this turn hit gets a card: the job has a project a person has not closed."""
        return bool(self._live(turn.job_id))

    def _live(self, job: str) -> str:
        """The job's project a person has not closed, else ""."""
        prj = self.collab.projects.of_job(job)
        loaded = self.store.read(prj) if prj else None
        return prj if loaded and loaded[0].get("status") not in FINAL else ""

    def _cap(self, job: str, reason: str, team: str = "") -> bool:
        """A row for this cap of the job, once. False when there is no project to report from."""
        if not (prj := self._live(job)):
            return False
        queue = self.collab.queue
        turns, usd, _ = queue.limits(job)
        persons = queue.times_said(job)
        key = f"turns:{persons}:{turns}" if reason == "turn_cap" else f"usd:{usd:g}"
        cells = {}
        if reason == "job_budget":   # which budget refused: teams of one job can have different ones
            named = self.collab.org().teams.get(team)
            if named is not None:
                cells = {"team": named.name, "limit": named.budget_usd_per_project + usd}
        with self._lock:
            found = self._rows("job = ? AND prj = ? AND capkey = ?", (job, prj, key))
            if last := found[-1] if found else None:
                if last.answer == "" and last.state == "unsure" and persons > last.persons:
                    self._update(last.id, state="new", persons=persons)   # asked again: its card may be lost
                    return True
                if last.answer != "superseded" and not (last.answer == "stopped" and persons > last.persons):
                    return True
            with self._db() as db:
                db.execute("UPDATE reports SET answer = 'superseded' WHERE job = ? AND kind = ? AND answer = ''",
                           (job, CAP))
                db.execute("INSERT INTO reports (job, prj, kind, cells, capkey, persons, web) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (job, prj, CAP, json.dumps(cells, ensure_ascii=False), key, persons,
                            int(self.collab.projects.web(job))))
        return True

    # ------------------------------------------------------------------ posting

    def settle(self) -> None:
        for job, reason in self.collab.queue.paused_jobs("turn_cap", "job_budget"):
            try:
                self._cap(job, reason, self.collab.queue.capped_by(job) if reason == "job_budget" else "")
            except Exception:
                log.exception("job %s: could not keep its cap report", job)
        for row in self._rows("state IN ('new', 'sending') AND answer = ''"):
            try:
                self._post(row)
            except Exception:   # the others still go on
                log.exception("job %s: could not post the report of %s", row.job, row.prj)

    def _post(self, row: Row) -> None:
        if row.turn and (turn := self.collab.queue.get(row.turn)) and turn.status not in limits.TERMINAL:
            return
        loaded = self.store.read(row.prj)
        if not loaded:
            self._update(row.id, state="sent", answer="superseded")
            self._tell(row, FAILED.format(prj=row.prj))
            return
        if loaded[0].get("status") in FINAL:
            self._update(row.id, answer="superseded")
            return
        if row.state == "sending":   # cut off while being sent: it may be there, so it is not sent again
            self._tell(row, CUT_OFF.format(prj=row.prj))
            self._update(row.id, state="unsure")
            return
        if row.kind == DONE and (self._waiting(row.job) or any(x.box == " " for x in work_lines(loaded[1]))):
            self._update(row.id, state="sent", answer="superseded")
            self._tell(row, GREW.format(prj=row.prj))
            return
        queue = self.collab.queue
        if row.kind == DONE and (queue.times_said(row.job) > row.persons or queue.person_queued(row.job)):
            self._update(row.id, state="sent", answer="superseded")
            reads = queue.note(row.job, loaded[0].get("lead"), WROTE_LEAD.format(prj=row.prj))
            self._tell(row, WROTE.format(prj=row.prj) + (WROTE_READ if reads else WROTE_ASK))
            return
        if not self._write(row, *loaded) and row.kind != CAP:
            self._update(row.id, state="sent", answer="superseded")
            self._tell(row, FAILED.format(prj=row.prj))
            return
        self._send(row, *self.store.read(row.prj))

    def _write(self, row: Row, doc: dict, body: str) -> bool:
        """The line under 보고, and the status the report leaves the project in."""
        if row.kind == CAP:
            signal, what, status = "막힘", self._reason(row, doc), ""
        else:
            signal, what = row.cells["status"], row.cells["done"]
            status = "review" if row.kind == DONE else "active"
        line = (f"{row.kind} · {signal} ({self._facts(row, doc, body)}) — {' '.join(what.split())[:LINE_CHARS]} "
                f"({doc.get('lead')})")
        try:
            return self.collab.projects.report(row.prj, line, f"aljal R{row.id}", status, row.web)
        except ProjectError:
            return False

    def _facts(self, row: Row, doc: dict, body: str) -> str:
        """What code adds to 상태 신호."""
        queue, team = self.collab.queue, self._team(row, doc)
        turns, usd, _ = queue.limits(row.job)
        budget = (team.budget_usd_per_project if team else float(doc.get("appetite_usd") or 0)) + usd
        limit = limits.MAX_TURNS_WITHOUT_PERSON + turns
        left = len(self._left(row, body))
        asked = len(self.collab._where("job = ? AND kind = 'request' AND state IN ('new', 'running', 'done')",
                                       (row.job,)))
        return (f"예산 ${queue.spent_in(row.job):.2f}/${budget:.2f} · 직원 차례 {min(queue.staff_turns(row.job), limit)}"
                f"/{limit} · 남은 작업 줄 {left} · 열린 팀 간 요청 {asked}")

    def _reader(self, doc: dict) -> str:
        """Who the project's report is for: its owner, or who reads for them once they have left."""
        return self.collab.desk.reader(doc.get("owner") or "", doc.get("team") or "")

    @staticmethod
    def _left(row: Row, body: str) -> list:
        """The open work lines; for a cap also those it kept from starting."""
        return [x for x in work_lines(body) if x.box == " " or (row.kind == CAP and x.box == "-" and x.why in BY_CAP)]

    def _reason(self, row: Row, doc: dict) -> str:
        if row.capkey.startswith("turns:"):
            turns = limits.MAX_TURNS_WITHOUT_PERSON + int(row.capkey.rsplit(":", 1)[1])
            return f"사람 메시지 없이 직원 차례가 {turns}번 이어졌어요."
        if "limit" in row.cells:
            return f"이 일의 {row.cells['team']}팀 예산 ${row.cells['limit']:.2f}을 다 썼어요."
        team = self.collab.org().teams.get(doc.get("team"))
        budget = (team.budget_usd_per_project if team else 0) + float(row.capkey.removeprefix("usd:"))
        return f"이 일의 예산 ${budget:.2f}을 다 썼어요."

    def _team(self, row: Row, doc: dict):
        """The team whose budget a report speaks of: the one that refused for a budget cap, else the project's."""
        return self.collab.org().teams.get(row.cells.get("team") or doc.get("team"))

    def more_usd(self, row: Row, doc: dict) -> float:
        """What [계속] adds to the job's budget: the team's job budget again, on top of what is already spent past the
        limit, so what was refused fits."""
        team = self._team(row, doc)
        if team is None:
            return 0.0
        limit = team.budget_usd_per_project + self.collab.queue.limits(row.job)[1]
        return max(self.collab.queue.spent_in(row.job) - limit, 0.0) + team.budget_usd_per_project

    def reads_of(self, prj: str) -> str:
        """The line on opened files of the project's last posted 완료 report."""
        rows = self._rows("prj = ? AND kind = ? AND state <> 'new' AND answer = ''", (prj, DONE))
        return rows[-1].cells.get("reads", "") if rows else ""

    def lines(self, body: str, reads: str = "") -> list[str]:
        """The work lines on a report's card, with staff names, and `reads` (`_reads`) above the lists: what a long
        card loses is its end."""
        lines = work_lines(body)
        counted = [x for x in lines if x.box != "-"]
        out = [f"작업 줄 {sum(x.box == 'x' for x in counted)}/{len(counted)} 체크"]
        out += [*self._listed("남은 작업 줄", [x for x in lines if x.box == " "]),
                *self._listed("닫은 작업 줄", [x for x in lines if x.box == "-"], why=True)]
        out = [self.collab.desk.named(x) for x in out]
        return [out[0], *([reads] if reads else []), *out[1:]]

    @staticmethod
    def _listed(head: str, lines: list, why: bool = False) -> list[str]:
        if not lines:
            return []
        shown = [f"• {x.text if len(x.text) <= CARD_TEXT else x.text[:CARD_TEXT].rstrip() + ' …'} ({x.who})"
                 + (f" — {x.why}" if why else "") for x in lines[:CARD_LINES]]
        more = [f"• 외 {len(lines) - CARD_LINES}줄"] if len(lines) > CARD_LINES else []
        return [f"{head} ({len(lines)})", *shown, *more]

    def _cap_card(self, row: Row, doc: dict, body: str, more: float | None = None) -> Card:
        """`more`: what [계속] added, for the card a press closes (the limits have moved since)."""
        more = self.more_usd(row, doc) if more is None else more
        done = [x for x in work_lines(body) if x.box == "x"]
        left = self._left(row, body)
        lines = [f"종류: {CAP}", f"상태 신호: 막힘 — {self._facts(row, doc, body)}", f"막힌 것: {self._reason(row, doc)}",
                 f"계속할까요? [계속]은 차례 {limits.MAX_TURNS_WITHOUT_PERSON}번과 ${more:.2f}을 더해요. [멈춤]은 "
                 "기다리던 일을 접어요(새 메시지를 쓰면 새 일로 시작해요). 답이 없으면 멈춘 채로 둬요.",
                 # above the lists: what a long card loses is its end
                 *(self._listed("끝낸 작업 줄", done) or ["끝낸 작업 줄 (0)"]),
                 *(self._listed("남은 작업 줄", left) or ["남은 작업 줄 (0)"])]
        return cards.cap_card(doc, body, [self.collab.desk.named(x) for x in lines], row.id)

    def _request(self, prj: str, body: str) -> list[str]:
        """The person's words from the project's 요청, quoted and cut; they ping nobody a second time."""
        words = "\n".join(x.removeprefix(">").strip() for x in section_lines(body, "요청")).replace("```", "")
        handle = self.collab.desk.sec.people.handle_for
        words = re.sub(r"<@!?(\d+)>", lambda m: handle(m[1]) or "@(알 수 없음)", words).strip()
        shown = "\n".join(words.split("\n")[:REQUEST_LINES])[:REQUEST_CHARS].rstrip()
        return quoted(shown + (f" … (줄임. 전체는 {prj}의 요청에 있어요)" if shown != words else ""))

    def _text(self, row: Row, doc: dict, body: str, where: str = "이 스레드") -> str:
        """The seven cells as the person reads them, mentioning them once, a 완료 report's under the person's words;
        `where`: where to answer a 결정 필요."""
        c = {k: [_under(x) for x in v] if isinstance(v, list) else _under(v) for k, v in row.cells.items()}
        lines = [f"{self.collab.desk.mention(self._reader(doc))} **{row.prj} 보고 · {row.kind}**",
                 *(self._request(row.prj, body) if row.kind == DONE else []),
                 f"- 상태 신호: {c['status']} — {self._facts(row, doc, body)}", f"- 한 일·산출물: {c['done']}",
                 f"- 하지 않은 것: {c['not_done']}", f"- 다음: {c['next']}", f"- 막힌 것·위험: {c['risks']}",
                 f"- 사람에게 묻는 것: {c['question']}"]
        if row.kind == DECIDE:
            options = "  ".join(f"{n}) {x}" for n, x in enumerate(c["options"], 1))
            lines += [f"  선택지: {options}", f"  추천: {c['recommend']}", f"  되돌릴 수 있나: {c['reversible']}",
                      f"  언제까지: {c['needed_by']}", f"{where}에 답해 주세요."]
        return "\n".join(lines)

    def home(self, job: str, doc: dict) -> tuple[str, str | None, str]:
        """(channel, thread, conversation) where the person asked for the job."""
        if first := self.collab.queue.first_in(job):
            return first.channel, first.thread, job
        if found := self.collab.discussions.in_job(job):
            return found[0].back_channel, found[0].back_thread, found[0].back
        channel, thread = self.collab.desk.work_thread(job, self.collab.org().teams[doc.get("team")])
        return channel, thread, thread or job

    def _send(self, row: Row, doc: dict, body: str) -> None:
        desk, sec = self.collab.desk, self.collab.desk.sec
        lead = self.collab.org().staff.get(doc.get("lead"))
        owner = self._reader(doc)
        channel, thread, conversation = self.home(row.job, doc)
        self._update(row.id, state="sending")
        link = f"<#{thread or channel}>"   # a DM is not the thread: it says where to answer
        text, card = "", None
        if row.kind == CAP:
            card = self._cap_card(row, doc, body)
        else:
            text = self._text(row, doc, body)
            if row.kind == DONE:
                card = cards.report_card(doc, body, self.lines(body, row.cells.get("reads", "")))
        said, dmed = row.said or not text, False
        sent = []   # which cards and DMs reached the owner (scripts/team_report.py counts them)
        if not said and lead is not None:
            try:
                retried(lambda: desk.post_to(lead, channel, thread, text))
                said = True
                self._update(row.id, said=1)
            except Exception:
                log.warning("report %s: cannot post it in the person's thread", row.prj, exc_info=True)
        carded = card is None
        if card is not None:
            try:
                reply_to = None if thread else limits.asked_message(conversation)
                retried(lambda: sec.messenger.post(thread or channel, card, reply_to))
                carded = True
                sent.append("card")
            except Exception:
                log.warning("report %s: cannot post its card; sending it to %s", row.prj, owner, exc_info=True)
                if carded := self._dm(owner, card):
                    dmed = True
                    sent.append("card")
        dm_text = self._text(row, doc, body, link) if text else ""
        if not said and self._dm(owner, dm_text):   # the only copy of the cells the person gets
            said = dmed = True
            sent.append("text")
        if not (said and carded):
            self._asked(row, owner, sent)   # what did arrive is with the person already
            self._update(row.id, state="new")   # tried again after the next turn
            return
        self._posted(row)
        if row.kind == CAP and not dmed:
            where = f" <#{thread}>" if thread else ""
            if self._dm(owner, f"{row.prj} {doc.get('title', '')}: {self._reason(row, doc)} 카드에서 [계속]이나 [멈춤]을 "
                              f"골라 주세요.{where}"):
                sent.append("dm")
        elif row.kind == DECIDE and not dmed:
            if self._dm(owner, dm_text):
                sent.append("text")
        self._asked(row, owner, sent or ["post"])   # neither a card nor a DM: the post that mentions them
        self._link(row, doc, lead, channel, thread)

    def _asked(self, row: Row, owner: str, sent: list[str]) -> None:
        """One count for each of this report's cards and DMs: one sent again by a later try is the same ask."""
        for what in sent:
            self.collab.person_asked(row.job, "cap" if row.kind == CAP else "report", owner, ref=f"R{row.id}:{what}")

    def _posted(self, row: Row) -> None:
        self._update(row.id, state="sent")

    def _link(self, row: Row, doc: dict, lead: Staff | None, channel: str, thread: str | None) -> None:
        """A line in the team's work thread that points at the report."""
        work = self.collab.thread_of(row.job, doc.get("team"))
        if lead is None or not thread or work is None or work == (channel, thread):
            return
        try:
            self.collab.desk.post_to(lead, *work, f"{row.prj} 보고를 올렸어요. <#{thread}>")
        except Exception:
            log.warning("report %s: could not leave a link in the work thread", row.prj, exc_info=True)

    def _dm(self, handle: str, content) -> bool:
        """A direct message (text or a card); False when it could not be sent."""
        sec = self.collab.desk.sec
        try:
            if not (user := sec.people.user_for(handle)):
                return False
            if isinstance(content, str):
                self.collab.desk.dm(handle, content)
            else:
                sec.messenger.send_dm(user, content)
            return True
        except Exception:
            log.warning("could not DM %s", handle, exc_info=True)
            return False

    def _tell(self, row: Row, text: str) -> None:
        """A notice about the report where the person asked, else in a DM."""
        loaded = self.store.read(row.prj)
        doc = loaded[0] if loaded else {}
        turn = self.collab.queue.get(row.turn) if row.turn else self.collab.queue.first_in(row.job)
        owner = self._reader(doc) or (turn.requester if turn else "")
        try:
            channel, thread, conversation = self.home(row.job, doc)
            user = self.collab.desk.sec.people.user_for(owner)
            retried(lambda: self.collab.desk.notice(channel, thread, conversation, user, text))
        except Exception:
            log.warning("report %s: could not say what happened to it", row.prj, exc_info=True)
            self._dm(owner, text)


class Buttons:
    """[승인] [수정 요청] under a 완료 report and [계속] [멈춤] on a cap card: owners only, and the only way a
    project becomes `done`. `Actions.on_click` holds the project's lock around each."""

    def __init__(self, actions: Actions, collab: Collab):
        self.actions = actions
        self.collab = collab

    def clicks(self) -> dict:
        return {cards.PROJECT_APPROVE: self.approve, cards.PROJECT_CHANGES: self.changes,
                cards.JOB_CONTINUE: self.go_on, cards.JOB_STOP: self.stop}

    def after(self, action_id: str, value: str, outcome: str) -> None:
        """Outside the project's lock (`settle` takes it itself): a press that acted answers what was asked, and after
        [계속], what waited goes on; after [멈춤], the work lines of what was dropped are closed."""
        if outcome != "ok" or action_id not in self.clicks():
            return
        prj = cards.record_of(value)
        kind = "cap" if action_id in (cards.JOB_CONTINUE, cards.JOB_STOP) else "report"
        try:   # a count is never worth what waited
            if job := self.collab.projects.job_of(prj):
                self.collab.person_answered(job, kind=kind)
        except Exception:
            log.warning("%s: could not keep the answer for the counts", prj, exc_info=True)
        if action_id in (cards.JOB_CONTINUE, cards.JOB_STOP):
            self.collab.settle()

    # ------------------------------------------------------------------ checks

    def owner(self, user: str) -> str:
        """The handle of a current person among the owners, who alone may press; else ""."""
        person = self.actions.people.by_user(user)
        return person.handle if person and person.handle in self.collab.org().owners else ""

    def _owner(self, click: Click) -> str:
        """The clicker's handle when they may press; "" after telling them that they may not."""
        handle = self.owner(click.user)
        if not handle:
            self.actions._deny(click, ", ".join(self.collab.org().owners), "aljal.toml [company] owners")
        return handle

    def _say(self, click: Click, text: str, outcome: str) -> str:
        self.actions.messenger.reply_private(click, text)
        return outcome

    def _close(self, click: Click, card: Callable[[], Card], note: str) -> None:
        """Comes after the write, which the card only shows: a failed edit is logged and the press still counts, so
        `after` runs and what waited goes on."""
        try:
            self.actions._close_card(click.channel, click.message, card(), note)
        except Exception:
            log.warning("button on %s: could not update its card", click.value, exc_info=True)

    def _card(self, doc: dict, body: str) -> Card:
        reports = self.collab.reports
        return cards.report_card(doc, body, reports.lines(body, reports.reads_of(doc.get("id", ""))))

    def _reported(self, prj: str, click: Click):
        """(outcome, None) when the press is not to be acted on, else (None, (doc, body, handle))."""
        loaded = self.actions.store.read(prj)
        if not loaded or loaded[0].get("type") != "project":
            return self._say(click, f"`{prj}` 기록을 찾을 수 없어요.", "missing"), None
        doc, body = loaded
        if not (handle := self._owner(click)):
            return "denied", None
        if doc.get("status") in FINAL:
            return self.actions._stale(click, doc), None
        if doc.get("status") != "review":   # changes were asked, or there is new work: the report no longer stands
            self._close(click, lambda: self._card(doc, body), "지난 보고예요. 팀장이 다시 보고하면 승인할 수 있어요.")
            return self._say(click, f"`{prj}`는 지금 {doc.get('status')} 상태예요. 팀장이 다시 보고하면 눌러 주세요.",
                             "stale"), None
        if cards.changed(click.value, cards.project_fingerprint(doc, body)):
            return self.actions._outdated(click, self._card(doc, body)), None
        return None, (doc, body, handle)

    # ------------------------------------------------------------------ a report

    def approve(self, prj: str, click: Click) -> str:
        outcome, found = self._reported(prj, click)
        if outcome:
            return outcome
        doc, body, handle = found
        res = self.actions.store.update(prj, {"status": "done", "reviewed_by": handle},
                                        message=f"records: {prj} approved by {handle}")
        if not res.ok:
            return self.actions._invalid(click, res.errors)
        self._close(click, lambda: self._card(doc, body), f"승인됨 — {handle}, {self.actions._stamp()}")
        return "ok"

    def changes(self, prj: str, click: Click) -> str:
        outcome, found = self._reported(prj, click)
        if outcome:
            return outcome
        doc, body, handle = found
        res = self.actions.store.update(prj, {"status": "active"},
                                        message=f"records: {prj} sent back by {handle}")
        if not res.ok:
            return self.actions._invalid(click, res.errors)
        self._close(click, lambda: self._card(doc, body),
                    f"수정 요청 — {handle}, {self.actions._stamp()}. 무엇을 고칠지 이 스레드에 적어 주세요.")
        try:
            channel, thread, conversation = self.collab.reports.home(self.collab.projects.job_of(prj), doc)
            self.collab.desk.notice(channel, thread, conversation, click.user,
                                    f"{prj}에서 무엇을 고칠지 이 스레드에 적어 주세요.")
        except Exception:   # the card says the same
            log.warning("%s: could not ask what to change", prj, exc_info=True)
        return "ok"

    # ------------------------------------------------------------------ a cap

    def _capped(self, value: str, click: Click):
        prj, _, number = value.partition("|")
        row = self.collab.reports.get(int(number)) if number.isdigit() else None
        loaded = self.actions.store.read(prj) if row and row.kind == CAP and row.prj == prj else None
        if not loaded:
            return self._say(click, "이 카드를 찾을 수 없어요.", "missing"), None
        doc, body = loaded
        if not (handle := self._owner(click)):
            return "denied", None
        if doc.get("status") in FINAL:
            return self.actions._stale(click, doc), None
        if row.answer:
            return self._answered(row.id, click), None
        return None, (row, doc, body, handle)

    def _answered(self, number: int, click: Click) -> str:
        said = {"continued": "[계속]", "stopped": "[멈춤]"}.get(self.collab.reports.get(number).answer, "새 카드")
        return self._say(click, f"이미 처리한 카드예요 ({said}).", "stale")

    def go_on(self, value: str, click: Click) -> str:
        outcome, found = self._capped(value, click)
        if outcome:
            return outcome
        row, doc, body, handle = found
        if self.collab.reports._team(row, doc) is None:
            name = row.cells.get("team") or doc.get("team")
            return self._say(click, f"{name}팀이 꺼져 있어요. aljal.toml을 확인해 주세요.", "invalid")
        more = self.collab.reports.more_usd(row, doc)
        self.collab.queue.extend(row.job, limits.MAX_TURNS_WITHOUT_PERSON, more,
                                 once=self.collab.reports.claim(row.id, "continued"))
        if self.collab.reports.get(row.id).answer != "continued":
            return self._answered(row.id, click)
        self._close(click, lambda: self.collab.reports._cap_card(row, doc, body, more),
                    f"계속 — {handle}, {self.actions._stamp()}. 이어지는 일이 없으면 이 스레드에 말씀해 주세요.")
        return "ok"

    def stop(self, value: str, click: Click) -> str:
        outcome, found = self._capped(value, click)
        if outcome:
            return outcome
        row, doc, body, handle = found
        claim = self.collab.reports.claim(row.id, "stopped")

        def once(db) -> bool:   # with the press, in one transaction: nothing held is left to run
            if not claim(db):
                return False
            self.collab.end_job(db, row.job)
            return True
        self.collab.queue.stop_job(row.job, once=once)
        if self.collab.reports.get(row.id).answer != "stopped":
            return self._answered(row.id, click)
        self._close(click, lambda: self.collab.reports._cap_card(row, doc, body),
                    f"멈춤 — {handle}, {self.actions._stamp()}. 기다리던 일은 접었어요. 새 메시지를 쓰면 새 일로 시작해요.")
        return "ok"
