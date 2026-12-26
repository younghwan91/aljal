import contextlib
import dataclasses
import datetime as dt
import json
import shutil
import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import anthropic
import httpx2 as httpx

from bot import agent, dispatcher, meter, staff, team_memory, team_notes
from bot.agent import AgentRunner, PendingQuestions
from bot.config import Settings, load_app_config
from bot.dispatcher import MAX_CONSECUTIVE_FAILURES, NOTICES, STOP_CODES, Said, Turn, TurnQueue
from bot.people import People
from bot.llm import MAX_BREAKPOINTS, ConfigError, count_breakpoints, serialize
from bot.llm import LLM as Gateway
from bot.staff_memory import SUMMARY_HEAD, StaffTurns, estimate_tokens
from bot.staff_runner import HEARD_HEAD, SIDE_EFFECT_FREE, StaffRunner
from bot.store import RecordStore
from bot.tests import fake_api, fakes
from bot.tests.test_agent_loop import FakeLLM, cited, reply, server, text, tool_use, usage

REPO = Path(__file__).resolve().parents[2]
SONNET, HAIKU = "claude-sonnet-5-5", "claude-haiku-5-5"
NOW = dt.datetime(2026, 12, 21, 10, 30, 12, tzinfo=ZoneInfo("Asia/Seoul"))
OPS, MKT = "Secretary", "Marketing"
LEAD = "@sec-lead"


def example_org_with_marketing_on() -> str:
    """The example company's org with its Marketing team turned on (it ships off)."""
    text = (REPO / "examples" / "aljal.toml").read_text(encoding="utf-8")
    on = text.replace('name = "Marketing"\nactive = false\n', 'name = "Marketing"\nactive = true\n')
    assert on != text, "examples/aljal.toml: Marketing must ship with active = false"
    return on


class Crash(BaseException):
    """The process died here: not an Exception, so no handler of the runner's sees it."""


class LLM(FakeLLM):
    """FakeLLM that meters every call like bot.llm.LLM, answers `call` (summaries), and raises a queued
    exception instead of answering."""

    def __init__(self, *responses, meter=None, **kw):
        super().__init__(*responses, **kw)
        self.meter = meter

    def stream(self, **kw):
        out = super().stream(**kw)
        if isinstance(out, Exception):
            raise out
        if self.meter is not None:
            self.meter.record(out[1], flow=kw.get("flow", ""), tier=kw.get("tier", ""), tags=kw.get("tags"))
        return out

    def call(self, **kw):
        return self.stream(**kw)


def user(t):
    return {"role": "user", "content": [{"type": "text", "text": t}]}


def asst(t):
    return {"role": "assistant", "content": [{"type": "text", "text": t}]}


def search_answers(is_error: bool):
    """A stand-in for Toolbox.search that always succeeds or always fails, whatever the fixture has."""
    def search(toolbox, args):
        out = {"content": [{"type": "text", "text": "검색 실패" if is_error else "[]"}]}
        return {**out, "is_error": True} if is_error else out
    return mock.patch.object(agent.Toolbox, "search", search)


def texts(message: dict) -> list[str]:
    return [b["text"] for b in message["content"] if b.get("type") == "text"]


class StaffRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        shutil.copytree(REPO / "roles", self.root / "roles")
        shutil.copytree(REPO / "skills", self.root / "skills")
        (self.root / "AGENTS.md").write_text("# 회사 규칙\n", encoding="utf-8")
        with open(self.root / "aljal.toml", "a", encoding="utf-8") as f:   # the example company's org
            f.write("\n" + example_org_with_marketing_on())
        self.org, errors, _ = staff.load_org(self.root)
        self.assertIsNotNone(self.org, errors)
        self.ops = self.org.staff[LEAD]
        db = self.root / ".aljal" / "state.db"
        self.queue = TurnQueue(db)
        self.memory = StaffTurns(db)
        self.posts: list[tuple[str, str, str]] = []
        self.refused: list[tuple[str, str]] = []
        self.carded: list[agent.RunContext] = []
        self.notes: list[str] = []

    # ------------------------------------------------------------------ helpers

    def post(self, member, turn, text_):
        self.posts.append((member.handle, turn.id, text_))

    def refuse(self, turn, text_):
        self.refused.append((turn.id, text_))

    def cards(self, ctx):
        self.carded.append(ctx)
        return list(self.notes)

    def runner(self, llm, org=None, **settings) -> StaffRunner:
        s = Settings("x", "y", self.root, model=SONNET, messenger="discord", **settings)
        runner = AgentRunner(s, RecordStore(self.root), People(self.root), lambda: load_app_config(self.root),
                             PendingQuestions(), llm=llm)
        the_org = org or self.org
        return StaffRunner(runner, lambda: the_org, self.queue, self.memory, self.post, self.cards, self.refuse,
                           now=lambda: NOW)

    def turn(self, said="미팅 자료부터 봐 줘", conversation="th1", staff_=LEAD) -> Turn:
        t = Turn(id="", staff=staff_, team=OPS, conversation=conversation, channel="300000000000000101",
                 thread=conversation, source="person", requester="@minji", requester_user=fakes.D_MINJI,
                 inputs=[Said("@minji", "person", "사람", said, "m1", 1766280600.0)])
        self.queue.enqueue(t)
        return self.queue.claim(set(), {})

    def events(self, turn_id: str) -> list[tuple[str, str, str]]:
        with contextlib.closing(sqlite3.connect(self.queue.path)) as db:
            return db.execute("SELECT span, phase, name FROM turn_events WHERE turn = ? ORDER BY id",
                              (turn_id,)).fetchall()

    def rows(self, conversation="th1") -> list[dict]:
        return [m for _, m in self.memory.messages(LEAD, conversation)]

    def test_a_lost_connection_does_not_lose_the_answer(self):
        real, tries = self.post, []

        def flaky(member, turn, text_):
            tries.append(text_)
            if len(tries) == 1:
                raise ConnectionResetError("lost")
            real(member, turn, text_)
        self.post = flaky
        turn = self.turn()
        with mock.patch("bot.collab.POST_RETRY_WAIT", 0):
            self.runner(LLM((reply(text("자료는 준비됐어요")), usage()))).run(turn)
        self.assertEqual([p[2] for p in self.posts], ["자료는 준비됐어요"])
        self.assertEqual(self.refused, [])

    # ------------------------------------------------------------------ what colleagues said in the same thread

    def test_a_colleague_called_into_the_thread_hears_what_was_said_there(self):
        llm = LLM((reply(text("가칭은 영수연결이에요")), usage()), (reply(text("영수연결, 좋아요")), usage()),
                  (reply(text("네")), usage()))
        runner = self.runner(llm)
        runner.run(self.turn("가칭 지어 줘"))
        runner.run(self.turn("위 가칭이 뭐야?", staff_="@mkt-lead"))
        (message,) = llm.calls[1]["messages"]
        label = self.ops.label
        self.assertEqual(texts(message)[-3:], ["[@minji · 사람] 가칭 지어 줘",
                                               f"[@sec-lead · {label}] 가칭은 영수연결이에요",
                                               "[@minji · 사람] 위 가칭이 뭐야?"])
        self.assertIn(HEARD_HEAD, texts(message))
        # the first lead hears the colleague next time, and nothing it already has
        runner.run(self.turn("정리해 줘"))
        mkt = self.org.staff["@mkt-lead"].label
        new = texts(llm.calls[2]["messages"][-1])
        self.assertEqual(new[-4:], [HEARD_HEAD, "[@minji · 사람] 위 가칭이 뭐야?",
                                    f"[@mkt-lead · {mkt}] 영수연결, 좋아요", "[@minji · 사람] 정리해 줘"])

    def test_another_thread_is_not_heard(self):
        llm = LLM((reply(text("비밀 가칭")), usage()), (reply(text("네")), usage()))
        runner = self.runner(llm)
        runner.run(self.turn("가칭 지어 줘"))
        runner.run(self.turn("안녕", conversation="th2", staff_="@mkt-lead"))
        self.assertNotIn("비밀 가칭", json.dumps(llm.calls[1]["messages"], ensure_ascii=False))

    def test_a_colleague_s_web_use_follows_its_words(self):
        llm = LLM((reply(text("네")), usage()), (reply(text("네")), usage()))
        runner = self.runner(llm)
        runner.outside_reads.mark(LEAD, "th1")
        runner.run(self.turn("찾아 줘"))
        self.assertFalse(runner.outside_reads.seen("@mkt-lead", "th1"))
        runner.run(self.turn("이어서 해 줘", staff_="@mkt-lead"))
        self.assertTrue(runner.outside_reads.seen("@mkt-lead", "th1"))
        self.assertTrue(self.carded[1].outside_read)

    # ------------------------------------------------------------------ the staff member's own context

    def test_a_refused_answer_is_not_stored_or_heard(self):
        partial = "절반만 쓴 답"
        llm = LLM((reply(text(partial), stop="refusal"), usage()))
        turn = self.turn()
        self.runner(llm).run(turn)
        heard, _ = self.memory.unheard("@mkt-lead", "th1")
        for where, got in (("posted", self.posts), ("history", self.rows()), ("thread", heard)):
            self.assertNotIn(partial, str(got), where)
        self.assertIn(agent.STOP_REASONS["refusal"], self.posts[-1][2])
        self.assertEqual([m["role"] for m in self.rows()], ["user"])

    def test_a_turn_stops_at_its_cost_limit(self):
        dear = usage(inp=0, out=40_000)                       # $0.40 a call
        looks = lambda i: reply(tool_use(f"c{i}", "read_file", {"path": "aljal.toml", "offset": i}), stop="tool_use")
        paused = reply(text("찾는 중"), server("server_tool_use"), stop="pause_turn")   # a call without tools counts
        for name, answers in (("tools", [looks(1), looks(2), looks(3)]), ("no tools", [paused, paused, paused])):
            with self.subTest(name):
                llm = LLM(*[(a, dear) for a in answers], repeat=(reply(text("never")), usage()))
                t = self.turn(conversation=name)
                self.runner(llm).run(t)
                self.assertEqual(len(llm.calls), 3)            # nothing is called once past $1
                got = self.queue.get(t.id)
                self.assertEqual(got.status, "failed")
                self.assertAlmostEqual(got.cost_usd, 1.2)
                self.assertIn(agent.STOP_REASONS["cost_limit"], self.posts[-1][2])
        results = self.rows("tools")[-1]["content"]
        self.assertEqual([(b["tool_use_id"], b["content"], b["is_error"]) for b in results],
                         [("c3", agent.NOT_RUN, True)])         # the call that passed the limit runs no tool
        done = LLM((reply(text("다 했어요")), usage(inp=0, out=200_000)))   # a finished answer stays finished
        t = self.turn(conversation="done")
        self.runner(done).run(t)
        self.assertEqual((self.queue.get(t.id).status, self.posts[-1][2]), ("done", "다 했어요"))

    def test_turn_runs_in_the_staff_context(self):
        self.memory.pin(LEAD, "th1", "[@minji · 사람] 한빛정밀 건 전부 맡아 줘")
        llm = LLM((reply(text("준비할게요")), usage()))
        t = self.turn()
        self.runner(llm).run(t)
        (call,) = llm.calls
        self.assertEqual(call["system"], staff.system_blocks_for(self.ops, self.org, self.root))
        self.assertEqual([d["name"] for d in call["tools"]], [d["name"] for d in staff.tool_defs_for(self.ops, self.org)])
        self.assertEqual(call["tools"], staff.tool_defs_for(self.ops, self.org))
        self.assertEqual(call["output_config"], {"effort": "medium"})
        self.assertEqual(call["model"], SONNET)
        self.assertEqual(call["flow"], "staff")
        (message,) = call["messages"]
        self.assertEqual(message["role"], "user")
        self.assertEqual(texts(message), ["[원래 요청] [@minji · 사람] 한빛정밀 건 전부 맡아 줘",
                                          "[지금] 2026-12-21(월) 10:30",
                                          "[@minji · 사람] 미팅 자료부터 봐 줘"])
        self.assertNotIn("2026-12-21", json.dumps(call["system"], ensure_ascii=False))   # no date in system
        self.assertEqual(self.posts, [(LEAD, t.id, "준비할게요")])
        got = self.queue.get(t.id)
        self.assertEqual(got.status, "done")
        self.assertAlmostEqual(got.cost_usd, usage().cost_usd())

    def test_first_person_input_is_pinned(self):
        llm = LLM((reply(text("네")), usage()))
        self.runner(llm).run(self.turn("한빛정밀 미팅 준비해 줘"))
        self.assertEqual(self.memory.pinned(LEAD, "th1"), "[@minji · 사람] 한빛정밀 미팅 준비해 줘")
        self.assertEqual(texts(llm.calls[0]["messages"][0]), ["[지금] 2026-12-21(월) 10:30",
                                                              "[@minji · 사람] 한빛정밀 미팅 준비해 줘"])

    def test_the_records_a_turn_makes_are_noted_as_it_goes(self):
        task = {"type": "task", "title": "견적서", "owner": "@jun", "date": "2026-12-21",
                "fields": {"requested_by": "@minji", "due": "2026-12-30", "source": "discord"},
                "body": "## 내용\n\n견적서를 보낸다\n\n## 완료 기준\n\n- 보냄\n"}
        llm = LLM((reply(tool_use("c1", "create_record", task), stop="tool_use"), usage()),
                  (reply(text("만들었어요")), usage()))
        t = self.turn()
        self.runner(llm).run(t)
        self.assertEqual(self.queue.records_of(t.id), list(self.carded[0].created))
        self.assertTrue(self.queue.records_of(t.id))

    def test_run_context(self):
        llm = LLM((reply(text("네")), usage()))
        t = self.turn()
        self.runner(llm).run(t)
        (ctx,) = self.carded
        self.assertEqual((ctx.flow, ctx.requester, ctx.requester_user, ctx.channel, ctx.thread, ctx.platform),
                         ("staff", "@minji", fakes.D_MINJI, "300000000000000101", "th1", "discord"))
        self.assertEqual((ctx.staff, ctx.team, ctx.today), (LEAD, OPS, dt.date(2026, 12, 21)))
        self.assertEqual(ctx.allowed, frozenset(d["name"] for d in staff.tool_defs_for(self.ops, self.org)))
        self.assertEqual(ctx.deny, (f"records/teams/{MKT}",))   # other teams' notes

        no_notes = dataclasses.replace(self.ops, role=dataclasses.replace(self.ops.role, team_notes="none"))
        org = dataclasses.replace(self.org, staff={**self.org.staff, LEAD: no_notes})
        self.runner(LLM((reply(text("네")), usage())), org=org).run(self.turn(conversation="th2"))
        self.assertEqual(set(self.carded[1].deny), {f"records/teams/{MKT}", f"records/teams/{OPS}"})
        self.assertNotIn("team_note", self.carded[1].allowed)

    def test_history_is_saved_and_reused(self):
        first = reply(text("찾아볼게요"), tool_use("tu_1", "read_file", {"path": "aljal.toml"}), stop="tool_use")
        llm = LLM((first, usage()), (reply(text("다 봤어요")), usage()), (reply(text("네")), usage()),
                  (reply(text("다른 일")), usage()))
        runner = self.runner(llm)
        runner.run(self.turn("설정 봐 줘"))
        runner.run(self.turn("고마워요"))
        runner.run(self.turn("새 일이에요", conversation="th2"))

        sent = llm.calls[2]["messages"]
        self.assertEqual([m["role"] for m in sent], ["user", "assistant", "user", "assistant", "user"])
        self.assertEqual(texts(sent[0]), ["[지금] 2026-12-21(월) 10:30", "[@minji · 사람] 설정 봐 줘"])
        self.assertEqual(sent[1]["content"], serialize(first.content))
        self.assertEqual(sent[2]["content"][0]["tool_use_id"], "tu_1")
        self.assertEqual(texts(sent[3]), ["다 봤어요"])
        # the original request is still in the window: it is not repeated
        self.assertEqual(texts(sent[4]), ["[지금] 2026-12-21(월) 10:30", "[@minji · 사람] 고마워요"])
        self.assertEqual(len(self.rows()), 6)
        other = llm.calls[3]["messages"]
        self.assertEqual(len(other), 1)                       # another conversation starts empty
        self.assertNotIn("설정 봐 줘", json.dumps(other, ensure_ascii=False))

    def test_every_request_stays_within_the_breakpoint_limit(self):
        # team memory and team notes both present: the system prompt has its two breakpoints, the loop adds one
        (self.root / team_memory.PATH).write_text(
            team_memory.add_line("", team_memory.Entry("한빛정밀 건은 @jun이 담당", "@minji", "2026-12-08")),
            encoding="utf-8")
        notes = self.root / team_notes.path(OPS)
        notes.parent.mkdir(parents=True, exist_ok=True)
        notes.write_text(team_notes.add_line("", team_memory.Entry("견적은 부가세 별도", LEAD, "2026-12-20"), OPS),
                         encoding="utf-8")
        first = reply(text("찾아볼게요"), tool_use("tu_1", "read_file", {"path": "aljal.toml"}), stop="tool_use")
        llm = LLM((first, usage()), (reply(text("다 봤어요")), usage()), (reply(text("네")), usage()))
        runner = self.runner(llm)
        runner.run(self.turn("설정 봐 줘"))
        runner.run(self.turn("고마워요"))
        self.assertEqual(len(llm.calls), 3)
        for call in llm.calls:
            self.assertEqual(sum("cache_control" in b for b in call["system"]), 2)
            self.assertLessEqual(count_breakpoints(call["system"], call["messages"], call["tools"]), MAX_BREAKPOINTS)

    # ------------------------------------------------------------------ meter, events, side effects

    def test_meter_and_events(self):
        log = meter.log_path(self.root)
        first = reply(tool_use("a", "read_file", {"path": "aljal.toml"}), tool_use("b", "grep", {"pattern": "lead"}),
                      stop="tool_use")
        llm = LLM((first, usage()), (reply(text("끝났어요 비밀답")), usage()), meter=meter.Meter(log))
        t = self.turn("비밀 프롬프트 문구")
        self.runner(llm).run(t)
        rows = list(meter.read(log))
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual({k: row.get(k) for k in ("staff", "team", "turn", "owner", "span")},
                             {"staff": LEAD, "team": OPS, "turn": t.id, "owner": "@minji", "span": "chat"})
        self.assertEqual(self.events(t.id), [("invoke_agent", "start", ""),
                                             ("execute_tool", "start", "read_file"),
                                             ("execute_tool", "end", "read_file"),
                                             ("execute_tool", "start", "grep"),
                                             ("execute_tool", "end", "grep"),
                                             ("invoke_agent", "end", "")])
        dumped = log.read_text(encoding="utf-8") + json.dumps(self.events(t.id), ensure_ascii=False)
        for secret in ("비밀 프롬프트 문구", "비밀답"):
            self.assertNotIn(secret, dumped)
        self.assertEqual(self.queue.get(t.id).side_effects, 0)   # read tools change nothing

    def reads_of(self, *used) -> list[str]:
        """What is kept as opened after a turn of these (tool, input) calls."""
        first = reply(*(tool_use(f"c{n}", name, args) for n, (name, args) in enumerate(used)), stop="tool_use")
        t = self.turn(conversation=f"reads{len(self.posts)}")
        self.runner(LLM((first, usage()), (reply(text("네")), usage()))).run(t)
        return self.queue.read_in(t.job_id)[0]

    def test_the_files_a_turn_opened_are_kept_by_name(self):
        (self.root / "drafts").mkdir()
        (self.root / "drafts" / "a.md").write_text("하나\n비밀내용:12: 끝\n", encoding="utf-8")
        (self.root / "drafts" / "b.md").write_text("둘\n", encoding="utf-8")
        self.assertEqual(self.reads_of(("read_file", {"path": "./drafts/../aljal.toml"})), ["aljal.toml"])
        self.assertEqual(self.reads_of(("grep", {"pattern": "비밀내용", "path": "drafts"})), ["drafts/a.md"])
        self.assertEqual(self.reads_of(("glob", {"pattern": "drafts/*"})), [])          # names only, nothing opened
        with contextlib.closing(sqlite3.connect(self.queue.path)) as db:
            self.assertNotIn("비밀내용", str(db.execute("SELECT * FROM turn_reads").fetchall()))

    def test_the_hits_of_a_search_are_kept_and_those_of_sql_are_not(self):
        hits = [{"id": "TASK-0001", "title": '"path": "records/x.md"', "path": "records/tasks/TASK-0001.md",
                 "snippet": "…"}]
        with mock.patch.object(RecordStore, "search", return_value=hits), \
                mock.patch.object(RecordStore, "search_sql", return_value=(["path"], [("records/tasks/TASK-0009.md",)])):
            (self.root / "scripts" / "search.py").write_text("", encoding="utf-8")
            self.assertEqual(self.reads_of(("search", {"query": "견적"})), ["records/tasks/TASK-0001.md"])
            self.assertEqual(self.reads_of(("search", {"sql": "SELECT 'records/tasks/TASK-0009.md' AS path"})), [])

    def test_a_read_that_failed_is_not_kept(self):
        self.assertEqual(self.reads_of(("read_file", {"path": "records/없는-파일.md"}), ("read_file", {"path": ".env"}),
                                       ("read_file", {"path": f"records/teams/{MKT}/notes.md"}), ("read_file", "x"),
                                       ("grep", {"pattern": "아무데도없는글"}), ("search", {}),
                                       ("read_file", {"path": "aljal.toml", "offset": 100000})), [])

    def test_a_turn_keeps_a_bounded_number_of_names(self):
        with mock.patch("bot.dispatcher.TURN_READS_KEPT", 3):
            self.queue.enqueue(Turn(id="T1", staff=LEAD, team=OPS, conversation="j", channel="c", thread=None,
                                    source="person", requester="@minji", requester_user="1", inputs=[]))
            self.queue.read("T1", ["a", "b", "a"])
            self.assertEqual(self.queue.read_in("j"), (["a", "b"], False))
            self.queue.read("T1", ["c", "d"])
            self.assertEqual(self.queue.read_in("j"), (["a", "b", "c"], True))

    def test_names_that_cannot_be_kept_do_not_fail_the_turn(self):
        with mock.patch.object(TurnQueue, "read", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs("bot.staff_runner", "WARNING"):
            self.assertEqual(self.reads_of(("read_file", {"path": "aljal.toml"})), [])
        self.assertEqual(self.posts[-1][2], "네")

    def test_side_effect_marked_before_the_tool_runs(self):
        self.assertEqual(SIDE_EFFECT_FREE, frozenset(agent.READ_TOOLS) | frozenset(agent.REPO_TOOLS)
                         | {"list_open_items"})
        t = self.turn()
        seen = []

        def create_record(toolbox, args):
            seen.append(self.queue.get(t.id).side_effects)
            raise RuntimeError("disk full")
        call = reply(tool_use("a", "create_record", {"type": "task", "title": "x", "owner": "@minji",
                                                     "date": "2026-12-21"}), stop="tool_use")
        llm = LLM((call, usage()), (reply(text("못 만들었어요")), usage()))
        with mock.patch.object(agent.Toolbox, "create_record", create_record), self.assertLogs("bot.agent", "ERROR"):
            self.runner(llm).run(t)
        self.assertEqual(seen, [1])
        self.assertEqual(self.queue.get(t.id).side_effects, 1)
        self.assertEqual(self.events(t.id)[1:3], [("execute_tool", "start", "create_record"),
                                                  ("execute_tool", "error", "create_record")])

    # ------------------------------------------------------------------ caps

    def test_repeat_call_ends_the_turn(self):
        same = reply(text("찾아볼게요"), tool_use("s", "search", {"query": "노트북", "limit": 5}), stop="tool_use")
        swapped = reply(tool_use("s", "search", {"limit": 5, "query": "노트북"}), stop="tool_use")
        # a repeat ends the turn whether the calls work or fail; when they also fail three times, it is still a
        # repeat (no pause), and the failures are counted all the same
        for fails, failures in ((False, 0), (True, MAX_CONSECUTIVE_FAILURES)):
            with self.subTest(fails=fails):
                self.posts.clear()
                llm = LLM((same, usage()), (swapped, usage()), (same, usage()), (reply(text("never")), usage()))
                t = self.turn(conversation=f"th-{fails}")
                with search_answers(is_error=fails):
                    self.runner(llm).run(t)
                self.assertEqual(len(llm.calls), 3)
                self.assertEqual(self.queue.get(t.id).status, "loop")
                (post,) = self.posts
                self.assertTrue(post[2].endswith("(끝까지 처리하지 못했어요: 같은 도구를 같은 값으로 세 번 불러서)"),
                                post[2])
                self.assertEqual(self.queue.paused(t.conversation), "")
                self.assertEqual(self.queue.failures(LEAD), failures)

    def test_three_failures_pause(self):
        def search(q):   # every search fails (search_answers), each with other arguments: never a repeat
            return reply(tool_use(f"s-{q}", "search", {"query": q}), stop="tool_use")
        ok = reply(tool_use("r", "read_file", {"path": "aljal.toml"}), stop="tool_use")
        llm = LLM(*[(m, usage()) for m in (search("a"), search("b"), ok, search("c"), search("d"), search("e"),
                                           reply(text("never")))])
        t = self.turn()
        with search_answers(is_error=True):
            self.runner(llm).run(t)
        self.assertEqual(len(llm.calls), 6)                  # the success in between started the count again
        self.assertEqual(self.queue.get(t.id).status, "failed")
        self.assertEqual(self.queue.failures(LEAD), MAX_CONSECUTIVE_FAILURES)
        self.assertEqual(self.queue.paused("th1"), "failures")
        self.assertEqual(self.refused, [(t.id, NOTICES["failures"].format(n=MAX_CONSECUTIVE_FAILURES))])
        (post,) = self.posts
        self.assertTrue(post[2].endswith("(끝까지 처리하지 못했어요: 도구가 연속 세 번 실패해서)"), post[2])

    def test_failures_carry_over_and_a_success_resets_them(self):
        self.queue.set_failures(LEAD, 2)
        llm = LLM((reply(tool_use("s", "search", {"query": "a"}), stop="tool_use"), usage()))
        t = self.turn()
        with search_answers(is_error=True):
            self.runner(llm).run(t)
        self.assertEqual(self.queue.get(t.id).status, "failed")
        self.assertEqual(self.queue.failures(LEAD), 3)

        self.queue.set_failures(LEAD, 2)
        llm = LLM((reply(tool_use("r", "read_file", {"path": "aljal.toml"}), stop="tool_use"), usage()),
                  (reply(text("다 봤어요")), usage()))
        t = self.turn(conversation="th2")
        self.runner(llm).run(t)
        self.assertEqual(self.queue.get(t.id).status, "done")
        self.assertEqual(self.queue.failures(LEAD), 0)

    # ------------------------------------------------------------------ a write runs once per turn

    TASK = {"type": "task", "title": "자료 정리", "owner": "@minji", "date": "2026-12-21", "body": "## 할 일\n\n정리"}

    def creates(self, *fails: bool):
        """A stand-in for Toolbox.create_record that fails or succeeds call by call, and the inputs it ran with."""
        ran, plan = [], list(fails)

        def create_record(toolbox, args):
            ran.append(args)
            if plan and plan.pop(0):
                raise RuntimeError("disk full")
            return {"content": [{"type": "text", "text": f"created TASK-000{len(ran)}"}]}
        return ran, mock.patch.object(agent.Toolbox, "create_record", create_record)

    def test_a_write_that_succeeded_is_not_run_again_in_the_turn(self):
        swapped = dict(reversed(self.TASK.items()))   # the same input in another key order
        first = reply(tool_use("a", "create_record", self.TASK), stop="tool_use")
        again = reply(text("한 번 더"), tool_use("b", "create_record", swapped), stop="tool_use")
        llm = LLM((first, usage()), (again, usage()), (reply(text("만들었어요")), usage()))
        ran, patch = self.creates()
        t = self.turn()
        with patch:
            self.runner(llm).run(t)
        self.assertEqual(len(ran), 1)
        (result,) = llm.calls[2]["messages"][-1]["content"]
        self.assertEqual(result["tool_use_id"], "b")
        self.assertFalse(result["is_error"])
        self.assertEqual(result["content"], agent.ALREADY_RAN + "created TASK-0001")
        self.assertEqual(self.queue.get(t.id).status, "done")
        self.assertEqual(self.queue.get(t.id).side_effects, 1)
        self.assertEqual(self.events(t.id), [("invoke_agent", "start", ""),
                                             ("execute_tool", "start", "create_record"),
                                             ("execute_tool", "end", "create_record"),
                                             ("invoke_agent", "end", "")])   # the repeat ran nothing
        self.assertEqual(self.posts, [(LEAD, t.id, "만들었어요")])

    def test_a_write_that_failed_runs_again(self):
        call = reply(tool_use("a", "create_record", self.TASK), stop="tool_use")
        llm = LLM((call, usage()), (call, usage()), (reply(text("만들었어요")), usage()))
        ran, patch = self.creates(True)
        t = self.turn()
        with patch, self.assertLogs("bot.agent", "ERROR"):
            self.runner(llm).run(t)
        self.assertEqual(len(ran), 2)
        (result,) = llm.calls[2]["messages"][-1]["content"]
        self.assertEqual((result["content"], result["is_error"]), ("created TASK-0002", False))
        self.assertEqual(self.queue.get(t.id).status, "done")

    def test_a_write_runs_again_after_another_write(self):
        ran = []

        def update_record(toolbox, args):
            ran.append(args["fields"]["status"])
            return {"content": [{"type": "text", "text": f"updated to {ran[-1]}"}]}
        x = {"id": "TASK-0001", "fields": {"status": "x"}}
        y = {"id": "TASK-0001", "fields": {"status": "y"}}
        llm = LLM(*[(reply(tool_use(f"u{i}", "update_record", a), stop="tool_use"), usage())
                    for i, a in enumerate((x, y, x))], (reply(text("바꿨어요")), usage()))
        t = self.turn()
        with mock.patch.object(agent.Toolbox, "update_record", update_record):
            self.runner(llm).run(t)
        self.assertEqual(ran, ["x", "y", "x"])                  # X -> Y -> X ends at X
        self.assertEqual(self.queue.get(t.id).status, "done")

    def test_the_same_write_three_times_still_ends_the_turn(self):
        call = reply(tool_use("a", "create_record", self.TASK), stop="tool_use")
        llm = LLM((call, usage()), (call, usage()), (call, usage()), (reply(text("never")), usage()))
        ran, patch = self.creates()
        t = self.turn()
        with patch:
            self.runner(llm).run(t)
        self.assertEqual(len(ran), 1)
        self.assertEqual(len(llm.calls), 3)
        self.assertEqual(self.queue.get(t.id).status, "loop")
        (post,) = self.posts
        self.assertTrue(post[2].endswith("(끝까지 처리하지 못했어요: 같은 도구를 같은 값으로 세 번 불러서)"), post[2])

    def test_a_turn_stops_at_the_web_limit(self):
        paused = reply(text("찾아볼게요."), server("server_tool_use"), server("web_search_tool_result"),
                       stop="pause_turn")
        searched = dataclasses.replace(usage(), web_searches=agent.WEB_TURN_LIMIT // 2)
        llm = LLM((paused, searched), (paused, searched), (reply(text("never")), usage()))
        t = self.turn()
        self.runner(llm).run(t)
        self.assertEqual(len(llm.calls), 2)
        got = self.queue.get(t.id)
        self.assertEqual(got.status, "failed")                  # the turn did not finish
        self.assertAlmostEqual(got.cost_usd, 2 * searched.cost_usd())
        (post,) = self.posts
        self.assertEqual(post[2], f"찾아볼게요.\n찾아볼게요.\n(끝까지 처리하지 못했어요: {agent.STOP_REASONS['web_limit']})")
        (stored,) = [m for m in self.rows() if m["role"] == "assistant"]
        self.assertEqual({b["type"] for b in stored["content"]}, {"text"})   # the web blocks are not stored

    # ------------------------------------------------------------------ cards, summary, errors

    def test_cards_for_created_records(self):
        create = reply(tool_use("a", "create_record", {
            "type": "approval", "title": "노트북 구매", "owner": "@minji", "date": "2026-12-21",
            "fields": {"amount": 1500000, "payment_method": "corp_card"}, "body": "## 목적\n\n개발용"}), stop="tool_use")
        llm = LLM((create, usage()), (reply(text("품의서 만들었어요")), usage()))
        self.notes = ["`APR-0001` 확인 카드를 보내지 못했어요."]
        t = self.turn()
        self.runner(llm).run(t)
        (ctx,) = self.carded
        self.assertEqual(ctx.created, ["APR-0001"])
        self.assertEqual(self.posts, [(LEAD, t.id, "품의서 만들었어요"),
                                      (LEAD, t.id, "`APR-0001` 확인 카드를 보내지 못했어요.")])
        self.assertEqual(self.queue.get(t.id).side_effects, 1)

    def test_summary_cost_counts(self):
        big = "가" * 11000
        self.memory.append(LEAD, "th1", "old0", [user("[@minji · 사람] 원래 요청"), asst("네")])
        for i in (1, 2, 3):
            self.memory.append(LEAD, "th1", f"old{i}", [user(f"[@minji · 사람] 질문{i} {big}"), asst(f"답{i}")])
        self.memory.pin(LEAD, "th1", "[@minji · 사람] 원래 요청")
        summary = reply(text("## 결정\n없음"), model=HAIKU)
        llm = LLM((summary, usage(model=HAIKU)), (reply(text("이어서 할게요")), usage()))
        t = self.turn("계속해 줘")
        self.runner(llm).run(t)
        self.assertEqual([c["model"] for c in llm.calls], [HAIKU, SONNET])
        self.assertEqual(llm.calls[0]["tags"]["turn"], t.id)
        self.assertEqual(self.memory.summary(LEAD, "th1"), (6, "## 결정\n없음"))
        self.assertEqual([i for i, _ in self.memory.messages(LEAD, "th1")][:2], [7, 8])   # summarized rows dropped
        sent = llm.calls[1]["messages"]
        self.assertEqual(texts(sent[0])[0], SUMMARY_HEAD + "## 결정\n없음")
        self.assertTrue(texts(sent[0])[1].startswith("[@minji · 사람] 질문3 "))
        # the summarized-away request comes back pinned, first in the new message
        self.assertEqual(texts(sent[-1]), ["[원래 요청] [@minji · 사람] 원래 요청", "[지금] 2026-12-21(월) 10:30",
                                           "[@minji · 사람] 계속해 줘"])
        self.assertAlmostEqual(self.queue.get(t.id).cost_usd, usage(model=HAIKU).cost_usd() + usage().cost_usd())

    def test_summary_comes_in_steps_and_each_turn_extends_the_last_one(self):
        """Past `recent_turns` one summary call, then the next turns go without one, each sending the previous
        turn's messages unchanged as its prefix (what the prompt cache reuses)."""
        self.assertEqual(self.ops.role.recent_turns, 20)
        self.memory.append(LEAD, "th1", "old0", [user("[@minji · 사람] 원래 요청"), asst("네")])
        for i in range(1, 10):
            self.memory.append(LEAD, "th1", f"old{i}", [user(f"[@minji · 사람] 질문{i}"), asst(f"답{i}")])
        self.memory.pin(LEAD, "th1", "[@minji · 사람] 원래 요청")
        summary = reply(text("## 결정\n없음"), model=HAIKU)
        llm = LLM((summary, usage(model=HAIKU)), *((reply(text(f"답변{k}")), usage()) for k in range(4)))
        runner = self.runner(llm)
        for k in range(4):
            runner.run(self.turn(f"다음{k}"))
        self.assertEqual([c["model"] for c in llm.calls], [HAIKU] + [SONNET] * 4)

        def plain(messages):   # without the loop's cache breakpoint, which moves to the newest message
            return [{**m, "content": [{k: v for k, v in b.items() if k != "cache_control"} for b in m["content"]]}
                    for m in messages]
        sent = [plain(c["messages"]) for c in llm.calls[1:]]
        self.assertEqual(texts(sent[0][0])[:2], [SUMMARY_HEAD + "## 결정\n없음", "[@minji · 사람] 질문5"])
        for before, after in zip(sent, sent[1:]):
            self.assertEqual(after[:len(before)], before)
            self.assertEqual(len(after), len(before) + 2)   # the stored answer and the new message

    def test_a_summary_with_no_rows_left_still_sends_the_new_message(self):
        """Every row a summary covers is dropped; when the turn after it stored nothing, the next one still goes."""
        self.memory.set_summary(LEAD, "th1", 50, "## 결정\n없음")
        llm = LLM((reply(text("이어서 할게요")), usage()))
        self.runner(llm).run(self.turn("계속해 줘"))
        (sent,) = [c["messages"] for c in llm.calls]
        self.assertEqual(len(sent), 1)
        self.assertEqual(texts(sent[0]), [SUMMARY_HEAD + "## 결정\n없음", "[지금] 2026-12-21(월) 10:30",
                                          "[@minji · 사람] 계속해 줘"])
        self.assertTrue(all(i > 50 for i, _ in self.memory.messages(LEAD, "th1")))

    def test_a_failed_or_empty_summary_sends_the_window_without_it(self):
        big = "가" * 11000
        cases = {"raises": (RuntimeError("overloaded"), 0.0),
                 "empty": ((reply(text(" "), model=HAIKU), usage(model=HAIKU)), usage(model=HAIKU).cost_usd())}
        for name, (summary, summary_cost) in cases.items():
            with self.subTest(name):
                conversation = f"th-{name}"
                self.memory.append(LEAD, conversation, "old0", [user("[@minji · 사람] 원래 요청"), asst("네")])
                for i in (1, 2, 3):
                    self.memory.append(LEAD, conversation, f"old{i}",
                                       [user(f"[@minji · 사람] 질문{i} {big}"), asst(f"답{i}")])
                llm = LLM(summary, (reply(text("이어서 할게요")), usage()))
                t = self.turn("계속해 줘", conversation=conversation)
                with self.assertLogs("bot.staff_runner", "WARNING") as logs:
                    self.runner(llm).run(t)
                self.assertIn("without a summary", "\n".join(logs.output))
                got = self.queue.get(t.id)
                self.assertEqual(got.status, "done")
                self.assertAlmostEqual(got.cost_usd, summary_cost + usage().cost_usd())
                self.assertEqual(self.posts[-1], (LEAD, t.id, "이어서 할게요"))
                self.assertIsNone(self.memory.summary(LEAD, conversation))
                kept = self.rows(conversation)   # no summary stored: no row dropped
                self.assertEqual((len(kept), kept[0]), (10, user("[@minji · 사람] 원래 요청")))
                sent = llm.calls[-1]["messages"]
                self.assertNotIn(SUMMARY_HEAD, json.dumps(sent, ensure_ascii=False))
                self.assertTrue(texts(sent[0])[0].startswith("[@minji · 사람] 질문3 "))   # oldest rows dropped
                self.assertLessEqual(estimate_tokens(sent), self.ops.role.max_input_tokens)

    def test_empty_answers_are_not_stored(self):
        thinking = SimpleNamespace(type="thinking", thinking="음", signature="sig")
        llm = LLM((reply(thinking), usage()))
        t = self.turn("안녕")
        self.runner(llm).run(t)
        self.assertEqual([m["role"] for m in self.rows()], ["user"])
        self.assertEqual(self.posts, [(LEAD, t.id, agent.EMPTY)])

    def test_a_paused_web_answer_is_stored_as_one_message_without_the_web_blocks(self):
        paused = reply(text("찾아볼게요."), server("server_tool_use"), stop="pause_turn")
        done = reply(server("web_search_tool_result"), cited("1조 원입니다.", ("https://a.example", "A")))
        t = self.turn("시장 규모 찾아 줘")
        self.runner(LLM((paused, usage()), (done, usage()))).run(t)
        rows = self.rows()
        self.assertEqual([m["role"] for m in rows], ["user", "assistant"])
        self.assertEqual(texts(rows[1]), ["찾아볼게요.", "1조 원입니다.\n\n출처\n- A <https://a.example>"])
        self.assertNotIn("encrypted_content", json.dumps(rows, ensure_ascii=False))
        self.assertEqual(self.posts, [(LEAD, t.id, "찾아볼게요.\n1조 원입니다.\n\n출처\n- A <https://a.example>")])

    @staticmethod
    def seeing(seen: list):
        """A stand-in for Toolbox.team_note that records (text, ctx.outside_read) of each call."""
        def team_note(toolbox, args):
            seen.append((args["text"], toolbox.ctx.outside_read))
            return {"content": [{"type": "text", "text": "ok"}]}
        return mock.patch.object(agent.Toolbox, "team_note", team_note)

    def test_team_note_knows_whether_the_conversation_read_the_web(self):
        """`ctx.outside_read` at each team_note call: False before the member used a web tool in this conversation (a
        paused answer counts), True after it, in this turn and every later one there; another conversation starts
        afresh."""
        seen = []
        before = reply(tool_use("n1", "team_note", {"text": "먼저"}), stop="tool_use")
        paused = reply(text("찾아볼게요."), server("server_tool_use"), stop="pause_turn")
        after = reply(server("web_search_tool_result"), cited("1조 원입니다.", ("https://a.example", "A")),
                      tool_use("n2", "team_note", {"text": "나중"}), stop="tool_use")
        later = reply(tool_use("n3", "team_note", {"text": "다음 차례"}), stop="tool_use")
        other = reply(tool_use("n4", "team_note", {"text": "다른 대화"}), stop="tool_use")
        llm = LLM((before, usage()), (paused, usage()), (after, usage()), (reply(text("네")), usage()),
                  (later, usage()), (reply(text("네")), usage()), (other, usage()), (reply(text("네")), usage()))
        runner = self.runner(llm)
        with self.seeing(seen):
            runner.run(self.turn("시장 규모 찾아 줘"))
            runner.run(self.turn("고마워요"))
            runner.run(self.turn("새 일이에요", conversation="th2"))
        self.assertEqual(seen, [("먼저", False), ("나중", True), ("다음 차례", True), ("다른 대화", False)])

    def test_a_conversation_that_read_the_web_stays_marked(self):
        """A turn that searched and answered without another tool call marks the conversation in the state db: the
        next turn there, even of a restarted bot, notes through the card."""
        seen = []
        searched = reply(server("server_tool_use"), server("web_search_tool_result"),
                         cited("1조 원입니다.", ("https://a.example", "A")))
        note = reply(tool_use("n1", "team_note", {"text": "메모"}), stop="tool_use")
        llm = LLM((searched, usage()), (note, usage()), (reply(text("네")), usage()))
        self.runner(llm).run(self.turn("시장 규모 찾아 줘"))
        with self.seeing(seen):
            self.runner(llm).run(self.turn("노트에 남겨 줘"))   # a new runner on the same state db
        self.assertEqual(seen, [("메모", True)])

    def test_a_note_after_reading_the_web_goes_to_the_cards_unwritten(self):
        searched = reply(server("server_tool_use"), server("web_search_tool_result"),
                         cited("1조 원입니다.", ("https://a.example", "A")),
                         tool_use("n1", "team_note", {"text": "협업툴 시장은 1조 원 규모 (A 보고서)"}), stop="tool_use")
        llm = LLM((searched, usage()), (reply(text("노트는 확인을 받아야 저장돼요")), usage()))
        t = self.turn("시장 규모 찾아 줘")
        self.runner(llm).run(t)
        self.assertFalse((self.root / "records" / "teams" / OPS / "notes.md").exists())
        (ctx,) = self.carded
        self.assertEqual(ctx.notes, ["협업툴 시장은 1조 원 규모 (A 보고서)"])
        result = llm.calls[1]["messages"][-1]["content"][0]
        self.assertFalse(result["is_error"])
        self.assertIn("not saved yet", result["content"])
        self.assertEqual(self.queue.get(t.id).status, "done")

    def test_unanswered_tool_calls_are_not_stored(self):
        cut = reply(text("정리하다가"), tool_use("x", "write_draft", {"kind": "mail"}), stop="max_tokens")
        llm = LLM((cut, usage()), (reply(text("네")), usage()))
        runner = self.runner(llm)
        t = self.turn()
        runner.run(t)
        self.assertEqual(self.queue.get(t.id).status, "failed")
        self.assertEqual(self.rows()[-1], asst("정리하다가"))       # the text stays, the call without result does not
        runner.run(self.turn("다시 해 줘"))
        sent = json.dumps(llm.calls[1]["messages"], ensure_ascii=False)
        self.assertNotIn("tool_use", sent)

    def test_pin_matches_whole_lines_only(self):
        self.memory.append(LEAD, "th1", "old", [user("[@minji · 사람] 네 맞아요"), asst("알겠어요")])
        self.memory.pin(LEAD, "th1", "[@minji · 사람] 네")
        llm = LLM((reply(text("네")), usage()))
        self.runner(llm).run(self.turn("다음은요?"))
        self.assertEqual(texts(llm.calls[0]["messages"][-1])[0], "[원래 요청] [@minji · 사람] 네")

    def test_an_error_fails_the_turn_and_keeps_what_happened(self):
        create = reply(tool_use("a", "create_record", {
            "type": "approval", "title": "노트북 구매", "owner": "@minji", "date": "2026-12-21",
            "fields": {"amount": 1500000, "payment_method": "corp_card"}, "body": "## 목적\n\n개발용"}),
            stop="tool_use")
        llm = LLM((create, usage()), RuntimeError("API down"))
        t = self.turn()
        with self.assertLogs("bot.staff_runner", "ERROR"):
            self.runner(llm).run(t)                            # never raises
        got = self.queue.get(t.id)
        self.assertEqual(got.status, "failed")
        self.assertAlmostEqual(got.cost_usd, usage().cost_usd())
        (ctx,) = self.carded                                  # the record made before the error gets its card
        self.assertEqual(ctx.created, ["APR-0001"])
        self.assertEqual(self.posts, [(LEAD, t.id, agent.FAILED + agent.saved_note(ctx))])
        self.assertEqual([m["role"] for m in self.rows()], ["user", "assistant", "user"])   # so it is not redone
        self.assertEqual(self.events(t.id)[-1], ("invoke_agent", "error", ""))

    def test_unknown_staff_fails_without_raising(self):
        t = self.turn(staff_="@ghost")
        with self.assertLogs("bot.staff_runner", "ERROR"):
            self.runner(LLM()).run(t)
        self.assertEqual(self.queue.get(t.id).status, "failed")
        self.assertEqual(self.refused, [(t.id, agent.FAILED)])
        self.assertEqual(self.posts, [])

    def test_a_timeout_fails_the_turn_and_says_so(self):
        api_timeout = anthropic.APITimeoutError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
        cases = {"past deadline": (LLM((reply(text("never")), usage())), {"agent_timeout": 0}),
                 "API timeout": (LLM(api_timeout), {})}
        for name, (llm, settings) in cases.items():
            with self.subTest(name):
                self.posts.clear()
                t = self.turn(conversation=name)
                with self.assertLogs("bot.staff_runner", "ERROR"):
                    self.runner(llm, **settings).run(t)
                got = self.queue.get(t.id)
                self.assertEqual((got.status, got.cost_usd), ("failed", 0.0))
                self.assertEqual(self.posts, [(LEAD, t.id, agent.TIMED_OUT)])
                self.assertEqual(self.events(t.id)[-1], ("invoke_agent", "error", ""))

    # ------------------------------------------------------------------ why a turn stopped

    def stopped_for(self, llm, name="th1", staff_=LEAD, **settings) -> tuple[str, str]:
        """(status, stop reason) the queue holds after a turn answered by `llm`."""
        t = self.turn(conversation=name, staff_=staff_)
        self.runner(llm, **settings).run(t)
        got = self.queue.get(t.id)
        self.assertIn(got.stop_reason, STOP_CODES | {""})
        return got.status, got.stop_reason

    def test_a_stop_the_loop_reports_is_stored(self):
        def looks(i):
            return reply(tool_use(f"c{i}", "read_file", {"path": "aljal.toml", "offset": i}), stop="tool_use")
        paused = reply(text("찾는 중"), server("server_tool_use"), stop="pause_turn")
        searched = dataclasses.replace(usage(), web_searches=agent.WEB_TURN_LIMIT)
        cases = {
            "cost_limit": (LLM((looks(1), usage(inp=0, out=200_000))), {}),
            "web_limit": (LLM((paused, searched)), {}),
            "max_turns": (LLM(repeat=(paused, usage())), {"max_turns": 2}),
            "max_tokens": (LLM((reply(text("쓰다가"), stop="max_tokens"), usage())), {}),
            "context_full": (LLM((reply(text("쓰다가"), stop="model_context_window_exceeded"), usage())), {}),
            "refusal": (LLM((reply(text("절반"), stop="refusal"), usage())), {}),
            "empty": (LLM((reply(), usage())), {}),
            "other_stop": (LLM((reply(text("말"), stop="a stop reason of next year"), usage())), {}),
        }
        for code, (llm, settings) in cases.items():
            with self.subTest(code):
                self.assertEqual(self.stopped_for(llm, code, **settings), ("failed", code))
        with self.subTest("output_limit"), mock.patch.object(agent, "TOOL_OUTPUT_LIMIT", 1):
            self.assertEqual(self.stopped_for(LLM((looks(1), usage())), "output_limit"), ("failed", "output_limit"))
        with self.subTest("tool_failures"), search_answers(is_error=True):
            llm = LLM(*[(reply(tool_use(q, "search", {"query": q}), stop="tool_use"), usage()) for q in "abc"])
            self.assertEqual(self.stopped_for(llm, "tool_failures"), ("failed", "tool_failures"))

    def test_an_api_failure_is_stored_by_its_kind(self):
        """The real client against a fake server, so the exceptions are the ones the bot meets."""
        now = {"x-should-retry": "false"}
        cases = {"api_busy": fake_api.status(529, "overloaded_error", headers=now),
                 "api_rejected": fake_api.status(401, "authentication_error"),
                 "api_failed": fake_api.status(500, "api_error", headers=now),
                 "api_timeout": fake_api.status(504, "timeout_error", headers=now)}
        for code, script in cases.items():
            with self.subTest(code), fake_api.FakeAPI(script) as api, self.assertLogs("bot.staff_runner", "ERROR"):
                self.assertEqual(self.stopped_for(Gateway(api.client()), code), ("failed", code))
        with self.subTest("our own model setting"), self.assertLogs("bot.staff_runner", "ERROR"):
            self.assertEqual(self.stopped_for(LLM(ConfigError("no such model")), "cfg"), ("failed", "api_rejected"))

    def test_a_failure_outside_the_api_is_stored(self):
        with self.assertLogs("bot.staff_runner", "ERROR"):
            self.assertEqual(self.stopped_for(LLM(), "time", agent_timeout=0), ("failed", "time_limit"))
            self.assertEqual(self.stopped_for(LLM(KeyError("SECRET text")), "bug"), ("failed", "code_error"))
            self.assertEqual(self.stopped_for(LLM(), "gone", staff_="@ghost"), ("failed", "staff_gone"))

    def test_a_reply_that_cannot_be_posted_is_stored_but_not_over_an_earlier_reason(self):
        def refuse_post(member, turn, text_):
            raise ConnectionResetError("lost")
        self.post = refuse_post
        cut = reply(text("쓰다가"), stop="max_tokens")
        with mock.patch("bot.collab.POST_RETRY_WAIT", 0), self.assertLogs("bot.staff_runner", "ERROR"):
            self.assertEqual(self.stopped_for(LLM((reply(text("네")), usage())), "a"), ("failed", "post_failed"))
            self.assertEqual(self.stopped_for(LLM((cut, usage())), "b"), ("failed", "max_tokens"))

    def test_a_turn_that_did_not_fail_has_no_stop_reason(self):
        same = reply(tool_use("r", "read_file", {"path": "aljal.toml"}), stop="tool_use")
        self.assertEqual(self.stopped_for(LLM((reply(text("네")), usage())), "a"), ("done", ""))
        self.assertEqual(self.stopped_for(LLM(repeat=(same, usage())), "b"), ("loop", ""))

    # ------------------------------------------------------------------ crashes and races

    def crash_while_posting(self, llm) -> Turn:
        """The process dies as the reply (or failure notice) goes out: nothing after that point happens."""
        def die(member, turn, text_):
            self.posts.append((member.handle, turn.id, text_))
            raise Crash

        t = self.turn()
        runner = self.runner(llm)
        runner.post = die
        with self.assertRaises(Crash):
            runner.run(t)
        return t

    def test_a_crash_while_the_reply_goes_out_does_not_run_the_turn_again(self):
        t = self.crash_while_posting(LLM((reply(text("다 했어요")), usage())))
        requeued, interrupted = self.queue.recover()
        self.assertEqual((requeued, [x.id for x in interrupted]), ([], [t.id]))

    def test_a_crash_while_the_failure_notice_goes_out_does_not_run_the_turn_again(self):
        with self.assertLogs("bot.staff_runner", "ERROR"):
            t = self.crash_while_posting(LLM(RuntimeError("overloaded")))
        requeued, interrupted = self.queue.recover()
        self.assertEqual((requeued, [x.id for x in interrupted]), ([], [t.id]))

    def crash_after_a_paid_call(self, t: Turn, *before, paid=None):
        """The process dies while the turn's next call is out, after one that was paid for."""
        look = reply(*before, tool_use("r", "read_file", {"path": "aljal.toml"}), stop="tool_use")
        paid = paid or usage(inp=100_000)
        llm = LLM((look, paid))
        real = llm.stream

        def stream(**kw):
            if not llm.responses:
                raise Crash
            return real(**kw)
        llm.stream = stream
        with self.assertRaises(Crash):
            self.runner(llm).run(t)
        return paid.cost_usd()

    def spent(self) -> tuple[float, float, float]:
        """What the job's, the team's and the company's budget see as spent."""
        day = dt.datetime.now(dt.timezone.utc).date()
        return (self.queue.spent_in("th1"), self.queue.spent_today(OPS, day, dt.timezone.utc),
                self.queue.spent_today(None, day, dt.timezone.utc))

    def test_what_a_cut_off_turn_had_spent_counts_in_every_budget(self):
        t, total = self.turn(), 0.0
        for _ in range(2):   # cut off twice and run again: no side effect had run
            total += self.crash_after_a_paid_call(t)
            self.assertEqual([x.id for x in self.queue.recover()[0]], [t.id])
            for spent in self.spent():
                self.assertAlmostEqual(spent, total)
            t = self.queue.claim(set(), {})
        last = usage(inp=10_000)
        self.runner(LLM((reply(text("다 했어요")), last))).run(t)
        for spent in self.spent():
            self.assertAlmostEqual(spent, total + last.cost_usd())
        self.assertAlmostEqual(self.queue.est_turn_cost(LEAD), last.cost_usd())   # what one whole run costs

    def test_an_interrupted_turn_counts_what_it_spent(self):
        t = self.turn()
        self.queue.mark_side_effect(t.id)
        cost = self.crash_after_a_paid_call(t)
        self.assertEqual([x.id for x in self.queue.recover()[1]], [t.id])
        for spent in self.spent():
            self.assertAlmostEqual(spent, cost)

    def test_an_unpriced_call_of_a_cut_off_turn_counts_at_the_default(self):
        self.crash_after_a_paid_call(self.turn(), paid=usage(model="claude-unknown-9"))
        self.queue.recover()
        self.assertAlmostEqual(self.queue.spent_in("th1"), dispatcher.TURN_COST_DEFAULT)

    def test_a_turn_that_ends_counts_each_call_once(self):
        look = reply(tool_use("r", "read_file", {"path": "aljal.toml"}), stop="tool_use")
        calls_ = [usage(inp=50_000), usage(inp=60_000)]
        self.runner(LLM((look, calls_[0]), (reply(text("네")), calls_[1]))).run(self.turn())
        for spent in self.spent():
            self.assertAlmostEqual(spent, sum(u.cost_usd() for u in calls_))

    def test_a_cost_that_cannot_be_kept_does_not_stop_the_turn(self):
        t = self.turn()
        with mock.patch.object(self.queue, "spend", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs("bot.staff_runner", "WARNING"):
            self.runner(LLM((reply(text("네")), usage()))).run(t)
        self.assertEqual(self.queue.get(t.id).status, "done")

    def test_a_person_writing_while_a_turn_runs_starts_its_failure_count_again(self):
        def search(q):
            return reply(tool_use(f"s-{q}", "search", {"query": q}), stop="tool_use")
        llm = LLM(*[(m, usage()) for m in (search("a"), search("b"), search("c"), reply(text("못 찾았어요")))])
        real, calls = llm.stream, []

        def stream(**kw):
            calls.append(1)
            if len(calls) == 3:   # two searches have failed; a person writes now (Dispatcher.submit)
                self.queue.set_failures(LEAD, 0)
            return real(**kw)

        llm.stream = stream
        with search_answers(is_error=True):
            self.runner(llm).run(self.turn())
        self.assertEqual(len(calls), 4)
        self.assertEqual((self.queue.failures(LEAD), self.queue.paused("th1")), (1, ""))

    def test_an_unpriced_call_does_not_hide_what_the_priced_ones_cost(self):
        big, unpriced = usage(inp=1_000_000), usage(model="claude-unknown-9")
        llm = LLM((reply(tool_use("r", "read_file", {"path": "aljal.toml"}), stop="tool_use"), big),
                  (reply(text("다 봤어요")), unpriced))
        t = self.turn()
        self.runner(llm).run(t)
        self.assertGreaterEqual(self.queue.spent_in("th1"), big.cost_usd())


if __name__ == "__main__":
    unittest.main()
