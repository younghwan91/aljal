"""What the core needs from a chat platform, in platform-neutral terms.

The core (`main.Secretary`, `actions.Actions`, `scheduler.Scheduler`) talks only to a
`Messenger` and reads only the types below. `slack_adapter.py` (and any other adapter)
translates them to and from its platform, so permission checks and record writes have
exactly one code path whatever the person clicks in.

Text in cards uses a small neutral markup: **bold**, `code`, `> quote` lines and • bullets.
Adapters turn it into their platform's syntax. Mentions are `<@user id>` everywhere.
What several adapters need for that is here once too (`plain`, `chunks`, `History`, `BOLD`).

Platforms differ in what they can draw. Each adapter says so in `Messenger.capabilities`, and the
core's wrapper (`hub.Routed`) stands in for what is missing: no modal -> the form's question as a
message whose answer is the person's next message, no edit -> a new message, no reactions or pins
-> skipped. docs/design.md ("어댑터 계약 v2") lists what an adapter implements.
"""
from __future__ import annotations

import collections
import re
import threading
import time
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

MAX_FILE_BYTES = 25 * 1024 * 1024
LIMIT_WAIT = 60   # seconds one send may wait for a platform's rate limit, all its tries together
# adapters normalise their mentions to this form; Teams user ids look like `29:1AbC-dEf_…`, NAVER WORKS ids have -
MENTION = re.compile(r"<@([A-Za-z0-9-]+|29:[A-Za-z0-9_.:=+/-]+)>")
BOLD = re.compile(r"\*\*(.+?)\*\*")   # the neutral markup's **bold**


# --------------------------------------------------------------------------- cards and forms

@dataclass(frozen=True)
class Confirm:
    """A second question before the click counts ("승인할까요?")."""
    title: str
    text: str
    yes: str


@dataclass(frozen=True)
class Persona:
    """Who a message appears to come from: a staff member's name and picture (empty: the platform's default)."""
    name: str
    avatar_url: str = ""


@dataclass(frozen=True)
class Button:
    label: str
    action_id: str        # cards.ACTION_IDS; actions.py dispatches on it
    value: str            # the record id
    style: str | None = None   # "primary", "danger" or None
    confirm: Confirm | None = None


@dataclass(frozen=True)
class Card:
    text: str                     # one-line summary: notification and fallback text
    title: str                    # first line, neutral markup
    lines: tuple[str, ...] = ()   # the rest, neutral markup
    buttons: tuple[Button, ...] = ()
    footer: str = ""              # plain status line, e.g. "확인됨 — @jun, 2026-12-08 10:00"

    def closed(self, note: str) -> "Card":
        """The same card without buttons and with a status line, for the update after a click."""
        return replace(self, buttons=(), footer=note)

    def noted(self, note: str) -> "Card":
        """The same card, buttons kept, with a status line."""
        return replace(self, footer=note)


@dataclass(frozen=True)
class Form:
    """A one-field text form (Slack modal) opened from a button."""
    kind: str             # cards.VIEW_*: what the submission is for
    title: str
    label: str
    placeholder: str
    meta: dict            # {"id": record id, "channel": card channel, "ts": card message}


# --------------------------------------------------------------------------- incoming

@dataclass(frozen=True)
class FileRef:
    id: str = ""
    name: str = ""
    mimetype: str = ""
    filetype: str = ""    # the platform's own type name when it gives one ("png", "text")
    url: str = ""
    size: int | None = None
    pasted: bool = False  # the platform's client made this file of a message too long to send (`Incoming.paste`)


@dataclass
class Incoming:
    """One message a person sent, already filtered of bots, edits and system messages."""
    user: str                     # platform user id
    channel: str
    id: str                       # the message (Slack ts)
    text: str                     # the bot's mention removed; other mentions as <@id>
    is_dm: bool = False
    addressed: bool = False       # the bot was mentioned
    in_thread: str | None = None  # the thread this message is in (answers to a question match on it)
    thread: str | None = None     # the thread the bot's questions about it wait in
    reply_to: str | None = None   # what the bot's replies attach to (None: top level)
    mentions: list[str] = field(default_factory=list)   # other people mentioned (user ids)
    files: list[FileRef] = field(default_factory=list)
    time: float | None = None     # sent at, unix seconds
    conversation: str | None = None   # the thread or reply chain it is part of, for read_conversation (opaque)
    paste: str = ""               # a long text pasted beside `text`: it may hold other people's words
    forwarded: bool = False       # it passes on somebody else's text, which is not in `text`: no order of this person


@dataclass(frozen=True)
class Said:
    """One message the bot read back (`Messenger.read_conversation`, `Messenger.read_channel`)."""
    id: str
    user: str                     # platform user id
    text: str                     # the bot's mention removed; other mentions as <@id>
    time: float | None = None     # unix seconds
    bot: bool = False             # written by a bot (this one included)


