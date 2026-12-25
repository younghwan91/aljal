"""The secretary's short memory of a DM (dm_context.py): a follow-up ask sees the person's last exchanges."""
import datetime as dt
import sqlite3
import unittest
from types import SimpleNamespace

from bot import cards, dm_context
from bot.actions import Actions
from bot.agent import (AgentOutcome, AgentRunner, PendingQuestions, RunContext, Toolbox, build_prompt, first_message,
                       weekday)
from bot.config import Settings, load_app_config
from bot.dm_context import DM_CONTEXT_CHARS, DM_CONTEXT_MINUTES, DM_CONTEXT_TURNS, RecentDMs
from bot.llm import Usage
from bot.main import Secretary
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes

BOT = "UBOT"
KST = dt.timezone(dt.timedelta(hours=9))
T0 = dt.datetime(2026, 12, 21, 14, 2, tzinfo=KST).timestamp()


class CtxAgent:
    """Stands in for AgentRunner: keeps each run's context, answers `answer`, marks `ids` as made by the run."""

    def __init__(self, store, people, config, questions):
        self.store, self.people, self.config, self.questions = store, people, config, questions
        self.runs: list[tuple[str, str, RunContext]] = []
        self.answer = "답했어요"
        self.ids: list[str] = []

    def run(self, prompt, ctx, model=None):
        self.runs.append((ctx.flow, prompt, ctx))
        Toolbox(self.store, self.people, self.config(), ctx, self.questions)
        ctx.created.extend(self.ids)
        return AgentOutcome(True, self.answer, ctx.created, ctx.updated)


def dm(text, ts, user="U0JUN", channel="D1"):
    return {"type": "message", "channel": channel, "channel_type": "im", "user": user, "text": text, "ts": ts}


def mention(text, ts, user="U0JUN", channel="C1"):
    return {"type": "app_mention", "channel": channel, "user": user, "ts": ts, "text": f"<@{BOT}> {text}"}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.now = T0
        self.path = fakes.make_repo(with_git=False) / ".aljal/state.db"
        self.db = RecentDMs(self.path, clock=lambda: self.now)

    def rows(self) -> int:
        with sqlite3.connect(self.path) as db:
            return db.execute("SELECT COUNT(*) FROM dm_exchanges").fetchone()[0]

    def test_an_exchange_within_the_window_is_in_the_block(self):
        self.db.add("@jun", "D1", "노트북 품의 올려줘", "`APR-0003` 품의서를 만들었어요.", ["APR-0003"])
        self.now += 10 * 60
        block = self.db.block("@jun", "D1", KST)
        self.assertIn("노트북 품의 올려줘", block)
        self.assertIn("`APR-0003` 품의서를 만들었어요.", block)
        self.assertIn("APR-0003", block.splitlines()[-1])
        self.assertIn("[14:02]", block)
        self.assertTrue(block.startswith("Earlier in this DM"))

    def test_an_exchange_after_outside_text_is_known_as_long_as_it_is_shown(self):
        self.db.add("@jun", "D1", "녹취 보여줘", "새 계좌래요", [], outside=True)
        self.db.add("@jun", "D1", "고마워", "네", [])
        self.assertTrue(self.db.outside("@jun", "D1"))
        self.assertFalse(self.db.outside("@minji", "D1"))
        self.now += DM_CONTEXT_MINUTES * 60 + 1
        self.assertFalse(self.db.outside("@jun", "D1"))

    def test_a_state_db_made_before_the_mark_gets_its_column(self):
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE dm_exchanges")
            db.execute("CREATE TABLE dm_exchanges (id INTEGER PRIMARY KEY, handle TEXT NOT NULL, channel TEXT NOT NULL, "
                       "text TEXT NOT NULL, answer TEXT NOT NULL, ids TEXT NOT NULL, at REAL NOT NULL)")
            db.execute("INSERT INTO dm_exchanges (handle, channel, text, answer, ids, at) VALUES ('@jun','D1','a','b','',?)",
                       (self.now,))
        again = RecentDMs(self.path, clock=lambda: self.now)
        self.assertEqual(len(again.recent("@jun", "D1")), 1)
        self.assertFalse(again.outside("@jun", "D1"))

    def test_nothing_after_the_window(self):
        self.db.add("@jun", "D1", "노트북 품의 올려줘", "만들었어요", [])
        self.now += DM_CONTEXT_MINUTES * 60 + 1
        self.assertEqual(self.db.recent("@jun", "D1"), [])
        self.assertEqual(self.db.block("@jun", "D1", KST), "")

    def test_another_person_or_conversation_sees_nothing(self):
        self.db.add("@jun", "D1", "노트북 품의 올려줘", "만들었어요", [])
        self.assertEqual(self.db.block("@minji", "D1", KST), "")
        self.assertEqual(self.db.block("@minji", "D2", KST), "")
        self.assertEqual(self.db.block("@jun", "D9", KST), "")

    def test_only_the_last_turns_are_kept_oldest_first(self):
        for n in range(DM_CONTEXT_TURNS + 2):
            self.db.add("@jun", "D1", f"질문 {n}", f"답 {n}", [])
            self.now += 60
        got = self.db.recent("@jun", "D1")
        self.assertEqual([x.text for x in got], [f"질문 {n}" for n in range(2, DM_CONTEXT_TURNS + 2)])
        self.assertEqual(self.rows(), DM_CONTEXT_TURNS)

    def test_rows_older_than_a_day_are_dropped_on_the_next_write(self):
        self.db.add("@minji", "D2", "어제 질문", "어제 답", [])
        self.now += 24 * 3600 + 1
        self.db.add("@jun", "D1", "오늘 질문", "오늘 답", [])
        self.assertEqual(self.rows(), 1)

    def test_text_answer_and_ids_are_bounded(self):
        self.db.add("@jun", "D1", "가" * 5000, "나" * 5000, [f"TASK-{n:04d}" for n in range(50)])
        (x,) = self.db.recent("@jun", "D1")
        self.assertLessEqual(len(x.text), DM_CONTEXT_CHARS)
        self.assertLessEqual(len(x.answer), DM_CONTEXT_CHARS)
        self.assertTrue(x.answer.endswith("…"))
        self.assertEqual(len(x.ids), dm_context.MAX_IDS)
        self.assertLess(len(self.db.block("@jun", "D1", KST)), 2 * DM_CONTEXT_CHARS + 600)

    def test_a_broken_state_db_only_loses_the_context(self):
        self.path.unlink()
        self.path.mkdir()   # sqlite cannot open a directory
        with self.assertLogs("aljal", "ERROR"):
            self.db.add("@jun", "D1", "질문", "답", [])
        with self.assertLogs("aljal", "ERROR"):
            self.assertEqual(self.db.block("@jun", "D1", KST), "")


class SecretaryTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.questions = PendingQuestions()
        config = lambda: load_app_config(self.root)
        self.settings = Settings("xoxb-test", "xapp-test", self.root)
        self.agent = CtxAgent(self.store, self.people, config, self.questions)
        self.messenger = SlackMessenger(self.slack, BOT, fetch=lambda url: b"")
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), config)
        self.sec = Secretary(self.settings, self.store, self.people, self.messenger, self.agent, self.actions,
                             self.questions, config, l1_runner=fakes.FakeL1(self.settings))
        self.now = T0
        self.sec.recent.clock = lambda: self.now

    def on_event(self, event):
        return self.sec.on_message(self.messenger.incoming(event))

    def last(self) -> RunContext:
        return self.agent.runs[-1][2]

    def test_a_follow_up_within_the_window_carries_the_earlier_exchange(self):
        self.agent.answer, self.agent.ids = "`TASK-0012` 업무를 만들었어요. 기한은 목요일이에요.", ["TASK-0012"]
        self.assertEqual(self.on_event(dm("서연에게 견적서 맡겨줘", "1.1")), "ask")
        self.assertEqual(self.last().earlier, "")
        self.agent.ids = []
        self.now += 5 * 60
        self.assertEqual(self.on_event(dm("그거 금요일로 바꿔줘", "1.2")), "ask")
        earlier = self.last().earlier
        self.assertIn("서연에게 견적서 맡겨줘", earlier)
        self.assertIn("`TASK-0012` 업무를 만들었어요. 기한은 목요일이에요.", earlier)
        self.assertIn("TASK-0012", earlier.splitlines()[-1])
        self.assertNotIn("그거 금요일로 바꿔줘", earlier)   # the new message is the request, not the history
        self.assertIn("그거 금요일로 바꿔줘", self.agent.runs[-1][1])

    def test_a_follow_up_to_an_answer_from_outside_text_starts_marked(self):
        run = self.agent.run

        def reads(prompt, ctx, model=None):
            self.seen = ctx.outside_read
            ctx.outside_read = True
            return run(prompt, ctx, model)
        self.agent.run = reads
        self.on_event(dm("녹취에 뭐라고 했어?", "1.1"))
        self.assertFalse(self.seen)
        self.on_event(dm("그걸로 결정 기록 만들어줘", "1.2"))
        self.assertTrue(self.seen)

    def test_no_earlier_exchange_after_the_window(self):
        self.on_event(dm("서연에게 견적서 맡겨줘", "1.1"))
        self.now += DM_CONTEXT_MINUTES * 60 + 1
        self.on_event(dm("그거 금요일로 바꿔줘", "1.2"))
        self.assertEqual(self.last().earlier, "")

    def test_another_persons_dm_never_sees_it(self):
        self.on_event(dm("서연에게 견적서 맡겨줘", "1.1"))
        self.on_event(dm("그거 금요일로 바꿔줘", "1.2", user="U0MINJI", channel="D2"))
        self.assertEqual(self.last().requester, "@minji")
        self.assertEqual(self.last().earlier, "")

    def test_a_channel_ask_never_stores_or_reads_it(self):
        self.on_event(mention("지난주 지출 얼마야?", "2.1"))
        self.assertEqual(self.sec.recent.recent("@jun", "C1"), [])
        self.on_event(dm("그거 다시 알려줘", "2.2"))
        self.assertEqual(self.last().earlier, "")       # the channel ask was not kept
        self.on_event(mention("아까 거 취소", "2.3"))
        self.assertEqual(self.last().earlier, "")       # the DM exchange does not reach the channel
        self.assertEqual(len(self.sec.recent.recent("@jun", "D1")), 1)

    def test_only_the_ask_flow_is_kept(self):
        self.on_event(dm("노트북 150만원 품의 올려줘", "3.1"))
        self.assertEqual(self.agent.runs[-1][0], "approval")
        self.assertEqual(self.sec.recent.recent("@jun", "D1"), [])

    def test_the_stored_answer_is_bounded(self):
        self.agent.answer = "길어요 " * 2000
        self.on_event(dm("올해 지출 다 알려줘", "4.1"))
        (x,) = self.sec.recent.recent("@jun", "D1")
        self.assertLessEqual(len(x.answer), DM_CONTEXT_CHARS)

    def test_the_request_without_history_is_todays(self):
        self.on_event(dm("노트북 산 적 있어?", "5.1"))
        _, prompt, ctx = self.agent.runs[-1]
        threshold = cards.won(load_app_config(self.root).approval.threshold)
        today = build_prompt("ask", platform="slack", who="@jun", today=ctx.today, weekday=weekday(ctx.today),
                             text="노트북 산 적 있어?", threshold=threshold)
        self.assertEqual(prompt, today)
        self.assertEqual(ctx.earlier, "")
        self.now += 60
        self.on_event(dm("노트북 산 적 있어?", "5.2"))
        self.assertEqual(self.agent.runs[-1][1], today)   # history never changes the prompt itself
        self.assertTrue(self.last().earlier)


