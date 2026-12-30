"""NAVER WORKS: Bot API 2.0 callbacks in, plain HTTPS calls out (bot/naverworks/ is the client layer).

Like the other adapters this only translates. Callback events become neutral `Incoming` messages and
`Click`s for the same actions.py handlers; the core's cards become button templates.

- Receiving: NAVER WORKS posts every event to the shared webhook server (webhooks.py) at
  `/hooks/naverworks`. `X-WORKS-Signature` (HMAC-SHA256 of the raw body with the Bot Secret) and
  `X-WORKS-BotId` are checked before the JSON is read; the server answers 200 at once and the event
  goes to bounded worker pools (messages and clicks apart), so the core runs in threads.
- Buttons: a button template allows only message, uri and copy actions, so a button is a *message*
  action carrying a postback value (render.py). Pressing it posts its label as the person's message and
  the callback is a message event whose `content.postback` is ours: `<step>:<card key>:<action>:<value>`.
  Callbacks carry no message id, so the card key (a random token per sent card, `CardStore` in the state
  db) tells which message was pressed; cards keep working after a restart.
- Confirm-first buttons (approve) answer with a second template, "승인할까요?" [승인] [취소].
- No modal: hub.Routed asks the form's question in a message and takes the clicker's next message.
- Edits: only templates, only within 24 h of sending, same type. `update` edits a template card it sent
  less than 24 h ago and otherwise posts the new card as a new message. Text messages are never edited.
- Message ids: callbacks have none, so an incoming message's id is `<issuedTime>:<userId>`.
- Files: a callback carries only a fileId. In a DM or a receipt channel the adapter downloads the file
  first (`download_to`, streamed to a spool file) to learn its name and type, so the core can classify
  it; the core's own download then reads the spool file, which is removed when the message is handled.
- What NAVER WORKS lacks: private notes (a refusal goes to the clicker by DM), reactions, pins, a home
  tab (the pinned DM is skipped too: no pins), reading history (`messenger.History`: what this process saw), and,
  undocumented, mentions in inbound text (in rooms only receipt and proactive channels are read).
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
import shutil
import threading
import time
from functools import partial
from pathlib import Path
from typing import Callable

from .hub import Endpoint
from .limits import KIND_LIMITS
from .messenger import (MAX_FILE_BYTES, Button, Capabilities, Card, Click, FileRef, Form, History, Incoming, Messenger,
                        Said, Sent, after_confirm, chunks)
from .naverworks import render, verify
from .naverworks.api import NaverWorksAPI, NaverWorksError
from .statedb import StateDB
from .webhooks import Workers

log = logging.getLogger(__name__)

WEBHOOK_PATH = "/hooks/naverworks"
EDIT_WINDOW = 24 * 3600 - 300        # templates can be edited within 24 h of sending; keep 5 min to spare
CHUNK = 1500                         # source characters per text message: a mention grows by a quarter, the limit is 2000
SPOOL_LIMIT = max(KIND_LIMITS.values())   # the largest attachment the core takes (audio)
ID_COMMANDS = ("/id", "내 아이디", "내 id")
TEMPLATE = "template"
MORE = "more"                        # a further message with the buttons one template has no room for
RECORD_ID = re.compile(r"\b[A-Z]{2,5}-[0-9][0-9A-Za-z-]*")

ID_TEXT = ("비서 Clara예요. 이 대화에서 영수증 사진, 품의, 업무 지시, 질문을 받아요.\n"
           "NAVER WORKS ID: {user}\n회사 INV-PEOPLE의 'NAVER WORKS ID' 칸에 이 값이 있어야 카드를 받고 버튼을 누를 수 있어요.")


# --------------------------------------------------------------------------- sent cards

class CardStore(StateDB):
    """The cards this bot sent: card key -> (channel, message, kind, sent at, origin). Bounded.

    `origin` is set for a confirm message and for one with further buttons (MORE): the message of their card."""

    TABLES = (
        "CREATE TABLE IF NOT EXISTS naverworks_cards (key TEXT PRIMARY KEY, channel TEXT NOT NULL, "
        "message TEXT NOT NULL, kind TEXT NOT NULL, at REAL NOT NULL, origin TEXT NOT NULL DEFAULT '')",
        "CREATE INDEX IF NOT EXISTS naverworks_cards_message ON naverworks_cards (channel, message)",
    )

    def __init__(self, path: Path, limit: int = 20000):
        super().__init__(path)
        self.limit = limit

    @staticmethod
    def new_key() -> str:
        return secrets.token_urlsafe(6)     # 8 characters of A-Z a-z 0-9 - _ (never ":")

    def put(self, key: str, channel: str, message: str, kind: str, at: float, origin: str = "") -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO naverworks_cards (key, channel, message, kind, at, origin) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (key, channel, message, kind, at, origin))
            db.execute("DELETE FROM naverworks_cards WHERE key IN (SELECT key FROM naverworks_cards "
                       "ORDER BY at DESC, key LIMIT -1 OFFSET ?)", (self.limit,))

    def get(self, key: str) -> dict | None:
        if not key:
            return None
        with self._db() as db:
            row = db.execute("SELECT channel, message, kind, at, origin FROM naverworks_cards WHERE key = ?",
                             (key,)).fetchone()
        return dict(zip(("channel", "message", "kind", "at", "origin"), row), key=key) if row else None

    def by_message(self, channel: str, message: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT key, kind, at FROM naverworks_cards WHERE channel = ? AND message = ?",
                             (channel, message)).fetchone()
        return {"key": row[0], "kind": row[1], "at": row[2]} if row else None

    def more(self, channel: str, message: str) -> list[str]:
        """The messages holding further buttons of the card `message`, in the order sent."""
        with self._db() as db:
            rows = db.execute("SELECT message FROM naverworks_cards WHERE channel = ? AND origin = ? AND kind = ? "
                              "ORDER BY rowid", (channel, message, MORE)).fetchall()
        return [r[0] for r in rows]


# --------------------------------------------------------------------------- files

class Spool:
    """Files downloaded ahead of the core (to learn their name and type), by fileId, until the message is done."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._files: dict[str, Path] = {}
        shutil.rmtree(self.root, ignore_errors=True)   # left over from a crash: nobody waits for them

    def path_for(self, file_id: str) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root / hashlib.sha256(file_id.encode()).hexdigest()[:32]

    def keep(self, file_id: str, path: Path) -> None:
        with self._lock:
            self._files[file_id] = path

    def get(self, file_id: str) -> Path | None:
        with self._lock:
            p = self._files.get(file_id)
        return p if p is not None and p.exists() else None

    def drop(self, file_id: str) -> None:
        with self._lock:
            p = self._files.pop(file_id, None)
        if p is not None:
            p.unlink(missing_ok=True)


