"""Stand-ins for the parts of discord.py the adapter touches: no network, no discord.py install.

`LIB` replaces the `discord` module (embeds, views, buttons, modals); `FakeClient` records every
message sent, edited and reacted to; `FakeInteraction` enforces Discord's rule that an
interaction is answered once (then only follow-ups), like discord.py raising InteractionResponded.
Discord's limits are enforced as the API would (HTTPException 400, code 50035): message and embed
lengths, buttons and custom ids, modal fields, thread and webhook names, webhooks per channel.
`FakeClient.pings` lists the messages that would have pinged @everyone or a role.
`LoopThread` runs an event loop in the background, as `discord.Client.run` does.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import itertools
import threading
from types import SimpleNamespace

_ids = itertools.count(500000000000000001)


# --------------------------------------------------------------------------- Discord's limits (the API's, not the lib's)

def limit(ok: bool, what: str, code: int = 50035) -> None:
    if not ok:
        raise HTTPException(None, what, code)


def check_view(view) -> None:
    if view is None:
        return
    ids = [c.custom_id for c in view.children]
    limit(all(1 <= len(i) <= 100 for i in ids), "custom_id must be 1-100 characters")
    limit(len(set(ids)) == len(ids), "custom_id must be unique in a message")
    limit(all(len(c.label) <= 80 for c in view.children), "button label over 80")


def check_message(content=None, embed=None, view=None) -> None:
    limit(content is None or len(content) <= 2000, "content over 2000")
    limit(bool((content or "").strip()) or embed is not None or view is not None, "empty message", 50006)
    if embed is not None:
        title, description, footer = embed.title or "", embed.description or "", embed.footer or ""
        limit(len(title) <= 256, "embed title over 256")
        limit(len(description) <= 4096, "embed description over 4096")
        limit(len(footer) <= 2048, "embed footer over 2048")
        limit(len(title) + len(description) + len(footer) <= 6000, "embed over 6000 in total")
    check_view(view)


class AllowedMentions:
    def __init__(self, *, everyone=True, users=True, roles=True, replied_user=True):
        self.everyone, self.users, self.roles, self.replied_user = everyone, users, roles, replied_user


def pings_crowd(content, allowed) -> bool:
    """Whether the content would notify @everyone, @here or a role (`allowed` None: Discord allows all)."""
    text = content or ""
    everyone = allowed is None or allowed.everyone
    roles = allowed is None or allowed.roles
    return bool((everyone and ("@everyone" in text or "@here" in text)) or (roles and "<@&" in text))


# --------------------------------------------------------------------------- the `discord` module

class Embed:
    def __init__(self, *, title=None, description=None):
        self.title, self.description, self.footer = title, description, None

    def set_footer(self, *, text):
        self.footer = text
        return self


class ButtonStyle:
    primary, secondary, success, danger = "primary", "secondary", "success", "danger"


class TextStyle:
    short, paragraph = "short", "paragraph"


class View:
    def __init__(self, *, timeout=180.0):
        asyncio.get_running_loop()   # discord.py views need a running loop, so must we
        self.timeout = timeout
        self.children = []
        self.stopped = False

    def add_item(self, item):
        if len(self.children) >= 25:   # discord.py raises this itself
            raise ValueError("maximum number of children exceeded")
        self.children.append(item)
        return self

    def stop(self):
        self.stopped = True


class Button:
    def __init__(self, *, label, style, custom_id):
        self.label, self.style, self.custom_id = label, style, custom_id


class Modal(View):
    def __init__(self, *, title, custom_id, timeout=None):
        super().__init__(timeout=timeout)
        limit(1 <= len(title) <= 45, "modal title must be 1-45")
        limit(1 <= len(custom_id) <= 100, "modal custom_id must be 1-100")
        self.title, self.custom_id = title, custom_id


class TextInput:
    def __init__(self, *, label, style, custom_id, placeholder=None, max_length=None):
        limit(1 <= len(label) <= 45, "text input label must be 1-45")
        limit(len(placeholder or "") <= 100, "placeholder over 100")
        self.label, self.style, self.custom_id, self.placeholder = label, style, custom_id, placeholder


class MessageReference:
    def __init__(self, *, message_id, channel_id, fail_if_not_exists=True):
        self.message_id, self.channel_id = message_id, channel_id


class Object:
    def __init__(self, id):
        self.id = int(id)


LIB = SimpleNamespace(Object=Object, Embed=Embed, ButtonStyle=ButtonStyle, TextStyle=TextStyle,
                      MessageReference=MessageReference, AllowedMentions=AllowedMentions,
                      ui=SimpleNamespace(View=View, Button=Button, Modal=Modal, TextInput=TextInput))



# --------------------------------------------------------------------------- client side

class Channel:
    def __init__(self, client: "FakeClient", channel_id):
        self.client, self.id = client, int(channel_id)

    async def send(self, content=None, *, embed=None, view=None, reference=None, allowed_mentions=None,
                   suppress_embeds=False):
        await asyncio.sleep(self.client.delay)   # the request takes a while: other tasks run meanwhile
        check_message(content, embed, view)
        msg = SimpleNamespace(id=next(_ids), channel=self.id, content=content, embed=embed, view=view,
                              reference=reference, allowed=allowed_mentions, suppress_embeds=suppress_embeds)
        if pings_crowd(content, allowed_mentions or self.client.allowed_mentions):
            self.client.pings.append(msg)
        self.client.sent.append(msg)
        return msg

    def get_partial_message(self, message_id):
        message = PartialMessage(self.client, self.id, int(message_id))
        message.partial = getattr(self, "partial", False)
        return message

    async def webhooks(self):
        self.client.webhook_calls += 1
        if self.client.webhooks_forbidden:
            raise Forbidden(None, "webhooks")
        found = list(self.client.channel_webhooks.get(self.id, []))   # what the server answers
        await asyncio.sleep(0)   # the answer takes a while to arrive: other tasks run meanwhile
        return found

    async def create_webhook(self, *, name):
        if self.client.webhooks_forbidden:
            raise Forbidden(None, "create_webhook")
        check_webhook_name(name)
        limit(len(self.client.channel_webhooks.get(self.id, [])) < 15, "maximum number of webhooks reached", 30007)
        hook = Webhook(self.client, self.id, name)
        self.client.channel_webhooks.setdefault(self.id, []).append(hook)
        self.client.created_webhooks.append(hook)
        return hook

    async def fetch_message(self, message_id):
        for m in self.client.history.get(self.id, []):
            if m.id == int(message_id):
                return m
        raise LookupError(f"no message {message_id} in {self.id}")   # discord.NotFound

    async def edit(self, *, archived=None):
        if archived is not None:
            for th in self.client.threads:
                if th.id == self.id:
                    th.archived = archived
                    break

    def history(self, *, limit=100, oldest_first=None, after=None):
        msgs = [m for m in self.client.history.get(self.id, []) if after is None or m.created_at > after]
        if not (after is not None if oldest_first is None else oldest_first):   # discord.py's default: newest first
            msgs = msgs[::-1]

        async def gen():
            for m in msgs[:limit]:
                yield m
        return gen()


class PartialMessage:
    def __init__(self, client, channel_id, message_id):
        self.client, self.channel, self.id = client, channel_id, message_id

    async def edit(self, *, embed=None, view=None, content=None):
        if self.id in self.client.deleted:
            raise NotFound(None, f"message {self.id}")
        limit(content is None or 0 < len(content) <= 2000, "content must be 1-2000")
        check_message(content or "-", embed, view)
        self.client.edits.append(SimpleNamespace(channel=self.channel, id=self.id, embed=embed, view=view,
                                                 content=content))

    async def create_thread(self, *, name):
        if getattr(self, "partial", False):
            raise ValueError("This message does not have guild info attached.")
        limit(1 <= len(name.strip()) <= 100, "thread name must be 1-100")
        thread = SimpleNamespace(id=self.id, name=name, parent=self.channel, message=self.id,
                                 archived=False)   # as Discord: the same id
        self.client.threads.append(thread)
        return thread

    async def pin(self):
        self.client.pins.append((self.channel, self.id))

    async def add_reaction(self, emoji):
        self.client.reactions.append((self.channel, self.id, emoji))


class User:
    def __init__(self, client, user_id, bot=False):
        self.client, self.id, self.bot, self.dm_channel = client, int(user_id), bot, None

    async def create_dm(self):
        self.dm_channel = Channel(self.client, dm_of(self.id))
        return self.dm_channel


def dm_of(user_id) -> str:
    """The DM channel id FakeClient gives a user."""
    return "9" + str(user_id)


class HTTPException(Exception):
    """discord.HTTPException: built from (response, message) like discord.py's, so a wrong call fails here too."""

    def __init__(self, response, message, code=0):
        super().__init__(message)
        self.response, self.text, self.code = response, message, code


