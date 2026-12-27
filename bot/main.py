"""Entry point: load settings, wire the parts, hand over to the chat platform's adapter.

    python -m bot.main            # reads .env in the current directory if present

`Secretary` holds the message flows (receipt, transcript, task, approval, question);
it is plain Python with a `Messenger` and the agent injected, so tests drive it with fakes.
"""
from __future__ import annotations

import collections
import contextlib
import dataclasses
import datetime as dt
import hashlib
import importlib.util
import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import (calendars, cards, catchup, dm_context, drafts, flows, l1, person_settings, proactive, restart, routines,
               team_memory, team_notes, textguard, thread_tasks, transcripts)
from .actions import FAILED, Actions, fix_key
from .agent import AgentOutcome, AgentRunner, PendingQuestions, RunContext, Toolbox, build_prompt, weekday
from .config import RESTART, AppConfig, Settings, load_app_config, load_settings, read_env_file
from .dispatcher import Dispatcher, TurnQueue
from .expense_chase import ExpenseChase
from .invoices import Invoices
from .l1 import L1Error, L1Runner
from .limits import BoundedCache, Gate, GatedAgent, check_size, kind_of
from .llm import LLM
from .meter import Meter, log_path
from .messenger import MENTION, FileRef, Incoming, Messenger
from .mywork import MyWork
from .people import People
from .progress import Progress
from .router import Route, classify
from .scheduler import Scheduler
from .staff_memory import StaffTurns
from .store import RecordStore, State
from .team_flow import ChangedTeams, TeamDesk
from .whisper import IdleModel

log = logging.getLogger("aljal")

MAX_FILES = 5
PASTED = ("2,000자가 넘는 글은 Discord가 `message.txt` 파일로 바꿔서, 회의 녹취로 읽었어요. 회의 내용이 아니면 여러 메시지로 나눠 "
          "보내 주세요.")
FORWARDED = ("전달한 메시지의 글은 읽지 못해요. 내용을 복사해 붙여 넣고 무엇을 할지 함께 적어 주세요. 사진이나 PDF는 전달해도 "
             "받아요.")
HELP = ("저한테 DM으로 시키면 돼요. DM 대화는 다른 팀원에게 보이지 않고, 회사에 낼 것만 기록으로 올려요.\n"
        "• 영수증 사진을 보내면 지출로 적고 확인을 받아요.\n"
        "• 세금계산서·인보이스 PDF나 그 메일(.eml로 저장)을 보내면 지출로 적고, INV-SAAS의 서비스 관리자에게 확인을 받아요. "
        "홈택스 세금계산서 목록(.csv .xlsx)도 받아요.\n"
        "• `노트북 150만원 품의 올려줘` 처럼 말하면 품의서를 만들어 승인자에게만 보내요.\n"
        "• `@jun 견적서 금요일까지` 처럼 말하면 업무 지시를 만들어 담당자에게 보내요.\n"
        "• 스레드에서 저를 불러 `정리`라고 하면 대화 속 할 일을 한 장으로 보여 주고, [모두 만들기]를 누르면 만들어요.\n"
        "• 켜 둔 채널에서는 할 일·결정·구매로 보이는 말 아래에 '기록할까요?' 카드를 한 번 띄워요. 쓴 사람이나 언급된 "
        "사람이 누르면 그때 기록해요.\n"
        "• 회의 녹취 파일(.txt .vtt .srt)을 올리면 회의록과 할 일을 정리해요.\n"
        "• 메일 초안은 DM 카드로 드려요. 직접 보낸 뒤 [보냄]을 누르면, 며칠 뒤 답장이 왔는지 물어보고 후속 초안도 써요.\n"
        "• 법인카드 이용내역(.csv)을 보내면 영수증 없는 결제를 찾아 쓴 사람에게 물어봐요.\n"
        "• `한빛정밀 미팅 준비해줘` 처럼 말하면 지난 미팅·유효한 결정·열린 약속을 기록에서 모아요.\n"
        "• 그 밖의 질문은 지금까지의 기록에서 찾아 답해요.\n"
        "• `아침 9시 반에 브리핑 줘`, `밤 10시 이후엔 연락하지 마`, `메일은 간결하게`처럼 말하면 저장할지 물어봐요. "
        "`내 설정`으로 보고 지울 수 있어요.\n"
        "• Google 캘린더의 'iCal 형식의 비공개 주소'를 DM으로 보내면 캘린더를 읽기만 하며 연결해요. 영수증 시각 근처 "
        "일정으로 용도·함께한 사람을 제안하고, 오늘 외부 미팅이 있으면 아침 브리핑에 미팅 전 브리프를 붙여요. "
        "`캘린더`라고 하면 방법을 알려 드려요.\n"
        "• `매주 월요일 9시에 지난주 지출 합계 알려줘`처럼 말하면 등록할지 물어보고, 그 시각마다 기록에서 찾아 답해요"
        "(기록은 읽기만 해요). `반복 목록`으로 보고 `반복 취소 N`으로 멈춰요.\n"
        "• `기억해: 한빛정밀 건은 @jun이 담당`처럼 말하면 [저장]을 누른 뒤 팀 기억에 남기고, 일할 때마다 참고해요. "
        "`기억 목록`으로 보고 `잊어: 한빛정밀`로 지워요.\n"
        "• AI 팀 채널에서는 저를 불러 `노트 목록`으로 그 팀의 노트를 보고 `노트 지워: 한빛정밀`로 지워요.\n"
        "• `내 할 일`이라고 하면 오늘·이번 주 할 일, 승인할 것, 남은 초안을 보여 줘요. 월요일 아침에는 주간 정리를 보내요.\n"
        "• 채널에서 저를 불러 `놓친 거`라고 하면 마지막으로 말한 뒤(최대 7일)의 대화 요약, AI 직원이 한 일, 그사이 바뀐 기록을 DM으로 보내요.")


def whisper_transcriber(model_name: str, words: Callable[[], list[str]] | None = None) -> Callable[[Path], str] | None:
    """A transcribe(path) function when faster-whisper is installed, else None.
    `words` gives the names to spell right (transcripts.vocabulary), read again for every file."""
    if importlib.util.find_spec("faster_whisper") is None:
        return None

    def load():
        from faster_whisper import WhisperModel   # imported and built only when audio arrives
        return WhisperModel(model_name, device="cpu", compute_type="int8")
    holder = IdleModel(load)   # dropped again after 10 idle minutes

    def transcribe(path: Path) -> str:
        def run(model) -> str:
            try:
                names = words() if words else []
            except Exception:  # a broken register must not stop the transcription
                log.exception("could not build the transcription word list")
                names = []
            options = transcripts.whisper_options(model.transcribe, names)
            segments, _ = model.transcribe(str(path), language="ko", vad_filter=True, **options)
            return "\n".join(f"[{int(s.start) // 60:02d}:{int(s.start) % 60:02d}] {s.text.strip()}" for s in segments)
        return holder.use(run)
    return transcribe


