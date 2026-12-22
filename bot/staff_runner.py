"""One staff turn, run in that staff member's own context (spec §5, §6).

`StaffRunner.run(turn)` is the Dispatcher's `run`: it builds the member's RunContext (its tools only, other teams'
notes hidden), windows the member's own history of the conversation plus the new message (summarizing what no
longer fits), runs `AgentRunner.loop` with the role's model and effort, stores the new messages, posts the reply
as the member, sends the cards of the records it made, and finishes the turn in the queue.

The new user message holds what system blocks must not (they stay cached): the conversation's original request
when it is no longer in the window, the time, then what was said, one tagged line each.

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
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Callable

from . import agent, team_notes
from .agent import SIDE_EFFECT_FREE, AgentRunner, RunContext
from .dispatcher import MAX_CONSECUTIVE_FAILURES, NOTICES, REPEAT_LIMIT, TURN_COST_DEFAULT, Turn, TurnQueue
from .llm import Usage, serialize, spent
from .repo_tools import fold
from .staff import system_blocks_for, tool_defs_for
from .staff_memory import StaffTurns, summarize, tag, window

if TYPE_CHECKING:
    from .staff import Org, Staff

log = logging.getLogger(__name__)

PIN_HEAD = "[원래 요청] "
HEARD_HEAD = "[그 사이 이 스레드에서 다른 사람·직원이 한 말]"
STATUS_OF_STOP = {"end_turn": "done", "loop": "loop"}   # any other stop: the turn did not finish -> failed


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


def read_web(messages: list[dict]) -> bool:
    """Whether an answer in `messages` ran a server tool (web_search, web_fetch, or the code their filtering runs):
    text from outside the company is in the turn's context."""
    return any(m["role"] == "assistant" and any(
        (b.get("type") if isinstance(b, dict) else getattr(b, "type", None)) == "server_tool_use" for b in m["content"])
        for m in messages)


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
    heard: int | None = None           # thread_lines mark to keep once the message holding them is stored


