"""[개발 시작] on a task card: hands the task to Claude Code on the host, through a file (docs/discord.md).

The bot runs in a container and cannot start anything on the host. It shows the task's owner exactly what would be
handed over, and on [이대로 시작] writes one request file. A small program on the host (scripts/dev_runner.py) takes it,
starts the work in Orca on a repo of its own list, and writes event files, which `poll` posts in the card's thread.

    .aljal/dev/requests/<id>.json   bot -> host: id, task, repo, title, text, at
    .aljal/dev/events/<id>-<n>.json host -> bot: id, seq, kind, text, url

Code only, no model call. The staff's tools cannot reach `.aljal/` (repo_tools.py). A finished job changes no task:
the person looks at the PR and presses [완료] themselves.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from . import cards, textguard
from .messenger import Button, Card, Click
from .statedb import StateDB

if TYPE_CHECKING:
    from .actions import Actions

log = logging.getLogger(__name__)

MAX_BRIEF = 3000          # characters shown and handed over; a card takes no more
NO_ANSWER = 120           # seconds without a word from the host program before the person is told
ACTIVE = ("requested", "started")
STARTABLE = ("open", "doing")
COMMAND = re.compile(r"(TASK-[0-9]{4,})\s*개발\s*시작(?:\s*해\s?(?:줘|주세요))?[\s.!]*")
PR_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[0-9]+")

TOO_LONG = "`{task}`의 내용이 {limit}자를 넘어 카드에 다 보여 드릴 수 없어요. 업무를 줄이거나 나눠 주세요."
SECRET = "`{task}`에 카드 번호나 비밀값처럼 보이는 것이 있어 넘기지 않아요. 업무에서 지워 주세요."
RUNNING = "`{task}`는 이미 개발 중이에요."
NOT_OWNER = "개발은 그 업무의 담당자이면서 aljal.toml `[company] owners`에 있는 사람만 시작할 수 있어요."
NOT_OPEN = "`{task}`는 지금 상태({status})에서 개발을 시작할 수 없어요. 먼저 [수락]을 눌러 주세요."
OFF = "개발 시작은 꺼져 있어요. aljal.toml의 `[dev] repos`를 확인해 주세요."
NO_RUNNER = ("개발을 시작하지 못했어요. 이 컴퓨터의 전달 프로그램(aljal-dev-runner)이 답하지 않아요. 요청은 지웠으니 프로그램을 "
             "켠 뒤 다시 눌러 주세요.")


def brief(doc: dict, body: str) -> str:
    """What is handed over, and what the card shows: the title and two sections, nothing else of the record."""
    parts = [str(doc.get("title", ""))]
    for heading in ("할 일", "완료 기준"):
        if text := cards.section(body, heading, 100000):
            parts.append(f"{heading}\n{text}")
    return textguard.visible("\n\n".join(parts)).replace("```", "'''").strip()


def fingerprint(text: str, repo: str) -> str:
    return cards._fingerprint(text, repo)


class DevJobs(StateDB):
    TABLES = ("CREATE TABLE IF NOT EXISTS dev_jobs (id TEXT PRIMARY KEY, task TEXT, repo TEXT, user TEXT, channel TEXT, "
              "message TEXT, thread TEXT, state TEXT, seq INTEGER DEFAULT 0, at REAL)",)
    COLUMNS = ("id", "task", "repo", "user", "channel", "message", "thread", "state", "seq", "at")

    def add(self, job: dict) -> bool:
        """False when the task has a job at work already: one statement, so two presses make one."""
        with self._db() as db:
            cur = db.execute(
                f"INSERT INTO dev_jobs ({', '.join(self.COLUMNS)}) SELECT {', '.join('?' * len(self.COLUMNS))} "
                "WHERE NOT EXISTS (SELECT 1 FROM dev_jobs WHERE task = ? AND state IN (?, ?))",
                (*(job[k] for k in self.COLUMNS), job["task"], *ACTIVE))
            return cur.rowcount == 1

    def _rows(self, where: str, *values) -> list[dict]:
        with self._db() as db:
            return [dict(zip(self.COLUMNS, r)) for r in
                    db.execute(f"SELECT {', '.join(self.COLUMNS)} FROM dev_jobs WHERE {where}", values)]

    def get(self, job: str) -> dict | None:
        return next(iter(self._rows("id = ?", job)), None)

    def active(self, task: str) -> dict | None:
        return next(iter(self._rows("task = ? AND state IN (?, ?)", task, *ACTIVE)), None)

    def unanswered(self, before: float) -> list[dict]:
        return self._rows("state = 'requested' AND at < ?", before)

    def set(self, job: str, **changes) -> None:
        with self._db() as db:
            db.execute(f"UPDATE dev_jobs SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                       (*changes.values(), job))


class DevDesk:
    def __init__(self, actions: Actions, owners: Callable[[], tuple], channel: Callable[[], str]):
        """`owners`: the handles in `[company] owners`. `channel`: where cards go when `[dev] channel` is empty."""
        self.a = actions
        self.owners = owners
        self.default_channel = channel
        self.jobs = DevJobs(actions.state.path)
        self.folder = Path(actions.store.root) / ".aljal" / "dev"

    @property
    def repos(self) -> tuple[str, ...]:
        return self.a.config().dev_repos

    def clicks(self) -> dict[str, Callable[[str, Click], str]]:
        return {cards.DEV_ASK: self.ask, cards.DEV_GO: self.go, cards.DEV_CANCEL: self.cancel}

    def with_button(self, card: Card, doc: dict) -> Card:
        """A task card, with [개발 시작] when its owner could press it."""
        if not self.repos or doc.get("status") not in STARTABLE or doc.get("owner") not in self.owners():
            return card
        return cards.replace(card, buttons=(*card.buttons, Button("개발 시작", cards.DEV_ASK, doc["id"])))

    # ------------------------------------------------------------------ the confirm card

    def _refusal(self, task: str, user: str) -> tuple[str, tuple[dict, str] | None]:
        """Why `user` cannot start this task now ("" when they can), and the record."""
        loaded = self.a.store.read(task)
        if not self.repos:
            return OFF, None
        if not loaded or loaded[0].get("type") != "task":
            return f"`{task}` 기록을 찾을 수 없어요.", None
        doc, body = loaded
        if not self.a.people.is_person(user, doc.get("owner")) or doc.get("owner") not in self.owners():
            return NOT_OWNER, None
        if doc.get("status") not in STARTABLE:
            return NOT_OPEN.format(task=task, status=doc.get("status")), None
        if self.jobs.active(task):
            return RUNNING.format(task=task), None
        text = brief(doc, body)
        if len(text) > MAX_BRIEF:
            return TOO_LONG.format(task=task, limit=f"{MAX_BRIEF:,}"), None
        if textguard.holds_secret(text):
            return SECRET.format(task=task), None
        return "", loaded

    def card(self, doc: dict, body: str) -> Card:
        text, task = brief(doc, body), doc["id"]
        lines = [f"저장소: {', '.join(self.repos)}. 공개 저장소면 코드와 PR을 누구나 볼 수 있어요.",
                 "아래 글만 Claude Code에 넘겨요. 여기서 나눈 대화는 넘어가지 않아요."]
        if cards._outside_lines(body):
            lines.append("바깥 자료를 읽고 만든 업무예요. 시키지 않은 말이 섞이지 않았는지 봐 주세요.")
        many = len(self.repos) > 1
        starts = [Button(f"{repo}에서 시작" if many else "이대로 시작", cards.DEV_GO,
                         cards.stamped(f"{task}|{repo}", fingerprint(text, repo)), "primary") for repo in self.repos]
        return Card(f"{task} 개발을 시작할까요?", f"**이 내용으로 개발을 시작할까요?** `{task}`",
                    (*lines, f"```\n{text}\n```"), (*starts, Button("취소", cards.DEV_CANCEL, task)))

    def offer(self, task: str, user: str) -> tuple[str, str]:
        """Post the confirm card. (what to tell the person, "" when the card says it all; the channel)"""
        why, loaded = self._refusal(task, user)
        if why:
            return why, ""
        channel = self.a.config().dev_channel or self.default_channel()
        self.a.messenger.post(channel, self.card(*loaded))
        return "", channel

    def ask(self, task: str, click: Click) -> str:
        why, channel = self.offer(task, click.user)
        self.a.messenger.reply_private(click, why or f"<#{channel}>에 확인 카드를 올렸어요.")
        return "refused" if why else "asked"

    def cancel(self, task: str, click: Click) -> str:
        loaded = self.a.store.read(task)
        if not loaded or not self.a.people.is_person(click.user, loaded[0].get("owner")):
            self.a.messenger.reply_private(click, NOT_OWNER)
            return "denied"
        self.a.redraw(click.channel, click.message, Card(f"{task} 개발 취소", f"`{task}` 개발을 시작하지 않았어요."))
        return "cancelled"

    # ------------------------------------------------------------------ the start

    def go(self, task: str, click: Click) -> str:
        value = click.value   # "TASK-0001|<repo>~<fingerprint>"; actions.py passes a stamped button's record
        repo = value.partition("|")[2].partition(cards.STAMP)[0]
        why, loaded = self._refusal(task, click.user)
        if not why and repo not in self.repos:
            why = OFF
        if why:
            self.a.messenger.reply_private(click, why)
            return "refused"
        doc, body = loaded
        text = brief(doc, body)
        if value.partition(cards.STAMP)[2] != fingerprint(text, repo):   # a card without a stamp starts nothing either
            return self.a._outdated(click, self.card(doc, body))
        job = {"id": secrets.token_hex(6), "task": task, "repo": repo, "user": click.user, "channel": click.channel,
               "message": click.message, "thread": "", "state": "requested", "seq": 0,
               "at": self.a.clock().timestamp()}
        if not self.jobs.add(job):
            self.a.messenger.reply_private(click, RUNNING.format(task=task))
            return "refused"
        try:
            self._write(job, doc, text)
        except OSError:
            log.exception("could not write the dev request of %s", task)
            self.jobs.set(job["id"], state="failed")
            self.a.messenger.reply_private(click, "요청을 남기지 못했어요. 봇 로그를 확인해 주세요.")
            return "failed"
        self.a.redraw(click.channel, click.message,
                      self.card(doc, body).closed(f"시작을 요청함 — {self.a._stamp()}"))
        try:
            thread = self.a.messenger.open_thread(click.channel, click.message, f"{task} 개발") or ""
            self.jobs.set(job["id"], thread=thread)
        except Exception:   # the news then goes to the channel
            log.warning("could not open a thread for %s", task, exc_info=True)
        if doc.get("status") == "open":
            res = self.a.store.update(task, {"status": "doing"}, message=f"records: {task} doing by {doc['owner']}")
            if not res.ok:
                log.warning("could not set %s to doing: %s", task, res.errors)
        return "ok"

    def _write(self, job: dict, doc: dict, text: str) -> None:
        folder = self.folder / "requests"
        folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "events").mkdir(exist_ok=True)
        data = {"id": job["id"], "task": job["task"], "repo": job["repo"], "title": str(doc.get("title", "")),
                "text": text, "at": job["at"]}
        part = folder / f".{job['id']}.part"   # the host takes only *.json: never a half-written one
        part.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(part, folder / f"{job['id']}.json")

    # ------------------------------------------------------------------ the news

    def poll(self) -> int:
        """Post what the host program wrote, oldest first; the number posted. An event is removed once it is posted,
        so what came while the bot was off is posted when it is back."""
        posted = 0
        for path in sorted((self.folder / "events").glob("*.json"), key=self._order):
            event = self._read(path)
            job = self.jobs.get(event["id"]) if event else None
            if job is None or event["seq"] <= job["seq"]:   # not ours, or posted before a stop
                path.unlink(missing_ok=True)
                continue
            self._tell(job, self.say(event, job))   # a failure keeps the file: the next poll tries again
            state = {"started": "started", "question": "started", "late": "started"}.get(event["kind"], event["kind"])
            self.jobs.set(job["id"], seq=event["seq"], state=state)
            path.unlink(missing_ok=True)
            posted += 1
        for job in self.jobs.unanswered(self.a.clock().timestamp() - NO_ANSWER):
            try:   # removed by us: the host never saw it. Gone already: it was taken, and its word is on the way
                (self.folder / "requests" / f"{job['id']}.json").unlink()
            except FileNotFoundError:
                continue
            self.jobs.set(job["id"], state="failed")
            self._tell(job, NO_RUNNER)
        return posted

    @staticmethod
    def _order(path: Path) -> tuple[str, int]:
        job, _, seq = path.stem.partition("-")
        return job, int(seq) if seq.isdigit() else 0

    @staticmethod
    def _read(path: Path) -> dict | None:
        try:
            event = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(event["id"], str) and isinstance(event["seq"], int) and event["kind"] in SAY:
                return event
        except (OSError, ValueError, KeyError, TypeError):
            pass
        log.warning("unreadable dev event %s", path.name)
        return None

    def say(self, event: dict, job: dict) -> str:
        text = textguard.visible(str(event.get("text") or "")).strip()[:600]
        if textguard.holds_secret(text):
            text = "(비밀값처럼 보이는 것이 있어 가렸어요. Orca에서 봐 주세요.)"
        url = str(event.get("url") or "")
        said = SAY[event["kind"]].format(url=url if PR_URL.fullmatch(url) else "(PR 주소를 읽지 못했어요)",
                                         text=cards.no_link(text), task=job["task"])
        return f"{self.a.messenger.mention(job['user'])} {said}" if event["kind"] != "started" else said

    def _tell(self, job: dict, text: str) -> None:
        self.a.messenger.post(job["thread"] or job["channel"], text)


SAY = {
    "started": "시작했어요. Orca에서 `{text}`을(를) 열면 하는 일이 보여요.",
    "question": "멈춰서 기다리고 있어요. Orca에서 답해 주세요.\n{text}",
    "done": "다 됐어요: {url}\n{text}\nPR을 보고 괜찮으면 직접 병합하고, `{task}` 카드에서 [완료]를 눌러 주세요.",
    "late": "두 시간이 넘었는데 아직 하고 있어요. Orca에서 한번 봐 주세요.",
    "refused": "시작하지 않았어요. {text}",
    "gone": "Orca에서 작업이 닫혔어요. 다시 하려면 [개발 시작]을 눌러 주세요.",
}