def decode_text(data: bytes) -> str | None:
    """The text of a transcript file, or None when the bytes are not text (a renamed image or document)."""
    # UTF-16 only with its mark: without one, any bytes of even length "decode" into noise
    encodings = ("utf-16",) if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp949")
    for enc in encodings:
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = data.decode("utf-8", errors="replace")
    odd = sum(1 for c in text if c == "\ufffd" or (c < " " and c not in "\t\n\r\f"))
    return None if "\x00" in text or odd > max(10, len(text) // 20) else text


class Secretary:
    def __init__(self, settings: Settings, store: RecordStore, people: People, messenger: Messenger,
                 agent: AgentRunner, actions: Actions, questions: PendingQuestions, config: Callable[[], AppConfig],
                 transcriber: Callable[[Path], str] | None = None, l1_runner: L1Runner | None = None):
        self.settings = settings
        self.store = store
        self.people = people
        self.messenger = messenger
        self.agent = agent
        self.l1 = l1_runner or L1Runner(settings)   # single structured-output calls (bot/l1.py)
        self.actions = actions
        self.questions = questions
        self.config = config
        self.transcriber = transcriber
        self._downloads = Gate(settings.download_concurrency)
        self._seen: collections.OrderedDict = collections.OrderedDict()
        self._seen_lock = threading.Lock()
        self._reading: set[str] = set()   # sha256 of the files being read right now (claim)
        self._progress: BoundedCache = BoundedCache(512)   # (channel, message) -> Progress, while its flow runs
        actions.on_fix = self.start_fix
        actions.threads.redo = self.redo_thread_tasks
        actions.mail.write = self.write_followup
        actions.proactive.record = self.record_offer
        self.chase = ExpenseChase(self)
        actions.match.refused = self.chase.refused
        self.invoices = Invoices(self)
        self.mywork = MyWork(store, people, messenger, actions.state.path, lambda: self.config().now())
        self.recent = dm_context.RecentDMs(actions.state.path)   # the last DM ask exchanges, for follow-ups
        self.team: TeamDesk | None = None   # team mode (team_flow.py): set by build on the Discord core
        self.changed_teams: ChangedTeams | None = None   # the same core's: aljal.toml's teams changed since the start

    # ------------------------------------------------------------------ plumbing

    def say(self, route_or_channel, text: str, reply_to: str | None = None) -> None:
        if isinstance(route_or_channel, Route):
            channel, reply_to = route_or_channel.channel, route_or_channel.reply_to
        else:
            channel = route_or_channel
        self.messenger.post(channel, text, reply_to)

    def fetch(self, f: FileRef, kind: str | None = None) -> bytes:
        """The one door for attachment bytes: at most `download_concurrency` at once, and a size cap per kind.
        Raises what messenger.download raises (OSError, ValueError, PermissionError)."""
        kind = kind or kind_of(f)
        cap = check_size(f, kind)
        self._downloads.enter()
        try:
            data = self.messenger.download(f)
        finally:
            self._downloads.leave()
        if len(data) > cap:
            raise ValueError(f"file is larger than {cap // (1024 * 1024)} MB")
        return data

    def read_text(self, f: FileRef) -> str | None:
        """An uploaded text file's text, None when it is no text. Raises what `fetch` raises."""
        return decode_text(self.fetch(f, "text"))

    def fetch_to(self, f: FileRef, dest: Path, kind: str | None = None) -> None:
        """Like fetch, but straight to the file `dest` where the adapter can stream (audio), else via memory."""
        kind = kind or kind_of(f)
        cap = check_size(f, kind)
        stream = getattr(self.messenger, "download_to", None)
        self._downloads.enter()
        try:
            if stream is not None:
                stream(f, dest, cap)
                return
            data = self.messenger.download(f)
        finally:
            self._downloads.leave()
        if len(data) > cap:
            raise ValueError(f"file is larger than {cap // (1024 * 1024)} MB")
        dest.write_bytes(data)

    def _first_time(self, route: Route) -> bool:
        key = (route.channel, route.id)
        with self._seen_lock:
            if key in self._seen:
                return False
            self._seen[key] = True
            while len(self._seen) > 2000:
                self._seen.popitem(last=False)
        return True

    @contextlib.contextmanager
    def claim(self, sha: str):
        """Hold a file's bytes while they are read: the same file sent twice at once must not be read (and paid
        for) twice, nor one reading discard the attachment the other is using. Yields False when it is held."""
        with self._seen_lock:
            mine = sha not in self._reading
            self._reading.add(sha)
        try:
            yield mine
        finally:
            if mine:
                with self._seen_lock:
                    self._reading.discard(sha)

    def take_files(self, route: Route, files: list[FileRef]) -> list[FileRef]:
        """The first MAX_FILES of them; the person is told about the rest instead of losing them silently."""
        if len(files) > MAX_FILES:
            self.say(route, f"한 번에 {MAX_FILES}개까지만 읽어요. 나머지 {len(files) - MAX_FILES}개는 다시 보내 주세요.")
        return files[:MAX_FILES]

    def each_file(self, route: Route, files: list[FileRef], read: Callable[[FileRef], None]) -> None:
        """`read` for each file: one that breaks is named and the others are still read."""
        for f in self.take_files(route, files):
            try:
                read(f)
            except Exception:
                log.exception("reading a file failed (%s)", route.kind)
                self.say(route, f"`{l1.one_line(f.name, 80) or '파일'}`을(를) 처리하다가 문제가 생겼어요. "
                                "잠시 뒤에 그 파일만 다시 보내 주세요.")

    def _react(self, route: Route) -> None:
        """Acknowledge the request at once (progress.py): a reaction, or a short message where there are none.
        Every flow that downloads or runs the model calls this first."""
        self._progress_for(route).ack()

    def _progress_for(self, route: Route) -> Progress:
        key = (route.channel, route.id)
        with self._seen_lock:
            progress = self._progress.get(key)
            if progress is None:
                progress = self._progress[key] = Progress(self.messenger, route.channel, route.reply_to, route.id)
        return progress

    def _reply(self, route: Route, ctx: RunContext, text: str) -> None:
        """The agent's answer: in place of the status message where the platform can edit it, else a new message."""
        if not ctx.progress.done(text):
            self.say(route, text)

    def _who(self, route: Route):
        person = self.people.by_user(route.user)
        if person is None:
            column, listed = self.messenger.id_column, self.people.mentions(route.user)
            if route.is_dm and (why := self.people.clash(route.user)):
                self.say(route, why)
                return None
            if listed is not None and (not route.is_dm or self.people.who(route.user)):
                # others read a channel, and there a leaver gets a stranger's answer; in a DM no help that is not true
                ask = "봇을 관리하는 분에게" if route.is_dm else "등록하는 방법은 저에게 DM으로"
                self.say(route, f"{self.messenger.mention(route.user)} 님을 아직 몰라요. {ask} 물어봐 주세요.")
                return None
            if listed is None:
                how = ("구성원 명단이 아직 없어요. 봇을 설치한 분이 회사 레포에서 `python3 scripts/new.py people --title "
                       f"\"구성원\" --owner @<내 핸들> --by human`으로 만들고 `{column}` 칸에 `{route.user}`를 적어 주면")
            elif listed:
                how = (f"`records/inventory/INV-PEOPLE.md`에 `{route.user}`가 있지만 그 줄을 읽지 못했어요. "
                       "`python3 scripts/validate.py`가 알려 주는 칸을 고치면")
            else:
                how = f"`records/inventory/INV-PEOPLE.md`의 `{column}` 칸에 `{route.user}`를 적어 주면"
            self.say(route, f"{self.messenger.mention(route.user)} 님을 아직 몰라요. {how} 그때부터 도울게요.")
        return person

    def _handles(self, text: str) -> str:
        def sub(m: re.Match) -> str:
            h = self.people.handle_for(m.group(1))
            return h or f"<@{m.group(1)}>(INV-PEOPLE에 없음)"
        return MENTION.sub(sub, text)

    def _ctx(self, route: Route, person, flow: str, **kw) -> RunContext:
        progress = self._progress_for(route)

        def say(text: str) -> None:   # a question to the person: the next status goes below it
            progress.interrupted()
            self.say(route, text)
        work = self.actions.work
        return RunContext(flow=flow, requester=person.handle, requester_user=route.user, channel=route.channel,
                          thread=route.thread, today=self.config().today(), platform=self.messenger.name,
                          say=say, progress=progress, private=route.is_dm,
                          made=lambda doc_id: work.made(work.message_key(route.channel, route.id), doc_id), **kw)

    def _prompt(self, flow: str, **values) -> str:
        if flows.tier(flow) == flows.L1:
            prompt = self.l1.prompt(flow, self.messenger.name, **values)
        else:
            prompt = build_prompt(flow, platform=self.messenger.name, **values)
        if flow in person_settings.TONE_FLOWS:   # the person's mail tone (person_settings.py)
            who = values.get("who")
            prompt += person_settings.tone_note(who, self.actions.prefs.get(who).mail_tone)
        return prompt

    def toolbox(self, ctx: RunContext) -> Toolbox:
        """The agent's guarded write tools, for L1 flows that write from a parsed answer."""
        return Toolbox(self.store, self.people, self.config(), ctx, self.questions, self.settings.ask_timeout)

    def l1_expense(self, ctx: RunContext, prompt: str, owner_of: Callable[[l1.Expense], str | None],
                   said: str) -> AgentOutcome:
        """One L1 call reads the receipt or invoice; the code creates the expense draft (or nothing).
        `owner_of` picks the owner from the answer, and may ask the person (outside the L1 gate); None: no owner.
        `said` is the person's message, mentions as handles."""
        try:
            answer = self.l1.run(ctx.flow, prompt, ctx, l1.Expense)
        except L1Error as e:
            return AgentOutcome(False, str(e), ctx.created, ctx.updated)
        x = l1.as_said(answer, said, self.people)
        owner = ctx.requester if l1.unusable(x) else owner_of(x)
        if owner is None:
            return AgentOutcome(False, "누구의 지출인지 몰라서 기록하지 않았어요. `@담당 이 증빙 기록해줘`처럼 "
                                       "말하며 다시 보내 주세요.", ctx.created, ctx.updated)
        cfg = self.config()
        _, lines = l1.expense(self.toolbox(ctx), x, owner, approvals=l1.candidate_approvals(self.store, owner),
                              threshold=cfg.approval.threshold,
                              suggest=self.store.suggest)
        if ("owner" in answer.from_message and answer.owner not in (None, owner) and "owner" not in x.from_message
                and ctx.created):
            lines.append(f"메시지에 다른 사람이 썼다는 말이 없어 {owner} 지출로 적었어요. 다르면 [고칠게요]를 눌러 주세요.")
        # the lines quote the receipt (merchant, reason, notes)
        return AgentOutcome(bool(ctx.created), cards.no_link("\n".join(lines)), ctx.created, ctx.updated)

    def finish(self, route: Route, ctx: RunContext, outcome) -> None:
        """Send the cards for every record the agent made or changed, then its reply, then the DM offers."""
        route.made += ctx.created + ctx.updated
        notes = self._send_cards(ctx)
        said = outcome.text if ctx.dm is None else self._by_dm(ctx, outcome)
        self._reply(route, ctx, "\n".join([said] + notes))
        self._offer(ctx)

    def _by_dm(self, ctx: RunContext, outcome) -> str:
        """The answer sent to the person's DM, and what the channel is told instead: only what code knows."""
        kinds = {"MTG": "회의록", "EXT": "외부 미팅 기록", "DEC": "결정", "TASK": "할 일"}
        made: dict[str, list[str]] = {}
        for i in ctx.created:
            made.setdefault(kinds.get(i.split("-")[0], "기록"), []).append(f"`{i}`")
        lines = [", ".join(f"{kind} {len(ids)}건 ({', '.join(ids)})" for kind, ids in made.items()) + "을 만들었어요."
                 if made else "만든 기록이 없어요."]
        if not outcome.ok:
            lines.append("녹취를 끝까지 처리하지 못했어요.")
        try:
            ctx.dm(outcome.text)
            lines.append("확인 카드와 자세한 내용은 DM으로 보냈어요.")
        except Exception:
            log.exception("could not send %s the summary of a transcript", ctx.requester)
            lines.append("정리한 내용을 알려 드릴 DM을 보내지 못했어요. 봇의 DM을 받을 수 있는지 확인해 주세요.")
        return "\n".join(lines)

    def finish_cards(self, ctx: RunContext) -> list[str]:
        """`finish` without the reply (a staff turn posts its own, staff_runner.py): the cards and the DM offers.
        Returns the notes about cards that could not go out, for the caller to post."""
        notes = self._send_cards(ctx)
        self._offer(ctx)
        return notes

    def _send_cards(self, ctx: RunContext) -> list[str]:
        notes = []
        for doc_id, before in ctx.handed.items():
            self.actions.take_card(doc_id, before)
        for doc_id in dict.fromkeys(ctx.created + ctx.updated):
            try:
                result = self.actions.send_card(doc_id)
            except Exception:  # the record is saved: say so, or the person sends the file again
                log.exception("card of %s failed", doc_id)
                notes.append(f"`{doc_id}`은(는) 기록했는데 확인 카드를 보내지 못했어요. 파일을 다시 보낼 필요는 없어요.")
                continue
            if result.startswith("no_id:"):
                who = result.split(":", 1)[1]
                if why := self.people.unreachable_by(who):
                    notes.append(f"`{doc_id}` 확인 카드를 {who}에게 보내지 못했어요. {why}")
                    continue
                notes.append(f"{who}의 {self.messenger.id_column}가 INV-PEOPLE에 없어서 `{doc_id}` 확인 카드를 "
                             "보내지 못했어요."
                             + (" 승인자는 `aljal.toml`의 `[approval]`에서 정해요. 고친 뒤 이 품의를 다시 올려 달라고 해 주세요."
                                if doc_id.startswith("APR-") else ""))
        return notes

    def _offer(self, ctx: RunContext) -> None:
        if self.people.by_user(ctx.requester_user) is None:   # they left while the work ran: only they could press these
            log.info("no offers for %s, who is not a current person of INV-PEOPLE", ctx.requester)
            return
        self.offer_open_items(ctx)
        self.offer_settings(ctx)
        self.offer_notes(ctx)
        self.offer_drafts(ctx, self.reply_drafts(ctx))

    def offer_open_items(self, ctx: RunContext) -> None:
        """DM the person the agent worked for one triage card per meeting it left items open in."""
        for meeting, items in ctx.open_items.items():
            try:
                self.actions.triage.offer(meeting, items, ctx.requester, ctx.requester_user)
            except Exception:  # the minutes are saved; a failed card only loses the buttons
                log.exception("triage card for %s failed", meeting)

    def offer_settings(self, ctx: RunContext) -> None:
        """DM the person a [저장] [건너뛰기] card for each setting the agent proposed (person_settings.py)."""
        try:
            person_settings.offer(self.actions.prefs, self.messenger, ctx.requester, ctx.requester_user, ctx.settings,
                                  self.config().brief.time)
        except Exception:  # the answer went out; only the card is lost
            log.exception("settings card for %s failed", ctx.requester)

    def offer_notes(self, ctx: RunContext) -> None:
        """A [저장] [취소] card in the thread for each team note a staff turn left after outside text
        (team_notes.py); only the person who gave the work saves it."""
        try:
            team_notes.offer(self.actions.memory.db, self.messenger, ctx)
        except Exception:  # the answer went out; only the cards are lost
            log.exception("team note cards of %s failed", ctx.staff)

    def reply_drafts(self, ctx: RunContext) -> set[str]:
        """For every external meeting the agent recorded: a reply mail draft (never sent), and a DM card saying
        where, with [보냄]. Returns the drafts it sent a card for."""
        carded: set[str] = set()
        for doc_id in dict.fromkeys(ctx.created):
            loaded = self.store.read(doc_id)
            if not loaded or loaded[0].get("type") != "external-meeting":
                continue
            written = [p for p in ctx.drafts if Path(p).name.startswith(f"{doc_id}-mail")]
            if not written:   # the agent did not write it in the same run: one L1 call just for the mail
                rel = self.reply_draft(ctx, doc_id)
                written = [rel] if rel else []
            for rel in written:
                self._draft_card(ctx, rel, f"`{doc_id}` 회신 메일 초안을 `{rel}`에 써 뒀어요. 보내지는 않았어요. "
                                           "읽고 고친 뒤 직접 보내 주세요.")
                carded.add(rel)
            if written:
                continue
            try:
                self.messenger.send_dm(ctx.requester_user, f"`{doc_id}` 회신 메일 초안은 쓰지 못했어요. 필요하면 "
                                                           f"`{doc_id} 회신 메일 초안 써줘`라고 말해 주세요.")
            except Exception:  # only the note is lost
                log.exception("could not tell %s about the draft of %s", ctx.requester, doc_id)
        return carded

    def reply_draft(self, ctx: RunContext, doc_id: str) -> str | None:
        """The reply mail of an external meeting, from the record and its transcript (L1). Its path, or None."""
        follow = RunContext(flow="reply_draft", requester=ctx.requester, requester_user=ctx.requester_user,
                            channel=ctx.channel, thread=ctx.thread, today=ctx.today, platform=ctx.platform,
                            say=ctx.say, tags=ctx.tags, usages=ctx.usages)   # a staff turn's: metered as the turn
        transcript = self.store.root / ctx.attachment if ctx.attachment else None
        prompt = self._prompt("reply_draft", who=ctx.requester, doc_id=doc_id, today=ctx.today,
                              weekday=weekday(ctx.today), record=l1.file_text(self.store.path_of(doc_id)),
                              transcript=l1.source_text(transcript, "transcript"))
        try:
            x = self.l1.run("reply_draft", prompt, follow, l1.MailDraft)
        except L1Error as e:
            log.warning("reply draft of %s: %s", doc_id, e)
            return None
        return l1.mail(self.toolbox(follow), x, doc_id)

    def offer_drafts(self, ctx: RunContext, done: set[str]) -> None:
        """A DM card with [보냄] for every other mail draft the agent wrote in this run (mail_followup.py)."""
        for rel in dict.fromkeys(ctx.drafts):
            if rel not in done and drafts.is_mail(rel):
                self._draft_card(ctx, rel, f"메일 초안을 `{rel}`에 써 뒀어요. 보내지는 않았어요. "
                                           "읽고 고친 뒤 직접 보내 주세요.")

    def _draft_card(self, ctx: RunContext, rel: str, intro: str) -> None:
        try:
            self.actions.mail.offer(ctx.requester_user, rel, intro)
        except Exception:  # the draft is saved; only the card is lost
            log.exception("could not send %s the card of %s", ctx.requester, rel)

    def write_followup(self, rel: str, meta: dict, user: str, channel: str) -> str | None:
        """[후속 초안] pressed: the agent writes a follow-up of a sent mail in drafts/. Returns its path."""
        person = self.people.by_user(user)
        if person is None:
            return None
        cfg = self.config()
        source = str(meta.get("source") or "")
        if source in ("slack", "discord", "telegram", "kakaowork", "teams", "naverworks", ""):   # a draft with no record behind it: same kind of name
            source = self.messenger.name
        name = drafts.followup_name(rel) if source == self.messenger.name else ""
        ctx = RunContext(flow="mail_followup", requester=person.handle, requester_user=user, channel=channel,
                         thread=None, today=cfg.today(), platform=self.messenger.name,
                         say=lambda t: self.messenger.send_dm(user, t))
        record = None if name else self.store.path_of(source)
        prompt = self._prompt("mail_followup", who=person.handle, path=rel, sent_at=meta.get("sent_at") or "-",
                              days=cfg.mail_followup_days, today=ctx.today, weekday=weekday(ctx.today),
                              mail=l1.file_text(self.store.root / rel),
                              record=l1.source_text(record, "record", f' id="{source}"'))
        try:
            x = self.l1.run("mail_followup", prompt, ctx, l1.MailDraft)
        except L1Error as e:
            log.warning("no follow-up draft for %s: %s", rel, e)
            return None
        written = l1.mail(self.toolbox(ctx), x, source, name)
        if not written:
            log.warning("no follow-up draft for %s", rel)
        return written

    # ------------------------------------------------------------------ entry

    def take_answer(self, msg: Incoming) -> bool:
        """Give `msg` to the run that waits for it (ask_user); False: nobody does, it is an ordinary message. Adapters
        call this as messages arrive, before any queue: runs that wait keep the workers. It takes the answer in one
        step, so what follows an answer is not taken for one, and it sends nothing itself, so it never waits."""
        if msg.forwarded:   # somebody else's words
            return False
        route = classify(msg, waiting=self.questions.waiting)
        if route is None or route.kind != "answer" or (self.team is not None and self.team.claims(msg)):
            return False   # also an order or a stop word for the staff while the question waits
        if not self._first_time(route):   # delivered twice
            return True
        if not self.questions.answer(route.channel, route.thread, route.user, self._handles(route.text)):
            with self._seen_lock:   # somebody else's word came first: an ordinary message after all
                self._seen.pop((route.channel, route.id), None)
            return False
        log.info("event answer from %s in %s", route.user, route.channel)
        if route.skipped:
            self.actions.background(lambda: self._say_skipped(route))
        return True

    def _say_skipped(self, route: Route) -> None:
        names = ", ".join(f"`{l1.one_line(n, 60) or '파일'}`" for n in route.skipped[:5])
        self.say(route, f"함께 올린 {names}은(는) 이번에 처리하지 않았어요. 따로 보내 주세요.")

    def on_message(self, msg: Incoming | None) -> str | None:
        if msg is None:
            return None
        if self.team is not None:
            msg = self.team.unpasted(msg)
        route = self.team.route(msg) if self.team is not None else None   # a staff turn (team_flow.py)
        team_file = route is None and self.team is not None and self.team.takes_file(msg)
        if msg.forwarded and not msg.files:
            if msg.is_dm or (self.team is not None and self.team.hears(msg)):
                route = Route.of(msg, "forward")
        elif route is None:
            # a secret calendar address where an owner's text goes to the staff: the bot's to warn about, as if addressed
            ours = team_file or (self.team is not None and calendars.address_in(msg.text) and self.team.hears(msg))
            route = classify(dataclasses.replace(msg, addressed=True) if ours else msg,
                             waiting=self.questions.waiting, receipt_channels=self.settings.receipt_channels,
                             proactive_channels=self.settings.proactive_channels)
        if route is None and self.changed_teams is not None and self.changed_teams.tell(msg):
            return None
        if route is None and self.team is not None and self.team.turns_away(msg):
            route = Route.of(msg, "team")   # `take` says once that only owners give work
        if route is None or not self._first_time(route):
            return None
        log.info("event %s from %s in %s", route.kind, route.user, route.channel)
        work = self.actions.work
        noted = work.during(route.kind, work.message_key(route.channel, route.id), user=route.user,
                            channel=route.channel, reply_to=route.reply_to) \
            if route.kind in restart.FLOWS else contextlib.nullcontext()
        try:
            if route.skipped:
                self._say_skipped(route)
            with noted:
                getattr(self, f"flow_{route.kind}")(route)
        except Exception:  # the person still gets an answer; the details go to the log
            log.exception("flow %s failed", route.kind)
            self.say(route, "처리하다가 문제가 생겼어요. 잠시 뒤에 다시 해 주세요.")
        finally:
            with self._seen_lock:
                self._progress.pop((route.channel, route.id), None)
        if team_file:
            self.team.tell_file(route)
        return route.kind

    # ------------------------------------------------------------------ flows

    def flow_team(self, route: Route) -> None:
        """A message team mode claimed: a staff member's turn (team_flow.py)."""
        self.team.take(route)

    def flow_forward(self, route: Route) -> None:
        if self._who(route):
            self.say(route, FORWARDED)

    def flow_answer(self, route: Route) -> None:
        self.questions.answer(route.channel, route.thread, route.user, self._handles(route.text))

    def flow_help(self, route: Route) -> None:
        self.say(route, HELP)

    def flow_settings(self, route: Route) -> None:
        """`내 설정`: the person's own settings by DM, with a button to clear each (person_settings.py)."""
        person = self._who(route)
        if not person:
            return
        prefs = self.actions.prefs.get(person.handle)
        self.messenger.send_dm(route.user, person_settings.settings_card(
            person.handle, prefs, self.config().brief.time, calendar=self.actions.calendars.state(person.handle)))
        if not route.is_dm:
            self.say(route, "설정은 DM으로 보냈어요.")

    def flow_calendar(self, route: Route) -> None:
        """A secret iCal address, or `캘린더`: code only, the message never reaches the agent (calendars.py)."""
        calendars.on_message(self, route)

    def flow_memory(self, route: Route) -> None:
        """`기억해: ...`, `잊어: ...`, `기억 목록`: code only; a button press writes records/memory.md (team_memory.py)."""
        team_memory.on_message(self, route)

    def flow_notes(self, route: Route) -> None:
        """`노트 목록`, `노트 지워: ...` in a team's channel: code only; a button press writes the notes (team_notes.py)."""
        team_notes.on_message(self, route)

    def flow_mywork(self, route: Route) -> None:
        """`내 할 일`: the person's view as a message here, and their home tab or pinned DM refreshed (mywork.py)."""
        person = self._who(route)
        if not person:
            return
        self._react(route)
        view = self.mywork.view(person.handle)
        if route.is_dm:
            self.messenger.post(route.channel, view, route.reply_to)
        else:
            self.messenger.send_dm(route.user, view)
            self.say(route, "내 할 일은 DM으로 보냈어요.")
        try:
            self.mywork.refresh(person.handle, route.user, create=False)
        except Exception:  # the answer went out; the home view catches up on its next refresh
            log.exception("home view of %s failed", person.handle)

    def flow_routine(self, route: Route) -> None:
        """A request on a schedule, `반복 목록`, `반복 취소 N`: code only (routines.py)."""
        routines.on_message(self, route)

    def run_routine(self, r: routines.Routine) -> None:
        """The scheduler's run of a routine: the ask flow with read tools only, the answer to DM or its channel."""
        user = self.people.user_for(r.handle)
        if not user:
            return
        state, told = self.actions.state, f"routine_gone:{r.id}"
        reached = not r.channel or self.messenger.reaches(r.channel)
        if reached is False:   # before the model runs: nobody could read its answer
            if not state.was_sent(told):
                self.messenger.send_dm(user, routines.gone_text(r))
                state.mark_sent(told)
            return
        if reached:   # not when the messenger did not answer (None)
            state.unmark_sent(told)
        now = self.config().now()
        target = r.channel or user
        ctx = RunContext(flow="routine", requester=r.handle, requester_user=user, channel=target, thread=None,
                         today=now.date(), platform=self.messenger.name, private=not r.channel)
        prompt = self._prompt("routine", who=r.handle, today=ctx.today, weekday=weekday(ctx.today),
                              time=now.strftime("%H:%M"), schedule=r.schedule.describe(), text=r.text)
        outcome = self.agent.run(prompt, ctx)
        text = routines.result_text(r, outcome.text)
        if r.channel:
            try:
                self.messenger.post(r.channel, text)
                return
            except Exception:
                log.exception("routine %s could not post in %s", r.id, r.channel)
            text = f"채널에 올리지 못해서 여기로 보내요. 제가 그 채널에 들어가 있는지 확인해 주세요.\n{text}"
        self.messenger.send_dm(user, text)

    def flow_catchup(self, route: Route) -> None:
        """`놓친 거`: the channel since the person last spoke, summarized, and the records changed since (catchup.py)."""
        catchup.on_message(self, route)

    def flow_unsupported(self, route: Route) -> None:
        if not self._who(route):
            return
        self.say(route, "이 파일은 아직 다룰 수 없어요. 영수증 사진, 세금계산서·인보이스 PDF나 메일(.eml), "
                        "회의 녹취(.txt .vtt .srt), 카드 이용내역·홈택스 세금계산서 목록(.csv)을 올려 주세요.")

    def find_expense_by_sha(self, sha: str) -> str | None:
        return next((e.get("id") for e in self.store.all_of("expense") if e.get("sha256") == sha), None)

    def flow_receipt(self, route: Route) -> None:
        person = self._who(route)
        if not person:
            return
        self._react(route)
        cfg = self.config()
        day = dt.datetime.fromtimestamp(route.time, cfg.tz).date() if route.time else cfg.today()

        def read(f: FileRef) -> None:
            # [사진 보낼게요]: the first photo that is that card payment's receipt; until then it waits
            target = self.chase.photo_target(route.user) if route.is_dm else None
            if not (target and self.chase.attach_photo(route, person, target, f)):
                self._receipt(route, person, f, day)
        self.each_file(route, route.files, read)

    def _receipt(self, route: Route, person, f: FileRef, day: dt.date) -> None:
        cfg = self.config()
        try:
            data = self.fetch(f, "image")
        except (OSError, ValueError, PermissionError) as e:
            log.warning("download failed: %s", e)
            self.say(route, f"파일을 받지 못했어요: {e}")
            return
        sha = hashlib.sha256(data).hexdigest()
        with self.claim(sha) as mine:
            if not mine:
                self.say(route, "같은 사진을 지금 읽고 있어요. 같은 사진은 한 번만 기록해요.")
                return
            dup = self.find_expense_by_sha(sha)
            if dup:
                self.say(route, f"이미 등록된 영수증이에요 (`{dup}`). 같은 사진은 한 번만 기록해요."
                                + self.actions.card_again(dup))
                return
            ext = (f.filetype or f.name.rsplit(".", 1)[-1] or "jpg").lower()
            rel, _ = self.store.save_attachment(data, ext, "receipts", day)
            ctx = self._ctx(route, person, "receipt", attachment=rel, sha256=sha, extra_paths=[rel])
            said = self._handles(route.text)
            try:
                prompt = self._prompt("receipt", who=person.handle, today=ctx.today, weekday=weekday(ctx.today),
                                      text=said or "(없음)", threshold=cards.won(cfg.approval.threshold),
                                      approvals=l1.approvals_prompt(self.store, person.handle),
                                      cards=l1.cards_prompt(self.store.root))
                outcome = self.l1_expense(ctx, prompt, lambda x: x.owner if "owner" in x.from_message and x.owner
                                          else person.handle, said)
            finally:
                if ctx.extra_paths:  # no record took the image
                    self.store.discard_attachment(rel)
            self.finish(route, ctx, outcome)

    def flow_card_statement(self, route: Route) -> None:
        """A card statement by DM: drafts for card payments without a receipt, one card each (expense_chase.py).
        A Hometax tax invoice list goes to invoices.py instead."""
        person = self._who(route)
        if not person:
            return
        self._react(route)

        def read(f: FileRef) -> None:
            one = dataclasses.replace(route, files=[f])
            handled, data = self.invoices.tax_list(one, person)
            if not handled:
                self.chase.statement(one, person, data=data)
        self.each_file(route, route.files, read)

    def flow_invoice(self, route: Route) -> None:
        """Tax invoice and service invoice PDFs, or a forwarded mail (.eml) with them (invoices.py)."""
        self.invoices.flow(route)

    def flow_transcript(self, route: Route) -> None:
        person = self._who(route)
        if not person:
            return
        self._react(route)

        def read(f: FileRef) -> None:
            try:
                text = self.read_text(f)
            except (OSError, ValueError, PermissionError) as e:
                self.say(route, f"파일을 받지 못했어요: {e}")
                return
            name = f.name or "transcript.txt"
            if text is None:
                self.say(route, f"`{l1.one_line(name, 80)}`은(는) 텍스트 파일이 아니라서 읽지 못했어요. 녹취를 UTF-8 "
                                "텍스트(.txt .vtt .srt)로 저장해 보내 주세요.")
                return
            self._minutes(route, person, text, name)
            if f.pasted and not transcripts.asks_minutes(route.text):
                self.say(route, PASTED)
        self.each_file(route, route.files, read)

    def _minutes(self, route: Route, person, text: str, name: str) -> None:
        """The agent writes the meeting record and its tasks from one transcript."""
        shown = l1.one_line(name, 80) or "transcript.txt"   # in the prompt and in chat: a file name is input too
        if not text.strip():
            self.say(route, f"`{shown}`에 내용이 없어요.")
            return
        if len(text) > l1.MAX_SOURCE_CHARS:
            self.say(route, f"`{shown}`이(가) 너무 길어요 ({len(text):,}자). {l1.MAX_SOURCE_CHARS:,}자까지 읽을 수 있어서, "
                            "회의별로 나눠 보내 주세요.")
            return
        text = textguard.redact(text)   # the file is committed: nothing hidden and no secret in it
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else "txt"
        ext = ext if ext in ("txt", "vtt", "srt") else "txt"
        cfg = self.config()
        data = text.encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        with self.claim(sha) as mine:
            if not mine:
                self.say(route, f"`{shown}`과(와) 같은 녹취를 지금 정리하고 있어요.")
                return
            if self._transcript_used(sha):
                self.say(route, f"`{shown}`은(는) 이미 정리한 녹취예요. 같은 녹취는 한 번만 기록해요. 빠진 것이 있으면 "
                                "`MTG-… 할 일 만들어줘`처럼 회의록 번호로 말해 주세요.")
                return
            rel, _ = self.store.save_attachment(data, ext, "transcripts", cfg.today())
            ctx = self._ctx(route, person, "transcript", attachment=rel, extra_paths=[rel],
                            outside_read=True)   # whatever the model opens: the records come from the file
            if not route.is_dm:   # the file may hold planted words: the channel sees none the model writes
                ctx.dm = lambda t: self.messenger.send_dm(route.user, t).channel
            try:
                prompt = self._prompt("transcript", who=person.handle, today=ctx.today, weekday=weekday(ctx.today),
                                      attachment=self.store.root / rel, name=shown,
                                      text=self._handles(route.text) or "(없음)")
                prompt += transcripts.speaker_note(text, person.handle)
                outcome = self.agent.run(prompt, ctx)
            finally:
                if ctx.extra_paths:
                    self.store.discard_attachment(rel)
            self.finish(route, ctx, outcome)

    def _transcript_used(self, sha: str) -> bool:
        """A record was made from these bytes before: the file is kept only when one was."""
        kept = (p.relative_to(self.store.root).as_posix()
                for p in (self.store.root / "attachments" / "transcripts").glob(f"*/*/{sha}.*"))
        return any(self.store.is_tracked(rel) if self.store.is_git() else True for rel in kept)

    def flow_audio(self, route: Route) -> None:
        if self.transcriber is None:
            self.say(route, "녹음 파일은 이 서버에서 받아 적을 수 없어요 (faster-whisper 미설치). "
                            "녹취 텍스트 파일(.txt .vtt .srt)을 올려 주세요.")
            return
        person = self._who(route)
        if not person:
            return
        self._react(route)
        self.each_file(route, route.files, lambda f: self._audio(route, person, f))

    def _audio(self, route: Route, person, f: FileRef) -> None:
        name = f.name or "audio"
        shown = l1.one_line(name, 80)
        with tempfile.TemporaryDirectory() as tmp:
            suffix = re.sub(r"[^A-Za-z0-9]", "", Path(name).suffix)[:8]
            path = Path(tmp) / f"audio.{suffix or 'bin'}"   # never the sender's file name on disk
            try:
                self.fetch_to(f, path, "audio")   # streamed to disk, never held whole in memory
            except (OSError, ValueError, PermissionError) as e:
                self.say(route, f"파일을 받지 못했어요: {e}")
                return
            self.say(route, "녹음을 받아 적고 있어요. 길이에 따라 몇 분 걸려요.")
            try:
                text = self.transcriber(path)
            except Exception:  # a broken or unsupported recording: trying later would not help
                log.exception("transcription failed")
                self.say(route, f"`{shown}`을(를) 받아 적지 못했어요. 깨졌거나 지원하지 않는 형식일 수 있어요. 녹취 "
                                "텍스트를 올려 주세요.")
                return
        if not text.strip():
            self.say(route, "녹음에서 말소리를 찾지 못했어요. 녹취 텍스트를 올려 주세요.")
            return
        self._minutes(route, person, text, Path(name).stem + ".txt")

    def _text_flow(self, route: Route, flow: str) -> None:
        person = self._who(route)
        if not person:
            return
        self._react(route)
        cfg = self.config()
        text = self._handles(route.text)
        # a DM ask remembers its last exchanges (dm_context.py); a channel's would show others what they did not write
        remember = flow == "ask" and route.is_dm
        ctx = self._ctx(route, person, flow,
                        earlier=self.recent.block(person.handle, route.channel, cfg.tz) if remember else "",
                        outside_read=remember and self.recent.outside(person.handle, route.channel))
        prompt = self._prompt(flow, who=person.handle, today=ctx.today, weekday=weekday(ctx.today),
                              text=text, threshold=cards.won(cfg.approval.threshold))
        outcome = self.agent.run(prompt, ctx)
        if remember:
            self.recent.add(person.handle, route.channel, text, outcome.text, ctx.created + ctx.updated,
                            ctx.outside_read)
        self.finish(route, ctx, outcome)

    def flow_task(self, route: Route) -> None:
        if not self._who(route):   # before a word about the people mentioned
            return
        unknown = [u for u in route.mentions if self.people.handle_for(u) is None]
        if unknown:
            self.say(route, f"INV-PEOPLE에 {self.messenger.id_column}가 없는 사람이 있어요: "
                     + ", ".join(f"{self.messenger.mention(u)} (`{u}`)" for u in unknown) + ". 등록하고 다시 말해 주세요.")
            return
        self._text_flow(route, "task")

    def flow_thread_tasks(self, route: Route) -> None:
        """"정리" in a thread: read it back, the agent lists its tasks, one preview card in the thread (thread_tasks.py)."""
        person = self._who(route)
        if not person:
            return
        self._react(route)
        thread = self._read_thread(route.channel, route.conversation or "", skip=route.id)
        if thread is None:
            self.say(route, "이 스레드를 읽지 못했어요. 봇이 이 채널에 들어와 있는지 확인해 주세요.")
            return
        if not thread.text.strip():
            self.say(route, "이 스레드에는 정리할 말이 없어요.")
            return
        ctx = self._ctx(route, person, "thread_tasks")
        prompt = self._prompt("thread_tasks", who=person.handle, today=ctx.today, weekday=weekday(ctx.today),
                              text=self._handles(route.text), thread=thread.text)
        try:
            x = self.l1.run("thread_tasks", prompt, ctx, l1.TaskList)
        except L1Error as e:
            self._reply(route, ctx, str(e))
            return
        self._reply(route, ctx, l1.propose(self.toolbox(ctx), x, thread))
        if ctx.proposed:
            self.actions.threads.offer(person.handle, route.channel, route.conversation or "", route.thread,
                                       route.reply_to, ctx.proposed)

    def _read_thread(self, channel: str, conversation: str, skip: str = "") -> thread_tasks.ReadBack | None:
        try:
            said = self.messenger.read_conversation(channel, conversation, thread_tasks.MAX_MESSAGES)
        except Exception:  # missing scope or permission: say so instead of guessing from nothing
            log.exception("could not read conversation %s in %s", conversation, channel)
            return None
        # a calendar address someone posted in the thread (or a DM reply chain) never goes to the agent
        read = thread_tasks.read_back(said, self.people, self.config().tz, skip=skip)
        return dataclasses.replace(read, text=calendars.redact(read.text))

    def redo_thread_tasks(self, preview: dict, user: str, text: str) -> list[dict] | None:
        """[고치기] submitted: the agent redoes the list from the person's words and the thread, read again."""
        person = self.people.by_user(user)
        thread = self._read_thread(preview["channel"], preview["conversation"])
        if person is None or thread is None:
            return None
        channel, reply_to = preview["channel"], preview["reply_to"] or None
        ctx = RunContext(flow="thread_tasks_fix", requester=person.handle, requester_user=user, channel=channel,
                         thread=preview["thread"] or None, today=self.config().today(), platform=self.messenger.name,
                         say=lambda t: self.say(channel, t, reply_to))
        items = [{k: it.get(k) for k in ("title", "detail", "owner", "owner_name", "due", "due_text", "quote")}
                 for it in preview["items"]]
        prompt = self._prompt("thread_tasks_fix", who=person.handle, today=ctx.today, weekday=weekday(ctx.today),
                              text=self._handles(text), thread=thread.text,
                              items=textguard.untagged(json.dumps(items, ensure_ascii=False)))
        try:
            x = self.l1.run("thread_tasks_fix", prompt, ctx, l1.TaskList)
        except L1Error as e:
            self.say(channel, str(e), reply_to)
            return None
        self.say(channel, l1.propose(self.toolbox(ctx), x, thread, preview["items"]), reply_to)
        return ctx.proposed

    def flow_proactive(self, route: Route) -> None:
        """A channel message that looks like a task, a decision or a purchase: one "기록할까요?" card under it, no
        agent run (proactive.py). Messages of people not in INV-PEOPLE get no card."""
        if self.people.by_user(route.user) is None:
            return
        kinds = proactive.detect(route.text, route.mentions, threshold=self.config().approval.threshold)
        if kinds:
            self.actions.proactive.offer(route, kinds)

    def record_offer(self, offer: dict, flow: str, user: str) -> None:
        """A record button on the card pressed: the task / decision / approval flow on that message, for the clicker."""
        person = self.people.by_user(user)
        if person is None:
            return
        route = Route(kind=flow, channel=offer["channel"], user=user, id=offer["message"], thread=offer["thread"] or None,
                      reply_to=offer["reply_to"] or None, text=offer["text"], mentions=list(offer["mentions"]),
                      conversation=offer["conversation"] or None)
        if flow == "task" and any(self.people.handle_for(u) is None for u in route.mentions):
            self.flow_task(route)   # says who is missing from INV-PEOPLE
            return
        cfg = self.config()
        said_on = dt.datetime.fromtimestamp(offer["at"], cfg.tz).date()   # relative dates count from the message
        who = self.people.handle_for(offer["author"]) or person.handle
        ctx = self._ctx(route, person, flow)
        prompt = self._prompt(flow, who=who, today=said_on, weekday=weekday(said_on), text=self._handles(route.text),
                              threshold=cards.won(cfg.approval.threshold))
        prompt += proactive.note(self.messenger.label, who, person.handle, flow)
        try:
            outcome = self.agent.run(prompt, ctx)
            self.finish(route, ctx, outcome)
            failed = not outcome.ok and not (outcome.created or outcome.updated)
        except Exception:  # say so in the thread instead of going quiet
            failed = not (ctx.created or ctx.updated)
            log.exception("proactive %s on %s failed", flow, offer["message"])
            self.say(route, "기록하다가 문제가 생겼어요. 저를 불러서 다시 말해 주세요.")
        if failed:
            self.actions.proactive.reopen(str(offer["id"]), "기록하지 못했어요. 다시 눌러 주세요.")

    def flow_approval(self, route: Route) -> None:
        self._text_flow(route, "approval")

    def flow_ask(self, route: Route) -> None:
        self._text_flow(route, "ask")

    def start_fix(self, doc_id: str, owner: str, user: str, text: str, channel: str) -> None:
        """`fix_expense` off the thread the form came in on: the run may wait for an answer, and everyone's clicks
        share those threads."""
        def run() -> None:
            try:
                self.fix_expense(doc_id, owner, user, text, channel)
            except Exception:
                log.exception("correcting %s failed", doc_id)
                self.say(channel, FAILED)
            finally:
                self.actions.work.end(fix_key(doc_id))
        self.actions.background(run)

    def fix_expense(self, doc_id: str, owner: str, user: str, text: str, channel: str) -> None:
        """'고칠게요' modal submitted: the agent corrects the draft, then a fresh card goes out."""
        loaded = self.store.read(doc_id)
        if not loaded:
            return
        doc, _ = loaded
        path = self.store.path_of(doc_id)
        image = doc.get("attachment")
        ctx = RunContext(flow="receipt_fix", requester=owner, requester_user=user, channel=channel,
                         thread=None, today=self.config().today(), platform=self.messenger.name,
                         say=lambda t: self.say(channel, t), private=True,   # expense cards go by DM (send_card)
                         attachment=image or None,   # sent with the request
                         only_doc=doc_id)
        prompt = self._prompt("receipt_fix", who=owner, doc_id=doc_id, text=text, path=path,
                              attachment=self.store.root / image if image else "(없음)")
        outcome = self.agent.run(prompt, ctx, model=self.settings.receipt_model)
        sent = self.actions.send_card(doc_id, new=True)
        note = "" if sent in ("sent", "updated", "none") else f"\n확인 카드를 보내지 못했어요 ({sent})."
        self.say(channel, outcome.text + note)


# --------------------------------------------------------------------------- wiring

@dataclass
class Bot:
    settings: Settings
    store: RecordStore
    people: People
    state: State
    questions: PendingQuestions
    agent: AgentRunner
    actions: Actions
    secretary: Secretary
    scheduler: Scheduler
    dispatcher: Dispatcher | None = None   # team mode's turn queue (Discord with [[team]]); on_ready starts it


TEAM_ERRORS = ("팀 설정에 오류가 있어 팀 모드를 끄고 시작했어요. `python3 scripts/config.py org`로 확인해 주세요. "
               f"고친 뒤 {RESTART}\n")
KEY_REJECTED = ("AI 서비스가 API 키나 계정을 거절해서 AI 요청(예약 실행 포함)이 처리되지 않고 있어요. "
                "Claude Console에서 API 키, 결제, 권한, 사용 한도를 확인해 주세요.")
TOML_BROKEN = ("`aljal.toml`을 읽지 못해서 고치기 전 설정으로 계속하고 있어요. 아래 줄을 고쳐 저장하면 바로 반영돼요. "
               "글자 값은 따옴표로 감싸요.")
# records dir -> the settings last read well, the aljal.toml looked at last (time and size), the error told since
_good_config: dict[Path, tuple[AppConfig, tuple, str]] = {}
_config_lock = threading.Lock()
_key_told: dict[Path, dt.date] = {}   # records dir -> the day its admin heard; shared by the messengers' cores
_key_told_lock = threading.Lock()
_clash_told: dict[Path, str] = {}   # records dir -> the shared chat ids its admin heard of
_report_told: dict[Path, str] = {}  # records dir -> the error of the company's report.py its admin heard of
REPORT_REFUSED = ("회사 레포의 `scripts/report.py`가 `aljal.toml`을 받지 않아 아침 브리핑을 보내지 못했어요. 아래 칸을 고치거나, "
                  "회사 레포의 `scripts/`를 봇과 같은 버전으로 바꿔 주세요.\n")
CLASH_EFFECT = ("\n고칠 때까지 이 사람들의 버튼과 DM은 멈춰 있어요. `records/inventory/INV-PEOPLE.md`를 고치면 바로 풀려요.")
ADMIN_RETRY = 5.0       # seconds between tries of a notice the messenger could not send yet (Discord connects late)
ADMIN_TRIES = 120


def _tell_admin(people: People, messenger: Messenger, handle: str, text: str, shared: bool = False) -> bool:
    """A DM to the admin (GIT_ADMIN, else aljal.toml's approver): the background git sync failed, the team
    settings have errors, or the API refused the key. False: the admin has no messenger ID. `shared`: whoever else
    has the admin's ID may read it too (people.py)."""
    person = people.by_handle(handle)
    user = people.address(person, shared) if person else None
    if not user:
        log.error("%s has no messenger ID in INV-PEOPLE to be told: %s", handle, text.splitlines()[0])
        return False
    messenger.send_dm(user, text)
    return True


def _tell_admin_soon(people: People, messenger: Messenger, handle: str, text: str,
                     undelivered: Callable[[], None] = lambda: None, shared: bool = False) -> None:
    """`_tell_admin` now, or once the messenger can send: build runs before Discord connects (hub.run), and its
    messenger refuses calls until then (RuntimeError). The tries after the first run in a thread.
    `undelivered` is called when the notice is given up."""
    def send() -> bool:
        try:
            if not _tell_admin(people, messenger, handle, text, shared):
                undelivered()
        except RuntimeError:   # not connected yet
            return False
        except Exception:  # the bot starts all the same; the log has the notice
            log.exception("could not tell %s: %s", handle, text.splitlines()[0])
            undelivered()
        return True

    def retry() -> None:
        for _ in range(ADMIN_TRIES):
            time.sleep(ADMIN_RETRY)
            if send():
                return
        log.error("could not tell %s, the messenger never connected: %s", handle, text.splitlines()[0])
        undelivered()

    if not send():
        threading.Thread(target=retry, daemon=True, name="aljal-admin-notice").start()


def _key_notice(settings: Settings, people: People, messenger: Messenger,
                config: Callable[[], AppConfig]) -> Callable[[BaseException], None]:
    """What the LLM calls when the API refuses the key or the account: one DM to the admin a day. A day whose DM
    did not go out is not counted: the next rejection tries again."""
    def forget() -> None:
        with _key_told_lock:
            _key_told.pop(settings.records_dir, None)

    def tell(error: BaseException) -> None:
        cfg = config()
        with _key_told_lock:   # marked before the send: calls failing together send one DM
            if _key_told.get(settings.records_dir) == cfg.today():
                return
            _key_told[settings.records_dir] = cfg.today()
        _tell_admin_soon(people, messenger, settings.git_admin or cfg.approval.approver,
                         f"{KEY_REJECTED}\n(HTTP {error.status_code} {error.type})", forget)
    return tell


def _change_notice(settings: Settings, people: People, messenger: Messenger, config: Callable[[], AppConfig],
                   known: dict[Path, str], message: Callable[[str], str], shared: bool = False) -> Callable[[str], None]:
    """What is called with a problem as it is now ("" for none): one DM to the admin until it changes. `known` holds it
    for every messenger's core."""
    def tell(text: str) -> None:
        with _key_told_lock:
            told = known.get(settings.records_dir, "")
            known[settings.records_dir] = text
        if text and text != told:
            log.error("%s", message(text))
            _tell_admin_soon(people, messenger, settings.git_admin or config().approval.approver,
                             message(text), shared=shared)
    return tell


# what the bot, its cards and the brief need of the newest scripts/ (a records repo has its own copy)
SCRIPTS_NEED = {"spend": ("standing", "unspent_for"), "match": ("refunded_matched", "cancelled_unmatched", "may_be_one", "maybe_cancelled"),
                "report": ("sees_cards",), "validate": ("check_shared_ids",), "tax_invoices": ("other_sheets",)}
OLD_SCRIPTS = ("회사 저장소의 `scripts/`가 봇보다 오래됐어요 (없는 것: {gaps}). 카드나 아침 브리핑이 빠질 수 있어요. 봇과 같은 버전의 aljal에서 "
               "`scripts/`, `schemas/`, `templates/` 폴더를 회사 저장소에 복사하고 " + RESTART)


def _old_scripts(settings: Settings, people: People, messenger: Messenger, state: State, admin: str) -> None:
    """One DM to the admin, also over restarts, when the company's scripts/ lack what this bot needs."""
    gaps = []
    for name, needs in SCRIPTS_NEED.items():
        with contextlib.suppress(OSError, UnicodeDecodeError):
            text = (settings.records_dir / "scripts" / f"{name}.py").read_text(encoding="utf-8")
            gaps += [f"`{name}.{n}`" for n in needs if not re.search(rf"^def {n}\(", text, re.M)]
    key = "old-scripts:" + ",".join(gaps)
    if gaps and not state.was_sent(key):
        state.mark_sent(key)
        _tell_admin_soon(people, messenger, admin, OLD_SCRIPTS.format(gaps=", ".join(gaps)), lambda: state.unmark_sent(key))


def _team_mode(settings: Settings, people: People, messenger: Messenger, agent: AgentRunner,
               secretary: Secretary, config: Callable[[], AppConfig]) -> Dispatcher | None:
    """The AI team (team_flow.py) on the Discord core: its turn queue, or None when aljal.toml has no
    [[team]] or the team settings have errors (team mode off, the admin is told, everything else works)."""
    from . import staff                       # loads scripts/org.py and config.py next to bot/: team mode only
    from .collab import Collab
    from .dev_start import DevDesk
    from .reports import Buttons
    from .staff_runner import StaffRunner
    org, errors, warnings = staff.load_org(settings.records_dir)
    for warning in warnings:
        log.warning("team settings: %s", warning)
    if errors:
        log.error("team settings have errors, team mode is off:\n%s", "\n".join(errors))
        _tell_admin_soon(people, messenger, settings.git_admin or config().approval.approver,
                         TEAM_ERRORS + "\n".join(errors))
        return None
    if org is None:
        return None
    queue, memory = TurnQueue(settings.state_db), StaffTurns(settings.state_db)
    # the dispatcher runs the runner, which posts through the desk, which submits to the dispatcher: the first
    # two calls are bound late (no turn runs before start)
    dispatcher = Dispatcher(queue, lambda turn: runner.run(turn), lambda: org,
                            lambda turn, text: desk.refuse(turn, text), lambda: config().tz)
    desk = TeamDesk(secretary, org, dispatcher, queue)
    dispatcher.recovered = desk.recovered
    collab = Collab(settings.state_db, queue=queue, dispatcher=dispatcher, org=lambda: org, desk=desk)
    desk.collab = collab
    dispatcher.settle = collab.settle
    dispatcher.barred = collab.barred
    dispatcher.capped = collab.reports.capped
    dispatcher.cards_turn_cap = collab.reports.cards_turn_cap
    secretary.actions.reports = Buttons(secretary.actions, collab)
    runner = StaffRunner(agent, lambda: org, queue, memory, desk.post, secretary.finish_cards, desk.refuse,
                         collab=collab)
    secretary.team = desk
    dev_team = next((t.channel for t in org.teams.values() if t.name.casefold() == "dev"), "")
    secretary.actions.dev = DevDesk(secretary.actions, lambda: org.owners, lambda: dev_team or org.leads_channel)
    log.info("team mode: %s", ", ".join(f"{t.name} ({t.lead})" for t in org.teams.values()))
    return dispatcher


def build(settings: Settings, messenger: Messenger, store: RecordStore | None = None,
          order: tuple[str, ...] = ()) -> Bot:
    """One platform's core. Several messengers in one process (hub.py) share `store`; `order` is MESSENGER's."""
    def config() -> AppConfig:
        """aljal.toml as it is now; while it has an error, as it was before, and the admin hears once. Asked for all
        the time, so the file is read only when it changed."""
        root = settings.records_dir
        try:
            st = (root / "aljal.toml").stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = ()
        with _config_lock:   # of calls that find the change together, one tells
            cfg, seen, told = _good_config.get(root, (None, None, ""))
            if cfg is not None and seen == stamp:
                return cfg
            try:
                cfg = load_app_config(root)
            except (ValueError, TypeError, AttributeError, OSError) as e:
                if cfg is None:
                    raise
                error = str(e)
            else:
                error = ""
            _good_config[root] = (cfg, stamp, error)
        if error and error != told:
            log.error("aljal.toml has an error, the settings from before stay: %s", error)
            _tell_admin_soon(people, messenger, settings.git_admin or cfg.approval.approver, f"{TOML_BROKEN}\n{error}")
        return cfg

    store = store or RecordStore(settings.records_dir, git_push=settings.git_push)
    people = People(settings.records_dir, platform=messenger.name, order=order,
                    today=lambda: config().today())
    people.on_clash = _change_notice(settings, people, messenger, config, _clash_told, lambda text: text + CLASH_EFFECT,
                                     shared=True)
    state = State(settings.state_db)
    questions = PendingQuestions(reachable=messenger.capabilities.text_in)
    with contextlib.suppress(ValueError, TypeError, AttributeError):   # preflight stops a start with a broken one
        config()
        _old_scripts(settings, people, messenger, state, settings.git_admin or config().approval.approver)
    llm = LLM(meter=Meter.shared(log_path(settings.records_dir)))   # one usage log for every messenger
    llm.on_key_rejected = _key_notice(settings, people, messenger, config)
    runner = AgentRunner(settings, store, people, config, questions, llm=llm)
    agent = GatedAgent(runner, settings.agent_concurrency)
    actions = Actions(store, people, messenger, state, config)
    secretary = Secretary(settings, store, people, messenger, agent, actions, questions, config,
                          transcriber=whisper_transcriber(settings.whisper_model,
                                                          words=lambda: transcripts.vocabulary(settings.records_dir)),
                          l1_runner=L1Runner(settings, llm=llm))
    scheduler = Scheduler(store, people.own(), messenger, state, config)   # each person's home platform reminds
    scheduler.run_routine = secretary.run_routine
    scheduler.recover = lambda: restart.recover(actions)
    scheduler.on_config_error = _change_notice(settings, people, messenger, config, _report_told,
                                               lambda text: REPORT_REFUSED + text)
    scheduler.git_admin = settings.git_admin or None
    if store.on_sync_failure is None:   # a shared store (hub.py): the first messenger tells the admin
        store.on_sync_failure = lambda text: _tell_admin(people, messenger,
                                                         settings.git_admin or config().approval.approver, text)
    # team mode is Discord only (phase 1); staff turns run beside the agent gate, under the dispatcher's caps
    if messenger.name == "discord":
        secretary.changed_teams = ChangedTeams(secretary)   # before the settings are read: no change falls in between
    dispatcher = _team_mode(settings, people, messenger, runner, secretary, config) \
        if messenger.name == "discord" else None
    scheduler.dev = actions.dev
    return Bot(settings, store, people, state, questions, agent, actions, secretary, scheduler, dispatcher)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    calendars.redact_logs()   # no log line shows a calendar address, chat libraries at DEBUG included
    read_env_file(Path(os.environ.get("ALJALTTAK_ENV_FILE", ".env")))
    settings = load_settings()
    from . import hub, preflight
    preflight.check(settings)
    hub.run(settings)


if __name__ == "__main__":
    main()