def _ext(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


# --------------------------------------------------------------------------- neutral -> NAVER WORKS

class NaverWorksMessenger(Messenger):
    name = "naverworks"
    label = "NAVER WORKS"
    id_column = "NAVER WORKS ID"
    card_field = None    # the card message is kept in the bot's state db only
    capabilities = Capabilities(threads=False, edit=True, modal=False, home=False, pin=False, reactions=False,
                                files_in=True, dm=True, edit_within=EDIT_WINDOW,
                                text_edit=False)   # only templates (cards) can be edited

    def __init__(self, api, cards: CardStore, spool: Spool, history: History | None = None,
                 clock: Callable[[], float] = time.time):
        self.api = api
        self.cards = cards
        self.spool = spool
        self.history = history or History()
        self.clock = clock

    # ---------------------------------------------------------------- sending

    def _deliver(self, channel: str, content: dict) -> str:
        kind, target = render.split_channel(channel)
        if not target:
            raise ValueError(f"NAVER WORKS needs a user or channel id, not {channel!r}")
        if kind == "user":
            return str(self.api.send_to_user(target, content))
        return str(self.api.send_to_channel(target, content))

    def _remember(self, channel: str, message: str, text: str) -> None:
        if message:
            self.history.add(channel, Said(id=message, user="", text=text, time=self.clock(), bot=True))

    def _send_card(self, channel: str, card: Card) -> Sent:
        if not card.buttons:
            message = self._deliver(channel, render.render_card(card))
        else:
            first, *more = render.split_buttons(card)
            message = self._send_template(channel, first, TEMPLATE)
            for part in more:
                self._send_template(channel, part, MORE, origin=message)
        self._remember(channel, message, card.text)
        return Sent(channel, message)

    def _send_template(self, channel: str, card: Card, kind: str, origin: str = "") -> str:
        key = self.cards.new_key()
        message = self._deliver(channel, render.render_card(card, key=key))
        self.cards.put(key, channel, message, kind, self.clock(), origin=origin)
        return message

    def _send(self, channel: str, content: str | Card) -> Sent:
        if isinstance(content, Card):
            return self._send_card(channel, content)
        message = ""
        for part in chunks(content, CHUNK):
            message = self._deliver(channel, render.render_text(part))
            self._remember(channel, message, part)
        return Sent(channel, message)

    def send_dm(self, user: str, content: str | Card) -> Sent:
        return self._send(f"{render.DM_PREFIX}{user}", content)

    def post(self, channel: str, content: str | Card, reply_to: str | None = None) -> Sent:
        """No threads or reply references: everything goes to the room itself."""
        return self._send(str(channel), content)

    def _edit(self, channel: str, message: str, card: Card) -> bool:
        """Edit a template this bot sent less than 24 h ago; False when NAVER WORKS would not allow it."""
        sent = self.cards.by_message(channel, message) if message else None
        if not sent or sent["kind"] not in (TEMPLATE, MORE) or self.clock() - sent["at"] >= EDIT_WINDOW:
            return False
        content = render.render_card(card, editable=True, key=sent["key"], record_id=_record_id(card))
        kind, target = render.split_channel(channel)
        try:
            if kind == "user":
                self.api.update_user_message(target, message, content)
            else:
                self.api.update_channel_message(target, message, content)
        except NaverWorksError as e:
            log.info("could not edit a NAVER WORKS card (%s)", e.status or "network")
            return False
        return True

    def update(self, channel: str, message: str, card: Card) -> None:
        """Edit a template card sent less than 24 h ago; otherwise the new card goes out as a new message."""
        first, *more = render.split_buttons(card)
        if not self._edit(channel, message, first):
            self._send_card(channel, card)
            return
        shown = self.cards.more(channel, message)
        for n, part in enumerate(more):
            if n >= len(shown) or not self._edit(channel, shown[n], part):
                self._send_template(channel, part, MORE, origin=message)
        for old in shown[len(more):]:   # fewer buttons than before: nothing old stays to be pressed
            self._edit(channel, old, Card(card.text, card.title, ("위 카드를 봐 주세요.",)))

    def reply_private(self, click: Click, text: str) -> None:
        """No ephemeral messages: the clicker gets it by DM (in a 1:1 room that is the same room)."""
        self.send_dm(click.user, text)

    def open_form(self, click: Click, form: Form) -> None:
        raise NotImplementedError("NAVER WORKS has no forms; hub.Routed asks in a message")

    def react(self, channel: str, message: str, name: str = "eyes") -> None:
        raise NotImplementedError("NAVER WORKS bots cannot react")

    def pin(self, channel: str, message: str) -> None:
        raise NotImplementedError("NAVER WORKS bots cannot pin")

    def publish_home(self, user: str, card: Card) -> None:
        raise NotImplementedError("NAVER WORKS has no home tab")

    def download(self, file: FileRef) -> bytes:
        spooled = self.spool.get(file.id)
        if spooled is not None:
            if spooled.stat().st_size > MAX_FILE_BYTES:
                raise ValueError(f"file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
            return spooled.read_bytes()
        data, _, _ = self.api.download(file.id, MAX_FILE_BYTES)
        return data

    def download_to(self, file: FileRef, dest, limit: int) -> None:
        spooled = self.spool.get(file.id)
        if spooled is None:
            self.api.download_to(file.id, Path(dest), limit)
            return
        if spooled.stat().st_size > limit:
            raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
        shutil.copyfile(spooled, dest)

    def read_conversation(self, channel: str, conversation: str, limit: int = 200) -> list[Said]:
        return []     # no threads or reply chains

    def read_channel(self, channel: str, since: float, limit: int = 300) -> list[Said]:
        """The room's messages after `since` that this process saw (the Bot API has no history)."""
        return self.history.since(channel, since, limit)

    # ---------------------------------------------------------------- receiving (worker threads)

    def fetch_files(self, event: dict) -> list[FileRef]:
        """Download each file of a message event to the spool, learning its name and type."""
        out = []
        for f in event.get("files") or []:
            path = self.spool.path_for(f["id"])
            try:
                ctype, name = self.api.download_to(f["id"], path, SPOOL_LIMIT)
            except (NaverWorksError, OSError, ValueError) as e:
                log.warning("NAVER WORKS file download failed: %s", e)
                out.append(FileRef(id=f["id"], name=f.get("name", ""), mimetype=f.get("mimetype", "")))
                continue
            self.spool.keep(f["id"], path)
            mimetype = ctype if ctype and ctype != "application/octet-stream" else f.get("mimetype", "")
            out.append(FileRef(id=f["id"], name=name, mimetype=mimetype, filetype=_ext(name),
                               size=path.stat().st_size))
        return out

    def incoming(self, event: dict, files: list[FileRef] | None = None) -> Incoming:
        refs = files if files is not None else [FileRef(id=f["id"], mimetype=f.get("mimetype", ""))
                                                for f in event.get("files") or []]
        msg = Incoming(user=event["user"], channel=event["channel"], id=event["id"], text=event.get("text", ""),
                       is_dm=event["is_dm"], addressed=event["addressed"], in_thread=None, thread=None, reply_to=None,
                       mentions=[], files=refs, time=event.get("time"), conversation=None)
        if msg.text:
            self.history.add(msg.channel, Said(id=msg.id, user=msg.user, text=msg.text, time=msg.time))
        return msg

    def on_click(self, event: dict, inbox) -> str:
        """One button press: ask first, or run the handler with the card's message found by its key."""
        user, channel, step = event["user"], event["channel"], event["step"]
        action_id, value = event["action_id"], event["value"]
        sent = self.cards.get(event.get("card", ""))
        if sent is None:
            self.send_dm(user, "오래된 버튼이에요. 최근 카드에서 다시 눌러 주세요.")
            return "stale"
        card = sent["origin"] if sent["kind"] == MORE else sent["message"]
        if step == "no":
            self._close_prompt(sent, "취소했어요.")
            return "cancelled"
        if step == "ask":
            confirm = inbox.confirm_for(action_id, value, user)
            if confirm:
                key = self.cards.new_key()
                content = render.render_confirm(Button(confirm.yes, action_id, value, confirm=confirm), key=key)
                message = self._deliver(sent["channel"], content)
                self.cards.put(key, sent["channel"], message, TEMPLATE, self.clock(), origin=card)
                return "asked"
            # the record moved on and its card has no such button: the handler says so
        message, prompt = card, None
        if step == "yes":
            prompt, message = sent, sent["origin"]
            self._close_prompt(prompt, "처리하고 있어요.")
        outcome = inbox.click(Click(action_id, value, user, channel, message))
        if prompt:
            self._close_prompt(prompt, after_confirm(outcome))
        return outcome

    def _close_prompt(self, sent: dict, note: str) -> None:
        """The confirm message without its buttons, so it cannot be pressed twice."""
        try:
            self._edit(sent["channel"], sent["message"], Card(note, note))
        except (OSError, ValueError) as e:
            log.info("could not close the confirm message: %s", e)


def _record_id(card: Card) -> str:
    """What the closed card's one `copy` action copies: its record id, else its title."""
    for text in (card.title, *card.lines):
        found = RECORD_ID.search(render.plain(text))
        if found:
            return found.group(0)
    return render.plain(card.title)[:100] or "Clara"


# --------------------------------------------------------------------------- the callback loop

class Receiver:
    """Routes callbacks to bounded worker pools: messages in one, clicks and answers in the other, so neither waits
    behind agent runs."""

    def __init__(self, messenger: NaverWorksMessenger, inbox, receipt_channels: frozenset[str] = frozenset(),
                 messages: Workers | None = None, clicks: Workers | None = None):
        self.m = messenger
        self.inbox = inbox
        self.receipt_channels = receipt_channels
        self.messages = messages or Workers(8, 200, "aljal-nw-msg")
        self.clicks = clicks or Workers(4, 100, "aljal-nw-click")

    def event(self, body: dict, block: bool = False, timeout: float | None = None) -> bool:
        """Queue one callback; False when the pool is full (the webhook answers 503 so NAVER WORKS retries)."""
        event = render.parse_event(body) if isinstance(body, dict) else None
        if event is None:
            return True
        if event["kind"] == "click":
            return self.clicks.submit(self.m.on_click, event, self.inbox, block=block, timeout=timeout)
        messages = partial(self.messages.submit, block=block, timeout=timeout)
        if event["files"] or (event["is_dm"] and event["text"].strip().lower() in ID_COMMANDS):
            return messages(self.message, event)   # files are fetched first: slow
        return self.inbox.receive(self.m.incoming(event), partial(self.clicks.submit, block=block, timeout=timeout),
                                  messages)

    def message(self, event: dict) -> str | None:
        if event["is_dm"] and event["text"].strip().lower() in ID_COMMANDS:
            self.m.send_dm(event["user"], ID_TEXT.format(user=event["user"]))
            return "id"
        files = None
        if event["files"] and (event["is_dm"] or event["channel"] in self.receipt_channels) \
                and self.inbox.knows(event["user"]):
            files = self.m.fetch_files(event)
        try:
            return self.inbox.message(self.m.incoming(event, files))
        finally:
            for f in event["files"]:
                self.m.spool.drop(f["id"])


def private_key(value: str) -> str:
    """NAVER WORKS_PRIVATE_KEY: the PEM itself (newlines may be written \\n) or the path of the key file."""
    value = value.strip()
    if "-----BEGIN" in value:
        return value.replace("\\n", "\n")
    path = Path(value).expanduser()
    if not path.is_file():
        raise SystemExit("NAVERWORKS_PRIVATE_KEY must be the private key (PEM) or the path of its file")
    return path.read_text(encoding="utf-8")


def endpoint(settings, web) -> Endpoint:
    """The NAVER WORKS side of hub.run: the messenger now, receiving once the core is built."""
    api = NaverWorksAPI(bot_id=settings.naverworks_bot_id, client_id=settings.naverworks_client_id,
                        client_secret=settings.naverworks_client_secret,
                        service_account=settings.naverworks_service_account,
                        private_key=private_key(settings.naverworks_private_key))
    api.token()   # wrong credentials stop the start, not the first message
    state = Path(settings.state_db)
    messenger = NaverWorksMessenger(api, CardStore(state), Spool(state.parent / "naverworks-files"))
    secret, bot_id = settings.naverworks_bot_secret, settings.naverworks_bot_id
    receiver: list[Receiver] = []
    ready = threading.Event()

    def deliver(payload, headers) -> None:
        if not ready.wait(60) or not receiver[0].event(payload, block=True, timeout=30):
            log.warning("NAVER WORKS callback dropped: the bot is busy or not ready")

    web.add(WEBHOOK_PATH, lambda headers, body: verify.verify_request(headers, body, secret, bot_id), deliver,
            workers=Workers(4, 256, "aljal-nw-hook"))

    def serve(inbox) -> None:
        receiver.append(Receiver(messenger, inbox, frozenset(settings.receipt_channels)))
        ready.set()
        inbox.bot.scheduler.start()
        log.info("aljal NAVER WORKS bot %s up: callback %s", bot_id, WEBHOOK_PATH)

    return Endpoint(messenger, serve)
