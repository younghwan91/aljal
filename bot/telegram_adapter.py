"""Telegram: the official Bot API over HTTPS, by webhook or long polling.

Like the other adapters this only translates. Telegram messages become neutral `Incoming`
messages, inline-keyboard clicks (`callback_query`) become `Click`s for the same actions.py
handlers, and the core's cards become an HTML message with an inline keyboard.

- Receiving: with `TELEGRAM_WEBHOOK_URL` set, Telegram posts updates to the shared webhook
  server (webhooks.py) at `/hooks/telegram`; each request must carry the secret given to
  `setWebhook` in `X-Telegram-Bot-Api-Secret-Token`. Without it, a thread long-polls `getUpdates`
  (no public URL needed). Updates go to bounded worker pools, so the core runs in threads.
- Sending: plain HTTPS calls (stdlib, one keep-alive connection per thread, timeouts on every
  call). The bot token is only ever in the request path; errors and logs never show it.
- Buttons: `callback_data` is at most 64 bytes, `<kind>:<card message>:<action_id>:<value>`;
  longer ones are kept as a token in the state db (`CallbackStore`), so cards work after a restart.
  Buttons that ask first (approve) answer with a "승인할까요?" message whose [승인] runs the handler,
  as on Discord. Private notes (refusals) are `answerCallbackQuery` alerts only the clicker sees.
- What Telegram lacks: forms (the core asks in a message, hub.Routed), a home tab (the pinned DM),
  and history: the Bot API cannot read past messages, so `read_conversation` / `read_channel` use
  the messages this process saw (`messenger.History`, bounded, lost on restart).
- Groups: with privacy mode on (the default) a bot sees only commands, replies to it and
  @mentions; docs/telegram.md says how to turn it off for receipt or proactive groups.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import http.client
import json
import logging
import re
import secrets
import ssl
import threading
from functools import partial
from pathlib import Path
from typing import Any, Callable

from . import limits
from .hub import Endpoint, StartError
from .messenger import (BOLD, Button, Capabilities, Card, Click, FileRef, Form, History, Incoming, Messenger, Said,
                        Sent, after_confirm, chunks, plain, wait_out)
from .statedb import StateDB
from .webhooks import Workers

log = logging.getLogger(__name__)

API_HOST = "api.telegram.org"
WEBHOOK_PATH = "/hooks/telegram"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
ALLOWED_UPDATES = ["message", "callback_query"]
MAX_DOWNLOAD = 20 * 1024 * 1024     # getFile serves files up to 20 MB
MAX_RESPONSE = 8 * 1024 * 1024      # a getUpdates batch is far smaller
MESSAGE_LIMIT = 4096
CHUNK = 3000                        # source characters per message; escaping and tags make it longer
CALLBACK_LIMIT = 64
ALERT_LIMIT = 200
CALL_TIMEOUT = 30.0
POLL_SECONDS = 25
ANSWER_WITHIN = 5.0                 # seconds before a click still being handled gets its spinner stopped
EMOJI = {"eyes": "\N{EYES}"}
CLICK, ASK, YES, NO = "a", "c", "y", "n"
CODE = re.compile(r"`([^`\n]+)`")
ESCAPED_MENTION = re.compile(r"&lt;@(\d+)&gt;")


class TelegramError(Exception):
    def __init__(self, method: str, description: str, code: int | None = None, retry_after: int | None = None):
        super().__init__(f"Telegram {method}: {description}")
        self.method, self.description, self.code, self.retry_after = method, description, code, retry_after


# --------------------------------------------------------------------------- HTTPS

class BotAPI:
    """Bot API calls over one keep-alive HTTPS connection per thread. The token stays in here."""

    def __init__(self, token: str, timeout: float = CALL_TIMEOUT, host: str = API_HOST):
        self._token = token
        self.timeout = timeout
        self.host = host
        self._local = threading.local()
        self._ssl = ssl.create_default_context()

    def __repr__(self) -> str:
        return "BotAPI(token=***)"

    def _conn(self, timeout: float) -> http.client.HTTPSConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = http.client.HTTPSConnection(self.host, timeout=timeout, context=self._ssl)
            self._local.conn = conn
        conn.timeout = timeout
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
        return conn

    def _drop(self) -> None:
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is not None:
            conn.close()

    def _request(self, verb: str, path: str, body: bytes | None, timeout: float, limit: int) -> tuple[int, bytes]:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        for attempt in (1, 2):   # a kept-alive connection the server closed: one fresh try
            try:
                conn = self._conn(timeout)
                conn.request(verb, path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read(limit + 1)
                if resp.will_close:
                    self._drop()
                return resp.status, data
            except (OSError, http.client.HTTPException) as e:
                self._drop()
                if attempt == 2 or isinstance(e, TimeoutError):
                    raise TelegramError(path.rsplit("/", 1)[-1], f"network error ({type(e).__name__})") from None
        raise AssertionError("unreachable")

    def call(self, method: str, http_timeout: float | None = None, **params) -> Any:
        body = json.dumps({k: v for k, v in params.items() if v is not None}, ensure_ascii=False).encode()
        status, data = self._request("POST", f"/bot{self._token}/{method}", body, http_timeout or self.timeout,
                                     MAX_RESPONSE)
        try:
            parsed = json.loads(data)
        except ValueError:
            raise TelegramError(method, f"HTTP {status}, not JSON", status) from None
        if not parsed.get("ok"):
            retry = (parsed.get("parameters") or {}).get("retry_after")
            raise TelegramError(method, str(parsed.get("description") or f"HTTP {status}"),
                                parsed.get("error_code") or status, retry)
        return parsed.get("result")

    def download_to(self, file_path: str, dest: Path, limit: int = MAX_DOWNLOAD) -> None:
        """Stream a file to `dest` in chunks over its own connection (limits.stream_to_file)."""
        def open_file():
            conn = http.client.HTTPSConnection(self.host, timeout=60, context=self._ssl)
            try:
                conn.request("GET", f"/file/bot{self._token}/{file_path}")
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException) as e:
                conn.close()
                raise TelegramError("download", f"network error ({type(e).__name__})") from None
            if resp.status != 200:
                conn.close()
                raise TelegramError("download", f"HTTP {resp.status}", resp.status)
            return resp
        limits.stream_to_file(open_file, dest, limit)

    def download(self, file_path: str, limit: int = MAX_DOWNLOAD) -> bytes:
        status, data = self._request("GET", f"/file/bot{self._token}/{file_path}", None, 60, limit)
        if status != 200:
            raise TelegramError("download", f"HTTP {status}", status)
        if len(data) > limit:
            raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
        return data


# --------------------------------------------------------------------------- buttons

class CallbackStore(StateDB):
    """callback_data too long for Telegram's 64 bytes, as tokens in the state db. Bounded."""

    TABLES = (
        "CREATE TABLE IF NOT EXISTS telegram_callbacks (token TEXT PRIMARY KEY, action TEXT NOT NULL, "
        "value TEXT NOT NULL, at TEXT NOT NULL)",
        # the open confirm questions: who was asked about which button of which card
        "CREATE TABLE IF NOT EXISTS telegram_prompts (chat TEXT NOT NULL, message TEXT NOT NULL, user TEXT NOT NULL, "
        "card TEXT NOT NULL, action TEXT NOT NULL, value TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (chat, message))",
    )

    def __init__(self, path: Path, limit: int = 20000):
        super().__init__(path)
        self.limit = limit

    @staticmethod
    def token(action: str, value: str) -> str:
        digest = hashlib.sha256(f"{action}\0{value}".encode()).digest()
        return base64.urlsafe_b64encode(digest).decode()[:20]

    def put(self, action: str, value: str) -> str:
        token = self.token(action, value)
        at = self._now()
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO telegram_callbacks (token, action, value, at) VALUES (?, ?, ?, ?)",
                       (token, action, value, at))
            db.execute("DELETE FROM telegram_callbacks WHERE token IN (SELECT token FROM telegram_callbacks "
                       "ORDER BY at DESC, token LIMIT -1 OFFSET ?)", (self.limit,))
        return token

    def get(self, token: str) -> tuple[str, str] | None:
        with self._db() as db:
            row = db.execute("SELECT action, value FROM telegram_callbacks WHERE token = ?", (token,)).fetchone()
        return (row[0], row[1]) if row else None

    def ask(self, chat: str, message: str, user: str, card: str, action: str, value: str) -> None:
        """Remember the confirm question just sent as `message`: only `user` may answer it."""
        at = self._now()
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO telegram_prompts (chat, message, user, card, action, value, at) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)", (chat, message, user, card, action, value, at))
            db.execute("DELETE FROM telegram_prompts WHERE rowid IN (SELECT rowid FROM telegram_prompts "
                       "ORDER BY at DESC, rowid DESC LIMIT -1 OFFSET ?)", (self.limit,))

    def asked(self, chat: str, message: str) -> str | None:
        """Who the open question `message` is for; None when it is no question, or an answered one."""
        with self._db() as db:
            row = db.execute("SELECT user FROM telegram_prompts WHERE chat = ? AND message = ?",
                             (chat, message)).fetchone()
        return row[0] if row else None

    def answer(self, chat: str, message: str) -> tuple[str, str, str] | None:
        """Close the question and return its (card message, action_id, value); None when it is closed already."""
        where = "WHERE chat = ? AND message = ?"
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")   # two presses at once: one answers
            row = db.execute(f"SELECT card, action, value FROM telegram_prompts {where}", (chat, message)).fetchone()
            db.execute(f"DELETE FROM telegram_prompts {where}", (chat, message))
        return tuple(row) if row else None


