"""Work a restart cut off: whoever waits for it hears once, or gets their card back.

A row goes into the bot's state db before the work and is removed when it ends, however it ends, so the rows of an
earlier process are what a stop or a kill cut off. `recover` goes through them once at start (scheduler.py). It never
runs a model again: the person decides. Team mode's turns have their own recovery (dispatcher.py), and so have a
thread preview's corrections (thread_tasks.py).

- a message being worked on (FLOWS): the person is told where they asked; the records it had made get their cards;
- a photo for [사진 보낼게요]: the expense waits for it again, or gets its new card when the photo was attached;
- "기록할까요?" pressed: the card gets its buttons back, unless a record was made;
- [고칠게요] submitted: the expense's card comes back with its buttons;
- a button on an approval or a task: when the record changed, the other people in it hear what it is now. They may
  hear it twice when the stop fell between their message and the row's removal.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import logging
import sqlite3
import uuid
from typing import TYPE_CHECKING

from . import cards
from .statedb import StateDB

if TYPE_CHECKING:
    from .actions import Actions

log = logging.getLogger(__name__)

KEEP = dt.timedelta(days=7)   # nobody waits any more for what was cut before that (the bot was off)
FLOWS = {"receipt": "영수증 읽기", "invoice": "증빙 읽기", "transcript": "녹취 정리", "audio": "녹음 정리",
         "card_statement": "카드 내역 맞추기", "task": "업무 기록", "approval": "품의 쓰기", "ask": "답변",
         "thread_tasks": "스레드 정리", "catchup": "놓친 대화 정리"}
AGAIN = "봇이 다시 시작되면서 하던 일({what})이 끊겼어요. 다시 말해 주세요. 파일이었다면 파일도 다시 보내 주세요."
SAVED = "봇이 다시 시작되면서 하던 일({what})이 끊겼어요. {ids}까지는 기록했고, 확인할 카드는 DM으로 보내요. 빠진 것이 있으면 말해 주세요."
DRAFTED = ("봇이 다시 시작되면서 하던 일이 끊겼어요. 지출 초안 {n}건은 만들었고, 확인할 카드는 쓴 사람에게 보내요. 같은 파일을 다시 보내 "
           "주시면 남은 것을 이어서 볼게요.")
OFFER_AGAIN = "기록하는 중에 봇이 다시 시작됐어요. 다시 눌러 주세요."
FIX_AGAIN = "`{id}`을(를) 고치는 중에 봇이 다시 시작됐어요. 카드를 확인하고, 고칠 것이 남았으면 [고칠게요]를 다시 눌러 주세요."
FOLLOWUP_AGAIN = "후속 메일 초안을 쓰는 중에 봇이 다시 시작됐어요. [후속 초안]을 다시 눌러 주세요."


class OpenWork(StateDB):
    """The rows. Bookkeeping must never stop the work itself: a locked or broken state db is only logged."""

    WAIT = 0.25   # seconds for a locked db: a press holds its document's lock meanwhile, and losing a row is the lesser harm
    RUN = uuid.uuid4().hex   # this process
    COLUMNS = ("key", "kind", "user", "channel", "reply_to", "docs", "ref", "run", "at")
    TABLES = (
        "CREATE TABLE IF NOT EXISTS open_work (platform TEXT NOT NULL, key TEXT NOT NULL, kind TEXT NOT NULL, "
        "user TEXT NOT NULL, channel TEXT NOT NULL, reply_to TEXT NOT NULL, docs TEXT NOT NULL, ref TEXT NOT NULL, "
        "run TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (platform, key))",
    )

    def __init__(self, path, platform: str):
        super().__init__(path)
        self.platform = platform
        self._ended: set[str] = set()   # keys whose row could not be removed: it goes with the next write

    @staticmethod
    def message_key(channel: str, message: str) -> str:
        return f"message:{channel}:{message}"

    @contextlib.contextmanager
    def during(self, kind: str, key: str, *, user: str, channel: str = "", reply_to: str | None = None,
               docs: tuple[str, ...] = (), ref: str = ""):
        self.begin(kind, key, user=user, channel=channel, reply_to=reply_to, docs=docs, ref=ref)
        try:
            yield
        finally:
            self.end(key)

    def begin(self, kind: str, key: str, *, user: str, channel: str = "", reply_to: str | None = None,
              docs: tuple[str, ...] = (), ref: str = "") -> None:
        self._ended.discard(key)
        self._write("INSERT OR REPLACE INTO open_work (platform, key, kind, user, channel, reply_to, docs, ref, run, "
                    "at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (self.platform, key, kind, user, channel, reply_to or "", " ".join(docs), ref, self.RUN,
                     self._now()))

    def made(self, key: str, doc_id: str) -> None:
        """The work made this record."""
        self._write("UPDATE open_work SET docs = trim(docs || ' ' || ?) WHERE platform = ? AND key = ?",
                    (doc_id, self.platform, key))

    def refer(self, key: str, ref: str) -> None:
        """What the work is about, when that is known only after it began."""
        self._write("UPDATE open_work SET ref = ? WHERE platform = ? AND key = ?", (ref, self.platform, key))

    def end(self, key: str) -> None:
        self._ended.add(key)
        self._write("DELETE FROM open_work WHERE platform = ? AND key = ?", (self.platform, key))

    def _write(self, sql: str, values: tuple) -> None:
        ended = list(self._ended)
        try:
            with self._db(self.WAIT) as db:
                db.execute(sql, values)
                db.executemany("DELETE FROM open_work WHERE platform = ? AND key = ?",
                               [(self.platform, key) for key in ended])
            self._ended.difference_update(ended)
        except sqlite3.Error:
            log.warning("could not note the open work", exc_info=True)

    def cut(self) -> list[dict]:
        """What earlier processes left open, oldest first."""
        since = (dt.datetime.now(dt.timezone.utc) - KEEP).isoformat(timespec="seconds")
        with self._db() as db:
            db.execute("DELETE FROM open_work WHERE at < ?", (since,))
            rows = db.execute(f"SELECT {', '.join(self.COLUMNS)} FROM open_work WHERE platform = ? AND run <> ? "
                              "ORDER BY at, rowid", (self.platform, self.RUN)).fetchall()
        return [dict(zip(self.COLUMNS, row)) for row in rows]


def snapshot(doc: dict) -> str:
    """What a button changes on an approval or a task: the same after a stop means it wrote nothing."""
    return "|".join(str(doc.get(k) or "") for k in ("status", "owner", "approver", "due"))


def recover(actions: "Actions") -> None:
    """At start, once the messenger is connected."""
    actions.threads.recover()
    for row in actions.work.cut():
        try:
            if actions.people.by_user(row["user"]) is not None:   # someone who left waits for nothing
                _recover_one(actions, row)
        except Exception:  # kept for the next start; the others are still told
            log.exception("could not recover %s %s", row["kind"], row["key"])
            continue
        actions.work.end(row["key"])


def _recover_one(a: "Actions", row: dict) -> None:
    kind, docs = row["kind"], row["docs"].split()
    if kind == "button":
        with a.store.doc_lock(docs[0]):
            _tell(a, docs[0], row)
        return
    if kind == "fix":
        with a.store.doc_lock(docs[0]):
            a.send_card(docs[0])
        a.messenger.send_dm(row["user"], FIX_AGAIN.format(id=docs[0]))
        return
    if kind == "followup":
        a.messenger.send_dm(row["user"], FOLLOWUP_AGAIN)
        return
    if kind in ("receipt", "invoice") and row["ref"] and row["ref"] not in docs:
        docs += _photo(a, row["ref"], row["user"])
    for doc_id in docs:
        if a.state.card(doc_id) is None:
            a.try_card(doc_id)
    if kind == "cards":
        return
    if kind == "offer" and not docs:
        a.proactive.reopen(row["ref"], OFFER_AGAIN)
        return
    what = FLOWS.get(kind, "기록")
    if kind == "card_statement" and docs:   # up to a hundred, most of them other people's
        a.messenger.post(row["channel"], DRAFTED.format(n=len(docs)), row["reply_to"] or None)
        return
    text = SAVED.format(what=what, ids=", ".join(f"`{d}`" for d in docs)) if docs else AGAIN.format(what=what)
    a.messenger.post(row["channel"], text, row["reply_to"] or None)


def _photo(a: "Actions", doc_id: str, user: str) -> list[str]:
    """[사진 보낼게요] was pressed for this expense and the photo was being read. Attached already: the expense, whose
    old card asks for a photo. Not yet: it waits for one again, or the next photo would make a second expense."""
    loaded = a.store.read(doc_id)
    if not loaded or loaded[0].get("status") != "needs_info":
        return []
    if loaded[0].get("attachment"):
        a.state.forget_card(doc_id)
        return [doc_id]
    a.state.wait_photo_again(user, doc_id)
    return []


def _tell(a: "Actions", doc_id: str, row: dict) -> None:
    """The people a button's own messages would have reached: a card for who has to act now, a line for the rest."""
    loaded = a.store.read(doc_id)
    if not loaded or snapshot(loaded[0]) == row["ref"]:
        return
    doc, body = loaded
    waits = a.card_for(doc, body)
    others = dict.fromkeys(h for h in (doc.get("approver"), doc.get("owner"), doc.get("requested_by"))
                           if h and not a.people.is_person(row["user"], h))
    for handle in others:
        if waits and waits[0] == handle:
            a.try_card(doc_id, new=True)
        else:
            a.notify(handle, f"봇이 다시 시작되느라 늦게 알려 드려요. {_state(doc)}")


def _state(doc: dict) -> str:
    if doc.get("type") == "approval":
        by = doc.get("decided_by")
        now = {"approved": f"승인됐어요 ({by})", "purchased": f"승인됐어요 ({by})", "rejected": f"반려됐어요 ({by})",
               "requested": f"1차 승인됐어요. {doc.get('approver')}의 승인을 기다려요"}
        return f"`{doc['id']}` {doc.get('title', '')} 품의가 {now.get(doc.get('status'), '바뀌었어요')}."
    status = cards.TASK_STATUS.get(doc.get("status"), doc.get("status"))
    return f"`{doc['id']}` {doc.get('title', '')}: {status}, 담당 {doc.get('owner')}, 기한 {doc.get('due')}."
