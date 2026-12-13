"""Routines: a request the bot answers again on a schedule, read only.

"매주 월요일 9시에 지난주 지출 합계 알려줘" is parsed here in code (no LLM): 매일 / 평일 / 매주 <요일> /
매월(매달) N일, then a time (9시, 9시 반, 9:30, 오전/오후/아침/저녁/밤), then the request. The person gets a DM card
[등록] [취소]; only their own [등록] stores it (actions.py dispatches here, this module checks the clicker).
Routines live in the bot's state db (`routines` table, like person_settings.py), never in the records repo.

At each run slot (company timezone, default KST) the scheduler marks `routine:<id>:<date>` in the state db
first, so a restart never runs a slot twice, then runs the request through the ask flow in the `routine` flow:
the agent gets only read tools (agent.READ_ONLY_FLOWS: search, suggest, prep_meeting) and the toolbox refuses
every write as well. The answer goes to the person's DM, or to the channel they asked in.
A slot inside the person's quiet hours waits until they end; one missed by more than LATE is skipped.
`매월 31일` runs on the month's last day in shorter months.

`반복 목록` lists a person's routines with their numbers; `반복 취소 N` stops one (their own only).
At most MAX_PER_PERSON active routines per person.
"""
from __future__ import annotations

import calendar
import contextlib
import datetime as dt
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from . import cards
from .messenger import Button, Card, Click

if TYPE_CHECKING:
    from .actions import Actions
    from .person_settings import Prefs

log = logging.getLogger(__name__)

MAX_PER_PERSON = 5
MAX_TEXT = 300
LATE = dt.timedelta(hours=2)        # a slot missed (bot down) still runs this long after; later ones are skipped
WEEKDAYS = "월화수목금토일"

HEAD = re.compile(r"^\s*(?:(매일|날마다)|(평일|주중)|매주\s*([월화수목금토일])(?:요일)?|(?:매월|매달)\s*(\d{1,2})\s*일)"
                  r"\s*(?:마다)?\s*(?:에|,)?\s*")
TIME = re.compile(r"(?:(오전|오후|아침|저녁|밤|새벽|낮)\s*)?(\d{1,2})(?:\s*시(?:\s*(반)|\s*(\d{1,2})\s*분)?|:(\d{2}))"
                  r"\s*(?:마다|쯤)?\s*(?:에|,)?\s*")
LIST_WORDS = re.compile(r"^(내\s*)?반복\s*(요청\s*)?(목록|보기|보여\s*줘|뭐\s*있어)\s*[?.!]*$")
CANCEL_WORDS = re.compile(r"^반복\s*(요청\s*)?(취소|삭제|중지|그만)\s*(?:#?\s*(\d+)\s*번?)?\s*[?.!]*$")


# --------------------------------------------------------------------------- schedules

@dataclass(frozen=True)
class Schedule:
    kind: str       # daily, weekdays, weekly, monthly
    day: int        # weekly: 0 = Monday; monthly: day of the month; else 0
    time: str       # HH:MM, company timezone

    def describe(self) -> str:
        when = {"daily": "매일", "weekdays": "평일", "weekly": f"매주 {WEEKDAYS[self.day % 7]}요일",
                "monthly": f"매월 {self.day}일"}[self.kind]
        return f"{when} {self.time}"

    def runs_on(self, day: dt.date) -> bool:
        if self.kind == "weekdays":
            return day.weekday() < 5
        if self.kind == "weekly":
            return day.weekday() == self.day
        if self.kind == "monthly":
            return day.day == min(self.day, calendar.monthrange(day.year, day.month)[1])
        return True

    def slot(self, day: dt.date, tz) -> dt.datetime:
        hour, minute = (int(x) for x in self.time.split(":"))
        return dt.datetime.combine(day, dt.time(hour, minute), tz)


def _hour(word: str | None, hour: int) -> int:
    if word in ("오후", "저녁", "밤") and hour < 12:
        return hour + 12
    if word == "낮" and hour < 7:
        return hour + 12
    if word in ("오전", "새벽", "아침", "밤") and hour == 12:
        return 0
    return hour


def parse(text: str) -> tuple[Schedule, str] | None:
    """(schedule, the request) when `text` starts with a schedule and a time and asks something, else None."""
    head = HEAD.match(text or "")
    if not head:
        return None
    t = TIME.match(text, head.end())
    if not t:
        return None
    daily, weekdays, weekday, month_day = head.groups()
    hour = _hour(t[1], int(t[2]))
    minute = 30 if t[3] else int(t[4] or t[5] or 0)
    if hour > 23 or minute > 59:
        return None
    if month_day is not None:
        if not 1 <= int(month_day) <= 31:
            return None
        schedule = Schedule("monthly", int(month_day), "")
    elif weekday:
        schedule = Schedule("weekly", WEEKDAYS.index(weekday), "")
    else:
        schedule = Schedule("daily" if daily else "weekdays", 0, "")
    request = text[t.end():].strip(" ,.")
    if not request:
        return None
    return Schedule(schedule.kind, schedule.day, f"{hour:02d}:{minute:02d}"), request[:MAX_TEXT]