def encode(store: CallbackStore, kind: str, action: str, value: str, card: str = "") -> str:
    data = f"{kind}:{card}:{action}:{value}"
    if len(data.encode()) <= CALLBACK_LIMIT:
        return data
    return f"{kind}:{card}:#{store.put(action, value)}"


def decode(store: CallbackStore, data: str) -> tuple[str, str, str, str] | None:
    """(kind, card message, action_id, value), or None for data that is not ours or a forgotten token."""
    parts = (data or "").split(":", 3)
    if parts[0] == NO:
        return NO, "", "", ""
    if len(parts) < 3 or parts[0] not in (CLICK, ASK, YES):
        return None
    kind, card, rest = parts[0], parts[1], parts[2:]
    if rest[0].startswith("#") and len(rest) == 1:
        found = store.get(rest[0][1:])
        return (kind, card, *found) if found else None
    if len(rest) != 2:
        return None
    return kind, card, rest[0], rest[1]


# --------------------------------------------------------------------------- neutral markup -> Telegram HTML

def to_html(text: str, name_of: Callable[[str], str | None] | None = None) -> str:
    """Neutral markup (**bold**, `code`, <@id>) as Telegram HTML; everything else escaped."""
    codes: list[str] = []

    def keep(m: re.Match) -> str:
        codes.append(m.group(1))
        return f"\0{len(codes) - 1}\0"
    out = html.escape(CODE.sub(keep, text or ""), quote=False)
    out = BOLD.sub(r"<b>\1</b>", out)

    def mention(m: re.Match) -> str:
        uid = m.group(1)
        name = (name_of(uid) if name_of else None) or uid
        return f'<a href="tg://user?id={uid}">{html.escape(name, quote=False)}</a>'
    out = ESCAPED_MENTION.sub(mention, out)
    return re.sub(r"\0(\d+)\0", lambda m: f"<code>{html.escape(codes[int(m.group(1))], quote=False)}</code>", out)


