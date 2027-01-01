"""Hand-offs: one piece of work one staff member owes another, as rows of the state db beside the turn queue.

A tool (bot/collab_tools.py) only writes a row and posts the announcement. `Collab.settle()`, run after every turn
ends and at start, turns rows into queued turns and returns results, so a restart needs no second code path:

1. words a person had for a member, whose lead ended its turn without handing over, become a hand-off;
2. a `new` hand-off whose own turn has ended becomes the member's turn `H<id>` in the team's thread;
3. a `running` one whose turn has ended is `done`;
4. all of one lead's hand-offs for one person, in one job and conversation, done: one turn `X<highest id>` gives the
   lead their results. When that turn is refused by a cap or a budget, or cut off by a restart, they wait until a
   person writes again and are given once more (`X<id>.2`).

Turn ids follow from the rows, so running it twice adds nothing. A paused job gets no turn. The requester of every
turn it queues is inherited from the lead's turn, and must still be an owner.

A request is a hand-off (`kind="request"`) to another team's lead. Its turn `H<id>` runs in that team's work thread;
it and the turns that collect what that lead assigned while on it carry `ref = R<id>` (`request_of`). It closes when
none of them is queued or running and no hand-off made by one is open: the lead's last reply is the answer, posted in
the request's thread in the leads channel and given to the asking lead like any result. A reply too short to hold what
a member answered gets that answer added by code (unless the lead declined). A reply written before the members' results came in is
dropped when the turn that collects them is queued. `결정 필요` is only a row (`kind="decision"`): it gets no turn, and
keeps which lead a person writing in its thread reaches.

A person ends what waits in a job with [멈춤] on a cap card or by typing a stop word in one of its threads (`end_job`;
`stop` is the word's, bot/team_flow.py), or by setting its project to `dropped` (`drop_waiting`):
hand-offs and requests whose result nobody has read are `dropped`, open discussions closed, queued staff turns refused;
[멈춤] and the stop word also refuse the person turns that wait. Nothing of it runs later; the person's next message is
new work. A stop can land while `settle` runs, so `settle` writes a hand-off or discussion only as it was when read.

A discussion (bot/discussion.py) has its own rows and turns; `settle` moves it on. One opened with `discuss` has a
hand-off too (`kind="discuss"`, `running` until the discussion closes), so the chair gets the conclusion as a result.

Text that leaves a team goes through `scrub`: its team-note lines are not passed on.

The job's project document (bot/projects.py) follows these rows: `settle` writes what it still has to get. Last, it
posts what a lead reported and the cap reports code writes (bot/reports.py).

A work thread is where a team works on one job: the job's own thread when that is in the team's channel, else a
thread of its own there (bot/team_flow.py `work_thread`).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from . import agent, team_notes, textguard
from .config import RESTART
from .dispatcher import REQUEST_REF, TERMINAL, WEB, Said, Turn
from .statedb import StateDB

if TYPE_CHECKING:
    from .dispatcher import Dispatcher, TurnQueue
    from .staff import Org, Staff
    from .team_flow import TeamDesk

log = logging.getLogger(__name__)

REFUSED = ("refused_budget", "refused_cap")
NOT_GIVEN = (*REFUSED, "interrupted")   # a result turn that ended so: the lead may not have told anyone
NOT_HANDED_OVER = ("{name} 님에게 일을 넘기지 못했어요. 팀 채널에 글을 쓸 수 있는지(채널 ID, 봇 권한) 확인하고 "
                   "다시 말씀해 주세요.")
UNWRITABLE = ("{team}팀 채널에 글을 쓸 수 없어서 시작하지 못했어요. aljal.toml에 적은 그 팀의 채널 ID와 봇의 채널 "
              "권한을 확인해 주세요. ID를 고쳤으면 " + RESTART)
NOT_AN_OWNER = "일을 맡긴 사람({requester})이 aljal.toml [company] owners에 없어서"
REQUESTER_LEFT = "일을 맡긴 사람({requester})이 퇴사해서"
LEAD_GONE = "이 일을 하던 팀장({lead})이 aljal.toml에 없거나 팀이 꺼져서"
GIVE_AGAIN = "계속하려면 owners에 있는 사람이 새로 맡겨 주세요."
NOT_GOING_ON = "{why} 이 일을 더 이어 가지 않아요. " + GIVE_AGAIN
NOT_STARTED = "{why} 맡긴 일을 시작하지 않았어요. " + GIVE_AGAIN
POST_ATTEMPTS = 3       # a post a hand-off or discussion cannot go on without, when the connection is lost
POST_RETRY_WAIT = 1.0   # seconds before the second try, doubled before the third
ENDED_BY_PERSON = "사람이 이 일을 멈춰서 닫았어요."   # the text of a discussion closed by `drop_waiting`
NO_AGREEMENT = "합의 못 함"   # discussion.NO_AGREEMENT: that module imports this one
QUERIES_HEAD = "검색어: "   # starts the line under a web member's reply (bot/staff_runner.py)
NOT_PASSED = "{name} 님에게는 전하지 않았어요. 팀장이 이 요청에 '{outcome}'(으)로 답했어요."
WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})
STATES = {"done": "끝냄", "failed": "실패", "loop": "실패", "interrupted": "끊김",
          "refused_budget": "예산 때문에 시작 못 함", "refused_cap": "멈춰 있어 시작 안 함", "dropped": "접음"}
NO_ANSWER = {"failed": "일하다 실패해서 답이 없어요.", "loop": "같은 호출을 되풀이해 멈췄고 답이 없어요.",
             "interrupted": "봇이 다시 시작되면서 끊겨서 답이 없어요.",
             "refused_budget": "예산 때문에 시작하지 못했어요.",
             "refused_cap": "작업이 멈춰 있어서 시작하지 않았어요."}
NAMED_DELIVER = "요청에 대한 답"   # the result format of a hand-off code makes from a person's words
# what a lead's result turn is told to do with a result: finish first what the person asked for, then tell them
FINISH_THEN_TELL = ("처음 부탁에 남은 일(초안 등)이 있으면 지금{how} 하고 모르는 부분은 (확인 필요)로 남기세요. 되묻기 전에 "
                    "먼저 하고, 그다음에 맡긴 사람에게 알려 주세요.")
ASK, FYI, DECIDE = "요청", "알림", "결정 필요"             # the kinds of `ask_team`
DECLINE, NEED_INPUT = "거절", "입력 필요"                 # what `decline_request` records
ACCEPTED, WORKING, ANSWERED, NOT_DONE = "접수", "진행", "완료", "실패"   # a request's other outcomes
SCRUBBED = "(팀 노트 줄은 뺐어요)"
SHORT_NOTE = 8    # characters: a shorter note is matched only against a whole line
LINE_HEAD = re.compile(r"^(?:\s*(?:>|[-*•]\s|\[[^\]\n]*·[^\]\n]*\]))*\s*")   # quote, list and speaker marks


@dataclass(frozen=True)
class Handoff:
    id: int
    job: str
    kind: str             # assign | request | decision | discuss
    from_turn: str
    from_staff: str
    to_staff: str
    back: str             # the conversation the result goes back to
    task: str
    deliver: str
    materials: str
    bounds: str
    browse: bool          # run as a web turn
    web: bool             # written after outside text: the web or a file (the outside-text mark)
    state: str            # new | running | done | delivered
    turn: str             # the member's turn
    outcome: str          # its status
    answer: str           # its final reply
    outputs: tuple        # the records and drafts it made
    result: str           # the lead's turn that got the result
    request: int          # the request its lead was working on when it made this one (0: none)
    thread: str           # a request's or decision's thread in the leads channel
    reason: str           # why the request was declined


COLUMNS = ("id, job, kind, from_turn, from_staff, to_staff, back, task, deliver, materials, bounds, browse, web, "
           "state, turn, outcome, answer, outputs, result, request, thread, reason")
# columns a state db from before lacks
ADDED = {"request": "INTEGER NOT NULL DEFAULT 0", "thread": "TEXT NOT NULL DEFAULT ''",
         "reason": "TEXT NOT NULL DEFAULT ''"}


def _handoff(row) -> Handoff:
    values = list(row)
    values[11], values[12], values[17] = bool(values[11]), bool(values[12]), tuple(json.loads(values[17]))
    return Handoff(*values)


def announcement(member: Staff, task: str, deliver: str, materials: str = "", bounds: str = "",
                 browse: bool = False) -> str:
    """What the lead says in the work thread when it hands the work over."""
    lines = [f"{member.name} 님, 부탁해요." + (" (웹 조사)" if browse else ""), f"할 일: {task}", f"결과 형식: {deliver}"]
    if materials:
        lines.append(f"자료: {materials}")
    if bounds:
        lines.append(f"범위: {bounds}")
    return "\n".join(lines)


def _assignment(h: Handoff, member: Staff, note: str = "") -> str:
    lines = [f"할 일: {h.task}", f"결과 형식: {h.deliver}", f"자료: {h.materials or '없음'}",
             f"범위: {h.bounds or '없음'}",
             "팀장이 맡긴 일이에요. 답은 팀장에게 가요. 사람에게 묻지 말고, 모자라는 것은 답에 적어 주세요."]
    if h.browse:
        lines.append("웹 조사 차례예요. 회사 기록과 파일은 읽을 수 없어요. 웹과 위에 적힌 것만 쓰세요.")
    elif WEB_TOOL_NAMES & set(member.tools):
        lines.append("이번 차례에는 웹 도구가 없어요.")
    return "\n".join([*lines, *([note] if note else [])])


def _lost_connection(error: Exception) -> bool:
    import aiohttp   # discord.py's own dependency

    # a timeout is an OSError too, and aiohttp's is a connection error
    return isinstance(error, (ConnectionError, aiohttp.ClientConnectionError)) and not isinstance(error, TimeoutError)


def retried(post: Callable):
    """`post()`, tried again (POST_ATTEMPTS in all) only when the connection was lost. Any other error is raised at
    once: a wrong channel id or a missing permission fails each time, discord.py has already retried rate limits and
    server errors, and a send that timed out has held the caller, often under the settle lock, long enough.

    A post can appear twice: the connection can be lost after Discord has accepted the message."""
    for attempt in range(POST_ATTEMPTS):
        try:
            return post()
        except Exception as e:
            if attempt == POST_ATTEMPTS - 1 or not _lost_connection(e):
                raise
            log.warning("a post failed; trying again", exc_info=True)
            time.sleep(POST_RETRY_WAIT * 2 ** attempt)


def quoted(text: str) -> list[str]:
    return [f"> {line}" for line in text.splitlines()]


def _request_input(h: Handoff, lead: Staff, note: str = "") -> str:
    """What the asked lead is told, under the asking person's own words."""
    return "\n".join([f"{lead.team.name}팀 팀장이 보낸 요청이에요. 당신 팀 몫만 하세요. 답은 요청한 팀장에게 가요.",
                      "못 하거나 정보가 모자라면 decline_request를 부르세요. 다른 팀에 다시 요청하지 마세요.",
                      f"원하는 결과: {' '.join(h.deliver.split())}", f"기한: {h.materials or '없음'}",
                      *([note] if note else []), "요청:", *quoted(h.task)])


