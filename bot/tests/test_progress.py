"""Acknowledgement, progress messages, streaming callbacks and the usage meter (spec v2 step 4)."""
import datetime as dt
import json
import unittest
from types import SimpleNamespace

from bot import meter, progress
from bot.agent import AgentOutcome, AgentRunner, PendingQuestions, RunContext
from bot.config import Settings, load_app_config
from bot.hub import Routed
from bot.limits import WAIT_NOTICE, GatedAgent
from bot.llm import LLM, Usage
from bot.messenger import Capabilities, Messenger, Sent
from bot.people import People
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes, test_main

KST = dt.timezone(dt.timedelta(hours=9))
EDIT = Capabilities(threads=True, edit=True, reactions=True, dm=True)
NO_EDIT = Capabilities(dm=True)   # no edits, no reactions (a notification-only platform)


class Clock:
    def __init__(self, t: float = 100.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class Chat(Messenger):
    """Records post / edit_text / react with the fake time they happened at."""
    name, label, id_column = "fake", "Fake", "Fake ID"

    def __init__(self, caps: Capabilities, clock: Clock):
        self.capabilities = caps
        self.clock = clock
        self.log: list[tuple[float, str, str]] = []
        self._n = 0

    def post(self, channel, content, reply_to=None):
        self._n += 1
        self.log.append((self.clock(), "post", str(content)))
        return Sent(channel, f"m{self._n}")

    def edit_text(self, channel, message, text):
        self.log.append((self.clock(), "edit", f"{message}:{text}"))

    def react(self, channel, message, name="eyes"):
        self.log.append((self.clock(), "react", name))

    def kinds(self) -> list[str]:
        return [k for _, k, _ in self.log]


class ProgressTests(unittest.TestCase):
    def make(self, caps):
        clock = Clock()
        chat = Chat(caps, clock)
        return progress.Progress(chat, "C1", None, "in1", clock=clock), chat, clock

    def test_edit_platform_reacts_then_one_status_message_edited_at_most_every_2s(self):
        p, chat, clock = self.make(EDIT)
        p.ack()
        self.assertEqual(chat.log, [(100.0, "react", "eyes")])
        for n in range(100):              # a step every 0.1 s for 10 s
            p.step(f"단계 {n}")
            clock.t += 0.1
        posts = [e for e in chat.log if e[1] == "post"]
        edits = [e for e in chat.log if e[1] == "edit"]
        self.assertEqual(len(posts), 1)                       # one status message
        self.assertTrue(all(text.startswith("m1:") for _, _, text in edits))
        times = [t for t, _, _ in posts + edits]
        self.assertTrue(all(b - a >= progress.INTERVAL - 1e-9 for a, b in zip(times, times[1:])), times)
        self.assertLessEqual(len(edits), 5)                   # 10 s / 2 s

    def test_final_answer_replaces_the_status_message(self):
        p, chat, clock = self.make(EDIT)
        p.ack()
        p.step(progress.tool_step("read_file", {"path": "records/tasks/TASK-0001.md"}))
        self.assertIn("`records/tasks/TASK-0001.md` 읽는 중", chat.log[-1][2])
        self.assertTrue(p.done("끝났어요."))                   # not throttled: the answer always shows
        self.assertEqual(chat.log[-1][1:], ("edit", "m1:끝났어요."))
        self.assertEqual(chat.kinds().count("post"), 1)

    def test_partial_answer_streams_into_the_status(self):
        p, chat, clock = self.make(EDIT)
        p.partial("안녕")
        clock.t += 2
        p.partial("안녕하세요, 찾아봤어요")
        self.assertEqual(chat.log[-1][1:], ("edit", "m1:답 쓰는 중…\n안녕하세요, 찾아봤어요"))

    def test_no_reactions_ack_is_a_message_that_becomes_the_status(self):
        caps = Capabilities(edit=True, dm=True)
        p, chat, clock = self.make(caps)
        p.ack()
        self.assertEqual(chat.log, [(100.0, "post", progress.ACK_TEXT)])
        clock.t += 3
        p.step("기록 만드는 중")
        self.assertEqual(chat.log[-1][1:], ("edit", "m1:진행 중: 기록 만드는 중"))

    def test_no_edit_platform_posts_a_few_updates_and_the_answer_separately(self):
        p, chat, clock = self.make(NO_EDIT)
        p.ack()
        self.assertEqual(chat.log, [(100.0, "post", progress.ACK_TEXT)])
        for n in range(600):              # a step every 0.1 s for a minute
            p.step(f"단계 {n}")
            p.partial("쓰는 중인 답")      # never posted: it would be one message per update
            clock.t += 0.1
        self.assertNotIn("edit", chat.kinds())
        updates = [e for e in chat.log[1:] if e[1] == "post"]
        self.assertEqual(len(updates), progress.MAX_POSTS)
        times = [t for t, _, _ in chat.log]
        self.assertTrue(all(b - a >= progress.POST_INTERVAL - 1e-9 for a, b in zip(times, times[1:])))
        self.assertFalse(p.done("답"))   # the caller posts it
        self.assertNotIn("edit", chat.kinds())

    def test_card_only_edits_count_as_no_edits(self):
        """NAVER WORKS edits templates (cards) only: progress behaves as on a platform without edits."""
        caps = Capabilities(edit=True, text_edit=False, dm=True)
        p, chat, clock = self.make(caps)
        p.ack()
        clock.t += 1
        p.step("기록 찾는 중")
        self.assertFalse(p.done("답"))
        self.assertEqual(chat.kinds(), ["post"])
        Routed(chat).edit_text("C1", "m1", "새 글")
        self.assertEqual(chat.kinds(), ["post", "post"])

    def test_waiting_for_a_slot_shows_in_the_status(self):
        p, chat, clock = self.make(EDIT)
        p.ack()
        ctx = SimpleNamespace(progress=p, said=[], say=None)
        ctx.say = ctx.said.append

        class Agent:
            def run(self, prompt, ctx):
                return "ok"
        gated = GatedAgent(Agent(), 1)
        sem = gated.gate._sem
        gated.gate.enter = lambda notice=None: (notice(), sem.acquire())   # as if it had to wait for the slot
        gated.run("p", ctx)
        self.assertEqual(chat.log[-1][1:], ("post", WAIT_NOTICE))
        self.assertEqual(ctx.said, [])

    def test_a_question_moves_the_status_below_it(self):
        p, chat, clock = self.make(EDIT)
        p.step("기록 찾는 중")
        p.interrupted()
        clock.t += 0.1
        p.step("기록 만드는 중")
        self.assertEqual(chat.kinds(), ["post", "post"])

    def test_a_long_answer_closes_the_status_and_is_posted(self):
        p, chat, clock = self.make(EDIT)
        p.step("기록 찾는 중")
        self.assertFalse(p.done("가" * (progress.EDIT_MAX + 1)))
        self.assertIn("아래에 답을", chat.log[-1][2])

    def test_a_failing_chat_is_not_called_for_every_piece_of_the_answer(self):
        for caps in (EDIT, NO_EDIT):
            for failing in ("post", "edit_text"):
                if caps is NO_EDIT and failing == "edit_text":
                    continue
                with self.subTest(edit=caps.edit, failing=failing):
                    p, chat, clock = self.make(caps)
                    if failing == "edit_text":
                        p.step("먼저")          # a status message exists, so later updates edit it
                        clock.t += 5
                    tried = []

                    def fail(*a, **kw):
                        tried.append(1)
                        raise RuntimeError("chat is down")

                    setattr(chat, failing, fail)
                    with self.assertLogs("bot.progress", "WARNING"):
                        for i in range(200):   # a streamed answer: one update per delta, all within a second
                            clock.t += 0.001
                            p.step(f"{i}번째")
                    self.assertEqual(len(tried), 1)

    def test_chat_errors_never_stop_the_work(self):
        p, chat, clock = self.make(EDIT)

        def boom(*a, **k):
            raise RuntimeError("chat down")
        chat.post = chat.react = boom
        with self.assertLogs("bot.progress", "WARNING"):
            p.ack()
            p.step("x")
            self.assertFalse(p.done("답"))

    def test_routed_without_edits_posts_the_text(self):
        clock = Clock()
        chat = Chat(NO_EDIT, clock)
        Routed(chat).edit_text("C1", "m1", "새 글")
        self.assertEqual(chat.log, [(100.0, "post", "새 글")])


class AckOrderTests(unittest.TestCase):
    """The Secretary acknowledges before the model is called (the fake agent stands in for it)."""
    setUp = test_main.SecretaryTests.setUp
    on_event = test_main.SecretaryTests.on_event

    def test_reaction_comes_before_the_agent_runs(self):
        seen = []
        self.agent.behaviour = lambda tb: seen.append([n for n, _ in self.slack.calls])
        e = {"type": "app_mention", "channel": "C1", "user": "U0MINJI", "ts": "7.7", "text": "<@UBOT> 노트북 산 적 있어?"}
        self.assertEqual(self.on_event(e), "ask")
        self.assertEqual(seen, [["reactions_add"]])

    def test_without_reactions_a_message_acks_and_the_answer_replaces_it(self):
        self.messenger.capabilities = Capabilities(threads=True, edit=True, dm=True)
        seen = []
        self.agent.behaviour = lambda tb: seen.append([kw.get("text") for n, kw in self.slack.calls])
        e = {"type": "app_mention", "channel": "C1", "user": "U0MINJI", "ts": "8.8", "text": "<@UBOT> 노트북 산 적 있어?"}
        self.on_event(e)
        self.assertEqual(seen, [[progress.ACK_TEXT]])
        self.assertEqual(self.slack.named("reactions_add"), [])
        update = self.slack.named("chat_update")[-1]
        self.assertEqual(update["text"], "ask 끝")
        self.assertEqual(update["ts"], "1001.000100")           # the ack message
        self.assertEqual(len(self.slack.posts_to("C1")), 1)    # no second message: the ack became the answer

    def test_without_edits_or_reactions_ack_and_answer_are_two_messages(self):
        self.messenger.capabilities = Capabilities(threads=True, dm=True)
        e = {"type": "app_mention", "channel": "C1", "user": "U0MINJI", "ts": "9.9", "text": "<@UBOT> 노트북 산 적 있어?"}
        self.on_event(e)
        texts = [kw["text"] for kw in self.slack.posts_to("C1")]
        self.assertEqual(texts, [progress.ACK_TEXT, "ask 끝"])
        self.assertEqual(self.slack.named("chat_update"), [])


# --------------------------------------------------------------------------- streaming and the agent loop

def _usage(model="claude-sonnet-5-5"):
    return SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=8000,
                           cache_creation_input_tokens=100)


