"""Stand-ins for the parts of discord.py the adapter touches: no network, no discord.py install.

`LIB` replaces the `discord` module (embeds, views, buttons, modals); `FakeClient` records every
message sent, edited and reacted to; `FakeInteraction` enforces Discord's rule that an
interaction is answered once (then only follow-ups), like discord.py raising InteractionResponded.
`LoopThread` runs an event loop in the background, as `discord.Client.run` does.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import itertools
import threading
from types import SimpleNamespace

_ids = itertools.count(500000000000000001)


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
        self.title, self.custom_id = title, custom_id


class TextInput:
    def __init__(self, *, label, style, custom_id, placeholder=None, max_length=None):
        self.label, self.style, self.custom_id, self.placeholder = label, style, custom_id, placeholder


class MessageReference:
    def __init__(self, *, message_id, channel_id, fail_if_not_exists=True):
        self.message_id, self.channel_id = message_id, channel_id


class Object:
    def __init__(self, id):
        self.id = int(id)


LIB = SimpleNamespace(Object=Object, Embed=Embed, ButtonStyle=ButtonStyle, TextStyle=TextStyle,
                      MessageReference=MessageReference,
                      ui=SimpleNamespace(View=View, Button=Button, Modal=Modal, TextInput=TextInput))



# --------------------------------------------------------------------------- client side

class Channel:
    def __init__(self, client: "FakeClient", channel_id):
        self.client, self.id = client, int(channel_id)

    async def send(self, content=None, *, embed=None, view=None, reference=None):
        msg = SimpleNamespace(id=next(_ids), channel=self.id, content=content, embed=embed, view=view,
                              reference=reference)
        self.client.sent.append(msg)
        return msg

    def get_partial_message(self, message_id):
        return PartialMessage(self.client, self.id, int(message_id))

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
        hook = Webhook(self.client, self.id, name)
        self.client.channel_webhooks.setdefault(self.id, []).append(hook)
        self.client.created_webhooks.append(hook)
        return hook

    async def fetch_message(self, message_id):
        for m in self.client.history.get(self.id, []):
            if m.id == int(message_id):
                return m
        raise LookupError(f"no message {message_id} in {self.id}")   # discord.NotFound

    def history(self, *, limit=100, oldest_first=None, after=None):
        msgs = [m for m in self.client.history.get(self.id, []) if after is None or m.created_at > after]
        if after is not None and oldest_first is False:   # discord.py: newest first unless told otherwise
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
        self.client.edits.append(SimpleNamespace(channel=self.channel, id=self.id, embed=embed, view=view,
                                                 content=content))

    async def create_thread(self, *, name):
        thread = SimpleNamespace(id=next(_ids), name=name, parent=self.channel, message=self.id)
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


class _HTTPException(Exception):
    """discord.HTTPException: built from (response, message) like discord.py's, so a wrong call fails here too."""

    def __init__(self, response, message):
        super().__init__(message)
        self.response, self.text = response, message


class NotFound(_HTTPException):
    """discord.NotFound: the message was deleted."""


class Forbidden(_HTTPException):
    """discord.Forbidden: the bot lacks a permission (here: Manage Webhooks)."""


LIB.NotFound, LIB.Forbidden = NotFound, Forbidden


OMITTED = "<omitted>"   # a send that passed no avatar_url (the real one would then use the webhook's own)


class Webhook:
    """A channel webhook: every send is recorded on the client in `webhook_sends`."""

    def __init__(self, client, channel_id, name):
        self.client, self.channel, self.name, self.id = client, channel_id, name, next(_ids)

    async def send(self, content=None, *, username=None, avatar_url=OMITTED, thread=None, wait=False):
        if self.client.webhooks_forbidden:
            raise Forbidden(None, "webhook send")
        if self.client.webhook_not_found > 0:   # a person deleted the webhook: it is gone from the channel
            self.client.webhook_not_found -= 1
            self.client.channel_webhooks[self.channel].remove(self)
            raise NotFound(None, "webhook")
        msg = SimpleNamespace(id=next(_ids), channel=self.channel, content=content, username=username,
                              avatar_url=avatar_url,
                              thread=thread, webhook=self)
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

    def said(self, msg):
        """Put a received message into its channel's history."""
        self.history.setdefault(int(msg.channel.id), []).append(msg)
        return msg

    def get_user(self, user_id):
        return self._users.get(int(user_id))

    async def fetch_user(self, user_id):
        return self._users.setdefault(int(user_id), User(self, user_id))

    def get_partial_messageable(self, channel_id):
        return Channel(self, channel_id)

    def get_channel(self, channel_id):
        return Channel(self, channel_id)

    async def fetch_channel(self, channel_id):
        return Channel(self, channel_id)

    def posts_to(self, channel) -> list:
        return [m for m in self.sent if m.channel == int(channel)]


def message(user, content="", *, channel="300000000000000001", guild=False, attachments=(), bot=False,
            mentions=(), kind="default", when=dt.datetime(2026, 12, 7, 1, 0, tzinfo=dt.timezone.utc),
            thread_of=None, reply_to=None, webhook_id=None):
    """A received discord.Message (DM unless guild=True). `thread_of`: the parent channel of the thread
    `channel` is; `reply_to`: the message id it replies to; `webhook_id`: the webhook that posted it."""
    where = SimpleNamespace(id=int(channel))
    if thread_of:
        where.type, where.parent_id = SimpleNamespace(name="public_thread"), int(thread_of)
    return SimpleNamespace(id=next(_ids), author=SimpleNamespace(id=int(user), bot=bot), content=content,
                           guild=SimpleNamespace(id=1) if guild else None, channel=where,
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

    async def send_message(self, content=None, *, ephemeral=False, view=None):
        self._answer("send_message", content=content, ephemeral=ephemeral, view=view)

    async def send_modal(self, modal):
        self._answer("send_modal", modal=modal)

    async def edit_message(self, *, content=None, view=None):
        self._answer("edit_message", content=content, view=view)


class _Followup:
    def __init__(self, interaction):
        self.i = interaction

    async def send(self, content=None, *, ephemeral=False):
        assert self.i.answered, "a follow-up needs an answered interaction"
        self.i.calls.append(("followup", {"content": content, "ephemeral": ephemeral}))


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
