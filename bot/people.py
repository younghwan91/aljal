"""Handles <-> chat users, read from records/inventory/INV-PEOPLE.md.

The register's `## 목록` table has a `Slack ID` column (`U…`) and a `Discord ID` column
(17-20 digits); either may be empty.
Columns are read by name, so a company copy that has not added the column yet
still loads; people without an id for the running platform simply cannot be
reached or press buttons.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path

PEOPLE_PATH = Path("records") / "inventory" / "INV-PEOPLE.md"
SLACK_ID = re.compile(r"^[UW][A-Z0-9]{2,}$")
DISCORD_ID = re.compile(r"^\d{17,20}$")


@dataclass(frozen=True)
class Person:
    handle: str            # "@minji"
    name: str
    called: tuple[str, ...]
    slack_id: str          # "" when unknown
    status: str
    discord_id: str = ""   # "" when unknown

    @property
    def active(self) -> bool:
        return self.status in ("재직", "")

    def user_id(self, platform: str) -> str:
        """This person's user id on `platform` ("slack" or "discord"), "" when unknown."""
        return {"slack": self.slack_id, "discord": self.discord_id}.get(platform, "")


def parse_people(text: str) -> list[Person]:
    lines = text.split("\n")
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == "## 목록")
    except StopIteration:
        return []
    header: list[str] | None = None
    people = []
    for line in lines[start + 1:]:
        s = line.strip()
        if s.startswith("## "):
            break
        if not s.startswith("|"):
            if header is not None and s:
                break
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if header is None:
            header = cells
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue
        row = dict(zip(header, cells))
        handle = row.get("핸들", "")
        if not handle.startswith("@"):
            continue
        slack = row.get("Slack ID", "").strip()
        discord = row.get("Discord ID", "").strip()
        people.append(Person(
            handle=handle,
            name=row.get("이름", ""),
            called=tuple(x.strip() for x in row.get("부르는 이름", "").split(",") if x.strip()),
            slack_id=slack if SLACK_ID.match(slack) else "",
            status=row.get("상태", ""),
            discord_id=discord if DISCORD_ID.match(discord) else "",
        ))
    return people


class People:
    """Reloads the register whenever the file changes. User ids are those of `platform`."""

    def __init__(self, records_dir: Path, platform: str = "slack"):
        self.path = Path(records_dir) / PEOPLE_PATH
        self.platform = platform
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._people: list[Person] = []

    def all(self) -> list[Person]:
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except FileNotFoundError:
                self._people, self._mtime = [], None
                return []
            if mtime != self._mtime:
                self._people = parse_people(self.path.read_text(encoding="utf-8"))
                self._mtime = mtime
            return list(self._people)

    def by_handle(self, handle: str | None) -> Person | None:
        if not handle:
            return None
        handle = handle if handle.startswith("@") else "@" + handle
        return next((p for p in self.all() if p.handle == handle), None)

    def by_user(self, user_id: str | None) -> Person | None:
        if not user_id:
            return None
        return next((p for p in self.all() if p.user_id(self.platform) == user_id), None)

    def handle_for(self, user_id: str | None) -> str | None:
        p = self.by_user(user_id)
        return p.handle if p else None

    def user_for(self, handle: str | None) -> str | None:
        p = self.by_handle(handle)
        return (p.user_id(self.platform) or None) if p else None

    def is_person(self, user_id: str | None, handle: str | None) -> bool:
        """True only when `user_id` is the registered user of `handle` on this platform."""
        return bool(user_id) and self.user_for(handle) == user_id

    def reachable(self) -> list[Person]:
        return [p for p in self.all() if p.active and p.user_id(self.platform)]
