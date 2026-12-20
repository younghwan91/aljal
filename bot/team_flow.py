"""Team mode on Discord: people's text in the leads channel or a team channel becomes a staff turn.

`TeamDesk.claims(msg)` decides before the router does. It claims only text messages (no files, no calendar
address) in `[company] leads_channel`, a `[[team]] channel`, or a thread under one; in the leads channel only when
a lead is named (`@다온`) or the thread already belongs to a staff member. Everything else (files, DMs, other
channels, the answer to a question the bot asked) goes to today's `classify` flows, so receipts and invoices keep
their L1 pipeline and cards.

`on_message` turns a claimed message into a person turn for the dispatcher (bot/dispatcher.py): only people in
`[company] owners` give work; the turn goes to the lead named first, else the thread's staff member, else the
channel's team lead; a top-level message gets a thread of its own, which is the conversation from then on. The
staff member answers in that thread under its own name (`post`, a webhook persona post); notices about the turn
(budget, caps, a restart) are bot posts that start with the requester's mention (`refuse`).
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .calendars import address_in
from .dispatcher import Said, Turn
from .messenger import Incoming
from .router import Route

if TYPE_CHECKING:
    from .dispatcher import Dispatcher, TurnQueue
    from .main import Secretary
    from .staff import Org, Staff

log = logging.getLogger(__name__)

OWNERS_ONLY = "팀장에게 일을 맡길 수 있는 사람은 aljal.toml `[company] owners`에 적힌 사람이에요."
FAILED = "처리하다가 문제가 생겼어요. 잠시 뒤에 다시 해 주세요."
THREAD_NAME = 40   # characters of the message that name its thread
REPLY = "reply:"   # the conversation of a message no thread could be opened on: reply:<message id>


def parent_of(msg: Incoming) -> str | None:
    """The parent channel of the thread the message is in (Discord: conversation `thread:<parent id>`), else None."""
    kind, _, parent = (msg.conversation or "").partition(":")
    return (parent or None) if kind == "thread" else None


class TeamDesk:
    def __init__(self, sec: Secretary, org: Org, dispatcher: Dispatcher, queue: TurnQueue):
        self.sec = sec
        self.org = org
        self.dispatcher = dispatcher
        self.queue = queue

    # ------------------------------------------------------------------ routing

    def claims(self, msg: Incoming) -> bool:
        if msg.is_dm or msg.files or not msg.text.strip() or address_in(msg.text):
            return False
        if self.sec.questions.waiting(msg.channel, msg.in_thread, msg.user):   # the answer to the bot's question
            return False
        parent = parent_of(msg)
        if self.org.leads_channel and self.org.leads_channel in (msg.channel, parent):
            return bool(self.org.leads_in(msg.text)) or (
                parent is not None and self.queue.owner_of(msg.channel) is not None)
        return self.org.team_of(msg.channel, parent) is not None

    def on_message(self, msg: Incoming) -> None:
        route = Route(kind="team", channel=msg.channel, user=msg.user, id=msg.id, thread=msg.thread,
                      reply_to=msg.reply_to, text=msg.text, mentions=list(msg.mentions), time=msg.time,
                      conversation=msg.conversation)
        if not self.sec._first_time(route):   # the Gateway delivered it again
            return
        log.info("team message from %s in %s", msg.user, msg.channel)
        try:
            self._take(msg, route)
        except Exception:  # the person still gets an answer; the details go to the log
            log.exception("team message %s failed", msg.id)
            self.sec.say(route, FAILED)
        finally:
            with self.sec._seen_lock:
                self.sec._progress.pop((route.channel, route.id), None)

    def _take(self, msg: Incoming, route: Route) -> None:
        person = self.sec._who(route)
        if person is None:
            return
        if person.handle not in self.org.owners:   # owners give work (spec §1)
            self.sec.say(route, OWNERS_ONLY)
            return
        parent = parent_of(msg)
        member = self._target(msg, parent)
        if member is None:
            log.warning("no staff member for message %s in %s", msg.id, msg.channel)
            return
        if parent:   # a message in the thread: the thread is the conversation
            channel, thread, conversation = parent, msg.channel, msg.channel
        else:
            channel, thread = msg.channel, self._open_thread(msg)
            conversation = thread or f"{REPLY}{msg.id}"
        self.sec._react(route)
        self.dispatcher.submit(Turn(
            id="", staff=member.handle, team=member.team.name, conversation=conversation, channel=channel,
            thread=thread, source="person", requester=person.handle, requester_user=msg.user,
            inputs=[Said(person.handle, "person", "사람", self.sec._handles(msg.text), msg.id, msg.time)]))

    def _target(self, msg: Incoming, parent: str | None) -> Staff | None:
        """The first lead named, else the staff member the thread belongs to, else the channel's team lead."""
        if leads := self.org.leads_in(msg.text):
            return leads[0]
        if parent and (owner := self.queue.owner_of(msg.channel)) and owner in self.org.staff:
            return self.org.staff[owner]
        team = self.org.team_of(msg.channel, parent)
        return self.org.staff.get(team.lead) if team else None

    def _open_thread(self, msg: Incoming) -> str | None:
        try:
            return self.sec.messenger.open_thread(msg.channel, msg.id, msg.text.strip()[:THREAD_NAME])
        except Exception:  # Create Public Threads missing: the work goes on in replies to the message
            log.warning("could not open a thread on message %s in %s; replying instead", msg.id, msg.channel,
                        exc_info=True)
            return None

    # ------------------------------------------------------------------ what the dispatcher and runner call

    def post(self, member: Staff, turn: Turn, text: str) -> None:
        """The staff member's message in the turn's thread, under its own name and picture."""
        self.sec.messenger.post_as(turn.channel, member.persona, text, turn.thread)

    def refuse(self, turn: Turn, text: str) -> None:
        """A notice about the turn, as the bot, in its thread (or as a reply to the message), mentioning the
        requester."""
        reply_to = turn.conversation[len(REPLY):] if turn.conversation.startswith(REPLY) else None
        self.sec.messenger.post(turn.thread or turn.channel,
                                f"{self.sec.messenger.mention(turn.requester_user)} {text}", reply_to)