def card_html(card: Card, name_of=None) -> str:
    parts = [f"<b>{to_html(plain(card.title), name_of)}</b>"] if card.title else []
    used = len(parts[0]) if parts else 0
    for line in card.lines:
        drawn = to_html(line, name_of)
        if used + len(drawn) + 1 > MESSAGE_LIMIT - 300:
            parts.append("…")
            break
        parts.append(drawn)
        used += len(drawn) + 1
    if card.footer:
        parts.append(f"<i>{html.escape(card.footer[:200], quote=False)}</i>")
    return "\n".join(parts)


def keyboard(store: CallbackStore, buttons: tuple[Button, ...], per_row: int = 3) -> dict:
    rows: list[list[dict]] = []
    for n, b in enumerate(buttons[:90]):
        if n % per_row == 0:
            rows.append([])
        rows[-1].append({"text": b.label[:64], "callback_data": encode(store, ASK if b.confirm else CLICK,
                                                                       b.action_id, b.value)})
    return {"inline_keyboard": rows}


# --------------------------------------------------------------------------- Telegram -> neutral

def _utf16(text: str) -> bytes:
    return text.encode("utf-16-le")


def _segment(raw: bytes, offset: int, length: int) -> str:
    return raw[2 * offset:2 * (offset + length)].decode("utf-16-le", errors="replace")