class NotFound(HTTPException):
    """discord.NotFound: the message was deleted."""


class Forbidden(HTTPException):
    """discord.Forbidden: the bot lacks a permission (here: Manage Webhooks)."""


LIB.NotFound, LIB.Forbidden, LIB.HTTPException = NotFound, Forbidden, HTTPException


def check_webhook_name(name: str) -> None:
    limit(1 <= len(name.strip()) <= 80, "webhook name must be 1-80")
    limit(not any(w in name.lower() for w in ("discord", "clyde")), "webhook name contains a reserved word")


OMITTED = "<omitted>"   # a send that passed no avatar_url (the real one would then use the webhook's own)


class Webhook:
    """A channel webhook: every send is recorded on the client in `webhook_sends`."""

    def __init__(self, client, channel_id, name):
        self.client, self.channel, self.name, self.id = client, channel_id, name, next(_ids)
        self.token = "t"   # None for a webhook another application owns: it cannot be used

    async def send(self, content=None, *, username=None, avatar_url=OMITTED, thread=None, wait=False,
                   allowed_mentions=None, suppress_embeds=False):
        await asyncio.sleep(self.client.delay)
        if self.token is None:
            raise ValueError("This webhook does not have a token associated with it")
        if self.client.thread_locked and thread is not None:
            raise Forbidden(None, "thread is locked", 160005)
        check_message(content)
        if username is not None:
            check_webhook_name(username)
        if self.client.webhooks_forbidden:
            raise Forbidden(None, "webhook send")
        if self.client.webhook_not_found > 0:   # a person deleted the webhook: it is gone from the channel
            self.client.webhook_not_found -= 1
            self.client.channel_webhooks[self.channel].remove(self)
            raise NotFound(None, "webhook")
        msg = SimpleNamespace(id=next(_ids), channel=self.channel, content=content, username=username,
                              avatar_url=avatar_url,
                              thread=thread, webhook=self, suppress_embeds=suppress_embeds)
        if pings_crowd(content, allowed_mentions):   # a webhook's state does not carry the client's allowed_mentions
            self.client.pings.append(msg)
        self.client.webhook_sends.append(msg)
        return msg


