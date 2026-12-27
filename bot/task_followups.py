"""Task follow-through: the owner moves a due date or hands a task on; the person who asked
hears when it runs late or gets stuck, and can extend, reassign or cancel it.

Buttons, and who may press them (checked here, in code, like every handler in actions.py):
- the owner's task card, the owner only: [하루 미루기], [기한 변경] (form: a date, or the words of
  the table in skills/task/SKILL.md step 4; a past date is refused), [넘기기] (form: a handle in
  INV-PEOPLE; the task goes back to proposed and the new owner gets a fresh card).
- the requester's card, `requested_by` only: [3일 연장], [담당 변경] (form), [취소] (asks first).
  It goes out when the owner presses [막힘] and, once a day per task, when a task is past due
  (`remind_overdue`, run by the scheduler). A task someone gave themselves goes back to its
  owner instead, on the owner's card with [기한 변경].

Every change writes the TASK frontmatter (due, owner, status) and one line under
`## 변경 기록` in the same commit: `- YYYY-MM-DD HH:MM @who: what (how)`.
"""
from __future__ import annotations

import calendar
import datetime as dt
import logging
import re
from typing import TYPE_CHECKING, Callable

from . import cards
from .messenger import Button, Card, Click, Confirm, Form, Submission
from .people import Person

if TYPE_CHECKING:
    from .actions import Actions
    from .people import People
    from .store import RecordStore, State, WriteResult

log = logging.getLogger(__name__)

OPEN = ("proposed", "open", "doing", "blocked")
LATE = ("proposed", "open", "doing")       # a blocked task already told its requester
HISTORY = "변경 기록"
EXTEND_DAYS = 3
ROLES = {"owner": ("owner", "담당자"), "requester": ("requested_by", "요청한 사람")}


# --------------------------------------------------------------------------- due dates

WEEKDAYS = "월화수목금토일"
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TIME = re.compile(r"(오전|오후|아침|저녁|밤)?\d{1,2}시(\d{1,2}분|반)?")


def _date(year: int, month: int, day: int) -> dt.date | None:
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _next_month_day(base: dt.date, month: int, day: int) -> dt.date | None:
    """That month and day on or after `base` (this year, else next year)."""
    for year in (base.year, base.year + 1):
        d = _date(year, month, day)
        if d and d >= base:
            return d
    return None


def _next_day(base: dt.date, day: int) -> dt.date | None:
    """That day of the month on or after `base` (this month, else the next month that has it)."""
    year, month = base.year, base.month
    for _ in range(12):
        d = _date(year, month, day)
        if d and d >= base:
            return d
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return None


def resolve_due(text: str, base: dt.date) -> dt.date | None:
    """A due date from a date or the words of the table in skills/task/SKILL.md step 4, counted
    from `base` (today, KST). Weeks start on Monday. None when the words are not in the table."""
    t = _TIME.sub("", re.sub(r"\s+", "", text or "")).strip(".,!~")
    t = re.sub(r"(전까지|까지|쯤)$", "", t)
    monday = base - dt.timedelta(days=base.weekday())
    if m := re.fullmatch(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})\.?", t):
        return _date(*map(int, m.groups()))
    if m := re.fullmatch(r"(\d{4})년(\d{1,2})월(\d{1,2})일", t):
        return _date(*map(int, m.groups()))
    if m := (re.fullmatch(r"(\d{1,2})월(\d{1,2})일", t) or re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})", t)):
        return _next_month_day(base, int(m[1]), int(m[2]))
    if t in ("오늘", "오늘중"):
        return base
    if t == "내일":
        return base + dt.timedelta(days=1)
    if t == "모레":
        return base + dt.timedelta(days=2)
    if m := re.fullmatch(r"(\d{1,3})일(안에|안|이내|뒤|후)", t):
        return base + dt.timedelta(days=int(m[1]))
    if m := re.fullmatch(r"(이번주|다음주)?([월화수목금토일])(요일)?", t):
        if not m[1] and not m[3] and m[2] == "일":   # a day of the month without its number
            return None
        wd = WEEKDAYS.index(m[2])
        if not m[1]:
            return base + dt.timedelta(days=(wd - base.weekday()) % 7)
        return monday + dt.timedelta(days=wd + (7 if m[1] == "다음주" else 0))
    if m := re.fullmatch(r"(이번주|다음주)(안|중|내)?", t):
        return monday + dt.timedelta(days=4 + (7 if m[1] == "다음주" else 0))
    if re.fullmatch(r"(이번달|월말|이번달말)(안|중|내)?", t):
        return base.replace(day=calendar.monthrange(base.year, base.month)[1])
    if re.fullmatch(r"(연말|올해)(전|안|중|내)?", t):
        return dt.date(base.year, 12, 31)
    if m := re.fullmatch(r"(\d{1,2})일", t):
        return _next_day(base, int(m[1]))
    return None


