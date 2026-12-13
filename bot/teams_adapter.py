"""Microsoft Teams: the Bot Framework connector, by webhook on the shared server.

Like the other adapters this only translates; `bot/teams/` is the client layer (JWT check, Adaptive
Card rendering, REST calls, tokens) and this module wires it into the core's `Messenger`.

- Receiving: the Bot Connector posts every activity to `/hooks/teams` (webhooks.py, `reply=True`).
  `verify` checks the Bearer JWT against Microsoft's keys, the activity's serviceUrl and the company
  tenant before anything is read. Messages and plain button clicks go to bounded worker pools and the
  request is answered at once. Invokes (dialogs: `task/fetch`, `task/submit`) need their answer in the
  HTTP response, so the handler runs in the click pool while the request waits up to `DIALOG_WAIT`:
  a form the core opens (`open_form`) or a note it gives (`reply_private`) becomes the dialog; what
  comes later goes by DM.
- Sending: the connector REST API. Where to send (serviceUrl, tenant, a person's 1:1 conversation)
  is learned from what Teams sends and kept in the state db (`TeamsStore`), so DMs and card updates
  work after a restart. A person never seen gets a 1:1 conversation created by their Teams ID (the
  app must be installed for them).
- Buttons: Adaptive Card `Action.Submit`. Buttons that ask first (approve) or open a form are
  dialogs (`render.py`). Teams has no note only the clicker sees: outside a dialog it is a DM.
- What Teams lacks for a bot: reactions, pins and a home tab (skipped / the pinned-DM stand-in is
  skipped too), and history: the connector cannot read past messages (that needs Microsoft Graph,
  not wired here), so `read_conversation` / `read_channel` use the messages this process saw.
- Files: Teams delivers files to bots only in 1:1 chats; files elsewhere are ignored.
"""
from __future__ import annotations

import collections
import contextlib
import datetime as dt
import json
import logging
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from . import cards
from .hub import Endpoint
from .messenger import MAX_FILE_BYTES, Capabilities, Card, Click, FileRef, Form, Incoming, Messenger, Said, Sent, \
    Submission
from .teams import api, render, verify
from .webhooks import Workers

log = logging.getLogger(__name__)

WEBHOOK_PATH = "/hooks/teams"
DEFAULT_SERVICE_URL = "https://smba.trafficmanager.net/teams/"   # the global connector, for 1:1 chats never seen
DIALOG_WAIT = 4.5          # seconds an invoke waits for the core before answering (Teams gives up soon after)
QUEUE_WAIT = 5.0           # seconds a webhook request waits for room in a full worker pool
TEXT_CHUNK = 12000         # characters per text message (a Teams message is capped at about 28 KB)
CUT_LINES = 10             # lines kept when a card is too large for one message
ID_COMMANDS = ("/id", "id", "/start")
GREETING = ("알잘이에요. 이 1:1 채팅에서 영수증 사진·파일, 품의, 업무 지시, 질문을 받아요.\n"
            "Teams ID: `{user}` — 회사 INV-PEOPLE의 `Teams ID` 칸에 이 값이 있어야 카드를 받고 버튼을 누를 수 있어요.")
BUSY = "지금 바빠서 처리하지 못했어요. 잠시 뒤 다시 눌러 주세요."
WORKING = "처리하고 있어요. 끝나면 메시지로 알려 드릴게요."


# --------------------------------------------------------------------------- where to send (state db)

