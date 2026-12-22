"""The lead's tools. For its team: `assign` hands one piece of work to a member, `forward` posts a member's answer.
Between teams: `ask_team` asks another team's lead (or tells them, or asks the sponsor to decide), `decline_request`
turns such a request down.

They only write hand-off rows and post (bot/collab.py queues the turns). Members never have them, and a lead working
on a request cannot ask another team, so work is handed over one level deep. The model here is small: descriptions and
refusals are short, and every refusal says what to do instead.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from . import textguard
from .collab import ASK, DECIDE, DECLINE, FYI, NEED_INPUT, NOT_DONE, WEB_TOOL_NAMES, announcement

if TYPE_CHECKING:
    from .agent import RunContext
    from .collab import Collab, Handoff
    from .dispatcher import Turn
    from .staff import Org, Staff, Team

NAMES = ("assign", "forward", "ask_team", "decline_request")
YES, NO = "예", "아니오"


def team_of(member: Staff, org: Org) -> list[Staff]:
    """The members a lead can hand work to; none for anyone else."""
    if not member.is_lead:
        return []
    return [m for m in org.members(member.team.name) if m.handle != member.handle]


def other_teams(member: Staff, org: Org) -> list[Team]:
    """The running teams a lead can ask; none for anyone else."""
    if not member.is_lead:
        return []
    return [t for t in org.teams.values() if t.name != member.team.name]


def tool_defs(member: Staff, org: Org) -> list[dict]:
    """`assign` and `forward` for a lead whose team has members, `ask_team` and `decline_request` for a lead when
    another team runs; the lists name only those."""
    return [*_team_defs(member, org), *_between_defs(member, org)]


def _between_defs(member: Staff, org: Org) -> list[dict]:
    teams = other_teams(member, org)
    if not teams:
        return []
    who = ", ".join(f"{t.name} = lead {org.staff[t.lead].name}" for t in teams if t.lead in org.staff)

    def text(description: str) -> dict:
        return {"type": "string", "description": description}
    return [
        {"name": "ask_team",
         "description": "Ask another team for work (요청), tell them something (알림), or ask your sponsor to decide "
                        "between teams (결정 필요). A 요청 starts after your turn ends; the answer comes to you later "
                        "as a message, so you do not have it now.",
         "input_schema": {"type": "object", "properties": {
             "team": {"type": "string", "enum": [t.name for t in teams], "description": who},
             "kind": {"type": "string", "enum": [ASK, FYI, DECIDE]},
             "outcome": text("the result you want, one Korean sentence"),
             "request": text("what they need to know and do, in Korean"),
             "due": text("YYYY-MM-DD (optional)")},
             "required": ["team", "kind", "outcome", "request"]}},
        {"name": "decline_request",
         "description": "Only while you work on another team's request: turn it down (거절) or say what you are "
                        "missing (입력 필요).",
         "input_schema": {"type": "object", "properties": {
             "kind": {"type": "string", "enum": [DECLINE, NEED_INPUT]},
             "reason": text("why, or what you need, one Korean sentence")}, "required": ["kind", "reason"]}},
    ]


def _team_defs(member: Staff, org: Org) -> list[dict]:
    others = team_of(member, org)
    if not others:
        return []
    handles = [m.handle for m in others]
    who = ", ".join(f"{m.handle} = {m.name} ({m.role.title})" for m in others)
    pick = {"type": "string", "enum": handles, "description": who}

    def text(description: str) -> dict:
        return {"type": "string", "description": description}
    return [
        {"name": "assign",
         "description": "Hand one piece of work to a member of your team. They start after your turn ends; the "
                        "result comes to you later as a message, so you do not have it now.",
         "input_schema": {"type": "object", "properties": {
             "member": pick,
             "task": text("what to do, one or two Korean sentences"),
             "deliver": text("what to hand back, e.g. a draft under drafts/ or 5 lines"),
             "web": {"type": "string", "enum": [YES, NO],
                     "description": "예 only to research the public web; that work cannot read company records"},
             "materials": text("record ids or file paths to read (optional)"),
             "bounds": text("what not to do, limits (optional)")},
             "required": ["member", "task", "deliver", "web"]}},
        {"name": "forward",
         "description": "Post a member's latest answer in this work here, word for word, under their name. Only when "
                        "it is not already above in this thread.",
         "input_schema": {"type": "object", "properties": {"member": pick}, "required": ["member"]}},
    ]


def _result(text: str, error: bool = False) -> dict:
    out = {"content": [{"type": "text", "text": text}]}
    if error:
        out["is_error"] = True
    return out


def _refuse(text: str) -> dict:
    return _result(text, True)


class CollabTools:
    """One lead turn's `assign`, `forward`, `ask_team` and `decline_request`."""

    NAMES = NAMES

    def __init__(self, collab: Collab, member: Staff, turn: Turn, ctx: RunContext,
                 forwarded: Callable[[Staff, str, bool], None]):
        self.forwarded = forwarded   # (member, answer, web): keeps what `forward` posted in the thread's lines
        self.collab = collab
        self.member = member
        self.turn = turn
        self.ctx = ctx

    def _pick(self, value) -> tuple[Staff | None, dict | None]:
        """The member of the lead's team meant by `value` (a handle or a name), or the refusal."""
        org = self.collab.org()
        others = team_of(self.member, org)
        key = str(value or "").strip().lstrip("@").casefold()

        def meant(handle: str, name: str) -> bool:
            return key in (handle.lstrip("@").casefold(), name.casefold())
        if found := next((m for m in others if meant(m.handle, m.name)), None):
            return found, None
        if other := next((m for m in org.staff.values() if meant(m.handle, m.name) and m != self.member), None):
            lead = org.staff[other.team.lead]
            instead = (f"Call ask_team with team={other.team.name}." if "ask_team" in self.ctx.allowed
                       else f"Tell the person to call @{lead.name} in a message.")
            return None, _refuse(f"{other.name} is in team {other.team.name}, not yours: you cannot give them work. "
                                 f"{instead}")
        if off := next((s for s in org.off_staff if meant(s.handle, s.name)), None):
            return None, _refuse(f"{off.name}'s team {off.team} is turned off, so they cannot work. Tell the person.")
        return None, _refuse(f"no such member. Call again with one of: {', '.join(m.handle for m in others)}")

    def assign(self, args: dict) -> dict:
        member, refused = self._pick(args.get("member"))
        if refused:
            return refused
        task, deliver, materials, bounds = (textguard.visible(str(args.get(k) or "")).strip()
                                            for k in ("task", "deliver", "materials", "bounds"))
        web = str(args.get("web") or "").strip()
        if not task or not deliver or web not in (YES, NO):
            return _refuse("call assign again with member, task, deliver and web (예 or 아니오)")
        if web == YES and not WEB_TOOL_NAMES & set(member.tools):
            return _refuse(f"{member.name} has no web tools. Call assign with web=아니오, or pick another member.")
        job = self.turn.job_id
        earlier = self.collab.current(job, member.handle)
        if any(h.state in ("new", "running") for h in earlier):
            return _refuse(f"{member.name} already has a hand-off from you in this work. Do not assign again: end "
                           "your turn, the result comes to you as a message.")
        if any(h.state == "done" for h in earlier):   # held: a pause, or a colleague still working
            return _refuse(f"{member.name} already finished a hand-off from you in this work and you have not had the "
                           "result yet. Do not assign again: end your turn, it comes to you after this turn.")
        if sum(h.state in ("done", "delivered") and h.outcome != "done" for h in earlier) >= 2:
            return _refuse(f"two hand-offs to {member.name} in this work did not finish. Do not assign them again: "
                           "do it yourself, or tell the person what did not work.")
        browse = web == YES
        channel, thread = self.collab.desk.work_thread(job, member.team, title=task)
        self.collab.desk.post_to(self.member, channel, thread,
                                 announcement(member, task, deliver, materials, bounds, browse))
        self.collab.hand_off(self.turn, member, task=task, deliver=deliver, materials=materials, bounds=bounds,
                             browse=browse, web=self.ctx.web_read)
        return _result(f"queued: {member.name} starts after your turn ends. You do NOT have the result yet; it comes "
                       "to you as a message. Do not guess it and do not assign again: end your turn now with one "
                       "short line to the person.")

    def forward(self, args: dict) -> dict:
        member, refused = self._pick(args.get("member"))
        if refused:
            return refused
        found = self.collab.latest_answer(self.turn.job_id, member.handle)
        if found is not None and found.outcome != "done":
            return _refuse(f"{member.name}'s last hand-off did not finish, so there is no answer to post. Tell the "
                           "person what did not work.")
        if found is None or not found.answer:
            return _refuse(f"{member.name} has not answered in this work yet. If you have not asked them, call "
                           "assign; if you have, end your turn and wait for the result.")
        under = self.collab.request_of(self.turn)   # then this thread is not where the answer goes
        if self._above(found):
            if under:
                return _refuse(f"{member.name}'s answer is already above in this thread, but the team that asked you "
                               "cannot see this thread. Do not call forward: write the content itself in your reply, "
                               "that is the answer they get.")
            return _refuse(f"{member.name}'s answer is already above in this thread, so the person sees it. Do not "
                           "repeat it: say in a line or two what matters, and end your turn.")
        answer = self.collab.scrub(member.team.name, found.answer)
        self.collab.desk.post(member, self.turn, answer)
        self.collab.shown(found.id, self.turn)
        self.forwarded(member, answer, found.web)
        then = ("The team that asked you cannot see this thread: still write the content in your reply." if under
                else "Do not repeat it.")
        return _result(f"posted {member.name}'s answer in this thread. {then}")

    def _above(self, found: Handoff) -> bool:
        """Whether that answer is in the thread this turn answers in: the member answered there, or it was
        forwarded there."""
        theirs = self.collab.queue.get(found.turn)
        return (theirs is not None and (theirs.channel, theirs.thread) == (self.turn.channel, self.turn.thread)
                or self.collab.was_shown(found.id, self.turn))

    # ------------------------------------------------------------------ between teams

    def ask_team(self, args: dict) -> dict:
        org = self.collab.org()
        if self.collab.request_of(self.turn):
            return _refuse("you are working on another team's request, so you cannot ask a team now. Answer with what "
                           "you have, or call decline_request.")
        team, refused = self._team(org, args.get("team"))
        if refused:
            return refused
        kind = str(args.get("kind") or "").strip()
        outcome, request, due = (textguard.visible(str(args.get(k) or "")).strip()
                                 for k in ("outcome", "request", "due"))
        if kind not in (ASK, FYI, DECIDE) or not outcome or not request:
            return _refuse("call ask_team again with team, kind (요청, 알림 or 결정 필요), outcome and request")
        mine = self.member.team.name
        outcome, request, due = (self.collab.scrub(mine, t) for t in (outcome, request, due))
        if self.collab.nothing_left(outcome) or self.collab.nothing_left(request):
            return _refuse("the outcome or request is only team-note lines, which cannot leave your team. Call "
                           "ask_team again in your own words, without the team note.")
        lead = org.staff[team.lead]
        earlier = [h for h in self.collab.current(self.turn.job_id, lead.handle) if h.from_staff == self.member.handle]
        lines = [f"{mine} → {team.name} · {kind}", f"원하는 결과: {outcome}", f"내용: {request}"]
        if due:
            lines.append(f"기한: {due}")
        if kind == FYI:
            self.collab.desk.leads_line(self.member, "\n".join(lines))
            return _result(f"posted for team {team.name}. No answer comes back. Do not post it again.")
        if kind == DECIDE:
            if any(h.kind == "decision" for h in earlier):
                return _refuse("you already asked the sponsor about this team in this work. Do not ask again: tell "
                               "the person and end your turn.")
            sponsor = self.member.team.sponsor
            lines.insert(1, f"{self.collab.desk.mention(sponsor)} 결정이 필요해요.")
            thread = self.collab.desk.leads_line(self.member, "\n".join(lines), thread=outcome)
            hid = self.collab.hand_off(self.turn, lead, kind="decision", task=request, deliver=outcome,
                                       materials=due, web=self.ctx.web_read)
            self.collab.asked(hid, thread or "")
            return _result(f"posted for the sponsor {sponsor}. There is no answer yet: they reply in that thread. "
                           "Tell the person you asked and end your turn.")
        if refused := self._asked_before(team, [h for h in earlier if h.kind == "request"]):
            return refused
        thread = self.collab.desk.leads_line(self.member, "\n".join(lines), thread=outcome)
        hid = self.collab.hand_off(self.turn, lead, kind="request", task=request, deliver=outcome, materials=due,
                                   web=self.ctx.web_read)
        self.collab.asked(hid, thread or "")
        return _result(f"queued: {lead.name} (team {team.name}) starts after your turn ends. You do NOT have the "
                       "answer yet; it comes to you as a message. Do not guess it and do not ask again: end your turn "
                       "now with one short line to the person.")

    def _team(self, org: Org, value) -> tuple[Team | None, dict | None]:
        """The other running team meant by `value` (its name), or the refusal."""
        key = str(value or "").strip().casefold().removesuffix("팀").strip()
        others = other_teams(self.member, org)
        if found := next((t for t in others if t.name.casefold() == key), None):
            return found, None
        if key == self.member.team.name.casefold():
            return None, _refuse(f"{self.member.team.name} is your own team: use assign for your members.")
        if off := next((s.team for s in org.off_staff if s.team.casefold() == key), None):
            return None, _refuse(f"team {off} is turned off (active = false under its [[team]] in aljal.toml), so "
                                 "nobody there works. Tell the person that.")
        return None, _refuse(f"no such team. Call again with one of: {', '.join(t.name for t in others)}")

    def _asked_before(self, team: Team, earlier: list[Handoff]) -> dict | None:
        """Why this team may not be asked again in this work, or None."""
        if any(h.outcome == DECLINE for h in earlier):
            return _refuse(f"team {team.name} declined in this work: do not ask them again. Tell the person what they "
                           "said (or ask the sponsor with kind=결정 필요).")
        if any(h.outcome == NEED_INPUT and not self.collab.written_since(h) for h in earlier):
            return _refuse(f"team {team.name} needs input first: tell the person what they need and end your turn. "
                           "You can ask them again after the person writes.")
        if any(h.state in ("new", "running") for h in earlier):
            return _refuse(f"you already asked team {team.name} in this work. Do not ask again: end your turn, the "
                           "answer comes to you as a message.")
        if any(h.state == "done" and h.outcome != NEED_INPUT for h in earlier):   # that one a person has answered
            return _refuse(f"team {team.name} already answered and you have not had it yet. Do not ask again: end "
                           "your turn, it comes to you after this turn.")
        if sum(h.outcome == NOT_DONE for h in earlier) >= 2:
            return _refuse(f"two requests to team {team.name} in this work did not finish. Do not ask them again: "
                           "tell the person what did not work.")
        return None

    def decline_request(self, args: dict) -> dict:
        request = self.collab.request_of(self.turn)
        if request is None:
            return _refuse("you are not working on another team's request, so there is nothing to decline. Answer "
                           "the person.")
        kind = str(args.get("kind") or "").strip()
        reason = textguard.visible(str(args.get("reason") or "")).strip()
        if kind not in (DECLINE, NEED_INPUT) or not reason:
            return _refuse("call decline_request again with kind (거절 or 입력 필요) and reason")
        self.collab.declined(request, kind, self.collab.scrub(self.member.team.name, reason))
        return _result(f"recorded: {kind}. The asking lead gets it with your reply. Now end your turn with one short "
                       "answer to them.")