def due_of(doc: dict, default: dt.date) -> dt.date:
    try:
        return dt.date.fromisoformat(str(doc.get("due") or ""))
    except ValueError:
        return default


# --------------------------------------------------------------------------- history

def add_history(body: str, entry: str) -> str:
    """`body` with `- entry` appended under `## 변경 기록` (added at the end when missing)."""
    lines = (body or "").strip("\n").split("\n")
    item = "- " + " ".join(entry.split())
    head = next((n for n, line in enumerate(lines) if line.strip() == f"## {HISTORY}"), None)
    if head is None:
        return "\n".join(lines + ["", f"## {HISTORY}", "", item]) + "\n"
    end = next((n for n in range(head + 1, len(lines)) if lines[n].startswith("## ")), len(lines))
    section = [line for line in lines[head + 1:end] if line.strip() != "- 없음"]
    while section and not section[-1].strip():
        section.pop()
    section = (section or [""]) + [item] + ([""] if end < len(lines) else [])
    return "\n".join(lines[:head + 1] + section + lines[end:]) + "\n"


# --------------------------------------------------------------------------- cards and forms

def _title(doc: dict) -> str:
    return cards.no_link(str(doc.get("title", "")))


def requester_buttons(doc: dict) -> tuple[Button, ...]:
    """[3일 연장] [담당 변경] [취소] while the task is still open, else none."""
    if doc.get("status") not in OPEN:
        return ()
    i = doc.get("id", "")
    return (
        Button(f"{EXTEND_DAYS}일 연장", cards.TASK_EXTEND, cards.stamped(i, cards.task_fingerprint(doc)), "primary"),
        Button("담당 변경", cards.TASK_REASSIGN, i),
        Button("취소", cards.TASK_DROP, i, "danger",
               Confirm("이 업무를 취소할까요?", f"`{i}` {_title(doc)}을(를) 취소로 닫고 담당자에게 "
                       "알려요.", "업무 취소")),
    )


def requester_card(doc: dict, body: str = "", why: str = "overdue", today: dt.date | None = None) -> Card:
    """The card for the person who asked: the task is past due (`why="overdue"`) or stuck (`"blocked"`)."""
    i, title, owner = doc.get("id", ""), doc.get("title", ""), doc.get("owner", "-")
    status, due = doc.get("status", ""), str(doc.get("due") or "-")
    late = (today - due_of(doc, today)).days if why == "overdue" and today else 0
    lines = [f"담당: {owner}   요청: {doc.get('requested_by', '-')}   기한: **{due}**"
             + (f" ({late}일 지남)" if late > 0 else "") + f"   상태: {cards.TASK_STATUS.get(status, status)}"]
    todo = cards.section(body, "할 일", 300)
    if todo:
        lines.append(todo)
    if status == "blocked" and doc.get("blocked_reason"):
        lines.append(f"막힌 이유: {doc['blocked_reason']}")
    lines.append(f"기한을 {EXTEND_DAYS}일 늘리거나, 담당을 바꾸거나, 취소할 수 있어요.")
    if why == "blocked":
        header, text = "막힌 업무", f"{owner}님의 `{i}` {title}이(가) 막혔어요: {doc.get('blocked_reason', '')}"
    else:
        header, text = "기한 지난 업무", f"`{i}` {title}의 기한({due})이 지났어요. 담당: {owner}"
    return cards.no_links(Card(text, f"**{header}** `{i}` {title}", tuple(lines), requester_buttons(doc)))


def _why(doc: dict) -> str:
    return "blocked" if doc.get("status") == "blocked" else "overdue"


def due_form(doc_id: str, channel: str, ts: str) -> Form:
    return Form(cards.VIEW_TASK_DUE, "기한을 언제로 바꿀까요?", f"{doc_id} 새 기한",
                "예: 2026-12-18, 모레, 다음 주 수요일, 12/20", {"id": doc_id, "channel": channel, "ts": ts})


def owner_form(kind: str, title: str, doc_id: str, channel: str, ts: str) -> Form:
    return Form(kind, title, f"{doc_id} 새 담당자", "예: @jun", {"id": doc_id, "channel": channel, "ts": ts})


# --------------------------------------------------------------------------- button handlers

