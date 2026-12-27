"""Read-only calendars through each person's secret iCal address (Google Calendar: 설정 > 캘린더 통합 >
iCal 형식의 비공개 주소). No OAuth; nothing is scheduled, sent or answered on the calendar.

The address is a credential, so code takes it before any model could see it:
- router.py sends any message holding a calendar address (.ics, Google's /ical/ path, webcal://) to the
  `calendar` flow, ahead of a waiting `answer`: the text never reaches the agent.
- Only a DM is stored: the `calendars` table of the bot's state db, keyed by @handle (`.aljal/` is gitignored, and the
  agent's repo tools (read_file, glob, grep in repo_tools.py) refuse it at every depth). Replies, logs, records, commits and `내 설정` never show it ("캘린더: 연결됨").
  `RedactLogs` scrubs it from every log line too, in case a chat library logs raw messages at DEBUG.
- Fetching: https only (webcal:// is read as https://), redirects only to https, TIMEOUT seconds for the whole
  download, MAX_BYTES at most. A failure is logged as a short reason (`CalendarError`), never with the address.
- Parsed events (PAST back to AHEAD ahead, recurring events expanded, in the company timezone) stay in memory for
  CACHE_TTL, so card renders and the minute-by-minute scheduler do not fetch again.

What people get:
- receipt helper: an expense draft with a date and a time shows the owner's nearest event within WINDOW on its
  confirm card (title, the people in it), with [일정대로 채우기] for the owner only. The click writes `## 용도`
  (the title, its time, and everyone the calendar names who is not in INV-PEOPLE, as the calendar writes them)
  and `attendees` (INV-PEOPLE matches by exact name, or the calendar's own address for the owner; never guessed),
  plus `counterparty` for 기업업무추진비. The draft stays needs_info; the owner confirms as usual.
- morning brief: an event today with attendees outside the company (another mail domain than the calendar's own,
  or anyone not matched when that is unknown) or a title naming a company of the external-meeting records gets
  the pre-meeting brief of scripts/prep.py, one card after the person's brief DM. Nothing found, nothing sent.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import http.client
import json
import logging
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from . import cards, person_settings
from .limits import BoundedCache
from .messenger import Button, Card, Click, plain
from .statedb import StateDB
from .store import ScriptError

if TYPE_CHECKING:
    from .actions import Actions
    from .main import Secretary
    from .people import People
    from .router import Route
    from .store import RecordStore

log = logging.getLogger(__name__)

CACHE_MAX = 256                               # most connected calendars kept parsed in memory
TIMEOUT = 10                                   # seconds for one download, connect to last byte
MAX_BYTES = 5 * 1024 * 1024
CACHE_TTL = 15 * 60                            # seconds a parsed calendar is reused
PAST, AHEAD = dt.timedelta(days=31), dt.timedelta(days=8)   # the events kept: receipts are rarely older
WINDOW = dt.timedelta(hours=2)                 # how far an event may be from the receipt's time
MAX_PREPS = 2                                  # meeting briefs in one morning
SEP = "|"                                      # inside button values (Discord custom ids use ':')
URL = re.compile(r"(?i)\b(?:https?|webcal)://[^\s<>|\"'`]+")
EMAIL = re.compile(r"^[^@\s]+@([^@\s]+\.[^@\s]+)$")
ROLE = re.compile(r"\s*\(.*$")                 # '박상훈 (팀장)' -> '박상훈'
COMPANY_NOISE = re.compile(r"\(주\)|㈜|주식회사|유한회사|\(유\)|[\W_]+")
# a calendar on one of these is personal mail: its domain says nothing about who is in the company
PUBLIC_MAIL = frozenset({"gmail.com", "googlemail.com", "naver.com", "daum.net", "hanmail.net", "kakao.com",
                         "nate.com", "outlook.com", "hotmail.com", "live.com", "icloud.com", "me.com", "yahoo.com",
                         "proton.me", "protonmail.com"})
REDACTED = "<calendar address>"


# --------------------------------------------------------------------------- the address

def _calendar_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    path = parts.path.lower()
    return parts.scheme.lower() == "webcal" or path.endswith(".ics") or "/ical/" in path


def address_in(text: str | None) -> str | None:
    """The first calendar address in a message (an .ics file, Google's /ical/ path, or webcal://), else None.
    Slack's <url|label> wrapping and &amp; escapes are undone."""
    for m in URL.finditer(text or ""):
        url = html.unescape(m.group(0)).rstrip(".,;:!?)]}")
        if _calendar_url(url):
            return url
    return None


def https_address(url: str) -> str | None:
    """The address to fetch: https (webcal:// read as https://), with a host, no user:password, no #fragment."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
        host = parts.hostname
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("https", "webcal") or not host or parts.username or parts.password:
        return None
    return urllib.parse.urlunsplit(("https", parts.netloc, parts.path, parts.query, ""))


def redact(text: str) -> str:
    return URL.sub(lambda m: REDACTED if _calendar_url(html.unescape(m.group(0))) else m.group(0), text)


class RedactLogs(logging.Filter):
    """A handler filter: no log line shows a calendar address, whoever logged it (chat libraries at DEBUG)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a broken format string is the logging module's to report
            return True
        clean = redact(message)
        if clean != message:
            record.msg, record.args = clean, None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


def redact_logs(logger: logging.Logger | None = None) -> None:
    """Put RedactLogs on every handler of `logger` (the root logger by default)."""
    for handler in (logger or logging.getLogger()).handlers:
        if not any(isinstance(f, RedactLogs) for f in handler.filters):
            handler.addFilter(RedactLogs())


# --------------------------------------------------------------------------- fetching

class CalendarError(Exception):
    """Why a calendar could not be read. str() is a short reason for logs; never the address."""

    WORDS = {
        "scheme": "https:// 주소가 아니에요",
        "redirect": "https가 아닌 주소로 넘어가요",
        "status": "주소가 HTTP {code}로 답했어요",
        "timeout": f"{TIMEOUT}초 안에 다 받지 못했어요",
        "size": f"캘린더가 {MAX_BYTES // (1024 * 1024)}MB보다 커요",
        "format": "iCal(.ics) 캘린더가 아니에요",
        "network": "주소에 연결하지 못했어요",
    }

    def __init__(self, reason: str, code: int | None = None):
        super().__init__(reason)
        self.reason, self.code = reason, code

    def __str__(self) -> str:
        return f"{self.reason} {self.code}" if self.code else self.reason

    @property
    def korean(self) -> str:
        return self.WORDS.get(self.reason, self.reason).format(code=self.code)


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != "https":
            raise CalendarError("redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, opener=None, timeout: float = TIMEOUT, limit: int = MAX_BYTES) -> bytes:
    """The calendar file at an https address. Raises CalendarError (no address in it, no chained cause)."""
    target = https_address(url)
    if target is None:
        raise CalendarError("scheme")
    req = urllib.request.Request(target, headers={"User-Agent": "aljal-calendar", "Accept": "text/calendar, */*"})
    deadline = time.monotonic() + timeout
    parts: list[bytes] = []
    size = 0
    try:
        with (opener or urllib.request.build_opener(_HttpsOnly())).open(req, timeout=timeout) as resp:
            if urllib.parse.urlsplit(resp.geturl()).scheme.lower() != "https":
                raise CalendarError("redirect")
            while chunk := resp.read1(64 * 1024):   # what has arrived: read() would wait past the deadline
                size += len(chunk)
                if size > limit:
                    raise CalendarError("size")
                if time.monotonic() > deadline:
                    raise CalendarError("timeout")
                parts.append(chunk)
    except CalendarError:
        raise
    except urllib.error.HTTPError as e:
        raise CalendarError("status", e.code) from None
    except urllib.error.URLError as e:
        raise CalendarError("timeout" if isinstance(e.reason, TimeoutError) else "network") from None
    except TimeoutError:   # socket.timeout too
        raise CalendarError("timeout") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise CalendarError("network") from None
    return b"".join(parts)


# --------------------------------------------------------------------------- parsing

@dataclass(frozen=True)
class Attendee:
    name: str          # CN as the calendar writes it ("" when none)
    email: str         # lower case, without mailto:
    partstat: str = ""
    cutype: str = ""

    @property
    def label(self) -> str:
        """How the calendar names them: the name, or the address when the name is missing or is an address."""
        return self.name if self.name and "@" not in self.name else self.email


@dataclass(frozen=True)
class Event:
    key: str           # short hash of UID + start: tells one occurrence of a recurring event from another
    title: str
    start: dt.datetime
    end: dt.datetime
    all_day: bool
    attendees: tuple[Attendee, ...]


@dataclass(frozen=True)
class Feed:
    email: str                 # the calendar's own address (Google: X-WR-CALNAME), "" when unknown
    events: tuple[Event, ...]

    @property
    def domain(self) -> str:
        """The company's mail domain as this calendar shows it, "" when unknown or a public mail service."""
        d = self.email.rsplit("@", 1)[-1] if self.email else ""
        return "" if d in PUBLIC_MAIL else d

    def declined(self, event: Event) -> bool:
        return bool(self.email) and any(a.email == self.email and a.partstat == "DECLINED" for a in event.attendees)


def _email(value) -> str:
    text = str(value or "").strip()
    if text.lower().startswith("mailto:"):
        text = text[7:]
    text = text.strip().lower()
    return text if EMAIL.match(text) else ""


def _attendee(prop) -> Attendee | None:
    params = getattr(prop, "params", {}) or {}
    name = " ".join(str(params.get("CN") or "").split())
    email = _email(prop)
    if not name and not email:
        return None
    return Attendee(name, email, str(params.get("PARTSTAT") or "").upper(), str(params.get("CUTYPE") or "").upper())


def _aware(value: dt.datetime, tz: dt.tzinfo) -> dt.datetime:
    return value.replace(tzinfo=tz) if value.tzinfo is None else value.astimezone(tz)


def _event(comp, tz: dt.tzinfo) -> Event | None:
    first = comp.get("DTSTART")
    if first is None:
        return None
    start = first.dt
    last = comp.get("DTEND")
    if last is not None:
        end = last.dt
    elif comp.get("DURATION") is not None:
        end = start + comp.get("DURATION").dt
    else:
        end = start
    all_day = not isinstance(start, dt.datetime)
    if all_day:
        start = dt.datetime.combine(start, dt.time(), tz)
        end = dt.datetime.combine(end if not isinstance(end, dt.datetime) else end.date(), dt.time(), tz)
    else:
        start = _aware(start, tz)
        end = _aware(end, tz) if isinstance(end, dt.datetime) else start
    title = " ".join(str(comp.get("SUMMARY") or "").split())[:200]
    raw = comp.get("ATTENDEE")
    raw = list(raw) if isinstance(raw, list) else ([raw] if raw is not None else [])
    if comp.get("ORGANIZER") is not None:
        raw.append(comp.get("ORGANIZER"))
    people: list[Attendee] = []
    for prop in raw:
        a = _attendee(prop)
        if a and not any((a.email and x.email == a.email) or (not a.email and x.name == a.name) for x in people):
            people.append(a)
    uid = str(comp.get("UID") or title)
    key = hashlib.sha256(f"{uid}|{start.isoformat()}".encode()).hexdigest()[:10]
    return Event(key, title, start, max(end, start), all_day, tuple(people))


def _too_often(comp) -> bool:
    """A rule that repeats every minute or second: no meeting does, and expanding it would fill the memory."""
    rules = comp.get("RRULE") or []
    for rule in rules if isinstance(rules, list) else [rules]:
        if (str((rule.get("FREQ") or [""])[0]).upper() in ("SECONDLY", "MINUTELY") or len(rule.get("BYSECOND") or []) > 1
                or len(rule.get("BYMINUTE") or []) > 4):
            return True
    return False


def parse(data: bytes, start: dt.datetime, end: dt.datetime, tz: dt.tzinfo) -> Feed:
    """The events between `start` and `end`, recurring ones expanded, cancelled ones left out, times in `tz`."""
    import icalendar
    import recurring_ical_events
    try:
        cal = icalendar.Calendar.from_ical(data)
        cal.subcomponents = [c for c in cal.subcomponents if not _too_often(c)]
        found = recurring_ical_events.of(cal).between(start, end)
    except Exception:  # whatever the file holds, say only that it is not a calendar
        raise CalendarError("format") from None
    if getattr(cal, "name", "") != "VCALENDAR":
        raise CalendarError("format")
    events = []
    for comp in found:
        if comp.name != "VEVENT" or str(comp.get("STATUS") or "").upper() == "CANCELLED":
            continue
        try:
            event = _event(comp, tz)
        except (TypeError, ValueError, AttributeError):   # one odd event must not hide the others
            continue
        if event:
            events.append(event)
    events.sort(key=lambda e: (e.start, e.end, e.key))
    return Feed(_email(cal.get("X-WR-CALNAME")), tuple(events))


# --------------------------------------------------------------------------- the store and the cache

class CalendarDB(StateDB):
    """Secret addresses in the state db (`calendars` table), keyed by @handle. Not records; never logged."""

    TABLES = (
        "CREATE TABLE IF NOT EXISTS calendars (handle TEXT PRIMARY KEY, url TEXT NOT NULL, "
        "at TEXT NOT NULL)",
    )

    def get(self, handle: str | None) -> str | None:
        if not handle:
            return None
        with self._db() as db:
            row = db.execute("SELECT url FROM calendars WHERE handle = ?", (handle,)).fetchone()
        return row[0] if row else None

    def set(self, handle: str, url: str) -> None:
        at = self._now()
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO calendars (handle, url, at) VALUES (?, ?, ?)", (handle, url, at))

    def clear(self, handle: str) -> bool:
        with self._db() as db:
            return db.execute("DELETE FROM calendars WHERE handle = ?", (handle,)).rowcount > 0


def _digest(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


@dataclass(frozen=True)
class Suggestion:
    event: Event
    handles: tuple[str, ...]    # INV-PEOPLE matches, the owner first; () when the event has nobody else
    others: tuple[str, ...]     # everyone else the event names, as the calendar writes them
    external: tuple[str, ...]   # those of `others` outside the company

    @property
    def when(self) -> str:
        return f"{self.event.start:%H:%M}~{self.event.end:%H:%M}"

    @property
    def purpose(self) -> str:
        """The 용도 line [일정대로 채우기] writes."""
        extra = f", 함께: {', '.join(self.others)}" if self.others else ""
        return f"{_line(self.event.title)} (캘린더 {self.when}{extra})"


def _line(text: str) -> str:
    """Calendar text safe on one Markdown line: no heading, quote or list marker at its start."""
    return " ".join(str(text).split()).lstrip("#>-*+|` ").strip()


def _plain(text: str) -> str:
    """Calendar text inside a card's neutral markup."""
    return plain(_line(text))


def _name(text: str) -> str:
    return "".join(str(text or "").split()).casefold()


def _company(text: str) -> str:
    return COMPANY_NOISE.sub("", str(text or "")).casefold()


class Calendars:
    """Connected calendars: the addresses (CalendarDB) and their parsed events, cached for CACHE_TTL."""

    def __init__(self, state_path: Path, people: "People", clock: Callable[[], dt.datetime],
                 fetch: Callable[[str], bytes] = fetch):
        self.db = CalendarDB(state_path)
        self.people = people
        self.clock = clock
        self.fetch = fetch                       # (https address) -> bytes; tests put a fake here
        self.ticks: Callable[[], float] = time.monotonic
        self._cache: BoundedCache = BoundedCache(CACHE_MAX)   # handle -> (ticks, digest, day, feed)
        self._lock = threading.Lock()
        self._fetching: dict[str, threading.Lock] = {}   # one per person: a slow server holds up only its owner

    # ---------------------------------------------------------------- connection

    def connected(self, handle: str | None) -> bool:
        return self.db.get(handle) is not None

    def state(self, handle: str) -> str:
        """For 내 설정: "" not connected, "unreadable" when the last read failed, or "ok". Never downloads: the card
        must not wait for the calendar's host."""
        if not self.connected(handle):
            return ""
        with self._lock:
            hit = self._cache.get(handle)
        return "unreadable" if hit and hit[3] is None else "ok"

    def _load(self, url: str) -> Feed:
        try:
            data = self.fetch(url)
        except CalendarError:
            raise
        except Exception:  # a fetcher's own error may quote the address: keep only that it failed
            raise CalendarError("network") from None
        if not bytes(data[:2048]).lstrip(b"\xef\xbb\xbf \t\r\n").upper().startswith(b"BEGIN:VCALENDAR"):
            raise CalendarError("format")
        now = self.clock()
        start = dt.datetime.combine(now.date() - PAST, dt.time(), now.tzinfo)
        return parse(data, start, start + PAST + AHEAD, now.tzinfo)

    def connect(self, handle: str, url: str) -> Feed:
        """Read the calendar first; store the address only when it works. Raises CalendarError."""
        target = https_address(url)
        if target is None:
            raise CalendarError("scheme")
        feed = self._load(target)
        self.db.set(handle, target)
        with self._lock:
            self._cache[handle] = (self.ticks(), _digest(target), self.clock().date(), feed)
        log.info("calendar connected for %s", handle)
        return feed

    def disconnect(self, handle: str) -> bool:
        gone = self.db.clear(handle)
        with self._lock:
            self._cache.pop(handle, None)
        log.info("calendar disconnected for %s", handle)
        return gone

    def feed(self, handle: str | None) -> Feed | None:
        """The person's events, from the cache when it is fresh. None when not connected or not readable."""
        url = self.db.get(handle)
        if not url:
            return None
        digest, today = _digest(url), self.clock().date()

        def cached():
            hit = self._cache.get(handle)
            if hit and hit[1] == digest and hit[2] == today and self.ticks() - hit[0] < CACHE_TTL:
                return hit
            return None

        with self._lock:
            hit = cached()
            fetching = self._fetching.setdefault(handle, threading.Lock())
        if hit:
            return hit[3]
        with fetching:                  # one download at a time; a second caller finds the first one's result
            with self._lock:
                hit = cached()
            if hit:
                return hit[3]
            try:
                feed = self._load(url)
            except CalendarError as e:
                log.warning("calendar of %s not read: %s", handle, e)
                feed = None
            with self._lock:
                self._cache[handle] = (self.ticks(), digest, today, feed)   # a failure is not retried at once either
        return feed

    # ---------------------------------------------------------------- people in an event

    def _handles_by_name(self) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for p in self.people.all():
            key = _name(p.name)
            if p.active and key:
                out[key] = None if key in out else p.handle   # two people with one name: neither
        return out

    def split(self, event: Event, owner: str, feed: Feed) -> Suggestion:
        """Who is in `event`: INV-PEOPLE handles (by exact name, or the calendar's own address for `owner`),
        and everyone else as the calendar writes them. Rooms and people who declined are left out."""
        names = self._handles_by_name()
        handles, others, external = [], [], []
        for a in event.attendees:
            if a.cutype in ("ROOM", "RESOURCE") or a.partstat == "DECLINED":
                continue
            handle = owner if feed.email and a.email == feed.email else names.get(_name(a.name))
            if handle:
                handles.append(handle)
                continue
            if not a.label:
                continue
            others.append(a.label)
            if not (feed.domain and a.email.endswith("@" + feed.domain)):
                external.append(a.label)
        # nobody but the owner: nothing to say about people; otherwise the owner was there too, first
        handles = [owner] + handles if (set(handles) - {owner}) or others else []
        return Suggestion(event, tuple(dict.fromkeys(handles)), tuple(dict.fromkeys(others)),
                          tuple(dict.fromkeys(external)))

    # ---------------------------------------------------------------- receipts

    def suggestion(self, doc: dict, body: str, skip_filled: bool = True) -> Suggestion | None:
        """The owner's event nearest to an expense draft's date and time (within WINDOW), else None."""
        if doc.get("type") != "expense" or doc.get("status") != "needs_info":
            return None
        owner = str(doc.get("owner") or "")
        at = self._when(doc)
        if at is None or not self.connected(owner):
            return None
        feed = self.feed(owner)
        if not feed:
            return None
        best = None
        for e in feed.events:
            if e.all_day or not _line(e.title) or feed.declined(e):
                continue
            gap = dt.timedelta(0) if e.start <= at <= e.end else min(abs(e.start - at), abs(at - e.end))
            if gap <= WINDOW and (best is None or (gap, e.end - e.start, e.start) < best[0]):
                best = ((gap, e.end - e.start, e.start), e)
        if best is None:
            return None
        found = self.split(best[1], owner, feed)
        if skip_filled and filled(doc, body, found):
            return None
        return found

    def _when(self, doc: dict) -> dt.datetime | None:
        m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", str(doc.get("time") or "").strip())
        try:
            day = dt.date.fromisoformat(str(doc.get("date") or "")[:10])
        except ValueError:
            return None
        if not m:
            return None
        return dt.datetime.combine(day, dt.time(int(m[1]), int(m[2])), self.clock().tzinfo)


def purpose_text(body: str) -> str:
    return cards.section(body, "용도", 100000)


def filled(doc: dict, body: str, s: Suggestion) -> bool:
    """True once [일정대로 채우기] (or a person) already wrote this event into the draft."""
    attendees = {str(a) for a in doc.get("attendees") or [] if a}
    return _line(s.event.title) in purpose_text(body) and set(s.handles) <= attendees


def with_purpose(body: str, line: str, receipt: bool = False) -> str:
    """The body with `line` as '## 용도', keeping the lines code wrote there (expense_chase.py): what a partial
    cancellation took off, and an `영수증 없음:` reason unless there is a `receipt` now."""
    from .expense_chase import NO_RECEIPT, REFUNDED
    head = re.search(r"^## 용도[ \t]*$", body, re.M)
    if not head:
        return body.rstrip("\n") + f"\n\n## 용도\n\n{line}\n"
    start = head.end()
    nxt = re.search(r"^## ", body[start:], re.M)
    end = start + nxt.start() if nxt else len(body)
    kept = [x.strip() for x in body[start:end].split("\n") if x.strip().startswith(REFUNDED if receipt else (NO_RECEIPT, REFUNDED))]
    section = "\n".join([line] + kept)
    return body[:start] + "\n\n" + section + "\n" + ("\n" if nxt else "") + body[end:]


def fill(doc: dict, body: str, s: Suggestion) -> tuple[dict, str]:
    """(frontmatter changes, new body) for [일정대로 채우기]. Status is not touched: still needs_info."""
    fields: dict = {}
    if s.handles:
        fields["attendees"] = list(dict.fromkeys([*s.handles, *[str(a) for a in doc.get("attendees") or [] if a]]))
    if doc.get("category") == "기업업무추진비" and not doc.get("counterparty") and s.external:
        fields["counterparty"] = ", ".join(s.external)
    return fields, with_purpose(body, s.purpose)


def with_suggestion(card: Card, s: Suggestion, doc_id: str) -> Card:
    """The confirm card with the event and [일정대로 채우기] after its own buttons."""
    who = list(s.handles) + list(s.others)
    lines = [f"캘린더 일정: **{s.when} {_plain(s.event.title)}**"]
    if who:
        lines.append("함께: " + ", ".join(_plain(x) for x in who))
    lines.append("[일정대로 채우기]를 누르면 용도와 함께한 사람을 이 일정으로 채워요. 확정은 따로 눌러요.")
    button = Button("일정대로 채우기", cards.CALENDAR_FILL, f"{doc_id}{SEP}{s.event.key}")
    return replace(card, lines=card.lines + tuple(lines), buttons=card.buttons + (button,))


# --------------------------------------------------------------------------- morning brief

def known_companies(store: "RecordStore") -> list[str]:
    """Companies of the external-meeting records, as the records write them."""
    out: dict[str, str] = {}
    for doc in store.all_of("external-meeting"):
        name = " ".join(str(doc.get("company") or "").split())
        if len(_company(name)) >= 2:
            out.setdefault(_company(name), name)
    return list(out.values())


def _prep(store: "RecordStore", query: str, today: dt.date) -> dict | None:
    """scripts/prep.py's brief from the bot's in-memory index; an older records repo runs prep.py."""
    try:
        return store.prep(query, today)
    except ScriptError:
        pass
    except Exception as e:  # SearchError for an empty name, or a bug in prep.py: no card, the brief goes on
        log.warning("prep for a calendar meeting failed: %s", type(e).__name__)
        return None
    try:
        proc = store.run_script("prep.py", "--json", "--today", today.isoformat(), "--", query, timeout=60)
        return json.loads(proc.stdout) if proc.returncode == 0 else None
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as e:
        log.warning("prep.py for a calendar meeting failed: %s", type(e).__name__)
        return None


def _late(x: dict) -> str:
    return f", {x['late_days']}일 지남" if x.get("late_days") else ""


def prep_card(event: Event, b: dict) -> Card:
    """scripts/prep.py --json for one meeting today, short enough for a DM."""
    title = f"**오늘 {event.start:%H:%M} {_plain(event.title)} 준비**"
    lines = [f"기록에 있는 것만 모았어요 (찾은 이름: `{b['query']}`)."]
    if len(b.get("companies") or []) > 1:
        lines.append("회사가 둘 이상 맞아요: " + ", ".join(b["companies"]) + ". 어느 쪽인지 확인해 주세요.")

    def block(heading: str, items: list, text: Callable[[dict], str], shown: int) -> None:
        if items:
            lines.append(f"**{heading}**")
            lines.extend(f"• {text(x)}" for x in items[:shown])
            if len(items) > shown:
                lines.append(f"• 그 밖에 {len(items) - shown}건")

    block("최근 미팅", b.get("meetings") or [], lambda m: f"`{m['id']}` {m['date']} {m['title']}", 3)
    block("지금 유효한 결정", b.get("decisions") or [], lambda d: f"`{d['id']}` {d['title']}", 3)
    block("열린 업무", b.get("tasks") or [],
          lambda t: f"`{t['id']}` {t['title']} ({t['owner']}, ~{t['due']}{_late(t)})", 5)
    block("열린 약속·다음 단계", b.get("action_items") or [],
          lambda x: f"{x['what']} ({x['owner']}, ~{x['due']}{_late(x)}) · `{x['doc']}`", 5)
    lines.append(f"자세히 보려면 `{b['query']} 미팅 준비해줘`라고 말해 주세요.")
    return Card(f"오늘 {event.start:%H:%M} {_plain(event.title)} 준비", title, tuple(lines))


def meeting_preps(cal: Calendars, store: "RecordStore", handle: str, now: dt.datetime) -> list[Card]:
    """Cards for today's external meetings still ahead on `handle`'s calendar that the records know about."""
    if not cal.connected(handle) or not (store.scripts / "prep.py").exists():
        return []
    feed = cal.feed(handle)
    if not feed:
        return []
    companies = known_companies(store)
    picked = []
    for e in feed.events:
        if e.all_day or e.start.date() != now.date() or e.end <= now or feed.declined(e):
            continue
        named = [c for c in companies if _company(c) in _company(e.title)]
        people = cal.split(e, handle, feed).external
        if not named and not people:
            continue   # an internal meeting
        queries = named + [ROLE.sub("", p).strip() for p in people if "@" not in p]
        if queries:
            picked.append((e, list(dict.fromkeys(q for q in queries if q))))
    if not picked:
        return []
    out, asked = [], {}
    for e, queries in picked:
        for q in queries:
            if q not in asked:
                asked[q] = _prep(store, q, now.date())
            if asked[q] and asked[q].get("found"):
                out.append(prep_card(e, asked[q]))
                break
        if len(out) >= MAX_PREPS:
            break
    return out


# --------------------------------------------------------------------------- messages and buttons

HOW_TO = ("캘린더를 연결하면 영수증 시각 근처 일정으로 용도·함께한 사람을 제안하고, 오늘 외부 미팅이 있으면 아침 "
          "브리핑에 미팅 전 브리프를 붙여요. 읽기만 하고 일정을 만들거나 바꾸지 않아요.\n"
          "• Google 캘린더(웹) → 설정 → 왼쪽 '내 캘린더의 설정'에서 내 캘린더 → '캘린더 통합' → "
          "'iCal 형식의 비공개 주소'를 복사해 저에게 DM으로 보내 주세요.\n"
          "• 그 칸이 없으면 회사 Google Workspace 관리자가 막아 둔 거예요. 관리자에게 물어봐 주세요.\n"
          "• 주소는 봇에만 저장하고 기록·로그에는 남기지 않아요. 끊으려면 `내 설정`에서 [캘린더 끊기]를 누르세요.")
NOT_IN_DM = ("캘린더 비밀 주소는 저와의 DM으로만 받아요. 여기 올린 주소는 저장하지 않았어요. 다른 사람도 볼 수 있으니 "
             "메시지를 지우고, Google 캘린더의 '캘린더 통합'에서 비밀 주소를 재설정한 뒤 새 주소를 DM으로 보내 주세요.")
REST_NOT_DONE = "함께 쓴 말은 아직 처리하지 않았어요. 부탁이 있으면 주소를 빼고 다시 보내 주세요."
NOT_HTTPS = ("https:// 로 시작하는 캘린더 주소만 받아요. 저장하지 않았어요. 보낸 메시지는 지워도 돼요.")
CONNECTED = ("캘린더를 연결했어요 (읽기만 해요). 앞으로 일주일 일정 {n}개가 보여요.\n"
             "• 주소는 이 봇의 상태 DB에만 두고 기록·로그·답장에는 남기지 않아요. 보낸 메시지는 지워도 돼요.\n"
             "• 영수증 시각 근처에 일정이 있으면 확인 카드에 [일정대로 채우기]가 나오고, 오늘 외부 미팅이 있으면 아침 "
             "브리핑에 미팅 전 브리프를 붙여요.\n"
             "• 끊으려면 `내 설정`에서 [캘린더 끊기]를 누르세요.")


def on_message(sec: "Secretary", route: "Route") -> None:
    """The `calendar` flow: a secret address (stored only from a DM, after it reads), or `캘린더` (how to).
    Plain code: the message never reaches the agent, and no reply or log line carries the address."""
    cal = sec.actions.calendars
    url = address_in(route.text)
    if url is None:
        person = sec._who(route)
        if not person:
            return
        if cal.connected(person.handle):
            card = person_settings.settings_card(person.handle, sec.actions.prefs.get(person.handle),
                                                 sec.config().brief.time, calendar=cal.state(person.handle))
            sec.messenger.send_dm(route.user, card)
            if not route.is_dm:
                sec.say(route, "캘린더 설정은 DM으로 보냈어요.")
        else:
            sec.say(route, HOW_TO)
        return
    if not route.is_dm:
        log.warning("a calendar address was posted outside a DM by %s in %s; not stored", route.user, route.channel)
        rest = re.sub(r"<[@#!][^>]*>|@[\w-]+", " ", URL.sub(" ", route.text))   # without addresses and mentions
        sec.say(route, f"{NOT_IN_DM}\n{REST_NOT_DONE}" if re.search(r"\w", rest) else NOT_IN_DM)
        return
    person = sec._who(route)
    if not person:
        return
    if https_address(url) is None:
        sec.say(route, NOT_HTTPS)
        return
    try:
        feed = cal.connect(person.handle, url)
    except CalendarError as e:
        log.warning("calendar of %s not connected: %s", person.handle, e)
        sec.say(route, f"캘린더를 읽지 못해서 연결하지 않았어요: {e.korean}. 주소가 'iCal 형식의 비공개 주소'가 맞는지, "
                       "회사 Google Workspace 관리자가 막아 두지 않았는지 확인해 주세요. 보낸 메시지는 지워도 돼요.")
        return
    now = cal.clock()
    ahead = sum(1 for e in feed.events if now <= e.end and e.start <= now + dt.timedelta(days=7))
    sec.say(route, CONNECTED.format(n=ahead))


class Buttons:
    """[일정대로 채우기] on an expense card (the spender only) and [캘린더 끊기] on 내 설정 (the person only)."""

    def __init__(self, actions: "Actions"):
        self.a = actions

    def clicks(self) -> dict[str, Callable[[str, Click], str]]:
        return {cards.CALENDAR_FILL: self.fill, cards.CALENDAR_DISCONNECT: self.disconnect}

    def on_card(self, card: Card, doc: dict, body: str) -> Card:
        """`card` with the owner's matching event, when there is one. A calendar problem only loses the hint."""
        try:
            s = self.a.calendars.suggestion(doc, body)
        except Exception:  # the card itself must still go out
            log.exception("calendar suggestion for %s failed", doc.get("id"))
            return card
        return with_suggestion(card, s, str(doc.get("id") or "")) if s else card

    def fill(self, value: str, click: Click) -> str:
        doc_id, _, key = value.partition(SEP)
        outcome, loaded = self.a._own_draft(doc_id, click)
        if outcome:
            return outcome
        doc, body = loaded
        owner = doc.get("owner")
        s = self.a.calendars.suggestion(doc, body, skip_filled=False)
        if s is None or s.event.key != key:
            self.a.messenger.reply_private(click, "그 일정을 캘린더에서 다시 찾지 못했어요. 일정이 바뀌었으면 "
                                                  "[고칠게요]로 알려 주세요.")
            return "stale"
        if filled(doc, body, s):
            self.a.messenger.reply_private(click, f"`{doc_id}`는 이미 이 일정대로 채웠어요.")
            return "stale"
        fields, new_body = fill(doc, body, s)
        res = self.a.store.update(doc_id, fields, body=new_body,
                                  message=f"records: {doc_id} filled from {owner}'s calendar")
        if not res.ok:
            return self.a._invalid(click, res.errors)
        if click.channel and click.message:
            card = self.a.expense_view(*self.a.store.read(doc_id))[0]
            self.a.redraw(click.channel, click.message,
                          card.noted(f"일정대로 채웠어요. 확인하고 확정해 주세요 — {self.a._stamp()}"))
        log.info("calendar fill on %s by %s", doc_id, owner)
        return "ok"

    def disconnect(self, handle: str, click: Click) -> str:
        if not self.a.people.is_person(click.user, handle):
            return self.a._deny(click, handle, "본인 캘린더")
        gone = self.a.calendars.disconnect(handle)
        if click.channel and click.message:
            card = person_settings.settings_card(handle, self.a.prefs.get(handle), self.a.config().brief.time,
                                                 calendar="")
            note = "캘린더 연결을 끊었어요. 주소도 지웠어요" if gone else "이미 끊겨 있어요"
            self.a.redraw(click.channel, click.message, card.noted(f"{note} — {self.a._stamp()}"))
        return "ok" if gone else "stale"
