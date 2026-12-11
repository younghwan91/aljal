"""Per-person settings: when a person gets their brief, when the bot keeps quiet, how their mail drafts sound.

Three work settings and nothing else, kept in the bot's own state db (`.aljal/state.db`, Discord
`state-discord.db`), keyed by @handle. Never in the records repo, never in git; logs name the key only.

  brief_time   weekday HH:MM of the person's brief DM (default: aljal.toml [brief].time)
  quiet_hours  HH:MM-HH:MM, may cross midnight: no DM from the scheduler in this window (brief,
               reminders); what falls due then waits until it ends. Answers to the person's own
               messages and clicks are not held. Reminders also keep the company night (21:00-08:00).
  mail_tone    formal / normal / brief (격식 / 보통 / 간결): the tone the agent writes their mail drafts in

The agent hears them in conversation ("나 아침 9시 반에 브리핑 줘") and calls its `propose_setting`
tool; after the run the bot DMs the person a card [저장] [건너뛰기]. Only that person's [저장] saves
(actions.py checks the clicker). `내 설정` shows the three, with a button to clear each one set.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import cards
from .messenger import Button, Card, Messenger

KEYS = {"brief_time": "브리핑 시간", "quiet_hours": "조용한 시간", "mail_tone": "메일 말투"}
TONES = {"formal": "격식", "normal": "보통", "brief": "간결"}
# what the agent is told for each tone; normal is the mail-draft skill as written
TONE_NOTES = {
    "formal": "the most formal business Korean: 습니다체, a full greeting and closing, set phrases such as "
              "드립니다 and 부탁드립니다, no abbreviations",
    "brief": "short: still 습니다체, a one-line greeting, the point in the first sentence, at most about five "
             "lines of body, no extra pleasantries",
}
TONE_FLOWS = ("ask", "transcript", "reply_draft", "mail_followup")   # agent runs that may write a mail draft
MAX_PROPOSALS = 3                                    # per agent run
SEP = "|"                                            # inside button values (Discord custom ids use ':')
TIME = re.compile(r"^([01]?\d|2[0-3])[:시]\s*([0-5]\d)?분?$")
NIGHT = "21:00~08:00"                                # the company night reminders keep anyway (scheduler.py)


# --------------------------------------------------------------------------- values

def _time(text: str) -> str | None:
    m = TIME.match((text or "").strip())
    return f"{int(m[1]):02d}:{int(m[2] or 0):02d}" if m else None


def normalize(key: str, value: str) -> tuple[str, str]:
    """(stored value, "") or ("", what is wrong) for a proposed setting."""
    value = (value or "").strip()
    if key == "brief_time":
        t = _time(value)
        return (t, "") if t else ("", "brief_time is HH:MM, 24-hour (e.g. 09:30)")
    if key == "quiet_hours":
        parts = re.split(r"\s*[-~–]\s*", value)
        times = [_time(p) for p in parts] if len(parts) == 2 else []
        if len(times) != 2 or None in times:
            return "", "quiet_hours is HH:MM-HH:MM, start then end, 24-hour (e.g. 22:00-08:00)"
        if times[0] == times[1]:
            return "", "quiet_hours needs a start and an end that differ"
        return f"{times[0]}-{times[1]}", ""
    if key == "mail_tone":
        code = value if value in TONES else next((c for c, label in TONES.items() if label == value), "")
        return (code, "") if code else ("", f"mail_tone is one of {', '.join(TONES.values())}")
    return "", f"key is one of {', '.join(KEYS)}"


def describe(key: str, value: str) -> str:
    """A stored value as people read it."""
    if key == "brief_time":
        return f"평일 {value}"
    if key == "quiet_hours":
        start, end = value.split("-")
        return f"{start}~{end}" + (" (다음 날)" if end < start else "")
    if key == "mail_tone":
        return TONES.get(value, value)
    return value


def _hm(text: str) -> tuple[int, int]:
    h, m = text.split(":")
    return int(h), int(m)


@dataclass(frozen=True)
class Prefs:
    brief_time: str = ""
    quiet_hours: str = ""
    mail_tone: str = ""

    def quiet_at(self, t: dt.time) -> bool:
        if not self.quiet_hours:
            return False
        start, end = (dt.time(*_hm(x)) for x in self.quiet_hours.split("-"))
        t = t.replace(second=0, microsecond=0, tzinfo=None)
        return start <= t < end if start < end else (t >= start or t < end)

    def quiet_until(self, at: dt.datetime) -> dt.datetime:
        """`at` itself, or the end of the quiet hours `at` falls in."""
        if not self.quiet_at(at.time()):
            return at
        hour, minute = _hm(self.quiet_hours.split("-")[1])
        end = at.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return end if end > at else end + dt.timedelta(days=1)


def brief_due(day: dt.date, prefs: Prefs, default: str, tz: dt.tzinfo) -> dt.datetime:
    """When a person's brief goes out on `day`: their time (else the company's), after their quiet hours."""
    return prefs.quiet_until(dt.datetime.combine(day, dt.time(*_hm(prefs.brief_time or default)), tz))


def tone_note(handle: str | None, tone: str) -> str:
    """The line the agent prompt gets for the person's mail tone ("" for the default)."""
    if not handle or tone not in TONE_NOTES:
        return ""
    return (f"\nWhen you write a mail draft for {handle}, they asked for the tone {TONES[tone]}: {TONE_NOTES[tone]}. "
            "The facts rules of skills/mail-draft still apply.")


