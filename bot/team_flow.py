"""Team mode on Discord: people's text in the leads channel or a team channel becomes a staff turn.

`TeamDesk.route(msg)` runs before the router: a `Route(kind="team")` for a message team mode claims, else None
(today's `classify` flows). `Secretary.on_message` then handles it like any route (dedupe, log, errors), and its
`flow_team` calls `TeamDesk.take`. Claimed are text messages only (no files, no calendar address, not the answer
to a question the bot asked):

- in `[company] leads_channel` or a thread under it: a lead is named (`@Robin`), or the thread belongs to a staff
  member;
- in a `[[team]] channel` or a thread under one: a lead is named, the thread belongs to a staff member, or an
  owner wrote it without addressing the bot (so `@봇 기억해 ...`, settings, routines and catch-up stay today's).

`@봇 노트 목록` and `@봇 노트 지워: ...` (team_notes.py) are never claimed, not even in a staff member's thread: that is
where a lead says its notes are full.

Everything else (files, DMs, other channels) goes to today's flows, so receipts and invoices keep their L1
pipeline and cards.

`take` turns a claimed message into a person turn for the dispatcher (bot/dispatcher.py): only people in
`[company] owners` give work (others are told once per conversation); the turn goes to the lead named first,
else the thread's staff member, else the channel's team lead; a top-level message gets a thread of its own,
which is the conversation from then on. The staff member answers in that thread under its own name (`post`, a
webhook persona post), every record id in it followed by the record's status now; notices about the turn (budget, caps, a restart) are bot posts that start with the
requester's mention (`refuse`).
"""
from __future__ import annotations

import logging
import re
import threading
from typing import TYPE_CHECKING

from . import team_notes, textguard
from .calendars import address_in
from .dispatcher import Said, Turn
from .limits import BoundedCache
from .messenger import Incoming
from .router import Route, code_command

if TYPE_CHECKING:
    from .dispatcher import Dispatcher, TurnQueue
    from .main import Secretary
    from .staff import Org, Staff, Team

log = logging.getLogger(__name__)

OWNERS_ONLY = "팀장에게 일을 맡길 수 있는 사람은 aljal.toml `[company] owners`에 적힌 사람이에요."
LEADS_ONLY = "지금은 팀장에게만 일을 맡길 수 있어요. {name} 님은 {team} 팀원이에요. `@{lead} 하실 말씀`처럼 팀장을 불러 주세요."
THREAD_NAME = 40   # characters of the message that name its thread
REPLY = "reply:"   # the conversation of a message no thread could be opened on: reply:<message id>
TOLD = 2000        # (person, conversation) pairs remembered as already told they cannot give work


def parent_of(conversation: str | None) -> str | None:
    """The parent channel of a thread (Discord's conversation `thread:<parent id>`), else None."""
    kind, _, parent = (conversation or "").partition(":")
    return (parent or None) if kind == "thread" else None


