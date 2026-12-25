"""Who can read what, and what the bot keeps: read isolation and the lifecycle of staff and thread memory."""
import contextlib
import sqlite3
import unittest
from types import SimpleNamespace

from bot import staff_memory as sm, team_notes
from bot.llm import Usage
from bot.tests.test_agent_loop import reply, server, text, tool_use, usage
from bot.tests import test_staff_runner as runner_tests   # the module: its own tests run from there
from bot.tests.test_staff_runner import LEAD, LLM, OPS, Crash, asst, user

# StaffRunnerTests' harness without its tests
_Harness = type("_Harness", (unittest.TestCase,), {
    name: value for name, value in vars(runner_tests.StaffRunnerTests).items() if not name.startswith("test_")})


def results(message: dict) -> str:
    return "\n".join(str(b["content"]) for b in message["content"] if b.get("type") == "tool_result")


class NotesIsolationTests(_Harness):
    def write_notes(self, team: str, line: str) -> str:
        path = self.root / team_notes.path(team)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# 팀 노트\n\n- {line} (@a, 2026-12-01)\n", encoding="utf-8")
        return team_notes.path(team)

    def read_as_lead(self, *calls) -> str:
        uses = [tool_use(f"tu_{n}", name, args) for n, (name, args) in enumerate(calls)]
        llm = LLM((reply(*uses, stop="tool_use"), usage()), (reply(text("네")), usage()))
        self.runner(llm).run(self.turn())
        return results(llm.calls[1]["messages"][-1])

    def test_notes_of_a_team_that_is_no_longer_run_stay_hidden(self):
        # a team turned off (`active = false`), renamed or removed keeps its folder
        old = self.write_notes("Sales", "옛 팀의 비밀")
        out = self.read_as_lead(("read_file", {"path": old}), ("grep", {"pattern": "옛 팀의 비밀"}),
                                ("grep", {"pattern": ".", "glob": "records/teams/**"}))
        self.assertNotIn("비밀 (@a", out)
        self.assertNotIn("teams/Sales", out)

    def test_own_notes_are_still_read(self):
        own = self.write_notes(OPS, "우리 팀 사실")
        self.assertIn("우리 팀 사실", self.read_as_lead(("read_file", {"path": own})))


class ThreadLineTests(_Harness):
    def lines(self, conversation="th1") -> list[str]:
        with contextlib.closing(sqlite3.connect(self.memory.path)) as db:
            return [r[0] for r in db.execute("SELECT line FROM thread_lines WHERE conversation=? ORDER BY id",
                                             (conversation,))]

    def test_a_turn_run_again_after_a_crash_does_not_say_the_message_twice(self):
        class DiesOnce(LLM):
            def stream(self, **kw):
                if not self.calls:
                    self.calls.append(kw)
                    raise Crash()
                return super().stream(**kw)
        runner = self.runner(DiesOnce((reply(text("네")), usage())))
        t = self.turn("가칭 지어 줘")
        with self.assertRaises(Crash):
            runner.run(t)
        requeued, _ = self.queue.recover()
        self.assertEqual([x.id for x in requeued], [t.id])
        runner.run(self.queue.claim(set(), {}))
        self.assertEqual(sum("가칭 지어 줘" in line for line in self.lines()), 1)

    def test_a_long_thread_keeps_only_its_newest_lines(self):
        for n in range(sm.KEEP_LINES + 20):
            self.memory.said("th1", "@minji", f"말 {n}")
        self.memory.said("th2", "@minji", "다른 스레드")
        got = self.lines()
        self.assertEqual(len(got), sm.KEEP_LINES)
        self.assertEqual(got[-1], f"말 {sm.KEEP_LINES + 19}")
        self.assertEqual(self.lines("th2"), ["다른 스레드"])
        heard, _ = self.memory.unheard(LEAD, "th1")
        self.assertEqual(heard[-1][1], got[-1])


class WebMarkTests(_Harness):
    def test_web_use_is_marked_before_the_history_that_holds_it_is_stored(self):
        llm = LLM((reply(server("server_tool_use"), server("web_search_tool_result"), text("찾았어요")), usage()))
        runner = self.runner(llm)
        append = self.memory.append

        def die_after(*args):
            append(*args)
            raise Crash()
        self.memory.append = die_after
        with self.assertRaises(Crash):
            runner.run(self.turn("검색해 줘"))
        self.assertTrue(self.rows())
        self.assertTrue(runner.outside_reads.seen(LEAD, "th1"))


class AnsweringMarkTests(_Harness):
    def marks(self) -> int:
        with contextlib.closing(sqlite3.connect(self.queue.path)) as db:
            return db.execute("SELECT COUNT(*) FROM turns_answering").fetchone()[0]

    def test_the_answering_mark_is_dropped_once_the_turn_is_finished(self):
        self.runner(LLM((reply(text("네")), usage()))).run(self.turn())
        self.assertEqual(self.marks(), 0)

    def test_a_turn_cut_off_while_answering_is_interrupted_and_its_mark_dropped(self):
        t = self.turn()
        self.queue.mark_answering(t.id)
        _, interrupted = self.queue.recover()
        self.assertEqual([x.id for x in interrupted], [t.id])
        self.assertEqual(self.marks(), 0)


class SummaryInputTests(unittest.TestCase):
    def prompt_for(self, older) -> str:
        calls = []

        class Model:
            def call(self, **kw):
                calls.append(kw)
                return (SimpleNamespace(content=[SimpleNamespace(type="text", text="요약")]),
                        Usage("m", 1, 1, 0, 0, 1))
        sm.summarize(Model(), model="m", schema=("결정",), older=older, previous="", tags={})
        return calls[0]["messages"][0]["content"]

    def test_tool_results_are_cut_before_they_reach_the_summary_model(self):
        older = [user("첫 요청"),
                 {"role": "assistant", "content": [{"type": "tool_use", "id": "a", "name": "read_file",
                                                    "input": {"path": "x", "body": "입" * 300_000}}]},
                 {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "결" * 300_000}]},
                 asst("마지막 답")]
        body = self.prompt_for(older)
        self.assertLess(len(body), 20_000)
        self.assertIn("첫 요청", body)
        self.assertIn("마지막 답", body)

    def test_many_rows_stay_within_the_input_limit_keeping_both_ends(self):
        older = [user("첫 요청"), *(asst("가" * 5000) for _ in range(100)), asst("마지막 답")]
        body = self.prompt_for(older)
        self.assertLessEqual(len(body), sm.SUMMARY_INPUT_CHARS + 500)
        self.assertIn("첫 요청", body)
        self.assertIn("마지막 답", body)


if __name__ == "__main__":
    unittest.main()