class TeamsStore:
    """Conversation references, people's 1:1 chats and card messages, in the platform's state db. Bounded."""

    def __init__(self, path: Path, limit: int = 20000):
        self.path = Path(path)
        self.limit = limit
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._seen: dict[str, tuple] = {}     # what was last written, so a busy chat does not write per message
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS teams_conversations (id TEXT PRIMARY KEY, service_url TEXT NOT NULL, "
                       "tenant_id TEXT NOT NULL, kind TEXT NOT NULL, at TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS teams_users (user TEXT PRIMARY KEY, conversation TEXT NOT NULL, "
                       "service_url TEXT NOT NULL, tenant_id TEXT NOT NULL, at TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS teams_cards (conversation TEXT NOT NULL, value TEXT NOT NULL, "
                       "message TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (conversation, value))")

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
        return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")

    def _trim(self, db, table: str, key: str) -> None:
        db.execute(f"DELETE FROM {table} WHERE {key} IN (SELECT {key} FROM {table} ORDER BY at DESC "  # noqa: S608
                   "LIMIT -1 OFFSET ?)", (self.limit,))

    def remember(self, ref: dict) -> None:
        """What an activity says about where its conversation lives (and whose 1:1 chat it is)."""
        conv, svc = ref.get("conversation_id") or "", ref.get("service_url") or ""
        if not conv or not svc:
            return
        tenant, kind, user = ref.get("tenant_id") or "", ref.get("conversation_type") or "", ref.get("user") or ""
        row = (svc, tenant, kind, user if kind == "personal" else "")
        if self._seen.get(conv) == row:
            return
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO teams_conversations (id, service_url, tenant_id, kind, at) "
                       "VALUES (?, ?, ?, ?, ?)", (conv, svc, tenant, kind, self._now()))
            self._trim(db, "teams_conversations", "id")
            if kind == "personal" and user:
                db.execute("INSERT OR REPLACE INTO teams_users (user, conversation, service_url, tenant_id, at) "
                           "VALUES (?, ?, ?, ?, ?)", (user, conv, svc, tenant, self._now()))
                self._trim(db, "teams_users", "user")
        if len(self._seen) > 2000:
            self._seen.clear()
        self._seen[conv] = row

    def conversation(self, conv: str) -> tuple[str, str, str] | None:
        """(service url, tenant, kind) of a conversation seen before."""
        with self._db() as db:
            row = db.execute("SELECT service_url, tenant_id, kind FROM teams_conversations WHERE id = ?",
                             (conv,)).fetchone()
        return tuple(row) if row else None

    def user(self, user: str) -> tuple[str, str, str] | None:
        """(1:1 conversation, service url, tenant) of a person."""
        with self._db() as db:
            row = db.execute("SELECT conversation, service_url, tenant_id FROM teams_users WHERE user = ?",
                             (user,)).fetchone()
        return tuple(row) if row else None

    def put_card(self, conv: str, values: list[str], message: str) -> None:
        if not values or not message:
            return
        with self._db() as db:
            db.executemany("INSERT OR REPLACE INTO teams_cards (conversation, value, message, at) VALUES (?, ?, ?, ?)",
                           [(conv, v, message, self._now()) for v in dict.fromkeys(values)])
            db.execute("DELETE FROM teams_cards WHERE rowid IN (SELECT rowid FROM teams_cards ORDER BY at DESC "
                       "LIMIT -1 OFFSET ?)", (self.limit,))

    def card(self, conv: str, value: str) -> str:
        """The last card message in `conv` with a button for `value` (an invoke may not say which card it came from)."""
        with self._db() as db:
            row = db.execute("SELECT message FROM teams_cards WHERE conversation = ? AND value = ?",
                             (conv, value)).fetchone()
        return row[0] if row else ""


# --------------------------------------------------------------------------- history (no API for it)

class History:
    """The messages this process saw, per conversation, newest kept. Bounded; lost on restart."""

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
        with self._lock:
            msgs = [s for s, _, in_thread in (self._chats.get(chat) or {}).values() if not in_thread]
        return [s for s in msgs if (s.time or 0) > since][-limit:]


# --------------------------------------------------------------------------- answering an invoke

class _Dialog:
    """The HTTP answer of one invoke: the first form or note the core gives before the answer goes out."""

    def __init__(self):
        self._lock = threading.Lock()
        self.response: dict | None = None
        self.closed = False
        self.ready = threading.Event()

    def offer(self, response: dict) -> bool:
        """Take `response` as the answer; False when the answer has gone already (say it another way)."""
        with self._lock:
            if self.closed or self.response is not None:
                return False
            self.response = response
        self.ready.set()
        return True

    def close(self) -> dict | None:
        with self._lock:
            self.closed = True
            return self.response


# --------------------------------------------------------------------------- neutral -> Teams

def _chunks(text: str, limit: int = TEXT_CHUNK) -> list[str]:
    out, buf = [], ""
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
    if buf.strip():
        out.append(buf)
    return out or [""]