@dataclass
class Click:
    action_id: str
    value: str
    user: str                     # who clicked (platform user id)
    channel: str                  # where the card is
    message: str                  # the card message
    handle: Any = None            # the adapter's own handle for answering this click


@dataclass
class Submission:
    form: str                     # Form.kind
    user: str
    text: str
    meta: dict
    accept: Callable[[], None] = lambda: None
    reject: Callable[[str], None] = lambda message: None
    handle: Any = None            # the adapter's own handle for answering this submission


def after_confirm(outcome: str) -> str:
    """What a confirm prompt says once its button's handler has ended."""
    if outcome == "error":   # the handler may have written before it failed (actions.on_click tells the person)
        return "처리하다가 문제가 생겼어요."
    return "처리했어요." if outcome == "ok" else "처리하지 않았어요."


@dataclass(frozen=True)
class Sent:
    channel: str
    message: str


# --------------------------------------------------------------------------- what adapters share

def plain(text: str) -> str:
    """The neutral markup without ** and backticks, for the places a platform shows plain text."""
    return re.sub(r"\*\*|`", "", text)


def chunks(text: str, limit: int) -> list[str]:
    """Split a long message at line breaks into pieces of at most `limit` characters; none for a blank one."""
    out: list[str] = []
    buf = ""
    for line in (text or "").split("\n"):
        while len(line) > limit:
            if buf:
                out.append(buf)
                buf = ""
            out.append(line[:limit])
            line = line[limit:]
        if buf and len(buf) + 1 + len(line) > limit:
            out.append(buf)
            buf = line
        else:
            buf = f"{buf}\n{line}" if buf else line
    out.append(buf)
    return [piece for piece in out if piece.strip()]   # no platform takes a blank message


def wait_out(call: Callable[[], Any], wait_of: Callable[[Exception], float | None]) -> Any:
    """`call()`, tried again after the pause the platform's rate limit asks for: `wait_of(error)` in seconds, None for
    any other error. A refused call did nothing, so nothing goes out twice. Past LIMIT_WAIT the error is raised."""
    left = LIMIT_WAIT
    while True:
        try:
            return call()
        except Exception as e:
            wait = wait_of(e)
            if wait is None or max(wait, 1) > left:
                raise
        wait = max(wait, 1)
        left -= wait
        time.sleep(wait)


class History:
    """The messages this process saw, per chat, newest kept, for platforms whose API cannot read history.
    Bounded; lost on restart."""

    def __init__(self, per_chat: int = 300, chats: int = 200):
        self.per_chat, self.chats = per_chat, chats
        self._lock = threading.Lock()
        self._chats: collections.OrderedDict[str, collections.OrderedDict[str, tuple[Said, str | None, bool]]] = \
            collections.OrderedDict()

    def add(self, chat: str, said: Said, parent: str | None = None, in_thread: bool = False) -> None:
        """`parent`: the channel thread's first message, or the message this one replies to."""
        with self._lock:
            msgs = self._chats.pop(chat, None) or collections.OrderedDict()
            msgs[said.id] = (said, parent, in_thread)
            while len(msgs) > self.per_chat:
                msgs.popitem(last=False)
            self._chats[chat] = msgs
            while len(self._chats) > self.chats:
                self._chats.popitem(last=False)

    def conversation(self, chat: str, conversation: str, limit: int) -> list[Said]:
        """`Incoming.conversation` read back: a thread's messages, or a reply chain and the replies to it."""
        kind, _, rest = conversation.partition(":")
        with self._lock:
            msgs = dict(self._chats.get(chat) or {})
        if kind == "thread":            # thread:<channel>:<first message>
            top = rest.rsplit(":", 1)[-1]
            return [s for s, parent, _ in msgs.values() if s.id == top or parent == top][-limit:]
        if kind != "reply":
            return []
        found, seen, ref = [], set(), rest
        while ref and ref in msgs and ref not in seen and len(found) < limit:
            seen.add(ref)
            said, ref, _ = msgs[ref]
            found.append(said)
        ids = {s.id for s in found}
        later = [s for s, parent, _ in msgs.values() if parent in ids and s.id not in ids]
        return (list(reversed(found)) + later)[:limit]

    def since(self, chat: str, since: float, limit: int) -> list[Said]:
        """The chat's own messages (not thread replies) after `since`, oldest first, the newest `limit`."""
        with self._lock:
            msgs = [s for s, _, in_thread in (self._chats.get(chat) or {}).values() if not in_thread]
        return [s for s in msgs if (s.time or 0) > since][-limit:]


# --------------------------------------------------------------------------- the interface

