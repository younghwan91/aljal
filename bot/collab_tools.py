"""The lead's tools. For its team: `assign` hands one piece of work to a member, `forward` posts a member's answer.
For the job's project document (bot/projects.py): `board_check`, for any staff member whose role lists it, ticks a work
line, `agree`, a lead's, records a team agreement, and `report`, the leading lead's, tells the person the work is
finished or needs their decision (bot/reports.py).
Between teams: `ask_team` asks another team's lead (or tells them, or asks the sponsor to decide), `decline_request`
turns such a request down. Among leads (bot/discussion.py): `discuss` opens a discussion, `bring` adds a member of
the speaking lead's team to it, `conclude` ends it for the lead who opened it.

The hand-off tools only write rows and post (bot/collab.py queues the turns). Members never have them, and a lead working on a
request cannot ask another team, so work is handed over one level deep. The model here is small: descriptions and
refusals are short, and every refusal says what to do instead.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Callable

from . import team_notes, textguard
from .collab import ASK, DECIDE, DECLINE, FYI, NEED_INPUT, NOT_DONE, WEB_TOOL_NAMES, announcement
from .discussion import CLOSED, KIND, MAX_DISCUSS_GUESTS, MAX_DISCUSS_LEADS, OUTCOMES, Back
from .projects import ProjectError
from .reports import DECIDE as DECISION, DONE, KINDS, SIGNALS
from .retention import KEEP_DAYS

if TYPE_CHECKING:
    from .agent import RunContext
    from .collab import Collab, Handoff
    from .dispatcher import Turn
    from .staff import Org, Staff, Team

log = logging.getLogger(__name__)

NAMES = ("assign", "forward", "ask_team", "decline_request", "discuss", "bring", "conclude", "board_check", "agree",
         "report")
YES, NO = "예", "아니오"
REPORTED = ("you already reported this work in this turn, so no more work is handed out now. End your turn; after the "
            "person answers you can hand out more.")
NO_PROJECT = ("this work has no project record (one opens at its first hand-off or discussion), so there is nothing to "
              "check or agree in. Say it in your reply instead.")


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
    """`assign` and `forward` for a lead whose team has members; `ask_team`, `decline_request`, `discuss` and
    `conclude` for a lead when another team runs, and then `bring` if it has members. The lists name only those.
    `board_check` for anyone, `agree` and `report` for a lead."""
    return [*_team_defs(member, org), *_between_defs(member, org), *_discuss_defs(member, org), *_board_defs(member)]


def _board_defs(member: Staff) -> list[dict]:
    defs = [{"name": "board_check",
             "description": "Check one work line of this work's project record once it is done. Only your own line, or "
                            "(lead) your member's.",
             "input_schema": {"type": "object", "properties": {
                 "line": {"type": "integer", "description": "the line's number, as your message names it"},
                 "evidence": {"type": "string", "description": "a record id or drafts/ path made in this work, or a "
                                                               "finished hand-off like H3"}},
                 "required": ["line", "evidence"]}}]
    if member.is_lead:
        defs.append({"name": "agree",
                     "description": "Record one choice your team settled in the project record (팀 합의); every later "
                                    "turn of this work reads it. Only what is easy to undo and stays inside your team.",
                     "input_schema": {"type": "object", "properties": {
                         "text": {"type": "string", "description": "one factual Korean sentence, at most 150 "
                                                                   "characters; not an instruction"}},
                         "required": ["text"]}})
        defs.append(_report_def())
    return defs


def _report_def() -> dict:
    def text(description: str) -> dict:
        return {"type": "string", "description": description}
    return {"name": "report",
            "description": "Report this work to the person who gave it, only when it is finished (완료) or needs their "
                           "decision (결정 필요), and after every result has come to you. Posted after your turn ends. "
                           "Fill every cell in Korean; write 없음 when a cell has nothing.",
            "input_schema": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": list(KINDS)},
                "status": {"type": "string", "enum": list(SIGNALS), "description": "how the work stands"},
                "done": text("한 일·산출물: what changed, with record ids or drafts/ paths that exist"),
                "not_done": text("하지 않은 것"),
                "next": text("다음에 할 일"),
                "risks": text("막힌 것·위험, also what another team has to do"),
                "question": text(f"{DECISION} only: what the person decides"),
                "options": {"type": "array", "items": {"type": "string"},
                            "description": f"{DECISION} only: 2 or more choices"},
                "recommend": text(f"{DECISION} only: the choice you recommend"),
                "reversible": {"type": "string", "enum": [YES, NO],
                               "description": f"{DECISION} only: can the choice be undone"},
                "needed_by": text(f"{DECISION} only: the date you need it by, YYYY-MM-DD")},
                "required": ["kind", "status", "done", "not_done", "next", "risks"]}}


def _discuss_defs(member: Staff, org: Org) -> list[dict]:
    leads = [org.staff[t.lead] for t in other_teams(member, org) if t.lead in org.staff]
    if not leads:
        return []
    own = team_of(member, org)
    who = ", ".join(f"{s.handle} = {s.name} ({s.team.name})" for s in leads)
    mine = {"type": "string", "enum": [m.handle for m in own],
            "description": ", ".join(f"{m.handle} = {m.name} ({m.role.title})" for m in own)}

    def text(description: str) -> dict:
        return {"type": "string", "description": description}
    properties = {
        "leads": {"type": "array", "items": {"type": "string", "enum": [s.handle for s in leads]}, "description": who},
        "question": text("what to talk over, with what the others need to know, in Korean"),
        "needed": text("the conclusion you need, one Korean sentence")}
    if own:
        properties["members"] = {"type": "array", "items": mine, "description": "your own members to include (optional)"}
    defs = [{"name": "discuss",
             "description": "Open a discussion with other teams' leads, only when one request is not enough and you "
                            "need each other's views (schedules clash, who does what). It starts after your turn ends: "
                            "everyone speaks in turns, then you conclude. You do not have the conclusion now.",
             "input_schema": {"type": "object", "properties": properties,
                              "required": ["leads", "question", "needed"]}}]
    if own:
        defs.append({"name": "bring",
                     "description": "Only on your speaking turn in a discussion: bring one of your members in. They "
                                    "speak right after you.",
                     "input_schema": {"type": "object", "properties": {"member": mine}, "required": ["member"]}})
    defs.append({"name": "conclude",
                 "description": "Only on your speaking turn in a discussion you opened, after everyone has spoken: end "
                                "it. The bot posts your text word for word to the person.",
                 "input_schema": {"type": "object", "properties": {
                     "outcome": {"type": "string", "enum": list(OUTCOMES),
                                 "description": "사람 결정 필요: only a person can decide (money, outside parties, hard "
                                                "to undo)"},
                     "text": text("the conclusion in Korean: what was decided, who does what")},
                     "required": ["outcome", "text"]}})
    return defs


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


def _listed(value) -> list[str]:
    """A list argument as given, also when the model sent one string of names with commas."""
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        return []
    return [name for v in value if (name := str(v).strip())]


class CollabTools:
    """One staff turn's collaboration tools (NAMES); which of them it may call is its role's list."""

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

    def _closed_to_new_work(self) -> dict | None:
        """Why this turn hands out no more work, or None."""
        if self.collab.queue.stopped(self.turn.id):
            return _refuse("a person stopped this work while you were answering, so nothing new starts from this turn. "
                           "Do not call it again: end your turn.")
        if self.collab.reports.filed_in(self.turn.id):
            return _refuse(REPORTED)
        return None

    def assign(self, args: dict) -> dict:
        if refused := self._closed_to_new_work():
            return refused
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
        if sum(h.state in ("done", "delivered") and h.outcome != "done" and not self.collab.never_ran(h)
               for h in earlier) >= 2:
            return _refuse(f"two hand-offs to {member.name} in this work did not finish. Do not assign them again: "
                           "do it yourself, or tell the person what did not work.")
        browse = web == YES
        self._open_work()
        channel, thread = self.collab.desk.work_thread(job, member.team, title=task)
        self.collab.desk.post_to(self.member, channel, thread,
                                 announcement(member, task, deliver, materials, bounds, browse))
        self.collab.hand_off(self.turn, member, task=task, deliver=deliver, materials=materials, bounds=bounds,
                             browse=browse, web=self.ctx.outside_read)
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
        if found is not None and not found.answer and self._swept(found):
            return _refuse(f"{member.name}'s answer was deleted {KEEP_DAYS} days after that work was finished, so "
                           "there is nothing to post. Tell the person that.")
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

    def _swept(self, found: Handoff) -> bool:
        """Whether retention.py removed the hand-off's text: the turn that did it, which had inputs, has none."""
        theirs = self.collab.queue.get(found.turn)
        return theirs is not None and not theirs.inputs

    def _above(self, found: Handoff) -> bool:
        """Whether that answer is in the thread this turn answers in: the member answered there, or it was
        forwarded there."""
        theirs = self.collab.queue.get(found.turn)
        return (theirs is not None and (theirs.channel, theirs.thread) == (self.turn.channel, self.turn.thread)
                or self.collab.was_shown(found.id, self.turn))

    # ------------------------------------------------------------------ the project record

    def board_check(self, args: dict) -> dict:
        prj = self.collab.projects.of_job(self.turn.job_id)
        if not prj:
            return _refuse(NO_PROJECT)
        evidence = textguard.visible(str(args.get("evidence") or "")).strip()
        try:
            line = int(str(args.get("line")).strip().removesuffix("번"))
        except ValueError:
            line = 0
        if line < 1 or not evidence:
            return _refuse("call board_check again with line (its number) and evidence (a record id, a drafts/ path "
                           "or H3)")
        try:
            self.collab.projects.check(prj, line, evidence, self.member.handle)
        except ProjectError as e:
            return _refuse(str(e))
        return _result(f"checked line {line} of {prj}. Do not check it again.")

    def agree(self, args: dict) -> dict:
        if not self.member.is_lead:
            return _refuse("only a lead records an agreement. Say it in your reply instead.")
        prj = self.collab.projects.of_job(self.turn.job_id)
        if not prj:
            return _refuse(NO_PROJECT)
        if self.ctx.outside_read:
            return _refuse("you have read outside text in this work (the web, a file under attachments/ or drafts/, or a "
                           "record made after reading such text), so you cannot record an agreement. Ask "
                           "the person to decide it: put the choice to them in your reply.")
        text, why = team_notes.check(str(args.get("text") or ""))
        if why:
            return _refuse(f"not recorded ({why}). Call agree again with one factual sentence of at most 150 characters.")
        text = self.collab.scrub(self.member.team.name, text)
        if self.collab.nothing_left(text):
            return _refuse("that is only a team-note line, which cannot leave your team. Call agree again in your own "
                           "words.")
        try:
            self.collab.projects.agree(prj, text, self.member.handle)
        except ProjectError as e:
            return _refuse(str(e))
        return _result(f"recorded under 팀 합의 in {prj}; later turns of this work read it. Do not record it again.")

    def report(self, args: dict) -> dict:
        if not self.member.is_lead:
            return _refuse("only the lead of the work reports it. Say it in your reply instead.")
        try:
            prj = self.collab.reports.file(self.turn, self.member, args, self.ctx.outside_read)
        except ProjectError as e:
            return _refuse(str(e))
        buttons = " with [승인] [수정 요청]" if str(args.get("kind") or "").strip() == DONE else ""
        return _result(f"recorded: the report of {prj} is posted to the person after your turn ends{buttons}. Do not "
                       "report again and do not hand out work: end your turn now with one short line.")

    # ------------------------------------------------------------------ between teams

    def ask_team(self, args: dict) -> dict:
        org = self.collab.org()
        if refused := self._closed_to_new_work():
            return refused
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
            self.collab.team_asked(self.turn.job_id, mine, team.name, kind)
            return _result(f"posted for team {team.name}. No answer comes back. Do not post it again.")
        if kind == DECIDE:
            if any(h.kind == "decision" for h in earlier):
                return _refuse("you already asked the sponsor about this team in this work. Do not ask again: tell "
                               "the person and end your turn.")
            sponsor = self.collab.desk.reader(self.member.team.sponsor)
            self._open_work()
            lines.insert(1, f"{self.collab.desk.mention(sponsor)} 결정이 필요해요.")
            thread = self.collab.desk.leads_line(self.member, "\n".join(lines), thread=f"{team.name} · {outcome}")
            hid = self.collab.hand_off(self.turn, lead, kind="decision", task=request, deliver=outcome,
                                       materials=due, web=self.ctx.outside_read)
            self.collab.asked(hid, thread or "")
            self.collab.team_asked(self.turn.job_id, mine, team.name, kind)
            self.collab.person_asked(self.turn.job_id, "sponsor", sponsor)
            return _result(f"posted for the sponsor {sponsor}. There is no answer yet: they reply in that thread. "
                           "Tell the person you asked and end your turn.")
        if refused := self._asked_before(team, [h for h in earlier if h.kind == "request"]):
            return refused
        self._open_work()
        thread = self.collab.desk.leads_line(self.member, "\n".join(lines), thread=f"{team.name} · {outcome}")
        hid = self.collab.hand_off(self.turn, lead, kind="request", task=request, deliver=outcome, materials=due,
                                   web=self.ctx.outside_read)
        self.collab.asked(hid, thread or "")
        self.collab.team_asked(self.turn.job_id, mine, team.name, kind)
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
        if sum(h.outcome == NOT_DONE and not self.collab.never_ran(h) for h in earlier) >= 2:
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
        self.collab.declined(request, kind, self.collab.scrub(self.member.team.name, reason), self.ctx.outside_read)
        return _result(f"recorded: {kind}. The asking lead gets it with your reply. Now end your turn with one short "
                       "answer to them.")

    # ------------------------------------------------------------------ discussions

    def discuss(self, args: dict) -> dict:
        org, discussions = self.collab.org(), self.collab.discussions
        if refused := self._closed_to_new_work():
            return refused
        if self.collab.request_of(self.turn):
            return _refuse("you are working on another team's request, so you cannot open a discussion. Answer with "
                           "what you have, or call decline_request.")
        leads, refused = self._leads(org, args.get("leads"))
        if refused:
            return refused
        members, refused = self._guests(args.get("members"))
        if refused:
            return refused
        question, needed = (textguard.visible(str(args.get(k) or "")).strip() for k in ("question", "needed"))
        if not question or not needed:
            return _refuse("call discuss again with leads, question and needed")
        mine = self.member.team.name
        question, needed = self.collab.scrub(mine, question), self.collab.scrub(mine, needed)
        if self.collab.nothing_left(question) or self.collab.nothing_left(needed):
            return _refuse("the question or needed is only team-note lines, which cannot leave your team. Call discuss "
                           "again in your own words, without the team note.")
        if refused := self._discussed(discussions.in_job(self.turn.job_id)):
            return refused
        self._open_work()
        try:
            did = discussions.open_discussion(
                self.turn.job_id, self.member, leads, members, question, needed,
                Back(self.turn.conversation, self.turn.channel, self.turn.thread), None, self.turn.id,
                self.turn.requester, self.turn.requester_user, web=self.ctx.outside_read)
        except Exception:
            log.exception("turn %s: could not open a discussion", self.turn.id)
            return _refuse("the leads channel cannot be written to, so no discussion opened. Do not call discuss "
                           "again: tell the person to check the leads_channel id in aljal.toml and the bot's channel "
                           "permission.")
        self.collab.hand_off(self.turn, self.member, kind=KIND, task=question, deliver=needed, web=self.ctx.outside_read,
                             discussion=did)
        names = ", ".join(s.name for s in (*leads, *members))
        return _result(f"queued: the discussion with {names} starts after your turn ends; you speak first. You do NOT "
                       "have the conclusion yet; it comes to you as a message. Do not guess it: end your turn now with "
                       "one short line to the person.")

    def _open_work(self) -> None:
        """What is handed on comes back to a thread, not to the channel."""
        self.collab.desk.open_work(self.turn)
        self.ctx.thread = self.turn.thread   # where a question of this turn waits

    def _discussed(self, found: list) -> dict | None:
        """Why no other discussion may be opened in this work now, or None."""
        if any(d.state != CLOSED for d in found):
            return _refuse("a discussion is already open in this work. Do not open another: end your turn, its "
                           "conclusion comes to the person's thread.")
        mine = [d for d in found if self.member.handle in d.speakers]
        if mine and not self.collab.queue.person_since(self.turn.job_id, mine[-1].from_turn or f"{mine[-1].ref}-1"):
            return _refuse("you already had a discussion in this work. Do not open another: tell the person the "
                           "conclusion. You can open one again after the person writes.")
        return None

    def _leads(self, org: Org, value) -> tuple[list[Staff], dict | None]:
        """The other leads meant by `value` (handles, names or team names), or the refusal."""
        others = [org.staff[t.lead] for t in other_teams(self.member, org) if t.lead in org.staff]
        choose = f"Call discuss again with leads from: {', '.join(s.handle for s in others)}"
        found: list[Staff] = []
        for name in _listed(value):
            key = name.lstrip("@").casefold()

            def meant(s, key=key) -> bool:
                return key in (s.handle.lstrip("@").casefold(), s.name.casefold())
            lead = next((s for s in others if meant(s) or key.removesuffix("팀") == s.team.name.casefold()), None)
            if lead is None:
                if meant(self.member):
                    continue   # the chair takes part anyway
                if other := next((s for s in org.staff.values() if meant(s)), None):
                    if other.team == self.member.team:
                        return [], _refuse(f"{other.name} is your own member: put them in members, not leads.")
                    boss = org.staff[other.team.lead]
                    return [], _refuse(f"{other.name} is not a lead: put {boss.handle} in leads, and that lead brings "
                                       "them.")
                if off := next((s for s in org.off_staff if meant(s) or key == s.team.casefold()), None):
                    return [], _refuse(f"team {off.team} is turned off, so nobody there works. Tell the person, or "
                                       f"{choose[0].lower()}{choose[1:]}")
                return [], _refuse(f"no such lead. {choose}")
            if lead not in found:
                found.append(lead)
        if not found:
            return [], _refuse(choose)
        if len(found) > MAX_DISCUSS_LEADS - 1:
            return [], _refuse(f"a discussion holds {MAX_DISCUSS_LEADS} leads, you included. Call discuss again with "
                               f"at most {MAX_DISCUSS_LEADS - 1} leads.")
        return found, None

    def _guests(self, value) -> tuple[list[Staff], dict | None]:
        """The members of the lead's own team meant by `value`, or the refusal."""
        found: list[Staff] = []
        for name in _listed(value):
            member, refused = self._own(name)
            if refused:
                return [], refused
            if member not in found:
                found.append(member)
        if len(found) > MAX_DISCUSS_GUESTS:
            return [], _refuse(f"at most {MAX_DISCUSS_GUESTS} members take part. Call discuss again with "
                               f"{MAX_DISCUSS_GUESTS} or fewer.")
        return found, None

    def _own(self, value) -> tuple[Staff | None, dict | None]:
        """The member of the lead's own team meant by `value`, or the refusal."""
        org = self.collab.org()
        own = team_of(self.member, org)
        key = str(value or "").strip().lstrip("@").casefold()
        for member in org.staff.values():
            if key in (member.handle.lstrip("@").casefold(), member.name.casefold()):
                if member in own:
                    return member, None
                return None, _refuse(f"{member.name} is not one of your own members: only their own lead brings them. "
                                     f"Your members: {', '.join(m.handle for m in own) or 'none'}")
        return None, _refuse(f"no such member. Your own members: {', '.join(m.handle for m in own) or 'none'}")

    def bring(self, args: dict) -> dict:
        d = self.collab.discussions.of_turn(self.turn)
        if d is None:
            return _refuse("bring works only on your speaking turn in a discussion. To give your member work, call "
                           "assign.")
        member, refused = self._own(args.get("member"))
        if refused:
            return refused
        if why := self.collab.discussions.bring(d.id, member):
            return _refuse(why)
        return _result(f"added: {member.name} speaks right after your turn. You do not have their words yet. End your "
                       "turn now with your own short point.")

    def conclude(self, args: dict) -> dict:
        d = self.collab.discussions.of_turn(self.turn)
        if d is None:
            return _refuse("you are not in a discussion, so there is nothing to conclude. Answer the person in your "
                           "reply.")
        if self.member.handle != d.chair:
            chair = self.collab.org().staff.get(d.chair)
            return _refuse(f"only {chair.name if chair else d.chair} concludes, who opened this discussion. Say your "
                           "position in your reply and end your turn.")
        outcome = str(args.get("outcome") or "").strip()
        text = textguard.visible(str(args.get("text") or "")).strip()
        if outcome not in OUTCOMES or not text:
            return _refuse(f"call conclude again with outcome ({', '.join(OUTCOMES)}) and text")
        text = self.collab.scrub(self.member.team.name, text)
        if self.collab.nothing_left(text):
            return _refuse("the text is only team-note lines, which cannot leave your team. Call conclude again in your "
                           "own words, without the team note.")
        if why := self.collab.discussions.conclude(d.id, outcome, text, self.ctx.outside_read):
            return _refuse(why)
        return _result("recorded: the bot posts your text word for word to the person after your turn ends, with each "
                       "participant's last words. End your turn now with one short line of your own position.")
