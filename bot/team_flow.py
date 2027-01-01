"""Team mode on Discord: people's text in the leads channel or a team channel becomes a staff turn.

`TeamDesk.route(msg)` runs before the router: a `Route(kind="team")` for a message team mode claims, else None
(today's `classify` flows). `Secretary.on_message` then handles it like any route (dedupe, log, errors), and its
`flow_team` calls `TeamDesk.take`. Claimed are text messages only (no files, no calendar address, not the answer
to a question the bot asked):

- in `[company] leads_channel` or a thread under it: a lead is named (`@Robin`), the thread belongs to a staff
  member, or an owner wrote a top-level text that names no staff and mentions no person (`_unnamed`);
- in a `[[team]] channel` or a thread under one: a lead is named, the thread belongs to a staff member, or an
  owner wrote it without addressing the bot (so `@봇 기억해 ...`, settings, routines and catch-up stay today's).

`@봇 노트 목록` and `@봇 노트 지워: ...` (team_notes.py) are never claimed, not even in a staff member's thread: that is
where a lead says its notes are full.

Everything else (files, DMs, other channels) goes to today's flows, so receipts and invoices keep their L1
pipeline and cards. An owner's file where their text would be claimed needs no mention of the bot either
(`takes_file`); its text does not reach the lead, which the bot says unless it was a recorded receipt's caption
(`tell_file`). A `message.txt`, which Discord's client makes of a paste over 2,000 characters, is an owner's text here
and not a file, unless it reads like a transcript (`unpasted`). Typed words beside it are the order, and the paste then
counts as outside text.

A message that is nothing but a stop word (`멈춰`, `멈춰 줘`, `멈춰 주세요`, `멈춤`, staff mentions before it and punctuation after
it allowed) starts no turn: from an owner, code ends what waits and runs in the job of the thread it is written in
(`Collab.stop`), and where no job can be told it says to write it in the job's thread. It is claimed there also
when nobody is named, and also when it is addressed to the bot.

What someone who is no owner writes in a team's channel and no other flow takes is claimed last (`turns_away`), only
for that one notice.

`take` turns a claimed message into a person turn for the dispatcher (bot/dispatcher.py): only people in
`[company] owners` give work (others are told once per conversation); the turn goes to the lead named first, else
the lead of a member named, else the lead a person reaches in this thread (a work, request or decision thread,
bot/collab.py), else the thread's staff member, else the channel's team lead, else (leads channel, nobody named) the lead
of the first team that is on, Secretary as shipped, who is told to pass other teams' work on; a top-level message is a
conversation of its own, answered in the channel; a thread is opened on it (`open_work`) once it is work: a member or
several leads are named, or the turn hands something on, writes a draft or reads outside text. The next message
in the channel is given what was just said there (staff_runner.py `_earlier`). A member named has the message kept word for word for them; one
whose team is off gets a notice. Leads and members of other teams named beside the lead who takes it are noted in
its input, and each other lead named leaves one line saying who owns the work. A message naming two or more leads
that asks them to talk it over (의논, 논의, 협의, 상의, 토론, discuss) opens a discussion instead (bot/discussion.py),
with the first named as chair and the members named whose lead takes part. The staff member answers in the thread
under its own name (`post`, a webhook persona post), every record id in it followed by the record's status now;
notices about the turn (budget, caps, a restart) are bot posts that start with the requester's mention (`refuse`).
"""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import replace
from typing import TYPE_CHECKING

from . import team_notes, textguard, transcripts
from .calendars import address_in
from .config import RESTART
from .dev_start import COMMAND
from .discussion import MAX_DISCUSS_GUESTS, MAX_DISCUSS_LEADS, Back, asks_discussion
from .dispatcher import REPLY, Said, Turn, asked_message
from .limits import BoundedCache
from .messenger import Incoming, Sent
from .router import Route, code_command

if TYPE_CHECKING:
    from .collab import Collab
    from .dispatcher import Dispatcher, TurnQueue
    from .main import Secretary
    from .staff import Org, Staff, Team

log = logging.getLogger(__name__)

