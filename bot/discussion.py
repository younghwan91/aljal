"""Discussions: several leads, and members they bring, talk in turns in one thread of the leads channel, and the lead
who opened it concludes (spec §4 5a). A lead opens one with `discuss` (bot/collab_tools.py), or code does when a
person's message names two or more leads and asks them to talk it over (bot/team_flow.py).

A discussion is one row of the state db; its speaking turns are the queue's (`D<id>-<n>`, `kind="discuss"`).
`advance()`, run by `Collab.settle()`, changes the row only after a speaking turn has ended, and a turn's id follows
from the row, so a restart between any two writes neither loses nor repeats a speaker:

- code gives the turns: the chair first, then each participant once per round, one at a time. A member is placed
  right after its lead. A turn that failed, or that a budget refused, is passed over and counts;
- after MAX_DISCUSS_ROUNDS rounds or MAX_DISCUSS_TURNS speaking turns the chair gets one closing turn; when it does
  not conclude there, or a budget refuses a turn of the chair, code records `합의 못 함` with the reason;
- a paused job gets no turn; one the turn cap refused is given again (`D<id>-<n>.2`) once a person writes.

A speaking turn writes nothing and has no web tools (agent.call_tool). Its context is the speaker's own history of
the job; a web history is read but never written.

The conclusion is posted once, word for word, under the chair in the thread the person asked in, with each
participant's last words under it, so it stands on its own. The row is closed before it is posted.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from .collab import NO_AGREEMENT, quoted, retried
from .dispatcher import TERMINAL, Said, Turn
from .staff_memory import StaffTurns, tag
from .statedb import StateDB

if TYPE_CHECKING:
    from .collab import Collab
    from .staff import Org, Staff

log = logging.getLogger(__name__)

KIND = "discuss"
MAX_DISCUSS_LEADS = 4     # the chair included
MAX_DISCUSS_GUESTS = 3    # members, all teams together
MAX_DISCUSS_ROUNDS = 3
MAX_DISCUSS_TURNS = 12    # speaking turns, the closing one not included
AGREED, ASK_PERSON = "합의", "사람 결정 필요"
OUTCOMES = (AGREED, ASK_PERSON, NO_AGREEMENT)
OPEN, CLOSING, CLOSED = "open", "closing", "closed"
# What asks leads to talk something over, as opposed to mentioning it (논의 결과, 의논한 것, 토론토): the word, with or
# without 을/를, followed by a request or a connective. A missed discussion is cheap, the first lead has `discuss`; a
# wrong one costs a round of turns and the work asked for is not done. 상의 only at the start of a word: 이상의, 영상의
# and 대상의 hold it too
_REQUEST = (r"(?:해(?:서|라(?![가-힣])|요(?![가-힣])|(?![가-힣])"
            r"(?!\s*(?:준|둔|놓은|놓고|온|본|줬|주신|주셨|주던|주셔서|주었|주기로|주시던|드린|드렸|드리던|놨|뒀|왔|봤|보니"
            r"|있던|오던)))"
            r"|해\s*(?:주(?!신|셨|던|셔서|었|기로|시던)|줘|줄|봐|보(?!니|았)|볼|달라)"
            r"|하고(?!\s*(?:있|계|난|나서|온|싶))|하여(?![가-힣])|하(?:세요|십시오|시죠)|합시다"
            r"|하자(?![가-힣])(?!\s*(?:보수|접수|처리|신고|담보|책임|보증|발생|내역|건(?![가-힣])))"
            r"|부탁(?!한|했|받))")
_ASKS = re.compile(r"(?:의논|논의|협의|(?<![가-힣])상의|토론)[을를]?\s*(?:(?:좀\s*)?" + _REQUEST + r"|좀(?=\s*(?:[.,!?~\n]|$)))"
                   r"|(?<![A-Za-z])discuss(?![A-Za-z])", re.I)
# "…하지 말고", "…해 볼 필요 없어" right behind it (or behind what would follow from it: "상의해서 결정하지 말고"), or
# "don't", "no need to" right before the English word
_NEGATED_AFTER = re.compile(r"(?:(?<=해서|하여)\s*(?:결정|처리|진행|판단|정)(?=[하지]))?"
                            r"(?:\s|해|하|주|줄|줘|보|볼|서|드리|드릴|수|은|는|도)*?"
                            r"(?:지(?:는|도)?\s*(?:말|마(?![가-힣])|마세요|마라|마요|않)|(?:필요|것)[가는은도]?\s*없|안\s*해도)")
_NEGATED_BEFORE = re.compile(r"(?:\bdon['’]?t|\bdo not|\bnot|\bnever|\bwithout|\bno need to)\s+$", re.I)
_URL = re.compile(r"[!-~]*(?:://|www\.|\.[A-Za-z]{2,}/)[!-~]*")

LINE_CHARS = 120          # of each participant's last words under a conclusion and in its decision
QUESTION_CHARS = 80       # of the question, said again under the conclusion
NOT_SPOKEN = "(말하지 못했어요)"
SPEAK_ON = "이어서 진행하려면 이 스레드에 말해 주세요."   # under a conclusion nothing follows by itself
NOT_UNDER_AGREEMENTS = "읽은 자료(웹이나 attachments/, drafts/의 글)를 바탕으로 한 결론이라 팀 합의에는 넣지 않았어요."
CHAIR_REFUSED = "예산 때문에 진행자의 차례를 시작하지 못했어요."
NOT_CONCLUDED = "정한 차례 안에 진행자가 결론을 내지 않았어요."
CLOSING_REASONS = {"failed": "진행자의 마지막 차례가 실패했어요.", "loop": "진행자의 마지막 차례가 실패했어요.",
                   "interrupted": "봇이 다시 시작되면서 진행자의 마지막 차례가 끊겼어요.", "refused_budget": CHAIR_REFUSED}
DROPPED = "{why} 협의를 닫았어요. 결론은 올라오지 않아요."
NO_CHAIR = "진행자({chair})가 aljal.toml에 없거나 팀이 꺼져서"
NOT_AN_OWNER = "일을 맡긴 사람({requester})이 aljal.toml [company] owners에 없어서"
UNWRITABLE_THREAD = ("협의 스레드에 글을 쓸 수 없어서 멈췄어요. aljal.toml의 leads_channel 채널 ID와 봇의 채널 권한을 "
                     "확인해 주세요.")


def asks_discussion(text: str) -> bool:
    """Whether a person's words ask for a discussion; what a URL holds does not count."""
    text = _URL.sub(" ", text)
    return any(not _NEGATED_AFTER.match(text, m.end()) and not _NEGATED_BEFORE.search(text[:m.start()])
               for m in _ASKS.finditer(text))


