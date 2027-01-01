"""Several messengers in one process, and the core's stand-ins for what a platform cannot draw.

    MESSENGER=slack,telegram     # order matters: a person's DMs go to the first one with their id

Each platform gets its own core (Secretary, Actions, Scheduler, state db), as with one messenger;
they share one `RecordStore`, so one process writes the records repo and one lock guards git.
The core of a platform talks to a `Routed` messenger, which

- passes calls to that platform's adapter, standing in for missing capabilities (`Capabilities`):
  no modal -> the form's question as a message, answered by the person's next message in that chat
  (`PendingForms`); no edit -> the new card as a new message; no reactions or pins -> skipped;
- sends ids written `"<platform>:<id>"` (people.People.user_for gives them for people whose home is
  another platform) through that platform's adapter, rewriting `<@id>` mentions for it. A card sent
  that way comes back as `Sent("<platform>:<channel>", message)`, so a later update finds it too.

Adapters hand what they receive to an `Inbox` (messages, clicks, forms), which answers a pending
form before the message flows see the message. Concurrency (spec "동시성 모델"): only the edges
(sockets, the webhook server) are asyncio; the core runs in threads as before.
"""
from __future__ import annotations

import collections
import dataclasses
import importlib
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .messenger import MENTION, Card, Click, FileRef, Form, Incoming, Messenger, Persona, Said, Sent, Submission

log = logging.getLogger(__name__)

FORM_TTL = 900          # seconds a form asked in a message waits for its answer
MAX_PENDING_FORMS = 500
CANCEL_WORDS = ("취소", "cancel")
ASK_AGAIN = ("invalid", "busy")   # outcomes a new answer can change; any other refusal ends the form
ADAPTERS = {"slack": "slack_adapter", "discord": "discord_adapter", "telegram": "telegram_adapter",
            "kakaowork": "kakaowork_adapter", "teams": "teams_adapter", "naverworks": "naverworks_adapter"}


# --------------------------------------------------------------------------- forms asked in messages

@dataclass
class _Waiting:
    form: Form
    until: float
    file_told: bool = False   # the person was told that a file is not the answer


class PendingForms:
    """Forms asked as a message, by (user, chat): the person's next message there is the answer. Bounded."""

    def __init__(self, ttl: float = FORM_TTL, limit: int = MAX_PENDING_FORMS, clock: Callable[[], float] = time.monotonic):
        self.ttl, self.limit, self.clock = ttl, limit, clock
        self._lock = threading.Lock()
        self._items: collections.OrderedDict[tuple[str, str], _Waiting] = collections.OrderedDict()

    def wait(self, user: str, channel: str, form: Form) -> None:
        with self._lock:
            self._items.pop((user, channel), None)
            self._items[(user, channel)] = _Waiting(form, self.clock() + self.ttl)
            while len(self._items) > self.limit:
                self._items.popitem(last=False)

    def get(self, user: str, channel: str) -> Form | None:
        with self._lock:
            w = self._items.get((user, channel))
            if w is None:
                return None
            if w.until < self.clock():
                del self._items[(user, channel)]
                return None
            return w.form

    def drop(self, user: str, channel: str) -> None:
        with self._lock:
            self._items.pop((user, channel), None)

    def tell_of_file(self, user: str, channel: str) -> bool:
        """True once per form: an album is several messages, one note is enough."""
        with self._lock:
            w = self._items.get((user, channel))
            first = w is not None and not w.file_told
            if first:
                w.file_told = True
            return first

    def __len__(self) -> int:
        return len(self._items)


def form_prompt(form: Form, mention: str) -> str:
    example = f"\n{form.placeholder}" if form.placeholder else ""
    return (f"{mention} **{form.title}**\n{form.label}{example}\n"
            "다음 메시지로 적어 주세요. 그만두려면 `취소`라고 보내 주세요.")


# --------------------------------------------------------------------------- the core's messenger