class TeamsMessenger(Messenger):
    name = "teams"
    label = "Teams"
    id_column = "Teams ID"
    card_field = None    # the card message is kept in the bot's state db only
    capabilities = Capabilities(threads=True, edit=True, modal=True, home=False, pin=False, reactions=False,
                                files_in=True, dm=True)

    def __init__(self, client: api.TeamsClient, store: TeamsStore, app_id: str, tenant_id: str,
                 service_url: str = DEFAULT_SERVICE_URL, history: History | None = None):
        self.client = client
        self.store = store
        self.app_id = app_id
        self.bot_id = f"28:{app_id}"
        self.tenant_id = tenant_id
        self.service_url = service_url
        self.history = history or History()
        self.name_of: Callable[[str], str | None] = lambda uid: None   # user id -> handle, for mentions

    # ---------------------------------------------------------------- sending

    def _names(self, content: str | Card) -> dict:
        texts = [content] if isinstance(content, str) else [content.title, *content.lines]
        ids = {m.group(1) for t in texts for m in render.MENTION.finditer(t or "")}
        return {uid: name for uid in ids if (name := self.name_of(uid))}

    def _activity(self, content: str | Card) -> dict:
        names = self._names(content)
        if not isinstance(content, Card):
            return render.message_activity(content, (), names)
        try:
            return render.message_activity(content, cards.FORM_ACTIONS, names)
        except ValueError:   # too large for one Teams message: the first lines and every button
            log.warning("Teams card too large; sending its first %d lines", CUT_LINES)
            short = replace(content, lines=content.lines[:CUT_LINES] + ("… (길어서 줄였어요)",))
            return render.message_activity(short, cards.FORM_ACTIONS, names)

    def _where(self, conv: str) -> tuple[str, str]:
        """(service url, kind) of a conversation; one never seen is reached through the global connector."""
        found = self.store.conversation(conv)
        if found:
            return found[0], found[2]
        kind = "channel" if "@thread.tacv2" in conv or "@thread.skype" in conv else ""
        return self.service_url, kind

    def _send(self, conv: str, content: str | Card, reply_to: str | None = None) -> Sent:
        svc, kind = self._where(conv)
        thread = reply_to if kind == "channel" and reply_to else None   # chats have no threads
        pieces = [content] if isinstance(content, Card) else _chunks(content)
        message = ""
        for piece in pieces:
            message = self.client.send_activity(svc, conv, self._activity(piece), thread)
            text = piece.text if isinstance(piece, Card) else piece
            self.history.add(conv, Said(id=message, user=self.bot_id, text=text, time=time.time(), bot=True),
                             thread, in_thread=bool(thread))
        if isinstance(content, Card) and content.buttons:
            self.store.put_card(conv, [b.value for b in content.buttons], message)
        return Sent(conv, message)

    def _dm(self, user: str) -> str:
        """The person's 1:1 conversation: the one they used, or a new one (the app must be installed for them)."""
        found = self.store.user(user)
        if found:
            return found[0]
        conv = self.client.create_conversation(self.service_url, self.tenant_id, user)
        self.store.remember({"conversation_id": conv, "service_url": self.service_url, "tenant_id": self.tenant_id,
                             "conversation_type": "personal", "user": user})
        return conv

    def send_dm(self, user: str, content: str | Card) -> Sent:
        return self._send(self._dm(str(user)), content)

    def post(self, channel: str, content: str | Card, reply_to: str | None = None) -> Sent:
        if not channel or channel.startswith("#"):
            raise ValueError(f"Teams channels are given by conversation id (19:…), not {channel!r}")
        return self._send(channel, content, reply_to)

    def update(self, channel: str, message: str, card: Card) -> None:
        svc, _ = self._where(channel)
        self.client.update_activity(svc, channel, message, self._activity(card))
        if card.buttons:
            self.store.put_card(channel, [b.value for b in card.buttons], message)

    def edit_text(self, channel: str, message: str, text: str) -> None:
        svc, _ = self._where(channel)
        self.client.update_activity(svc, channel, message, self._activity((_chunks(text) or [text])[0]))

    def reply_private(self, click: Click, text: str) -> None:
        """Inside a dialog: a message box only the clicker sees. Otherwise (Teams has no such note) a DM."""
        if isinstance(click.handle, _Dialog) and click.handle.offer(render.message_task(text)):
            return
        self.send_dm(click.user, text)

    def open_form(self, click: Click, form: Form) -> None:
        if isinstance(click.handle, _Dialog) and click.handle.offer(render.form_dialog(form)):
            return
        self.send_dm(click.user, f"**{form.title}**: 입력 창을 열지 못했어요. 카드의 버튼을 다시 눌러 주세요.")

    def react(self, channel: str, message: str, name: str = "eyes") -> None:
        raise NotImplementedError("bots cannot react in Teams; hub.Routed skips it")

    def pin(self, channel: str, message: str) -> None:
        raise NotImplementedError("bots cannot pin in Teams; hub.Routed skips it")

    def publish_home(self, user: str, card: Card) -> None:
        raise NotImplementedError("Teams has no home tab for this bot")

    def download(self, file: FileRef) -> bytes:
        source, _, rest = file.id.partition("|")
        tenant = rest.partition("|")[0]
        return self.client.download(file.url, source=source or "file", tenant_id=tenant, limit=MAX_FILE_BYTES)

    def read_conversation(self, channel: str, conversation: str, limit: int = 200) -> list[Said]:
        """The thread or reply chain, from the messages this process saw (the connector has no history)."""
        return self.history.conversation(channel, conversation, limit)

    def read_channel(self, channel: str, since: float, limit: int = 300) -> list[Said]:
        """The conversation's own messages after `since` that this process saw (RSC delivers unmentioned ones)."""
        return self.history.since(channel, since, limit)

    # ---------------------------------------------------------------- receiving (worker threads)

    def incoming(self, parsed: dict) -> Incoming | None:
        """A parsed `message` activity as a neutral message; files only from 1:1 chats."""
        kw = dict(parsed["incoming"])
        files = [FileRef(id=f"{f.get('source', 'file')}|{f.get('tenant_id', '')}|{f.get('id', '')}",
                         name=f.get("name", ""), mimetype=f.get("mimetype", ""), filetype=f.get("filetype", ""),
                         url=f.get("url", ""), size=f.get("size")) for f in kw.pop("files", [])]
        if not kw.get("is_dm"):
            files = []       # Teams delivers files to bots only in 1:1 chats
        if not kw.get("text") and not files:
            return None
        msg = Incoming(**kw, files=files)
        thread_parent = msg.in_thread
        reply = (parsed.get("reply_to_id") or None) if not thread_parent else None
        self.history.add(msg.channel, Said(id=msg.id, user=msg.user, text=msg.text, time=msg.time),
                         thread_parent or reply, in_thread=bool(thread_parent))
        return msg

    def click(self, data: dict, handle: Any = None) -> Click:
        message = data.get("message") or self.store.card(data.get("channel", ""), data.get("value", ""))
        return Click(data.get("action_id", ""), data.get("value", ""), data.get("user", ""), data.get("channel", ""),
                     message, handle=handle)


