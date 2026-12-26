"""Thread -> several tasks at once.

Someone mentions the bot with "정리" inside a thread (a Slack thread; a Discord thread or reply
chain). The bot reads that conversation back (`Messenger.read_conversation`), and the agent lists
the tasks in it with its `propose_tasks` tool: what, the owner as an INV-PEOPLE handle, the due
date. A name the agent cannot match is asked about (`ask_user`), never guessed; if it stays unknown,
the item keeps the name as written (`owner_name`) and no owner. The bot then posts ONE preview card
in the thread: every item, and [모두 만들기] [고치기] [버림].

Only the person who asked may press them (checked here, in code, like every handler in actions.py):
- [모두 만들기], shown only when every item has an owner and a due date: the code creates every TASK
  in one commit (status proposed, `requested_by` the clicker, `source` the platform, `quote` the
  message it came from), and each owner gets the usual task card.
- [고치기] (form): the agent redoes the list from the person's words and the same thread (a fresh
  read), and the card is redrawn in place.
- [버림]: nothing is created.

The meeting triage card (triage.py) shares the item checks (`clean_item`) and the TASK it writes
(`task_change`). A preview is bookkeeping in the bot's state db (`thread_previews`), not a record.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Collection

from . import cards, textguard, triage
from .messenger import MENTION, Button, Card, Click, Form, Said, Submission
from .people import People
from .statedb import StateDB

if TYPE_CHECKING:
    from .actions import Actions

log = logging.getLogger(__name__)

MAX_ITEMS = triage.MAX_ITEMS
MAX_MESSAGES = 200        # read at most this many messages of a thread
MAX_CHARS = 20000         # and give the agent at most this much of it (the first message, then the latest)
MAX_CARD = 1700           # characters of a preview's lines: Slack shows 2900 of a card and NAVER WORKS 2000
MIN_ROOM = 90             # but at least this many for each item's detail and quote
MAX_DETAIL = 450          # and no more of one detail (a KakaoWork text block holds 500)
SAID_BY = {"stranger": "(INV-PEOPLE에 없는 사람의 말)", "unknown": "(누구의 말인지 확인 못 함)"}
STATES = {"open": "", "fixing": "고치는 중이에요", "created": "이미 만들었어요", "dropped": "이미 버렸어요"}


# --------------------------------------------------------------------------- the conversation as text

@dataclass(frozen=True)
class ReadBack:
    """A conversation as the agent reads it, and the messages in it by who wrote them."""
    text: str
    known: tuple[str, ...] = ()       # of people in INV-PEOPLE
    strangers: tuple[str, ...] = ()   # of anyone else


def transcript(said: list[Said], people: People, tz: dt.tzinfo, skip: str = "") -> str:
    """The text of `read_back`."""
    return read_back(said, people, tz, skip).text


def read_back(said: list[Said], people: People, tz: dt.tzinfo, skip: str = "") -> ReadBack:
    """The conversation for the agent, oldest first: `[12/07 14:03] @jun: 견적서는 제가 금요일까지 보낼게요`.
    People are INV-PEOPLE handles where known; bot messages and the message `skip` (the request) are left out."""
    def who(user: str) -> str:
        return people.handle_for(user) or f"<@{user}>(INV-PEOPLE에 없음)"

    def result(kept: list[tuple[str, str, bool]], *note: str) -> ReadBack:
        lines = [line for line, _, _ in kept]
        return ReadBack("\n".join([*lines[:1], *note, *lines[1:]]), tuple(t for _, t, known in kept if known),
                        tuple(t for _, t, known in kept if not known))

    lines: list[tuple[str, str, bool]] = []   # (line, message, whether its author is in INV-PEOPLE)
    for m in said if len(said) <= MAX_MESSAGES else [said[0], *said[-(MAX_MESSAGES - 1):]]:
        if m.bot or (skip and m.id == skip) or not m.text.strip():
            continue
        when = dt.datetime.fromtimestamp(m.time, tz).strftime("%m/%d %H:%M") if m.time else "--/-- --:--"
        text = _plain(MENTION.sub(lambda x: who(x.group(1)), m.text))
        lines.append((f"[{when}] {who(m.user)}: {text}", text, people.by_user(m.user) is not None))
    if sum(len(x[0]) + 1 for x in lines) <= MAX_CHARS:
        return result(lines)
    keep, size = [], len(lines[0][0]) + 40
    for line in reversed(lines[1:]):
        if size + len(line[0]) + 1 > MAX_CHARS:
            break
        keep.append(line)
        size += len(line[0]) + 1
    cut = len(lines) - 1 - len(keep)
    return result([lines[0], *reversed(keep)], f"(… 중간 메시지 {cut}개 생략 …)")


def _plain(text: str) -> str:
    """A message as one line that cannot close the prompt's block."""
    return " ".join(textguard.untagged(text).split())