class Routed(Messenger):
    """One platform's adapter as its core sees it: capability stand-ins, and routing to the other platforms."""

    def __init__(self, own: Messenger, forms: PendingForms | None = None):
        self.own = own
        self.name, self.label, self.id_column = own.name, own.label, own.id_column
        self.card_field = own.card_field
        self.capabilities = own.capabilities
        self.forms = forms or PendingForms()
        self.others: dict[str, Routed] = {}   # the other platforms of this process (hub.wire)
        self.people = None                    # this platform's People, to rewrite mentions for another platform

    # ------------------------------------------------------------ routing

    def _target(self, ident: str) -> tuple[Routed | None, str]:
        platform, sep, native = str(ident).partition(":")
        if sep and platform in self.others:
            return self.others[platform], native
        if sep and platform == self.name:
            return None, native
        return None, ident

    def _mentions_for(self, text: str, target: "Routed") -> str:
        if not text or self.people is None:
            return text

        def sub(m: re.Match) -> str:
            person = self.people.who(m.group(1))
            if person is None:
                return m.group(0)
            there = person.user_id(target.name)
            return target.mention(there) if there else person.handle
        return MENTION.sub(sub, text)

    def _for(self, content: str | Card, target: "Routed") -> str | Card:
        if isinstance(content, Card):
            return dataclasses.replace(content, text=self._mentions_for(content.text, target),
                                       title=self._mentions_for(content.title, target),
                                       lines=tuple(self._mentions_for(line, target) for line in content.lines))
        return self._mentions_for(content, target)

    @staticmethod
    def _tag(target: "Routed", sent: Sent) -> Sent:
        return Sent(f"{target.name}:{sent.channel}", sent.message)

    # ------------------------------------------------------------ the Messenger calls

    def mention(self, user: str) -> str:
        return self.own.mention(user)

    def send_dm(self, user: str, content: str | Card) -> Sent:
        target, native = self._target(user)
        if target is not None:
            return self._tag(target, target.send_dm(native, self._for(content, target)))
        return self.own.send_dm(native, content)

    def post(self, channel: str, content: str | Card, reply_to: str | None = None) -> Sent:
        target, native = self._target(channel)
        if target is not None:
            return self._tag(target, target.post(native, self._for(content, target), reply_to))
        return self.own.post(native, content, reply_to)

    def post_as(self, channel: str, persona: Persona, text: str, thread: str | None = None) -> Sent:
        target, native = self._target(channel)
        if target is not None:
            return self._tag(target, target.post_as(native, persona, self._mentions_for(text, target),
                                                    self._target(thread)[1] if thread else None))
        return self.own.post_as(native, persona, text, self._target(thread)[1] if thread else None)

    def open_thread(self, channel: str, message: str, name: str) -> str | None:
        target, native = self._target(channel)
        return (target or self.own).open_thread(native, message, name)

    def archive_thread(self, thread: str) -> bool:
        target, native = self._target(thread)
        return (target or self.own).archive_thread(native)

    def reaches(self, channel: str) -> bool | None:
        target, native = self._target(channel)
        return (target or self.own).reaches(native)

    def edits_old(self, channel: str) -> bool:
        target, native = self._target(channel)
        return (target or self.own).edits_old(native)

    def update(self, channel: str, message: str, card: Card) -> None:
        target, native = self._target(channel)
        if target is not None:
            target.update(native, message, self._for(card, target))
        elif self.capabilities.edit:
            self.own.update(native, message, card)
        else:   # no edits on this platform: the new state as a new message
            self.own.post(native, card)

    def edit_text(self, channel: str, message: str, text: str) -> None:
        target, native = self._target(channel)
        if target is not None:
            target.edit_text(native, message, self._for(text, target))
        elif self.capabilities.edit and self.capabilities.text_edit:
            self.own.edit_text(native, message, text)
        else:   # no edits on this platform: the new text as a new message
            self.own.post(native, text)

    def reply_private(self, click: Click, text: str) -> None:
        self.own.reply_private(click, text)

    def open_form(self, click: Click, form: Form) -> None:
        if self.capabilities.modal:
            self.own.open_form(click, form)
            return
        self.forms.wait(click.user, click.channel, form)   # before the send: an answer can be faster
        try:
            self.own.post(click.channel, form_prompt(form, self.own.mention(click.user)), click.message or None)
        except Exception:   # nobody saw it: their next message is not its answer
            if self.forms.get(click.user, click.channel) is form:
                self.forms.drop(click.user, click.channel)
            raise

    def react(self, channel: str, message: str, name: str = "eyes") -> None:
        if self.capabilities.reactions:
            self.own.react(channel, message, name)

    def download(self, file: FileRef) -> bytes:
        return self.own.download(file)

    def download_to(self, file: FileRef, dest, limit: int) -> None:
        self.own.download_to(file, dest, limit)

    def publish_home(self, user: str, card: Card) -> None:
        self.own.publish_home(user, card)

    def pin(self, channel: str, message: str) -> None:
        target, native = self._target(channel)
        if target is not None:
            target.pin(native, message)
        elif self.capabilities.pin:
            self.own.pin(native, message)

    def read_conversation(self, channel: str, conversation: str, limit: int = 200) -> list[Said]:
        return self.own.read_conversation(channel, conversation, limit)

    def read_channel(self, channel: str, since: float, limit: int = 300) -> list[Said]:
        return self.own.read_channel(channel, since, limit)