class StaffRunner:
    def __init__(self, agent: AgentRunner, org: Callable[[], Org], queue: TurnQueue, memory: StaffTurns,
                 post: Callable[[Staff, Turn, str], None], cards: Callable[[RunContext], list[str]],
                 refuse: Callable[[Turn, str], None], *, now: Callable[[], dt.datetime] | None = None):
        self.agent = agent
        self.org = org
        self.queue = queue
        self.memory = memory
        self.post = post
        self.cards = cards
        self.refuse = refuse
        self.now = now or (lambda: self.agent.config().now())
        self.web_reads = team_notes.WebReads(queue.path)   # conversations a member used the web in

    def run(self, turn: Turn) -> None:
        """Run `turn` to the end and finish it in the queue. Never raises: an error fails the turn and the person
        is told."""
        state = _Run()
        status, phase = "failed", "error"
        try:
            self.queue.event(turn.id, "invoke_agent", "start")
            status, phase = self._run(turn, state), "end"
        except Exception as e:
            log.exception("staff turn %s of %s failed", turn.id, turn.staff)
            self._failed(turn, state, agent.failure_text(e) + agent.saved_note(state.ctx))
        cost = _cost(state.usages)
        try:
            self.queue.event(turn.id, "invoke_agent", phase)
        except Exception:
            log.exception("turn %s: could not write its end event", turn.id)
        try:
            self.queue.finish(turn.id, status, cost)
        except Exception:   # the dispatcher marks a turn left running as failed
            log.exception("turn %s: could not finish it", turn.id)
        log.info("staff turn %s of %s: %s cost=%s calls=%d", turn.id, turn.staff, status, cost, len(state.usages))

    # ------------------------------------------------------------------ the turn

    def _run(self, turn: Turn, state: _Run) -> str:
        org = self.org()
        member = org.staff.get(turn.staff)
        if member is None:
            raise LookupError(f"{turn.staff} is not a staff member in aljal.toml")
        state.member = member
        role = member.role
        root = self.agent.settings.records_dir
        now = self.now()
        tools = tool_defs_for(member)
        tags = {"staff": member.handle, "team": member.team.name, "turn": turn.id, "owner": turn.requester,
                "span": "chat"}
        # tags and usages: the L1 calls the cards make after the loop (a reply draft) are metered as this turn
        ctx = RunContext(flow="staff", requester=turn.requester, requester_user=turn.requester_user,
                         channel=turn.channel, thread=turn.thread, today=now.date(), platform="discord",
                         staff=member.handle, team=member.team.name, source=turn.source,
                         allowed=frozenset(d["name"] for d in tools), deny=deny_for(member, org, root),
                         tags=tags, usages=state.usages,
                         web_read=self.web_reads.seen(member.handle, turn.conversation))
        state.ctx = ctx

        said = [said_line(s.kind, s.speaker, s.title, s.text) for s in turn.inputs]
        first_person = next((line for s, line in zip(turn.inputs, said) if s.kind == "person"), None)
        if first_person:
            self.memory.pin(member.handle, turn.conversation, first_person)   # the first one ever is kept
        said = [*self._heard(member, turn, state), *said]
        messages = self._window(member, turn, said, now, tags, state)
        state.sent, state.first_added = messages, len(messages)

        toolbox = self.agent.toolbox(ctx)
        res = self.agent.loop(system=system_blocks_for(member, org, root), tools=tools, messages=messages, ctx=ctx,
                              model=role.model, call=agent.writes_once(self._call(turn, ctx, toolbox, state)),
                              check=self._check(member),
                              deadline=time.monotonic() + self.agent.settings.agent_timeout, tags=tags,
                              output_config={"effort": role.effort}, usages=state.usages,
                              cost_limit=agent.TURN_COST_LIMIT)
        self.queue.mark_answering(turn.id)   # before it is stored or posted: a restart must not answer it again
        self._remember_web(turn, state)   # before the history holding the pages is stored
        self._save(turn, state)
        if res.stop == "failures":   # before anyone is told: a person's answer must end this pause, not precede it
            self.queue.pause(turn.conversation, "failures")
        reply = agent.reply_text(res)
        self.post(member, turn, reply)
        self.memory.said(turn.conversation, member.handle, said_line("staff", member.handle, member.label, reply),
                         web=ctx.web_read)
        self._cards(member, turn, state)
        if res.stop == "failures":
            try:
                self.refuse(turn, NOTICES["failures"].format(n=MAX_CONSECUTIVE_FAILURES))
            except Exception:   # the reply went out and the pause is set; only the notice is lost
                log.exception("turn %s: could not post the failures notice", turn.id)
        return STATUS_OF_STOP.get(res.stop, "failed")

    def _heard(self, member: Staff, turn: Turn, state: _Run) -> list[str]:
        """What others said in this thread since the member's last turn here, under its heading. Web text a colleague
        read comes with its words, so the member counts as having read the web too."""
        lines, state.heard = self.memory.unheard(member.handle, turn.conversation)
        if not lines:
            return []
        if any(web for _, _, web in lines) and not state.ctx.web_read:
            state.ctx.web_read = True
            self.web_reads.mark(member.handle, turn.conversation)
        return [HEARD_HEAD, *(line for _, line, _ in lines)]

    def _window(self, member: Staff, turn: Turn, said: list[str], now: dt.datetime, tags: dict,
                state: _Run) -> list[dict]:
        """The messages to send: the member's history of this conversation (summarized when it does not fit) and the
        new user message as the last row. The original request goes first in it when the window lacks it. When the
        summary call fails or comes back empty, the window goes as it is: the rows that do not fit are left out
        (oldest first) and the stored summary stays as it was."""
        role, conversation = member.role, turn.conversation
        rows = self.memory.messages(member.handle, conversation)
        summary = self.memory.summary(member.handle, conversation)
        # above the summary too: the rows it covers are dropped, and none may be left when the last turn stored none
        next_id = max(rows[-1][0] if rows else 0, summary[0] if summary else 0) + 1
        pinned = self.memory.pinned(member.handle, conversation)

        def fit(new: dict, summary):
            return window(rows + [(next_id, new)], recent_turns=role.recent_turns,
                          max_input_tokens=role.max_input_tokens, summary=summary)

        new = {"role": "user", "content": [_text(time_line(now)), *map(_text, said)]}
        w = fit(new, summary)
        if pinned and not _has_line(w.messages, pinned):   # the new message itself counts: said this turn
            new = {"role": "user", "content": [_text(PIN_HEAD + pinned), *new["content"]]}
            w = fit(new, summary)
        state.new = new
        if w.older:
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
            if not ctx.web_read and read_web(state.sent[state.first_added:]):
                ctx.web_read = True
                self.web_reads.mark(turn.staff, turn.conversation)
            out, is_error = agent.call_tool(toolbox, root, name, raw)
            if ctx.created or ctx.updated:
                self.queue.made(turn.id, ctx.created + ctx.updated)
            self.queue.event(turn.id, "execute_tool", "error" if is_error else "end", label)
            return out, is_error
        return call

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
        self.memory.append(state.member.handle, turn.conversation, turn.id, out)
        for s in turn.inputs:
            if s.kind == "person":   # for the colleagues this thread may call in later
                self.memory.said(turn.conversation, s.speaker, said_line(s.kind, s.speaker, s.title, s.text),
                                 heard=state.member.handle)
        if state.heard is not None:
            self.memory.heard_up_to(state.member.handle, turn.conversation, state.heard)

    def _remember_web(self, turn: Turn, state: _Run) -> None:
        """Mark the conversation when this turn used the web, also when no tool ran after the page (team_notes.py)."""
        ctx = state.ctx
        if ctx is not None and not ctx.web_read and state.sent and read_web(state.sent[state.first_added:]):
            ctx.web_read = True
            self.web_reads.mark(turn.staff, turn.conversation)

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

    def _failed(self, turn: Turn, state: _Run, text: str) -> None:
        """The error path: keep what happened (records it made are in the history and get their cards), tell the
        person. Each step on its own: one failing does not skip the others."""
        try:
            self.queue.mark_answering(turn.id)
        except Exception:
            log.exception("turn %s: could not mark it as answering", turn.id)
        try:
            self._remember_web(turn, state)
        except Exception:
            log.exception("turn %s: could not note its web use", turn.id)
        try:
            self._save(turn, state)
        except Exception:
            log.exception("turn %s: could not store its messages", turn.id)
        try:
            if state.member is not None:
                self.post(state.member, turn, text)
            else:
                self.refuse(turn, text)
        except Exception:
            log.exception("turn %s: could not tell the person it failed", turn.id)
        if state.member is not None:
            self._cards(state.member, turn, state)