def _plain(text: str) -> str:
    return " ".join(textguard.folded(text).split()).casefold()


def _content(text: str) -> str:
    """`_plain` without the search queries line code writes under a web member's reply."""
    return _plain("\n".join(line for line in text.splitlines() if not line.startswith(QUERIES_HEAD)))


class Collab(StateDB):
    TABLES = (
        "CREATE TABLE IF NOT EXISTS handoffs (id INTEGER PRIMARY KEY, job TEXT NOT NULL, kind TEXT NOT NULL, "
        "from_turn TEXT NOT NULL, from_staff TEXT NOT NULL, to_staff TEXT NOT NULL, back TEXT NOT NULL, "
        "task TEXT NOT NULL, deliver TEXT NOT NULL, materials TEXT NOT NULL, bounds TEXT NOT NULL, "
        "browse INTEGER NOT NULL, web INTEGER NOT NULL, state TEXT NOT NULL, turn TEXT NOT NULL DEFAULT '', "
        "outcome TEXT NOT NULL DEFAULT '', answer TEXT NOT NULL DEFAULT '', outputs TEXT NOT NULL DEFAULT '[]', "
        "result TEXT NOT NULL DEFAULT '', request INTEGER NOT NULL DEFAULT 0, thread TEXT NOT NULL DEFAULT '', "
        "reason TEXT NOT NULL DEFAULT '')",
        "CREATE INDEX IF NOT EXISTS handoffs_job ON handoffs (job, to_staff)",
        "CREATE INDEX IF NOT EXISTS handoffs_state ON handoffs (state)",
        "CREATE TABLE IF NOT EXISTS job_threads (job TEXT NOT NULL, team TEXT NOT NULL, channel TEXT NOT NULL, "
        "thread TEXT, PRIMARY KEY (job, team))",
        # a person's words for a member they named, verbatim, and whether the member has been given them
        "CREATE TABLE IF NOT EXISTS job_words (id INTEGER PRIMARY KEY, job TEXT NOT NULL, staff TEXT NOT NULL, "
        "speaker TEXT NOT NULL, message TEXT NOT NULL, line TEXT NOT NULL, given INTEGER NOT NULL DEFAULT 0)",
        # threads a hand-off's answer was forwarded to
        "CREATE TABLE IF NOT EXISTS forwarded (handoff INTEGER NOT NULL, channel TEXT NOT NULL, "
        "thread TEXT NOT NULL, PRIMARY KEY (handoff, channel, thread))",
        # what scripts/team_report.py counts: each card or DM collaboration sent a person (report | cap | sponsor)
        # and when they answered it, and each `ask_team`
        "CREATE TABLE IF NOT EXISTS person_asks (id INTEGER PRIMARY KEY, job TEXT NOT NULL, kind TEXT NOT NULL, "
        "person TEXT NOT NULL, at TEXT NOT NULL, answered_at TEXT NOT NULL DEFAULT '', "
        "ref TEXT NOT NULL DEFAULT '')",   # what was sent, when a retry may send it again: counted once
        "CREATE UNIQUE INDEX IF NOT EXISTS person_asks_ref ON person_asks (ref) WHERE ref <> ''",
        "CREATE TABLE IF NOT EXISTS team_asks (id INTEGER PRIMARY KEY, job TEXT NOT NULL, from_team TEXT NOT NULL, "
        "to_team TEXT NOT NULL, kind TEXT NOT NULL, at TEXT NOT NULL)",
        # the projects a person dropped whose waiting work has been ended: once each
        "CREATE TABLE IF NOT EXISTS dropped_projects (prj TEXT PRIMARY KEY)",
    )

    def __init__(self, path, *, queue: TurnQueue, dispatcher: Dispatcher, org: Callable[[], Org], desk: TeamDesk):
        super().__init__(path)
        with self._db() as db:
            have = {row[1] for row in db.execute("PRAGMA table_info(handoffs)")}
            for column, spec in ADDED.items():
                if column not in have:
                    db.execute(f"ALTER TABLE handoffs ADD COLUMN {column} {spec}")
        self.queue = queue
        self.dispatcher = dispatcher
        self.org = org
        self.desk = desk
        self.outside_reads = team_notes.OutsideReads(path)
        self._lock = threading.Lock()   # one settle at a time
        from .discussion import Discussions   # these three import this module
        from .projects import Projects
        from .reports import Reports
        self.projects = Projects(path, self)
        self.discussions = Discussions(path, self)
        self.reports = Reports(path, self)

    # ------------------------------------------------------------------ hand-offs

    def hand_off(self, turn: Turn, to: Staff, *, kind: str = "assign", task: str, deliver: str, materials: str = "",
                 bounds: str = "", browse: bool = False, web: bool = False, discussion: int = 0,
                 words: tuple[int, ...] = ()) -> int:
        """A `new` hand-off (`words`: the ids of the person's words code makes it from) from `turn`'s staff member to `to`; its turn is queued once `turn` has ended. A
        `decision` gets no turn and no result, and the hand-off of `discussion` none either: it is `done` when the
        discussion closes."""
        under = self.request_of(turn)
        state, outcome = {"request": ("new", ACCEPTED), "decision": ("delivered", ""),
                          "discuss": ("running", "")}.get(kind, ("new", ""))
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            # a person stopped the work after the tool had checked: kept as dropped, so it never runs
            stopped = db.execute("SELECT 1 FROM stopped_turns WHERE turn = ?", (turn.id,)).fetchone() is not None
            stopped = stopped or bool(words) and db.execute(   # only a stop gives words away beside `settle`
                f"SELECT 1 FROM job_words WHERE given = 1 AND id IN ({', '.join('?' * len(words))})",
                words).fetchone() is not None
            if stopped:
                state, outcome = "delivered", "dropped"
            hid = db.execute(
                "INSERT INTO handoffs (job, kind, from_turn, from_staff, to_staff, back, task, deliver, materials, "
                "bounds, browse, web, state, outcome, request) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (turn.job_id, kind, turn.id, turn.staff, to.handle, turn.conversation, task, deliver, materials,
                 bounds, int(browse), int(web), state, outcome, under.id if under else 0)).lastrowid
            if discussion:   # in one transaction: the discussion never runs with a result nobody waits for
                db.execute("UPDATE discussions SET handoff = ? WHERE id = ?", (hid, discussion))
                if stopped:
                    db.execute("UPDATE discussions SET state = 'closed', outcome = ?, text = ? WHERE id = ?",
                               (NO_AGREEMENT, ENDED_BY_PERSON, discussion))
            if kind in ("assign", "request") and not stopped:
                self.projects.expect(db, f"H{hid}", turn.job_id)
        if kind != "decision":
            self._record(turn.job_id)   # now, so the turn can already use it (`agree`, `board_check`)
        return hid

    def answered(self, turn: Turn, text: str, outputs: list[str], web: bool) -> None:
        """A turn's final reply, with what it made: a member's for the lead who assigned it, or, in a turn working on
        a request, the asked lead's answer so far (the last one counts)."""
        if turn.kind == "assign" and turn.ref.isdigit():
            hid = int(turn.ref)
        elif (request := self.request_of(turn)) and request.state in ("new", "running"):   # new: not marked yet
            hid = request.id
            outputs = list(dict.fromkeys([*request.outputs, *outputs]))
        else:
            return
        with self._db() as db:
            db.execute("UPDATE handoffs SET answer = ?, outputs = ?, web = MAX(web, ?) WHERE id = ?",
                       (text, json.dumps(outputs, ensure_ascii=False), int(web), hid))

    def request_of(self, turn: Turn) -> Handoff | None:
        """The request `turn` works on: the asked lead's request turn, and the turns that collect what it assigned
        while on it. The asking lead's turn with the answer is not one."""
        if not turn.ref.startswith(REQUEST_REF):
            return None
        found = self._where("id = ? AND kind = 'request' AND to_staff = ?",
                            (int(turn.ref[len(REQUEST_REF):]), turn.staff))
        return found[0] if found else None

    def asked(self, hid: int, thread: str) -> None:
        """The thread in the leads channel of a request or decision: a person writing there reaches the lead who
        made it."""
        self._update(hid, thread=thread)

    def declined(self, request: Handoff, outcome: str, reason: str, web: bool = False) -> None:
        """`web`: the reason was written after outside text. Kept now: a turn that dies never gets to `answered`."""
        with self._db() as db:
            db.execute("UPDATE handoffs SET outcome = ?, reason = ?, web = MAX(web, ?) WHERE id = ?",
                       (outcome, reason, int(web), request.id))

    def written_since(self, request: Handoff) -> bool:
        """Whether a person has written in the job since the asked team's last turn on the request was queued. Its
        answer is in the leads channel from then on, maybe long before the asking lead's result turn."""
        turns = self._turns(request)
        return bool(turns) and self.queue.person_since(request.job, turns[-1][0])

    @staticmethod
    def nothing_left(scrubbed: str) -> bool:
        """Whether `scrub` left no words of the text."""
        return all(LINE_HEAD.sub("", line, count=1).strip() in ("", SCRUBBED) for line in scrubbed.splitlines())

    def scrub(self, team: str, text: str) -> str:
        """`text` without the lines that hold a line of `team`'s notes word for word; the quote, list and speaker
        marks before such a line stay."""
        notes = [n for e in team_notes.read(self.desk.sec.store.root, team) if (n := _plain(e.text).rstrip(".。"))]

        def noted(line: str) -> bool:
            plain = _plain(line)
            return any(n in plain if len(n) >= SHORT_NOTE else n == plain[len(_plain(LINE_HEAD.match(line)[0])):].strip()
                       for n in notes)
        lines = text.splitlines()
        hit = [noted(line) for line in lines] if notes else []
        if not any(hit):
            return text
        return "\n".join(LINE_HEAD.match(line)[0] + SCRUBBED if bad else line for line, bad in zip(lines, hit))

    def never_ran(self, h: Handoff) -> bool:
        """Whether a hand-off or request ended without a try: a budget or a cap refused its turn, or a person ended
        it. It is not one that "did not finish"."""
        if h.outcome == "dropped" or h.outcome in REFUSED:
            return True
        turns = self._turns(h) if h.kind == "request" and h.outcome == NOT_DONE else []
        return bool(turns) and self.queue.outcome_of(turns[-1][0]) in REFUSED

    def _where(self, where: str, args: tuple = ()) -> list[Handoff]:
        with self._db() as db:
            rows = db.execute(f"SELECT {COLUMNS} FROM handoffs WHERE {where} ORDER BY id", args).fetchall()
        return [_handoff(r) for r in rows]

    def _update(self, hid: int, *, was: dict | None = None, **fields) -> bool:
        """Set `fields`, only while the row still holds `was` (what it held when read: a person's stop, which takes no
        settle lock, may have dropped it since); whether it was written."""
        was = was or {}
        with self._db() as db:
            return db.execute(f"UPDATE handoffs SET {', '.join(f'{k} = ?' for k in fields)} WHERE "
                              f"{' AND '.join(f'{k} = ?' for k in ('id', *was))}",
                              (*fields.values(), hid, *was.values())).rowcount == 1

    def _still(self, h: Handoff, **was) -> bool:
        return bool(self._where(f"{' AND '.join(f'{k} = ?' for k in ('id', *was))}", (h.id, *was.values())))

    def made_by(self, turn_id: str) -> list[Handoff]:
        return self._where("from_turn = ?", (turn_id,))

    def of(self, job: str, staff: str) -> list[Handoff]:
        """The job's hand-offs to `staff`, oldest first."""
        return self._where("job = ? AND to_staff = ?", (job, staff))

    def latest_answer(self, job: str, staff: str) -> Handoff | None:
        """The newest finished hand-off of the job to `staff`; its `answer` is an answer only when it ended `done`."""
        found = self._where("job = ? AND to_staff = ? AND state IN ('done', 'delivered')", (job, staff))
        return found[-1] if found else None

    def current(self, job: str, staff: str) -> list[Handoff]:
        """`of`, after a running `settle` is through: it queues a result turn before it marks what that turn got."""
        with self._lock:
            return self.of(job, staff)

    def shown(self, hid: int, turn: Turn) -> None:
        """`forward` posted the hand-off's answer in the thread `turn` answers in."""
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO forwarded (handoff, channel, thread) VALUES (?, ?, ?)",
                       (hid, turn.channel, turn.thread or ""))

    def was_shown(self, hid: int, turn: Turn) -> bool:
        with self._db() as db:
            return db.execute("SELECT 1 FROM forwarded WHERE handoff = ? AND channel = ? AND thread = ?",
                              (hid, turn.channel, turn.thread or "")).fetchone() is not None

    # ------------------------------------------------------------------ a person's words for a member

    def keep_words(self, job: str, staff: str, line: str, *, speaker: str, message: str) -> None:
        with self._db() as db:
            db.execute("INSERT INTO job_words (job, staff, speaker, message, line) VALUES (?, ?, ?, ?, ?)",
                       (job, staff, speaker, message, line))

    def _words(self, job: str = "", staff: str = "", speaker: str = "") -> list[tuple]:
        """(id, job, staff, speaker, message, line) not given yet, oldest first."""
        where, args = ["given = 0"], []
        for column, value in (("job", job), ("staff", staff), ("speaker", speaker)):
            if value:
                where.append(f"{column} = ?")
                args.append(value)
        with self._db() as db:
            return db.execute("SELECT id, job, staff, speaker, message, line FROM job_words "
                              f"WHERE {' AND '.join(where)} ORDER BY id", args).fetchall()

    def _given(self, ids: list[int]) -> None:
        with self._db() as db:
            db.executemany("UPDATE job_words SET given = 1 WHERE id = ?", [(i,) for i in ids])

    def named_in(self, turn: Turn, lead: Staff) -> list[str]:
        """The members of the lead's team whose words this turn holds and who have not been given them."""
        messages = {s.message for s in turn.inputs if s.kind == "person"}
        staff = self.org().staff
        return [to for _, _, to, _, message, _ in self._words(turn.job_id)
                if message in messages and to in staff and staff[to].team == lead.team]

    def not_asked(self, turn: Turn, lead: Staff) -> list[Staff]:
        """Members of other teams a person named in this turn whose team has no request in the job."""
        messages = {s.message for s in turn.inputs if s.kind == "person"}
        staff = self.org().staff
        sent = {h.to_staff for h in self._where("job = ? AND kind = 'request'", (turn.job_id,))}
        named = [staff[to] for _, _, to, _, message, _ in self._words(turn.job_id)
                 if message in messages and to in staff]
        return list(dict.fromkeys(m for m in named if m.team.name != lead.team.name and m.team.lead not in sent))

    # ------------------------------------------------------------------ work threads

    def lead_of(self, conversation: str) -> str | None:
        """The lead a person writing in this thread reaches: of the team that works in it on a job, who made the
        request or decision whose thread it is, or who chairs the discussion in it; None for any other
        conversation."""
        with self._db() as db:
            row = db.execute("SELECT team FROM job_threads WHERE thread = ?", (conversation,)).fetchone()
        if row:
            team = self.org().teams.get(row[0])
            return team.lead if team else None
        asking = self._where("thread = ?", (conversation,))
        chair = asking[0].from_staff if asking else self.discussions.chair_in(conversation)
        member = self.org().staff.get(chair) if chair else None
        return member.team.lead if member else None

    def job_of(self, conversation: str) -> str:
        """The job whose work, request, decision or discussion thread this is, or that asked for a discussion here;
        "" when it is none."""
        with self._db() as db:
            row = db.execute("SELECT job FROM job_threads WHERE thread = ? UNION ALL "
                             "SELECT job FROM handoffs WHERE thread = ?", (conversation, conversation)).fetchone()
        return row[0] if row else self.discussions.job_of(conversation)

    def thread_of(self, job: str, team: str) -> tuple[str, str | None] | None:
        with self._db() as db:
            row = db.execute("SELECT channel, thread FROM job_threads WHERE job = ? AND team = ?",
                             (job, team)).fetchone()
        return (row[0], row[1]) if row else None

    def set_thread(self, job: str, team: str, channel: str, thread: str | None) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO job_threads (job, team, channel, thread) VALUES (?, ?, ?, ?)",
                       (job, team, channel, thread))

    # ------------------------------------------------------------------ counts

    def _count(self, sql: str, args: tuple) -> None:
        """A count is never worth the work it counts: a failure is logged."""
        try:
            with self._db() as db:
                db.execute(sql, args)
        except Exception:
            log.warning("could not keep a count", exc_info=True)

    def person_asked(self, job: str, kind: str, person: str, *, ref: str = "") -> None:
        """One card or DM to `person` (or, with neither, the post that mentions them). `ref` names it, so the same
        one is not counted twice."""
        self._count("INSERT OR IGNORE INTO person_asks (job, kind, person, at, ref) VALUES (?, ?, ?, ?, ?)",
                    (job, kind, person, self._now(), ref))

    def person_answered(self, job: str, person: str = "", kind: str = "") -> None:
        """`person` wrote in the job: what they were asked there is answered. With `kind`, the button of that
        kind's card was pressed: every ask of it is, whoever pressed."""
        where, args = ("kind = ?", kind) if kind else ("person = ?", person)
        self._count(f"UPDATE person_asks SET answered_at = ? WHERE job = ? AND answered_at = '' AND {where}",
                    (self._now(), job, args))

    def team_asked(self, job: str, from_team: str, to_team: str, kind: str) -> None:
        self._count("INSERT INTO team_asks (job, from_team, to_team, kind, at) VALUES (?, ?, ?, ?, ?)",
                    (job, from_team, to_team, kind, self._now()))

    # ------------------------------------------------------------------ what a person ended

    def stop(self, job: str) -> tuple[bool, bool]:
        """A person's stop word: [멈춤] without a card. (whether there was anything to stop, whether a turn of the job
        still runs: it ends on its own and hands out nothing). Applied at once, as `settle` can hold its lock through
        slow posts while workers claim what waits, and again once that `settle` is through, for what it queued. Not
        again once the person has written meanwhile: that is new work."""
        said = self.queue.times_said(job)
        ended, running = self._stop_now(job, said)
        with self._lock:   # holding nothing else here, and no lock at all above
            more, still = self._stop_now(job, said)
        return ended or more, running or still

    def _stop_now(self, job: str, said: int) -> tuple[bool, bool]:
        found = [False, False]

        def once(db) -> bool:
            row = db.execute("SELECT person_said, paused FROM conversation_state WHERE conversation = ?",
                             (job,)).fetchone() or (0, "")
            if row[0] != said:
                return False
            found[1] = db.execute("SELECT 1 FROM turns WHERE status = 'running' AND (job = ? OR (job = '' AND "
                                  "conversation = ?))", (job, job)).fetchone() is not None
            capped = row[1] in ("turn_cap", "job_budget")
            found[0] = bool(self.end_job(db, job)) or capped or found[1]
            return found[0]
        self.queue.stop_job(job, once=once)
        return found[0], found[1]

    def end_job(self, db, job: str) -> int:
        """What [멈춤] and the stop word end, in `db`'s transaction: `drop_waiting`, the person turns that wait, and
        what was still to be posted. How many turns and pieces of work it ended. Takes no lock: the button's handler
        holds a document's, which `settle` takes under its own."""
        ended = db.execute("UPDATE turns SET status = 'refused_cap', finished_at = ? WHERE status = 'queued' AND "
                           "source = 'person' AND (job = ? OR (job = '' AND conversation = ?))",
                           (self._now(), job, job)).rowcount + self.drop_waiting(db, job)
        self.reports.stopped(db, job)
        self.projects.no_kickoff(db, job)
        return ended

    def drop_waiting(self, db, job: str) -> int:
        """End what waits in `job`, in `db`'s transaction so a restart cannot leave half of it: every hand-off and
        request whose result nobody has read, every open discussion, the words kept for a member and the queued staff
        turns. A turn that runs now ends on its own and hands out nothing more. How many of these it ended."""
        of_job = "(job = ? OR (job = '' AND conversation = ?))"
        now = self._now()
        db.execute(f"INSERT OR IGNORE INTO stopped_turns SELECT id FROM turns WHERE status = 'running' AND {of_job}",
                   (job, job))
        rows = db.execute("SELECT id, state, result FROM handoffs WHERE job = ? AND (state <> 'delivered' OR "
                          "result <> '')", (job,)).fetchall()
        ended = 0
        for hid, state, result in rows:
            if state == "delivered":
                status, turn = "", result   # the lead's turn with it, or the one that turn was merged into
                while got := db.execute("SELECT status, merged_into FROM turns WHERE id = ?", (turn,)).fetchone():
                    status, turn = got[0], got[1]
                    if status != "merged" or not turn:
                        break
                if status == "running":   # the lead reads it now: should that turn be cut off, it does not come back
                    db.execute("UPDATE handoffs SET result = '' WHERE id = ?", (hid,))
                if status not in ("queued", *NOT_GIVEN):
                    continue
            db.execute("UPDATE handoffs SET state = 'delivered', outcome = 'dropped', result = '' WHERE id = ?",
                       (hid,))
            db.execute("UPDATE project_work SET closed = 0 WHERE key = ?", (f"H{hid}",))   # its work line is closed
            ended += 1
        ended += db.execute("UPDATE discussions SET state = 'closed', outcome = ?, text = ? WHERE job = ? AND "
                            "state <> 'closed'", (NO_AGREEMENT, ENDED_BY_PERSON, job)).rowcount
        ended += db.execute("UPDATE job_words SET given = 1 WHERE job = ? AND given = 0", (job,)).rowcount
        ended += db.execute(f"UPDATE turns SET status = 'refused_cap', finished_at = ? WHERE status = 'queued' AND "
                            f"source = 'staff' AND {of_job}", (now, job, job)).rowcount
        return ended

    def sweep(self, job: str = "") -> None:
        """A project a person set to `dropped` counts as [멈춤]: end what waits in `job` (or in any job), once for
        each such project, so what is given afterwards runs."""
        if job:
            jobs = [job]
        else:
            with self._db() as db:
                jobs = [r[0] for r in db.execute(
                    "SELECT job FROM handoffs WHERE state <> 'delivered' UNION "
                    "SELECT job FROM discussions WHERE state <> 'closed' UNION SELECT job FROM job_words WHERE given = 0")]
        for job in jobs:
            try:
                prj = self.projects.of_job(job)
                loaded = self.desk.sec.store.read(prj) if prj else None
                if not loaded or loaded[0].get("status") != "dropped":
                    continue
                with self._db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("INSERT OR IGNORE INTO dropped_projects (prj) VALUES (?)", (prj,)).rowcount:
                        self.drop_waiting(db, job)
            except Exception:   # the others still go on; this one is tried again
                log.exception("job %s: could not end what waited in its dropped project", job)

    # ------------------------------------------------------------------ settle

    def settle(self) -> None:
        with self._lock:
            self.sweep()   # first: nothing that a person ended is moved on
            # read first: a request turn that ends during this pass still has its words handed over before it closes
            quiet = [h.id for h in self._where("state IN ('new', 'running') AND kind = 'request'")
                     if self._turns(h) and not self._working(h)]
            self._hand_named()
            self._record()
            self._start_new()
            self._collect()
            self._take_back_refused()
            self._close_requests(quiet)
            self.discussions.advance()   # before `_deliver`: one that closes now is delivered in this pass
            self._record()
            while self._deliver():   # what was dropped under a request lets that request close, and be told in turn
                self._close_requests([h.id for h in self._where("state = 'running' AND kind = 'request'")
                                      if self._turns(h)])
                self._record()
            try:   # last: a report sees what this pass queued, and a cap it hit
                self.reports.settle()
            except Exception:
                log.exception("could not post the reports")

    def _record(self, job: str = "") -> None:
        """The project document follows the rows. It is a record of the work, not a gate: a failure here is logged
        and tried again. For one job only what it has to get is written; kickoffs go out from `settle`."""
        try:
            self.projects.settle(job)
            if not job:
                self.projects.kickoffs()
        except Exception:
            log.exception("could not update the project records")

    def _requester(self, h: Handoff) -> str:
        turn = self.queue.get(h.from_turn)
        return turn.requester if turn else ""

    def no_requester(self, handle: str) -> str:
        """Why no work runs in this person's name any more (they left, or are no longer an owner); "" when it does."""
        if self.desk.has_left(handle):
            return REQUESTER_LEFT.format(requester=handle)
        return "" if handle in self.org().owners else NOT_AN_OWNER.format(requester=handle)

    def tell(self, handle: str, team: str, back: tuple[str, str | None, str], text: str) -> None:
        """A notice where a person asked (`back`: channel, thread, conversation) to `handle`, or who reads for them
        (`TeamDesk.reader`); by DM when it cannot be posted there."""
        desk = self.desk
        who = desk.reader(handle, team)
        channel, thread, conversation = back
        try:
            retried(lambda: desk.notice(channel, thread, conversation, desk.sec.people.user_for(who), desk.shown(text)))
        except Exception:
            log.warning("could not post a notice in %s; sending it to %s", thread or channel, who, exc_info=True)
            desk.dm(who, text)

    def barred(self, turn: Turn) -> str:
        """For the dispatcher: the notice of a person's message that waited until they were no longer an owner."""
        why = self.no_requester(turn.requester) if turn.source == "person" else ""
        return self.desk.named(NOT_STARTED.format(why=why)) if why else ""

    def _hand_named(self) -> None:
        """A named member always gets the words: the lead's turn holding them ended `done` without a hand-off to
        them, so code hands them over. When that cannot be posted, the person, whom the lead's reply told otherwise,
        is told once."""
        pending: dict[tuple[str, str, str], list[tuple[int, str, str]]] = {}
        for word, job, staff, speaker, message, line in self._words():
            pending.setdefault((job, staff, speaker), []).append((word, message, line))
        org = self.org()
        for (job, staff, speaker), words in pending.items():
            member = org.staff.get(staff)
            if member is None or self.no_requester(speaker) or self.queue.paused(job):
                continue
            if any(h.state == "new" and self._requester(h) == speaker for h in self.of(job, staff)):
                continue   # it takes the words with it
            lead = org.staff[member.team.lead]
            messages = {m for _, m, _ in words}
            held = [t for t in self.queue.done_asks(job, lead.handle)
                    if any(s.kind == "person" and s.message in messages for s in t.inputs)]
            if not held or any(h.to_staff == staff for h in self.made_by(held[-1].id)):
                continue
            turn, task = held[-1], "\n".join(line for _, _, line in words)
            under = self.request_of(turn)
            if under and under.outcome in (DECLINE, NEED_INPUT):   # the lead turned the request down
                self._given([word for word, _, _ in words])   # first: said at most once
                try:
                    self.desk.refuse(turn, NOT_PASSED.format(name=member.name, outcome=under.outcome))
                except Exception:
                    log.exception("job %s: could not say that %s did not get the words", job, staff)
                continue
            try:
                channel, thread = self.desk.work_thread(job, member.team, title=task)
                self.desk.post_to(lead, channel, thread, announcement(member, task, NAMED_DELIVER))
                self.hand_off(turn, member, task=task, deliver=NAMED_DELIVER,
                              web=self.outside_reads.seen(lead.handle, turn.history),
                              words=tuple(word for word, _, _ in words))
            except Exception:   # the others still go on
                log.exception("job %s: could not hand %s the words for them", job, staff)
                self._given([word for word, _, _ in words])   # first: the notice goes out at most once
                try:
                    self.desk.refuse(turn, NOT_HANDED_OVER.format(name=member.name))
                except Exception:
                    log.exception("job %s: could not say that %s did not get the words", job, staff)

    def _start_new(self) -> None:
        for h in self._where("state = 'new'"):
            try:
                self._start(h)
            except Exception:
                log.exception("hand-off %s: could not queue its turn", h.id)

    def _start(self, h: Handoff) -> None:
        org, turn = self.org(), self.queue.get(h.from_turn)
        if turn is not None and turn.status not in TERMINAL:
            return
        lead, member = org.staff.get(h.from_staff), org.staff.get(h.to_staff)
        if turn is None or lead is None or self.no_requester(turn.requester):
            log.warning("hand-off %s dropped: no lead or no owner to run it for", h.id)
            # `done`: `_result` tells the person, with whatever else the same turn handed out
            self._update(h.id, was={"state": "new"}, state="done" if turn else "delivered", outcome="dropped")
            return
        if self.queue.paused(h.job):
            return
        tid = f"H{h.id}"
        queued = self.queue.get(tid)
        if queued is None:
            if member is None:
                self._update(h.id, was={"state": "new"}, state="done",
                             outcome="failed" if h.kind == "assign" else NOT_DONE)
                return
            asked = h.kind == "request"
            try:
                channel, thread = retried(lambda: self.desk.work_thread(h.job, member.team,
                                                                        title=h.deliver if asked else h.task))
            except Exception:   # it ends here: the lead gets this as the result and tells the person
                log.warning("hand-off %s: cannot post in team %s's channel", h.id, member.team.name, exc_info=True)
                self._update(h.id, was={"state": "new"}, state="done", outcome=NOT_DONE if asked else "failed",
                             answer=UNWRITABLE.format(team=member.team.name))
                return
            conversation = thread or f"job:{h.job}:{member.team.name}"
            if asked:
                inputs = self._original(turn)
                said = _request_input(h, lead, self.projects.note(h, member))
                memory = "" if conversation == h.job else h.job   # the lead's history of the job, as its results' is
            else:
                words = self._words(h.job, h.to_staff, turn.requester)
                inputs = [Said(turn.requester, "person", "사람", line, message) for *_, message, line in words]
                said = _assignment(h, member, "" if h.browse else self.projects.note(h, member))
                memory = f"{WEB}{h.job}" if h.browse else ""
            inputs.append(Said(lead.handle, "staff", lead.label, said, web=h.web))
            if not self._still(h, state="new"):   # stopped while the thread was posted
                return
            self.queue.set_failures(member.handle, 0)
            self.dispatcher.submit(Turn(
                id=tid, staff=member.handle, team=member.team.name, conversation=conversation, channel=channel,
                thread=thread, source="staff", requester=turn.requester, requester_user=turn.requester_user,
                inputs=inputs, job=h.job, kind=h.kind, memory=memory,
                ref=f"{REQUEST_REF}{h.id}" if asked else str(h.id)))
            queued = self.queue.get(tid)
        # from the queued turn, so a restart between the two does not give the words to a second turn
        messages = {s.message for s in queued.inputs if s.kind == "person"}
        self._given([w[0] for w in self._words(h.job, h.to_staff, turn.requester) if w[4] in messages])
        with self._db() as db:   # the turn may run already: what it recorded on the row stays
            db.execute("UPDATE handoffs SET state = 'running', turn = ?, "
                       "outcome = CASE outcome WHEN ? THEN ? ELSE outcome END WHERE id = ? AND state = 'new'",
                       (tid, ACCEPTED, WORKING, h.id))

    def _original(self, turn: Turn) -> list[Said]:
        """The person's words a request goes with: what they said in the turn that asks, else (a turn that collects
        results) the first thing they said in the job."""
        said = [s for s in turn.inputs if s.kind == "person"]
        if not said:
            first = self.queue.first_said(turn.job_id, turn.requester)
            said = [first] if first else []
        return [Said(s.speaker, "person", "사람", s.text, s.message) for s in said]

    def _turns(self, request: Handoff) -> list[tuple[str, str]]:
        """(id, status) of the turns working on the request."""
        return self.queue.turns_under(f"{REQUEST_REF}{request.id}", request.to_staff)

    def _working(self, request: Handoff) -> bool:
        return any(status in ("queued", "running") for _, status in self._turns(request))

    def _close_requests(self, quiet: list[int]) -> None:
        for hid in quiet:
            h = self._where("id = ?", (hid,))[0]
            if h.state != "running" or self.queue.paused(h.job) or self._working(h):
                continue
            made = self._where("request = ?", (h.id,))
            if any(c.state != "delivered" for c in made):
                continue
            try:
                self._close_request(h, made)
            except Exception:
                log.exception("request %s: could not close it", h.id)

    def _close_request(self, h: Handoff, made: list[Handoff]) -> None:
        """The request's answer, for the request's thread and the asking lead: the asked lead's last reply. One that
        only points at what a member answered gets that answer added, so nothing is lost; an empty one is replaced by it."""
        member = self.org().staff.get(h.to_staff)
        turns = self._turns(h)
        status = self.queue.outcome_of(turns[-1][0])
        outcome = h.outcome if h.outcome in (DECLINE, NEED_INPUT) else ANSWERED if status == "done" else NOT_DONE
        answer = h.answer or NO_ANSWER.get(status, "")
        if outcome not in (DECLINE, NEED_INPUT):
            empty = h.answer == agent.EMPTY   # code's notice, no words of the lead's: what members answered is the answer
            added = self._not_in("" if empty else h.answer, made)
            if empty and added:
                answer, outcome = "", ANSWERED
            answer = "\n\n".join(filter(None, [answer, *added]))
        answer = answer or "답이 없어요."
        # the team's name is enough, also when it has been turned off since
        answer = self.scrub(self.queue.get(turns[0][0]).team, answer)
        outputs = list(dict.fromkeys([*h.outputs, *(o for c in made for o in c.outputs or
                                                     self.queue.records_of(c.turn))]))
        # first: the answer is posted at most once
        if not self._update(h.id, was={"state": "running"}, state="done", outcome=outcome, answer=answer,
                            outputs=json.dumps(outputs, ensure_ascii=False), web=int(any(x.web for x in (h, *made)))):
            return
        if member is None:
            return
        head = f"{outcome}: {h.reason}\n\n" if h.reason else ""
        try:
            self.desk.post_to(member, self.org().leads_channel, h.thread or None, head + answer)
        except Exception:   # the asking lead gets it all the same
            log.exception("request %s: could not post the answer in its thread", h.id)
        # Archive finished request side-threads so they do not pile up in Discord's active sidebar.
        root = self.queue.first_in(h.job)
        root_thread = root.thread if root else None
        to_team = self.queue.get(turns[0][0]).team
        if (got := self.thread_of(h.job, to_team)) and got[1] and got[1] != root_thread:
            if not self._has_open_for_team(h.job, to_team, exclude=h.id):
                self.desk.archive_thread(got[1])
        if h.kind == "request" and h.thread and h.thread != root_thread:
            self.desk.archive_thread(h.thread)

    def _has_open_for_team(self, job: str, team: str, *, exclude: int) -> bool:
        staff = self.org().staff
        return any(x.id != exclude and x.to_staff in staff and staff[x.to_staff].team.name == team
                   for x in self._where("job = ? AND state IN ('new', 'running')", (job,)))

    def _not_in(self, reply: str, made: list[Handoff]) -> list[str]:
        """What to add under `reply`: each member's latest finished answer, under their name, when the reply is under
        half its length and does not hold its lines. A longer reply is the lead's own wording of it, maybe corrected,
        and goes alone."""
        latest = {c.to_staff: c for c in made if c.kind == "assign" and c.outcome == "done" and c.answer}
        said, staff = _content(reply), self.org().staff
        return [f"{staff[h].name if h in staff else h} 답:\n{c.answer}" for h, c in latest.items()
                if 2 * len(said) < len(_content(c.answer))
                and not all(_content(line) in said for line in c.answer.splitlines())]

    def _collect(self) -> None:
        for h in self._where("state = 'running'"):
            status = self.queue.outcome_of(h.turn)
            if status in TERMINAL and h.kind == "assign":
                self._update(h.id, was={"state": "running"}, state="done", outcome=status)

    def _take_back_refused(self) -> None:
        """A result turn refused by a cap or a budget, or cut off by a restart: its hand-offs are `done` again and
        the job waits for a person, so they are not given again before. Not when the lead is gone: `_deliver` tells the
        person."""
        for h in self._where("state = 'delivered' AND result IN (SELECT id FROM turns WHERE status IN "
                             "('merged', 'refused_budget', 'refused_cap', 'interrupted'))"):
            read = {"state": "delivered", "result": h.result}
            if (outcome := self.queue.outcome_of(h.result)) in NOT_GIVEN and self._still(h, **read):
                if h.from_staff in self.org().staff and not self.queue.paused(h.job):
                    self.queue.pause(h.job, "result_refused" if outcome in REFUSED else "interrupted")
                self._update(h.id, was=read, state="done", result="")

    def _deliver(self) -> bool:
        """Whether results that belong to another team's request were dropped: that request can close now."""
        dropped = False
        groups: dict[tuple[str, str, str, str, int], list[Handoff]] = {}
        for h in self._where("state IN ('new', 'running', 'done')"):
            groups.setdefault((h.job, h.from_staff, self._requester(h), h.back, h.request), []).append(h)
        for (job, from_staff, requester, back, request), group in groups.items():
            if any(h.state != "done" for h in group) or self.queue.paused(job):
                continue
            try:
                dropped |= self._result(job, from_staff, requester, back, request, group)
            except Exception:
                log.exception("job %s: could not give %s the results", job, from_staff)
        return dropped

    def _result(self, job: str, from_staff: str, requester: str, back: str, request: int,
                group: list[Handoff]) -> bool:
        """Queue the lead's turn with the results of `group`. True when they were dropped and belong to a request."""
        turn = self.queue.get(group[-1].from_turn)
        lead = self.org().staff.get(from_staff)
        why = self.no_requester(requester) or ("" if lead else LEAD_GONE.format(lead=from_staff))
        if turn is None or why:
            log.warning("job %s: results for %s dropped: no lead or no owner", job, from_staff)
            # first: it is told at most once, and not when a person stopped the work meanwhile
            group = [h for h in group if self._update(h.id, was={"state": "done"}, state="delivered")]
            if turn is not None and group and not request:   # a request's own answer holds them, and is told
                self.tell(requester, turn.team, (turn.channel, turn.thread, back),
                          self.scrub(turn.team, self._left_over(why, group)))   # as `forward`: no team-note lines
            if request:   # the reply so far was written before these results
                self._update(request, answer="")
            return bool(request)
        base = tid = f"X{max(h.id for h in group)}"
        n = 1
        while self.queue.outcome_of(tid) in NOT_GIVEN:   # refused or cut off before: a person has written since
            n += 1
            tid = f"{base}.{n}"
        if self.queue.get(tid) is None:
            if request:   # the reply so far was written before these results: a turn that dies must not send it
                self._update(request, answer="")
            result = Turn(
                id=tid, staff=lead.handle, team=lead.team.name, conversation=back, channel=turn.channel,
                thread=turn.thread, source="staff", requester=requester, requester_user=turn.requester_user,
                inputs=[self._result_input(h) for h in group], job=job, kind="result",
                memory="" if job == back else job,
                ref=f"{REQUEST_REF}{request}" if request else ",".join(str(h.id) for h in group))
            if not all(self._still(h, state="done") for h in group):
                return False   # stopped while the turn was put together
            if self.dispatcher.submit(result) is None:
                return False   # refused: the cap told the person, and the job is paused
        for h in group:
            self._update(h.id, was={"state": "done"}, state="delivered", result=tid)
        return False

    def _left_over(self, why: str, group: list[Handoff]) -> str:
        """The person's notice of results no lead will tell them: why, and what each one answered."""
        lines = [NOT_GOING_ON.format(why=why)]
        for h in group:
            if h.kind == "discuss":   # its conclusion is posted already
                continue
            if h.outcome == "dropped":
                lines.append(f"{h.to_staff}: 맡은 일을 시작하지 않았어요.")
                continue
            lines += [f"{h.to_staff} 답:", *quoted(h.answer or h.reason or NO_ANSWER.get(h.outcome, "답이 없어요."))]
            if made := h.outputs or tuple(self.queue.records_of(h.turn)):
                lines.append(f"산출물: {', '.join(made)}")
        return "\n".join(lines)

    def _result_input(self, h: Handoff) -> Said:
        """One member's result, or another team's answer, built by code: how it ended, what was made, and the final
        reply, quoted so nothing in it reads as one of the lines above it."""
        member = self.org().staff.get(h.to_staff)
        answer = h.answer or NO_ANSWER.get(h.outcome, "답이 없어요.")
        if h.kind == "discuss":
            return Said("@봇", "code", "협의", "\n".join([
                "협의가 끝났어요. 결론은 봇이 이 스레드에 이미 그대로 올렸어요. 되풀이하지 말고, 이어서 할 일이 있으면 하고 "
                "없으면 한 줄로 끝내세요.", *quoted(answer)]), web=h.web)
        lead = self.org().staff.get(h.from_staff)
        finish = FINISH_THEN_TELL.format(how=" write_draft로" if lead and "write_draft" in lead.tools else "")
        outputs = h.outputs or tuple(self.queue.records_of(h.turn))
        made = f"산출물: {', '.join(outputs) or '없음'}"
        if h.kind == "request":
            turn = self.queue.get(h.turn)
            team = member.team.name if member else turn.team if turn else h.to_staff
            then = "맡긴 사람에게 알려 주세요." if h.outcome in (DECLINE, NEED_INPUT) else finish
            lines = [f"다른 팀에 요청한 일의 답이에요. {then}", f"요청한 팀: {team}", f"상태: {h.outcome}"]
            if h.outcome in (DECLINE, NEED_INPUT):
                lines += [f"이유: {' '.join(h.reason.split())}",
                          "이 팀에 다시 요청하지 말고 사람에게 알려 주세요." if h.outcome == DECLINE else
                          "무엇이 필요한지 사람에게 물어보세요. 사람이 답한 뒤에는 이 팀에 다시 요청할 수 있어요."]
            lines += [made, f"원한 결과: {' '.join(h.deliver.split())}", "답:"]
        else:
            to = [f"맡긴 일 결과예요. {finish}"] if not h.request else [
                "맡긴 일 결과예요. 다른 팀의 요청을 처리 중이에요. 지금 쓰는 이 답이 그 팀이 받는 답 전부예요.",
                "그 팀은 이 스레드를 못 봐요. '위에 있어요'라고 하지 말고 내용을 답에 적어 주세요."]
            note = self.projects.note(h, lead, result=True) if lead else ""
            lines = [*to, f"상태: {STATES.get(h.outcome, h.outcome)}", made, f"맡긴 일: {' '.join(h.task.split())}",
                     *([note] if note else []), "한 일:"]
        return Said(h.to_staff, "staff", member.label if member else h.to_staff,
                    "\n".join([*lines, *quoted(answer)]), web=h.web)