# --------------------------------------------------------------------------- what adapters call

class Inbox:
    """Where an adapter hands what it received. Every method blocks: call it from a worker thread."""

    def __init__(self, bot, messenger: Routed):
        self.bot = bot
        self.messenger = messenger

    def message(self, msg: Incoming | None) -> str | None:
        if msg is None:
            return None
        form = self.messenger.forms.get(msg.user, msg.channel)
        if form is None:
            return self.bot.secretary.on_message(msg)
        if not msg.files:
            return self._answer(form, msg)
        # a receipt sent meanwhile, its caption included, is no answer: it goes its own way and the question stays
        try:
            if self.messenger.forms.tell_of_file(msg.user, msg.channel):
                self.messenger.own.post(msg.channel, f"파일은 따로 볼게요. **{form.title}** 답은 글로만 적어 주세요. "
                                                     "그만두려면 `취소`라고 보내 주세요.", msg.reply_to)
        except Exception:
            log.warning("could not say that a form still waits", exc_info=True)
        return self.bot.secretary.on_message(msg)

    def receive(self, msg: Incoming, clicks: Callable[..., bool], messages: Callable[..., bool]) -> bool:
        """Sort `msg` as it arrives (the one method that does not block); `clicks` and `messages` queue fn(*args) for
        their workers. The message workers may all be held by runs that wait for an answer, so a run's answer is
        handed over right here and a form's goes to the click workers. Returns whether it was taken or queued."""
        if self.messenger.forms.get(msg.user, msg.channel) is None:
            return self.bot.secretary.take_answer(msg) or messages(self.message, msg)
        if msg.files:
            return messages(self.message, msg)
        return clicks(self._form_answer, msg, messages)

    def _form_answer(self, msg: Incoming, messages: Callable[..., bool]) -> None:
        """On a click worker. The form may have its answer by now: then this is an ordinary message, and an agent run
        must not hold the worker."""
        form = self.messenger.forms.get(msg.user, msg.channel)
        if form is not None:
            self._answer(form, msg)
        elif not (self.bot.secretary.take_answer(msg) or messages(self.message, msg)):
            log.error("message %s was dropped: the message queue is full", msg.id)

    def _answer(self, form: Form, msg: Incoming) -> str:
        forms, own = self.messenger.forms, self.messenger.own
        reply_to = msg.reply_to
        if msg.text.strip().lower() in CANCEL_WORDS:
            forms.drop(msg.user, msg.channel)
            own.post(msg.channel, "취소했어요.", reply_to)
            return "form"
        rejected: list[str] = []
        sub = Submission(form=form.kind, user=msg.user, text=msg.text, meta=dict(form.meta),
                         accept=lambda: forms.drop(msg.user, msg.channel), reject=rejected.append)
        outcome = None
        try:
            outcome = self.bot.actions.on_form(sub)
        finally:
            again = bool(rejected) and outcome in ASK_AGAIN
            if not again:
                forms.drop(msg.user, msg.channel)
            for text in rejected:
                own.post(msg.channel, f"{text}\n다시 적어 주세요. 그만두려면 `취소`라고 보내 주세요." if again else text,
                         reply_to)
        return "form"

    def click(self, click: Click) -> str:
        return self.bot.actions.on_click(click)

    def form(self, sub: Submission) -> str:
        return self.bot.actions.on_form(sub)

    def confirm_for(self, action_id: str, value: str, user: str):
        return self.bot.actions.confirm_for(action_id, value, user)

    def knows(self, user: str) -> bool:
        """Whether this is a current person of the register: an adapter asks before it fetches anything for them."""
        return self.bot.people.by_user(user) is not None


