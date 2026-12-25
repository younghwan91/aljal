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

Two questions, two sets of methods. *Who is this?* (`who`, `handle_for`, `by_handle`) answers for every row, so what
a person who left wrote or owned stays readable. *May this person use the bot?* (`by_user`, `is_person`, and where
they are reached: `home`, `address`, `user_for`) answers for current people only: someone marked `퇴사` is as unknown
as a stranger, from the day after the date when there is one.

An id that two current people have in the register proves neither of them: no name, no press and no DM goes by it until
the register is right (`clash`), as one could approve as the other. Everybody else, and their own ids elsewhere, work on.
"""
from __future__ import annotations

import datetime as dt
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .store import table_rows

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
LEFT = "퇴사"        # 상태: `퇴사 YYYY-MM-DD`, the last working day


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

    def left(self, today: Callable[[], dt.date]) -> bool:
        """Whether they are gone: `퇴사`, unless its date is today or later (the last working day still counts)."""
        if not self.status.startswith(LEFT):
            return False
        try:
            return today() > dt.date.fromisoformat(self.status.removeprefix(LEFT).strip())
        except ValueError:   # no date, or one that cannot be read
            return True

    def user_id(self, platform: str) -> str:
        """This person's user id on `platform` ("slack", "discord", "telegram"), "" when unknown."""
        if platform == "slack":
            return self.slack_id
        if platform == "discord":
            return self.discord_id
        return dict(self.ids).get(platform, "")


def parse_people(text: str) -> list[Person]:
    people = []
    for row in table_rows(text):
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
                 routed: bool = True, today: Callable[[], dt.date] = dt.date.today):
        self.path = Path(records_dir) / PEOPLE_PATH
        self.platform = platform
        self.order = tuple(order) or (platform,)
        self.routed = routed
        self.today = today         # the company's day (aljal.toml timezone), for a last working day in the register
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._people: list[Person] = []
        self._source = self        # own() views share the parent's cache
        self.on_clash: Callable[[str], None] | None = None   # called on each change of the register with its clashes

    def own(self) -> "People":
        """The same register, reaching only the people whose home is this platform (a platform's scheduler)."""
        view = People.__new__(People)
        view.__dict__.update(self.__dict__)
        view.routed = False
        view._source = self._source
        return view

    def home(self, person: Person, shared: bool = False) -> str | None:
        """The platform this person's DMs go to: the first in MESSENGER order with their id. None once they left. An id
        somebody else has too does not count, unless `shared` (what both may read)."""
        if person.left(self.today):
            return None
        return next((p for p in self.order if person.user_id(p)
                     and (shared or not self._sharing(p, person.user_id(p)))), None)

    def address(self, person: Person, shared: bool = False) -> str | None:
        """Where to DM `person` from this platform: the native id, `"<home>:<id>"` or None. `shared`: as in `home`."""
        home = self.home(person, shared)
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
            changed = mtime != self._mtime
            if changed:
                self._people = parse_people(self.path.read_text(encoding="utf-8"))
                self._mtime = mtime
            people = list(self._people)
        if changed and self.on_clash:   # off the lock: who is told is looked up here
            self.on_clash("\n".join(dict.fromkeys(
                why for platform in self.order for p in people if (why := self.clash(p.user_id(platform), platform)))))
        return people

    def _sharing(self, platform: str, native: str) -> list[str]:
        """The current people who have this id on `platform`, when they are more than one (two rows of one person are
        one)."""
        who = dict.fromkeys(p.handle for p in self.all()
                            if native and p.user_id(platform) == native and not p.left(self.today))
        return list(who) if len(who) > 1 else []

    def clash(self, user_id: str | None, platform: str = "") -> str:
        """What to fix in the register when two current people have this id, else ""."""
        platform = platform or self.platform
        who = self._sharing(platform, user_id or "")
        if not who:
            return ""
        return (f"구성원 명단(INV-PEOPLE)에 {', '.join(who)}의 {ID_COLUMNS[platform][0]}가 똑같이 적혀 있어 누구인지 알 수 없어요. "
                "봇을 관리하는 분이 각자의 ID로 고쳐야 해요.")

    def unreachable_by(self, handle: str | None) -> str:
        """`clash` of the id that keeps DMs from `handle`, "" when it is not that."""
        p = self.by_handle(handle)
        if p is None or self.home(p):
            return ""
        return next((why for x in self.order if (why := self.clash(p.user_id(x), x))), "")

    def by_handle(self, handle: str | None) -> Person | None:
        if not handle:
            return None
        handle = handle if handle.startswith("@") else "@" + handle
        return self._pick([p for p in self.all() if p.handle == handle])

    def _pick(self, rows: list[Person]) -> Person | None:
        """The current one of a person's rows (someone who came back may have two), else the first."""
        return next((p for p in rows if not p.left(self.today)), rows[0] if rows else None)

    def who(self, user_id: str | None) -> Person | None:
        """Whose user id this is on this platform (or on another, given as `"<platform>:<id>"`), also of someone who
        left: only to name them. Whether they may use the bot is `by_user`. None for an id two people have."""
        if not user_id:
            return None
        platform, _, native = user_id.partition(":")
        if not native or platform not in ID_COLUMNS:
            platform, native = self.platform, user_id
        if self._sharing(platform, native):
            return None
        return self._pick([p for p in self.all() if p.user_id(platform) == native])

    def by_user(self, user_id: str | None) -> Person | None:
        """The current person with this user id (as in `who`): None for a stranger and for someone who left."""
        p = self.who(user_id)
        return p if p and not p.left(self.today) else None

    def mentions(self, user_id: str) -> bool | None:
        """Whether the register's text has this id at all (its row may have a mistake); None without a register."""
        try:
            return user_id in self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def handle_for(self, user_id: str | None) -> str | None:
        """The handle that names this user id, also of someone who left."""
        p = self.who(user_id)
        return p.handle if p else None

    def user_for(self, handle: str | None) -> str | None:
        """Where to DM `handle` (`address`); None when they cannot be reached."""
        p = self.by_handle(handle)
        return self.address(p) if p else None

    def is_person(self, user_id: str | None, handle: str | None) -> bool:
        """True only when `user_id` is the registered user of `handle` on this platform, and they have not left."""
        p = self.by_handle(handle)
        return (bool(user_id) and p is not None and p.user_id(self.platform) == user_id and not p.left(self.today)
                and not self._sharing(self.platform, user_id))

    def gone(self, handle: str | None) -> bool:
        """Whether nobody of the register is `handle` any more: they left, or have no row."""
        p = self.by_handle(handle)
        return p is None or p.left(self.today)

    def reachable(self) -> list[Person]:
        """Who gets a brief of their own: people at work, up to their last working day (`address` has none after it)."""
        return [p for p in self.all() if (p.active or p.status.startswith(LEFT)) and self.address(p)]