def file_refs(m: dict) -> list[FileRef]:
    out = []
    photos = m.get("photo") or []
    if photos:   # sizes of one photo, smallest first: the largest Telegram will serve
        best = max(photos, key=lambda p: p.get("file_size") or p.get("width", 0) * p.get("height", 0))
        out.append(FileRef(id=best["file_id"], name=f"photo-{m.get('message_id', '')}.jpg", mimetype="image/jpeg",
                           filetype="jpg", size=best.get("file_size")))
    for key, default_name, default_type in (("document", "document", ""), ("audio", "audio.mp3", "audio/mpeg"),
                                            ("voice", "voice.ogg", "audio/ogg")):
        f = m.get(key)
        if f:
            out.append(FileRef(id=f["file_id"], name=f.get("file_name") or default_name,
                               mimetype=f.get("mime_type") or default_type, size=f.get("file_size")))
    return out


def incoming(m: dict, bot_id: str, username: str) -> Incoming | None:
    """A Telegram message as a neutral message, or None to ignore it (bots, service messages)."""
    sender = m.get("from") or {}
    if not sender or sender.get("is_bot") or str(sender.get("id")) == bot_id:
        return None
    chat = m.get("chat") or {}
    text = m.get("text") if m.get("text") is not None else (m.get("caption") or "")
    entities = m.get("entities") or m.get("caption_entities") or []
    files = file_refs(m)
    if not text and not files:
        return None   # joins, pins, stickers
    is_dm = chat.get("type") == "private"
    me = f"@{username}".lower() if username else None
    addressed = is_dm
    mentions: list[str] = []
    raw = _utf16(text)
    edits: list[tuple[int, int, str]] = []
    for e in entities:
        seg = _segment(raw, e.get("offset", 0), e.get("length", 0))
        if e.get("type") == "mention" and me and seg.lower() == me:
            addressed = True
            edits.append((e["offset"], e["length"], ""))
        elif e.get("type") == "bot_command" and me and seg.lower().endswith(me):
            addressed = True
            edits.append((e["offset"], e["length"], seg[: -len(me)]))
        elif e.get("type") == "text_mention" and (e.get("user") or {}).get("id"):
            uid = str(e["user"]["id"])
            mentions.append(uid)
            edits.append((e["offset"], e["length"], f"<@{uid}>"))
    for offset, length, new in sorted(edits, reverse=True):
        raw = raw[:2 * offset] + _utf16(new) + raw[2 * (offset + length):]
    clean = re.sub(r"[ \t]{2,}", " ", raw.decode("utf-16-le")).strip()
    reply = m.get("reply_to_message") or {}
    if reply and str((reply.get("from") or {}).get("id")) == bot_id:
        addressed = True
    return Incoming(user=str(sender["id"]), channel=str(chat.get("id")), id=str(m.get("message_id")), text=clean,
                    is_dm=is_dm, addressed=addressed, in_thread=None, thread=None,
                    reply_to=None if is_dm else str(m.get("message_id")),
                    mentions=list(dict.fromkeys(u for u in mentions if u != bot_id)), files=files,
                    time=float(m["date"]) if m.get("date") else None,
                    conversation=f"reply:{reply['message_id']}" if reply.get("message_id") else None)