# --------------------------------------------------------------------------- the webhook

class Receiver:
    """One activity in, the HTTP answer out. Messages and clicks go to separate bounded pools."""

    def __init__(self, messenger: TeamsMessenger, inbox, messages: Workers | None = None,
                 clicks: Workers | None = None, wait: float = DIALOG_WAIT):
        self.m = messenger
        self.inbox = inbox
        self.messages = messages or Workers(8, 200, "aljal-teams-msg")
        self.clicks = clicks or Workers(4, 100, "aljal-teams-click")
        self.wait = wait
        self._recent: collections.OrderedDict[str, None] = collections.OrderedDict()   # redelivered activities
        self._lock = threading.Lock()

    def _duplicate(self, act: dict) -> bool:
        key = f"{(act.get('conversation') or {}).get('id', '')}|{act.get('id', '')}"
        if not act.get("id"):
            return False
        with self._lock:
            if key in self._recent:
                return True
            self._recent[key] = None
            while len(self._recent) > 2000:
                self._recent.popitem(last=False)
        return False

    def _queue(self, pool: Workers, fn, *args) -> None:
        if not pool.submit(fn, *args, block=True, timeout=QUEUE_WAIT):
            log.warning("Teams activity dropped: the bot is busy")

    def _run(self, fn: Callable[[], Any], dialog: _Dialog) -> bool | None:
        """Run fn in the click pool; wait until it gives an answer or ends, at most `wait`. None: no room."""
        finished = threading.Event()

        def job():
            try:
                fn()
            finally:
                finished.set()
                dialog.ready.set()
        if not self.clicks.submit(job):
            return None
        dialog.ready.wait(self.wait)
        return finished.is_set()

    def activity(self, act: Any) -> dict | None:
        if not isinstance(act, dict):
            return None
        parsed = render.parse_activity(act, self.m.app_id)
        kind = parsed["kind"]
        if parsed.get("ref"):
            self.m.store.remember(parsed["ref"])
        if kind == "installed":
            ref = parsed["ref"]
            if ref.get("conversation_type") == "personal" and ref.get("user"):
                self._queue(self.messages, self.m.post, ref["conversation_id"], GREETING.format(user=ref["user"]))
            return None
        if kind == "message":
            if self._duplicate(act):
                return None
            parsed["reply_to_id"] = act.get("replyToId")
            msg = self.m.incoming(parsed)
            if msg is None:
                return None
            if msg.is_dm and msg.text.strip().lower() in ID_COMMANDS and not msg.files:
                self._queue(self.messages, self.m.post, msg.channel, GREETING.format(user=msg.user))
                return None
            self._queue(self.messages, self.inbox.message, msg)
            return None
        if kind == "click" and act.get("type") != "invoke":    # a plain button: nothing to say in the response
            if not self._duplicate(act):
                self._queue(self.clicks, self.inbox.click, self.m.click(parsed["click"]))
            return None
        if kind == "click":                                     # [yes] in a confirm dialog (task/submit)
            return self._dialog_click(parsed["click"], closing=True)
        if kind == "dialog_request":
            click = parsed["click"]
            if parsed.get("response") is not None and \
                    self.inbox.confirm_for(click["action_id"], click["value"]) is not None:
                return parsed["response"]
            # the record moved on and its card has no such button: the handler says so
            return self._dialog_click(click, closing=False)
        if kind == "submission":
            return self._submission(parsed["submission"])
        return None

    def _dialog_click(self, data: dict, closing: bool) -> dict | None:
        dialog = _Dialog()
        click = self.m.click(data, handle=dialog)
        finished = self._run(lambda: self.inbox.click(click), dialog)
        if finished is None:
            return render.message_task(BUSY)
        answer = dialog.close()
        if answer is not None or closing:
            return answer          # None closes a task/submit dialog
        return render.message_task("처리했어요." if finished else WORKING)

    def _submission(self, data: dict) -> dict | None:
        shown = data.get("shown") or {}
        form = Form(data.get("form", ""), shown.get("title") or "다시 적어 주세요", shown.get("label") or "내용",
                    shown.get("placeholder") or "", dict(data.get("meta") or {}))
        dialog = _Dialog()
        user = data.get("user", "")

        def reject(text: str) -> None:
            if not dialog.offer(render.form_dialog(form, error=text)):
                self.m.send_dm(user, text)
        sub = Submission(form=form.kind, user=user, text=data.get("text", ""), meta=form.meta, reject=reject,
                         handle=dialog)
        finished = self._run(lambda: self.inbox.form(sub), dialog)
        if finished is None:
            return render.message_task(BUSY)
        return dialog.close()      # a rejection asks again in the dialog; None closes it


