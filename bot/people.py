"""Handles <-> chat users, read from records/inventory/INV-PEOPLE.md.

The register's `## 목록` table has one id column per chat platform (`ID_COLUMNS`): `Slack ID`
(`U…`), `Discord ID` (17-20 digits), `Telegram ID` (digits), `KakaoWork ID` (digits), `Teams ID` (`29:…`),
`NAVER WORKS ID` (the userId, 8-4-4-4-12 hex); any may be empty.
Columns are read by name, so a company copy that has not added the column yet
still loads; people without an id for the running platform simply cannot be
reached or press buttons.

One process may serve several platforms (`MESSENGER=slack,telegram`). Then a person's DMs go
to their *home*: the first platform in that order where they have an id. `user_for` gives the
native id when home is this platform and `"<home>:<id>"` otherwise, which `hub.Routed` sends
through the other platform. Clicks are always checked against this platform's own column.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path

PEOPLE_PATH = Path("records") / "inventory" / "INV-PEOPLE.md"
SLACK_ID = re.compile(r"^[UW][A-Z0-9]{2,}$")
DISCORD_ID = re.compile(r"^\d{17,20}$")
TELEGRAM_ID = re.compile(r"^\d{5,16}$")     # a Telegram user id (not the @username)
KAKAOWORK_ID = re.compile(r"^\d{1,20}$")    # a KakaoWork user id (users.find_by_email gives it)
TEAMS_ID = re.compile(r"^29:[A-Za-z0-9_.:=+/-]{4,200}$")   # a Teams user id (from.id; not the Entra object id)
NAVERWORKS_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")   # userId
# platform -> (INV-PEOPLE column, what a valid id looks like)
ID_COLUMNS = {"slack": ("Slack ID", SLACK_ID), "discord": ("Discord ID", DISCORD_ID),
              "telegram": ("Telegram ID", TELEGRAM_ID),
              "kakaowork": ("KakaoWork ID", KAKAOWORK_ID),
              "teams": ("Teams ID", TEAMS_ID),
              "naverworks": ("NAVER WORKS ID", NAVERWORKS_ID)}


@dataclass(frozen=True)
class Person:
    handle: str            # "@minji"
    name: str
    called: tuple[str, ...]
    slack_id: str          # "" when unknown
    status: str
    discord_id: str = ""   # "" when unknown
    ids: tuple[tuple[str, str], ...] = ()   # (platform, id) for the other platforms (Telegram, ...)

    @property
    def active(self) -> bool:
        return self.status in ("재직", "")

    def user_id(self, platform: str) -> str:
        """This person's user id on `platform` ("slack", "discord", "telegram"), "" when unknown."""
        if platform == "slack":
            return self.slack_id
        if platform == "discord":
            return self.discord_id
        return dict(self.ids).get(platform, "")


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
        ids = {}
        for platform, (column, pattern) in ID_COLUMNS.items():
            value = row.get(column, "").strip()
            ids[platform] = value if pattern.match(value) else ""
        people.append(Person(
            handle=handle,
            name=row.get("이름", ""),
            called=tuple(x.strip() for x in row.get("부르는 이름", "").split(",") if x.strip()),
            slack_id=ids.pop("slack"),
            status=row.get("상태", ""),
            discord_id=ids.pop("discord"),
            ids=tuple((k, v) for k, v in ids.items() if v),
        ))
    return people


class People:
    """Reloads the register whenever the file changes. User ids are those of `platform`; with more than one
    platform in `order` (MESSENGER order), a person whose home is another platform gets a routed id."""

    def __init__(self, records_dir: Path, platform: str = "slack", order: tuple[str, ...] = (),
                 routed: bool = True):
        self.path = Path(records_dir) / PEOPLE_PATH
        self.platform = platform
        self.order = tuple(order) or (platform,)
        self.routed = routed
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._people: list[Person] = []
        self._source = self        # own() views share the parent's cache

    def own(self) -> "People":
        """The same register, reaching only the people whose home is this platform (a platform's scheduler)."""
        view = People.__new__(People)
        view.__dict__.update(self.__dict__)
        view.routed = False
        view._source = self._source
        return view

    def home(self, person: Person) -> str | None:
        """The platform this person's DMs go to: the first in MESSENGER order with their id."""
        return next((p for p in self.order if person.user_id(p)), None)

    def address(self, person: Person) -> str | None:
        """Where to DM `person` from this platform: the native id, `"<home>:<id>"` or None."""
        home = self.home(person)
        if home == self.platform:
            return person.user_id(home)
        if home is None or not self.routed:
            return None
        return f"{home}:{person.user_id(home)}"

    def all(self) -> list[Person]:
        if self._source is not self:
            return self._source.all()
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
        """The person with this user id on this platform (or on another, given as `"<platform>:<id>"`)."""
        if not user_id:
            return None
        platform, _, native = user_id.partition(":")
        if not native or platform not in ID_COLUMNS:
            platform, native = self.platform, user_id
        return next((p for p in self.all() if p.user_id(platform) == native), None)

    def handle_for(self, user_id: str | None) -> str | None:
        p = self.by_user(user_id)
        return p.handle if p else None

    def user_for(self, handle: str | None) -> str | None:
        """Where to DM `handle` (`address`); None when they cannot be reached."""
        p = self.by_handle(handle)
        return self.address(p) if p else None

    def is_person(self, user_id: str | None, handle: str | None) -> bool:
        """True only when `user_id` is the registered user of `handle` on this platform."""
        p = self.by_handle(handle)
        return bool(user_id) and p is not None and p.user_id(self.platform) == user_id

    def reachable(self) -> list[Person]:
        return [p for p in self.all() if p.active and self.address(p)]
