"""The lead's tools for its team: `assign` hands one piece of work to a member, `forward` posts a member's answer.

Both only write hand-off rows and post (bot/collab.py queues the turns). Members never have them, so work is handed
over one level deep. The model here is small: descriptions and refusals are short, and every refusal says what to do
instead.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from . import textguard
from .collab import WEB_TOOL_NAMES, announcement

if TYPE_CHECKING:
    from .agent import RunContext
    from .collab import Collab
    from .dispatcher import Turn
    from .staff import Org, Staff

NAMES = ("assign", "forward")
YES, NO = "예", "아니오"


def team_of(member: Staff, org: Org) -> list[Staff]:
    """The members a lead can hand work to; none for anyone else."""
    if not member.is_lead:
        return []
    return [m for m in org.members(member.team.name) if m.handle != member.handle]


def tool_defs(member: Staff, org: Org) -> list[dict]:
    """`assign` and `forward` for a lead whose team has members; the lists name only them."""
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
         "description": "Post a member's latest answer in this work here, word for word, under their name.",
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
    """One lead turn's `assign` and `forward`."""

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
            return None, _refuse(f"{other.name} is in team {other.team.name}, not yours: you cannot give them work. "
                                 f"Tell the person to call @{lead.name} in a message.")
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
        self.collab.desk.post(member, self.turn, found.answer)
        self.forwarded(member, found.answer, found.web)
        return _result(f"posted {member.name}'s answer in this thread. Do not repeat it.")