# --------------------------------------------------------------------------- answering a click

class _Answer:
    """Answers one callback query exactly once (the spinner on the button); later notes go by DM."""

    def __init__(self, messenger: "TelegramMessenger", query_id: str, user: str):
        self.m, self.query_id, self.user = messenger, query_id, user
        self.answered = False
        self._lock = threading.Lock()

    def _answer(self, text: str | None = None) -> None:
        try:
            self.m.api.call("answerCallbackQuery", callback_query_id=self.query_id, text=text,
                            show_alert=bool(text) or None)
        except TelegramError as e:   # too old, or answered already: the note still goes by DM below
            log.info("answerCallbackQuery: %s", e.description)
            if text:
                raise

    def done(self) -> None:
        with self._lock:
            if self.answered:
                return
            self.answered = True
        self._answer()

    def say(self, text: str) -> None:
        """A note only the clicker sees: an alert on their screen, or a DM when it is long or late."""
        with self._lock:
            first = not self.answered
            self.answered = True
        if first:
            short = len(text) <= ALERT_LIMIT
            try:
                self._answer(text if short else text[:ALERT_LIMIT - 1] + "…")
                if short:
                    return
            except TelegramError:
                pass
        self.m.send_dm(self.user, text)


# --------------------------------------------------------------------------- neutral -> Telegram

