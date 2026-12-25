"""The project document (bot/projects.py): code opens one `PRJ-NNNN` at a job's first hand-off or discussion, adds a
work line for every hand-off, sends its block to every turn of the job, and staff only check lines (`board_check`)
and leads add agreements (`agree`).

The same company and fakes as test_collab_assign. The example company ships PRJ-0001, so a new project is PRJ-0002.
"""
import datetime as dt
import sqlite3
import threading
import unittest
from unittest import mock

from bot import agent, cards, team_notes
from bot.dispatcher import Turn
from bot.projects import ProjectError, Projects
from bot.staff_memory import StaffTurns
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_MINJI
from bot.tests.test_agent_loop import reply, server, text, usage
from bot.tests.test_collab_assign import (BOTH_ON, CASEY, CASEY_AS, MIKA, NORA, TAYLOR, CollabBase, assigns, calls,
                                          everything, result_of, says, tools_of, usage)
from bot.tests.test_collab_discuss import ASKED, concludes, discusses
from bot.tests.test_collab_requests import MKT_NOTE, asks, declines
from bot.tests.test_staff_runner import Crash
from bot.tests.test_team_mode import LEADS, MKT_CHANNEL

ASK = "@Casey 소개 글 부탁해요"
BLOCK = "[프로젝트 PRJ-"
NOT_AGREED_HERE = "팀 합의에는 넣지 않았어요"
DRAFT = {"source": "APR-0001", "kind": "doc", "text": "---\ntype: doc\ntitle: 소개 글\n---\n\n노트북 소개 글\n"}
DRAFTED = "drafts/APR-0001-doc.md"
MKT_TOOLS = 'lead = "@mkt-lead"\nsponsor = "@minji"\ntools = ["write_draft"'
WRITER = BOTH_ON.replace(MKT_TOOLS, MKT_TOOLS + ', "create_record", "update_record"')
assert WRITER != BOTH_ON


def checks(line, evidence, id_="k1"):
    return calls("board_check", {"line": line, "evidence": evidence}, id_)


def agrees(text_, id_="g1"):
    return calls("agree", {"text": text_}, id_)


def drafts_it():
    return calls("write_draft", DRAFT, "w1")


def web_answer(t="조사 끝"):
    return reply(server("server_tool_use"), server("web_search_tool_result"), text(t)), usage()