class _Stream:
    def __init__(self, events, message):
        self.events, self.message = events, message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self.events)

    def get_final_message(self):
        return self.message


class _API:
    def __init__(self, events, message):
        self.events, self.message = events, message

    def stream(self, **kwargs):
        return _Stream(self.events, self.message)


def _client(events, message):
    api = _API(events, message)
    return SimpleNamespace(messages=api, beta=SimpleNamespace(messages=api))


class StreamMeterTests(unittest.TestCase):
    def setUp(self):
        self.dir = fakes.make_repo(with_git=False)
        self.log = meter.log_path(self.dir)

    def test_stream_passes_text_and_tool_starts_and_meters_one_line(self):
        events = [SimpleNamespace(type="message_start"),
                  SimpleNamespace(type="text", text="찾아"), SimpleNamespace(type="text", text="볼게요"),
                  SimpleNamespace(type="content_block_start", content_block=SimpleNamespace(type="tool_use", name="search"))]
        message = SimpleNamespace(usage=_usage(), content=[], stop_reason="tool_use", model="claude-sonnet-5-5")
        m = meter.Meter(self.log, clock=lambda: 1797200000.0)
        llm = LLM(client=_client(events, message), meter=m)
        texts, tools = [], []

        def broken(_):
            raise RuntimeError("chat down")
        out, usage = llm.stream(model="claude-sonnet-5-5", system=[{"type": "text", "text": "s"}],
                                messages=[{"role": "user", "content": "hi"}], tools=[],
                                on_text=lambda t: (texts.append(t), broken(t)), on_tool=tools.append,
                                flow="ask", tier="L2")
        self.assertIs(out, message)
        self.assertEqual(texts, ["찾아", "볼게요"])           # a failing callback does not stop the stream
        self.assertEqual(tools, ["search"])
        self.assertIsNotNone(usage.first_ms)
        rows = list(meter.read(self.log))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual({k: row[k] for k in ("ts", "flow", "tier", "model", "in", "out", "cache_read", "cache_write")},
                         {"ts": 1797200000.0, "flow": "ask", "tier": "L2", "model": "claude-sonnet-5-5", "in": 1000,
                          "out": 200, "cache_read": 8000, "cache_write": 100})
        self.assertIsInstance(row["ms"], int)
        self.assertAlmostEqual(row["cost_usd"], usage.cost_usd(), places=6)
        self.assertNotIn("hi", self.log.read_text(encoding="utf-8"))   # no prompt or answer text in the log

    def test_a_web_search_shows_as_a_step(self):
        events = [SimpleNamespace(type="content_block_start",
                                  content_block=SimpleNamespace(type="server_tool_use", name="web_search"))]
        message = SimpleNamespace(usage=_usage(), content=[], stop_reason="end_turn", model="claude-sonnet-5-5")
        tools = []
        LLM(client=_client(events, message)).stream(model="claude-sonnet-5-5", system=[{"type": "text", "text": "s"}],
                                                    messages=[{"role": "user", "content": "hi"}], tools=[],
                                                    on_tool=tools.append)
        self.assertEqual(tools, ["web_search"])
        self.assertEqual(progress.tool_step("web_search"), "웹에서 찾는 중")
        self.assertEqual(progress.tool_step("web_fetch"), "웹 페이지 읽는 중")

    def test_call_without_callbacks_does_not_iterate_and_still_meters(self):
        message = SimpleNamespace(usage=_usage(), content=[], stop_reason="end_turn", model=None)
        m = meter.Meter(self.log)
        LLM(client=_client(None, message), meter=m).call(model="claude-haiku-5-5", system=[], messages=[], tools=[],
                                                         flow="receipt", tier="L1")
        self.assertEqual([r["flow"] for r in meter.read(self.log)], ["receipt"])

    def test_agent_loop_streams_steps_into_progress_and_labels_the_meter(self):
        class Recorder(progress.NullProgress):
            def __init__(self):
                self.steps, self.partials = [], []

            def step(self, text):
                self.steps.append(text)

            def partial(self, text):
                self.partials.append(text)

        def block(**kw):
            return SimpleNamespace(**kw)
        turns = [
            SimpleNamespace(content=[block(type="tool_use", id="t1", name="read_file", input={"path": "aljal.toml"})],
                            stop_reason="tool_use"),
            SimpleNamespace(content=[block(type="text", text="다 봤어요")], stop_reason="end_turn"),
        ]
        calls = []

        class LLMStub:
            def stream(self, *, on_text=None, on_tool=None, flow="", tier="", **kw):
                calls.append((flow, tier))
                msg = turns.pop(0)
                for b in msg.content:
                    if b.type == "tool_use":
                        on_tool(b.name)
                    else:
                        on_text(b.text[:2])
                        on_text(b.text[2:])
                return msg, Usage("claude-sonnet-5-5", 1, 1, 0, 0, 1)
        root = fakes.make_repo()
        rec = Recorder()
        ctx = RunContext(flow="ask", requester="@jun", requester_user="U0JUN", channel="D1", thread=None,
                         today=dt.date(2026, 12, 14), private=True, progress=rec)
        runner = AgentRunner(Settings("x", "y", root), RecordStore(root), People(root), lambda: load_app_config(root),
                             PendingQuestions(), llm=LLMStub())
        out = runner.run("p", ctx)
        self.assertIsInstance(out, AgentOutcome)
        self.assertEqual(out.text, "다 봤어요")
        self.assertEqual(rec.steps, ["파일 읽는 중", "`aljal.toml` 읽는 중"])   # at the call's start, then with its path
        self.assertEqual(rec.partials, ["다 ", "다 봤어요"])
        self.assertEqual(calls, [("ask", "L2"), ("ask", "L2")])