OWNERS_ONLY = "팀장에게 일을 맡길 수 있는 사람은 aljal.toml `[company] owners`에 적힌 사람이에요."
OFF_TEAM = "{name} 님의 {team} 팀은 지금 꺼져 있어서 일을 맡길 수 없어요. aljal.toml에서 켜고 " + RESTART
OWNER_LINE = "주관: {name}({team}). {other} 몫은 요청이 오면 맡습니다"
OTHERS_NAMED = ("함께 부른 다른 팀: {who}. 이 일의 주관은 당신이에요. 다른 팀 몫은 ask_team으로 맡기고, 사람에게는 당신이 "
                "알려 주세요.")
LEFT_OUT = ("{who} 님은 협의에 부르지 않았어요. 협의에는 팀장 {leads}명까지, 팀원은 그 팀 팀장이 함께일 때 {guests}명까지 "
            "들어가요.")
NOT_OPENED = ("협의 스레드를 열지 못해서 시작하지 못했어요. aljal.toml의 leads_channel 채널 ID와 봇의 채널 권한을 확인해 주세요. "
              "ID를 고쳤으면 " + RESTART)
CHANGED = "aljal.toml의 팀 설정이 바뀌었는데 저는 아직 예전 설정으로 일하고 있어요. " + RESTART
UNNAMED = ("팀장 회의실에 아무도 부르지 않고 쓴 말이라 당신이 받았어요. 당신 팀의 일이나 인사, 질문이면 직접 답하고, 다른 팀의 일이면 "
           "ask_team으로 그 팀 팀장에게 요청한 뒤 누구에게 맡겼는지 알려 주세요. 어느 팀 일인지 모르겠으면 한 번만 물어보세요.")
FILES_NOT_PASSED = "파일과 함께 쓴 글은 팀장에게 전하지 않았어요. 팀장에게 맡길 일이면 파일 없이 글만 다시 보내 주세요."
STOPPED = "이 일의 남은 작업을 멈췄어요."
STILL_RUNNING = " 지금 쓰고 있던 답은 올라올 수 있지만, 거기서 이어지는 일은 없어요."
NOTHING_TO_STOP = "이 일에는 멈출 작업이 없어요."
STOP_WHERE = "어느 일인지 알 수 없어요. 멈출 일의 스레드에 '멈춰'라고 적어 주세요."
# the whole message: mentions (checked to be staff), the word, punctuation
_STOP = re.compile(r"((?:@[^\s@]+(?:\s*(?:님|씨)(?![가-힣]))?[\s,:]*)*)(?:멈춰(?:\s?(?:줘|주세요))?|멈춤)[\s.,!?~…。！？]*")
MAX_PASTE = 20_000   # characters of a message Discord's client made a file of that still count as a message
THREAD_NAME = 40   # characters of the message that name its thread
TOLD = 2000        # (person, conversation) pairs remembered as already told they cannot give work