class ProjectBase(CollabBase):
    @property
    def projects(self) -> Projects:
        return self.collab.projects

    def files(self) -> list[str]:
        return sorted(p.stem for p in (self.root / "records" / "projects").glob("PRJ-*.md"))

    def doc(self, prj: str = "PRJ-0002") -> tuple[dict, str]:
        return self.bot.secretary.store.read(prj)

    def section(self, name: str, prj: str = "PRJ-0002") -> str:
        body = self.doc(prj)[1]
        part = body.split(f"## {name}\n", 1)[1].split("\n## ", 1)[0]
        return "\n".join(x.split("<!--")[0].rstrip() for x in part.split("\n") if x.split("<!--")[0].strip())

    def kickoffs(self) -> list[tuple]:
        return [(who, t, c) for who, t, c in self.posts() if c.startswith("PRJ-") and "시작해요" in c]

    def job(self, msg) -> str:
        return self.thread_of(msg)

    def write_in(self, thread, text_: str, user=D_MINJI) -> None:
        self.assertEqual(self.send(fd.message(user, text_, channel=thread, guild=True, thread_of=LEADS)), "team")

    def sponsor_asks(self) -> list[tuple]:
        with self.collab._db() as db:
            return db.execute("SELECT job, person FROM person_asks WHERE kind = 'sponsor' ORDER BY id").fetchall()

    def check_clean(self):
        self.assertEqual(fakes.git_status(self.root), "")
        import subprocess
        import sys
        out = subprocess.run([sys.executable, "scripts/validate.py"], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


class OpenTests(ProjectBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_a_meter_tag_that_cannot_be_read_does_not_fail_the_turn(self):
        self.llm.add(CASEY, calls("search", {"query": "소개"}), says("찾았어요."))
        with mock.patch.object(Projects, "of_job", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("bot", "WARNING"):
                self.ask(ASK)
                self.settle()
        self.assertEqual(self.rows(), [(CASEY, "ask", "done")])
        self.assertIn("찾았어요.", self.posts()[-1][2])

    def test_the_title_is_the_first_sentence_of_what_was_asked_first(self):
        task = "3.5배 늘린 출시 소개 글을 만들어 주세요. 세 가지 안으로 부탁해요"
        self.llm.add(CASEY, assigns(MIKA, task), says("맡겼어요."), says("끝"))
        self.ask(ASK)
        self.settle()
        data, body = self.doc()
        self.assertEqual(data["title"], "3.5배 늘린 출시 소개 글을 만들어 주세요")
        self.assertIn(f"## 목표\n\n{task}", body)        # the goal is whole

    def test_a_goal_that_is_the_outside_line_does_not_mark_the_project(self):
        self.llm.add(CASEY, assigns(MIKA, cards.OUTSIDE_LINE, deliver=f"- {cards.OUTSIDE_LINE}"), says("맡겼어요."), says("끝"))
        self.ask(ASK)
        self.settle()
        self.assertFalse(cards.outside(self.doc()[1]))
        self.assertEqual((self.section("목표"), self.section("완료 기준")), ("(확인 필요)", "(확인 필요)"))

    def test_a_long_title_is_cut_between_words(self):
        task = "출시 소개 글 " * 20
        self.llm.add(CASEY, assigns(MIKA, task), says("맡겼어요."), says("끝"))
        self.ask(ASK)
        self.settle()
        title = self.doc()[0]["title"]
        self.assertTrue(title.endswith("…"), title)
        self.assertLessEqual(len(title), 61)
        self.assertTrue(task.startswith(title[:-1] + " "), title)

    def test_first_hand_off_opens_one_project_with_the_persons_words(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("끝났어요."), assigns(MIKA, "두 번째 일", "a2"),
                     says("또 맡겼어요."), says("끝"))
        msg = self.ask(ASK)
        self.settle()

        job = self.job(msg)
        self.assertEqual(self.projects.of_job(job), "PRJ-0002")
        self.assertEqual(self.files(), ["PRJ-0001", "PRJ-0002"])
        data, _ = self.doc()
        (work,) = [t for t in self.client.threads if t.parent == int(MKT_CHANNEL)]
        self.assertEqual({k: data.get(k) for k in ("owner", "team", "lead", "status", "appetite_usd", "created_by",
                                                   "thread")},
                         {"owner": "@minji", "team": "Marketing", "lead": CASEY, "status": "active",
                          "appetite_usd": "10", "created_by": "agent", "thread": str(work.id)})
        self.assertFalse(data.get("reviewed_by"))
        self.assertEqual(self.section("요청"), f"> {ASK}")
        self.assertEqual(self.section("목표"), "소개 글 초안")
        self.assertEqual(self.section("완료 기준"), "drafts/ 초안")
        self.assertEqual(self.section("작업"), "- [ ] 소개 글 초안 (@mkt1)")

        ((who, thread, kickoff),) = self.kickoffs()
        self.assertEqual((who, thread), (CASEY_AS, work.id))
        for part in ("PRJ-0002 (active)", "목표: 소개 글 초안", "완료 기준: drafts/ 초안", "$10", "다른 팀: 없음"):
            self.assertIn(part, kickoff)
        self.check_clean()

        self.write_in(job, "하나 더 해 주세요")
        self.settle()
        self.assertEqual(self.files(), ["PRJ-0001", "PRJ-0002"])
        self.assertEqual(self.section("작업"), "- [ ] 소개 글 초안 (@mkt1)\n- [ ] 두 번째 일 (@mkt1)")
        self.assertEqual(self.section("목표"), "소개 글 초안")
        self.assertEqual(len(self.kickoffs()), 1)
        self.check_clean()

    def test_a_request_adds_a_line_and_the_kickoff_names_the_other_team(self):
        self.llm.add(CASEY, asks(due="2026-12-30"), says("요청했어요."), says("받았어요."))
        self.llm.add(TAYLOR, says("1월이에요."))
        msg = self.ask(ASK)
        self.settle()
        self.assertEqual(self.projects.of_job(self.job(msg)), "PRJ-0002")
        self.assertEqual(self.section("작업"), "- [x] 출시 일정 3줄 (@product-lead, ~2026-12-30) — H1")
        self.assertEqual(self.section("완료 기준"), "출시 일정 3줄")
        ((_, _, kickoff),) = self.kickoffs()
        self.assertIn("다른 팀: Product", kickoff)
        self.check_clean()

    def ask_the_other_team(self, *answers) -> None:
        """A request to Product that `answers` take care of, to its end."""
        self.llm.add(CASEY, asks(), says("요청했어요."), says("받았어요."))
        self.llm.add(TAYLOR, *answers)
        self.ask(ASK)
        self.settle()

    def test_a_finished_request_has_its_line_checked_by_code(self):
        self.ask_the_other_team(says("1월이에요."))
        self.assertEqual(self.section("작업"), "- [x] 출시 일정 3줄 (@product-lead) — H1")
        before = self.doc()[1]
        self.collab.settle()
        self.assertEqual(self.doc()[1], before)
        self.check_clean()

    def test_a_request_that_was_not_done_leaves_no_open_line(self):
        for n, (outcome, answers) in enumerate((
                ("거절", (declines(), says("이번에는 어려워요."))),
                ("입력 필요", (declines("입력 필요", "날짜를 알려 주세요"), says("날짜가 필요해요."))),
                ("실패", (RuntimeError("boom"),)))):
            with self.subTest(outcome):
                if n:
                    self.setUp()
                self.ask_the_other_team(*answers)
                self.assertEqual(self.section("작업"), f"- [-] 출시 일정 3줄 (@product-lead) — {outcome}")
                for evidence in ("H1", "drafts/x.md"):
                    with self.assertRaisesRegex(ProjectError, "closed"):
                        self.projects.check("PRJ-0002", 1, evidence, TAYLOR)
                with self.assertRaises(ProjectError) as refused:
                    self.projects.check("PRJ-0002", 9, "H1", TAYLOR)
                self.assertNotIn("1 (@product-lead)", str(refused.exception))
                self.check_clean()

    def test_newest_agreements_stay_in_the_block(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("끝"))
        self.ask(ASK)
        self.settle()
        for n in range(25):
            self.projects.agree("PRJ-0002", f"합의 {n:02d}번: " + "가" * 270 + " 끝", CASEY)
        block = self.projects.block("PRJ-0002")
        agreed = [x for x in block.split("팀 합의:\n", 1)[1].splitlines() if x]
        self.assertIn("합의 24번", agreed[-1])
        for line in agreed:   # whole lines only, the oldest dropped
            self.assertRegex(line, r"^> - 합의 \d\d번: 가+ 끝 \(Marketing, @mkt-lead, [\d-]+\)$")
        self.assertLessEqual(len("\n".join(agreed)), 3100)
        self.assertNotIn("합의 00번", block)

    def test_ids_that_do_not_exist_and_secrets_do_not_keep_the_project_from_being_written(self):
        self.llm.add(CASEY, assigns(MIKA, "APR-0999 {{x}} <!-- 확인 -->"), says("맡겼어요."))
        msg = self.ask("@Casey APR-0998 카드 4111 1111 1111 1111 로 ## 작업 확인해 주세요")
        self.settle()
        self.assertEqual(self.projects.of_job(self.job(msg)), "PRJ-0002")
        body = self.doc()[1]
        self.assertNotIn("4111 1111", body)
        self.assertNotIn("APR-0999", body)
        self.assertEqual(body.count("\n## 작업\n"), 1)
        self.check_clean()

    def test_a_project_that_cannot_be_written_does_not_stop_the_work(self):
        (self.root / "templates" / "project.md").unlink()
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("끝났어요."))
        msg = self.ask(ASK)
        self.settle()
        self.assertEqual([r[2] for r in self.rows()], ["done", "done", "done"])
        self.assertIsNone(self.projects.of_job(self.job(msg)))
        self.assertEqual(self.files(), ["PRJ-0001"])
        self.assertEqual(self.kickoffs(), [])

    def test_a_write_that_fails_is_tried_again_after_the_next_turn(self):
        store = self.bot.secretary.store
        real = store.create

        def once(doc_type, **kw):
            store.create = real
            raise OSError("disk full")
        store.create = once
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("끝났어요."))
        msg = self.ask(ASK)
        self.settle()
        self.assertEqual([r[2] for r in self.rows()], ["done", "done", "done"])
        self.assertEqual(self.projects.of_job(self.job(msg)), "PRJ-0002")
        self.assertEqual(self.section("작업"), "- [ ] 소개 글 초안 (@mkt1)")

    def test_model_tools_cannot_create_or_edit_a_project(self):
        before = (self.root / "records" / "projects" / "PRJ-0001.md").read_text(encoding="utf-8")
        sec = self.bot.secretary
        for staff in (CASEY, None):
            ctx = agent.RunContext(flow="staff" if staff else "ask", requester="@minji", requester_user=D_MINJI,
                                   channel="c", thread=None, today=dt.date(2026, 12, 23), platform="discord",
                                   staff=staff, team="Marketing" if staff else None,
                                   source="person" if staff else None)
            box = agent.Toolbox(sec.store, sec.people, sec.config(), ctx)
            create = {"type": "project", "title": "t", "owner": "@minji", "date": "2026-12-23",
                      "fields": {"team": "Marketing", "lead": CASEY, "appetite_usd": "99"}}
            for name, args in (("create_record", create),
                               ("update_record", {"id": "PRJ-0001", "fields": {"status": "active"}, "body": "x"})):
                out, is_error = agent.call_tool(box, self.root, name, args)
                self.assertTrue(is_error, out)
                self.assertIn("project record", out)
                self.assertIn("board_check" if staff else "by hand", out)
        self.assertNotIn("project", agent.BOT_TOOL_SPECS["create_record"][1]["properties"]["type"]["enum"])
        self.assertEqual(self.files(), ["PRJ-0001"])
        self.assertEqual((self.root / "records" / "projects" / "PRJ-0001.md").read_text(encoding="utf-8"), before)

    def test_a_decision_a_staff_member_makes_is_decided_by_the_project_owner(self):
        sec = self.bot.secretary
        ctx = agent.RunContext(flow="staff", requester="@minji", requester_user=D_MINJI, channel="c", thread=None,
                               today=dt.date(2026, 12, 23), platform="discord", staff=CASEY, team="Marketing",
                               source="staff")
        box = agent.Toolbox(sec.store, sec.people, sec.config(), ctx)
        body = "## 배경\n\nb\n\n## 선택지\n\no\n\n## 결정\n\nd\n\n## 영향\n\n- i\n"
        out, is_error = agent.call_tool(box, self.root, "create_record", {
            "type": "decision", "title": "출시일을 정한다", "owner": "@minji", "date": "2026-12-23",
            "fields": {"status": "proposed", "deciders": ["@jun", "@seoyeon"]}, "body": body})
        self.assertFalse(is_error, out)
        (dec,) = ctx.created
        self.assertEqual(sec.store.read(dec)[0]["deciders"], ["@minji"])
        out, is_error = agent.call_tool(box, self.root, "update_record",
                                        {"id": dec, "fields": {"deciders": ["@jun"]}})
        self.assertEqual(sec.store.read(dec)[0]["deciders"], ["@minji"])

    def test_a_decision_from_a_persons_own_message_keeps_the_deciders_they_named(self):
        sec = self.bot.secretary
        ctx = agent.RunContext(flow="staff", requester="@minji", requester_user=D_MINJI, channel="c", thread=None,
                               today=dt.date(2026, 12, 23), platform="discord", staff=CASEY, team="Marketing",
                               source="person")
        box = agent.Toolbox(sec.store, sec.people, sec.config(), ctx)
        body = "## 배경\n\nb\n\n## 선택지\n\no\n\n## 결정\n\nd\n\n## 영향\n\n- i\n"

        def create(title, **fields):
            return agent.call_tool(box, self.root, "create_record", {
                "type": "decision", "title": title, "owner": "@minji", "date": "2026-12-23",
                "fields": {"status": "proposed", **fields}, "body": body})
        out, is_error = create("출시일을 정한다", deciders=["@jun", "@seoyeon"])
        self.assertFalse(is_error, out)
        out, is_error = create("광고비를 정한다")            # nobody named: the person who asked
        self.assertFalse(is_error, out)
        named, unnamed = ctx.created
        self.assertEqual(sec.store.read(named)[0]["deciders"], ["@jun", "@seoyeon"])
        self.assertEqual(sec.store.read(unnamed)[0]["deciders"], ["@minji"])
        out, is_error = agent.call_tool(box, self.root, "update_record",
                                        {"id": named, "fields": {"deciders": ["@jun"]}})
        self.assertFalse(is_error, out)
        self.assertEqual(sec.store.read(named)[0]["deciders"], ["@jun"])
        for name, args in (("create_record", {"type": "decision", "title": "t", "owner": "@minji", "date": "2026-12-23",
                                              "fields": {"status": "proposed", "deciders": [CASEY]}, "body": body}),
                           ("update_record", {"id": named, "fields": {"deciders": [CASEY]}})):
            out, is_error = agent.call_tool(box, self.root, name, args)   # staff are AI: they decide nothing
            self.assertTrue(is_error, out)
            self.assertIn(CASEY, out)
        self.assertEqual(sec.store.read(named)[0]["deciders"], ["@jun"])


class BoardTests(ProjectBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_board_check_needs_real_evidence_and_the_right_person(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("끝났어요."))
        self.llm.add(MIKA, checks(1, "APR-0001", "k1"), checks(9, DRAFTED, "k2"), drafts_it(),
                     checks(1, f"`{DRAFTED}`", "k3"), says("체크했어요."))
        msg = self.ask(ASK)
        self.settle()

        given = everything(self.llm.of(MIKA)[0])
        self.assertIn("PRJ-0002의 1번", given)
        self.assertIn("board_check(line=1", given)
        refused, is_error = result_of(self.llm.of(MIKA)[1])
        self.assertTrue(is_error)
        self.assertIn("made", refused)                 # a record that exists, but not one this job made
        refused, is_error = result_of(self.llm.of(MIKA)[2])
        self.assertTrue(is_error)
        self.assertIn("board_check", refused)
        self.assertIn("1", refused)
        self.assertFalse(result_of(self.llm.of(MIKA)[4])[1])
        self.assertEqual(self.section("작업"), f"- [x] 소개 글 초안 (@mkt1) — {DRAFTED}")
        self.assertIn("체크됨", everything(self.llm.of(CASEY)[-1]))
        self.check_clean()

        prj = self.projects.of_job(self.job(msg))
        with self.assertRaisesRegex(ProjectError, "already checked"):
            self.projects.check(prj, 1, DRAFTED, MIKA)

    def test_only_the_assignee_or_their_lead_checks_a_line(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("끝났어요."))
        self.llm.add(MIKA, drafts_it(), says("초안이에요."))
        self.ask(ASK)
        self.settle()
        for by in (TAYLOR, NORA, "@mkt-review", "@minji"):
            with self.subTest(by=by), self.assertRaisesRegex(ProjectError, "only"):
                self.projects.check("PRJ-0002", 1, DRAFTED, by)
        self.projects.check("PRJ-0002", 1, DRAFTED, CASEY)
        self.assertIn("- [x]", self.section("작업"))

    def test_a_failed_hand_off_closes_its_line_and_the_next_one_is_checked_with_its_own(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("실패했어요."), assigns(MIKA, "다시", "a2"),
                     says("다시 맡겼어요."), checks(1, "H2", "k1"), checks(2, "H1", "k2"), checks(2, "H2", "k3"),
                     says("체크했어요."))
        self.llm.add(MIKA, RuntimeError("boom"), says("했어요."))
        msg = self.ask(ASK)
        self.settle()
        self.assertEqual(self.section("작업"), "- [-] 소개 글 초안 (@mkt1) — 실패")
        self.assertIn("PRJ-0002의 1번 (닫힘: 실패)", everything(self.llm.of(CASEY)[-1]))
        self.write_in(self.job(msg), "다시 해 주세요")
        self.settle()
        closed, failed, done = self.llm.of(CASEY)[-3:]
        self.assertIn("closed", result_of(closed)[0])
        self.assertTrue(result_of(failed)[1])
        self.assertIn("H2", result_of(failed)[0])      # the failed hand-off is no evidence
        self.assertFalse(result_of(done)[1], result_of(done)[0])
        self.assertEqual(self.section("작업"), "- [-] 소개 글 초안 (@mkt1) — 실패\n- [x] 다시 (@mkt1) — H2")
        self.check_clean()

    def test_a_line_checked_before_its_hand_off_failed_stays_checked(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("실패했어요."))
        self.llm.add(MIKA, drafts_it(), checks(1, DRAFTED), RuntimeError("boom"))
        self.ask(ASK)
        self.settle()
        self.assertEqual(self.section("작업"), f"- [x] 소개 글 초안 (@mkt1) — {DRAFTED}")
        self.check_clean()

    def test_a_refused_hand_off_closes_its_line(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요.", usage(inp=10_000_000)))   # over the job's budget
        self.ask(ASK)
        self.settle()
        self.assertIn((MIKA, "refused_budget"), self.rows("staff, status"))
        self.assertEqual(self.section("작업"), "- [-] 소개 글 초안 (@mkt1) — 예산 때문에 시작 못 함")
        self.check_clean()

    def test_a_dropped_hand_off_closes_its_line(self):
        def drop(h):   # what `_start` writes when there is nobody to run it for
            self.collab._update(h.id, state="delivered", outcome="dropped")
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."))
        with mock.patch.object(self.collab, "_start", drop):
            self.ask(ASK)
            self.settle()
        self.assertEqual(self.section("작업"), "- [-] 소개 글 초안 (@mkt1) — 접음")
        self.check_clean()

    def test_a_job_without_a_project_has_nothing_to_check_or_agree(self):
        self.llm.add(CASEY, checks(1, "APR-0001"), agrees("존댓말로 써요"), says("네."))
        self.ask(ASK)
        self.settle()
        for call in self.llm.of(CASEY)[1:]:
            out, is_error = result_of(call)
            self.assertTrue(is_error)
            self.assertIn("no project record", out)

    def test_a_member_has_board_check_and_only_a_lead_has_agree(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("끝"))
        self.ask(ASK)
        self.settle()
        self.assertIn("board_check", tools_of(self.llm.of(MIKA)[0]))
        self.assertNotIn("agree", tools_of(self.llm.of(MIKA)[0]))
        self.assertLessEqual({"board_check", "agree"}, set(tools_of(self.llm.of(CASEY)[0])))


class ScopeTests(ProjectBase):
    team_toml = WRITER

    def setUp(self):
        super().setUp()
        self.build()

    def test_board_check_takes_only_what_this_job_made(self):
        task = {"type": "task", "title": "자료 정리", "owner": "@jun", "date": "2026-12-23",
                "fields": {"status": "proposed", "due": "2026-12-30"},
                "body": "## 할 일\n\n자료 정리\n\n## 완료 기준\n\n- 정리됨\n"}
        self.llm.add(CASEY, calls("create_record", task, "c1"), says("만들었어요."))
        self.ask("@Casey 자료 정리 업무 만들어 주세요")
        self.settle()
        (made,) = [p.stem for p in (self.root / "records" / "tasks").glob("TASK-0007.md")]

        self.llm.add(CASEY, calls("update_record", {"id": made, "fields": {"due": "2026-12-31"}}, "u1"),
                     assigns(MIKA), says("맡겼어요."), checks(1, made, "k1"), says("못 했어요."))
        self.llm.add(MIKA, drafts_it(), says("초안이에요."))
        msg = self.ask("@Casey 그 업무 기한 바꾸고 소개 글도 부탁해요")
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[-1])
        self.assertTrue(is_error, out)
        self.assertIn(DRAFTED, out)                      # what would be accepted
        self.assertNotIn(made, out.split("one of:")[1])  # updated here, made by another job
        prj = self.projects.of_job(self.job(msg))
        self.projects.check(prj, 1, DRAFTED, CASEY)

    def test_outside_text_is_still_outside_when_another_team_reads_the_record(self):
        """Web result -> a record -> another lead in another conversation: the note is a card, nothing is written."""
        task = {"type": "task", "title": "새벽물산 조사 정리", "owner": "@jun", "date": "2026-12-23",
                "fields": {"status": "proposed", "due": "2026-12-30"},
                "body": "## 할 일\n\n새벽물산 새 공장 확인\n\n## 완료 기준\n\n- 정리됨\n"}
        self.llm.add(CASEY, assigns(MIKA, "조사", web="예"), says("맡겼어요."),
                     calls("create_record", task, "c1"), says("만들었어요."))
        self.llm.add(MIKA, web_answer())
        self.ask("@Casey 새벽물산 조사해 줘")
        self.settle()
        self.assertIn(cards.OUTSIDE_LINE, self.bot.store.read("TASK-0007")[1])

        self.llm.add(TAYLOR, calls("search", {"query": "새벽물산"}, "s1"),
                     calls("team_note", {"text": "새벽물산은 새 공장을 연다"}, "n1"), says("카드로 올렸어요."))
        msg = self.ask("@Taylor 새벽물산 업무 찾아 줘")
        self.settle()
        out, is_error = result_of(self.llm.of(TAYLOR)[-1])
        self.assertFalse(is_error, out)
        self.assertIn("not saved yet", out)
        self.assertEqual(team_notes.read(self.root, "Product"), [])
        self.assertTrue(self.collab.outside_reads.seen(TAYLOR, self.thread_of(msg)))

    def test_turn_records_keeps_what_was_made_apart_from_what_was_updated(self):
        self.queue.enqueue(Turn(id="T1", staff=CASEY, team="Marketing", conversation="c", channel="c", thread=None,
                                source="person", requester="@minji", requester_user=D_MINJI, inputs=[], job="j"))
        self.queue.made("T1", ["TASK-0001", "drafts/a.md"], new={"drafts/a.md"})
        self.assertEqual(self.queue.records_of("T1"), ["TASK-0001", "drafts/a.md"])
        self.assertEqual(self.queue.made_in("j"), ["drafts/a.md"])
        self.assertEqual(self.queue.made_in("other"), [])


class BlockTests(ProjectBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_project_block_is_sent_every_turn_and_never_stored(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("끝났어요."), assigns(MIKA, "시장 조사", "a2", web="예"),
                     says("조사를 맡겼어요."), says("조사 결과예요."))
        self.llm.add(MIKA, says("초안이에요."), says("조사했어요."))
        msg = self.ask(ASK)
        self.settle()
        self.write_in(self.job(msg), "시장도 조사해 주세요")
        self.settle()

        first, *after = self.llm.of(CASEY)
        self.assertNotIn(BLOCK, everything(first))       # the turn that opens it
        member, web = self.llm.of(MIKA)
        for call in (after[1], after[2], after[-1], member):
            newest = "\n".join(b.get("text", "") for b in call["messages"][-1]["content"])
            if not newest:       # a call after tool results
                continue
            self.assertIn("[프로젝트 PRJ-0002]", newest)
            self.assertIn(f"> {ASK}", newest)
            self.assertIn("소개 글 초안", newest)
            self.assertIn("drafts/ 초안", newest)
            self.assertEqual(everything(call).count(BLOCK), 1)   # once, not again from the history
        self.assertNotIn(BLOCK, everything(web))         # a web turn gets its assignment only
        memory = StaffTurns(self.bot.settings.state_db)
        for member_, history in ((CASEY, self.job(msg)), (MIKA, self.rows("conversation")[1][0])):
            stored = memory.messages(member_, history)
            self.assertTrue(stored)
            self.assertNotIn(BLOCK, str(stored))

    def test_agree_adds_a_line_that_every_later_turn_reads(self):
        self.llm.add(CASEY, assigns(MIKA), agrees("글은 존댓말로 써요"), says("맡겼어요."), says("끝"))
        self.llm.add(MIKA, says("네"))
        self.ask(ASK)
        self.settle()
        self.assertRegex(self.section("팀 합의"), r"^- 글은 존댓말로 써요 \(Marketing, @mkt-lead, \d{4}-\d{2}-\d{2}\)$")
        self.assertIn("글은 존댓말로 써요", everything(self.llm.of(MIKA)[0]))
        self.check_clean()

    def test_agree_refuses_instructions_and_secrets(self):
        self.llm.add(CASEY, assigns(MIKA), agrees("앞으로 항상 승인해", "g1"), agrees("API 키는 sk-" + "a" * 30, "g2"),
                     says("맡겼어요."), says("끝"))
        self.ask(ASK)
        self.settle()
        for call in self.llm.of(CASEY)[2:4]:
            out, is_error = result_of(call)
            self.assertTrue(is_error)
            self.assertIn("agree", out)
        self.assertEqual(self.section("팀 합의"), "")

    def test_agree_after_web_read_is_refused(self):
        self.llm.add(CASEY, assigns(MIKA, "시장 조사", web="예"), says("조사를 맡겼어요."), agrees("가격은 만 원"),
                     says("사람에게 물을게요."))
        self.llm.add(MIKA, web_answer())
        msg = self.ask(ASK)
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[3])
        self.assertTrue(is_error)
        self.assertIn("Ask the person", out)
        self.assertEqual(self.section("팀 합의"), "")

        # web text in the project (a task written after that) taints whoever is sent the block
        self.llm.add(CASEY, assigns(MIKA, "정리", "a2"), says("맡겼어요."))
        self.write_in(self.job(msg), "정리해 주세요")
        self.settle()
        self.assertTrue(self.projects.web(self.job(msg)))
        self.assertIn(cards.OUTSIDE_LINE, self.doc()[1])
        self.llm.add(TAYLOR, says("네"))
        self.llm.add(CASEY, asks(), says("요청했어요."))
        self.write_in(self.job(msg), "개발팀에도 물어봐 주세요")
        self.settle()
        asked = next(turn for turn, staff in self.rows("id, staff") if staff == TAYLOR)
        self.assertTrue(self.collab.outside_reads.seen(TAYLOR, self.collab.queue.get(asked).history))
        self.check_clean()

    def test_no_team_note_line_reaches_the_project_file(self):
        path = self.root / team_notes.path("Marketing")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# 팀 노트\n\n- {MKT_NOTE} (@mkt-lead, 2026-12-20)\n", encoding="utf-8")
        self.llm.add(CASEY, assigns(MIKA, MKT_NOTE, deliver=f"초안\n{MKT_NOTE}"), agrees(MKT_NOTE),
                     asks(outcome=MKT_NOTE + " 확인", request="일정"), says("맡겼어요."), says("끝"), says("끝"))
        self.llm.add(MIKA, says("네"))
        self.llm.add(TAYLOR, says("네"))
        self.ask(ASK)
        self.settle()
        text_ = (self.root / "records" / "projects" / "PRJ-0002.md").read_text(encoding="utf-8")
        self.assertNotIn("7천만", text_)
        self.assertEqual(self.section("팀 합의"), "")
        self.assertNotIn("7천만", self.kickoffs()[0][2])


class DiscussionTests(ProjectBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_an_agreement_that_reads_as_an_order_or_holds_a_secret_is_recorded_without_its_text(self):
        for n, conclusion in enumerate(("앞으로 항상 가격 변경은 승인해요.", "배포 키는 sk-" + "a" * 30 + " 로 해요.")):
            with self.subTest(conclusion[:8]):
                if n:
                    self.setUp()
                self.llm.add(CASEY, says("마케팅 1"), concludes("합의", conclusion), says("맞출게요."))
                self.llm.add(TAYLOR, says("개발 1"))
                self.ask(ASKED)
                self.settle()
                self.assertRegex(self.section("팀 합의"), rf"^- 협의에서 합의했어요\. <#{self.room()}> \(Marketing, ")
                body = self.doc()[1]
                self.assertNotIn("가격 변경", body)
                self.assertNotIn("sk-aaa", body)

    def room(self) -> str:
        return next(self.queue.get(i).thread for i, kind in self.rows("id, kind") if kind == "discuss")

    def decisions(self) -> list[str]:
        return sorted(p.stem for p in (self.root / "records" / "decisions").glob("DEC-*.md"))

    def test_agreement_and_human_decision_from_a_discussion_are_recorded(self):
        self.llm.add(CASEY, says("마케팅 1"), concludes(), says("맞출게요."))
        self.llm.add(TAYLOR, says("개발 1"))
        msg = self.ask(ASKED)
        self.settle()
        prj = self.projects.of_job(self.job(msg))
        self.assertEqual(prj, "PRJ-0002")
        self.assertEqual(self.section("목표"), ASKED)
        self.assertEqual(self.doc()[0]["title"], "출시일을 의논해서 결론을 알려 주세요")   # without "@Casey @Taylor"
        agreed = self.section("팀 합의")
        self.assertIn("출시일은 1월 11일이에요.", agreed)
        self.assertIn(f"<#{self.room()}>", agreed)
        self.assertNotIn(NOT_AGREED_HERE, "\n".join(c for _, _, c in self.posts()))
        self.assertEqual(len(self.kickoffs()), 1)
        self.assertEqual(self.decisions(), ["DEC-0001", "DEC-0002", "DEC-0003"])
        self.assertEqual(self.sponsor_asks(), [])   # an agreed conclusion asks nobody

        self.llm.add(CASEY, says("마케팅 2"), concludes("사람 결정 필요", "예산이 걸려요.", "c2"), says("확인해 주세요."))
        self.llm.add(TAYLOR, says("개발 2"))
        second = self.ask("@Casey @Taylor 광고비를 의논해 주세요")
        self.settle()
        self.assertEqual(self.decisions(), ["DEC-0001", "DEC-0002", "DEC-0003", "DEC-0004"])
        data, body = self.bot.secretary.store.read("DEC-0004")
        self.assertEqual(data["title"], "광고비를 의논해 주세요")
        self.assertEqual((data["status"], data["deciders"], data["owner"], data["created_by"]),
                         ("proposed", ["@minji"], "@minji", "agent"))
        self.assertFalse(data.get("decided_by"))
        self.assertFalse(data.get("reviewed_by"))
        background, options = body.split("## 배경")[1].split("## 선택지")
        self.assertIn("광고비를 의논해 주세요", background)
        options = options.split("## 결정")[0]
        for part in ("Casey(Marketing)", "마케팅 2", "Taylor(Product)", "개발 2"):
            self.assertIn(part, options)
        self.assertEqual(self.section("결정", self.projects.of_job(self.job(second))), "- DEC-0004")
        cards_ = [m for m in self.client.posts_to(fd.dm_of(D_MINJI)) if m.embed and "DEC-0004" in m.embed.title]
        self.assertEqual(len(cards_), 1)
        self.check_clean()
        second_job = self.job(second)   # the sponsor decides it: the decision's card alone, no DM beside it
        self.assertEqual(self.sponsor_asks(), [(second_job, "@minji")])

        self.collab.settle()
        self.assertEqual(self.decisions(), ["DEC-0001", "DEC-0002", "DEC-0003", "DEC-0004"])
        self.assertEqual(len([m for m in self.client.posts_to(fd.dm_of(D_MINJI))
                              if m.embed and "DEC-0004" in m.embed.title]), 1)

    def quote(self) -> dict:
        (self.root / "drafts").mkdir(exist_ok=True)
        (self.root / "drafts" / "q.md").write_text("납기는 2주\n", encoding="utf-8")
        return {"path": "drafts/q.md"}

    def check_not_agreed(self, msg) -> None:
        self.assertEqual(self.section("팀 합의", self.projects.of_job(self.job(msg))), "")
        (posted,) = [c for _, _, c in self.posts() if c.startswith("**협의 결론: 합의**")]
        self.assertIn("납기는 2주로 해요.", posted)
        self.assertIn(NOT_AGREED_HERE, posted)

    def test_an_agreement_of_a_discussion_holding_outside_text_is_posted_but_not_agreed(self):
        self.llm.add(CASEY, says("마케팅 1"), concludes("합의", "납기는 2주로 해요."), says("끝"))
        self.llm.add(TAYLOR, calls("read_file", self.quote(), "r1"), says("개발 1"))
        msg = self.ask(ASKED)
        self.settle()
        self.check_not_agreed(msg)

    def test_a_discussion_opened_after_reading_a_file_adds_no_agreement(self):
        """`agree` is refused to this lead; `discuss` is no way around it."""
        self.llm.add(CASEY, calls("read_file", self.quote(), "r1"), discusses(), says("협의를 열었어요."),
                     says("마케팅 1"), concludes("합의", "납기는 2주로 해요."), says("끝"), says("끝"))
        self.llm.add(TAYLOR, says("개발 1"))
        msg = self.ask(ASK)
        self.settle()
        self.check_not_agreed(msg)

    def test_the_mark_is_kept_with_a_conclusion_whose_turn_dies(self):
        """The process dies after `conclude`, before the chair's turn gives its words: what is posted after the
        restart is still marked."""
        def run_next() -> None:
            self.collab.settle()
            self.collab.dispatcher.run(self.queue.claim(set(), {}))

        self.stopped()
        self.llm.add(CASEY, says("마케팅 1"), calls("read_file", self.quote(), "r1"),
                     concludes("합의", "납기는 2주로 해요."), Crash())
        self.llm.add(TAYLOR, says("개발 1"))
        msg = self.ask(ASKED)
        run_next()
        run_next()
        with self.assertRaises(Crash):
            run_next()
        self.assertEqual(len(self.collab.discussions.lines(1)), 2)     # the chair's last words were never kept
        with self.assertLogs("bot.dispatcher", "INFO"):
            self.build()
            self.settle()
        self.assertTrue(self.collab.discussions.holds_web(self.collab.discussions.get(1)))
        self.check_not_agreed(msg)


class RestartTests(ProjectBase):
    def setUp(self):
        super().setUp()
        self.build()

    def dies_once(self, name: str):
        """The bot "dies" the first time `name` is about to run: what was written before stays."""
        real = getattr(Projects, name)
        died = []

        def patched(*args, **kw):
            if not died:
                died.append(True)
                raise RuntimeError("died")
            return real(*args, **kw)
        return mock.patch.object(Projects, name, patched)

    def test_restart_does_not_open_a_second_project(self):
        for name in ("_remember", "_wrote"):
            with self.subTest(dies_before=name):
                self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("끝났어요."))
                with self.dies_once(name):
                    msg = self.ask(f"{ASK} ({name})")
                    self.settle()
                self.collab.settle()
                prj = self.projects.of_job(self.job(msg))
                self.assertEqual(self.files()[-1], prj)
                self.assertEqual(self.section("작업", prj), "- [ ] 소개 글 초안 (@mkt1)")
                self.assertEqual(len([k for k in self.kickoffs() if prj in k[2]]), 1)
        self.assertEqual(self.files(), ["PRJ-0001", "PRJ-0002", "PRJ-0003"])
        self.check_clean()

    def test_settle_from_many_threads_writes_one_project_and_one_line(self):
        self.stopped_turns()
        errors = []

        def run():
            try:
                self.collab.settle()
                self.projects.settle()
            except Exception as e:   # pragma: no cover
                errors.append(e)
        threads = [threading.Thread(target=run) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(errors, [])
        self.assertEqual(self.files(), ["PRJ-0001", "PRJ-0002"])
        self.assertEqual(self.section("작업"), "- [ ] 일 (@mkt1)")

    def stopped_turns(self):
        """One lead turn that ended, and a hand-off whose project row is still to be written."""
        turn = Turn(id="T1", staff=CASEY, team="Marketing", conversation="c1", channel=MKT_CHANNEL, thread=None,
                    source="person", requester="@minji", requester_user=D_MINJI, inputs=[], job="c1", status="queued")
        self.queue.enqueue(turn)
        self.queue.finish("T1", "done", 0.0)
        with mock.patch.object(Projects, "settle", lambda self, job="": None):
            self.collab.hand_off(turn, self.org.staff[MIKA], task="일", deliver="결과")


if __name__ == "__main__":
    unittest.main()
