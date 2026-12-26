"""Classify incoming messages into flows with plain code (no LLM).

    receipt     image in a DM, a mention, or a RECEIPT_CHANNELS channel
    invoice     PDF (tax invoice, service invoice, PDF receipt) or forwarded mail (.eml), with any photos sent along
    card_statement  card statement .csv (or a spreadsheet, which the flow asks to save as CSV)
    transcript  .txt / .vtt / .srt file
    audio       audio file (transcribed only if faster-whisper is installed)
    calendar    a calendar address (.ics, webcal://): checked first, so a secret address never becomes an
                `answer` or reaches the agent (calendars.py); also `캘린더` alone (how to connect)
    answer      reply to a question the agent is waiting on (ask_user)
    approval    purchase request wording ("품의", "사도 될까요", "구매 요청" ...)
    thread_tasks  "정리" said to the bot inside a thread or reply chain (thread_tasks.py)
    task        mentions another person and a deadline ("@jun 견적서 금요일까지")
    settings    `내 설정`: the person's own settings (person_settings.py)
    memory      `기억해: ...`, `잊어: ...`, `기억 목록`: team memory, code only (team_memory.py); checked before
                the words of thread_tasks, approval and task
    notes       `노트 목록`, `노트 지워: ...`: a team's notes, in its channel (team_notes.py); code only, like memory
    mywork      `내 할 일`: the person's view of today, this week, approvals and drafts (mywork.py)
    routine     a request on a schedule ("매주 월요일 9시에 ..."), `반복 목록`, `반복 취소 N` (routines.py)
    catchup     `놓친 거`, `따라잡기`, `요약해줘` (not in a thread): the channel since the person last spoke, and changed records (catchup.py)
    forward     a message forwarded from elsewhere, text only: not read, and the person hears what to do instead
    ask         anything else said to the bot
    help        an empty mention
    proactive   a message in a PROACTIVE_CHANNELS channel, not to the bot, that plain code says looks like a
                task, a decision or a purchase (proactive.detect): the bot offers a "기록할까요?" card

The input is a platform-neutral `messenger.Incoming`; the adapters drop bots, edits and
system messages before it gets here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from . import routines, team_memory, team_notes
from .calendars import address_in
from .messenger import MENTION, FileRef, Incoming
from .proactive import detect

IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif"}
DOCUMENT_EXT = {"pdf", "eml"}
DOCUMENT_MIME = {"application/pdf", "message/rfc822"}
TRANSCRIPT_EXT = {"txt", "vtt", "srt"}
STATEMENT_EXT = {"csv", "xlsx", "xls"}
STATEMENT_MIME = {"text/csv", "application/csv", "text/comma-separated-values", "application/vnd.ms-excel",
                  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
AUDIO_EXT = {"m4a", "mp3", "wav", "aac", "ogg", "oga", "opus", "flac", "webm", "mp4", "amr", "3gp"}
APPROVAL_WORDS = re.compile(r"품의|구매\s*(요청|승인|품의)|결제\s*요청|승인\s*(요청|해\s*주|부탁)|사도\s*(될까|돼|되나|괜찮)|"
                            r"구입\s*(요청|해도)")
DEADLINE_WORDS = re.compile(r"까지|마감|기한|데드라인|\d{1,2}\s*[/.]\s*\d{1,2}|\d{1,2}\s*월\s*\d{1,2}\s*일|"
                            r"오늘\s*중|내일|모레|이번\s*주|다음\s*주|[월화수목금토일]요일")
MYWORK_WORDS = re.compile(r"^내\s*(할\s*일|업무)\s*(보여\s*줘|뭐야|뭐\s*있어|목록)?\s*[?.!]*$")
SETTINGS_WORDS = re.compile(r"^(내\s*설정|설정\s*(보기|보여\s*줘)?)\s*(보여\s*줘|볼래)?\s*[?.!]*$")
THREAD_WORDS = re.compile(r"정리")
CATCHUP_WORDS = re.compile(r"^(놓친\s*(거|것|게|얘기|대화)(\s*(있어|있나|뭐야|뭐\s*있어|알려\s*줘|요약\s*해\s*줘|보여\s*줘))?|"
                           r"따라\s*잡기)\s*[?.!]*$")
SUMMARY_WORDS = re.compile(r"^(대화\s*)?요약\s*해\s*줘\s*[?.!]*$")   # outside a thread only (in one it is a question)
CALENDAR_WORDS = re.compile(r"^(내\s*)?캘린더(\s*(연결|등록|끊기|해제|설정|보기|어떻게\s*연결해|연결\s*방법))?\s*[?.!]*$")

__all__ = ["MENTION", "Route", "classify", "file_kind"]


@dataclass
class Route:
    kind: str
    channel: str
    user: str
    id: str                       # the message (Slack ts)
    thread: str | None            # where the bot's questions wait for the answer
    reply_to: str | None          # what the bot's replies attach to (None = top level of a DM)
    text: str                     # message text with the bot mention removed
    files: list[FileRef] = field(default_factory=list)
    is_dm: bool = False
    mentions: list[str] = field(default_factory=list)  # other people mentioned (user ids)
    time: float | None = None     # sent at, unix seconds
    conversation: str | None = None   # the thread or reply chain the message is in (Messenger.read_conversation)
    paste: str = ""               # Incoming.paste
    skipped: list[str] = field(default_factory=list)   # names of files sent along that this flow does not take

    made: list[str] = field(default_factory=list)      # ids the flow recorded (shared by copies of the route)

    def take(self, kinds: list[str], wanted: tuple[str, ...]) -> None:
        """Keep the files of the wanted kinds; the names of the others go to `skipped`."""
        self.skipped = [f.name for f, k in zip(self.files, kinds) if k not in wanted]
        self.files = [f for f, k in zip(self.files, kinds) if k in wanted]

    @classmethod
    def of(cls, msg: Incoming, kind: str = "") -> "Route":
        """The message as a route of `kind`, every field as received."""
        return cls(kind=kind, channel=msg.channel, user=msg.user, id=msg.id, thread=msg.thread,
                   reply_to=msg.reply_to, text=msg.text, files=list(msg.files), is_dm=msg.is_dm,
                   mentions=list(msg.mentions), time=msg.time, conversation=msg.conversation,
                   paste=msg.paste)


def file_kind(f: FileRef) -> str:
    ext = (f.filetype or f.name.rsplit(".", 1)[-1]).lower()
    mime = (f.mimetype or "").lower()
    name_ext = f.name.rsplit(".", 1)[-1].lower() if "." in (f.name or "") else ""
    if ext in DOCUMENT_EXT or name_ext in DOCUMENT_EXT or mime in DOCUMENT_MIME or ext == "email":
        return "invoice"
    if mime.startswith("image/") or ext in IMAGE_EXT:
        return "receipt"
    if ext in STATEMENT_EXT or mime in STATEMENT_MIME:
        return "card_statement"
    if ext in TRANSCRIPT_EXT or mime in ("text/vtt", "application/x-subrip"):
        return "transcript"
    if mime.startswith("audio/") or ext in AUDIO_EXT or mime.startswith("video/"):
        return "audio"
    if mime.startswith("text/"):
        return "transcript"
    return "unsupported"


def code_command(text: str) -> bool:
    """Whether `text` is one of the commands only code answers (no agent): memory, settings, calendar, one's own
    work, routines, catch-up. Said to the bot, it is never work for an AI staff member."""
    line = (text or "").strip()
    return bool(team_memory.command(line) or SETTINGS_WORDS.match(line) or CALENDAR_WORDS.match(line)
                or MYWORK_WORDS.match(line) or CATCHUP_WORDS.match(line) or routines.command(line)
                or routines.parse(line))


def classify(msg: Incoming, *, waiting: Callable[[str, str | None, str], bool] = lambda *a: False,
             receipt_channels: frozenset[str] | set[str] = frozenset(),
             proactive_channels: frozenset[str] | set[str] = frozenset()) -> Route | None:
    """Return the flow for a message, or None to ignore it."""
    route = Route.of(msg)

    asked = waiting(msg.channel, msg.in_thread, msg.user)
    if address_in(msg.text):   # a secret calendar address: code only, before anything could hand it to the agent
        if not (msg.is_dm or msg.addressed or asked or msg.channel in receipt_channels):
            return None
        route.kind = "calendar"
        route.files = []
        return route
    if asked and (msg.text.strip() or not msg.files):   # a file alone is not an answer: it is read as a file
        route.kind = "answer"
        route.skipped, route.files = [f.name for f in route.files], []
        return route
    if not msg.is_dm and not msg.addressed:
        kinds = [file_kind(f) for f in route.files]
        if msg.channel in receipt_channels and ("receipt" in kinds or "invoice" in kinds):
            route.kind = "invoice" if "invoice" in kinds else "receipt"
            route.files = [f for f, k in zip(route.files, kinds) if k in ("receipt", "invoice")]
            return route
        if msg.channel in proactive_channels and detect(msg.text, msg.mentions):
            route.kind = "proactive"
            route.files = []
            return route
        return None

    if route.files:
        kinds = [file_kind(f) for f in route.files]
        if "invoice" in kinds:   # documents, and the photos sent with them (the invoice flow hands those on)
            route.kind = "invoice"
            route.take(kinds, ("receipt", "invoice"))
            return route
        for kind in ("receipt", "card_statement", "transcript", "audio"):
            if kind in kinds:
                route.kind = kind
                route.take(kinds, (kind,))
                return route
        route.kind = "unsupported"
        return route
    if team_memory.command(msg.text):
        route.kind = "memory"
    elif team_notes.command(msg.text):
        route.kind = "notes"
    elif msg.conversation and THREAD_WORDS.search(msg.text):
        route.kind = "thread_tasks"
    elif not msg.text:
        route.kind = "help"
    elif SETTINGS_WORDS.match(msg.text.strip()):
        route.kind = "settings"
    elif CALENDAR_WORDS.match(msg.text.strip()):
        route.kind = "calendar"
    elif MYWORK_WORDS.match(msg.text.strip()):
        route.kind = "mywork"
    elif routines.command(msg.text) or routines.parse(msg.text):
        route.kind = "routine"
    elif CATCHUP_WORDS.match(msg.text.strip()) or (not msg.conversation and SUMMARY_WORDS.match(msg.text.strip())):
        route.kind = "catchup"
    elif APPROVAL_WORDS.search(msg.text):
        route.kind = "approval"
    elif msg.mentions and DEADLINE_WORDS.search(msg.text):
        route.kind = "task"
    else:
        route.kind = "ask"
    return route