# --------------------------------------------------------------------------- the agent's list

def clean_items(args: dict, people: People, today: dt.date) -> list[dict]:
    """Check the agent's `propose_tasks` arguments. Raises ValueError with a message for the agent."""
    raw = args.get("items")
    if not isinstance(raw, list):
        raise ValueError("items must be a list (an empty list when the thread has no tasks)")
    if len(raw) > MAX_ITEMS:
        raise ValueError(f"at most {MAX_ITEMS} items; keep the ones that are real work for one person")
    out = []
    for i, it in enumerate(raw, 1):
        item = triage.clean_item(it, i, people, today, unknown="ask_user who it is, or pass the name as written "
                                                                "in owner_name and leave owner out")
        name = " ".join(str((it if isinstance(it, dict) else {}).get("owner_name") or "").split())[:40]
        if item["owner"]:
            name = ""
        elif name:
            known = [p for p in people.all() if p.active and name.lstrip("@") in (p.handle.lstrip("@"), p.name,
                                                                                  *p.called)]
            if len(known) == 1:
                raise ValueError(f"item {i}: {name} is {known[0].handle} in INV-PEOPLE; put that in owner")
        # the title and the deadline words are shown whole on the card, so what is made is what was seen
        out.append({**item, "title": item["title"][:80], "due_text": item["due_text"][:30], "owner_name": name,
                    "task": ""})
    return out


def mark(items: list[dict], read: ReadBack, before: Collection[dict] = ()) -> None:
    """Sets on each item whether the list was made from words of someone not in INV-PEOPLE (`outside`: its TASK gets
    cards.OUTSIDE_LINE) and, if so, whose the item's own message is (`said_by`, a key of SAID_BY; "" for a person in
    INV-PEOPLE). `before` is the list the agent changed: its mark stays, whatever has gone from the thread since."""
    outside = bool(read.strangers) or any(it.get("outside") for it in before)
    for it in items:
        it["outside"], it["said_by"] = outside, _said_by(it["quote"], read) if outside else ""


def _said_by(quote: str, read: ReadBack) -> str:
    quote = _plain(quote).strip("\"'“”‘’«»… ")
    if quote and any(quote in text for text in read.strangers):
        return "stranger"
    return "" if quote and any(quote in text for text in read.known) else "unknown"


def found_line(items: list[dict], again: bool = False) -> str:
    """What the bot says about the list (`again`: after [고치기]). None of the model's words are in it."""
    if not items:
        return "할 일을 찾지 못했어요."
    out = [f"할 일 목록을 다시 정리했어요. 할 일은 {len(items)}개예요." if again else f"할 일 {len(items)}개를 찾았어요."]
    if gaps := sum(1 for it in items if not (it["owner"] and it["due"])):
        out.append(f"담당이나 기한이 빈 것이 {gaps}개 있어요.")
    if strange := sum(1 for it in items if it.get("said_by")):
        out.append(f"INV-PEOPLE에 없는 사람의 말에서 나왔을 수 있는 것이 {strange}개 있으니 카드에서 확인해 주세요.")
    return " ".join(out)


