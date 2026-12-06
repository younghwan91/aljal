"""Entry point: load settings, wire the parts, start the scheduler and the Socket Mode app.

    python -m bot.main            # reads .env in the current directory if present

`Secretary` holds the event flows (receipt, transcript, task, approval, question);
it is plain Python with the Slack client and agent injected, so tests drive it with fakes.
"""
from __future__ import annotations

import collections
import datetime as dt
import hashlib
import importlib.util
import logging
import os
import re
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import cards
from .actions import Actions
from .agent import AgentRunner, PendingQuestions, RunContext, build_prompt, weekday
from .config import AppConfig, Settings, load_app_config, load_settings, read_env_file
from .people import People
from .router import MENTION, Route, classify
from .scheduler import Scheduler
from .store import RecordStore, State

log = logging.getLogger("aljal")

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 5
HELP = ("저한테 DM으로 시키면 돼요. DM 대화는 다른 팀원에게 보이지 않고, 회사에 낼 것만 기록으로 올려요.\n"
        "• 영수증 사진을 보내면 지출로 적고 확인을 받아요.\n"
        "• `노트북 150만원 품의 올려줘` 처럼 말하면 품의서를 만들어 승인자에게만 보내요.\n"
        "• `@jun 견적서 금요일까지` 처럼 말하면 업무 지시를 만들어 담당자에게 보내요.\n"
        "• 회의 녹취 파일(.txt .vtt .srt)을 올리면 회의록과 할 일을 정리해요.\n"
        "• 그 밖의 질문은 지금까지의 기록에서 찾아 답해요.")


def download(url: str, token: str, limit: int = MAX_FILE_BYTES) -> bytes:
    """Fetch a Slack url_private with the bot token (needs the files:read scope)."""
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 (Slack https URL)
        ctype = resp.headers.get("Content-Type", "")
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
    if "text/html" in ctype:
        raise PermissionError("Slack returned a web page instead of the file (is files:read granted?)")
    return data


def whisper_transcriber(model_name: str) -> Callable[[Path], str] | None:
    """A transcribe(path) function when faster-whisper is installed, else None."""
    if importlib.util.find_spec("faster_whisper") is None:
        return None
    cache: dict = {}
    lock = threading.Lock()

    def transcribe(path: Path) -> str:
        from faster_whisper import WhisperModel
        with lock:
            if "model" not in cache:
                cache["model"] = WhisperModel(model_name, device="cpu", compute_type="int8")
            segments, _ = cache["model"].transcribe(str(path), language="ko", vad_filter=True)
            return "\n".join(f"[{int(s.start) // 60:02d}:{int(s.start) % 60:02d}] {s.text.strip()}" for s in segments)
    return transcribe


def decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp949", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