def check_token(verifier: verify.Verifier) -> Callable[[dict, bytes], bool]:
    """The webhook's verify hook: the Bot Connector's JWT for this very activity."""
    def check(headers, body) -> bool:
        try:
            activity = json.loads(body or b"null")
        except ValueError:
            return False
        if not isinstance(activity, dict):
            return False
        auth = next((v for k, v in headers.items() if k.lower() == "authorization"), "")
        try:
            verifier.verify(auth, activity)
        except verify.AuthError as e:
            log.warning("Teams request refused: %s", e)
            return False
        return True
    return check


def endpoint(settings, web) -> Endpoint:
    """The Teams side of hub.run: the messenger now, receiving once the core is built."""
    env = dict(settings.teams_env)
    app_id, tenant, bot_credential, file_credential = api.credentials_from_env(env)
    tokens = api.TokenProvider(app_id, bot_credential, tenant, file_credential)
    allowed = tuple(t.strip() for t in (env.get("TEAMS_ALLOWED_TENANTS") or tenant).split(",") if t.strip())
    verifier = verify.Verifier(app_id, allowed_tenants=allowed)
    messenger = TeamsMessenger(api.TeamsClient(tokens), TeamsStore(settings.state_db), app_id=app_id,
                               tenant_id=tenant, service_url=env.get("TEAMS_SERVICE_URL") or DEFAULT_SERVICE_URL)
    receiver: list[Receiver] = []
    ready = threading.Event()

    def deliver(payload, headers) -> dict | None:
        if not ready.wait(5):
            log.warning("Teams activity dropped: the bot is not ready yet")
            return None
        return receiver[0].activity(payload)

    web.add(WEBHOOK_PATH, check_token(verifier), deliver, reply=True)

    def serve(inbox) -> None:
        messenger.name_of = lambda uid: inbox.bot.people.handle_for(uid)
        receiver.append(Receiver(messenger, inbox))
        ready.set()
        inbox.bot.scheduler.start()
        log.info("aljal Teams bot up: webhook %s", WEBHOOK_PATH)

    return Endpoint(messenger, serve)