class TelegramMessenger(Messenger):
    name = "telegram"
    label = "Telegram"
    id_column = "Telegram ID"
    card_field = None    # the card message is kept in the bot's state db only
    capabilities = Capabilities(threads=False, edit=True, modal=False, home=False, pin=True, reactions=True,
                                files_in=True, dm=True)

    def __init__(self, api, callbacks: CallbackStore, bot_id: str = "", username: str = "",
                 history: History | None = None):
        self.api = api
        self.callbacks = callbacks
        self.bot_id = bot_id
        self.username = username
        self.history = history or History()
        self.name_of: Callable[[str], str | None] = lambda uid: None   # user id -> handle, for mentions

    # ---------------------------------------------------------------- sending

    def _call(self, method: str, **params) -> Any:
        """A send or a card edit, waiting out a rate limit (429). Progress edits and what the click's own spinner
        waits for go straight to `api.call`: late, they are worth nothing."""
        return wait_out(lambda: self.api.call(method, **params),
                        lambda e: (e.retry_after or 1) if isinstance(e, TelegramError) and e.code == 429 else None)

    def _remember(self, msg: dict | None, text: str, bot: bool = True) -> None:
        if isinstance(msg, dict) and msg.get("message_id"):
            chat = str((msg.get("chat") or {}).get("id", ""))
            reply = (msg.get("reply_to_message") or {}).get("message_id")
            self.history.add(chat, Said(id=str(msg["message_id"]), user=self.bot_id, text=text,
                                        time=float(msg.get("date") or 0) or None, bot=bot),
                             str(reply) if reply else None)

    def _send_text(self, chat: str, source: str, rendered: str, reply_to: str | None, markup: dict | None) -> dict:
        params = {"chat_id": chat, "link_preview_options": {"is_disabled": True}, "reply_markup": markup}
        if reply_to:
            params["reply_parameters"] = {"message_id": int(reply_to), "allow_sending_without_reply": True}
        try:
            msg = self._call("sendMessage", text=rendered, parse_mode="HTML", **params)
        except TelegramError as e:
            if "parse" not in e.description.lower():
                raise
            log.warning("Telegram refused the HTML of a message; sending it as plain text")
            msg = self._call("sendMessage", text=plain(source)[:MESSAGE_LIMIT], **params)
        self._remember(msg, source)
        return msg

    def _send(self, chat: str, content: str | Card, reply_to: str | None = None) -> Sent:
        if isinstance(content, Card):
            markup = keyboard(self.callbacks, content.buttons) if content.buttons else None
            msg = self._send_text(chat, content.text, card_html(content, self.name_of), reply_to, markup)
            return Sent(chat, str(msg.get("message_id", "")))
        last: dict = {}
        for n, part in enumerate(chunks(content, CHUNK)):
            last = self._send_text(chat, part, to_html(part, self.name_of), reply_to if n == 0 else None, None)
        return Sent(chat, str(last.get("message_id", "")))

    def mention(self, user: str) -> str:
        return f"<@{user}>"

    def send_dm(self, user: str, content: str | Card) -> Sent:
        """A private chat's id is the user's id; the person must have started the bot once (/start)."""
        return self._send(str(user), content)

    def post(self, channel: str, content: str | Card, reply_to: str | None = None) -> Sent:
        if not re.fullmatch(r"-?\d+", str(channel)):
            raise ValueError(f"Telegram chats are given by id (digits), not {channel!r}")
        return self._send(str(channel), content, reply_to)

    def update(self, channel: str, message: str, card: Card) -> None:
        markup = keyboard(self.callbacks, card.buttons) if card.buttons else {"inline_keyboard": []}
        try:
            self._call("editMessageText", chat_id=channel, message_id=int(message), text=card_html(card, self.name_of),
                       parse_mode="HTML", reply_markup=markup, link_preview_options={"is_disabled": True})
        except TelegramError as e:
            if "not modified" not in e.description:
                raise

    def edit_text(self, channel: str, message: str, text: str) -> None:
        params = {"chat_id": channel, "message_id": int(message), "link_preview_options": {"is_disabled": True}}
        try:
            self.api.call("editMessageText", text=to_html((chunks(text, CHUNK) or [text])[0], self.name_of), parse_mode="HTML", **params)
        except TelegramError as e:
            if "not modified" in e.description:
                return
            if "parse" not in e.description.lower():
                raise
            self.api.call("editMessageText", text=plain(text)[:MESSAGE_LIMIT], **params)

    def reply_private(self, click: Click, text: str) -> None:
        if isinstance(click.handle, _Answer):
            click.handle.say(text)
        else:   # an answer typed in a message (hub's form stand-in): tell them by DM
            self.send_dm(click.user, text)

    def open_form(self, click: Click, form: Form) -> None:
        raise NotImplementedError("Telegram has no forms; hub.Routed asks in a message")

    def react(self, channel: str, message: str, name: str = "eyes") -> None:
        self.api.call("setMessageReaction", chat_id=channel, message_id=int(message),
                      reaction=[{"type": "emoji", "emoji": EMOJI.get(name, name)}])

    def pin(self, channel: str, message: str) -> None:
        self.api.call("pinChatMessage", chat_id=channel, message_id=int(message), disable_notification=True)

    def _file_path(self, file: FileRef, limit: int) -> str:
        if file.size and file.size > limit:
            raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
        info = self.api.call("getFile", file_id=file.id)
        if not info.get("file_path"):
            raise ValueError("Telegram did not give a download path for this file")
        if (info.get("file_size") or 0) > limit:
            raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
        return info["file_path"]

    def download(self, file: FileRef) -> bytes:
        """At most 20 MB: what getFile serves to bots."""
        return self.api.download(self._file_path(file, MAX_DOWNLOAD), MAX_DOWNLOAD)

    def download_to(self, file: FileRef, dest, limit: int) -> None:
        limit = min(limit, MAX_DOWNLOAD)
        self.api.download_to(self._file_path(file, limit), Path(dest), limit)

    def publish_home(self, user: str, card: Card) -> None:
        raise NotImplementedError("Telegram has no home tab; mywork.py pins a DM instead")

    def read_conversation(self, channel: str, conversation: str, limit: int = 200) -> list[Said]:
        """The reply chain, from the messages this process saw (the Bot API has no history)."""
        return self.history.conversation(channel, conversation, limit)

    def read_channel(self, channel: str, since: float, limit: int = 300) -> list[Said]:
        """The chat's messages after `since` that this process saw (privacy mode off in groups)."""
        return self.history.since(channel, since, limit)

    # ---------------------------------------------------------------- receiving (worker threads)

    def incoming(self, message: dict) -> Incoming | None:
        msg = incoming(message, self.bot_id, self.username)
        if msg is not None:
            reply = (message.get("reply_to_message") or {}).get("message_id")
            self.history.add(msg.channel, Said(id=msg.id, user=msg.user, text=msg.text, time=msg.time),
                             str(reply) if reply else None)
        return msg

    def on_callback(self, query: dict, inbox) -> str | None:
        """One inline-keyboard click: ask first, or run the handler; the spinner is always stopped."""
        user = str((query.get("from") or {}).get("id", ""))
        answer = _Answer(self, str(query.get("id", "")), user)
        msg = query.get("message") or {}
        chat, message = str((msg.get("chat") or {}).get("id", "")), str(msg.get("message_id", ""))
        timer = threading.Timer(ANSWER_WITHIN, answer.done)
        timer.daemon = True
        try:
            parsed = decode(self.callbacks, str(query.get("data") or ""))
            if parsed is None:
                return self._old_button(answer)
            kind, card, action_id, value = parsed
            if kind in (YES, NO):   # only on a question this bot asked, and from the person it asked
                asked = self.callbacks.asked(chat, message)
                if asked is not None and asked != user:
                    answer.say("이 확인은 버튼을 누른 사람만 할 수 있어요.")
                    return "denied"
                question = self.callbacks.answer(chat, message) if asked else None
                if question is None:
                    return self._old_button(answer)
                card, action_id, value = question   # what was asked, not what the callback says
            if kind == NO:
                self._edit_note(chat, message, "취소했어요.")
                return "cancelled"
            if kind == ASK:
                confirm = inbox.confirm_for(action_id, value, user)
                if confirm:
                    yes = encode(self.callbacks, YES, action_id, value, card=message)
                    sent = self._send_text(
                        chat, confirm.text, f"<b>{to_html(confirm.title)}</b>\n{to_html(confirm.text)}", message or None,
                        {"inline_keyboard": [[{"text": confirm.yes[:64], "callback_data": yes},
                                              {"text": "취소", "callback_data": f"{NO}:"}]]})
                    self.callbacks.ask(chat, str(sent.get("message_id", "")), user, message, action_id, value)
                    return "asked"
                # the record moved on and its card has no such button: the handler says so
            prompt = None
            if kind == YES:
                prompt, message = message, card
                self._edit_note(chat, prompt, "처리하고 있어요.")
            timer.start()
            outcome = inbox.click(Click(action_id, value, user, chat, message, handle=answer))
            if prompt:
                self._edit_note(chat, prompt, after_confirm(outcome))
            return outcome
        finally:
            timer.cancel()
            answer.done()

    @staticmethod
    def _old_button(answer: _Answer) -> str:
        answer.say("오래된 버튼이에요. 최근 카드에서 다시 눌러 주세요.")
        return "stale"

    def _edit_note(self, chat: str, message: str, text: str) -> None:
        try:
            self.api.call("editMessageText", chat_id=chat, message_id=int(message), text=text,
                          reply_markup={"inline_keyboard": []})
        except (TelegramError, ValueError) as e:
            log.info("could not edit the confirm note: %s", e)


