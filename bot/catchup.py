"""'놓친 거' (catch-up): what was said in a channel since the person last spoke there, and what changed in
the records in the same time.

Someone says `놓친 거` (or `따라잡기`, `요약해줘`) to the bot in a channel. The bot reads the channel back
(`Messenger.read_channel`: Slack conversations.history, Discord channel history; at most MAX_MESSAGES
messages of the last MAX_DAYS days), finds the person's own last message before the request, and keeps what
others said after it (from MAX_DAYS ago when they said nothing in that time). Then:

- the chat: one structured-output call summarizes those messages (flow `catchup`, L1, bot/l1.py). It is the
  only part that uses the model, and it has no tools: a list of summary lines, nothing else.
- the records: `scripts/catchup.py --owner @x --since <that moment>` (read-only, no LLM; the same script works
  from Claude Code): new decisions, tasks and approvals that came to the person, and status changes.

- the AI staff (team mode): what was asked of them in this channel and how it ended, from the turn queue (code
  only). They answer in threads under webhook names, which reading the channel back leaves out.

All of it goes to the person by DM as one card (in a DM the card comes right there, with the records part only,
since a DM has no channel to catch up on). No record is written. The state db keeps which requests were answered: only
those count as the person's last message, so after one that failed the next covers the same time again.
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING, Callable

from . import calendars, l1, thread_tasks
from .agent import RunContext, weekday
from .messenger import Card, Said
from .router import CATCHUP_WORDS, SUMMARY_WORDS
from .store import ScriptError

if TYPE_CHECKING:
    from .main import Secretary
    from .router import Route

log = logging.getLogger(__name__)

SCRIPT = "catchup.py"
MAX_MESSAGES = 300      # read at most this many channel messages
MAX_DAYS = 7            # and none older than this
MAX_TURNS = 15          # list at most this many turns of the AI staff
TURN_STATES = {"queued": "차례를 기다리는 중", "running": "하는 중", "done": "끝냄", "failed": "실패", "loop": "실패",
               "interrupted": "끊김", "refused_budget": "예산 때문에 안 함", "refused_cap": "멈춤"}


def last_spoke(said: list[Said], user: str, skip: str = "",
               answered: Callable[[str], bool] = lambda message: True) -> float | None:
    """When `user` last wrote in `said`, or None. The request `skip` does not count, nor an earlier one that was not
    `answered` (message id)."""
    times = [m.time for m in said if m.user == user and m.id != skip and m.time and not m.bot
             and (not asks(m.text) or answered(m.id))]
    return max(times) if times else None


def asks(text: str) -> bool:
    """Whether the message is a request for this flow."""
    return bool(CATCHUP_WORDS.match(text.strip()) or SUMMARY_WORDS.match(text.strip()))


def answered_key(channel: str, message: str) -> str:
    return f"catchup:{channel}:{message}"


def missed(said: list[Said], since: float, user: str, skip: str = "") -> list[Said]:
    """What others wrote after `since`, oldest first."""
    return [m for m in said if (m.time or 0) > since and m.id != skip and m.user != user]


def staff_work(sec: "Secretary", channel: str, since: dt.datetime) -> list[str]:
    """The AI staff's turns in this channel since `since`, as card lines; none outside team mode."""
    team = sec.team
    if team is None:
        return []
    turns = team.queue.recent(channel, since, MAX_TURNS + 1)
    if not turns:
        return []
    tz, lines = sec.config().tz, ["**AI 직원이 한 일**"]
    for turn, at in turns[-MAX_TURNS:]:
        member = team.org.staff.get(turn.staff)
        if turn.kind == "discuss":
            asked = "협의 발언"
        elif turn.kind == "result":   # its inputs are the members' answers, not a request
            answers = [s for s in turn.inputs if s.kind != "code"]   # code: a discussion's conclusion
            names = dict.fromkeys(staff.name if (staff := team.org.staff.get(s.speaker)) else s.speaker
                                  for s in answers)
            leads = all((staff := team.org.staff.get(s.speaker)) and staff.is_lead for s in answers)
            asked = f"{'다른 팀 답' if leads else '팀원 결과'} 정리 ({', '.join(names)})" if answers else "협의 결론 정리"
        else:
            asked = f"«{l1.one_line(calendars.redact(turn.inputs[0].text), 60) if turn.inputs else ''}»"
        parts = [f"• {dt.datetime.fromisoformat(at).astimezone(tz):%m/%d %H:%M} "
                 f"{member.label if member else turn.staff} {asked} → {TURN_STATES.get(turn.status, turn.status)}"]
        if made := team.queue.records_of(turn.id):
            parts.append(", ".join(made))
        if turn.thread:
            parts.append(f"<#{turn.thread}>")
        lines.append(" · ".join(parts))
    if len(turns) > MAX_TURNS:
        lines.append(f"(최근 {MAX_TURNS}건만 보여 드려요.)")
    return lines