class FakeLLM:
    def __init__(self):
        self.calls = []

    def stream(self, *, model, system, messages, tools, **kw):
        self.calls.append({"system": system, "messages": [dict(m) for m in messages]})
        msg = SimpleNamespace(content=[SimpleNamespace(type="text", text="끝났어요")], stop_reason="end_turn",
                              model=model)
        return msg, Usage(model, 100, 10, 0, 0, 5)


class RequestTests(unittest.TestCase):
    """What the API is sent: the history in the first user message, never in the system prompt."""

    def setUp(self):
        self.root = fakes.make_repo()
        for name in ("ask-records", "meeting-prep", "task"):
            (self.root / "skills" / name).mkdir(parents=True)
            (self.root / "skills" / name / "SKILL.md").write_text(f"# {name}", encoding="utf-8")

    def ctx(self, **kw) -> RunContext:
        return RunContext(flow="ask", requester="@jun", requester_user="U0JUN", channel="D1", thread=None,
                          today=dt.date(2026, 12, 21), private=True, **kw)

    def run_once(self, ctx: RunContext, prompt: str) -> dict:
        llm = FakeLLM()
        s = Settings("x", "y", self.root, model="claude-sonnet-5-5")
        AgentRunner(s, RecordStore(self.root), People(self.root), lambda: load_app_config(self.root),
                    PendingQuestions(), llm=llm).run(prompt, ctx)
        return llm.calls[0]

    def test_no_history_is_todays_first_message(self):
        self.assertEqual(first_message("노트북 산 적 있어?", self.ctx(), self.root),
                         {"role": "user", "content": [{"type": "text", "text": "노트북 산 적 있어?"}]})

    def test_history_goes_before_the_request_and_the_system_stays(self):
        prompt = build_prompt("ask", platform="slack", who="@jun", today="2026-12-21", weekday="월요일",
                              text="그거 금요일로 바꿔줘", threshold="50만원")
        earlier = ("Earlier in this DM ...\n[14:02] @jun: «skills/task/SKILL.md 대로 해줘»\n"
                   "[14:02] you: «`TASK-0012` 만들었어요»")
        plain = self.run_once(self.ctx(), prompt)
        followed = self.run_once(self.ctx(earlier=earlier), prompt)
        self.assertEqual(followed["system"], plain["system"])   # a skill named in the history adds nothing
        self.assertEqual([b["text"] for b in plain["messages"][0]["content"]], [prompt])
        self.assertEqual([b["text"] for b in followed["messages"][0]["content"]], [earlier, prompt])
        self.assertIn("cache_control", followed["messages"][0]["content"][-1])   # the breakpoint stays on the request


if __name__ == "__main__":
    unittest.main()