def missing(items: list[dict], people: People, today: dt.date) -> list[str]:
    """What keeps [모두 만들기] from creating the items as they are, one line each ([] when nothing)."""
    out = []
    for n, it in enumerate(items, 1):
        person = people.by_handle(it.get("owner"))
        if not it.get("owner"):
            out.append(f"{n}번 담당" + (f" ({it['owner_name']}?)" if it.get("owner_name") else ""))
        elif person is None or not person.active:
            out.append(f"{n}번 담당 {it['owner']}은(는) 지금 구성원이 아니에요")
        if not it.get("due"):
            out.append(f"{n}번 기한")
        elif it["due"] < today.isoformat():
            out.append(f"{n}번 기한 {it['due']}이 지났어요")
    return out


# --------------------------------------------------------------------------- the card

def _item_line(n: int, it: dict) -> str:
    if it.get("task"):
        return f"{n}. {it['title']} → `{it['task']}` {it['owner']}, ~{it['due']}"
    owner = it.get("owner") or (f"{it['owner_name']}? (INV-PEOPLE에 없음)" if it.get("owner_name") else "담당 ?")
    due = (f"~{it['due']}" + (f" ({it['due_text']})" if it.get("due_text") else "")) if it.get("due") else "기한 ?"
    return f"{n}. **{it['title']}** — {owner}, {due}"