class Secretary:
    def __init__(self, settings: Settings, store: RecordStore, people: People, slack, agent: AgentRunner,
                 actions: Actions, questions: PendingQuestions, config: Callable[[], AppConfig], bot_user_id: str,
                 fetch: Callable[[str], bytes] | None = None, transcriber: Callable[[Path], str] | None = None):
        self.settings = settings
        self.store = store
        self.people = people
        self.slack = slack
        self.agent = agent
        self.actions = actions
        self.questions = questions
        self.config = config
        self.bot_user_id = bot_user_id
        self.fetch = fetch or (lambda url: download(url, settings.slack_bot_token))
        self.transcriber = transcriber
        self._seen: collections.OrderedDict = collections.OrderedDict()
        self._seen_lock = threading.Lock()
        actions.on_fix = self.fix_expense

    # ------------------------------------------------------------------ plumbing

    def say(self, route_or_channel, text: str, thread_ts: str | None = None) -> None:
        if isinstance(route_or_channel, Route):
            channel, thread_ts = route_or_channel.channel, route_or_channel.thread_ts
        else:
            channel = route_or_channel
        kwargs = {"thread_ts": thread_ts} if thread_ts else {}
        self.slack.chat_postMessage(channel=channel, text=text, **kwargs)

    def _first_time(self, route: Route) -> bool:
        key = (route.channel, route.ts)
        with self._seen_lock:
            if key in self._seen:
                return False
            self._seen[key] = True
            while len(self._seen) > 2000:
                self._seen.popitem(last=False)
        return True

    def _react(self, route: Route, name: str = "eyes") -> None:
        try:
            self.slack.reactions_add(channel=route.channel, timestamp=route.ts, name=name)
        except Exception:  # a missing reaction is cosmetic
            log.debug("reaction failed", exc_info=True)

    def _who(self, route: Route):
        person = self.people.by_slack(route.user)
        if person is None:
            self.say(route, f"<@{route.user}> 님을 아직 몰라요. `records/inventory/INV-PEOPLE.md`의 `Slack ID` 칸에 "
                            f"`{route.user}`를 적어 주면 그때부터 도울게요.")
        return person

    def _handles(self, text: str) -> str:
        def sub(m: re.Match) -> str:
            h = self.people.handle_for(m.group(1))
            return h or f"<@{m.group(1)}>(INV-PEOPLE에 없음)"
        return MENTION.sub(sub, text)

    def _ctx(self, route: Route, person, flow: str, **kw) -> RunContext:
        return RunContext(flow=flow, requester=person.handle, requester_slack=route.user, channel=route.channel,
                          thread_ts=route.thread_ts, today=self.config().today(),
                          say=lambda text: self.say(route, text), **kw)

    def _file_bytes(self, f: dict) -> bytes:
        url = f.get("url_private_download") or f.get("url_private")
        if not url and f.get("id"):
            f = self.slack.files_info(file=f["id"])["file"]
            url = f.get("url_private_download") or f.get("url_private")
        if not url:
            raise ValueError("Slack did not give a download URL for this file")
        return self.fetch(url)

    def finish(self, route_channel: str, thread_ts: str | None, ctx: RunContext, outcome) -> None:
        """Send the cards for every record the agent made or changed, then its reply."""
        notes = []
        for doc_id in dict.fromkeys(ctx.created + ctx.updated):
            result = self.actions.send_card(doc_id)
            if result.startswith("no_slack:"):
                who = result.split(":", 1)[1]
                notes.append(f"{who}의 Slack ID가 INV-PEOPLE에 없어서 `{doc_id}` 확인 카드를 보내지 못했어요.")
        text = "\n".join([outcome.text] + notes)
        self.say(route_channel, text, thread_ts)

    # ------------------------------------------------------------------ entry

    def on_event(self, event: dict) -> str | None:
        route = classify(event, bot_user_id=self.bot_user_id, waiting=self.questions.waiting,
                         receipt_channels=self.settings.receipt_channels)
        if route is None or not self._first_time(route):
            return None
        log.info("event %s from %s in %s", route.kind, route.user, route.channel)
        try:
            getattr(self, f"flow_{route.kind}")(route)
        except Exception:  # the person still gets an answer; the details go to the log
            log.exception("flow %s failed", route.kind)
            self.say(route, "처리하다가 문제가 생겼어요. 잠시 뒤에 다시 해 주세요.")
        return route.kind

    # ------------------------------------------------------------------ flows

    def flow_answer(self, route: Route) -> None:
        self.questions.answer(route.channel, route.thread_ts, route.user, self._handles(route.text))

    def flow_help(self, route: Route) -> None:
        self.say(route, HELP)

    def flow_unsupported(self, route: Route) -> None:
        self.say(route, "이 파일은 아직 다룰 수 없어요. 영수증 사진(또는 PDF)이나 회의 녹취(.txt .vtt .srt)를 올려 주세요.")

    def find_expense_by_sha(self, sha: str) -> str | None:
        return next((e.get("id") for e in self.store.all_of("expense") if e.get("sha256") == sha), None)

    def flow_receipt(self, route: Route) -> None:
        person = self._who(route)
        if not person:
            return
        self._react(route)
        cfg = self.config()
        day = dt.datetime.fromtimestamp(float(route.ts or 0), cfg.tz).date() if route.ts else cfg.today()
        for f in route.files[:MAX_FILES]:
            try:
                data = self._file_bytes(f)
            except (OSError, ValueError, PermissionError) as e:
                log.warning("download failed: %s", e)
                self.say(route, f"파일을 받지 못했어요: {e}")
                continue
            sha = hashlib.sha256(data).hexdigest()
            dup = self.find_expense_by_sha(sha)
            if dup:
                self.say(route, f"이미 등록된 영수증이에요 (`{dup}`). 같은 사진은 한 번만 기록해요.")
                continue
            ext = (f.get("filetype") or f.get("name", "").rsplit(".", 1)[-1] or "jpg").lower()
            rel, _ = self.store.save_attachment(data, ext, "receipts", day)
            ctx = self._ctx(route, person, "receipt", attachment=rel, sha256=sha, extra_paths=[rel])
            prompt = build_prompt("receipt", who=person.handle, today=ctx.today, weekday=weekday(ctx.today),
                                  attachment=self.store.root / rel, text=self._handles(route.text) or "(없음)",
                                  threshold=cards.won(cfg.approval.threshold))
            outcome = self.agent.run(prompt, ctx, model=self.settings.receipt_model)
            if ctx.extra_paths:  # no record took the image
                self.store.discard_attachment(rel)
            self.finish(route.channel, route.thread_ts, ctx, outcome)

    def flow_transcript(self, route: Route, text: str | None = None, name: str | None = None) -> None:
        person = self._who(route)
        if not person:
            return
        self._react(route)
        f = route.files[0] if route.files else {}
        if text is None:
            try:
                text = decode_text(self._file_bytes(f))
            except (OSError, ValueError, PermissionError) as e:
                self.say(route, f"파일을 받지 못했어요: {e}")
                return
        name = name or f.get("name") or "transcript.txt"
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else "txt"
        ext = ext if ext in ("txt", "vtt", "srt") else "txt"
        cfg = self.config()
        rel, _ = self.store.save_attachment(text.encode("utf-8"), ext, "transcripts", cfg.today())
        ctx = self._ctx(route, person, "transcript", attachment=rel, extra_paths=[rel])
        prompt = build_prompt("transcript", who=person.handle, today=ctx.today, weekday=weekday(ctx.today),
                              attachment=self.store.root / rel, name=name, text=self._handles(route.text) or "(없음)")
        outcome = self.agent.run(prompt, ctx)
        if ctx.extra_paths:
            self.store.discard_attachment(rel)
        self.finish(route.channel, route.thread_ts, ctx, outcome)

    def flow_audio(self, route: Route) -> None:
        if self.transcriber is None:
            self.say(route, "녹음 파일은 이 서버에서 받아 적을 수 없어요 (faster-whisper 미설치). "
                            "녹취 텍스트 파일(.txt .vtt .srt)을 올려 주세요.")
            return
        if not self._who(route):
            return
        self._react(route)
        f = route.files[0]
        name = f.get("name") or "audio"
        try:
            data = self._file_bytes(f)
        except (OSError, ValueError, PermissionError) as e:
            self.say(route, f"파일을 받지 못했어요: {e}")
            return
        self.say(route, "녹음을 받아 적고 있어요. 길이에 따라 몇 분 걸려요.")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / re.sub(r"[^A-Za-z0-9_.-]", "_", name)
            path.write_bytes(data)
            text = self.transcriber(path)
        if not text.strip():
            self.say(route, "녹음에서 말소리를 찾지 못했어요. 녹취 텍스트를 올려 주세요.")
            return
        self.flow_transcript(route, text=text, name=Path(name).stem + ".txt")

    def _text_flow(self, route: Route, flow: str) -> None:
        person = self._who(route)
        if not person:
            return
        self._react(route)
        cfg = self.config()
        ctx = self._ctx(route, person, flow)
        prompt = build_prompt(flow, who=person.handle, today=ctx.today, weekday=weekday(ctx.today),
                              text=self._handles(route.text), threshold=cards.won(cfg.approval.threshold))
        outcome = self.agent.run(prompt, ctx)
        self.finish(route.channel, route.thread_ts, ctx, outcome)

    def flow_task(self, route: Route) -> None:
        unknown = [u for u in route.mentions if self.people.handle_for(u) is None]
        if unknown:
            self.say(route, "INV-PEOPLE에 Slack ID가 없는 사람이 있어요: " + ", ".join(f"<@{u}> (`{u}`)" for u in unknown)
                     + ". 등록하고 다시 말해 주세요.")
            return
        self._text_flow(route, "task")

    def flow_approval(self, route: Route) -> None:
        self._text_flow(route, "approval")

    def flow_ask(self, route: Route) -> None:
        self._text_flow(route, "ask")

    def fix_expense(self, doc_id: str, owner: str, slack_user: str, text: str, channel: str) -> None:
        """'고칠게요' modal submitted: the agent corrects the draft, then a fresh card goes out."""
        loaded = self.store.read(doc_id)
        if not loaded:
            return
        doc, _ = loaded
        path = self.store.path_of(doc_id)
        ctx = RunContext(flow="receipt_fix", requester=owner, requester_slack=slack_user, channel=channel,
                         thread_ts=None, today=self.config().today(), say=lambda t: self.say(channel, t))
        image = doc.get("attachment")
        prompt = build_prompt("receipt_fix", who=owner, doc_id=doc_id, text=text, path=path,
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


def build(settings: Settings, slack, bot_user_id: str) -> Bot:
    def config() -> AppConfig:
        return load_app_config(settings.records_dir)

    store = RecordStore(settings.records_dir, git_push=settings.git_push)
    people = People(settings.records_dir)
    state = State(settings.state_db)
    questions = PendingQuestions()
    agent = AgentRunner(settings, store, people, config, questions)
    actions = Actions(store, people, slack, state, config)
    secretary = Secretary(settings, store, people, slack, agent, actions, questions, config, bot_user_id,
                          transcriber=whisper_transcriber(settings.whisper_model))
    scheduler = Scheduler(store, people, slack, state, config)
    return Bot(settings, store, people, state, questions, agent, actions, secretary, scheduler)


def register(app, bot: Bot) -> None:
    """Bolt listeners. Events and buttons run in Bolt's worker threads; agent runs block only their own thread."""

    @app.event("app_mention")
    def on_mention(event):
        bot.secretary.on_event(event)

    @app.event("message")
    def on_message(event):
        bot.secretary.on_event(event)

    @app.action(re.compile("^(" + "|".join(cards.ACTION_IDS) + ")$"))
    def on_button(ack, body):
        ack()
        bot.actions.on_button(body)

    @app.view(cards.VIEW_TASK_BLOCKED)
    def on_blocked(ack, body):
        bot.actions.on_view(body, ack)

    @app.view(cards.VIEW_EXPENSE_FIX)
    def on_fix(ack, body):
        bot.actions.on_view(body, ack)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    read_env_file(Path(os.environ.get("ALJALTTAK_ENV_FILE", ".env")))
    settings = load_settings()
    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    app = App(token=settings.slack_bot_token)
    bot_user_id = app.client.auth_test()["user_id"]
    bot = build(settings, app.client, bot_user_id)
    register(app, bot)
    bot.scheduler.start()
    log.info("aljal bot up: records %s, model %s, push %s", settings.records_dir, settings.model,
             settings.git_push)
    SocketModeHandler(app, settings.slack_app_token).start()


if __name__ == "__main__":
    main()