def command(text: str) -> tuple[str, str | None] | None:
    """("list", None), ("cancel", number or None) or None."""
    text = (text or "").strip()
    if LIST_WORDS.match(text):
        return "list", None
    m = CANCEL_WORDS.match(text)
    if m:
        return "cancel", m[3]
    return None


# --------------------------------------------------------------------------- the store

@dataclass(frozen=True)
class Routine:
    id: str
    handle: str
    channel: str          # "" = the person's DM; else the channel they asked in
    schedule: Schedule
    text: str
    state: str            # proposed, active, skipped, cancelled
    activated_at: str     # ISO, with the company timezone; "" before [등록]


class RoutineDB:
    """Routines in the state db, next to `store.State`'s tables. Not records."""

    COLUMNS = "id, handle, channel, kind, day, time, text, state, activated_at"

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS routines (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                       "handle TEXT NOT NULL, channel TEXT NOT NULL, kind TEXT NOT NULL, day INTEGER NOT NULL, "
                       "time TEXT NOT NULL, text TEXT NOT NULL, state TEXT NOT NULL, at TEXT NOT NULL, "
                       "activated_at TEXT NOT NULL DEFAULT '')")

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _routine(row) -> Routine:
        return Routine(str(row[0]), row[1], row[2], Schedule(row[3], row[4], row[5]), row[6], row[7], row[8])

    def propose(self, handle: str, channel: str, schedule: Schedule, text: str) -> str:
        with self._db() as db:
            cur = db.execute("INSERT INTO routines (handle, channel, kind, day, time, text, state, at) "
                             "VALUES (?, ?, ?, ?, ?, ?, 'proposed', ?)",
                             (handle, channel, schedule.kind, schedule.day, schedule.time, text,
                              dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")))
        return str(cur.lastrowid)

    def get(self, rid: str | None) -> Routine | None:
        if not str(rid or "").isdigit():
            return None
        with self._db() as db:
            row = db.execute(f"SELECT {self.COLUMNS} FROM routines WHERE id = ?", (int(rid),)).fetchone()
        return self._routine(row) if row else None

    def active(self, handle: str | None = None) -> list[Routine]:
        query = f"SELECT {self.COLUMNS} FROM routines WHERE state = 'active'"
        args: tuple = ()
        if handle is not None:
            query, args = query + " AND handle = ?", (handle,)
        with self._db() as db:
            rows = db.execute(query + " ORDER BY id", args).fetchall()
        return [self._routine(r) for r in rows]

    def activate(self, rid: str, at: dt.datetime) -> None:
        with self._db() as db:
            db.execute("UPDATE routines SET state = 'active', activated_at = ? WHERE id = ?",
                       (at.isoformat(timespec="seconds"), int(rid)))

    def close(self, rid: str, state: str) -> None:
        with self._db() as db:
            db.execute("UPDATE routines SET state = ? WHERE id = ?", (state, int(rid)))


def due_day(r: Routine, prefs: Prefs, now: dt.datetime) -> dt.date | None:
    """The day of the slot of `r` that is due at `now`: after its time (and the person's quiet hours, which may
    push yesterday's late slot into today), not more than LATE after, and not before [등록]."""
    if prefs.quiet_at(now.time()):
        return None
    activated = dt.datetime.fromisoformat(r.activated_at) if r.activated_at else None
    for back in (0, 1):
        day = now.date() - dt.timedelta(days=back)
        if not r.schedule.runs_on(day):
            continue
        slot = r.schedule.slot(day, now.tzinfo)
        if activated and slot < activated:
            continue
        at = prefs.quiet_until(slot)
        if at <= now < at + LATE:
            return day
    return None


# --------------------------------------------------------------------------- what people see

PRIVATE = "봇에만 저장하고 회사 기록(레포)에는 남기지 않아요."


def _where(channel: str) -> str:
    return f"<#{channel}> 채널" if channel else "DM"


def proposal_card(r: Routine, buttons: bool = True) -> Card:
    lines = (f"언제: **{r.schedule.describe()}** (회사 시간대)", f"무엇을: «{r.text}»", f"어디로: {_where(r.channel)}",
             "그 시각마다 기록에서 찾아 답만 해요. 기록을 만들거나 바꾸지 않아요.",
             "조용한 시간이면 끝난 뒤에 보내요. `반복 목록`으로 보고 `반복 취소 N`으로 멈출 수 있어요.", PRIVATE)
    row = (Button("등록", cards.ROUTINE_SAVE, r.id, "primary"), Button("취소", cards.ROUTINE_SKIP, r.id)) \
        if buttons else ()
    return Card(f"반복 요청 등록할까요? {r.schedule.describe()} {r.text}", "**반복 요청을 등록할까요?**", lines, row)


def list_text(items: list[Routine]) -> str:
    if not items:
        return "등록한 반복 요청이 없어요. `매주 월요일 9시에 지난주 지출 합계 알려줘`처럼 말하면 등록할 수 있어요."
    lines = [f"{r.id}. {r.schedule.describe()} «{r.text}» → {_where(r.channel)}" for r in items]
    return "반복 요청이에요.\n" + "\n".join(lines) + "\n멈추려면 `반복 취소 번호`라고 말해 주세요."


def result_text(r: Routine, answer: str) -> str:
    return f"반복 요청 {r.id}번 ({r.schedule.describe()}) «{r.text}»\n{answer}"


HOW = ("반복 요청은 `매주 월요일 9시에 지난주 지출 합계 알려줘`처럼 언제(매일, 평일, 매주 월요일, 매월 1일)와 "
       "시각, 할 말을 함께 적어 주세요.")


def on_message(sec, route) -> None:
    """A routine, `반복 목록` or `반복 취소 N` (router kind `routine`). Code only: no agent run here."""
    person = sec._who(route)
    if not person:
        return
    db: RoutineDB = sec.actions.routines
    found = command(route.text)
    if found and found[0] == "list":
        sec.say(route, list_text(db.active(person.handle)))
        return
    if found:
        number = found[1]
        r = db.get(number)
        if number is None:
            sec.say(route, "취소할 번호를 붙여 주세요. 예: `반복 취소 3`\n" + list_text(db.active(person.handle)))
        elif r is None or r.state != "active" or r.handle != person.handle:
            sec.say(route, f"{number}번 반복 요청은 {person.handle} 님 목록에 없어요. `반복 목록`으로 번호를 확인해 주세요.")
        else:
            db.close(r.id, "cancelled")
            log.info("routine %s cancelled by %s", r.id, person.handle)
            sec.say(route, f"{r.id}번 반복 요청({r.schedule.describe()} «{r.text}»)을 취소했어요.")
        return
    parsed = parse(route.text)
    if not parsed:
        sec.say(route, HOW)
        return
    if len(db.active(person.handle)) >= MAX_PER_PERSON:
        sec.say(route, f"반복 요청은 한 사람당 {MAX_PER_PERSON}개까지예요. `반복 목록`에서 번호를 보고 "
                       "`반복 취소 N`으로 하나를 멈춘 뒤 다시 말해 주세요.")
        return
    schedule, request = parsed
    rid = db.propose(person.handle, "" if route.is_dm else route.channel, schedule, sec._handles(request))
    sec.messenger.send_dm(route.user, proposal_card(db.get(rid)))
    if not route.is_dm:
        sec.say(route, "확인 카드를 DM으로 보냈어요. [등록]을 누르면 시작해요.")


class RoutineButtons:
    """[등록] / [취소] on a routine card: only the person who asked, checked here in code."""

    def __init__(self, actions: Actions):
        self.a = actions

    def clicks(self) -> dict[str, Callable[[str, Click], str]]:
        return {cards.ROUTINE_SAVE: self.click, cards.ROUTINE_SKIP: self.click}

    def click(self, value: str, click: Click) -> str:
        db: RoutineDB = self.a.routines
        r = db.get(value)
        if r is None:
            self.a.messenger.reply_private(click, "이 반복 요청을 찾을 수 없어요.")
            return "missing"
        if not self.a.people.is_person(click.user, r.handle):
            return self.a._deny(click, r.handle, "등록을 부탁한 사람")
        if r.state != "proposed":
            self.a.messenger.reply_private(click, "이미 처리한 요청이에요.")
            return "stale"
        if click.action_id == cards.ROUTINE_SAVE:
            if len(db.active(r.handle)) >= MAX_PER_PERSON:
                self.a.messenger.reply_private(click, f"반복 요청은 한 사람당 {MAX_PER_PERSON}개까지예요. "
                                                      "`반복 취소 N`으로 하나를 멈춘 뒤 다시 눌러 주세요.")
                return "invalid"
            db.activate(r.id, self.a.clock())
            note = "등록했어요. `반복 목록`으로 보고 `반복 취소 N`으로 멈출 수 있어요"
            state = "active"
        else:
            db.close(r.id, "skipped")
            note, state = "등록하지 않았어요", "skipped"
        self.a._close_card(click.channel, click.message, proposal_card(r, buttons=False), f"{note} — {self.a._stamp()}")
        log.info("routine %s %s for %s", r.id, state, r.handle)
        return "ok"
