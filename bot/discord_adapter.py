"""Discord: discord.py 2.x over the Gateway (an outbound WebSocket, no public URL).

Like slack_adapter.py this only translates. Discord messages become neutral `Incoming`
messages, button clicks and modal submissions become `Click` / `Submission` for the same
actions.py handlers, and the core's cards become an embed with buttons.

Threads: discord.py runs an asyncio loop; the core blocks (agent runs, validate, git).
Messages and clicks go to their own thread pools, and the core's calls back into Discord are
scheduled on the client's loop and waited for (`_call`). discord.py is imported lazily,
so the core and the tests import without it.

Buttons carry a persistent custom_id, `aljal:<action_id>:<record id>`, and one listener
(`on_interaction`) handles every click and form, so cards keep working after a restart.
Buttons that ask first in Slack (approve, reject) answer with a "승인할까요?" note only the
clicker sees, whose [승인] runs the real handler. Discord wants every interaction answered
within 3 seconds: clicks that write are deferred at once, and anything still unanswered
after 2.5 seconds (a write lock held by someone else) is deferred too; notes then go out as
private follow-ups.

Model output goes out as it is, so every send carries `allowed_mentions` without @everyone and
roles (people named with `<@id>` are still told). Webhooks do not take the client's default, so each
send names it. Sends and history reads wait out rate limits (discord.py sleeps through a 429), and
one destination takes one message's pieces at a time.

DMs have no threads, so a question the agent asks waits for the person's next message in
that DM (in a server channel, their next message in that channel).

A message in a Discord thread, or a reply, is part of a conversation (`Incoming.conversation`:
`thread:<parent channel id>` or `reply:<message id>`) that `read_conversation` reads back: the
thread's starter message and history, or the chain of replies.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import logging
import re
import threading
import time
from functools import partial
from typing import Callable

from . import cards, limits
from .config import RESTART
from .messenger import (MAX_FILE_BYTES, Button, Capabilities, Card, Click, Confirm, FileRef, Form, Incoming,
                        Messenger, Persona, Said, Sent, Submission, after_confirm, chunks, fetch_url, plain)

log = logging.getLogger(__name__)

CLICK, ASK, YES, NO, FORM = "aljal", "aljal-ask", "aljal-yes", "aljal-no", "aljal-form"
DISCORD_MENTION = re.compile(r"<@!?(\d+)>")
MESSAGE_LIMIT = 2000
STYLES = {"primary": "success", "danger": "danger", None: "secondary"}
EMOJI = {"eyes": "\N{EYES}"}
ANSWER_WITHIN = 2.5     # seconds before an unanswered interaction is deferred
USER_MESSAGE_TYPES = ("default", "reply")
THREAD_TYPES = ("public_thread", "private_thread", "news_thread")
NO_WEBHOOK_FOR = 600   # seconds a channel without Manage Webhooks goes straight to the bot post, then it is tried again
WEBHOOK_NAME = "aljal-staff"   # the one webhook per channel that staff members post through
MAX_WEBHOOKS = 30007   # Discord's error code: the channel has its 15 webhooks already
SEND_TIMEOUT = 300     # seconds a send or a history read may take: Discord lets a webhook post about 30 a minute
EMBED_LIMIT = 6000     # title, description and footer together
CUT = "\n… (이하 생략)"
FENCE_ROOM = 28        # characters a split code block needs for the fence reopened before a piece and closed after it
PASTE_NAME = "message.txt"   # what Discord's client names the file it makes of a paste over its message limit
USER_AGENT = "DiscordBot (bot, 1.0)"   # the CDN's front (Cloudflare) refuses urllib's default


# --------------------------------------------------------------------------- pure helpers

def custom_id(b: Button) -> str:
    return f"{ASK if b.confirm else CLICK}:{b.action_id}:{b.value}"


def allowed_mentions(lib):
    """What a message from the bot may notify: people, never @everyone, @here or a role."""
    return lib.AllowedMentions(everyone=False, roles=False, users=True, replied_user=True)


def webhook_name(name: str) -> str:
    """A persona's name as a webhook username: Discord refuses one containing "discord" or "clyde"."""
    return re.sub(r"(?i)(?<=d)(?=iscord)|(?<=c)(?=lyde)", "·", name).strip()[:80] or "staff"