class FakeClient:
    def __init__(self):
        self.sent, self.edits, self.reactions, self.pins = [], [], [], []
        self.deleted: set[int] = set()     # message ids a person deleted
        self._users: dict[int, User] = {}
        self.history: dict[int, list] = {}    # channel id -> messages already there (oldest first), to read back
        self.channel_webhooks: dict[int, list[Webhook]] = {}   # channel id -> its webhooks
        self.webhook_sends, self.created_webhooks, self.threads = [], [], []
        self.webhook_calls = 0              # webhooks() calls, to see a Forbidden is not retried
        self.webhooks_forbidden = False     # raise Forbidden on every webhook call
        self.webhook_not_found = 0          # raise NotFound (and drop the webhook) on this many sends
        self.thread_locked = False          # raise Forbidden on webhook sends into a thread
        self.allowed_mentions = None        # discord.Client.allowed_mentions
        self.pings: list = []               # messages that notified @everyone, @here or a role
        self.delay = 0                      # seconds each send takes (a rate limit being waited out)

    def said(self, msg):
        """Put a received message into its channel's history."""
        self.history.setdefault(int(msg.channel.id), []).append(msg)
        return msg

    def get_user(self, user_id):
        return self._users.get(int(user_id))

    async def fetch_user(self, user_id):
        return self._users.setdefault(int(user_id), User(self, user_id))

    def get_partial_messageable(self, channel_id):
        channel = Channel(self, channel_id)
        channel.partial = True   # no guild, as in discord.py
        return channel

    def get_channel(self, channel_id):
        return Channel(self, channel_id)

    async def fetch_channel(self, channel_id):
        return Channel(self, channel_id)

    def posts_to(self, channel) -> list:
        return [m for m in self.sent if m.channel == int(channel)]