def _thread_name(text: str, limit: int = THREAD_NAME) -> str:
    """Collapse whitespace and trim `text` at a word boundary when longer than `limit`."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    if (space := cut.rfind(" ")) >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,.·")


def parent_of(conversation: str | None) -> str | None:
    """The parent channel of a thread (Discord's conversation `thread:<parent id>`), else None."""
    kind, _, parent = (conversation or "").partition(":")
    return (parent or None) if kind == "thread" else None


class ChangedTeams:
    """aljal.toml's teams are read at the start only. A message no flow takes, which the staff would take after a
    restart with the file as it is now, gets one line per channel in place of silence."""

    def __init__(self, sec: Secretary):
        self.sec = sec
        self._path = sec.store.root / "aljal.toml"
        self._read = self._stamp()              # the file `_desk` was read from; the start's needs none
        self._desk: TeamDesk | None = None
        self._told: BoundedCache = BoundedCache(TOLD)
        self._lock = threading.Lock()

    def _stamp(self) -> tuple:
        try:
            st = self._path.stat()
        except OSError:
            return ()
        return st.st_mtime_ns, st.st_size

    def tell(self, msg: Incoming) -> bool:
        if not (msg.text.strip() or msg.files) or parent_of(msg.conversation):   # whose a thread is, `queue` knows
            return False
        if self.sec.team is not None and self.sec.team.hears(msg):   # a file no flow reads, where the staff already are
            return False
        with self._lock:
            if (stamp := self._stamp()) != self._read:
                from .staff import load_org     # loads scripts/: team mode only
                org = load_org(self._path.parent)[0]   # None: no team is on, or an error (config.py org shows it)
                self._read, self._desk = stamp, TeamDesk(self.sec, org, None, None) if org else None
            if self._desk is None or not self._desk.hears(msg):
                return False
            first = msg.channel not in self._told
            self._told[msg.channel] = True
        if first:
            self.sec.say(Route.of(msg, "team"), CHANGED)
        return True


class TeamDesk:
    def __init__(self, sec: Secretary, org: Org, dispatcher: Dispatcher, queue: TurnQueue):
        self.sec = sec
        self.org = org
        self.dispatcher = dispatcher
        self.queue = queue
        self.collab: Collab | None = None   # hand-offs and work threads; main.py wires it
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

    def hears(self, msg: Incoming) -> bool:
        """Whether an owner wrote it where their text is a staff turn, whatever else is in it. A forward has no text
        that could name a lead: anywhere in the leads channel counts."""
        return not msg.is_dm and self._is_owner(msg.user) and (self._for_staff(msg) or (
            msg.forwarded and not msg.files
            and self.org.leads_channel in (msg.channel, parent_of(msg.conversation))))

    def takes_file(self, msg: Incoming) -> bool:
        """Whether an owner's file is for the bot although nobody mentioned it: it lies where their text would be a
        staff turn (a stop word is not one: `claims` took it)."""
        return bool(msg.files) and self.hears(msg)

    def unpasted(self, msg: Incoming) -> Incoming:
        """An owner's message that Discord's client made a file of (`FileRef.pasted`), where it is then for the staff:
        the file's text is the message, or its `paste` when something was typed beside it (the typed words alone say
        what to do and who does it). The file stays one (a transcript) anywhere else, past MAX_PASTE, and when it
        reads like a transcript or minutes are asked for. Downloads it."""
        if msg.is_dm or len(msg.files) != 1 or not msg.files[0].pasted or not self._is_owner(msg.user):
            return msg
        here = (msg.channel, parent_of(msg.conversation))
        if (self.org.leads_channel not in here and self.org.team_of(*here) is None) or self.claims(msg):
            return msg
        if (msg.files[0].size or 0) > MAX_PASTE * 4 or transcripts.asks_minutes(msg.text):   # 4: the longest character
            return msg
        try:
            text = (self.sec.read_text(msg.files[0]) or "").strip()
        except (OSError, ValueError, PermissionError):   # the file's own flow tries again and tells the person
            log.warning("could not download message %s", msg.id, exc_info=True)
            return msg
        if not text or len(text) > MAX_PASTE or transcripts.is_talk(text) or address_in(text):
            return msg
        typed = msg.text.strip()
        whole = replace(msg, text=typed or text, paste=text if typed else "", files=[])
        return whole if self.claims(whole) else msg

    def turns_away(self, msg: Incoming) -> bool:
        """Whether someone who is no owner wrote in a team's channel what no other flow takes."""
        parent = parent_of(msg.conversation)
        return (bool(msg.text.strip() or msg.files) and not msg.is_dm   # neither: a sticker
                and self.org.leads_channel not in (msg.channel, parent) and not address_in(msg.text)
                and self.org.team_of(msg.channel, parent) is not None and not self._is_owner(msg.user))

    def tell_file(self, route: Route) -> None:
        """After its flow: what was written with such a file did not reach the lead. Not said beside a recorded receipt
        or the like, whose words were its caption, unless they name staff."""
        text = route.text
        named = self.org.leads_in(text) or self.org.members_in(text) or self.org.off_in(text)
        talk = route.kind in ("transcript", "audio")
        if talk and not named and transcripts.only_minutes(text):   # what they asked for is what was done
            return
        if route.files and text.strip() and (named or not route.made or talk):
            self.sec.say(route, FILES_NOT_PASSED)

    def claims(self, msg: Incoming) -> bool:
        """Whether the message is for the staff. No side effects: nobody is told anything here."""
        if msg.is_dm or not msg.text.strip() or address_in(msg.text):
            return False
        if msg.files and not (self.stop_word(msg.text) and self._is_owner(msg.user)):   # a stop counts with a picture
            return False
        if self.sec.questions.waiting(msg.channel, msg.in_thread, msg.user) and not self._is_order(msg.text):
            return False   # the answer to the bot's question
        return self._for_staff(msg)

    def _is_order(self, text: str) -> bool:
        """Whether the text can be no answer to the bot's question: a stop word, or it names staff (not `@aljal`,
        who asked). Nothing but handles and card numbers is an answer when a person has the same name."""
        named = [*self.org.leads_in(text), *self.org.members_in(text), *self.org.off_in(text)]
        if not re.sub(r"@\S+|[\d\s,.]", "", text):
            named = [s for s in named if self.sec.people.by_handle(s.name.casefold()) is None]
        return self.stop_word(text) or any(s.name.casefold() != "aljal" for s in named)

    def _for_staff(self, msg: Incoming) -> bool:
        if msg.addressed and (team_notes.command(msg.text) or code_command(msg.text)):
            return False   # code only, for a person: memory, routines, `놓친 거`, ... also inside a staff thread
        parent = parent_of(msg.conversation)
        in_leads = bool(self.org.leads_channel) and self.org.leads_channel in (msg.channel, parent)
        if not in_leads and self.org.team_of(msg.channel, parent) is None:
            return False
        if self.stop_word(msg.text) and self._is_owner(msg.user):
            return True
        if self.org.leads_in(msg.text) or (parent is not None and self._thread_staff(msg.channel) is not None):
            return True
        if msg.addressed or not self._is_owner(msg.user):
            return False
        # in the leads channel a member's name is claimed too: their lead takes it, or they are told it is off
        return not in_leads or bool(self.org.members_in(msg.text) or self.org.off_in(msg.text)) or self._unnamed(msg)

    def _unnamed(self, msg: Incoming) -> bool:
        """Whether an owner's text in the leads channel is for whoever takes what names nobody. Not in a thread people
        opened there, not with a file, and not when it is said to a person."""
        return parent_of(msg.conversation) is None and bool(msg.text.strip()) and not msg.files and not msg.mentions

    def stop_word(self, text: str) -> bool:
        """Whether the whole message asks to stop; a sentence that only holds the word is ordinary work."""
        m = _STOP.fullmatch(text.strip())
        return bool(m) and all(self.org.leads_in(t) or self.org.members_in(t) or self.org.off_in(t)
                               for t in re.findall(r"@[^\s@,:]+", m[1]))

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
        if self.stop_word(route.text):
            self._stop(route, person.handle, parent)
            return
        if self.sec.actions.dev and (m := COMMAND.fullmatch(route.text.strip())):   # code only, no turn
            why, _ = self.sec.actions.dev.offer(m[1], route.user)
            if why:
                self.sec.say(route, why)
            return
        named, leads = self.org.members_in(route.text), self.org.leads_in(route.text)
        off = self.org.off_in(route.text)
        for staff in off:
            self.sec.say(route, OFF_TEAM.format(name=staff.name, team=staff.team))
        if off and not (named or leads):
            return
        member = self._target(route, parent)
        if member is None:
            log.warning("no staff member for message %s in %s", route.id, route.channel)
            return
        if parent:   # a message in the thread: the thread is the conversation
            channel, thread, conversation = parent, route.channel, route.channel
        else:
            channel, thread, conversation = route.channel, None, route.id
            if self._is_work(named, leads):
                thread = self._open_thread(route)
                conversation = thread or f"{REPLY}{route.id}"
        work = self.collab.job_of(conversation) if self.collab else ""
        job = self.queue.job_of(conversation) or work or conversation
        line = self.sec._handles("\n\n".join(filter(None, (route.text, route.paste))))
        if self.collab:   # before this message's work starts: what a dropped project held is not revived by it
            self.collab.sweep(job)
        if self._asks_discussion(route, member, leads, job):   # code opens it: none of what follows applies
            self._discuss(route, person.handle, leads, named, job, line, Back(conversation, channel, thread))
            return
        for named_member in named:   # before the turn is queued: its end hands the words over if the lead did not
            if self.collab:
                self.collab.keep_words(job, named_member.handle, line, speaker=person.handle, message=route.id)
        inputs = [Said(person.handle, "person", "사람", line, route.id, route.time, web=bool(route.paste))]
        if not (named or leads or parent) and route.channel == self.org.leads_channel:
            inputs.append(Said("@봇", "code", "안내", UNNAMED, at=route.time))
        other_leads = [s for s in leads if s != member]
        if others := [*other_leads, *(m for m in named if m.team != member.team)]:
            who = ", ".join(f"{s.name}({s.team.name}팀)" for s in others)
            inputs.append(Said("@봇", "code", "안내", OTHERS_NAMED.format(who=who), at=route.time))
        if self.collab:   # before the turn is queued: what that turn asks of the person is not answered by this
            self.collab.person_answered(job, person.handle)
        self.dispatcher.submit(Turn(
            id="", staff=member.handle, team=member.team.name, conversation=conversation, channel=channel,
            thread=thread, source="person", requester=person.handle, requester_user=route.user,
            inputs=inputs, job=job,
            memory="" if job == conversation else job))   # in another thread of the job: the job's history
        self.sec._react(route)   # after it is in the queue: a 👀 means the request survives a restart
        for other in other_leads:
            try:
                self.post_to(other, channel, thread, OWNER_LINE.format(
                    name=member.name, team=member.team.name, other=other.team.name))
            except Exception:   # the work is queued all the same
                log.warning("could not post %s's line in %s", other.handle, channel, exc_info=True)

    def _stop(self, route: Route, person: str, parent: str | None) -> None:
        """The stop word: code only, no turn."""
        conversation = route.channel if parent else route.conversation
        job = ""
        if self.collab and conversation:
            job = (self.queue.job_of(conversation) or self.collab.job_of(conversation)
                   or (conversation if self.queue.first_in(conversation) else ""))
        if not job:
            self.sec.say(route, STOP_WHERE)
            return
        stopped, running = self.collab.stop(job)
        if not stopped:
            self.sec.say(route, NOTHING_TO_STOP)
            return
        self.collab.person_answered(job, person)
        self.collab.person_answered(job, kind="cap")
        self.sec.say(route, STOPPED + (STILL_RUNNING if running else ""))
        self.collab.settle()   # closes the work lines of what was dropped

    def _asks_discussion(self, route: Route, chair: Staff, leads: list, job: str) -> bool:
        """Whether the message asks two or more leads to talk something over. Not while a discussion of the job is
        open (the message then goes to a lead as usual), nor when the first named cannot conclude one."""
        return (self.collab is not None and len(leads) > 1 and asks_discussion(route.text)
                and "conclude" in chair.tools and not self.collab.discussions.unfinished(job))

    def _discuss(self, route: Route, person: str, leads: list, named: list, job: str, line: str, back: Back) -> None:
        chair, *rest = leads
        others = rest[:MAX_DISCUSS_LEADS - 1]
        teams = {s.team.name for s in (chair, *others)}
        guests = [m for m in named if m.team.name in teams][:MAX_DISCUSS_GUESTS]
        if out := [s.name for s in (*rest[MAX_DISCUSS_LEADS - 1:], *named) if s not in guests]:
            self.sec.say(route, LEFT_OUT.format(who=", ".join(out), leads=MAX_DISCUSS_LEADS,
                                                guests=MAX_DISCUSS_GUESTS))
        self.queue.person_said(job)   # as for any message of a person: the turn count restarts and a pause ends
        self.collab.person_answered(job, person)
        try:
            self.collab.discussions.open_discussion(job, chair, others, guests, line, "", back, None, "", person,
                                                    route.user, web=bool(route.paste))
        except Exception:
            log.exception("message %s: could not open a discussion", route.id)
            self.sec.say(route, NOT_OPENED)
            return
        self.sec._react(route)   # after it is kept, as for a turn
        self.collab.settle()     # queues the chair's turn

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
        """The first lead named, else the lead of the first member named, else the staff member the thread belongs
        to, else the channel's team lead, else (the leads channel) the first team's."""
        if leads := self.org.leads_in(route.text):
            return leads[0]
        if named := self.org.members_in(route.text):
            return self.org.staff[named[0].team.lead]
        if parent and (owner := self._thread_staff(route.channel)) and owner in self.org.staff:
            return self.org.staff[owner]
        team = self.org.team_of(route.channel, parent) or next(iter(self.org.teams.values()), None)
        return self.org.staff.get(team.lead) if team else None

    def _thread_staff(self, conversation: str) -> str | None:
        """Who a person writing in this thread reaches: the lead at work on a job there, whose request or decision it
        is, or who chairs the discussion in it; else the staff member of its first turn; else the chair of the
        discussion asked for here."""
        if self.collab is None:
            return self.queue.owner_of(conversation)
        return (self.collab.lead_of(conversation) or self.queue.owner_of(conversation)
                or self.collab.discussions.chair_for_back(conversation))

    def _open_thread(self, route: Route) -> str | None:
        return self._thread_on(route.channel, route.id, _thread_name(route.text))

    def _is_work(self, named: list, leads: list) -> bool:
        """Whether a message is work for more than the lead who takes it, before anybody has read it."""
        return bool(named) or len(leads) > 1

    def open_work(self, turn: Turn) -> None:
        """A thread for a turn that answers in the channel, before its first hand-off or its answer is posted. Where
        none can be opened the work goes on in the channel."""
        if turn.thread is not None or not turn.conversation.isdigit():   # not a message's id
            return
        first = next((s.text for s in turn.inputs if s.kind == "person"), "")
        if thread := self._thread_on(turn.channel, turn.conversation, _thread_name(first)):
            self.queue.set_thread(turn.conversation, thread)
            turn.thread = thread

    def _thread_on(self, channel: str, message: str, name: str) -> str | None:
        try:
            return self.sec.messenger.open_thread(channel, message, name)
        except Exception:  # Create Public Threads missing: the work goes on in replies to the message
            log.warning("could not open a thread on message %s in %s; replying instead", message, channel,
                        exc_info=True)
            return None

    def archive_thread(self, thread: str | None) -> None:
        """Best-effort archive of a finished side-thread."""
        if not thread:
            return
        try:
            self.sec.messenger.archive_thread(thread)
        except Exception:
            log.debug("could not archive thread %s", thread, exc_info=True)

    def work_thread(self, job: str, team: Team, *, title: str = "") -> tuple[str, str | None]:
        """(channel, thread) where `team` works on `job`: the job's own thread when it is in the team's channel and
        this team's, else a line in the team channel with a thread on it (the channel itself without Create Public
        Threads)."""
        if got := self.collab.thread_of(job, team.name):
            return got
        root = self.queue.first_in(job)
        if root and root.thread and root.channel == team.channel and root.team == team.name:
            thread = root.thread
        else:
            name = _thread_name(title) or team.name
            sent = self.post_to(self.org.staff[team.lead], team.channel, None, f"팀 작업: {name}")
            thread = self._thread_on(team.channel, sent.message, name)
        self.collab.set_thread(job, team.name, team.channel, thread)
        return team.channel, thread

    def leads_line(self, member: Staff, text: str, *, thread: str = "") -> str | None:
        """`text` as a line of `member` in the leads channel; with `thread` (its name), a thread on it."""
        sent = self.post_to(member, self.org.leads_channel, None, text)
        return self._thread_on(self.org.leads_channel, sent.message, _thread_name(thread)) if thread else None

    def mention(self, handle: str) -> str:
        """A person as the messenger pings them, else the handle."""
        user = self.sec.people.user_for(handle)
        return self.sec.messenger.mention(user) if user else handle

    def named(self, text: str) -> str:
        """`text` with each staff member's handle written as their name, for a person to read. Records, memory and
        routing keep the handle."""
        names = {s.handle.casefold(): s.name for s in (*self.org.staff.values(), *self.org.off_staff)}
        if not names:
            return text
        handles = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
        return re.sub(rf"(?<![A-Za-z0-9_.@-])(?:{handles})(?![A-Za-z0-9_-]|\.[A-Za-z0-9_])",
                      lambda m: names[m[0].casefold()], text, flags=re.I)

    def has_left(self, handle: str) -> bool:
        """Whether INV-PEOPLE marks this person as gone (`퇴사`): `Org.owners` is as aljal.toml was at the start."""
        person = self.sec.people.by_handle(handle)
        return person is not None and person.left(self.sec.people.today)

    def reader(self, handle: str, team: str = "") -> str:
        """Who is told what is meant for `handle`: they, or once they have left `team`'s sponsor, else another
        current owner."""
        if not self.has_left(handle):
            return handle
        sponsor = [self.org.teams[team].sponsor] if team in self.org.teams else []
        return next((h for h in (*sponsor, *self.org.owners) if not self.has_left(h)), handle)

    def dm(self, handle: str, text: str) -> None:
        """A direct message to a person, with staff names and each record id's status as in a staff post."""
        if user := self.sec.people.user_for(handle):
            self.sec.messenger.send_dm(user, self.shown(text))
        else:
            log.warning("no messenger account for %s: no DM sent", handle)

    # ------------------------------------------------------------------ what the dispatcher and runner call

    def post(self, member: Staff, turn: Turn, text: str) -> None:
        """The staff member's message in the turn's thread, under its own name and picture."""
        self.post_to(member, turn.channel, turn.thread, text)

    def post_to(self, member: Staff, channel: str, thread: str | None, text: str) -> Sent:
        """The one place staff text is posted."""
        return self.sec.messenger.post_as(channel, member.persona, self.shown(text), thread)

    def shown(self, text: str) -> str:
        """Text that may hold what staff said, as a person reads it."""
        return self._with_statuses(self.named(text))

    def _with_statuses(self, text: str) -> str:
        """`text` with every record id followed by the record's status now (없는 기록: no such record), so no wording
        of a staff member passes a record off as approved or done. Where the text already writes that status right
        after the id, with or without parentheses, it is not written twice."""
        def mark(m: re.Match) -> str:
            shown = m[0].rstrip(".")   # an id that ends in a name takes a sentence's full stop with it
            try:
                loaded = self.sec.store.read(shown.rstrip("`").removesuffix(".md"))
                status = (loaded[0].get("status") or "상태 없음") if loaded else "없는 기록"
            except Exception:   # a record broken by hand must not lose the answer
                log.warning("could not read the status of %s", shown, exc_info=True)
                status = "상태 확인 필요"
            already = rf"[ \t]*(?:\([ \t]*{re.escape(status)}[ \t]*\)|{re.escape(status)}(?![A-Za-z0-9_-]))"
            if re.compile(already, re.I).match(m.string, m.end()):
                return m[0]
            return f"{shown} ({status}){m[0][len(shown):]}"
        return self._ids.sub(mark, textguard.visible(text))

    def recovered(self, turn: Turn, ids: list[str]) -> None:
        """The cards of the records a turn had saved when a restart cut it off: their buttons would else never
        arrive."""
        for doc_id in ids:
            if doc_id.startswith("drafts/"):   # saved work, not a record: it has no card of this kind
                continue
            try:
                self.sec.actions.send_card(doc_id)
            except Exception:
                log.exception("turn %s: could not send the card of %s", turn.id, doc_id)

    def refuse(self, turn: Turn, text: str) -> None:
        """A notice about the turn, as the bot, in its thread (or as a reply to the message), mentioning the
        requester."""
        who = self.reader(turn.requester, turn.team)
        user = turn.requester_user if who == turn.requester else self.sec.people.user_for(who)
        self.notice(turn.channel, turn.thread, turn.conversation, user, text)

    def notice(self, channel: str, thread: str | None, conversation: str, user: str | None, text: str) -> None:
        """A line as the bot where a person asked, mentioning them (`user` None: nobody to mention)."""
        reply_to = None if thread else asked_message(conversation)
        text = f"{self.sec.messenger.mention(user)} {text}" if user else text
        self.sec.messenger.post(thread or channel, text, reply_to)