def cut(text: str, limit: int) -> str:
    """`text` within `limit`, cut at a line break where there is one, saying that the rest is left out."""
    if len(text) <= limit:
        return text
    head = text[:limit - len(CUT)]
    end = head.rfind("\n")
    return (head[:end] if end > limit // 2 else head) + CUT


def split(text: str, limit: int = MESSAGE_LIMIT) -> list[tuple[str, str, str]]:
    """A long text as messages: (content, the code fence open before it, the slice of `text` it carries).
    A code block cut in two is closed at the end of one message and reopened in the next."""
    if "```" not in text:
        return [(piece, "", piece) for piece in chunks(text, limit)]
    pieces = chunks(text, limit - FENCE_ROOM)
    out, fence = [], ""
    for n, piece in enumerate(pieces):
        after = fence
        for line in piece.split("\n"):
            if line.count("```") % 2:
                opener = re.search(r"```[A-Za-z0-9+#.-]{0,20}(?=\s*$)", line)
                after = "" if after else (opener.group() if opener else "```")
        head = f"{fence}\n" if fence else ""
        tail = "\n```" if after and n + 1 < len(pieces) else ""
        out.append((head + piece + tail, fence, piece))
        fence = after
    return out


def parse_custom_id(cid: str) -> tuple[str, list[str]] | None:
    prefix, _, rest = (cid or "").partition(":")
    if prefix not in (CLICK, ASK, YES, NO, FORM):
        return None
    return prefix, rest.split(":") if rest else []


def form_id(form: Form) -> str:
    m = form.meta
    return f"{FORM}:{form.kind}:{m.get('id', '')}:{m.get('channel', '')}:{m.get('ts', '')}"[:100]


def render(card: Card) -> dict:
    """The card as plain data: an embed (title, description, footer) and its buttons."""
    title, footer = plain(card.title)[:256], card.footer[:2048]
    return {
        "title": title,
        "description": cut("\n".join(card.lines), min(4096, EMBED_LIMIT - len(title) - len(footer))),
        "footer": footer,
        "buttons": [{"label": b.label[:80], "style": STYLES.get(b.style, "secondary"), "custom_id": custom_id(b)}
                    for b in card.buttons[:25]],
    }


def form_text(data: dict) -> str:
    """The value of the form's text field, wherever Discord nests it (action row or label)."""
    def walk(items):
        for c in items or []:
            if not isinstance(c, dict):
                continue
            if c.get("custom_id") == "text" and "value" in c:
                return c["value"]
            found = walk(c.get("components")) or walk([c["component"]] if isinstance(c.get("component"), dict) else [])
            if found is not None:
                return found
        return None
    return (walk(data.get("components")) or "").strip()


def incoming(message, bot_user_id: str) -> Incoming | None:
    """A discord.Message as a neutral message, or None to ignore it (bots, webhooks, system messages)."""
    author = message.author
    if getattr(author, "bot", False) or str(author.id) == bot_user_id:
        return None
    if getattr(message, "webhook_id", None):   # staff persona posts among them: an echo must never start a turn
        return None
    if getattr(getattr(message, "type", None), "name", "default") not in USER_MESSAGE_TYPES:
        return None
    text = message.content or ""
    is_dm = message.guild is None
    pinged = any(str(m.id) == bot_user_id for m in getattr(message, "mentions", None) or [])  # incl. replies
    # typing @aljal also offers the role Discord made for the bot: that means the bot too
    role = getattr(message.guild, "self_role", None) if message.guild else None
    if role is not None and f"<@&{role.id}>" in text:
        pinged, text = True, text.replace(f"<@&{role.id}>", "")
    ids = list(dict.fromkeys(DISCORD_MENTION.findall(text)))
    clean = DISCORD_MENTION.sub(lambda m: "" if m.group(1) == bot_user_id else f"<@{m.group(1)}>", text).strip()
    forwards = getattr(message, "message_snapshots", None) or []   # a forward has no text of its own
    attached = [*(getattr(message, "attachments", None) or []),
                *(a for f in forwards for a in f.attachments if a.filename != PASTE_NAME)]   # that one is their text
    files = [FileRef(id=str(a.id), name=a.filename or "", mimetype=(a.content_type or "").split(";")[0],
                     url=a.url, size=getattr(a, "size", None), pasted=a.filename == PASTE_NAME) for a in attached]
    created = getattr(message, "created_at", None)
    return Incoming(user=str(author.id), channel=str(message.channel.id), id=str(message.id), text=clean,
                    is_dm=is_dm, addressed=bot_user_id in ids or pinged, in_thread=None, thread=None,
                    reply_to=None if is_dm else str(message.id), mentions=[u for u in ids if u != bot_user_id],
                    files=files, time=created.timestamp() if created else None, conversation=conversation(message),
                    forwarded=bool(forwards))


def conversation(message) -> str | None:
    """`thread:<parent id>` for a message in a thread, `reply:<message id>` for a reply, else None."""
    channel = message.channel
    if getattr(getattr(channel, "type", None), "name", "") in THREAD_TYPES:
        return f"thread:{getattr(channel, 'parent_id', None) or ''}"
    ref = getattr(message, "reference", None)   # a forward names its original so, too: that is no reply
    if ref is not None and getattr(ref, "message_id", None) and not getattr(message, "message_snapshots", None):
        return f"reply:{ref.message_id}"
    return None


def said(message, bot_user_id: str) -> Said:
    """A discord.Message read back from a conversation."""
    author = message.author
    text = DISCORD_MENTION.sub(lambda m: "" if m.group(1) == bot_user_id else f"<@{m.group(1)}>",
                               message.content or "").strip()
    created = getattr(message, "created_at", None)
    return Said(id=str(message.id), user=str(author.id), text=text, time=created.timestamp() if created else None,
                bot=bool(getattr(author, "bot", False)) or str(author.id) == bot_user_id)


# --------------------------------------------------------------------------- answering an interaction

class _Reply:
    """Answers one interaction exactly once, then follows up. Called from worker threads only."""

    def __init__(self, messenger: "DiscordMessenger", interaction, answered: bool = False):
        self.m = messenger
        self.i = interaction
        self.answered = answered
        self._lock = threading.Lock()

    def defer(self) -> None:
        with self._lock:
            if self.answered:
                return
            self.answered = True
            self.m._call(self.i.response.defer)

    def say(self, text: str) -> None:
        """A note only the clicker sees."""
        text = cut(text, MESSAGE_LIMIT)
        with self._lock:
            if not self.answered:
                self.answered = True
                self.m._call(self.i.response.send_message, text, ephemeral=True, suppress_embeds=True)
                return
        self.m._call(self.i.followup.send, text, ephemeral=True, suppress_embeds=True)

    def modal(self, form: Form) -> None:
        with self._lock:
            if not self.answered:
                self.answered = True
                self.m._call(self.m._send_modal, self.i, form)
                return
        self.say("입력 창을 열 시간이 지났어요. 버튼을 한 번 더 눌러 주세요.")


# --------------------------------------------------------------------------- neutral -> Discord

class DiscordMessenger(Messenger):
    name = "discord"
    label = "Discord"
    id_column = "Discord ID"
    card_field = None    # the card message is kept in the bot's state db only
    capabilities = Capabilities(threads=True, edit=True, modal=True, home=False, pin=True, reactions=True,
                                files_in=True, dm=True)

    def __init__(self, client, lib=None, pool: concurrent.futures.Executor | None = None,
                 fetch: Callable[[str], bytes] | None = None, timeout: float = 30):
        self.client = client
        self._lib = lib
        self.pool = pool or concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="aljal-click")
        self.fetch = fetch or (lambda url: fetch_url(url, {"User-Agent": USER_AGENT})[0])
        self._custom_fetch = fetch is not None
        self.timeout = timeout
        self.send_timeout: float = SEND_TIMEOUT
        self._send_locks: dict[str, asyncio.Lock] = {}   # one per channel or thread (on the loop only)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.bot_user_id = ""
        self._webhooks: dict[str, object] = {}   # parent channel id -> its aljal-staff webhook (on the loop only)
        self._hook_locks: dict[str, asyncio.Lock] = {}   # one per channel: find-or-create runs one at a time
        self._no_webhook: dict[str, float] = {}  # channel id -> when to try webhooks there again (Manage Webhooks missing)
        self._clock = time.monotonic
        self.confirm_for: Callable[[str, str, str], Confirm | None] = lambda action_id, value, user: None

    @property
    def lib(self):
        if self._lib is None:
            import discord
            self._lib = discord
        return self._lib

    def bind(self, loop: asyncio.AbstractEventLoop, bot_user_id: str) -> None:
        self.loop = loop
        self.bot_user_id = bot_user_id

    def _call(self, fn, *args, **kwargs):
        """Run fn(*args) on the client's loop from a worker thread and wait for its result."""
        return self._wait(self.timeout, fn, *args, **kwargs)

    def _patiently(self, fn, *args):
        """_call for what a rate limit can hold up for minutes."""
        return self._wait(max(self.timeout, self.send_timeout), fn, *args)

    def _wait(self, seconds: float, fn, *args, **kwargs):
        if self.loop is None:
            raise RuntimeError("the Discord client is not connected yet")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            raise RuntimeError("blocking Discord call from the event loop; use the worker pool")
        future = asyncio.run_coroutine_threadsafe(fn(*args, **kwargs), self.loop)
        try:
            return future.result(seconds)
        except concurrent.futures.TimeoutError:
            future.cancel()   # the caller is told it failed: it must not arrive later
            raise

    # ---------------------------------------------------------------- drawing (on the loop)

    def _draw(self, card: Card):
        """(embed, view or None). discord.py views need a running loop, so call this from coroutines."""
        d, r = self.lib, render(card)
        embed = d.Embed(title=r["title"] or None, description=r["description"] or None)
        if r["footer"]:
            embed.set_footer(text=r["footer"])
        if not r["buttons"]:
            return embed, None
        view = d.ui.View(timeout=None)
        for b in r["buttons"]:
            view.add_item(d.ui.Button(label=b["label"], style=getattr(d.ButtonStyle, b["style"]),
                                      custom_id=b["custom_id"]))
        view.stop()   # on_interaction handles clicks; nothing to keep in memory per message
        return embed, view

    def _confirm_view(self, action_id: str, value: str, channel: str, message: str, confirm: Confirm):
        d = self.lib
        view = d.ui.View(timeout=None)
        view.add_item(d.ui.Button(label=confirm.yes, style=d.ButtonStyle.primary,
                                  custom_id=f"{YES}:{action_id}:{value}:{channel}:{message}"))
        view.add_item(d.ui.Button(label="취소", style=d.ButtonStyle.secondary, custom_id=NO))
        view.stop()
        return view

    async def _send_modal(self, interaction, form: Form) -> None:
        d = self.lib
        modal = d.ui.Modal(title=form.title[:45], custom_id=form_id(form), timeout=900)
        modal.add_item(d.ui.TextInput(label=form.label[:45], style=d.TextStyle.paragraph, custom_id="text",
                                      placeholder=form.placeholder[:100], max_length=1000))
        await interaction.response.send_modal(modal)

    # ---------------------------------------------------------------- sending (on the loop)

    def _send_lock(self, channel: str) -> asyncio.Lock:
        return self._send_locks.setdefault(channel, asyncio.Lock())

    async def _send(self, channel, content: str | Card, reply_to: str | None = None) -> Sent:
        async with self._send_lock(str(channel.id)):
            return await self._send_now(channel, content, reply_to)

    async def _send_now(self, channel, content: str | Card, reply_to: str | None = None) -> Sent:
        if isinstance(content, Card):
            embed, view = self._draw(content)
            payloads = [{"embed": embed, **({"view": view} if view else {})}]
        else:
            # no link previews: Discord fetches them unasked, so a URL the model wrote would leave by itself
            payloads = [{"content": c, "suppress_embeds": True} for c, _, _ in split(content)]
        last = None
        for n, kwargs in enumerate(payloads):
            if n == 0 and reply_to:
                kwargs["reference"] = self.lib.MessageReference(message_id=int(reply_to), channel_id=int(channel.id),
                                                                fail_if_not_exists=False)
            last = await channel.send(allowed_mentions=allowed_mentions(self.lib), **kwargs)
        return Sent(str(channel.id), str(last.id) if last else "")

    async def _webhook(self, channel: str):
        """The channel's aljal-staff webhook: cached, else found among its webhooks, else created.
        One lock per channel, so two first posts at once do not each create one."""
        async with self._hook_locks.setdefault(channel, asyncio.Lock()):
            hook = self._webhooks.get(channel)
            if hook is None:
                parent = self.client.get_channel(int(channel)) or await self.client.fetch_channel(int(channel))
                try:   # a webhook another application made has no token: it cannot be used
                    hook = next((w for w in await parent.webhooks() if w.name == WEBHOOK_NAME and w.token), None) \
                        or await parent.create_webhook(name=WEBHOOK_NAME)
                except self.lib.HTTPException as e:
                    if isinstance(e, self.lib.Forbidden) or e.code == MAX_WEBHOOKS:
                        self._no_webhook[channel] = self._clock() + NO_WEBHOOK_FOR
                        log.warning("no webhook in channel %s (Manage Webhooks, or it has 15 already): %s; staff post "
                                    "as the bot for the next %d minutes", channel, e, NO_WEBHOOK_FOR // 60)
                    raise
                self._webhooks[channel] = hook
            return hook

    async def _post_as(self, channel: str, persona: Persona, text: str, thread: str | None) -> Sent:
        async with self._send_lock(thread or channel):
            return await self._post_as_now(channel, persona, text, thread)

    async def _post_as_now(self, channel: str, persona: Persona, text: str, thread: str | None) -> Sent:
        parts = split(text)
        where = thread or channel
        last, done = None, 0
        if self._no_webhook.get(channel, 0) <= self._clock():   # else: a recent refusal, go straight to the bot
            self._no_webhook.pop(channel, None)
            try:
                for content, _, _ in parts:
                    kwargs = {"content": content, "username": webhook_name(persona.name), "wait": True,
                              "allowed_mentions": allowed_mentions(self.lib), "suppress_embeds": True}
                    if persona.avatar_url:
                        kwargs["avatar_url"] = persona.avatar_url
                    if thread:
                        kwargs["thread"] = self.lib.Object(id=int(thread))
                    try:
                        last = await (await self._webhook(channel)).send(**kwargs)
                    except self.lib.NotFound:   # the webhook was deleted: make a new one, try this piece once more
                        self._webhooks.pop(channel, None)
                        last = await (await self._webhook(channel)).send(**kwargs)
                    done += 1
                return Sent(where, str(last.id) if last else "")
            except self.lib.HTTPException as e:
                if channel not in self._no_webhook:   # a send refused (a locked thread): webhooks stay on
                    if not isinstance(e, self.lib.Forbidden):
                        raise
                    log.warning("the webhook could not post to %s: %s; posting as the bot", where, e)
        pos = 0
        for _, _, raw in parts[:done]:
            pos = text.index(raw, pos) + len(raw)
        rest = text[pos:]
        rest = rest[1:] if rest.startswith("\n") else rest
        if done < len(parts) and parts[done][1]:   # the rest starts inside a code block
            rest = f"{parts[done][1]}\n{rest}"
        return await self._send_now(self.client.get_partial_messageable(int(where)), f"**{persona.name}**\n{rest}")

    async def _open_thread(self, channel: str, message: str, name: str) -> str:
        # the real channel, not get_partial_messageable: discord.py opens a thread only on a message with a guild
        where = self.client.get_channel(int(channel)) or await self.client.fetch_channel(int(channel))
        msg = where.get_partial_message(int(message))
        return str((await msg.create_thread(name=" ".join(name.split())[:100] or "요청")).id)

    async def _archive_thread(self, thread: str) -> bool:
        found = self.client.get_channel(int(thread)) or await self.client.fetch_channel(int(thread))
        if getattr(found, "archived", False):
            return True
        await found.edit(archived=True)
        return True

    async def _reaches(self, channel: str) -> bool | None:
        try:
            found = self.client.get_channel(int(channel)) or await self.client.fetch_channel(int(channel))
        except (self.lib.NotFound, self.lib.Forbidden):   # no such channel, or one the bot is not in
            return False
        except Exception:   # Discord did not answer: nothing is known
            log.warning("could not look up channel %s", channel, exc_info=True)
            return None
        me = getattr(getattr(found, "guild", None), "me", None)
        if me is None:
            return True
        may = found.permissions_for(me)
        thread = getattr(getattr(found, "type", None), "name", "") in THREAD_TYPES
        return may.view_channel and (may.send_messages_in_threads if thread else may.send_messages)

    async def _dm_channel(self, user: str):
        u = self.client.get_user(int(user)) or await self.client.fetch_user(int(user))
        return u.dm_channel or await u.create_dm()

    async def _send_dm(self, user: str, content: str | Card) -> Sent:
        return await self._send(await self._dm_channel(user), content)

    async def _post(self, channel: str, content: str | Card, reply_to: str | None) -> Sent:
        return await self._send(self.client.get_partial_messageable(int(channel)), content, reply_to)

    async def _update(self, channel: str, message: str, card: Card) -> None:
        embed, view = self._draw(card)
        msg = self.client.get_partial_messageable(int(channel)).get_partial_message(int(message))
        await msg.edit(embed=embed, view=view)

    async def _edit_text(self, channel: str, message: str, text: str) -> None:
        msg = self.client.get_partial_messageable(int(channel)).get_partial_message(int(message))
        await msg.edit(content=(chunks(text, MESSAGE_LIMIT) or [text])[0])

    async def _pin(self, channel: str, message: str) -> None:
        await self.client.get_partial_messageable(int(channel)).get_partial_message(int(message)).pin()

    async def _react(self, channel: str, message: str, emoji: str) -> None:
        await self.client.get_partial_messageable(int(channel)).get_partial_message(int(message)).add_reaction(emoji)

    async def _read(self, channel: str, conversation: str, limit: int) -> list[Said]:
        kind, _, ref = conversation.partition(":")
        here = self.client.get_partial_messageable(int(channel))
        found = []
        if kind == "thread":
            if ref.isdigit():   # the message the thread was started from sits in the parent channel
                try:
                    found.append(await self.client.get_partial_messageable(int(ref)).fetch_message(int(channel)))
                except Exception:  # a thread not started from a message (forum post, "create thread")
                    log.debug("no starter message for thread %s", channel, exc_info=True)
            # newest first, so that a long thread keeps its latest messages (after the starter)
            later = [m async for m in here.history(limit=limit - len(found), oldest_first=False)
                     if not found or m.id != found[0].id]
            found += reversed(later)
        elif kind == "reply" and ref.isdigit():
            next_id = int(ref)
            while next_id and len(found) < limit:
                try:
                    m = await here.fetch_message(next_id)
                except Exception:  # deleted or out of reach: the chain ends here
                    break
                found.append(m)
                r = getattr(m, "reference", None)
                next_id = int(r.message_id) if r is not None and getattr(r, "message_id", None) else 0
            found.reverse()
        return [said(m, self.bot_user_id) for m in found[:limit]]

    async def _read_channel(self, channel: str, since: float, limit: int) -> list[Said]:
        after = dt.datetime.fromtimestamp(since, dt.timezone.utc)
        found = [m async for m in self.client.get_partial_messageable(int(channel)).history(
            limit=limit, after=after, oldest_first=False)]   # newest first, so the newest `limit` are kept
        kept = [m for m in found if getattr(getattr(m, "type", None), "name", "default") in USER_MESSAGE_TYPES]
        return [said(m, self.bot_user_id) for m in reversed(kept)]

    # ---------------------------------------------------------------- the Messenger calls (worker threads)

    def incoming(self, message) -> Incoming | None:
        return incoming(message, self.bot_user_id)

    def send_dm(self, user: str, content: str | Card) -> Sent:
        return self._patiently(self._send_dm, user, content)

    def post(self, channel: str, content: str | Card, reply_to: str | None = None) -> Sent:
        if not str(channel).isdigit():
            raise ValueError(f"Discord channels are given by id (digits), not {channel!r}")
        return self._patiently(self._post, channel, content, reply_to)

    def post_as(self, channel: str, persona: Persona, text: str, thread: str | None = None) -> Sent:
        """Post under the staff member's own name and picture, through the channel's webhook (Manage Webhooks);
        without that permission the text goes out as the bot, the name in bold. `channel` is the parent
        channel; `thread` a thread under it."""
        if not str(channel).isdigit():
            raise ValueError(f"Discord channels are given by id (digits), not {channel!r}")
        return self._patiently(self._post_as, str(channel), persona, text, thread)

    def reaches(self, channel: str) -> bool | None:
        if not str(channel).isdigit():
            return False
        try:
            return self._call(self._reaches, channel)
        except concurrent.futures.TimeoutError:
            log.warning("looking up channel %s took too long", channel)
            return None

    def open_thread(self, channel: str, message: str, name: str) -> str | None:
        """A public thread on `message` (Create Public Threads); its id."""
        return self._call(self._open_thread, channel, message, name)

    def archive_thread(self, thread: str) -> bool:
        """Archive a finished thread; best-effort so missing permissions or deleted threads never break a flow."""
        try:
            return bool(self._call(self._archive_thread, thread))
        except Exception:
            log.debug("could not archive thread %s", thread, exc_info=True)
            return False

    def update(self, channel: str, message: str, card: Card) -> None:
        self._patiently(self._update, channel, message, card)

    def edit_text(self, channel: str, message: str, text: str) -> None:
        self._patiently(self._edit_text, channel, message, text)

    def reply_private(self, click: Click, text: str) -> None:
        if isinstance(click.handle, _Reply):
            click.handle.say(text)
        else:   # no interaction to answer (should not happen): tell them by DM instead
            self.send_dm(click.user, text)

    def open_form(self, click: Click, form: Form) -> None:
        click.handle.modal(form)

    def react(self, channel: str, message: str, name: str = "eyes") -> None:
        self._call(self._react, channel, message, EMOJI.get(name, name))

    def pin(self, channel: str, message: str) -> None:
        """Pin a message (the person's 내 할 일 view in their DM, mywork.py)."""
        self._call(self._pin, channel, message)

    def read_conversation(self, channel: str, conversation: str, limit: int = 200) -> list[Said]:
        """Needs the Read Message History permission in that channel."""
        return self._patiently(self._read, channel, conversation, limit)

    def read_channel(self, channel: str, since: float, limit: int = 300) -> list[Said]:
        """The channel's messages after `since` (Read Message History permission; a thread is a channel too)."""
        return self._patiently(self._read_channel, channel, since, limit)

    def download(self, file: FileRef) -> bytes:
        if file.size and file.size > MAX_FILE_BYTES:
            raise ValueError(f"file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
        if not file.url:
            raise ValueError("Discord did not give a download URL for this file")
        return self.fetch(file.url)   # attachment CDN URLs are signed; no token is sent

    def download_to(self, file: FileRef, dest, limit: int) -> None:
        """Stream the file to `dest` (a large recording never sits in memory)."""
        if not file.url:
            raise ValueError("Discord did not give a download URL for this file")
        if self._custom_fetch:
            data = self.fetch(file.url)
            if len(data) > limit:
                raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
            dest.write_bytes(data)
            return
        limits.stream_url(file.url, dest, limit, headers={"User-Agent": USER_AGENT})

    # ---------------------------------------------------------------- interactions (on the loop)

    async def on_interaction(self, interaction, actions) -> None:
        """The one listener for every aljal button and form, also for cards sent before a restart."""
        data = getattr(interaction, "data", None) or {}
        parsed = parse_custom_id(str(data.get("custom_id", "")))
        if not parsed:
            return
        prefix, parts = parsed
        user = str(interaction.user.id)
        if prefix == FORM:
            kind, value, channel, message = (parts + [""] * 4)[:4]
            reply = _Reply(self, interaction)
            sub = Submission(form=kind, user=user, text=form_text(data),
                             meta={"id": value, "channel": channel, "ts": message},
                             accept=reply.defer, reject=reply.say, handle=reply)
            await self._dispatch(actions.on_form, sub, reply)
            return
        if prefix == NO:
            await interaction.response.edit_message(content="취소했어요.", view=None)
            return
        if len(parts) < 2:
            return
        action_id, value = parts[0], parts[1]
        msg = getattr(interaction, "message", None)
        channel, message = str(interaction.channel_id), str(msg.id) if msg else ""
        answered = False
        if prefix == ASK:
            confirm = await asyncio.to_thread(self.confirm_for, action_id, value, user)
            if confirm:
                await interaction.response.send_message(
                    f"**{confirm.title}**\n{confirm.text}", ephemeral=True, suppress_embeds=True,
                    view=self._confirm_view(action_id, value, channel, message, confirm))
                return
            # the record moved on and its card has no such button: the handler says so
        if prefix == YES:
            channel, message = (parts[2:] + ["", ""])[:2]   # the card the prompt was for
            await interaction.response.edit_message(content="처리하고 있어요.", view=None)
            answered = True
        elif action_id not in cards.FORM_ACTIONS:
            await interaction.response.defer()   # a write may take longer than Discord waits
            answered = True
        reply = _Reply(self, interaction, answered=answered)
        click = Click(action_id, value, user, channel, message, handle=reply)
        outcome = await self._dispatch(actions.on_click, click, reply)
        if prefix == YES:
            await interaction.edit_original_response(content=after_confirm(outcome))

    async def _dispatch(self, handler: Callable, arg, reply: _Reply):
        """Run a core handler in the pool; answer the interaction in time even if it waits (lock, busy pool)."""
        timer = threading.Timer(ANSWER_WITHIN, reply.defer)
        timer.daemon = True
        timer.start()

        def work():
            try:
                return handler(arg)
            finally:
                timer.cancel()
                reply.defer()   # no-op when the handler already answered
        try:
            return await asyncio.get_running_loop().run_in_executor(self.pool, work)
        except Exception:
            log.exception("interaction %s failed", getattr(arg, "action_id", None) or getattr(arg, "form", None))
            return "error"


# --------------------------------------------------------------------------- discord.Client

OPEN_CHANNELS = ("이 서버에 들어온 사람은 누구나 볼 수 있는 채널에서 제가 일하고 있어요: {names}\n"
                 "제 답에는 회사 기록이 들어가요. 회사 밖 사람이 서버에 있거나 들어올 수 있으면 채널 편집 → 권한에서 "
                 "비공개 채널로 바꾸고 직원과 저만 넣어 주세요.")


def open_channels(client, ids) -> list:
    """The channels among `ids` that every member of their server can see (@everyone has View Channel)."""
    found = []
    for cid in sorted({str(i) for i in ids if str(i).isdigit()}):
        channel = client.get_channel(int(cid))   # None: not in a server the bot is in
        guild = getattr(channel, "guild", None)
        if guild is not None and channel.permissions_for(guild.default_role).view_channel:
            found.append(channel)
    return found


def configured_channels(bot) -> set[str]:
    """The channels aljal.toml and .env give the bot to post in."""
    ids = {bot.scheduler.config().brief.channel, *bot.settings.receipt_channels, *bot.settings.proactive_channels}
    if bot.secretary.team is not None:
        org = bot.secretary.team.org
        ids |= {org.leads_channel, *(team.channel for team in org.teams.values())}
    return ids - {""}


UNSEEN_CHANNELS = ("설정에 적은 채널을 찾을 수 없거나 제가 글을 쓸 수 없어요. 그 채널에서는 일하지 못해요.\n{settings}\n"
                   f"채널 ID를 다시 복사해 적고 {RESTART} ID가 맞으면 그 채널에 저를 초대하고 채널 보기와 "
                   "메시지 보내기 권한을 주세요.")


def channel_settings(bot) -> list[tuple[str, str]]:
    """(the setting as its file names it, the channel id) for every Discord channel aljal.toml and .env name."""
    platforms = bot.settings.platforms
    brief = bot.scheduler.config().brief.channel if platforms[0] == "discord" else ""   # the first messenger's channel
    found = [("aljal.toml `[brief]`의 `channel`", brief)]
    if bot.secretary.team is not None:
        org = bot.secretary.team.org
        found += [("aljal.toml `[company]`의 `leads_channel`", org.leads_channel),
                  *((f"aljal.toml {team.name} 팀의 `channel`", team.channel) for team in org.teams.values())]
    for name, ids in (("RECEIPT_CHANNELS", bot.settings.receipt_channels),
                      ("PROACTIVE_CHANNELS", bot.settings.proactive_channels)):
        found += [(f".env의 `{name}`", i) for i in sorted(ids)   # every messenger's in one list
                  if len(platforms) == 1 or re.fullmatch(r"\d{17,20}", i)]
    return [(name, i) for name, i in found if i]


def warn_unseen_channels(bot) -> None:
    """DM the admin once for each configured channel the bot cannot find or write in: there it would only be silent."""
    try:
        wrong = []
        for name, i in channel_settings(bot):
            key, reached = f"unseen_channel:{name}:{i}", bot.actions.messenger.reaches(i)
            if reached:
                bot.state.unmark_sent(key)   # lost again later, it is told again
            elif reached is False and not bot.state.was_sent(key):
                wrong.append((name, i))
        if not wrong:
            return
        text = UNSEEN_CHANNELS.format(settings="\n".join(f"- {name}: {i}" for name, i in wrong))
        log.error("%s", text)
        user = bot.people.user_for(bot.settings.git_admin or bot.scheduler.config().approval.approver)
        if user:
            bot.actions.messenger.send_dm(user, text)
            for name, i in wrong:
                bot.state.mark_sent(f"unseen_channel:{name}:{i}")
    except Exception:   # a warning only: the bot works without it
        log.exception("could not check the configured channels")


def warn_open_channels(bot, client) -> None:
    """DM the admin once for each set of configured channels that everyone in the server can read."""
    try:
        channels = open_channels(client, configured_channels(bot))
        if not channels:
            return
        log.warning("everyone in the server can read these channels: %s", ", ".join(str(c.id) for c in channels))
        key = "open_channels:" + ",".join(str(c.id) for c in channels)
        user = bot.people.user_for(bot.settings.git_admin or bot.scheduler.config().approval.approver)
        if user and not bot.state.was_sent(key):
            bot.actions.messenger.send_dm(user, OPEN_CHANNELS.format(names=", ".join(f"<#{c.id}>" for c in channels)))
            bot.state.mark_sent(key)
    except Exception:   # a warning only: the bot works without it
        log.exception("could not check who can read the channels")


def endpoint(settings, web=None):
    """The Discord side of hub.run: the Gateway, so `serve` blocks (client.run) and the webhook server is not used."""
    import discord

    from .hub import Endpoint, StartError

    intents = discord.Intents.default()      # guilds, guild and DM messages, ...
    intents.message_content = True          # privileged: switch on "Message Content Intent" in the portal
    client = discord.Client(intents=intents)
    client.allowed_mentions = allowed_mentions(discord)   # edits and interaction answers too
    messenger = DiscordMessenger(client, discord)    # its own pool: clicks never wait behind agent runs

    def serve(inbox) -> None:
        bot = inbox.bot
        messages = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="aljal-msg")
        messenger.confirm_for = bot.actions.confirm_for
        started = threading.Event()

        def queue(pool, fn, *args) -> bool:
            def run():
                try:
                    fn(*args)
                except Exception:
                    log.exception("a message failed")
            pool.submit(run)
            return True

        @client.event
        async def setup_hook():   # after login, before the Gateway: events can arrive before on_ready does
            messenger.bind(asyncio.get_running_loop(), str(client.user.id))

        @client.event
        async def on_ready():
            messenger.bind(asyncio.get_running_loop(), str(client.user.id))
            if not started.is_set():
                started.set()
                bot.scheduler.start()
                log.info("aljal Discord bot up as %s: records %s, model %s, push %s", client.user,
                         settings.records_dir, settings.model_in_use, settings.git_push)

                def check_channels() -> None:   # off the loop: it may send a DM, and Discord calls block
                    warn_unseen_channels(bot)
                    warn_open_channels(bot, client)
                threading.Thread(target=check_channels, daemon=True, name="aljal-channels").start()
            if bot.dispatcher is not None:   # team mode: recover turns a restart cut off, then run the queue
                # on every on_ready: start does nothing once workers run, and tries again after a failed recovery;
                # off the loop: it may post the "interrupted" notices, and Discord calls block
                threading.Thread(target=bot.dispatcher.start, daemon=True, name="aljal-turn-start").start()

        @client.event
        async def on_message(message):
            msg = messenger.incoming(message)
            if msg is not None:
                inbox.receive(msg, partial(queue, messenger.pool), partial(queue, messages))

        @client.event
        async def on_interaction(interaction):
            await messenger.on_interaction(interaction, bot.actions)

        try:
            client.run(settings.discord_bot_token, log_handler=None)
        except discord.LoginFailure:
            raise StartError("Discord refused DISCORD_BOT_TOKEN. Copy the token from the Developer Portal's "
                             "Bot tab (Reset Token) into deploy/.env, then `docker compose up -d` again "
                             "(docs/discord.md)") from None
        except discord.PrivilegedIntentsRequired:
            raise StartError("turn on Message Content Intent: Developer Portal > the app > Bot > Privileged "
                             "Gateway Intents, then start again (docs/discord.md)") from None

    return Endpoint(messenger, serve)