def _words(it: dict, room: int) -> list[str]:
    """What else the TASK will hold, in about `room` characters: the detail (what is cut is said) and the message it
    came from, with whose it is when that is nobody in INV-PEOPLE."""
    quote, detail = (it.get("quote") or "")[:min(100, room // 3)], it.get("detail") or ""
    said_by = SAID_BY.get(it.get("said_by") or "", "")
    out = []
    if detail:
        shown = min(MAX_DETAIL, room - len(quote) - len(said_by))
        out.append("내용: " + (detail if len(detail) <= shown
                             else f"{detail[:shown - 20]}… ({len(detail)}자 중 {shown - 20}자만 보여요)"))
    if quote or said_by:
        out.append("> " + " ".join(x for x in (quote, said_by) if x))
    return out


def _made_before(it: dict, made: Collection[dict]) -> str:
    """The TASK of an item in `made` for the same person that has this one's title or rests on the same message, or ""."""
    def same(key: str, x: dict) -> bool:
        a, b = ("".join(str(i.get(key) or "").split()) for i in (it, x))
        return bool(a) and a == b
    return next((x["task"] for x in made if same("owner", x) and (same("title", x) or same("quote", x))), "")


def preview_card(preview: dict, today: dt.date, people: People, footer: str = "",
                 made: Collection[dict] = ()) -> Card:
    """`made`: items this thread's earlier previews made. Every item, then [모두 만들기] (when nothing is missing) [고치기] [버림] while the preview is open."""
    items, state, pid = preview["items"], preview["state"], str(preview["id"])
    gaps = missing(items, people, today) if state in ("open", "fixing") else []
    if state == "created":
        head = "업무 지시(TASK)를 만들어 담당자에게 보냈어요."
    elif state == "dropped":
        head = "버린 미리보기예요. 아무것도 만들지 않았어요."
    elif not items:
        head = "할 일을 찾지 못했어요. 빠진 게 있으면 [고치기]로 알려 주세요."
    elif gaps:
        head = f"채울 것: {', '.join(gaps)}. [고치기]로 알려 주시면 다시 정리해요."
    else:
        head = "[모두 만들기]를 누르면 업무 지시(TASK)를 만들어 담당자에게 보내요. 틀린 곳은 [고치기]로 알려 주세요."
    lines = [head]
    if state in ("open", "fixing") and any(it.get("outside") for it in items):
        lines.append(f"INV-PEOPLE에 없는 사람의 말도 읽고 찾은 목록이라, 만드는 업무에 '{cards.OUTSIDE_LINE}' 줄이 붙어요.")
    if state in ("open", "fixing") and (same := [f"{n}번 `{task}`" for n, it in enumerate(items, 1)
                                                 if (task := _made_before(it, made))]):
        lines.append(f"이 스레드에서 이미 만든 업무와 같아 보여요: {', '.join(same)}. 두 번 만들지 않으려면 [고치기]로 빼 주세요.")
    heads = [_item_line(n, it) for n, it in enumerate(items, 1)]
    room = max((MAX_CARD - sum(map(len, lines + heads))) // max(len(items), 1), MIN_ROOM)   # for each item's words
    for line, it in zip(heads, items):
        lines.append(line)
        if not it.get("task") and state != "dropped":
            lines += _words(it, room)
    buttons: tuple[Button, ...] = ()
    if state == "open":
        buttons = ((() if gaps or not items else (Button("모두 만들기", cards.THREAD_CREATE, pid, "primary"),))
                   + (Button("고치기", cards.THREAD_FIX, pid), Button("버림", cards.THREAD_DROP, pid, "danger")))
    title = f"**스레드에서 찾은 할 일 {len(items)}개**" + (f" (요청: {preview['asker']})" if preview.get("asker") else "")
    return cards.no_links(Card(f"스레드 할 일 {len(items)}개 미리보기", title, tuple(lines), buttons, footer))


def fix_form(pid: str, channel: str, message: str) -> Form:
    return Form(cards.VIEW_THREAD_FIX, "무엇을 고칠까요?", "고칠 내용", "예: 2번 담당은 @seoyeon, 기한은 다음 주 수요일. 3번은 빼 주세요",
                {"id": pid, "channel": channel, "ts": message})


# --------------------------------------------------------------------------- bookkeeping

class ThreadBook(StateDB):
    """Previews in the bot's state db (never committed, like `store.State`)."""

    COLUMNS = ("id", "asker", "channel", "conversation", "thread", "reply_to", "card_channel", "card_message",
               "state", "items")

    TABLES = (
        "CREATE TABLE IF NOT EXISTS thread_previews (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "asker TEXT NOT NULL, channel TEXT NOT NULL, conversation TEXT NOT NULL, thread TEXT, "
        "reply_to TEXT, card_channel TEXT NOT NULL DEFAULT '', card_message TEXT NOT NULL DEFAULT '', "
        "state TEXT NOT NULL, items TEXT NOT NULL, at TEXT NOT NULL)",
    )

    def add(self, asker: str, channel: str, conversation: str, thread: str | None, reply_to: str | None,
            items: list[dict]) -> int:
        with self._db() as db:
            cur = db.execute("INSERT INTO thread_previews (asker, channel, conversation, thread, reply_to, state, "
                             "items, at) VALUES (?, ?, ?, ?, ?, 'open', ?, ?)",
                             (asker, channel, conversation, thread or "", reply_to or "",
                              json.dumps(items, ensure_ascii=False),
                              self._now()))
            return int(cur.lastrowid)

    def get(self, pid: str | int) -> dict | None:
        if not str(pid).isdigit():
            return None
        with self._db() as db:
            row = db.execute(f"SELECT {', '.join(self.COLUMNS)} FROM thread_previews WHERE id = ?",
                             (int(pid),)).fetchone()
        if not row:
            return None
        out = dict(zip(self.COLUMNS, row))
        out["items"] = json.loads(out["items"])
        return out

    def tasks(self) -> set[str]:
        """The TASKs previews have made."""
        with self._db() as db:
            rows = db.execute("SELECT items FROM thread_previews WHERE state = 'created'").fetchall()
        return {it["task"] for (items,) in rows for it in json.loads(items) if it.get("task")}

    def made_in(self, channel: str, conversation: str) -> list[dict]:
        """The items of this conversation that earlier previews made into TASKs."""
        with self._db() as db:
            rows = db.execute("SELECT items FROM thread_previews WHERE state = 'created' AND channel = ? AND "
                              "conversation = ?", (channel, conversation)).fetchall()
        return [it for (items,) in rows for it in json.loads(items) if it.get("task")]

    def fixing(self) -> list[int]:
        with self._db() as db:
            return [i for (i,) in db.execute("SELECT id FROM thread_previews WHERE state = 'fixing'")]

    def set(self, pid: str | int, **changes) -> None:
        if "items" in changes:
            changes["items"] = json.dumps(changes["items"], ensure_ascii=False)
        with self._db() as db:
            db.execute(f"UPDATE thread_previews SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                       (*changes.values(), int(pid)))


# --------------------------------------------------------------------------- the buttons

Redo = Callable[[dict, str, str], "list[dict] | None"]   # (preview, user id, the correction) -> new items


class ThreadTasks:
    """Posts the preview and handles its three buttons, on Actions' helpers (refusals, cards, lock)."""

    def __init__(self, actions: Actions):
        self.a = actions
        self.book = ThreadBook(actions.state.path)
        self.redo: Redo | None = None   # main.Secretary: the agent run behind [고치기]

    def clicks(self) -> dict[str, Callable[[str, Click], str]]:
        return {cards.THREAD_CREATE: self.create_all, cards.THREAD_FIX: self.ask_fix, cards.THREAD_DROP: self.drop}

    def forms(self) -> dict[str, Callable[[Submission, str], str]]:
        return {cards.VIEW_THREAD_FIX: self.fix_submit}

    def _today(self) -> dt.date:
        return self.a.clock().date()

    def card(self, preview: dict, footer: str = "") -> Card:
        made = [it for it in self.book.made_in(preview["channel"], preview["conversation"])
                if self.a.store.read(it["task"])]
        return preview_card(preview, self._today(), self.a.people, footer, made)

    def offer(self, asker: str, channel: str, conversation: str, thread: str | None, reply_to: str | None,
              items: list[dict]) -> str:
        """Post the preview where the request was (the thread). Returns its number."""
        pid = self.book.add(asker, channel, conversation, thread, reply_to, items)
        sent = self.a.messenger.post(channel, self.card(self.book.get(pid)), reply_to)
        self.book.set(pid, card_channel=sent.channel, card_message=sent.message)
        return str(pid)

    def _check(self, value: str, user: str, refuse: Callable[[str], None]):
        """(outcome, None) unless `user` asked for this open preview, else (None, preview)."""
        preview = self.book.get(value)
        if preview is None:
            refuse("이 미리보기를 찾을 수 없어요 (오래된 카드일 수 있어요).")
            return "missing", None
        if not self.a.people.is_person(user, preview["asker"]):
            refuse(f"이 버튼은 {preview['asker']}만 누를 수 있어요 (정리를 부탁한 사람).")
            return "denied", None
        if preview["state"] != "open":
            refuse(f"이 미리보기는 {STATES.get(preview['state'], preview['state'])}.")
            return "stale", None
        return None, preview

    def _redraw(self, preview: dict, footer: str, close: bool = False) -> None:
        """Redraw the preview where it was posted (never where a click or form says it is)."""
        if preview["card_channel"] and preview["card_message"]:
            card = self.card(preview)
            self.a.redraw(preview["card_channel"], preview["card_message"],
                          card.closed(footer) if close else card.noted(footer))

    def create_all(self, value: str, click: Click) -> str:
        outcome, preview = self._check(value, click.user, lambda t: self.a.messenger.reply_private(click, t))
        if outcome:
            return outcome
        items, today = preview["items"], self._today()
        gaps = missing(items, self.a.people, today)
        if gaps or not items:
            self.a.messenger.reply_private(click, f"아직 만들 수 없어요. 채울 것: {', '.join(gaps) or '할 일'}. "
                                                  "[고치기]로 알려 주세요.")
            return "invalid"
        clicker = self.a.people.handle_for(click.user)
        changes = [triage.task_change(title=it["title"], owner=it["owner"], due=it["due"], due_text=it["due_text"],
                                      quote=it["quote"], detail=it["detail"], source=self.a.messenger.name,
                                      date=today.isoformat(), clicker=clicker, outside=bool(it.get("outside")))
                   for it in items]
        self._link_made(items, clicker)
        todo = [(it, change) for it, change in zip(items, changes) if not it["task"]]
        if todo:
            res = self.a.store.write([change for _, change in todo],
                                     f"records: add {{ids}} (task) from a {self.a.messenger.label} thread, "
                                     f"confirmed by {clicker}")
            if not res.ok:
                return self.a._invalid(click, res.errors)
            for (it, _), task in zip(todo, res.ids):
                it["task"] = task
        notes = []
        with self.a.work.during("cards", f"thread:{preview['id']}", user=click.user,
                                docs=tuple(it["task"] for it in items)):
            self.book.set(preview["id"], state="created", items=items)   # first: another press must not make them again
            preview.update(state="created", items=items)
            for it in items:
                sent = self.a.try_card(it["task"], new=True)
                if self.a.not_sent(sent, it["owner"]):
                    notes.append(triage.sent_note(it["task"], it["owner"], sent, self.a.messenger.id_column,
                                                  self.a.people.unreachable_by(it["owner"])))
        self._redraw(preview, " ".join([f"모두 만들었어요 — {clicker}, {self.a._stamp()}."] + notes), close=True)
        return "ok"

    def _link_made(self, items: list[dict], clicker: str) -> None:
        """Put in each item the TASK an earlier press made for it when a stop, or a locked state db, kept that from
        the preview: the clicker's, still proposed, on no other preview and never sent as a card."""
        def key(title, owner, due, quote) -> tuple[str, ...]:   # quotation marks may be stored changed
            return tuple(re.sub(r"[\s\"']", "", str(x or "")) for x in (title, owner, due, quote))
        listed = self.book.tasks()
        free = [t for t in self.a.store.all_of("task")
                if t.get("status") == "proposed" and t.get("source") == self.a.messenger.name
                and t.get("requested_by") == clicker and t["id"] not in listed and self.a.state.card(t["id"]) is None]
        for it in items:
            wanted = key(it["title"], it["owner"], it["due"], it["quote"])
            task = next((t for t in free if key(*(t.get(k) for k in ("title", "owner", "due", "quote"))) == wanted), None)
            if task:
                free.remove(task)
                it["task"] = str(task["id"])

    def drop(self, value: str, click: Click) -> str:
        outcome, preview = self._check(value, click.user, lambda t: self.a.messenger.reply_private(click, t))
        if outcome:
            return outcome
        self.book.set(preview["id"], state="dropped")
        preview["state"] = "dropped"
        self._redraw(preview, f"버림 — {self.a.people.handle_for(click.user)}, {self.a._stamp()}", close=True)
        return "ok"

    def ask_fix(self, value: str, click: Click) -> str:
        outcome, preview = self._check(value, click.user, lambda t: self.a.messenger.reply_private(click, t))
        if outcome:
            return outcome
        self.a.messenger.open_form(click, fix_form(str(preview["id"]), click.channel, click.message))
        return "modal"

    def fix_submit(self, sub: Submission, text: str) -> str:
        # check and mark as one step; the agent's run goes to the background
        with self.a.store.doc_lock(sub.meta.get("id", "")):   # the same key as the clicks on it
            outcome, preview = self._check(sub.meta.get("id", ""), sub.user, sub.reject)
            if outcome:
                return outcome
            if self.redo is None:
                sub.reject("지금은 고칠 수 없어요. 잠시 뒤에 다시 해 주세요.")
                return "invalid"
            sub.accept()
            self.book.set(preview["id"], state="fixing")
        words = " ".join(text.split())[:500]
        preview["state"] = "fixing"
        self._redraw(preview, f"고치는 중: {words[:200]}")
        self.a.background(lambda: self._redo(preview, sub.user, words))
        return "ok"

    def recover(self) -> None:
        """At start: a preview whose correction a restart cut off opens again, with its buttons."""
        for pid in self.book.fixing():
            self.book.set(pid, state="open")
            self._redraw(self.book.get(pid), "고치는 중에 봇이 다시 시작됐어요. [고치기]를 다시 눌러 주세요.")

    def _redo(self, preview: dict, user: str, words: str) -> None:
        items, note = None, "고치지 못했어요. 다시 [고치기]를 눌러 주세요."
        try:
            items = self.redo(preview, user, words)
        except Exception:  # the old list stays usable
            log.exception("redoing thread preview %s failed", preview["id"])
        if items is not None:
            note = f"고쳤어요 — {self.a._stamp()}"
        preview.update(state="open", items=items if items is not None else preview["items"])
        self.book.set(preview["id"], state="open", items=preview["items"])
        self._redraw(preview, note)
