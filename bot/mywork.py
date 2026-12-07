"""'내 할 일' (my work) and the Monday weekly summary, delivered by the bot; `scripts/mywork.py` computes both.

- Slack: the App Home tab. `app_home_opened` on the home tab publishes the person's view (`views.publish`).
- Discord has no home tab: one pinned DM message per person, edited in place. Its message id is kept in
  the state db (`home_messages`); a deleted or unpinned message is sent and pinned again. The scheduler
  edits it every 30 minutes (an edit does not notify anyone); sending it the first time is a DM, so that
  waits for daytime and the person's quiet hours like any scheduler DM.
- `내 할 일` in a chat: the same view as a message, and the home tab or pinned message refreshed.
- Mondays at each person's brief time the scheduler DMs `mywork.py --weekly` when it lists anything.

The bot only runs the script and sends; nothing here reads or writes records. No LLM.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Callable

from .messenger import Card, Messenger
from .people import People
from .store import RecordStore, ScriptError

log = logging.getLogger(__name__)

SCRIPT = "mywork.py"
_lock = threading.Lock()   # one pinned message per person, whoever refreshes it


def has_items(data: dict) -> bool:
    return any(isinstance(v, list) and v for v in data.values())


class HomeMessages:
    """Where each person's pinned Discord message is, in the state db next to `store.State`'s tables."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS home_messages (handle TEXT PRIMARY KEY, channel TEXT NOT NULL, "
                       "message TEXT NOT NULL, at TEXT NOT NULL)")

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, handle: str) -> tuple[str, str] | None:
        with self._db() as db:
            row = db.execute("SELECT channel, message FROM home_messages WHERE handle = ?", (handle,)).fetchone()
        return (row[0], row[1]) if row else None

    def set(self, handle: str, channel: str, message: str) -> None:
        at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO home_messages (handle, channel, message, at) VALUES (?, ?, ?, ?)",
                       (handle, channel, message, at))


class MyWork:
    def __init__(self, store: RecordStore, people: People, messenger: Messenger, state_path: Path,
                 clock: Callable[[], dt.datetime]):
        self.store = store
        self.people = people
        self.messenger = messenger
        self.clock = clock
        self.homes = HomeMessages(state_path)

    @property
    def installed(self) -> bool:
        return (self.store.scripts / SCRIPT).exists()

    def _run(self, handle: str, *args: str) -> str:
        proc = self.store.run_script(SCRIPT, "--owner", handle, "--today", self.clock().date().isoformat(), *args,
                                     timeout=120)
        if proc.returncode != 0:
            raise ScriptError(f"{SCRIPT} failed: {(proc.stderr or proc.stdout).strip()[-500:]}")
        return proc.stdout.strip()

    # ---------------------------------------------------------------- the view

    def view(self, handle: str) -> Card:
        """The person's 내 할 일 as a card (the script's chat text; the first line is the title)."""
        stamp = f"{self.clock():%m-%d %H:%M} 기준. 버튼은 각 카드에서 눌러 주세요."
        if not self.installed:
            return Card("내 할 일", "**내 할 일**", (f"`scripts/{SCRIPT}`가 이 기록 레포에 없어요. 템플릿에서 가져와 "
                                                   "주세요.",), footer=stamp)
        title, *lines = self._run(handle, "--format", self.messenger.name).splitlines() or ["**내 할 일**"]
        return Card(f"내 할 일 {handle}", title, tuple(lines), footer=stamp)

    def refresh(self, handle: str, user: str, create: bool = True) -> str:
        """Show the view where the platform keeps it: "published" (Slack home tab), "updated" (pinned Discord
        message edited), "sent" (a new pinned message), "skipped" (none yet and `create` is False)."""
        if self.messenger.home_tab:
            self.messenger.publish_home(user, self.view(handle))
            return "published"
        with _lock:
            known = self.homes.get(handle)
            if not known and not create:
                return "skipped"
            card = self.view(handle)
            if known:
                try:
                    self.messenger.update(known[0], known[1], card)
                    return "updated"
                except Exception:  # deleted or unreachable: a new one replaces it
                    log.info("pinned view of %s is gone; sending a new one", handle, exc_info=True)
                    if not create:
                        return "skipped"
            sent = self.messenger.send_dm(user, card)
            self.homes.set(handle, sent.channel, sent.message)
            try:
                self.messenger.pin(sent.channel, sent.message)
            except Exception:  # still edited in place, only not pinned
                log.warning("could not pin the view of %s", handle, exc_info=True)
            return "sent"

    def home_opened(self, user: str) -> str:
        """Slack `app_home_opened` on the home tab."""
        person = self.people.by_user(user)
        if person is None:
            self.messenger.publish_home(user, Card(
                "aljal", "**aljal**", (f"아직 모르는 분이에요. `records/inventory/INV-PEOPLE.md`의 "
                                       f"`{self.messenger.id_column}` 칸에 `{user}`를 적어 주면 내 할 일을 보여 드릴게요.",)))
            return "unknown"
        return self.refresh(person.handle, user)

    # ---------------------------------------------------------------- weekly

    def weekly(self, handle: str) -> str:
        """The weekly summary in the platform's format, "" when it lists nothing (or the script is missing)."""
        if not self.installed:
            return ""
        data = json.loads(self._run(handle, "--weekly", "--format", "json") or "{}")
        return self._run(handle, "--weekly", "--format", self.messenger.name) if has_items(data) else ""
