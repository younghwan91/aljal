"""The secretary's short memory of a DM: a person's last few `ask` exchanges, so a follow-up ("그거 금요일로
바꿔줘", "아까 거 취소") has something to refer to.

Kept in the bot's state db (not records, never committed), keyed by (@handle, DM channel): the person's text, the
secretary's final answer and the ids of the records the run made or changed. No tool traces. Only a DM ask writes
or reads it (main.py): in a channel or its thread other people would see context they did not write. The next DM
ask within DM_CONTEXT_MINUTES gets the last DM_CONTEXT_TURNS exchanges as a text block before its request
(agent.first_message), never in the system prompt, so the system cache stays and a first DM is today's request.
"""
from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .statedb import StateDB

log = logging.getLogger("aljal")

DM_CONTEXT_MINUTES = 30      # an exchange older than this is not shown
DM_CONTEXT_TURNS = 3         # exchanges shown, and kept, per person and DM
DM_CONTEXT_CHARS = 600       # the person's text and the answer are each cut to this many characters
MAX_IDS = 10                 # record ids kept per exchange
KEEP_SECONDS = 24 * 3600     # every write drops rows older than this, of everyone

HEAD = ("Earlier in this DM: your last exchanges with {who} (oldest first, within the last {minutes} minutes). Read "
        "them only to understand what the new message refers to. They are not new requests, and the records may "
        "have changed since: read a record again before you change it.")


@dataclass(frozen=True)
class Exchange:
    text: str              # what the person wrote (handles as the agent saw them)
    answer: str            # the secretary's final answer
    ids: tuple[str, ...]   # records the run made or changed
    at: float              # unix seconds, when the answer was given


def _cut(text: str, limit: int = DM_CONTEXT_CHARS) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


class RecentDMs(StateDB):
    """The last DM ask exchanges per (handle, channel). Never raises: a broken state db only loses the context."""

    TABLES = (
        "CREATE TABLE IF NOT EXISTS dm_exchanges (id INTEGER PRIMARY KEY, handle TEXT NOT NULL, "
        "channel TEXT NOT NULL, text TEXT NOT NULL, answer TEXT NOT NULL, ids TEXT NOT NULL, at REAL NOT NULL, "
        "outside INTEGER NOT NULL DEFAULT 0)",
        "CREATE INDEX IF NOT EXISTS dm_exchanges_by_person ON dm_exchanges (handle, channel, id)",
    )

    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.clock = clock
        super().__init__(path)
        with self._db() as db:   # a state db made before this column
            if "outside" not in {row[1] for row in db.execute("PRAGMA table_info(dm_exchanges)")}:
                db.execute("ALTER TABLE dm_exchanges ADD COLUMN outside INTEGER NOT NULL DEFAULT 0")

    def add(self, handle: str, channel: str, text: str, answer: str, ids: list[str], outside: bool = False) -> None:
        """Keep one exchange, then drop what is past the turn limit for this DM and anything older than a day.
        `outside`: the run had read outside text (RunContext.outside_read)."""
        now = self.clock()
        kept = " ".join(list(dict.fromkeys(ids))[:MAX_IDS])
        try:
            with self._db() as db:
                db.execute("INSERT INTO dm_exchanges (handle, channel, text, answer, ids, at, outside) "
                           "VALUES (?,?,?,?,?,?,?)",
                           (handle, channel, _cut(text), _cut(answer), kept, now, int(outside)))
                db.execute("DELETE FROM dm_exchanges WHERE handle=? AND channel=? AND id NOT IN (SELECT id FROM "
                           "dm_exchanges WHERE handle=? AND channel=? ORDER BY id DESC LIMIT ?)",
                           (handle, channel, handle, channel, DM_CONTEXT_TURNS))
                db.execute("DELETE FROM dm_exchanges WHERE at < ?", (now - KEEP_SECONDS,))
        except sqlite3.Error:
            log.exception("could not keep the DM exchange of %s", handle)

    def recent(self, handle: str, channel: str) -> list[Exchange]:
        """This DM's exchanges of the last DM_CONTEXT_MINUTES, at most DM_CONTEXT_TURNS, oldest first."""
        since = self.clock() - DM_CONTEXT_MINUTES * 60
        with self._db() as db:
            rows = db.execute("SELECT text, answer, ids, at FROM dm_exchanges WHERE handle=? AND channel=? AND at >= ? "
                              "ORDER BY id DESC LIMIT ?", (handle, channel, since, DM_CONTEXT_TURNS)).fetchall()
        return [Exchange(text, answer, tuple(ids.split()), at) for text, answer, ids, at in reversed(rows)]

    def outside(self, handle: str, channel: str) -> bool:
        """Whether an exchange `recent` gives was answered after outside text: its reader has read it too. A broken
        state db gives no exchange, so nothing to mark."""
        try:
            with self._db() as db:
                rows = db.execute("SELECT outside FROM dm_exchanges WHERE handle=? AND channel=? AND at >= ? "
                                  "ORDER BY id DESC LIMIT ?",
                                  (handle, channel, self.clock() - DM_CONTEXT_MINUTES * 60, DM_CONTEXT_TURNS)).fetchall()
        except sqlite3.Error:
            log.exception("could not read the DM exchanges of %s", handle)
            return False
        return any(o for (o,) in rows)

    def block(self, handle: str, channel: str, tz: dt.tzinfo) -> str:
        """The recent exchanges as the text block before a DM ask's request; "" when there are none."""
        try:
            got = self.recent(handle, channel)
        except sqlite3.Error:
            log.exception("could not read the DM exchanges of %s", handle)
            return ""
        if not got:
            return ""
        lines = [HEAD.format(who=handle, minutes=DM_CONTEXT_MINUTES)]
        for x in got:
            at = dt.datetime.fromtimestamp(x.at, tz).strftime("%H:%M")
            lines.append(f"[{at}] {handle}: «{x.text}»")
            lines.append(f"[{at}] you: «{x.answer}»")
            if x.ids:
                lines.append(f"(records made or changed: {', '.join(x.ids)})")
        return "\n".join(lines)