# --------------------------------------------------------------------------- the update loop

START_TEXT = ("비서 Clara예요. 이 대화에서 영수증 사진, 품의, 업무 지시, 질문을 받아요.\n"
              "Telegram ID: `{user}` — 회사 INV-PEOPLE의 `Telegram ID` 칸에 이 숫자가 있어야 카드를 받고 버튼을 누를 수 있어요.")


class Receiver:
    """Routes updates to bounded worker pools: messages in one, clicks and answers in the other, so neither waits
    behind agent runs."""

    def __init__(self, messenger: TelegramMessenger, inbox, messages: Workers | None = None,
                 clicks: Workers | None = None):
        self.m = messenger
        self.inbox = inbox
        self.messages = messages or Workers(8, 200, "aljal-tg-msg")
        self.clicks = clicks or Workers(4, 100, "aljal-tg-click")

    def _start(self, m: dict) -> bool:
        """/start (and /id) in a DM: the person's Telegram ID, which INV-PEOPLE needs."""
        text = (m.get("text") or "").strip().split("@", 1)[0].split(" ", 1)[0]
        if (m.get("chat") or {}).get("type") != "private" or text not in ("/start", "/id"):
            return False
        user = str((m.get("from") or {}).get("id", ""))
        self.messages.submit(self.m.send_dm, user, START_TEXT.format(user=user))
        return True

    def update(self, update: dict, block: bool = False, timeout: float | None = None) -> bool:
        """Queue one update; False when the pool is full (the webhook answers 503 so Telegram retries)."""
        if not isinstance(update, dict):
            return True
        if "message" in update:
            m = update["message"]
            if self._start(m):
                return True
            msg = self.m.incoming(m)
            if msg is None:
                return True
            return self.inbox.receive(msg, partial(self.clicks.submit, block=block, timeout=timeout),
                                      partial(self.messages.submit, block=block, timeout=timeout))
        if "callback_query" in update:
            return self.clicks.submit(self.m.on_callback, update["callback_query"], self.inbox, block=block,
                                      timeout=timeout)
        return True