# --------------------------------------------------------------------------- wiring

@dataclass
class Endpoint:
    """What an adapter module's `endpoint(settings, web)` returns.

    `serve(inbox)` connects and hands everything received to the inbox. Socket platforms (Slack,
    Discord) block in it; webhook platforms register their route on the shared server and return."""
    messenger: Messenger
    serve: Callable[[Inbox], Any]


class StartError(Exception):
    """A platform cannot connect because of its settings; the message says what to change."""


def wire(routed: dict[str, Routed]) -> None:
    """Let every platform's messenger reach the others."""
    for name, r in routed.items():
        r.others = {n: o for n, o in routed.items() if n != name}


def _fatal(name: str, serve: Callable[[], Any]) -> Callable[[], None]:
    def run():
        try:
            serve()
        except StartError as e:
            log.error("%s did not start: %s", name, e)
        except Exception:
            log.exception("%s stopped", name)
        else:
            return
        os._exit(1)   # a dead connection must not leave a half-working bot; the container restarts it
    return run


def run(settings) -> None:
    """Build one core per messenger in `settings.platforms`, connect each, and serve until stopped."""
    from .main import build
    from .store import RecordStore
    from .webhooks import WebhookServer

    web = WebhookServer(settings.webhook_host, settings.webhook_port)
    store = RecordStore(settings.records_dir, git_push=settings.git_push)
    try:
        store.recover_rebase()   # before anything reads a record: a killed rebase leaves the remote's versions
    except Exception:  # writes are refused and the sync tells the admin, as with a person's unfinished rebase
        log.exception("could not check for a rebase that was cut off")
    endpoints, routed, bots = {}, {}, {}
    for name in settings.platforms:
        own = dataclasses.replace(settings, messenger=name)
        module = importlib.import_module(f".{ADAPTERS[name]}", __package__)
        try:
            endpoints[name] = module.endpoint(own, web)
        except StartError as e:
            raise SystemExit(f"{name} did not start: {e}") from None
        routed[name] = Routed(endpoints[name].messenger)
    wire(routed)
    for n, name in enumerate(settings.platforms):
        bots[name] = build(dataclasses.replace(settings, messenger=name), routed[name], store=store,
                           order=settings.platforms)
        routed[name].people = bots[name].people
        bots[name].scheduler.team_brief = n == 0   # [brief] channel is a channel of the first messenger
    blocking = []
    for name in settings.platforms:
        inbox = Inbox(bots[name], routed[name])
        blocking.append((name, lambda ep=endpoints[name], inbox=inbox: ep.serve(inbox)))
    if web.routes:
        web.start()
    threads = [threading.Thread(target=_fatal(name, serve), name=f"aljal-{name}", daemon=True)
               for name, serve in blocking]
    for t in threads:
        t.start()
    log.info("aljal serving %s", ", ".join(settings.platforms))
    threading.Event().wait()