class Back(NamedTuple):
    """Where the person asked: the conversation the conclusion goes back to."""
    conversation: str
    channel: str
    thread: str | None


@dataclass(frozen=True)
class Discussion:
    id: int
    job: str
    from_turn: str          # "": code opened it from a person's message
    requester: str
    requester_user: str
    chair: str
    channel: str            # the leads channel, and the discussion thread in it
    thread: str | None
    back: str
    back_channel: str
    back_thread: str | None
    question: str
    needed: str
    speakers: list          # handles in speaking order, the chair first
    round: int
    next: int               # index in `speakers` of the next (or running) speaking turn
    spoken: int             # speaking turns that are over
    state: str              # open | closing | closed
    outcome: str            # set by `conclude`, or by code
    text: str
    handoff: int | None     # the chair's hand-off that gets the conclusion as a result (opened with `discuss`)
    web: bool               # the question or the conclusion was written after outside text (the web or a file)

    @property
    def conversation(self) -> str:
        return self.thread or f"discuss:{self.id}"

    @property
    def ref(self) -> str:
        return f"D{self.id}"


COLUMNS = ("id, job, from_turn, requester, requester_user, chair, channel, thread, back, back_channel, back_thread, "
           "question, needed, speakers, round, next, spoken, state, outcome, text, handoff, web")