def message(user, content="", *, channel="300000000000000001", guild=False, attachments=(), bot=False,
            mentions=(), kind="default", when=dt.datetime(2026, 12, 7, 1, 0, tzinfo=dt.timezone.utc),
            thread_of=None, reply_to=None, webhook_id=None, self_role=None):
    """A received discord.Message (DM unless guild=True). `thread_of`: the parent channel of the thread
    `channel` is; `reply_to`: the message id it replies to; `webhook_id`: the webhook that posted it."""
    where = SimpleNamespace(id=int(channel))
    if thread_of:
        where.type, where.parent_id = SimpleNamespace(name="public_thread"), int(thread_of)
    return SimpleNamespace(id=next(_ids), author=SimpleNamespace(id=int(user), bot=bot), content=content,
                           guild=SimpleNamespace(id=1, self_role=SimpleNamespace(id=int(self_role)) if self_role else None)
                           if guild else None, channel=where,
                           attachments=list(attachments), mentions=[SimpleNamespace(id=int(m)) for m in mentions],
                           type=SimpleNamespace(name="reply" if reply_to and kind == "default" else kind),
                           created_at=when, webhook_id=int(webhook_id) if webhook_id else None,
                           reference=SimpleNamespace(message_id=int(reply_to)) if reply_to else None)


def attachment(name, content_type, url="https://cdn.discordapp.com/attachments/1/2/x?ex=1&is=2&hm=3", size=1000):
    return SimpleNamespace(id=next(_ids), filename=name, content_type=content_type, url=url, size=size)


# --------------------------------------------------------------------------- interactions

class InteractionResponded(Exception):
    pass


class _Response:
    def __init__(self, interaction):
        self.i = interaction

    def _answer(self, kind, **kw):
        if self.i.answered:
            raise InteractionResponded(kind)
        self.i.answered = kind
        self.i.calls.append((kind, kw))

    async def defer(self, **kw):
        self._answer("defer", **kw)

    async def send_message(self, content=None, *, ephemeral=False, view=None, suppress_embeds=False):
        check_message(content, None, view)
        self._answer("send_message", content=content, ephemeral=ephemeral, view=view,
                     suppress_embeds=suppress_embeds)

    async def send_modal(self, modal):
        self._answer("send_modal", modal=modal)

    async def edit_message(self, *, content=None, view=None):
        self._answer("edit_message", content=content, view=view)


class _Followup:
    def __init__(self, interaction):
        self.i = interaction

    async def send(self, content=None, *, ephemeral=False, suppress_embeds=False):
        assert self.i.answered, "a follow-up needs an answered interaction"
        check_message(content)
        self.i.calls.append(("followup", {"content": content, "ephemeral": ephemeral,
                                          "suppress_embeds": suppress_embeds}))


class FakeInteraction:
    def __init__(self, custom_id, user, channel, message_id=None, components=None):
        self.data = {"custom_id": custom_id}
        if components is not None:
            self.data["components"] = components
        self.user = SimpleNamespace(id=int(user))
        self.channel_id = int(channel)
        self.message = SimpleNamespace(id=int(message_id)) if message_id else None
        self.answered = None
        self.calls: list[tuple[str, dict]] = []
        self.response = _Response(self)
        self.followup = _Followup(self)

    async def edit_original_response(self, **kw):
        assert self.answered
        self.calls.append(("edit_original", kw))

    def named(self, kind) -> list[dict]:
        return [kw for k, kw in self.calls if k == kind]


def modal_submit(custom_id, user, channel, text, message_id=None):
    """A modal submission, the text field nested the way Discord's newer Label component sends it."""
    return FakeInteraction(custom_id, user, channel, message_id,
                           components=[{"type": 18, "component": {"type": 4, "custom_id": "text", "value": text}}])


class LoopThread:
    """An event loop in a background thread, standing in for discord.Client.run."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coro, timeout=20):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()