# --------------------------------------------------------------------------- the store

@dataclass(frozen=True)
class Proposal:
    id: str
    handle: str
    key: str
    value: str
    state: str     # open, saved, skipped


class SettingsDB:
    """Settings and open proposals in the state db, next to `store.State`'s tables. Not records."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS person_settings (handle TEXT NOT NULL, key TEXT NOT NULL, "
                       "value TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (handle, key))")
            db.execute("CREATE TABLE IF NOT EXISTS setting_proposals (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                       "handle TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, state TEXT NOT NULL, "
                       "at TEXT NOT NULL)")

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _now() -> str:
        return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    def get(self, handle: str | None) -> Prefs:
        if not handle:
            return Prefs()
        with self._db() as db:
            rows = db.execute("SELECT key, value FROM person_settings WHERE handle = ?", (handle,)).fetchall()
        return Prefs(**{k: v for k, v in rows if k in KEYS})

    def set(self, handle: str, key: str, value: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO person_settings (handle, key, value, at) VALUES (?, ?, ?, ?)",
                       (handle, key, value, self._now()))

    def clear(self, handle: str, key: str) -> bool:
        with self._db() as db:
            return db.execute("DELETE FROM person_settings WHERE handle = ? AND key = ?", (handle, key)).rowcount > 0

    def propose(self, handle: str, key: str, value: str) -> str:
        with self._db() as db:
            cur = db.execute("INSERT INTO setting_proposals (handle, key, value, state, at) VALUES (?, ?, ?, 'open', ?)",
                             (handle, key, value, self._now()))
        return str(cur.lastrowid)

    def proposal(self, pid: str) -> Proposal | None:
        if not str(pid).isdigit():
            return None
        with self._db() as db:
            row = db.execute("SELECT id, handle, key, value, state FROM setting_proposals WHERE id = ?",
                             (int(pid),)).fetchone()
        return Proposal(str(row[0]), *row[1:]) if row else None

    def close(self, pid: str, state: str) -> None:
        with self._db() as db:
            db.execute("UPDATE setting_proposals SET state = ? WHERE id = ?", (state, int(pid)))


# --------------------------------------------------------------------------- cards

PRIVATE = "봇에만 저장하고 회사 기록(레포)에는 남기지 않아요."
WHAT = {
    "brief_time": "평일 이 시각에 그날 챙길 일을 DM으로 보내요.",
    "quiet_hours": "이 시간에는 브리핑·리마인드 DM을 보내지 않고, 끝나면 보내요.",
    "mail_tone": "메일 초안을 이 말투로 써요.",
}


def current(key: str, prefs: Prefs, default_brief: str) -> str:
    value = getattr(prefs, key)
    if value:
        return describe(key, value)
    return {"brief_time": f"평일 {default_brief} (회사 기본)",
            "quiet_hours": f"없음 (리마인드는 밤 {NIGHT}에 보내지 않아요)",
            "mail_tone": "보통 (기본)"}[key]


def proposal_card(pid: str, key: str, value: str, prefs: Prefs, default_brief: str, buttons: bool = True) -> Card:
    label = KEYS[key]
    lines = (f"{label}: **{describe(key, value)}** (지금: {current(key, prefs, default_brief)})", WHAT[key], PRIVATE)
    row = (Button("저장", cards.SETTING_SAVE, pid, "primary"), Button("건너뛰기", cards.SETTING_SKIP, pid)) if buttons else ()
    return Card(f"설정 저장할까요? {label} {describe(key, value)}", "**설정을 바꿀까요?**", lines, row)


def settings_card(handle: str, prefs: Prefs, default_brief: str, calendar: bool | None = None) -> Card:
    """`calendar`: whether the person connected a calendar (calendars.py); None leaves the line out.
    The card never shows the calendar's address, only that it is connected."""
    lines = tuple(f"{label}: {current(key, prefs, default_brief)}" for key, label in KEYS.items())
    if calendar is not None:
        lines += ("캘린더: 연결됨 (읽기만 해요)" if calendar else
                  "캘린더: 연결 안 됨 (`캘린더`라고 말하면 연결 방법을 알려 드려요)",)
    lines += ("바꾸려면 `아침 9시 반에 브리핑 줘`, `밤 10시부터 아침 8시까지 연락하지 마`, `메일은 간결하게 써줘`처럼 "
              "말해 주세요.", PRIVATE)
    row = tuple(Button(f"{label} 지우기", cards.SETTING_RESET, f"{handle}{SEP}{key}")
                for key, label in KEYS.items() if getattr(prefs, key))
    if calendar:
        row += (Button("캘린더 끊기", cards.CALENDAR_DISCONNECT, handle),)
    return Card(f"내 설정 {handle}", f"**내 설정** {handle}", lines, row)