def _discussion(row) -> Discussion:
    values = list(row)
    values[13], values[21] = json.loads(values[13]), bool(values[21])
    return Discussion(*values)


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def last_words(d: Discussion, lines: list) -> dict[str, str]:
    """Each participant's last words, cut short. The turn the chair concluded in is left out: its words repeat the
    conclusion."""
    if d.outcome and d.text != UNWRITABLE_THREAD and lines and lines[-1][0] == d.chair:
        lines = lines[:-1]
    return {staff: _short(words, LINE_CHARS) for staff, words, _, ok in lines if ok}


def _label(member: Staff) -> str:
    return f"{member.name}({member.team.name})"


class Discussions(StateDB):
    TABLES = (
        "CREATE TABLE IF NOT EXISTS discussions (id INTEGER PRIMARY KEY, job TEXT NOT NULL, from_turn TEXT NOT NULL, "
        "requester TEXT NOT NULL, requester_user TEXT NOT NULL, chair TEXT NOT NULL, channel TEXT NOT NULL, "
        "thread TEXT, back TEXT NOT NULL, back_channel TEXT NOT NULL, back_thread TEXT, question TEXT NOT NULL, "
        "needed TEXT NOT NULL, speakers TEXT NOT NULL, round INTEGER NOT NULL DEFAULT 1, "
        "next INTEGER NOT NULL DEFAULT 0, spoken INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'open', "
        "outcome TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', handoff INTEGER, "
        "web INTEGER NOT NULL DEFAULT 0)",
        "CREATE INDEX IF NOT EXISTS discussions_job ON discussions (job)",
        # what each speaking turn said, as it was posted (team-note lines removed)
        "CREATE TABLE IF NOT EXISTS discussion_lines (id INTEGER PRIMARY KEY, discussion INTEGER NOT NULL, "
        "turn TEXT NOT NULL UNIQUE, staff TEXT NOT NULL, text TEXT NOT NULL, web INTEGER NOT NULL, "
        "ok INTEGER NOT NULL)",
    )

    def __init__(self, path, collab: Collab):
        super().__init__(path)
        self.collab = collab
        self.memory = StaffTurns(path)
        self._lock = threading.RLock()   # one writer of a row at a time: `advance`, `bring`, `conclude`

    # ------------------------------------------------------------------ reading

    def _where(self, where: str, args: tuple = ()) -> list[Discussion]:
        with self._db() as db:
            rows = db.execute(f"SELECT {COLUMNS} FROM discussions WHERE {where} ORDER BY id", args).fetchall()
        return [_discussion(r) for r in rows]

    def get(self, did: int) -> Discussion | None:
        found = self._where("id = ?", (did,))
        return found[0] if found else None

    def of_turn(self, turn: Turn) -> Discussion | None:
        """The discussion `turn` speaks in; None for any other turn."""
        return self.get(int(turn.ref[1:])) if turn.kind == KIND and turn.ref.startswith("D") else None

    def in_job(self, job: str) -> list[Discussion]:
        return self._where("job = ?", (job,))

    def unfinished(self, job: str) -> bool:
        return any(d.state != CLOSED for d in self.in_job(job))

    def chair_in(self, thread: str) -> str | None:
        """The chair of the discussion whose thread this is."""
        found = self._where("thread = ?", (thread,))
        return found[-1].chair if found else None

    def chair_for_back(self, conversation: str) -> str | None:
        """The chair of the latest discussion asked for in this conversation."""
        found = self._where("back = ?", (conversation,))
        return found[-1].chair if found else None

    def job_of(self, conversation: str) -> str:
        found = self._where("thread = ? OR back = ?", (conversation, conversation))
        return found[0].job if found else ""

    def waiting(self, d: Discussion, but: str) -> list[Staff]:
        """The participants other than `but` who have had no turn yet (a failed or refused one counts)."""
        org = self.collab.org()
        had = TERMINAL - {"refused_cap", "merged"}
        return [org.staff[h] for h in d.speakers if h != but and h in org.staff
                and not any(status in had for _, status in self.collab.queue.turns_under(d.ref, h))]

    def holds_web(self, d: Discussion) -> bool:
        """Whether its question or anything said in it was written after outside text (the web or a file)."""
        return d.web or any(web for _, _, web, _ in self.lines(d.id))

    def lines(self, did: int) -> list[tuple[str, str, bool, bool]]:
        """(staff, text, web, ok) of every speaking turn, oldest first."""
        with self._db() as db:
            rows = db.execute("SELECT staff, text, web, ok FROM discussion_lines WHERE discussion = ? ORDER BY id",
                              (did,)).fetchall()
        return [(staff, words, bool(web), bool(ok)) for staff, words, web, ok in rows]

    # ------------------------------------------------------------------ what turns and tools record

    def said(self, turn: Turn, text: str, web: bool, ok: bool) -> None:
        """A speaking turn's words; `ok` False when the turn did not finish."""
        if (d := self.of_turn(turn)) is None:
            return
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO discussion_lines (discussion, turn, staff, text, web, ok) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (d.id, turn.id, turn.staff, text, int(web), int(ok)))

    def bring(self, did: int, member: Staff) -> str:
        """Put `member` right behind the lead who is speaking; "" or why not."""
        with self._lock:
            d = self.get(did)
            if d.outcome:
                return "the conclusion is already recorded, so nobody else can be brought. End your turn."
            if d.state != OPEN:
                return "the discussion is closing: nobody else can be brought. Say it yourself and end your turn."
            if member.handle in d.speakers:
                return f"{member.name} is already in the discussion and speaks in turn. End your turn with your point."
            org = self.collab.org()
            if sum(h in org.staff and not org.staff[h].is_lead for h in d.speakers) >= MAX_DISCUSS_GUESTS:
                return f"at most {MAX_DISCUSS_GUESTS} members take part and there are that many. Say it yourself."
            if d.spoken + 1 >= MAX_DISCUSS_TURNS:
                return "no speaking turn is left for them. Say it yourself and end your turn."
            at = d.next + 1    # behind the lead, and behind members brought in this turn: they speak in that order
            while (at < len(d.speakers) and (m := org.staff.get(d.speakers[at])) is not None and not m.is_lead
                   and m.team.name == member.team.name and m in self.waiting(d, d.speakers[d.next])):
                at += 1
            speakers = [*d.speakers[:at], member.handle, *d.speakers[at:]]
            self._update(did, speakers=json.dumps(speakers))
        return ""

    def conclude(self, did: int, outcome: str, text: str, web: bool) -> str:
        """Record the chair's conclusion, posted once its turn has ended; "" or why not. `web`: the chair had read
        outside text. It is kept with the text here: a turn that dies never gets to `said`."""
        with self._lock:
            d = self.get(did)
            if d.outcome:
                return "the conclusion is already recorded. End your turn."
            if d.state != CLOSING and (missing := self.waiting(d, d.chair)):
                return (f"{', '.join(m.name for m in missing)} have not spoken yet. Say your own position in your reply "
                        "and end your turn; you get another turn after them.")
            self._update(did, outcome=outcome, text=text, web=int(d.web or web))
        return ""

    def unwritable(self, turn: Turn) -> None:
        """The speaking turn's words could not be posted: the discussion ends here instead of going on unseen."""
        with self._lock:
            d = self.of_turn(turn)
            if d is not None and d.state != CLOSED and not d.outcome:
                self._update(d.id, outcome=NO_AGREEMENT, text=UNWRITABLE_THREAD)

    def _update(self, did: int, **fields) -> None:
        """Nothing is written in a closed one: a person's stop can close it between a read and the write."""
        with self._db() as db:
            db.execute(f"UPDATE discussions SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ? AND state <> ?",
                       (*fields.values(), did, CLOSED))

    # ------------------------------------------------------------------ opening

    def open_discussion(self, job: str, chair: Staff, leads: list[Staff], members: list[Staff], question: str,
                        needed: str, back: Back, handoff: int | None, from_turn: str, requester: str,
                        requester_user: str, *, web: bool = False) -> int:
        """Post the question in a thread of the leads channel and keep the discussion; `advance` gives the turns.
        Raises when the leads channel cannot be posted to. With no `from_turn` (code opened it) the person is told
        in their thread; a tool-opened one is in the chair's own reply."""
        org, desk = self.collab.org(), self.collab.desk
        speakers = [s for lead in (chair, *leads)
                    for s in (lead, *(m for m in members if m.team.name == lead.team.name))]
        names = ", ".join(_label(s) for s in speakers)
        lines = [f"협의를 열어요. 참여: {names}", "질문:", *quoted(question)]
        if needed:
            lines.append(f"필요한 결론: {needed}")
        thread = retried(lambda: desk.leads_line(chair, "\n".join(lines), thread=question))
        with self._db() as db:
            did = db.execute(
                "INSERT INTO discussions (job, from_turn, requester, requester_user, chair, channel, thread, back, "
                "back_channel, back_thread, question, needed, speakers, handoff, web) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (job, from_turn, requester, requester_user, chair.handle, org.leads_channel, thread, back.conversation,
                 back.channel, back.thread, question, needed, json.dumps([s.handle for s in speakers]), handoff,
                 int(web))).lastrowid
            self.collab.projects.expect(db, f"D{did}", job)
        if not from_turn:
            where = f" <#{thread}>" if thread else ""
            try:
                desk.post_to(chair, back.channel, back.thread,
                             f"협의를 열었어요. 참여: {names}. 결론은 여기에 올릴게요.{where}")
            except Exception:   # the discussion goes on; `_close` has its own way when this thread cannot be written
                log.warning("discussion %s: could not say that it opened", did, exc_info=True)
        return did

    # ------------------------------------------------------------------ moving on

    def advance(self) -> None:
        """Queue the next speaking turn of every discussion whose last one has ended, or close it."""
        with self._lock:
            for d in self._where("state <> ?", (CLOSED,)):
                try:
                    self._advance(d.id)
                except Exception:   # the others still go on
                    log.exception("discussion %s: could not move on", d.id)

    def _advance(self, did: int) -> None:
        queue = self.collab.queue
        while (d := self.get(did)).state != CLOSED:
            opener = queue.get(d.from_turn) if d.from_turn else None
            if opener is not None and opener.status not in TERMINAL:
                return
            org = self.collab.org()
            chair = org.staff.get(d.chair)
            if chair is None or d.requester not in org.owners:
                log.warning("discussion %s dropped: no chair or no owner to run it for", d.id)
                self._drop(d, NO_CHAIR.format(chair=d.chair) if chair is None
                           else NOT_AN_OWNER.format(requester=d.requester))
                return
            tid, turn = self._next_turn(d)
            if turn is not None and turn.status not in TERMINAL:
                return
            if d.outcome:       # concluded, or its thread cannot be written to
                self._close(d, org, chair, d.outcome, d.text)
            elif turn is not None and turn.status != "refused_cap":
                self._ended(d, org, chair, turn)
            elif queue.paused(d.job):
                return
            elif (member := org.staff.get(d.speakers[d.next])) is None:   # left aljal.toml since
                self._move(d, d.spoken)
            else:
                self._speak(d, org, member, tid)
                return

    def _next_turn(self, d: Discussion) -> tuple[str, Turn | None]:
        """The id and turn (None: not queued) of the next speaking turn. One the turn cap refused is left behind for
        a new one once the job is no longer paused."""
        queue = self.collab.queue
        base = tid = f"{d.ref}-{d.spoken + 1}"
        n = 1
        while (turn := queue.get(tid)) is not None and turn.status == "refused_cap" and not queue.paused(d.job):
            n += 1
            tid = f"{base}.{n}"
        return tid, turn

    def _ended(self, d: Discussion, org: Org, chair: Staff, turn: Turn) -> None:
        if d.state == CLOSING:
            self._close(d, org, chair, NO_AGREEMENT, CLOSING_REASONS.get(turn.status, NOT_CONCLUDED))
        elif turn.staff == d.chair and turn.status == "refused_budget":
            self._close(d, org, chair, NO_AGREEMENT, CHAIR_REFUSED)
        else:
            self._move(d, d.spoken + 1)

    def _move(self, d: Discussion, spoken: int) -> None:
        """To the next speaker, or to the chair's closing turn when the rounds or the turns are used up."""
        nxt, rounds = d.next + 1, d.round
        if nxt >= len(d.speakers):
            nxt, rounds = 0, rounds + 1
        if rounds > MAX_DISCUSS_ROUNDS or spoken >= MAX_DISCUSS_TURNS:
            self._update(d.id, state=CLOSING, next=0, spoken=spoken)
        else:
            self._update(d.id, next=nxt, round=rounds, spoken=spoken)

    def _speak(self, d: Discussion, org: Org, member: Staff, tid: str) -> None:
        queue = self.collab.queue
        history = queue.last_history(d.job, member.handle)
        inputs = [] if d.from_turn else [Said(d.requester, "person", "사람", d.question)]
        inputs.append(Said("@봇", "code", "협의", self._brief(d, org, member), web=d.web))
        queue.set_failures(member.handle, 0)
        # refused by the turn cap: the job is paused, and the turn is given again once a person writes
        self.collab.dispatcher.submit(Turn(
            id=tid, staff=member.handle, team=member.team.name, conversation=d.conversation, channel=d.channel,
            thread=d.thread, source="staff", requester=d.requester, requester_user=d.requester_user, inputs=inputs,
            job=d.job, kind=KIND, memory="" if history == d.conversation else history, ref=d.ref))

    def _brief(self, d: Discussion, org: Org, member: Staff) -> str:
        """What the speaker is told, under the person's words when the person opened it."""
        names = ", ".join(_label(org.staff[h]) for h in d.speakers if h in org.staff)
        lines = [f"협의 차례예요 (라운드 {d.round}/{MAX_DISCUSS_ROUNDS}). 진행자: {org.staff[d.chair].name}. 참여: {names}."]
        if d.from_turn:
            lines += ["질문:", *quoted(d.question)]
        lines += [f"필요한 결론: {d.needed or '위 메시지에 대한 결론'}",
                  "당신 팀의 사실(일정, 남은 일, 기록 ID)을 근거로 짧게 말하세요. 답이 그대로 협의 스레드에 올라가요.",
                  "이 차례에는 기록·초안·노트를 쓰거나 일을 맡기거나 다른 팀에 요청할 수 없어요."]
        if d.state == CLOSING:
            lines.append("마지막 차례예요. 지금 conclude를 부르세요. 정하지 못했으면 outcome은 합의 못 함이에요.")
        elif member.handle == d.chair:
            if missing := self.waiting(d, d.chair):
                lines.append(f"아직 말하지 않은 참여자: {', '.join(m.name for m in missing)}. 이번에는 당신 입장만 말하세요.")
            else:
                lines.append("모두 말했어요. 결론을 낼 수 있으면 conclude를 부르고, 아니면 남은 쟁점을 말하세요.")
        elif member.is_lead and len(org.members(member.team.name)) > 1:
            lines.append("팀원의 말이 필요하면 bring을 부르세요.")
        return "\n".join(lines)

    # ------------------------------------------------------------------ closing

    def _drop(self, d: Discussion, why: str) -> None:
        """Nobody can conclude it, or there is nobody to run it for: close it and say so where the person asked."""
        with self._db() as db:
            db.execute("UPDATE discussions SET state = ? WHERE id = ?", (CLOSED, d.id))
            db.execute("UPDATE handoffs SET state = 'delivered', outcome = 'dropped' WHERE id = ?", (d.handoff,))
        try:    # after the row is closed: it is said once
            retried(lambda: self.collab.desk.notice(d.back_channel, d.back_thread, d.back, d.requester_user,
                                                    DROPPED.format(why=why)))
        except Exception:
            log.exception("discussion %s: could not say that it was dropped", d.id)

    def _close(self, d: Discussion, org: Org, chair: Staff, outcome: str, text: str) -> None:
        """Close the row and hand the chair its result in one transaction, then post: a restart between the two
        loses the post rather than sending it twice."""
        lines, web = self.lines(d.id), self.holds_web(d)
        sponsor = chair.team.sponsor
        block = self._conclusion(d, org, lines, outcome, text, sponsor, web)
        with self._db() as db:
            if not db.execute("UPDATE discussions SET state = ?, outcome = ?, text = ? WHERE id = ? AND state <> ?",
                              (CLOSED, outcome, text, d.id, CLOSED)).rowcount:
                return   # a person stopped the work meanwhile: nothing is posted
            db.execute("UPDATE handoffs SET state = 'done', outcome = 'done', answer = ?, web = MAX(web, ?) "
                       "WHERE id = ? AND state = 'running'", (block, int(web), d.handoff))
        # for whoever is called into the person's thread later; a chair that gets it as a result has it already
        self.memory.said(d.back, "@봇", tag("봇", "협의", block), web=web, heard=d.chair if d.handoff else "")
        tell = [sponsor] if outcome != AGREED else []
        posted, told = True, False
        said = block if d.from_turn else f"{block}\n{SPEAK_ON}"    # a tool-opened one goes on in the chair's turn
        try:
            retried(lambda: self.collab.desk.post_to(chair, d.back_channel, d.back_thread, said))
        except Exception:
            log.exception("discussion %s: could not post the conclusion where it was asked for", d.id)
            tell = list(dict.fromkeys([d.requester, *tell]))
            posted = False
        if posted and outcome == ASK_PERSON and sponsor == d.requester:
            tell, told = [], True   # the decision's card is what reaches them, and counts (projects._send_card)
        for handle in tell:
            try:
                self.collab.desk.dm(handle, block)
            except Exception:
                log.exception("discussion %s: could not DM %s", d.id, handle)
                continue
            if outcome != AGREED:   # an agreed conclusion asks nothing of the person it is sent to
                self.collab.person_asked(d.job, "sponsor", handle)
                told = True
        if outcome != AGREED and posted and not told:   # the post that mentions the sponsor is all that reached them
            self.collab.person_asked(d.job, "sponsor", sponsor)

    def _conclusion(self, d: Discussion, org: Org, lines: list, outcome: str, text: str, sponsor: str,
                    web: bool) -> str:
        """The conclusion as the person reads it: the chair's words, then what was asked and what each said last."""
        out = [f"**협의 결론: {outcome}**", text]
        if outcome != AGREED:
            out.append(f"{self.collab.desk.mention(sponsor)} 사람이 정해야 해요. 확인해 주세요.")
        elif web:   # bot/projects.py leaves it out of 팀 합의: no person has pressed anything
            out.append(NOT_UNDER_AGREEMENTS)
        out += ["", f"질문: {_short(d.question, QUESTION_CHARS)}", "참여자 마지막 발언:"]
        last = last_words(d, lines)
        out += [f"- {_label(org.staff[h])}: {last.get(h, NOT_SPOKEN)}" for h in d.speakers
                if h in org.staff and (h in last or h != d.chair or not d.outcome)]
        if d.thread:
            out.append(f"협의 스레드: <#{d.thread}>")
        return "\n".join(out)