def poll(api, receiver: Receiver, stop: threading.Event, seconds: int = POLL_SECONDS) -> None:
    """Long polling (no public URL): getUpdates until `stop`, backing off on errors."""
    api.call("deleteWebhook", drop_pending_updates=False)
    offset = None
    backoff = 1.0
    while not stop.is_set():
        try:
            updates = api.call("getUpdates", http_timeout=seconds + 15, offset=offset, timeout=seconds,
                               allowed_updates=ALLOWED_UPDATES)
        except TelegramError as e:
            log.warning("getUpdates failed: %s", e.description)
            stop.wait(e.retry_after or backoff)
            backoff = min(backoff * 2, 60)
            continue
        backoff = 1.0
        for u in updates or []:
            offset = u.get("update_id", 0) + 1
            receiver.update(u, block=True)


def check_secret(secret: str) -> Callable[[dict, bytes], bool]:
    def verify(headers, body) -> bool:
        given = next((v for k, v in headers.items() if k.lower() == SECRET_HEADER.lower()), "")
        return hmac.compare_digest(given.encode(), secret.encode())
    return verify


def endpoint(settings, web) -> Endpoint:
    """The Telegram side of hub.run: the messenger now, receiving once the core is built."""
    api = BotAPI(settings.telegram_bot_token)
    try:
        me = api.call("getMe")
    except TelegramError as e:
        if e.code not in (401, 404):
            raise
        raise StartError("Telegram refused TELEGRAM_BOT_TOKEN. Copy the token from @BotFather into deploy/.env, then "
                         "`docker compose up -d` again (docs/telegram.md)") from None
    messenger = TelegramMessenger(api, CallbackStore(settings.state_db), bot_id=str(me["id"]),
                                  username=me.get("username") or "")
    url = settings.telegram_webhook_url
    secret = settings.telegram_webhook_secret or secrets.token_urlsafe(32)
    receiver: list[Receiver] = []
    ready = threading.Event()

    def deliver(payload, headers) -> None:
        if not ready.wait(60) or not receiver[0].update(payload, block=True, timeout=30):
            log.warning("Telegram update dropped: the bot is busy or not ready")

    if url:   # the route exists before the server starts; updates wait for the core
        web.add(WEBHOOK_PATH, check_secret(secret), deliver, workers=Workers(4, 256, "aljal-tg-hook"))

    def serve(inbox) -> None:
        messenger.name_of = lambda uid: inbox.bot.people.handle_for(uid)
        receiver.append(Receiver(messenger, inbox))
        ready.set()
        inbox.bot.scheduler.start()
        if url:
            api.call("setWebhook", url=url, secret_token=secret, allowed_updates=ALLOWED_UPDATES, max_connections=10)
            log.info("aljal Telegram bot up as @%s: webhook %s", messenger.username, WEBHOOK_PATH)
            return
        log.info("aljal Telegram bot up as @%s: long polling", messenger.username)
        poll(api, receiver[0], threading.Event())

    return Endpoint(messenger, serve)
