"""One staff turn, run in that staff member's own context (spec §5, §6).

`StaffRunner.run(turn)` is the Dispatcher's `run`: it builds the member's RunContext (its tools only, other teams'
notes hidden), windows the member's own history of the conversation plus the new message (summarizing what no
longer fits), runs `AgentRunner.loop` with the role's model and effort, stores the new messages, posts the reply
as the member, sends the cards of the records it made, and finishes the turn in the queue.

The new user message holds what system blocks must not (they stay cached): the conversation's original request
when it is no longer in the window, the time, then what was said, one tagged line each.

The history is the member's own, under `turn.history`: the conversation, the job's for a lead's turn in another
thread of the job (a work thread), or `web:<job>` for a web turn, which is
given only its assignment and the person's words for the member (no thread lines, pin, memory or notes) and may
fetch a URL from them only when every URL it holds came from a person. A hand-off turn (`assign`) gives its reply to
bot/collab.py instead of pausing the job on failures, and so does every turn on another team's request (the answer). A
lead's reply ends with a line, written here, of what it really handed over or asked another team, and, while the work it
leads is not reported, of its checked work lines (bot/reports.py); what a lead hears
from another team's staff has that team's note lines removed.

A discussion's speaking turn (bot/discussion.py) reads a web history of the speaker as words only and writes the
discussion thread's; its reply loses its team's note lines, is kept for the conclusion, and never pauses the job. When
it cannot be posted the discussion ends.

Caps enforced here, in code: the same tool with the same input REPEAT_LIMIT times ends the turn (`loop`);
a call that takes the turn past agent.TURN_COST_LIMIT ends it;
MAX_CONSECUTIVE_FAILURES failed tool calls in a row of one member (counted across turns in the queue, reset by a
success or a person's message) end the turn and pause the conversation until a person writes. A tool that can
change something is marked in the queue before it runs, and so is the turn before its answer is stored and posted,
so a restart never runs that turn again; a repeat of the
last write that succeeded, with no other write in between, gets the earlier result back without running
(`agent.writes_once`).
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Callable

import anthropic

from . import agent, repo_tools, team_notes
from .agent import SIDE_EFFECT_FREE, AgentRunner, RunContext
from .collab import DECLINE, NEED_INPUT, QUERIES_HEAD, retried
from .collab_tools import CollabTools
from .discussion import KIND as DISCUSS
from .dispatcher import MAX_CONSECUTIVE_FAILURES, NOTICES, REPEAT_LIMIT, TURN_COST_DEFAULT, Turn, TurnQueue
from .limits import BoundedCache
from .llm import ConfigError, Usage, failure_kind, serialize, spent
from .repo_tools import fold
from .staff import system_blocks_for, tool_defs_for
from .staff_memory import StaffTurns, summarize, tag, window

if TYPE_CHECKING:
    from .collab import Collab
    from .staff import Org, Staff

log = logging.getLogger(__name__)

PIN_HEAD = "[원래 요청] "
EARLIER_HEAD = "[이 채널에서 조금 전에 오간 말. 지금 온 말이 이어지는 것이면 참고하고, 아니면 무시]"
EARLIER = dt.timedelta(hours=3)   # how far back, and of how many conversations and lines
EARLIER_CONVERSATIONS, EARLIER_LINES = 6, 10
HEARD_HEAD = "[그 사이 이 스레드에서 다른 사람·직원이 한 말]"
STATUS_OF_STOP = {"end_turn": "done", "loop": "loop"}   # any other stop: the turn did not finish -> failed
# the loop's stop reasons of a failed turn, as dispatcher.STOP_CODES; one not here (the API's next one): other_stop
CODE_OF_STOP = {**{s: s for s in ("cost_limit", "web_limit", "output_limit", "max_turns", "max_tokens", "refusal",
                             "empty")},
                "model_context_window_exceeded": "context_full", "failures": "tool_failures"}
HANDED = "(이번 답에서 일을 넘긴 팀원: {names}. 제 답이 끝나면 시작해요.)"
UNPOSTED = "스레드에 답을 올리지 못해서 DM으로 보내요."
NOT_HANDED = "(이번 답에서 새로 넘긴 일은 없어요.)"
CLAIMED_HANDOFF = re.compile(r"맡겼|맡겨\s*뒀|넘겼|넘겨\s*뒀|요청했|부탁했|물어봤|물어\s*봤|전했|전달했|시켰|보냈")
DISCUSSING = "(협의를 열었어요. 결론은 이 스레드에 올라와요.)"
ASKED = "(이번 답에서 요청한 팀: {teams}. 답은 따로 와요.)"
NOT_ASKED = "({name} 님은 {team}팀이라 아직 전하지 않았어요. @{lead} 님을 불러 주세요.)"
# what may be read as an address: anything after a scheme, or a dotted host (letters of any script as its last
# label, or an IPv4) with whatever port and path follow. Reading too much only turns fetching off. The lookbehinds
# keep a match from starting inside a run an earlier start has read, so a long run costs one pass.
URL = re.compile(r"""
    (?<![a-z0-9+.-]) [a-z0-9+.-]+://[^\s<>]+
    | (?<![\w-]) (?<![\w-]\.)
      (?: (?:[\w-]+\.)+ (?:xn--[a-z0-9-]+|[^\W\d_]{2,}) (?![\w-]) | (?:\d{1,3}\.){3}\d{1,3} )
      (?:[.。．｡:%/?\#\\][^\s<>]*)?   # a dot after the host too: `evil.com./x` is a path, not the end of a sentence
    """, re.I | re.X)
TRAILING = ".,;:!?)]}\"'`"   # punctuation after an address, not part of it
# Korean particles written straight after an address; only after a latin letter, digit, slash or bracket, so the end
# of a Korean path is never taken for one. No alternative is two others in a row (이랑 is 이 + 랑): a run of particles
# would then be read in more ways than one, and a run that does not end the address would take exponential time
PARTICLES = re.compile(r"""(?<=[A-Za-z0-9_/)\]"'`])
    (?:으로|에서|에게|부터|까지|랑|하고|처럼|보다|예요|입니다|인데|을|를|은|는|이|가|에|의|로|와|과|도|만|요|야)+$""",
                       re.X)


def words_only(rows: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    """A web history as a turn without web tools can send it: the text blocks alone, no server tool calls, their
    results or citations. Answers left next to each other become one."""
    out: list[tuple[int, dict]] = []
    for i, m in rows:
        blocks = [_text(b["text"]) for b in m["content"] if b.get("type") == "text" and b.get("text", "").strip()]
        if not blocks:
            continue
        if out and m["role"] == "assistant" == out[-1][1]["role"]:
            out[-1] = (out[-1][0], {"role": "assistant", "content": [*out[-1][1]["content"], *blocks]})
        else:
            out.append((i, {"role": m["role"], "content": blocks}))
    return out


def said_line(kind: str, speaker: str, title: str, text: str) -> str:
    """A person as `[@minji · 사람] …`, a staff member with its title."""
    return tag(speaker.lstrip("@"), "사람" if kind == "person" else title, text)


def time_line(now: dt.datetime) -> str:
    return f"[지금] {now:%Y-%m-%d}({agent.weekday(now.date())[0]}) {now:%H:%M}"


def _text(t: str) -> dict:
    return {"type": "text", "text": t}


def _has_line(messages: list[dict], line: str) -> bool:
    """True when a text block is `line` as said, or as an earlier pinned copy."""
    return any(b.get("type") == "text" and b.get("text") in (line, PIN_HEAD + line)
               for m in messages for b in m["content"])


def _cost(usages: list[Usage]) -> float | None:
    """The turn's cost: every call, summaries included; 0.0 when none was made. When a call has no price: None
    (budgets count it at TURN_COST_DEFAULT), or what the priced calls cost when that is already more."""
    if not usages:
        return 0.0
    costs = [u.cost_usd() for u in usages]
    known = sum(c for c in costs if c is not None)
    return None if None in costs and known <= TURN_COST_DEFAULT else known


def code_of_error(error: Exception) -> str:
    """Why a turn that raised stopped, as one of dispatcher.STOP_CODES."""
    if isinstance(error, agent._TimedOut):
        return "time_limit"
    if isinstance(error, (anthropic.APIError, ConfigError)):
        return f"api_{failure_kind(error)}"
    return "code_error"


def read_web(messages: list[dict]) -> bool:
    """Whether an answer in `messages` ran a server tool (web_search, web_fetch, or the code their filtering runs):
    text from outside the company is in the turn's context."""
    return any(m["role"] == "assistant" and any(
        (b.get("type") if isinstance(b, dict) else getattr(b, "type", None)) == "server_tool_use" for b in m["content"])
        for m in messages)


def urls(texts) -> set[str]:
    return {m[0].lstrip(".+-").rstrip(TRAILING) for t in texts for m in URL.finditer(t)}


def may_fetch(written: list[str], person: list[str]) -> bool:
    """Whether every address in `written` is one a person wrote, as written or without the particle after it."""
    theirs = urls(person)
    return urls(written) <= theirs | {PARTICLES.sub("", u).rstrip(TRAILING) for u in theirs}


def queries_line(messages: list[dict]) -> str:
    """The web searches the answers in `messages` ran, as a line under the reply, so a person sees what left."""
    def get(block, key):
        return block.get(key) if isinstance(block, dict) else getattr(block, key, None)
    found = [str((get(b, "input") or {}).get("query") or "").replace("`", "'")
             for m in messages if m["role"] == "assistant" for b in m["content"]
             if get(b, "type") == "server_tool_use" and get(b, "name") == "web_search"]
    found = [" ".join(q.split()) for q in dict.fromkeys(found) if q.strip()]
    return f"\n\n{QUERIES_HEAD}" + " · ".join(f"`{q}`" for q in found) if found else ""


def deny_for(member: Staff, org: Org, root: Path) -> tuple[str, ...]:
    """The notes folders the member's read tools treat as missing: every other folder under records/teams/, and its
    own when the role reads no team notes. The org holds only the teams that run; a team turned off, renamed or
    removed keeps its folder, so the folders on disk count too."""
    teams_dir = PurePosixPath(team_notes.path(member.team.name)).parent.parent
    try:
        on_disk = sorted(p.name for p in (root / teams_dir).iterdir() if p.is_dir())
    except OSError:
        on_disk = []
    own = fold(member.team.name)
    teams = [name for name in dict.fromkeys([*org.teams, *on_disk]) if fold(name) != own]
    if member.role.team_notes == "none":
        teams.append(member.team.name)
    return tuple(str(teams_dir / name) for name in teams)


class _Paid(list):
    """The Usage of every call a turn makes; `keep` gets what they cost so far after each, so a turn that is cut off
    still counts in the budgets."""

    def __init__(self, keep: Callable[[float], None]):
        super().__init__()
        self.keep = keep

    def append(self, usage: Usage) -> None:
        super().append(usage)
        cost = _cost(self)
        try:
            self.keep(TURN_COST_DEFAULT if cost is None else cost)
        except Exception:   # `finish` writes it again at the end
            log.warning("could not keep what a turn has cost so far", exc_info=True)


@dataclass
class _Run:
    """What one turn has done so far, for the error path."""
    usages: list[Usage] = field(default_factory=list)
    member: Staff | None = None
    ctx: RunContext | None = None
    new: dict | None = None            # the new user message, as stored
    sent: list[dict] | None = None     # the messages given to the loop (it extends the list)
    first_added: int = 0               # index in `sent` of the first message the loop added
    saved: bool = False
    carded: bool = False
    answered: bool = False             # the reply of a hand-off turn was given to the collab
    heard: int | None = None           # thread_lines mark to keep once the message holding them is stored
    unposted: str = ""                 # the reply, when it could not be posted
    stop_reason: str = ""              # why the turn fails (dispatcher.STOP_CODES): the first reason stays


GREP_HIT = re.compile(r"(.+?):\d+:")                                # a line of grep's result: path:line:text
SEARCH_HIT = re.compile(r'^    "path": ("(?:[^"\\]|\\.)*")', re.M)   # a hit's own field; a line break in a value is \n


def names_read(root: Path, name: str, raw, out: str, deny: tuple[str, ...] = ()) -> list[str]:
    """The repo-relative paths of the files whose text a read call that worked returned (`out`), as the tool found
    them, not as the model wrote them. A `search` by SQL gives none: the model chooses what its columns say."""
    if not out or not isinstance(raw, dict):
        return []
    if name == "read_file":
        real = repo_tools.resolve(root, raw.get("path"), deny)
        return [real.relative_to(root.resolve()).as_posix()] if real else []
    if name == "grep":
        found = [m[1] for line in out.split("\n") if (m := GREP_HIT.match(line))]
    elif name == "search" and not raw.get("sql"):
        found = [json.loads(path) for path in SEARCH_HIT.findall(out)]
    else:
        return []
    return list(dict.fromkeys(found))


class StaffRunner:
    def __init__(self, agent: AgentRunner, org: Callable[[], Org], queue: TurnQueue, memory: StaffTurns,
                 post: Callable[[Staff, Turn, str], None], cards: Callable[[RunContext], list[str]],
                 refuse: Callable[[Turn, str], None], *, now: Callable[[], dt.datetime] | None = None,
                 collab: Collab | None = None):
        self.agent = agent
        self.org = org
        self.queue = queue
        self.memory = memory
        self.post = post
        self.cards = cards
        self.refuse = refuse
        self.now = now or (lambda: self.agent.config().now())
        self.outside_reads = team_notes.OutsideReads(queue.path)   # conversations with outside text in them
        # (member, conversation) -> RunContext.bodies: its history shows it records it read turns ago
        self._bodies: BoundedCache = BoundedCache(512)
        self.collab = collab                                # hand-offs; None: nobody hands work over

    def run(self, turn: Turn) -> None:
        """Run `turn` to the end and finish it in the queue. Never raises: an error fails the turn and the person
        is told."""
        state = _Run(usages=_Paid(lambda cost: self.queue.spend(turn.id, cost)))
        status, phase = "failed", "error"
        try:
            self.queue.event(turn.id, "invoke_agent", "start")
            status, phase = self._run(turn, state), "end"
        except Exception as e:
            log.exception("staff turn %s of %s failed", turn.id, turn.staff)
            state.stop_reason = state.stop_reason or code_of_error(e)
            self._failed(turn, state, agent.failure_text(e) + agent.saved_note(state.ctx))
        cost = _cost(state.usages)
        try:
            self.queue.event(turn.id, "invoke_agent", phase)
        except Exception:
            log.exception("turn %s: could not write its end event", turn.id)
        try:
            self.queue.finish(turn.id, status, cost, state.stop_reason if status == "failed" else "")
        except Exception:   # the dispatcher marks a turn left running as failed
            log.exception("turn %s: could not finish it", turn.id)
        log.info("staff turn %s of %s: %s cost=%s calls=%d stop=%s", turn.id, turn.staff, status, cost,
                 len(state.usages), state.stop_reason or "-")

    # ------------------------------------------------------------------ the turn

    def _run(self, turn: Turn, state: _Run) -> str:
        org = self.org()
        member = org.staff.get(turn.staff)
        if member is None:
            state.stop_reason = "staff_gone"
            raise LookupError(f"{turn.staff} is not a staff member in aljal.toml")
        state.member = member
        role = member.role
        root = self.agent.settings.records_dir
        now = self.now()
        tools = tool_defs_for(member, org, web=turn.web_turn)
        tags = {"staff": member.handle, "team": member.team.name, "turn": turn.id, "owner": turn.requester,
                "span": "chat"}
        self._tag_project(turn, tags)
        # tags and usages: the L1 calls the cards make after the loop (a reply draft) are metered as this turn
        ctx = RunContext(flow="staff", requester=turn.requester, requester_user=turn.requester_user,
                         channel=turn.channel, thread=turn.thread, today=now.date(), platform="discord",
                         staff=member.handle, team=member.team.name, source=turn.source,
                         allowed=frozenset(d["name"] for d in tools), deny=deny_for(member, org, root),
                         tags=tags, usages=state.usages, web_turn=turn.web_turn,
                         outside_read=self.outside_reads.seen(member.handle, turn.history), discuss_turn=turn.kind == DISCUSS)
        state.ctx = ctx
        if (known := self._bodies.get((member.handle, turn.history))) is None:
            known = self._bodies[member.handle, turn.history] = ctx.bodies
        ctx.bodies = known
        if turn.recall and self.outside_reads.seen(member.handle, turn.recall):
            self._read_outside(turn, ctx)
        block = ""
        if self.collab is not None:
            ctx.collab = CollabTools(self.collab, member, turn, ctx, self._forwarded(member, turn, ctx))
            if not turn.web_turn:   # a web turn is given no company records
                block, web, ctx.decider = self.collab.projects.context(turn.job_id)
                if web:
                    self._read_outside(turn, ctx)
        if any(s.web for s in turn.inputs):   # a colleague's outside text, or what a person pasted, comes with its words
            self._read_outside(turn, ctx)

        said = [said_line(s.kind, s.speaker, s.title, s.text) for s in turn.inputs]
        first_person = next((line for s, line in zip(turn.inputs, said) if s.kind == "person"), None)
        if first_person and not turn.web_turn:
            self.memory.pin(member.handle, turn.history, first_person)   # the first one ever is kept
        if not turn.web_turn:
            said = [*self._earlier(member, turn), *self._heard(member, turn, state), *said]
        messages = self._window(member, turn, said, now, tags, state, block)
        state.sent, state.first_added = messages, len(messages)
        if turn.web_turn:
            self._url_sources(turn, tools, messages)

        toolbox = self.agent.toolbox(ctx)
        res = self.agent.loop(system=system_blocks_for(member, org, root, web=turn.web_turn), tools=tools,
                              messages=messages, ctx=ctx,
                              model=role.model, call=agent.writes_once(self._call(turn, ctx, toolbox, state)),
                              check=self._check(member),
                              deadline=time.monotonic() + self.agent.settings.agent_timeout, tags=tags,
                              output_config={"effort": role.effort}, usages=state.usages,
                              cost_limit=agent.TURN_COST_LIMIT)
        if res.stop not in STATUS_OF_STOP:
            state.stop_reason = CODE_OF_STOP.get(res.stop, "other_stop")
        self.queue.mark_answering(turn.id)   # before it is stored or posted: a restart must not answer it again
        self._remember_outside(turn, state)   # before the history holding the pages is stored
        self._save(turn, state)
        # an assignment, work on another team's request or a speaking turn: its failure is passed on, the job goes on
        handed = turn.kind in ("assign", DISCUSS) or bool(self.collab and self.collab.request_of(turn))
        if res.stop == "failures":   # before anyone is told: a person's answer must end this pause, not precede it
            if handed:
                self.queue.set_failures(member.handle, 0)   # no person will write to reset it
            else:
                self.queue.pause(turn.job_id, "failures")
        reply = agent.reply_text(res)
        if turn.web_turn:
            reply += queries_line(state.sent[state.first_added:])
        if turn.kind == DISCUSS and self.collab is not None:
            reply = self.collab.scrub(member.team.name, reply)   # it is heard by other teams
        # without the line below: it speaks of this thread
        self._answer(turn, state, reply, ok=res.stop == "end_turn")
        if member.is_lead and self.collab is not None:
            notes = (self._handed(member, org, turn, reply, res.stop), self.collab.reports.progress(member, turn))
            if note := "\n".join(filter(None, notes)):
                reply += "\n\n" + note
        if self.collab is not None and (ctx.outside_read or ctx.drafts):   # goes on with a file: in a thread of its own
            self.collab.desk.open_work(turn)
            ctx.thread = turn.thread
        if turn.kind != DISCUSS:
            try:
                retried(lambda: self.post(member, turn, reply))
            except Exception:
                state.stop_reason, state.unposted = state.stop_reason or "post_failed", reply
                raise
        elif not self._speech(member, turn, reply):
            state.stop_reason = state.stop_reason or "post_failed"
            return "failed"
        self.memory.said(turn.conversation, member.handle, said_line("staff", member.handle, member.label, reply),
                         web=ctx.outside_read, heard=member.team.lead if turn.kind == "assign" else "")
        self._cards(member, turn, state)
        if res.stop == "failures" and not handed:
            try:
                self.refuse(turn, NOTICES["failures"].format(n=MAX_CONSECUTIVE_FAILURES))
            except Exception:   # the reply went out and the pause is set; only the notice is lost
                log.exception("turn %s: could not post the failures notice", turn.id)
        return STATUS_OF_STOP.get(res.stop, "failed")

    def _speech(self, member: Staff, turn: Turn, text: str) -> bool:
        """Post a speaking turn's words. False when the thread cannot be written to: the discussion ends there."""
        try:
            retried(lambda: self.post(member, turn, text))
        except Exception:
            log.warning("turn %s: cannot post in the discussion thread", turn.id, exc_info=True)
            if self.collab is not None:
                self.collab.discussions.unwritable(turn)
            return False
        return True

    def _handed(self, member: Staff, org: Org, turn: Turn, reply: str, stop: str) -> str:
        """The lines under a lead's reply: who this turn really handed work to (code hands over what a person said
        for a member once the turn ends, also with an empty answer) and which teams it asked; which named member of another team it did
        not reach; when the reply names a colleague and nothing was handed over, that nothing was. A discussion's
        speech gets none: it names colleagues and hands nothing over. Nor does a turn a person stopped."""
        if turn.kind == DISCUSS or self.queue.stopped(turn.id):
            return ""
        made = self.collab.made_by(turn.id)
        handed = [h.to_staff for h in made if h.kind == "assign" and h.outcome != "dropped"]
        under = self.collab.request_of(turn)
        declined = under is not None and under.outcome in (DECLINE, NEED_INPUT)   # then code hands nothing over
        if stop in ("end_turn", "empty") and turn.kind in ("ask", "request") and not declined:
            handed += self.collab.named_in(turn, member)
        lines = []
        if names := [org.staff[h].name for h in dict.fromkeys(handed) if h in org.staff]:
            lines.append(HANDED.format(names=", ".join(names)))
        if asked := [org.staff[h.to_staff].team.name for h in made if h.kind == "request" and h.to_staff in org.staff]:
            lines.append(ASKED.format(teams=", ".join(asked)))
        missed = self.collab.not_asked(turn, member) if turn.kind == "ask" else []
        lines += [NOT_ASKED.format(name=m.name, team=m.team.name, lead=org.staff[m.team.lead].name) for m in missed]
        if any(h.kind == DISCUSS for h in made):
            lines.append(DISCUSSING)
        if not lines and org.mentioned(reply, member.handle) and CLAIMED_HANDOFF.search(reply):
            return NOT_HANDED
        return "\n".join(lines)

    def _answer(self, turn: Turn, state: _Run, reply: str, *, ok: bool = False) -> None:
        """A hand-off turn's reply and what it made, for the lead; in a turn on another team's request, the answer
        so far; a speaking turn's words, for the conclusion (`ok`: the turn finished)."""
        if self.collab is None or state.answered:
            return
        if turn.kind == DISCUSS:
            self.collab.discussions.said(turn, reply, bool(state.ctx and state.ctx.outside_read), ok)
            state.answered = True
        if state.answered or not (turn.kind == "assign" or self.collab.request_of(turn)):
            return
        made = [*self.queue.records_of(turn.id), *(state.ctx.drafts if state.ctx else [])]
        self.collab.answered(turn, reply, list(dict.fromkeys(made)), bool(state.ctx and state.ctx.outside_read))
        state.answered = True

    def _forwarded(self, lead: Staff, turn: Turn, ctx: RunContext) -> Callable[[Staff, str, bool], None]:
        """What `forward` posted, for colleagues called into this thread later; the lead has it already."""
        def keep(member: Staff, answer: str, web: bool) -> None:
            if web:
                self._read_outside(turn, ctx)
            self.memory.said(turn.conversation, member.handle,
                             said_line("staff", member.handle, member.label, answer), web=web, heard=lead.handle)
        return keep

    def _read_outside(self, turn: Turn, ctx: RunContext) -> None:
        if not ctx.outside_read:
            ctx.outside_read = True
            self.outside_reads.mark(turn.staff, turn.history)

    def _url_sources(self, turn: Turn, tools: list[dict], messages: list[dict]) -> None:
        """A web turn's web_fetch takes URLs from the user messages only when every one of them is in a person's
        message of the job: a staff member could else write an address carrying records into its assignment."""
        written = [b.get("text", "") for m in messages if m["role"] == "user" for b in m["content"]
                   if b.get("type") == "text"]
        mode = "all" if may_fetch(written, self.queue.person_lines(turn.job_id)) else "none"
        for tool in tools:
            if tool["name"] == "web_fetch":
                tool["url_sources"] = {**tool["url_sources"], "user_input": {"type": mode}}

    def _earlier(self, member: Staff, turn: Turn) -> list[str]:
        """What was just said in the channel, for a message that begins a conversation there: a person goes on talking
        without a thread. What was written after outside text stays in the thread it was written in."""
        if turn.kind != "ask" or turn.source != "person":
            return []
        found = self.queue.before(turn, self.now() - EARLIER, EARLIER_CONVERSATIONS)
        lines = self.memory.last_lines(found, EARLIER_LINES) if found else []
        return [EARLIER_HEAD, *(self._from(member, speaker, line) for speaker, line in lines)] if lines else []

    def _heard(self, member: Staff, turn: Turn, state: _Run) -> list[str]:
        """What others said in this thread since the member's last turn here, under its heading. Outside text a
        colleague read comes with its words, so the member counts as having read it too."""
        lines, state.heard = self.memory.unheard(member.handle, turn.conversation)
        if not lines:
            return []
        if any(web for _, _, web in lines):
            self._read_outside(turn, state.ctx)
        return [HEARD_HEAD, *(self._from(member, speaker, line) for speaker, line, _ in lines)]

    def _from(self, member: Staff, speaker: str, line: str) -> str:
        """A line another team's staff said, without that team's note lines, also when it has been turned off."""
        org = self.org()
        running = org.staff.get(speaker)
        team = running.team.name if running else next((s.team for s in org.off_staff if s.handle == speaker), None)
        if self.collab is None or team is None or team == member.team.name:
            return line
        return self.collab.scrub(team, line)

    def _window(self, member: Staff, turn: Turn, said: list[str], now: dt.datetime, tags: dict,
                state: _Run, block: str = "") -> list[dict]:
        """The messages to send: the member's history of this conversation (summarized when it does not fit) and the
        new user message as the last row. The original request goes first in it when the window lacks it. `block`
        (the job's project, bot/projects.py) is sent in it and left out of what is stored. When the
        summary call fails or comes back empty, the window goes as it is: the rows that do not fit are left out
        (oldest first) and the stored summary stays as it was."""
        role, conversation = member.role, turn.history
        rows = self.memory.messages(member.handle, conversation)
        summary = self.memory.summary(member.handle, conversation)
        # above the summary too: the rows it covers are dropped, and none may be left when the last turn stored none
        next_id = max(rows[-1][0] if rows else 0, summary[0] if summary else 0) + 1
        pinned = self.memory.pinned(member.handle, conversation)
        if turn.recall:   # read beside its own, and left as it is: nothing is summarized away below
            rows = sorted([*words_only(self.memory.messages(member.handle, turn.recall)), *rows], key=lambda r: r[0])
            older = [s[1] for s in (self.memory.summary(member.handle, turn.recall), summary) if s]
            summary = (0, "\n\n".join(older)) if older else None
            next_id = max(next_id, rows[-1][0] + 1 if rows else 0)

        def fit(new: dict, summary):
            return window(rows + [(next_id, new)], recent_turns=role.recent_turns,
                          max_input_tokens=role.max_input_tokens, summary=summary)

        extra = [_text(block)] if block else []
        new = {"role": "user", "content": [*extra, _text(time_line(now)), *map(_text, said)]}
        w = fit(new, summary)
        if pinned and not _has_line(w.messages, pinned):   # the new message itself counts: said this turn
            new = {"role": "user", "content": [_text(PIN_HEAD + pinned), *new["content"]]}
            w = fit(new, summary)
        state.new = {**new, "content": [b for b in new["content"] if b not in extra]}
        if w.older and not turn.recall:
            try:
                text, usage = summarize(self.agent.llm, model=role.summary_model, schema=role.summary_schema,
                                        older=[m for _, m in w.older], previous=summary[1] if summary else "",
                                        tags=tags)
            except Exception as e:   # the turn goes on without the rows that no longer fit
                if spent(e) is not None:
                    state.usages.append(spent(e))
                log.warning("turn %s: summarizing %s's older messages failed; sending the window without a summary "
                            "of them", turn.id, member.handle, exc_info=True)
                return w.messages
            state.usages.append(usage)
            if not text:
                log.warning("turn %s: the summary of %s's older messages is empty or unfinished; sending the window "
                            "without a summary of them", turn.id, member.handle)
                return w.messages
            summary = (max(i for i, _ in w.older), text)
            self.memory.set_summary(member.handle, conversation, *summary)
            w = fit(new, summary)
        return w.messages

    def _call(self, turn: Turn, ctx: RunContext, toolbox: agent.Toolbox,
              state: _Run) -> Callable[[str, object], tuple[str, bool]]:
        root = self.agent.settings.records_dir

        def call(name: str, raw) -> tuple[str, bool]:
            known = name in ctx.allowed
            if known and name not in SIDE_EFFECT_FREE:
                self.queue.mark_side_effect(turn.id)   # before it runs: a restart must not run this turn again
            label = name if known else "unknown"       # never model-made text in an event
            self.queue.event(turn.id, "execute_tool", "start", label)
            # the loop extends `state.sent` in place: what this turn has answered so far, the current answer included
            if read_web(state.sent[state.first_added:]):
                self._read_outside(turn, ctx)
            out, is_error = agent.call_tool(toolbox, root, name, raw)
            if ctx.outside_read:   # also set by call_tool, for a file: kept before the next call can be cut off
                self.outside_reads.mark(turn.staff, turn.history)
            self._tag_project(turn, ctx.tags)   # a hand-off or discussion may just have opened it
            if ctx.created or ctx.updated or ctx.drafts:   # as they are saved: a restart may cut the turn off
                self.queue.made(turn.id, ctx.created + ctx.updated + ctx.drafts, new={*ctx.created, *ctx.drafts})
            if not is_error:
                self._keep_reads(turn, names_read(root, name, raw, out, ctx.deny))
            self.queue.event(turn.id, "execute_tool", "error" if is_error else "end", label)
            return out, is_error
        return call

    def _keep_reads(self, turn: Turn, names: list[str]) -> None:
        """What this turn opened, for the job's report. A clue is never worth the turn: a failure is logged."""
        if not names:
            return
        try:
            self.queue.read(turn.id, names)
        except Exception:
            log.warning("turn %s: could not keep the names of the files it opened", turn.id, exc_info=True)

    def _tag_project(self, turn: Turn, tags: dict) -> None:
        """`prj` in the turn's meter tags, once the job has a project: the calls made from then on carry it. A tag
        is never worth the turn: a failure is logged."""
        if "prj" in tags or self.collab is None:
            return
        try:
            if prj := self.collab.projects.of_job(turn.job_id):
                tags["prj"] = prj
        except Exception:
            log.warning("turn %s: could not tag its calls with the project", turn.id, exc_info=True)

    def _check(self, member: Staff) -> Callable[[str, object, str, bool], str | None]:
        seen: collections.Counter = collections.Counter()

        def check(name: str, raw, out: str, is_error: bool) -> str | None:
            # read each time: a person's message during the turn starts the count again (Dispatcher.submit)
            failures = self.queue.failures(member.handle)
            count = failures + 1 if is_error else 0
            if count != failures:
                self.queue.set_failures(member.handle, count)
                failures = count
            key = agent.call_key(name, raw)
            seen[key] += 1
            if seen[key] >= REPEAT_LIMIT:
                return "loop"
            if failures >= MAX_CONSECUTIVE_FAILURES:
                return "failures"
            return None
        return check

    # ------------------------------------------------------------------ after the loop

    def _save(self, turn: Turn, state: _Run) -> None:
        """The new user message and every message the loop added, as plain blocks, in one transaction. Messages with
        nothing left once serialized (thinking only) are skipped: the API refuses empty content. Tool calls of a last
        assistant message never got results (the loop raised, or the answer was cut off): they are left out, so the
        history stays valid. What people said goes to the thread's lines here too: a turn a restart runs again has
        stored nothing yet, so its colleagues are not told twice."""
        if state.saved or state.new is None:
            return
        state.saved = True
        added = [{"role": m["role"], "content": serialize(m["content"])} for m in (state.sent or [])[state.first_added:]]
        if added and added[-1]["role"] == "assistant":
            added[-1]["content"] = [b for b in added[-1]["content"] if b["type"] != "tool_use"]
        out = [state.new, *(m for m in added if m["content"])]
        self.memory.append(state.member.handle, turn.history, turn.id, out)
        for s in turn.inputs:
            # for the colleagues this thread may call in later; a hand-off's words were said in the job's thread
            if s.kind == "person" and turn.kind not in ("assign", "request", DISCUSS):
                self.memory.said(turn.conversation, s.speaker, said_line(s.kind, s.speaker, s.title, s.text),
                                 heard=state.member.handle, web=s.web)
        if state.heard is not None:
            self.memory.heard_up_to(state.member.handle, turn.conversation, state.heard)

    def _remember_outside(self, turn: Turn, state: _Run) -> None:
        """Mark the conversation when this turn used the web, also when no tool ran after the page (team_notes.py)."""
        if state.ctx is not None and state.sent and read_web(state.sent[state.first_added:]):
            self._read_outside(turn, state.ctx)

    def _cards(self, member: Staff, turn: Turn, state: _Run) -> None:
        """Cards for what the turn made (buttons a person presses); notes about cards that could not go out are posted
        after the reply. A failure here loses only the cards."""
        if state.carded or state.ctx is None:
            return
        state.carded = True
        try:
            notes = self.cards(state.ctx)
            if notes:
                self.post(member, turn, "\n".join(notes))
        except Exception:
            log.exception("turn %s: sending its cards failed", turn.id)

    def _by_dm(self, turn: Turn, text: str) -> None:
        """An answer its thread does not take, to the person. What answers a lead reaches them through the lead."""
        if self.collab is None or turn.kind not in ("ask", "result") or self.collab.request_of(turn):
            return
        where = f" <#{turn.thread}>" if turn.thread else ""
        try:
            desk = self.collab.desk
            desk.dm(desk.reader(turn.requester, turn.team), f"{UNPOSTED}{where}\n\n{text}")
        except Exception:
            log.exception("turn %s: could not DM its answer", turn.id)

    def _failed(self, turn: Turn, state: _Run, text: str) -> None:
        """The error path: keep what happened (records it made are in the history and get their cards), tell the
        person. Each step on its own: one failing does not skip the others."""
        try:
            self.queue.mark_answering(turn.id)
        except Exception:
            log.exception("turn %s: could not mark it as answering", turn.id)
        try:
            self._remember_outside(turn, state)
        except Exception:
            log.exception("turn %s: could not note its outside text", turn.id)
        try:
            self._save(turn, state)
        except Exception:
            log.exception("turn %s: could not store its messages", turn.id)
        if turn.web_turn and state.sent:
            text += queries_line(state.sent[state.first_added:])
        try:
            self._answer(turn, state, text)
        except Exception:
            log.exception("turn %s: could not keep its answer for the lead", turn.id)
        try:
            if state.member is not None and turn.kind == DISCUSS:
                self._speech(state.member, turn, text)
            elif state.member is not None:
                self.post(state.member, turn, text)
            else:
                self.refuse(turn, text)
        except Exception:
            log.exception("turn %s: could not tell the person it failed", turn.id)
            self._by_dm(turn, state.unposted or text)
        else:
            if state.unposted:   # the thread has only the error notice
                self._by_dm(turn, state.unposted)
        if state.member is not None:
            self._cards(state.member, turn, state)
