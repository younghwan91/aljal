"""Meeting triage: action items a meeting left without an owner or a deadline.

The agent creates a TASK only when the transcript names both the owner and the deadline.
Items missing either stay in the minutes' 논의, and the agent lists them with its
`list_open_items` tool. After the run, the person who uploaded the transcript gets one DM
card for the meeting. It shows one item at a time with owner buttons (team members from
INV-PEOPLE, the volunteer preselected), deadline buttons (이번 주 금 / 다음 주 금 / 직접 입력)
and [버림]. Once an item has both an owner and a deadline, the bot creates the TASK (status
proposed, `source` the meeting), adds it to the meeting's `tasks` and its 액션아이템 copy,
and the new owner gets the usual task card.

`actions.py` checks that the clicker is the uploader or the meeting owner before anything
here runs. The items and the picks so far are bookkeeping, kept in the bot's state db next to
`State`'s tables; the minutes keep the readable copy in 논의.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Callable

from . import cards
from .messenger import Button, Card, Form, Messenger
from .people import People
from .statedb import StateDB
from .store import Change, RecordStore

log = logging.getLogger(__name__)

SEP = "|"                 # inside button values; Discord custom ids already use ':'
MAX_ITEMS = 10
MAX_OWNERS = 20           # owner buttons + 4 others stay within 25 buttons (Slack block, Discord message)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
WEEKDAYS = "월화수목금토일"


@dataclass
class Item:
    meeting: str
    n: int
    title: str
    detail: str = ""
    quote: str = ""
    volunteer: str = ""   # the owner the meeting named, preselected
    owner: str = ""       # picked so far
    due: str = ""         # picked so far, YYYY-MM-DD
    due_text: str = ""
    state: str = "open"   # open, done, dropped
    task: str = ""

    @property
    def value(self) -> str:
        return f"{self.meeting}{SEP}{self.n}"


# --------------------------------------------------------------------------- pure helpers

def parse_value(value: str) -> tuple[str, int, str] | None:
    """(meeting id, item number, choice) of a button value."""
    parts = (value or "").split(SEP)
    if len(parts) < 2 or not parts[1].isdigit():
        return None
    return parts[0], int(parts[1]), SEP.join(parts[2:])


def fridays(today: dt.date) -> list[tuple[str, dt.date]]:
    """The two deadline buttons: this week's and next week's Friday (weeks start on Monday)."""
    friday = today - dt.timedelta(days=today.weekday()) + dt.timedelta(days=4)
    names = ("이번 주 금", "다음 주 금")
    if friday < today:    # the weekend: this week's Friday is gone
        friday += dt.timedelta(days=7)
        names = ("다음 주 금", "다다음 주 금")
    nxt = friday + dt.timedelta(days=7)
    return [(f"{names[0]} ({friday.month}/{friday.day})", friday), (f"{names[1]} ({nxt.month}/{nxt.day})", nxt)]


def parse_due(text: str, today: dt.date) -> dt.date | None:
    """A typed deadline: 2026-12-24, 12/24, 12월 24일, 오늘, 내일, 모레, 금요일, 이번 주 금, 다음 주 수요일."""
    s = re.sub(r"\s+", "", text or "")
    s = re.sub(r"(전까지|까지|쯤)$", "", s)
    if s in ("오늘", "내일", "모레"):
        return today + dt.timedelta(days=("오늘", "내일", "모레").index(s))
    try:
        m = re.fullmatch(r"(\d{4})[-./년](\d{1,2})[-./월](\d{1,2})일?", s)
        if m:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.fullmatch(r"(\d{1,2})[-./월](\d{1,2})일?", s)
        if m:
            month, day = int(m.group(1)), int(m.group(2))
            d = dt.date(today.year, month, day)
            return d if d >= today else dt.date(today.year + 1, month, day)
    except ValueError:
        return None
    m = re.fullmatch(r"(이번주|다음주)?([월화수목금토일])(요일)?", s)
    if m and (m.group(1) or m.group(3) or m.group(2) != "일"):
        wd = WEEKDAYS.index(m.group(2))
        monday = today - dt.timedelta(days=today.weekday())
        if m.group(1) == "이번주":
            return monday + dt.timedelta(days=wd)
        if m.group(1) == "다음주":
            return monday + dt.timedelta(days=7 + wd)
        return today + dt.timedelta(days=(wd - today.weekday()) % 7)
    return None


def add_action_item(body: str, line: str) -> str:
    """The meeting body with `line` appended to `## 액션아이템` (a lone '- 없음' goes)."""
    lines = (body or "").rstrip("\n").split("\n")
    start = next((i for i, x in enumerate(lines) if x.strip() == "## 액션아이템"), None)
    if start is None:
        return "\n".join(lines) + f"\n\n## 액션아이템\n\n{line}\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    section = [x for x in lines[start + 1:end] if x.strip() != "- 없음"]
    while section and not section[-1].strip():
        section.pop()
    section = (section or [""]) + [line]
    if section[0].strip():
        section.insert(0, "")
    rest = ([""] + lines[end:]) if end < len(lines) else []
    return "\n".join(lines[:start + 1] + section + rest) + "\n"


def clean_item(it, i: int, people: People, today: dt.date | None = None,
               unknown: str = "leave owner out when nobody in the team took it") -> dict:
    """One action item the agent listed: title, detail, quote, owner (a current member's handle or ""),
    due (YYYY-MM-DD or "") and due_text. Raises ValueError with a message for the agent.
    `today`: refuse deadlines before it. `unknown`: what to tell the agent about a handle not in INV-PEOPLE."""
    it = it if isinstance(it, dict) else {"title": str(it)}
    title = " ".join(str(it.get("title") or "").split())[:120]
    if not title:
        raise ValueError(f"item {i}: title is required")
    owner = str(it.get("owner") or "").strip()
    if owner:
        person = people.by_handle(owner)
        if person is None or not person.active:
            raise ValueError(f"item {i}: {owner} is not a current member in INV-PEOPLE; {unknown}")
        owner = person.handle
    due = str(it.get("due") or "").strip()
    if due:
        try:
            day = dt.date.fromisoformat(due)
        except ValueError:
            raise ValueError(f"item {i}: due must be YYYY-MM-DD, got {due!r}") from None
        if today and day < today:
            raise ValueError(f"item {i}: due {due} is before today ({today}); count the deadline from the day "
                             "the message was written, or leave due out")
    return {"title": title, "detail": " ".join(str(it.get("detail") or "").split())[:500],
            "quote": " ".join(str(it.get("quote") or "").split())[:300], "owner": owner, "due": due,
            "due_text": str(it.get("due_text") or "").strip()[:100]}


def clean_open_items(args: dict, store: RecordStore, people: People, made: list[str]) -> tuple[str, list[dict]]:
    """Check the agent's `list_open_items` arguments. Raises ValueError with a message for the agent."""
    meeting = str(args.get("meeting", "")).strip()
    if meeting not in made:
        raise ValueError(f"{meeting or 'meeting'} is not a record you made in this run; "
                         "pass the id of the meeting record you just created")
    loaded = store.read(meeting)
    if not loaded or loaded[0].get("type") != "meeting":
        raise ValueError("only internal meetings (type meeting) get open items; an external meeting keeps its "
                         "follow-ups in '우리가 약속한 것' and '다음 단계'")
    raw = args.get("items")
    if not isinstance(raw, list):
        raise ValueError("items must be a list (an empty list when nothing is open)")
    if len(raw) > MAX_ITEMS:
        raise ValueError(f"at most {MAX_ITEMS} items; keep the ones that are real work for one person")
    out = []
    for i, it in enumerate(raw, 1):
        item = clean_item(it, i, people)
        if item["owner"] and item["due"]:
            raise ValueError(f"item {i} has both an owner and a due date: create a task for it instead")
        out.append({**item, "volunteer": item["owner"]})
    return meeting, out


def task_change(*, title: str, owner: str, due: str, source: str, date: str, clicker: str, due_text: str = "",
                quote: str = "", detail: str = "") -> Change:
    """The TASK a person's click makes from an item the agent listed: status proposed, `requested_by` the
    clicker, written by the bot's code (created_by agent, as the words are the agent's)."""
    fields = {"status": "proposed", "requested_by": clicker, "due": due, "due_text": due_text or None,
              "source": source, "quote": quote or None}
    body = f"## 할 일\n\n{detail or title}\n\n## 완료 기준\n\n- {title} (확인 필요)\n"
    return Change(fields=fields, body=body,
                  create={"type": "task", "title": title, "owner": owner, "date": date, "by": "agent"})


def sent_note(task: str, owner: str, sent: str, id_column: str) -> str:
    """What happened to the owner's task card, from `Actions.try_card`'s result."""
    if sent.startswith("no_id:"):
        return f"`{task}`를 만들었어요. {owner}의 {id_column}가 INV-PEOPLE에 없어 업무 카드는 보내지 못했어요."
    if sent == "failed":
        return f"`{task}`를 만들었어요. {owner}에게 업무 카드를 보내지 못했어요 (DM이 막혀 있을 수 있어요). 직접 알려 주세요."
    return f"`{task}`를 만들어 {owner}에게 보냈어요."


def due_form(item: Item, channel: str, message: str) -> Form:
    return Form(cards.VIEW_TRIAGE_DUE, "기한을 적어 주세요", f"{item.n}. {item.title}"[:200],
                "예: 2026-12-24, 12/24, 다음 주 수요일", {"id": item.value, "channel": channel, "ts": message})


def triage_card(meeting: dict, items: list[Item], today: dt.date, owners: list[str], footer: str = "") -> Card:
    """One card per meeting: every item's state, and buttons for the first one still open."""
    mid = meeting.get("id", "")
    current = next((it for it in items if it.state == "open"), None)
    lines = ["담당과 기한을 고르면 업무 지시(TASK)를 만들어 담당자에게 보내요. 할 일이 아니면 [버림]."
             if current else "모두 정리했어요."]
    for it in items:
        if it.state == "done":
            lines.append(f"{it.n}. {it.title} → `{it.task}` {it.owner}, ~{it.due}")
        elif it.state == "dropped":
            lines.append(f"{it.n}. {it.title} → 버림")
        elif it is current:
            owner = (it.owner + (" (자원)" if it.owner == it.volunteer else "")) if it.owner else "고르기 전"
            due = (it.due + (f" ({it.due_text})" if it.due_text else "")) if it.due else "고르기 전"
            lines.append(f"**{it.n}. {it.title}** ← 지금 정할 일")
            lines.append(f"담당: {owner}   기한: {due}")
            if it.quote:
                lines.append(f"> {it.quote}")
        else:
            lines.append(f"{it.n}. {it.title}")
    buttons: list[Button] = []
    if current:
        v = current.value
        buttons += [Button(h, cards.TRIAGE_OWNER, f"{v}{SEP}{h}", "primary" if h == current.owner else None)
                    for h in owners[:MAX_OWNERS]]
        presets = fridays(today)
        buttons += [Button(label, cards.TRIAGE_DUE, f"{v}{SEP}{d.isoformat()}",
                           "primary" if d.isoformat() == current.due else None) for label, d in presets]
        typed = bool(current.due) and current.due not in {d.isoformat() for _, d in presets}
        buttons.append(Button("직접 입력" + (f" ({current.due[5:].replace('-', '/')})" if typed else ""),
                              cards.TRIAGE_DUE_ASK, v, "primary" if typed else None))
        buttons.append(Button("버림", cards.TRIAGE_DROP, v, "danger"))
    left = sum(1 for it in items if it.state == "open")
    title = f"**회의에서 담당·기한이 빠진 할 일** `{mid}` {meeting.get('title', '')}"
    return Card(f"회의 할 일 정리: {mid} {left}건 남음", title, tuple(lines), tuple(buttons), footer)


# --------------------------------------------------------------------------- bookkeeping

class TriageBook(StateDB):
    """Open items per meeting, in the bot's state db (never committed, like `store.State`)."""

    COLUMNS = [f.name for f in fields(Item)]

    TABLES = (
        "CREATE TABLE IF NOT EXISTS triage_meetings (meeting TEXT PRIMARY KEY, uploader TEXT NOT NULL,"
        " channel TEXT NOT NULL DEFAULT '', message TEXT NOT NULL DEFAULT '')",
        "CREATE TABLE IF NOT EXISTS triage_items (meeting TEXT NOT NULL, n INTEGER NOT NULL, "
        "title TEXT NOT NULL, detail TEXT, quote TEXT, volunteer TEXT, owner TEXT, due TEXT, "
        "due_text TEXT, state TEXT NOT NULL, task TEXT, PRIMARY KEY (meeting, n))",
    )

    def save(self, meeting: str, uploader: str, items: list[dict]) -> list[Item]:
        saved = [Item(meeting=meeting, n=n, **{k: v for k, v in it.items() if k in self.COLUMNS})
                 for n, it in enumerate(items, 1)]
        with self._db() as db:
            db.execute("DELETE FROM triage_items WHERE meeting = ?", (meeting,))
            db.execute("INSERT OR REPLACE INTO triage_meetings (meeting, uploader) VALUES (?, ?)", (meeting, uploader))
            db.executemany(f"INSERT INTO triage_items ({', '.join(self.COLUMNS)}) VALUES "
                           f"({', '.join('?' * len(self.COLUMNS))})",
                           [tuple(asdict(it).values()) for it in saved])
        return saved

    def items(self, meeting: str) -> list[Item]:
        with self._db() as db:
            rows = db.execute(f"SELECT {', '.join(self.COLUMNS)} FROM triage_items WHERE meeting = ? ORDER BY n",
                              (meeting,)).fetchall()
        return [Item(*[v if v is not None else "" for v in row]) for row in rows]

    def item(self, meeting: str, n: int) -> Item | None:
        return next((it for it in self.items(meeting) if it.n == n), None)

    def update(self, item: Item, **changes) -> None:
        for k, v in changes.items():
            setattr(item, k, v)
        with self._db() as db:
            db.execute(f"UPDATE triage_items SET {', '.join(f'{k} = ?' for k in changes)} WHERE meeting = ? AND n = ?",
                       (*changes.values(), item.meeting, item.n))

    def uploader(self, meeting: str) -> str:
        with self._db() as db:
            row = db.execute("SELECT uploader FROM triage_meetings WHERE meeting = ?", (meeting,)).fetchone()
        return row[0] if row else ""

    def card(self, meeting: str) -> tuple[str, str] | None:
        with self._db() as db:
            row = db.execute("SELECT channel, message FROM triage_meetings WHERE meeting = ?", (meeting,)).fetchone()
        return (row[0], row[1]) if row and row[0] and row[1] else None

    def set_card(self, meeting: str, channel: str, message: str) -> None:
        with self._db() as db:
            db.execute("UPDATE triage_meetings SET channel = ?, message = ? WHERE meeting = ?", (channel, message, meeting))


# --------------------------------------------------------------------------- the flow

class Triage:
    """Sends the card and applies picks. Permission and stale checks happen in actions.py first."""

    def __init__(self, store: RecordStore, people: People, messenger: Messenger, state_path: Path,
                 clock: Callable[[], dt.datetime], send_card: Callable[..., str]):
        self.store = store
        self.people = people
        self.messenger = messenger
        self.book = TriageBook(state_path)
        self.clock = clock
        self.send_card = send_card

    def find(self, value: str) -> Item | None:
        parsed = parse_value(value)
        return self.book.item(parsed[0], parsed[1]) if parsed else None

    def allowed(self, item: Item) -> list[str]:
        """Who may pick: the uploader, then the meeting owner."""
        loaded = self.store.read(item.meeting)
        owner = loaded[0].get("owner") if loaded else None
        return list(dict.fromkeys(h for h in (self.book.uploader(item.meeting), owner) if h))

    def owners(self) -> list[str]:
        return [p.handle for p in self.people.all() if p.active]

    def card(self, meeting_id: str, footer: str = "") -> Card:
        loaded = self.store.read(meeting_id)
        meeting = loaded[0] if loaded else {"id": meeting_id}
        return triage_card(meeting, self.book.items(meeting_id), self.clock().date(), self.owners(), footer)

    def offer(self, meeting_id: str, items: list[dict], uploader: str, user: str) -> str:
        """DM the uploader the card for a meeting's open items. Returns "sent" or "none"."""
        if not items or not self.store.read(meeting_id):
            return "none"
        self.book.save(meeting_id, uploader, items)
        sent = self.messenger.send_dm(user, self.card(meeting_id))
        self.book.set_card(meeting_id, sent.channel, sent.message)
        return "sent"

    def refresh(self, meeting_id: str, channel: str, message: str, note: str = "") -> None:
        where = (channel, message) if channel and message else self.book.card(meeting_id)
        if where:
            try:
                self.messenger.update(where[0], where[1], self.card(meeting_id, note))
            except Exception:   # the pick is saved; the card shows it at the next one
                log.warning("could not redraw the triage card of %s", meeting_id, exc_info=True)

    def apply(self, item: Item, action: str, choice: str, clicker: str, channel: str, message: str,
              due_text: str = "") -> tuple[str, list[str]]:
        """One pick on an open item. Returns ("ok" | "invalid", errors)."""
        note = ""
        today = self.clock().date()
        if action == cards.TRIAGE_DROP:
            self.book.update(item, state="dropped")
            note = f"{item.n}번은 버렸어요 ({clicker})."
        elif action == cards.TRIAGE_OWNER:
            person = self.people.by_handle(choice)
            if person is None or not person.active:
                return "invalid", [f"{choice}은(는) INV-PEOPLE의 현재 구성원이 아니에요."]
            self.book.update(item, owner=person.handle)
        elif action == cards.TRIAGE_DUE:
            try:
                due = dt.date.fromisoformat(choice)
            except ValueError:
                return "invalid", [f"기한 {choice!r}을(를) 읽지 못했어요."]
            if due < today:
                return "invalid", [f"{choice}는 지난 날짜예요. 기한을 다시 골라 주세요."]
            self.book.update(item, due=due.isoformat(), due_text=due_text)
        else:
            return "invalid", [f"알 수 없는 버튼이에요 ({action})."]
        if item.state == "open" and item.owner and item.due:
            errors, note = self._complete(item, clicker)
            if errors:
                return "invalid", errors
        self.refresh(item.meeting, channel, message, note)
        return "ok", []

    def _complete(self, item: Item, clicker: str) -> tuple[list[str], str]:
        """Create the TASK, link it to the meeting, send the owner the task card."""
        with self.store.doc_lock(item.meeting):   # two items of one meeting picked at once: both links stay
            return self._create_and_link(item, clicker)

    def _create_and_link(self, item: Item, clicker: str) -> tuple[list[str], str]:
        loaded = self.store.read(item.meeting)
        meeting, body = loaded if loaded else ({}, "")
        change = task_change(title=item.title, owner=item.owner, due=item.due, due_text=item.due_text,
                             quote=item.quote, detail=item.detail, source=item.meeting, clicker=clicker,
                             date=str(meeting.get("date") or self.clock().date().isoformat()))
        # a stop between these commits leaves the task made and the item open: the next pick goes on with that task
        task = next((str(t["id"]) for t in self.store.all_of("task") if loaded and t.get("source") == item.meeting
                     and (t.get("title"), t.get("owner"), str(t.get("due"))) == (item.title, item.owner, item.due)
                     and t.get("status") == "proposed" and t["id"] not in (meeting.get("tasks") or [])), None)
        if task is None:
            res = self.store.write([change], f"records: add {{ids}} (task) from {item.meeting}, owner and due picked "
                                             f"by {clicker}")
            if not res.ok:
                return res.errors, ""
            task = res.id
        notes = []
        if loaded:
            tasks = [t for t in (meeting.get("tasks") or []) if t] + [task]
            line = f"- [ ] {item.title} ({item.owner}, ~{item.due})"
            linked = self.store.update(item.meeting, {"tasks": tasks}, body=add_action_item(body, line),
                                       message=f"records: link {task} to {item.meeting}")
            if not linked.ok:
                log.warning("could not link %s to %s: %s", task, item.meeting, linked.errors)
                notes.append(f"회의록에 `{task}`를 잇지 못했어요 ({'; '.join(linked.errors)[:200]}).")
        self.book.update(item, state="done", task=task)
        notes.insert(0, sent_note(task, item.owner, self.send_card(task, new=True), self.messenger.id_column))
        return [], " ".join(notes)