@dataclass(frozen=True)
class Capabilities:
    """What a platform can draw or do. Missing ones get the core's stand-in (hub.Routed)."""
    threads: bool = False     # replies can go in a thread under a message (else: a reply, or top level)
    edit: bool = False        # a sent message can be changed (`update`); else the new card is a new message
    modal: bool = False       # `open_form` opens a form; else the question goes out as a message
    home: bool = False        # a per-person home view (`publish_home`, Slack App Home); else a pinned DM
    pin: bool = False         # `pin` works (the pinned 내 할 일 DM)
    reactions: bool = False   # `react` works (the 👀 on a received message)
    files_in: bool = False    # people can send files the bot downloads (receipts, transcripts)
    dm: bool = False          # the bot can open a DM with a person by user id (`send_dm`)
    text_in: bool = True      # what people type reaches the bot, so it can ask and wait for the answer (ask_user)
    text_edit: bool = True    # with `edit`: plain messages can be edited too (`edit_text`); else only cards
    edit_within: int = 0      # seconds after sending that `update` can still edit (0: no limit); later it re-sends


class Messenger:
    """The calls the core makes. Every method blocks; the core calls them from worker threads."""

    name = ""            # "slack"; also report.py's --format and a task's `source`
    label = ""           # "Slack", for messages to people and the agent prompt
    id_column = ""       # INV-PEOPLE column holding this platform's user ids
    card_field: str | None = None   # record field noting the card message, if the platform keeps one
    capabilities = Capabilities()

    def edits_old(self, channel: str) -> bool:
        """True when a card sent there days ago can still be edited (else `update` sends a second message)."""
        return self.capabilities.edit and not self.capabilities.edit_within

    @property
    def home_tab(self) -> bool:
        """A per-person home view the bot publishes (Slack App Home); else a pinned DM (mywork.py)."""
        return self.capabilities.home

    def mention(self, user: str) -> str:
        return f"<@{user}>"

    def send_dm(self, user: str, content: str | Card) -> Sent:
        raise NotImplementedError

    def post(self, channel: str, content: str | Card, reply_to: str | None = None) -> Sent:
        raise NotImplementedError

    def post_as(self, channel: str, persona: Persona, text: str, thread: str | None = None) -> Sent:
        """Post `text` as a staff member. Platforms that cannot show another name write it as a bold first line."""
        return self.post(thread or channel, f"**{persona.name}**\n{text}")

    def reaches(self, channel: str) -> bool | None:
        """Whether the bot can see `channel` and write in it: False only when the platform says no, None when it does
        not answer. True where it cannot be asked."""
        return True

    def open_thread(self, channel: str, message: str, name: str) -> str | None:
        """Start a thread on `message` and return its id; None where the platform has no such thread."""
        return None

    def archive_thread(self, thread: str) -> bool:
        """Archive a finished thread so it leaves the active sidebar; False where unsupported or refused."""
        return False

    def update(self, channel: str, message: str, card: Card) -> None:
        raise NotImplementedError

    def edit_text(self, channel: str, message: str, text: str) -> None:
        """Replace the text of a plain message the bot sent (`post` of a str): the progress message
        (progress.py). Only called on platforms with `capabilities.edit`."""
        raise NotImplementedError

    def reply_private(self, click: Click, text: str) -> None:
        """A note only the clicker sees (refusals, stale cards)."""
        raise NotImplementedError

    def open_form(self, click: Click, form: Form) -> None:
        raise NotImplementedError

    def react(self, channel: str, message: str, name: str = "eyes") -> None:
        raise NotImplementedError

    def download(self, file: FileRef) -> bytes:
        raise NotImplementedError

    def download_to(self, file: FileRef, dest, limit: int) -> None:
        """Write the file to `dest`, refusing more than `limit` bytes. Adapters that can stream override this
        (a long recording never sits in memory); this default goes through `download`."""
        data = self.download(file)
        if len(data) > limit:
            raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
        Path(dest).write_bytes(data)

    def publish_home(self, user: str, card: Card) -> None:
        """Replace the person's home view (platforms with `home_tab`)."""
        raise NotImplementedError

    def pin(self, channel: str, message: str) -> None:
        raise NotImplementedError

    def read_conversation(self, channel: str, conversation: str, limit: int = 200) -> list[Said]:
        """The messages of `Incoming.conversation` (a thread, or a reply chain), oldest first."""
        raise NotImplementedError

    def read_channel(self, channel: str, since: float, limit: int = 300) -> list[Said]:
        """The channel's own messages (not thread replies) sent after `since` (unix seconds), oldest first;
        the newest `limit` of them when there are more."""
        raise NotImplementedError


def fetch_url(url: str, headers: dict | None = None, limit: int = MAX_FILE_BYTES) -> tuple[bytes, str]:
    """(bytes, content type) of an https URL, refusing anything over `limit`."""
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 (platform https URLs)
        ctype = resp.headers.get("Content-Type", "")
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
    return data, ctype