class MeterLogTests(unittest.TestCase):
    def setUp(self):
        self.dir = fakes.make_repo(with_git=False)
        self.log = meter.log_path(self.dir)

    def write(self, rows, path=None):
        path = path or self.log
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def at(self, y, mo, d, h=12):
        return dt.datetime(y, mo, d, h, tzinfo=KST).timestamp()

    def test_brief_line_from_a_sample_log(self):
        self.write([
            {"ts": self.at(2026, 12, 6, 23), "ms": 9000, "cost_usd": 5.0},           # the day before: not counted
            {"ts": self.at(2026, 12, 7, 0), "ms": 1000, "cost_usd": 0.10},
            {"ts": self.at(2026, 12, 7, 9), "ms": 2000, "cost_usd": 0.21},
            {"ts": self.at(2026, 12, 7, 23), "ms": 3300, "cost_usd": 0.10},
            {"ts": self.at(2026, 12, 8, 1), "ms": 9000, "cost_usd": 5.0},            # today: not counted
        ])
        with open(self.log, "a", encoding="utf-8") as f:
            f.write("not json\n")
        self.assertEqual(meter.brief_line(self.log, dt.date(2026, 12, 7), KST), "어제 AI 사용: 3건, $0.41, 평균 2.1초")

    def test_brief_line_counts_rotated_file_and_unpriced_calls(self):
        self.write([{"ts": self.at(2026, 12, 7), "ms": 1000, "cost_usd": 0.5}], self.log.with_name(self.log.name + ".1"))
        self.write([{"ts": self.at(2026, 12, 7), "ms": 3000, "cost_usd": None}])
        self.assertEqual(meter.brief_line(self.log, dt.date(2026, 12, 7), KST),
                         "어제 AI 사용: 2건, $0.50(가격 모르는 모델 1건 빼고), 평균 2.0초")

    def test_a_line_torn_by_a_crash_does_not_break_the_readers(self):
        self.write([{"ts": self.at(2026, 12, 7), "ms": 1000, "cost_usd": 0.5}])
        with open(self.log, "ab") as f:
            f.write('{"team": "경영'.encode()[:-1] + b"\n")   # cut inside a Korean character
        self.assertEqual(meter.brief_line(self.log, dt.date(2026, 12, 7), KST), "어제 AI 사용: 1건, $0.50, 평균 1.0초")

    def test_no_calls_no_line(self):
        self.assertEqual(meter.brief_line(self.log, dt.date(2026, 12, 7), KST), "")

    def test_log_is_size_bounded(self):
        m = meter.Meter(self.log, max_bytes=2000)
        u = Usage("claude-haiku-5-5", 10, 10, 0, 0, 5)
        for _ in range(500):
            m.record(u, flow="receipt", tier="L1")
        files = sorted(p.name for p in self.log.parent.iterdir() if p.name.startswith(meter.LOG_NAME))
        self.assertEqual(files, [meter.LOG_NAME, meter.LOG_NAME + ".1"])
        for name in files:
            self.assertLessEqual((self.log.parent / name).stat().st_size, 2000)
        self.assertGreater(len(list(meter.read(self.log))), 5)

    def test_shared_meter_is_one_per_file(self):
        self.assertIs(meter.Meter.shared(self.log), meter.Meter.shared(self.log))

    def test_team_brief_ends_with_yesterdays_usage(self):
        root = fakes.make_repo()
        self.write([{"ts": self.at(2026, 12, 7), "ms": 2100, "cost_usd": 0.41}], meter.log_path(root))
        slack = fakes.FakeSlack()
        s = Scheduler(RecordStore(root), People(root), SlackMessenger(slack), State(root / ".aljal/state.db"),
                      lambda: load_app_config(root), clock=fakes.fixed_clock(hour=8, minute=30))   # Tue 2026-12-08
        s.morning_brief()
        team = slack.posts_to("#ops")[0]["text"]
        self.assertTrue(team.endswith("어제 AI 사용: 1건, $0.41, 평균 2.1초"), team)


if __name__ == "__main__":
    unittest.main()