class TaskFollowups:
    """Handlers of the six follow-through buttons, on Actions' helpers (refusals, card edits, lock)."""

    def __init__(self, actions: Actions):
        self.a = actions

    def clicks(self) -> dict[str, Callable[[str, Click], str]]:
        return {cards.TASK_POSTPONE: self.postpone, cards.TASK_DUE: self.ask_due,
                cards.TASK_HANDOFF: self.ask_handoff, cards.TASK_EXTEND: self.extend,
                cards.TASK_REASSIGN: self.ask_reassign, cards.TASK_DROP: self.drop}

    def forms(self) -> dict[str, Callable[[Submission, str], str]]:
        return {cards.VIEW_TASK_DUE: self.due_submit, cards.VIEW_TASK_HANDOFF: self.handoff_submit,
                cards.VIEW_TASK_REASSIGN: self.reassign_submit}

    # ---------------------------------------------------------------- helpers

    def _today(self) -> dt.date:
        return self.a.clock().date()

    def _check(self, doc_id: str, click: Click, role: str):
        """(outcome, None) when `click.user` may not act as `role` on an open task, else (None, (doc, body))."""
        field, label = ROLES[role]
        return self.a._check(doc_id, "task", click, field, label, OPEN)

    def _check_form(self, sub: Submission, role: str):
        """The same check again for a submitted form (a form can be forged or outlive the card)."""
        return self.a._task_form(sub, ROLES[role][0], OPEN)

    def _write(self, doc: dict, body: str, fields: dict, actor: str, what: str, verb: str) -> WriteResult:
        entry = f"{self.a._stamp()} {actor}: {what}"
        return self.a.store.update(doc["id"], {**fields, "reviewed_by": actor}, body=add_history(body, entry),
                                   message=f"records: {doc['id']} {verb} by {actor}")

    def _move_due(self, doc: dict, body: str, new_due: dt.date, actor: str, how: str, verb: str,
                  due_text: str | None = None) -> WriteResult:
        # due_text is the phrase the date came from; None drops the old one, which no longer matches
        return self._write(doc, body, {"due": new_due.isoformat(), "due_text": due_text}, actor,
                           f"기한 {doc.get('due') or '-'} → {new_due} ({how})", verb)

    # ---------------------------------------------------------------- owner: due date

    def postpone(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._check(doc_id, click, "owner")
        if outcome:
            return outcome
        doc, body = loaded
        if cards.changed(click.value, cards.task_fingerprint(doc)):
            return self.a._outdated(click, self.a.task_card(doc, body))
        today = self._today()
        new_due = max(due_of(doc, today), today) + dt.timedelta(days=1)
        return self._owner_moved_due(doc, body, new_due, click, "하루 미루기", "postponed")

    def ask_due(self, doc_id: str, click: Click) -> str:
        outcome, _ = self._check(doc_id, click, "owner")
        if outcome:
            return outcome
        self.a.messenger.open_form(click, due_form(doc_id, click.channel, click.message))
        return "modal"

    def due_submit(self, sub: Submission, text: str) -> str:
        outcome, loaded = self._check_form(sub, "owner")
        if outcome:
            return outcome
        doc, body = loaded
        today = self._today()
        words = " ".join(text.split())[:60]
        new_due = resolve_due(words, today)
        if new_due is None:
            sub.reject("날짜를 알아보지 못했어요. 2026-12-18, 모레, 다음 주 수요일처럼 적어 주세요.")
            return "invalid"
        if new_due < today:
            sub.reject(f"{new_due}는 지난 날짜예요. 오늘({today})이나 그 뒤로 적어 주세요.")
            return "invalid"
        if new_due.isoformat() == str(doc.get("due")):
            sub.reject(f"지금 기한과 같아요 ({new_due}).")
            return "invalid"
        sub.accept()
        phrase = None if ISO_DATE.fullmatch(words) else words
        return self._owner_moved_due(doc, body, new_due, self.a._card_click(sub),
                                     "기한 변경" + (f", {phrase}" if phrase else ""), "due changed", phrase)

    def _owner_moved_due(self, doc: dict, body: str, new_due: dt.date, click: Click, how: str, verb: str,
                         phrase: str | None = None) -> str:
        owner = doc["owner"]
        res = self._move_due(doc, body, new_due, owner, how, verb, phrase)
        if not res.ok:
            return self.a._invalid(click, res.errors)
        new, new_body = self.a.store.read(doc["id"])
        self.a.redraw(click.channel, click.message,
                      self.a.task_card(new, new_body).noted(f"{how} — 기한 {new_due}, {self.a._stamp()}"))
        if doc.get("requested_by") != owner:
            self.a.notify(doc.get("requested_by"), f"{owner}님이 `{doc['id']}` {_title(doc)}의 기한을 "
                                                   f"{doc.get('due')} → {new_due}로 바꿨어요 ({how}).")
        return "ok"

    # ---------------------------------------------------------------- owner or requester: new owner

    def ask_handoff(self, doc_id: str, click: Click) -> str:
        outcome, _ = self._check(doc_id, click, "owner")
        if outcome:
            return outcome
        self.a.messenger.open_form(click, owner_form(cards.VIEW_TASK_HANDOFF, "누구에게 넘길까요?", doc_id,
                                                     click.channel, click.message))
        return "modal"

    def ask_reassign(self, doc_id: str, click: Click) -> str:
        outcome, _ = self._check(doc_id, click, "requester")
        if outcome:
            return outcome
        self.a.messenger.open_form(click, owner_form(cards.VIEW_TASK_REASSIGN, "누구에게 맡길까요?", doc_id,
                                                     click.channel, click.message))
        return "modal"

    def handoff_submit(self, sub: Submission, text: str) -> str:
        return self._change_owner(sub, text, "owner")

    def reassign_submit(self, sub: Submission, text: str) -> str:
        return self._change_owner(sub, text, "requester")

    def _person(self, text: str, doc: dict) -> tuple[Person | None, str]:
        word = (text.split() or [""])[0].strip(",.")
        people = self.a.people
        p = people.by_handle(word) if re.fullmatch(r"@?[A-Za-z0-9_.-]+", word) else None
        if p is None and word:
            named = [x for x in people.all() if word in (x.name, *x.called)]
            p = named[0] if len(named) == 1 else None
        if p is None:
            return None, f"구성원 목록(INV-PEOPLE)에 없는 사람이에요: {word or '(빈칸)'}. @핸들로 적어 주세요."
        if not p.active:
            return None, f"{p.handle}은(는) 지금 재직 중이 아니에요."
        if p.handle == doc.get("owner"):
            return None, f"이미 {p.handle}이(가) 담당이에요."
        return p, ""

    def _change_owner(self, sub: Submission, text: str, role: str) -> str:
        outcome, loaded = self._check_form(sub, role)
        if outcome:
            return outcome
        doc, body = loaded
        person, error = self._person(text, doc)
        if person is None:
            sub.reject(error)
            return "invalid"
        sub.accept()
        doc_id, actor, old, new = doc["id"], doc[ROLES[role][0]], doc["owner"], person.handle
        how = "넘기기" if role == "owner" else "담당 변경"
        fields = {"owner": new, "status": "proposed", "blocked_reason": None}
        click = self.a._card_click(sub)
        res = self._write(doc, body, fields, actor, f"담당 {old} → {new} ({how})",
                          ("handed to " if role == "owner" else "reassigned to ") + new)
        if not res.ok:
            return self.a._invalid(click, res.errors)
        stamp = self.a._stamp()
        old_card = self.a.state.card(doc_id)                 # the old owner's card, before the new one replaces it
        why = self.a.not_sent(self.a.try_card(doc_id, new=True), new)   # the new owner's fresh card, back to [수락]
        unsent = f" ({why}.)" if why else ""
        closed = cards.task_card(doc, body)
        if role == "owner":
            self.a._close_card(click.channel, click.message, closed, f"넘김 — {new}에게, {stamp}{unsent}")
            if old_card and old_card != (click.channel, click.message):
                self.a._close_card(*old_card, closed, f"넘김 — {new}에게, {stamp}")
            if doc.get("requested_by") not in (old, new):
                self.a.notify(doc.get("requested_by"), f"{old}님이 `{doc_id}` {_title(doc)}을(를) "
                                                       f"{new}에게 넘겼어요.")
        else:
            self.a._close_card(click.channel, click.message, requester_card(doc, body, _why(doc)),
                               f"담당 변경 — {new}, {stamp}{unsent}")
            if old_card:
                self.a._close_card(*old_card, closed, f"담당 변경 — {new} ({actor}), {stamp}")
            if old != actor:
                self.a.notify(old, f"{actor}님이 `{doc_id}` {_title(doc)}의 담당을 {new}(으)로 바꿨어요. "
                                   "이 업무는 더 챙기지 않아도 돼요.")
        return "ok"

    # ---------------------------------------------------------------- requester: extend, cancel

    def extend(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._check(doc_id, click, "requester")
        if outcome:
            return outcome
        doc, body = loaded
        if cards.changed(click.value, cards.task_fingerprint(doc)):
            return self.a._outdated(click, requester_card(doc, body, _why(doc), self._today()))
        requester, today = doc["requested_by"], self._today()
        new_due = max(due_of(doc, today), today) + dt.timedelta(days=EXTEND_DAYS)
        res = self._move_due(doc, body, new_due, requester, f"{EXTEND_DAYS}일 연장", "extended")
        if not res.ok:
            return self.a._invalid(click, res.errors)
        new, new_body = self.a.store.read(doc_id)
        self.a._close_card(click.channel, click.message, requester_card(new, new_body, _why(new)),
                           f"{EXTEND_DAYS}일 연장 — 기한 {new_due}, {self.a._stamp()}")
        if self.a.state.card(doc_id):
            self.a.try_card(doc_id)                          # the owner's card shows the new due date
        if doc["owner"] != requester:
            self.a.notify(doc["owner"], f"{requester}님이 `{doc_id}` {_title(doc)}의 기한을 "
                                        f"{new_due}로 {EXTEND_DAYS}일 늘렸어요.")
        return "ok"

    def drop(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._check(doc_id, click, "requester")
        if outcome:
            return outcome
        doc, body = loaded
        requester = doc["requested_by"]
        res = self._write(doc, body, {"status": "dropped"}, requester, f"취소 ({doc.get('status')} → dropped)",
                          "dropped")
        if not res.ok:
            return self.a._invalid(click, res.errors)
        stamp = self.a._stamp()
        self.a._close_card(click.channel, click.message, requester_card(doc, body, _why(doc)), f"취소함 — {stamp}")
        owner_card = self.a.state.card(doc_id)
        if owner_card and owner_card != (click.channel, click.message):
            self.a._close_card(*owner_card, cards.task_card({**doc, "status": "dropped"}, body),
                               f"취소됨 — {requester}, {stamp}")
        if doc["owner"] != requester:
            self.a.notify(doc["owner"], f"{requester}님이 `{doc_id}` {_title(doc)}을(를) 취소했어요. "
                                        "더 하지 않아도 돼요.")
        return "ok"

    # ---------------------------------------------------------------- telling the requester

    def tell_requester(self, doc_id: str) -> bool:
        """DM the requester a stuck task, with its reason and [3일 연장] [담당 변경] [취소]."""
        loaded = self.a.store.read(doc_id)
        if not loaded:
            return False
        doc, body = loaded
        user = self.a.people.user_for(doc.get("requested_by"))
        if not user:
            log.info("cannot tell %s about %s: no %s in INV-PEOPLE", doc.get("requested_by"), doc_id,
                     self.a.messenger.id_column)
            return False
        self.a.messenger.send_dm(user, requester_card(doc, body, "blocked"))
        return True


# --------------------------------------------------------------------------- the scheduler's job

def remind_overdue(store: RecordStore, people: People, state: State, send: Callable[[str, Card], None],
                   today: dt.date, held: Callable[[str], bool] = lambda handle: False) -> list[str]:
    """DM about open tasks past due: the requester gets [3일 연장] [담당 변경] [취소]; a task someone
    gave themselves goes to its owner with [기한 변경]. At most one DM per task a day (state db).
    `held(handle)`: the recipient's quiet hours (person_settings.py); the DM waits for a later run."""
    sent = []
    for task in store.all_of("task"):
        if task.get("status") not in LATE or due_of(task, today) >= today:
            continue
        try:
            key = _remind_one_overdue(store, people, state, send, task["id"], today, held)
        except Exception:  # one failed DM must not keep the others from theirs; a later run tries again
            log.exception("overdue reminder for %s failed", task.get("id"))
            continue
        if key:
            sent.append(key)
    return sent


def _remind_one_overdue(store: RecordStore, people: People, state: State, send: Callable[[str, Card], None],
                        task_id: str, today: dt.date, held: Callable[[str], bool]) -> str:
    """The key of the DM sent about `task_id`, "" when none was."""
    key = f"overdue:{task_id}:{today.isoformat()}"
    if state.was_sent(key):
        return ""
    # read again: the task may have been finished or moved while the others were going out
    loaded = store.read(task_id)
    if not loaded:
        return ""
    task, body = loaded
    if task.get("status") not in LATE or due_of(task, today) >= today:
        return ""
    requester, owner = task.get("requested_by"), task.get("owner")
    if requester and requester != owner:
        to, card = requester, requester_card(task, body, "overdue", today)
    else:
        to, card = owner, cards.task_card(task, body, header="기한 지남")
    user = people.user_for(to)
    if not user or held(to):
        return ""
    send(user, card)
    state.mark_sent(key)
    return key