class TeamDesk:
    def __init__(self, sec: Secretary, org: Org, dispatcher: Dispatcher, queue: TurnQueue):
        self.sec = sec
        self.org = org
        self.dispatcher = dispatcher
        self.queue = queue
        self._told: BoundedCache = BoundedCache(TOLD)
        self._told_lock = threading.Lock()
        from .staff import KIT, org_script   # loads scripts/: team mode only
        validate, schemas = org_script.validate, sec.store.root / "schemas"
        ids = validate.id_regex(validate.load_schemas(schemas if schemas.is_dir() else KIT / "schemas"))
        self._ids = re.compile(f"(?:{ids.pattern})(?:\\.md)?`?")   # with what closes it: a file name, a code span

    # ------------------------------------------------------------------ routing

    def route(self, msg: Incoming) -> Route | None:
        """A `team` route when team mode claims the message, else None."""
        return Route.of(msg, "team") if self.claims(msg) else None

    def claims(self, msg: Incoming) -> bool:
        """Whether the message is for the staff. No side effects: nobody is told anything here."""
        if msg.is_dm or msg.files or not msg.text.strip() or address_in(msg.text):
            return False
        if self.sec.questions.waiting(msg.channel, msg.in_thread, msg.user):   # the answer to the bot's question
            return False
        if msg.addressed and (team_notes.command(msg.text) or code_command(msg.text)):
            return False   # code only, for a person: memory, routines, `놓친 거`, ... also inside a staff thread
        parent = parent_of(msg.conversation)
        in_leads = bool(self.org.leads_channel) and self.org.leads_channel in (msg.channel, parent)
        if not in_leads and self.org.team_of(msg.channel, parent) is None:
            return False
        if self.org.leads_in(msg.text) or (parent is not None and self.queue.owner_of(msg.channel) is not None):
            return True
        if msg.addressed or not self._is_owner(msg.user):
            return False
        # in the leads channel a member's name is claimed too, to say who to ask instead of saying nothing
        return not in_leads or bool(self.org.members_in(msg.text))

    def team_here(self, route: Route) -> Team | None:
        """The team whose channel `route` is in, or the channel of the thread it is in."""
        return self.org.team_of(route.channel, parent_of(route.conversation))

    def _is_owner(self, user: str) -> bool:
        person = self.sec.people.by_user(user)
        return person is not None and person.handle in self.org.owners

    # ------------------------------------------------------------------ the flow

    def take(self, route: Route) -> None:
        """Secretary.flow_team: the claimed message as a person turn, or the one notice why not."""
        person = self.sec.people.by_user(route.user)
        if person is None or person.handle not in self.org.owners:   # owners give work (spec §1)
            if self._first_notice(route):
                if person is None:
                    self.sec._who(route)   # today's "님을 아직 몰라요" notice
                else:
                    self.sec.say(route, OWNERS_ONLY)
            return
        parent = parent_of(route.conversation)
        member = self._target(route, parent)
        if member is None and (named := self.org.members_in(route.text)):
            team = named[0].team
            self.sec.say(route, LEADS_ONLY.format(name=named[0].name, team=team.name,
                                                  lead=self.org.staff[team.lead].name))
            return
        if member is None:
            log.warning("no staff member for message %s in %s", route.id, route.channel)
            return
        if parent:   # a message in the thread: the thread is the conversation
            channel, thread, conversation = parent, route.channel, route.channel
        else:
            channel, thread = route.channel, self._open_thread(route)
            conversation = thread or f"{REPLY}{route.id}"
        self.dispatcher.submit(Turn(
            id="", staff=member.handle, team=member.team.name, conversation=conversation, channel=channel,
            thread=thread, source="person", requester=person.handle, requester_user=route.user,
            inputs=[Said(person.handle, "person", "사람", self.sec._handles(route.text), route.id, route.time)]))
        self.sec._react(route)   # after it is in the queue: a 👀 means the request survives a restart

    def _first_notice(self, route: Route) -> bool:
        """True the first time this person is turned away in this conversation (a thread, or a channel's top
        level): a notice on every message would drown the channel."""
        key = (route.user, route.channel)
        with self._told_lock:
            if key in self._told:
                return False
            self._told[key] = True
        return True

    def _target(self, route: Route, parent: str | None) -> Staff | None:
        """The first lead named, else the staff member the thread belongs to, else the channel's team lead."""
        if leads := self.org.leads_in(route.text):
            return leads[0]
        if parent and (owner := self.queue.owner_of(route.channel)) and owner in self.org.staff:
            return self.org.staff[owner]
        team = self.org.team_of(route.channel, parent)
        return self.org.staff.get(team.lead) if team else None

    def _open_thread(self, route: Route) -> str | None:
        try:
            return self.sec.messenger.open_thread(route.channel, route.id, route.text.strip()[:THREAD_NAME])
        except Exception:  # Create Public Threads missing: the work goes on in replies to the message
            log.warning("could not open a thread on message %s in %s; replying instead", route.id, route.channel,
                        exc_info=True)
            return None

    # ------------------------------------------------------------------ what the dispatcher and runner call

    def post(self, member: Staff, turn: Turn, text: str) -> None:
        """The staff member's message in the turn's thread, under its own name and picture. The one place staff text
        is posted."""
        self.sec.messenger.post_as(turn.channel, member.persona, self._with_statuses(text), turn.thread)

    def _with_statuses(self, text: str) -> str:
        """`text` with every record id followed by the record's status now (없는 기록: no such record), so no wording
        of a staff member passes a record off as approved or done."""
        def mark(m: re.Match) -> str:
            shown = m[0].rstrip(".")   # an id that ends in a name takes a sentence's full stop with it
            try:
                loaded = self.sec.store.read(shown.rstrip("`").removesuffix(".md"))
                status = (loaded[0].get("status") or "상태 없음") if loaded else "없는 기록"
            except Exception:   # a record broken by hand must not lose the answer
                log.warning("could not read the status of %s", shown, exc_info=True)
                status = "상태 확인 필요"
            return f"{shown} ({status}){m[0][len(shown):]}"
        return self._ids.sub(mark, textguard.visible(text))

    def recovered(self, turn: Turn, ids: list[str]) -> None:
        """The cards of the records a turn had saved when a restart cut it off: their buttons would else never
        arrive."""
        for doc_id in ids:
            try:
                self.sec.actions.send_card(doc_id)
            except Exception:
                log.exception("turn %s: could not send the card of %s", turn.id, doc_id)

    def refuse(self, turn: Turn, text: str) -> None:
        """A notice about the turn, as the bot, in its thread (or as a reply to the message), mentioning the
        requester."""
        reply_to = turn.conversation[len(REPLY):] if turn.conversation.startswith(REPLY) else None
        self.sec.messenger.post(turn.thread or turn.channel,
                                f"{self.sec.messenger.mention(turn.requester_user)} {text}", reply_to)