def records(sec: "Secretary", handle: str, since: dt.datetime, today: dt.date) -> list[str]:
    """The script's chat text, as card lines (its first line is a heading)."""
    if not (sec.store.scripts / SCRIPT).exists():
        return [f"`scripts/{SCRIPT}`가 이 기록 레포에 없어 바뀐 기록은 보여 드리지 못해요."]
    proc = sec.store.run_script(SCRIPT, "--owner", handle, "--since", since.isoformat(timespec="seconds"),
                                "--today", today.isoformat(), "--format", sec.messenger.name, timeout=120)
    if proc.returncode != 0:
        raise ScriptError(f"{SCRIPT} failed: {(proc.stderr or proc.stdout).strip()[-500:]}")
    return proc.stdout.strip().splitlines()


def summarize(sec: "Secretary", route: "Route", handle: str, said: list[Said],
              since: dt.datetime) -> tuple[list[str], bool]:
    """(the agent's summary of the messages as card lines, whether it worked)."""
    cfg = sec.config()
    chat = calendars.redact(thread_tasks.transcript(said, sec.people, cfg.tz, skip=route.id))
    if not chat.strip():
        return ["그동안 이 채널에 사람이 새로 쓴 말은 없어요."], True
    today = cfg.today()
    ctx = RunContext(flow="catchup", requester=handle, requester_user=route.user, channel=route.channel,
                     thread=route.thread, today=today, platform=sec.messenger.name)
    prompt = sec._prompt("catchup", who=handle, today=today, weekday=weekday(today),
                         since=f"{since:%m/%d %H:%M}", chat=chat)
    try:
        summary = sec.l1.run("catchup", prompt, ctx, l1.Summary)
    except l1.L1Error as e:
        return [str(e)], False
    lines = [f"• {x.strip().lstrip('•-* ').strip()}" for x in summary.lines if x.strip()]
    return lines or ["요약을 만들지 못했어요. 잠시 뒤에 다시 해 주세요."], bool(lines)


def on_message(sec: "Secretary", route: "Route") -> None:
    """The `catchup` flow."""
    person = sec._who(route)
    if not person:
        return
    sec._react(route)
    cfg = sec.config()
    now = cfg.now()
    since = now - dt.timedelta(days=MAX_DAYS)
    floor = True                  # nothing of theirs in the window: the last MAX_DAYS days
    lines: list[str] = []
    state, complete = sec.actions.state, True
    if not route.is_dm:
        try:
            said = sec.messenger.read_channel(route.channel, since.timestamp(), MAX_MESSAGES)
        except Exception:  # missing scope or permission: say so instead of summarizing nothing
            log.exception("could not read channel %s", route.channel)
            said = None
        if said is None:
            complete = False
            lines += ["**채널 대화**", "이 채널을 읽지 못했어요. 봇이 채널에 들어와 있는지 확인해 주세요."]
        else:
            last = last_spoke(said, route.user, route.id,
                              lambda message: state.was_sent(answered_key(route.channel, message)))
            if last and last > since.timestamp():
                since, floor = dt.datetime.fromtimestamp(last, cfg.tz), False
            summary, complete = summarize(sec, route, person.handle,
                                          missed(said, since.timestamp(), route.user, route.id), since)
            lines += ["**채널 대화**", *summary]
            if len(said) >= MAX_MESSAGES:
                lines.append(f"(최근 메시지 {MAX_MESSAGES}개만 읽었어요.)")
        lines.append("")
        try:
            if done := staff_work(sec, route.channel, since):
                lines += [*done, ""]
        except Exception:  # the rest still goes out
            log.exception("could not list the staff's turns in %s", route.channel)
            complete = False
    try:
        lines += records(sec, person.handle, since, now.date())
    except Exception:  # the chat part still goes out
        log.exception("%s for %s failed", SCRIPT, person.handle)
        complete = False
        lines.append("바뀐 기록을 모으지 못했어요.")
    when = f"최근 {MAX_DAYS}일" if floor else f"{since:%m/%d %H:%M} 이후"
    footer = ("기록을 만들거나 바꾸지 않았어요."
              + (" 채널에서 저를 불러 `놓친 거`라고 하면 그 채널 대화도 요약해요." if route.is_dm else ""))
    card = Card(f"놓친 거 {person.handle}", f"**놓친 거** ({when})", tuple(lines), footer=footer)
    if route.is_dm:
        sec.messenger.post(route.channel, card, route.reply_to)
    else:
        sec.messenger.send_dm(route.user, card)
        if complete:
            state.mark_sent(answered_key(route.channel, route.id))
        sec.say(route, "놓친 거는 DM으로 보냈어요.")