def offer(db: SettingsDB, messenger: Messenger, handle: str, user: str, proposals: list[tuple[str, str]],
          default_brief: str) -> int:
    """DM the person one card per setting the agent proposed. Nothing is saved before their [저장]."""
    for key, value in proposals:
        pid = db.propose(handle, key, value)
        messenger.send_dm(user, proposal_card(pid, key, value, db.get(handle), default_brief))
    return len(proposals)


def propose(ctx, args: dict) -> tuple[str, bool]:
    """The agent's propose_setting tool on a RunContext: (text for the agent, is error)."""
    key = str(args.get("key") or "").strip()
    value, error = normalize(key, str(args.get("value") or ""))
    if error:
        return error, True
    if len(ctx.settings) >= MAX_PROPOSALS:
        return f"at most {MAX_PROPOSALS} settings in one go", True
    if (key, value) not in ctx.settings:
        ctx.settings.append((key, value))
    return (f"noted {key} = {value}. After you finish, the bot DMs {ctx.requester} a card to save it "
            "([저장] [건너뛰기]); nothing is saved until they press [저장]. Tell them so; do not say it is saved."), False


TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "key": {"type": "string", "enum": list(KEYS),
                "description": "brief_time: when they get their weekday brief; quiet_hours: when the bot must not "
                               "DM them; mail_tone: how their mail drafts should sound"},
        "value": {"type": "string", "description": "brief_time: HH:MM, 24-hour (09:30). quiet_hours: HH:MM-HH:MM, "
                  "start then end, may cross midnight (22:00-08:00; given only the start of a night, end it at 08:00). "
                  "mail_tone: 격식, 보통 or 간결"},
    },
    "required": ["key", "value"],
}
