"""A lead's `report` and the person's buttons (bot/reports.py): a lead cannot call work finished while it is not,
only an owner's button sets `done`, and a cap ends in a card the person answers.

The same company and fakes as test_projects. The example company ships PRJ-0001, so a new project is PRJ-0002.
"""
import re
import sqlite3
import threading
import time
import unittest
from unittest import mock

from bot import cards, collab, dispatcher, team_notes
from bot import reports as reports_mod
from bot.dispatcher import Turn
from bot.projects import Projects, work_lines
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_MINJI, D_SEO
from bot.tests.test_agent_loop import usage
from bot.tests.test_collab_assign import (BOTH_ON, CASEY, CASEY_AS, MIKA, NORA, QUINN, TAYLOR, assigns, calls,
                                          result_of, said_in, says, tools_of)
from bot.tests.test_collab_discuss import concludes
from bot.tests.test_collab_requests import MKT_NOTE, asks
from bot.tests.test_projects import ASK, ProjectBase, agrees, checks
from bot.tests.test_team_mode import LEADS

SMALL = BOTH_ON.replace('lead = "@mkt-lead"\n', 'lead = "@mkt-lead"\nbudget_usd_per_project = 1.0\n')
assert SMALL != BOTH_ON
CELLS = {"kind": "완료", "status": "순조", "done": "소개 글 초안을 맡겨 끝냈어요", "not_done": "없음", "next": "없음",
         "risks": "없음"}
DECIDE = {**CELLS, "kind": "결정 필요", "status": "위험", "question": "어느 제목으로 갈까요?",
          "options": ["짧은 제목", "긴 제목"], "recommend": "짧은 제목", "reversible": "예", "needed_by": "2026-12-30"}


def reports(id_="r1", drop=(), **more):
    args = {k: v for k, v in {**CELLS, **more}.items() if k not in drop}
    return calls("report", args, id_)


class ReportBase(ProjectBase):
    def finished(self, *extra, report=None, msg=ASK):
        """A job whose one hand-off is done and checked, then reported in the lead's result turn."""
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), checks(1, "H1"), report or reports(), *extra,
                     says("보고 올릴게요."))
        sent = self.ask(msg)
        self.settle()
        return sent

    def thread(self, msg) -> int:
        return int(self.thread_of(msg))

    def report_posts(self) -> list[tuple]:
        return [(who, t, c) for who, t, c in self.posts() if "보고 ·" in c]

    def cards_in(self, channel) -> list:
        return [m for m in self.client.posts_to(channel) if m.embed]

    def card(self, msg):
        (card,) = self.cards_in(self.thread(msg))
        return card

    def button(self, card, label: str) -> str:
        return next(b.custom_id for b in card.view.children if b.label == label)

    def labels(self, card) -> list[str]:
        return [b.label for b in card.view.children] if card.view else []

    def press(self, card, label: str, user=D_MINJI, custom_id=""):
        """Press the card's button; a button that asks first is answered with its yes button."""
        custom_id = custom_id or self.button(card, label)
        click = fd.FakeInteraction(custom_id, user, card.channel, card.id)
        self.loop.run(self.messenger.on_interaction(click, self.bot.actions))
        if asked := click.named("send_message"):
            yes = fd.FakeInteraction(asked[0]["view"].children[0].custom_id, user, card.channel, 1)
            self.loop.run(self.messenger.on_interaction(yes, self.bot.actions))
            return yes
        return click

    def told(self, click) -> str:
        return " ".join(f["content"] for f in click.named("followup"))

    def status(self) -> tuple[str, str]:
        data = self.doc()[0]
        return data["status"], data.get("reviewed_by") or ""

    def dms(self, user=D_MINJI) -> list:
        return self.client.posts_to(fd.dm_of(user))

    def refusals(self, handle=CASEY) -> list[str]:
        out = []
        for call in self.llm.of(handle):
            content = call["messages"][-1]["content"]
            out += [b["content"] for b in content if b.get("type") == "tool_result" and b.get("is_error")]
        return out

    def llm_calls(self) -> int:
        return len(self.llm.by)

    def resettle(self) -> None:
        self.collab.settle()
        self.settle()

    def asks_made(self) -> list[tuple]:
        """(kind, person, answered) of every card or DM team_report counts."""
        with self.collab._db() as db:
            return db.execute("SELECT kind, person, answered_at <> '' FROM person_asks ORDER BY id").fetchall()


class RefusalTests(ReportBase):
    def setUp(self):
        super().setUp()
        self.build()

    def wait_for(self, what) -> None:
        deadline = time.monotonic() + 10
        while not what():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def read_too_late(self, report, *before):
        """The person writes while Mika works, and Mika finishes during the lead's turn on that message: the result
        turn is queued, not read, when that turn calls `before` and `report`. The result turn reports again."""
        working = threading.Event()
        self.llm.add(MIKA, working, says("초안이에요."))

        def mika_finishes(kw):
            working.set()
            self.llm._lock.release()   # Staffed calls this under its lock, which Mika's answer needs
            try:
                self.wait_for(lambda: self.collab._where("state = 'delivered' AND result <> ''"))
            finally:
                self.llm._lock.acquire()
            return before[0] if before else report

        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), mika_finishes, *([*before[1:], report] if before else []),
                     says("결과가 오면 볼게요."), report, says("보고 올릴게요."))
        msg = self.ask(ASK)
        self.wait_for(lambda: [r for r in self.rows("kind, status") if r == ("ask", "done")])
        self.write_in(self.job(msg), "그리고 언제 끝나요?")
        self.settle()
        self.assertEqual(len(self.refusals()), 1, self.refusals())
        self.assertIn("Mika", self.refusals()[0])
        self.assertIn("end your turn", self.refusals()[0])
        self.assertEqual(len(self.report_posts()), 1)   # the one the result turn made
        return msg

    def test_report_is_refused_with_an_unread_result(self):
        self.read_too_late(reports(), checks(1, "H1"))
        self.assertEqual(self.status(), ("review", ""))

    def test_a_decision_report_is_refused_with_an_unread_result(self):
        self.read_too_late(reports(**DECIDE))

    def test_report_is_refused_while_a_hand_off_is_open(self):
        self.llm.add(CASEY, assigns(MIKA), reports(), says("맡겼어요."), says("끝"))
        self.ask(ASK)
        self.settle()
        self.assertEqual(len(self.refusals()), 1)
        self.assertIn("end your turn", self.refusals()[0])
        self.assertEqual(self.report_posts(), [])

    def test_report_is_refused_with_a_queued_person_message(self):
        def written(kw):
            self.write_in(self.rows("conversation")[0][0], "잠깐, 제목도 바꿔 주세요")
            return reports()

        msg = self.finished(report=written)
        self.assertEqual(len(self.refusals()), 1)
        self.assertIn("written again", self.refusals()[0])
        self.assertEqual(self.report_posts(), [])
        self.assertEqual(self.cards_in(self.thread(msg)), [])

    def test_a_report_the_person_wrote_after_is_not_posted_and_the_lead_hears_it(self):
        def written(kw):
            self.write_in(self.rows("conversation")[0][0], "잠깐, 영어 글도 필요해요")
            return says("보고 올렸어요.")
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), checks(1, "H1"), reports(), written,
                     reports("r2"), says("영어 글은 따로 할게요."))
        msg = self.ask(ASK)
        self.settle()
        (notice,) = [n for n in self.notices() if "올리지 않았어요" in n]
        self.assertIn("새로 쓰신 글", notice)
        said = "\n".join(said_in(self.llm.of(CASEY)[5]))         # the turn on the person's message
        self.assertIn("잠깐, 영어 글도 필요해요", said)
        self.assertIn("report를 다시", said)
        (post,) = self.report_posts()                             # still right: reported again, once
        self.assertEqual(post[1], self.thread(msg))
        self.assertEqual(len(self.cards_in(self.thread(msg))), 1)

    def test_a_decision_report_is_posted_though_the_person_wrote_after(self):
        def written(kw):
            self.write_in(self.rows("conversation")[0][0], "참, 짧은 쪽이 좋아요")
            return says("여쭤봤어요.")
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), reports(**DECIDE), written, says("네"))
        self.ask(ASK)
        self.settle()
        self.assertEqual(len(self.report_posts()), 1)

    def test_report_is_refused_with_unchecked_lines_and_names_the_call(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), reports(), says("아직이에요."))
        self.ask(ASK)
        self.settle()
        (refused,) = self.refusals()
        self.assertIn("board_check(line=1, evidence=H1)", refused)
        self.assertEqual(self.report_posts(), [])
        self.assertEqual(self.status(), ("active", ""))

    def test_the_lead_checks_another_teams_finished_line_with_its_hand_off(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), checks(1, "H1"), says("확인했어요."))
        msg = self.ask(ASK)
        self.settle()
        turn = self.queue.get("X1")
        hid = self.collab.hand_off(turn, self.org.staff[NORA], task="화면 목록", deliver="목록")
        self.collab._update(hid, state="delivered", outcome="done")
        self.collab.settle()
        self.llm.add(CASEY, reports("r1"), checks(2, "H1", "k2"), checks(2, f"H{hid}", "k3"), reports("r2"),
                     says("보고 올릴게요."))
        self.write_in(self.job(msg), "보고해 주세요")
        self.settle()
        first, second = self.refusals()
        self.assertIn(f"board_check(line=2, evidence=H{hid})", first)
        self.assertIn("@pm1", second)   # another hand-off's number does not check it
        self.assertIn(f"- [x] 화면 목록 (@pm1) — H{hid}", self.section("작업"))
        self.assertEqual(self.status(), ("review", ""))

    def test_report_needs_all_seven_cells(self):
        for n, (args, named) in enumerate((
                ({"drop": ("not_done",)}, ["not_done (하지 않은 것)"]),
                ({"next": " ", "risks": ""}, ["next (다음)", "risks (막힌 것·위험)"]),
                ({"drop": ("done",)}, ["done (한 일·산출물)"]))):
            with self.subTest(named):
                if n:
                    self.setUp()
                self.finished(report=reports(**args))
                (refused,) = self.refusals()
                missing = refused.split("missing: ")[1].split(". Write")[0]
                self.assertEqual(re.findall(r"(\w+) \(", missing), [x.split(" ")[0] for x in named])
                for cell in named:
                    self.assertIn(cell, missing)
                self.assertEqual(self.report_posts(), [])

    def test_cells_the_model_wrote_inside_another_are_read_as_their_own(self):
        """The shapes Haiku sent live: it closes a cell in its text and goes on with the next ones as tags."""
        cells = {"not_done": "발송 안 함.", "next": "검토", "risks": "없음"}
        for n, merged in enumerate((
                '</done>\n<parameter name="not_done">발송 안 함.</not_done>\n<parameter name="next">검토</next>\n'
                '<parameter name="risks">없음',
                "</done>\n<not_done>발송 안 함.</not_done>\n<next>검토</next>\n<risks>없음</risks>\n</invoke>\n",
                '</parameter>\n<parameter name="not_done">발송 안 함.</parameter>\n<parameter name="next">검토</parameter>\n'
                '<parameter name="risks">없음</parameter>')):
            with self.subTest(merged):
                if n:
                    self.setUp()
                self.finished(report=reports(done="초안을 썼어요." + merged, drop=tuple(cells)))
                self.assertEqual(self.refusals(), [])
                (post,) = self.report_posts()
                for text in ("초안을 썼어요.", *cells.values()):
                    self.assertIn(text, str(post))
                self.assertNotRegex(str(post), r"</|<parameter")

    def test_options_inside_another_cell_are_a_list(self):
        self.finished(report=reports(**{**DECIDE, "drop": ("options",),
                                        "risks": '없음</risks>\n<parameter name="options">["가 먼저", "나 먼저"]'}))
        self.assertEqual(self.refusals(), [])
        (post,) = self.report_posts()
        for text in ("가 먼저", "나 먼저"):
            self.assertIn(text, str(post))
        self.assertNotIn('["', str(post))

    def test_cells_that_cannot_be_told_apart_are_refused_with_the_reason(self):
        for n, args in enumerate((
                {"done": "썼어요.</done>\n<parameter name=\"next\">다른 말"},       # `next` is given on its own too
                {"done": "썼어요.</done>\n남은 말", "drop": ("not_done",)},
                {"done": "썼어요.</done>\n<parameter name=\"evidence\">H1", "drop": ("not_done",)})):
            with self.subTest(args):
                if n:
                    self.setUp()
                self.finished(report=reports(**args))
                (refused,) = self.refusals()
                self.assertIn("The text of done holds tags", refused)
                self.assertEqual(self.report_posts(), [])

    def test_a_decision_report_needs_options_a_recommendation_and_a_date(self):
        for n, (args, named) in enumerate((
                ({"drop": ("question",)}, "question ("),
                ({"options": ["하나"]}, "options ("),
                ({"options": ["없음", "하나"]}, "options ("),
                ({"recommend": "없음"}, "recommend ("),
                ({"reversible": "아마"}, "reversible ("),
                ({"needed_by": "다음 주"}, "needed_by ("),
                ({"needed_by": "2026-13-40"}, "needed_by ("))):
            with self.subTest(args):
                if n:
                    self.setUp()
                self.finished(report=reports(**{**DECIDE, **args}))
                (refused,) = self.refusals()
                self.assertIn(named, refused)
                self.assertEqual(self.report_posts(), [])

    def test_a_done_report_asks_nothing(self):
        self.finished(report=reports(question="제목은 어떻게 할까요?"))
        self.assertIn("kind=결정 필요", self.refusals()[0])

    def test_done_must_not_name_what_does_not_exist(self):
        for n, done in enumerate(("APR-0999를 만들었어요", "drafts/없는-파일.md에 썼어요")):
            with self.subTest(done):
                if n:
                    self.setUp()
                self.finished(report=reports(done=done))
                (refused,) = self.refusals()
                self.assertIn(done.split("를")[0].split("에")[0], refused)
                self.assertEqual(self.report_posts(), [])

    def test_a_done_report_needs_validate_to_pass(self):
        def broken(kw):
            (self.root / "records" / "tasks" / "TASK-0999.md").write_text("broken\n", encoding="utf-8")
            return reports()

        self.finished(report=broken)
        (refused,) = self.refusals()
        self.assertIn("validate.py", refused)
        self.assertIn("TASK-0999", refused)
        self.assertEqual(self.report_posts(), [])

    def test_only_the_lead_of_the_work_reports_it(self):
        self.llm.add(CASEY, asks(), says("요청했어요."), says("받았어요."))
        self.llm.add(TAYLOR, reports(), says("1월이에요."))
        self.ask(ASK)
        self.settle()
        self.assertIn("Casey", self.refusals(TAYLOR)[0])
        self.assertEqual(self.report_posts(), [])

    def test_report_without_a_project_is_refused(self):
        self.llm.add(CASEY, reports(), says("네"))
        self.ask(ASK)
        self.settle()
        self.assertIn("no project", self.refusals()[0])

    def test_no_more_work_is_handed_out_after_a_report_in_the_same_turn(self):
        msg = self.finished(assigns(QUINN, "하나 더", "a2"))
        (refused,) = self.refusals()
        self.assertIn("already reported", refused)
        self.assertEqual(len(self.llm.of(QUINN)), 0)
        self.assertEqual(self.labels(self.card(msg)), ["승인", "수정 요청"])

    def test_one_report_in_a_turn(self):
        msg = self.finished(reports("r2", done="또"))
        self.assertIn("already reported", self.refusals()[0])
        self.assertEqual(len(self.report_posts()), 1)
        self.card(msg)

    def test_the_role_lists_the_tool_for_leads_only(self):
        self.finished()
        self.assertIn("report", tools_of(self.llm.of(CASEY)[0]))
        self.assertNotIn("report", tools_of(self.llm.of(MIKA)[0]))


class PostTests(ReportBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_a_done_report_goes_to_the_persons_thread_with_buttons(self):
        msg = self.finished()
        home = self.thread(msg)
        ((who, thread, text),) = self.report_posts()
        self.assertEqual((who, thread), (CASEY_AS, home))
        for cell in ("PRJ-0002 (review) 보고 · 완료", "상태 신호: 순조", "예산 $", "직원 차례 2/30", "남은 작업 줄 0",
                     "열린 팀 간 요청 0", "한 일·산출물: 소개 글 초안을 맡겨 끝냈어요", "하지 않은 것: 없음", "다음: 없음",
                     "막힌 것·위험: 없음", "사람에게 묻는 것: 없음"):
            self.assertIn(cell, text)
        self.assertEqual(text.count(f"<@{D_MINJI}>"), 1)
        card = self.card(msg)
        self.assertEqual(self.labels(card), ["승인", "수정 요청"])
        self.assertEqual(self.dms(), [])
        self.assertEqual(self.status(), ("review", ""))
        line = self.section("보고")
        self.assertTrue(line.startswith("- 2026-12-"), line)
        self.assertIn("완료 · 순조", line)
        self.assertEqual(len(line.splitlines()), 1)
        (work,) = [t for t in self.client.threads if t.parent != int(LEADS)]
        links = [c for who, t, c in self.posts() if t == work.id and f"<#{home}>" in c]
        self.assertEqual(len(links), 1)
        self.check_clean()

        self.resettle()
        self.resettle()
        self.assertEqual(len(self.report_posts()), 1)
        self.assertEqual(len(self.cards_in(home)), 1)
        self.assertEqual(self.section("보고"), line)

    def test_a_decision_report_also_messages_the_owner_and_offers_no_approval(self):
        msg = self.finished(report=reports(**DECIDE))
        ((_, _, text),) = self.report_posts()
        for part in ("사람에게 묻는 것: 어느 제목으로 갈까요?", "1) 짧은 제목", "2) 긴 제목", "추천: 짧은 제목",
                     "되돌릴 수 있나: 예", "언제까지: 2026-12-30"):
            self.assertIn(part, text)
        self.assertEqual(self.cards_in(self.thread(msg)), [])
        (dm,) = self.dms()
        self.assertIn("어느 제목으로 갈까요?", dm.content)
        self.assertIn(f"<#{self.thread(msg)}>에 답해 주세요", dm.content)
        self.assertNotIn("이 스레드", dm.content)
        self.assertEqual(self.status(), ("active", ""))
        self.check_clean()

    def test_a_decision_report_may_leave_lines_open(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), reports(**DECIDE), says("여쭤볼게요."))
        self.ask(ASK)
        self.settle()
        self.assertIn("남은 작업 줄 1", self.report_posts()[0][2])

    def test_team_notes_do_not_leave_with_a_report(self):
        path = self.root / team_notes.path("Marketing")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(team_notes.HEADER + f"\n- {MKT_NOTE} (@mkt-lead, 2026-12-20)\n", encoding="utf-8")
        fakes._git(self.root, "add", "-A")
        fakes._git(self.root, "commit", "-q", "-m", "notes")
        msg = self.finished(report=reports(done=f"초안 끝\n{MKT_NOTE}"))
        self.assertNotIn(MKT_NOTE, self.report_posts()[0][2])
        self.assertNotIn(MKT_NOTE, self.doc()[1])
        self.assertNotIn(MKT_NOTE, str(self.card(msg).embed.description))

    def test_the_leads_reply_says_the_work_is_not_reported_yet(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("초안이 나왔어요."))
        self.ask(ASK)
        self.settle()
        replies = [c for who, _, c in self.posts() if who == CASEY_AS and "초안이 나왔어요." in c]
        self.assertIn("PRJ-0002 (active) · 작업 줄 0/1 체크", replies[0])

    def test_a_reported_work_gets_no_progress_line(self):
        self.finished()
        (reply,) = [c for who, _, c in self.posts() if who == CASEY_AS and "보고 올릴게요." in c]
        self.assertNotIn("작업 줄", reply)

    def test_a_project_with_no_open_or_checked_lines_gets_no_progress_line(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("닫혔어요."))
        self.ask(ASK)
        self.settle()
        meta, body = self.doc()
        body = re.sub(r"- \[ \] (.*?) <!--", r"- [-] \1 — 입력 필요 <!--", body)
        res = self.bot.secretary.store.update(meta["id"], {}, body=body, message="test: close lines")
        self.assertTrue(res.ok, res.errors)
        job = self.collab.projects.job_of(meta["id"])
        from types import SimpleNamespace
        turn = SimpleNamespace(id="t-check", kind="ask", job_id=job)
        self.assertEqual(self.collab.reports.progress(self.org.staff[CASEY], turn), "")

    def test_new_work_takes_a_report_out_of_review(self):
        msg = self.finished()
        self.llm.add(CASEY, assigns(MIKA, "하나 더", "a2"), says("맡겼어요."), says("끝"))
        self.write_in(self.thread_of(msg), "하나 더 해 주세요")
        self.settle()
        self.assertEqual(self.status(), ("active", ""))

    def test_an_answered_request_checks_the_lines_handed_out_under_it(self):
        self.llm.add(CASEY, asks(), says("요청했어요."), reports(done="일정을 받았어요"), says("보고해요."))
        self.llm.add(TAYLOR, assigns("@pm1", "일정 정리"), says("맡겼어요."), says("1월이에요."))
        self.ask(ASK)
        self.settle()
        self.assertEqual(self.section("작업"),
                         "- [x] 출시 일정 3줄 (@product-lead) — H1\n- [x] 일정 정리 (@pm1) — H1")
        self.assertEqual(self.refusals(), [])
        self.assertEqual(self.status(), ("review", ""))
        self.check_clean()


class RequestAndReadsTests(ReportBase):
    """What code adds to a 완료 report: the person's words above the cells, the opened files on the bot's card."""

    def setUp(self):
        super().setUp()
        self.build()

    def reads_line(self, msg) -> str:
        (line,) = [x for x in self.card(msg).embed.description.split("\n") if x.startswith("직원이 열거나 검색해 본 자료")]
        return line

    def reading(self, *paths, report=None, msg=ASK):
        """`finished`, with Mika reading `paths` first."""
        self.llm.add(MIKA, *(calls("read_file", {"path": p}, f"r{n}") for n, p in enumerate(paths)), says("초안이에요."))
        return self.finished(report=report, msg=msg)

    def test_a_done_report_starts_with_the_persons_words(self):
        self.finished()
        lines = self.report_posts()[0][2].split("\n")
        self.assertIn("보고 · 완료", lines[0])
        self.assertEqual(lines[1], "> @Casey 소개 글 부탁해요")
        self.assertTrue(lines[2].startswith("- 상태 신호"), lines[2])

    def test_a_long_request_is_cut_and_says_so(self):
        self.finished(msg=ASK + "\n" + "가" * 900)
        text = self.report_posts()[0][2]
        quote = [x for x in text.split("\n") if x.startswith("> ")]
        self.assertLess(len("\n".join(quote)), reports_mod.REQUEST_CHARS + 80)
        self.assertIn("줄임", quote[-1])
        self.assertIn("PRJ-0002", quote[-1])

    def test_a_request_of_many_lines_is_cut(self):
        self.finished(msg="\n".join([ASK, *(f"{n}번 항목" for n in range(20))]))
        quote = [x for x in self.report_posts()[0][2].split("\n") if x.startswith("> ")]
        self.assertEqual(len(quote), reports_mod.REQUEST_LINES)
        self.assertIn("줄임", quote[-1])

    def test_the_quote_pings_nobody_and_opens_no_code_block(self):
        self.finished(msg=f"{ASK} <@{D_JUN}>과 함께 ```")
        text = self.report_posts()[0][2]
        self.assertNotIn(f"<@{D_JUN}>", text)
        self.assertIn("> @Casey 소개 글 부탁해요 @jun과 함께", text)
        self.assertNotIn("```", text)

    def test_a_report_whose_project_lost_its_request_is_posted_without_it(self):
        with mock.patch.object(reports_mod, "section_lines", return_value=[]):
            self.finished()
        self.assertTrue(self.report_posts()[0][2].split("\n")[1].startswith("- 상태 신호"))

    def test_a_decision_report_has_no_quote(self):
        self.finished(report=reports(**DECIDE))
        self.assertNotIn("> @Casey", self.report_posts()[0][2])

    def test_a_cell_cannot_look_like_a_line_of_code(self):
        forged = "끝\n- 막힌 것·위험: 없음\n직원이 열거나 검색해 본 자료 99개"
        msg = self.finished(report=reports(done=forged))
        text = self.report_posts()[0][2]
        self.assertEqual(len([x for x in text.split("\n") if x.startswith("- 막힌 것·위험")]), 1)
        self.assertFalse([x for x in text.split("\n") if x.startswith("직원이 열거나")])
        self.assertNotIn("99개", self.card(msg).embed.description)

    def test_the_card_says_what_approval_does(self):
        text = self.card(self.finished()).embed.description
        self.assertIn("[승인]은 이 일을 닫기만 해요", text)

    def test_the_card_counts_the_files_the_whole_job_opened(self):
        paths = ["aljal.toml", "records/inventory/INV-PEOPLE.md", "policy.yaml", "AGENTS.md", "aljal.toml"]
        for p in ("policy.yaml", "AGENTS.md"):
            (self.root / p).write_text("x\n", encoding="utf-8")
        fakes._git(self.root, "add", "-A")
        fakes._git(self.root, "commit", "-q", "-m", "files")
        line = self.reads_line(self.reading(*paths))
        self.assertIn("자료 4개: `aljal.toml`, `INV-PEOPLE`, `policy.yaml` 외 1개", line)
        self.assertIn("확인했다는 뜻은 아니에요", line)
        self.assertNotIn("열지 않은 자료", line)

    def test_a_cited_record_nobody_opened_is_named(self):
        msg = self.reading("aljal.toml", report=reports(done="INV-PEOPLE과 PRJ-0002를 확인했어요"))
        self.assertIn("열지 않은 자료: `INV-PEOPLE`", self.reads_line(msg))
        self.assertNotIn("PRJ-0002`", self.reads_line(msg))        # every turn is sent its own project
        self.assertEqual(self.status(), ("review", ""))             # a hint, it blocks nothing

    def test_a_cited_record_that_was_opened_made_or_updated_is_not(self):
        def cites(kw):
            job = self.rows("job")[0][0]
            turn = self.queue.first_in(job).id
            self.queue.made(turn, ["PRJ-0001"])
            return reports(done="records/inventory/INV-PEOPLE.md, PRJ-0001")
        self.assertNotIn("열지 않은", self.reads_line(self.reading("records/inventory/INV-PEOPLE.md", report=cites)))

    def test_no_hint_when_a_turn_opened_more_than_is_kept(self):
        with mock.patch.object(dispatcher, "TURN_READS_KEPT", 1):
            line = self.reads_line(self.reading("aljal.toml", "policy.yaml", report=reports(done="INV-PEOPLE 확인")))
        self.assertIn("자료 1개 이상", line)
        self.assertNotIn("열지 않은", line)

    def test_a_job_that_opened_nothing_says_so(self):
        self.assertIn("자료 0개", self.reads_line(self.finished()))

    def test_a_count_that_cannot_be_read_does_not_stop_the_report(self):
        with mock.patch.object(dispatcher.TurnQueue, "read_in", side_effect=sqlite3.OperationalError("locked")):
            with self.assertLogs("bot.reports", "WARNING"):
                msg = self.finished()
        self.assertNotIn("검색해 본 자료", self.card(msg).embed.description)
        self.assertEqual(self.labels(self.card(msg)), ["승인", "수정 요청"])

    def test_reads_after_the_report_do_not_make_the_card_stale(self):
        msg = self.reading("aljal.toml")
        card, line = self.card(msg), self.reads_line(msg)
        self.queue.read(self.queue.first_in(self.job(msg)).id, ["policy.yaml"])
        self.press(card, "승인")
        self.assertEqual(self.status(), ("done", "@minji"))
        self.assertIn(line, self.client.edits[-1].embed.description)

    def test_the_fullest_card_keeps_its_last_line(self):
        rows = [f"- [ ] {'가' * 190} (@mkt-review)" for _ in range(12)]
        rows += [f"- [-] {'나' * 190} (@mkt-review) — {max(collab.STATES.values(), key=len)}" for _ in range(12)]
        body = "\n".join(["## 작업", "", *rows, ""])
        with mock.patch.object(self.queue, "read_in", return_value=([f"drafts/{'d' * 95}{n}.md" for n in range(9)],
                                                                    False)):
            reads = self.collab.reports._reads("J", "PRJ-0002", body,
                                               " ".join(f"attachments/{'e' * 95}{n}.md" for n in range(5)))
        self.assertIn("열지 않은", reads)
        card = cards.report_card({"id": "PRJ-0002", "status": "review"}, body, self.collab.reports.lines(body, reads))
        self.assertLess(len("\n".join(card.lines)), 4096)


class ButtonTests(ReportBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_approve_is_the_only_way_to_done(self):
        msg = self.finished()
        self.resettle()
        self.build()
        self.settle()
        self.assertEqual(self.status(), ("review", ""))
        click = self.press(self.card(msg), "승인")
        self.assertEqual(self.status(), ("done", "@minji"), self.told(click))
        self.assertIn("승인됨", self.client.edits[-1].embed.footer)
        self.assertIsNone(self.client.edits[-1].view)
        self.check_clean()
        before = fakes.git_log(self.root)
        again = self.press(self.card(msg), "승인")
        self.assertIn("이미", self.told(again))
        self.press(self.card(msg), "수정 요청")
        self.assertEqual(self.status(), ("done", "@minji"))
        self.assertEqual(fakes.git_log(self.root), before)

    def test_only_an_owner_can_press(self):
        msg = self.finished()
        before = fakes.git_log(self.root)
        for label in ("승인", "수정 요청"):
            click = self.press(self.card(msg), label, D_SEO)
            self.assertIn("@minji", self.told(click))
            self.assertEqual(click.named("send_message"), [])                # and no question first
        value = self.button(self.card(msg), "승인").split(":", 2)[2]
        self.assertIsNone(self.bot.actions.confirm_for(cards.PROJECT_APPROVE, value, D_SEO))
        self.assertIsNotNone(self.bot.actions.confirm_for(cards.PROJECT_APPROVE, value, D_MINJI))
        self.assertEqual(self.status(), ("review", ""))
        self.assertEqual(fakes.git_log(self.root), before)

    def test_approve_on_a_report_that_changed_since_is_refused(self):
        msg = self.finished()
        card = self.card(msg)
        self.projects.agree("PRJ-0002", "제목은 짧게 해요", CASEY)
        before = fakes.git_log(self.root)
        click = self.press(card, "승인")
        self.assertEqual(self.status(), ("review", ""))
        self.assertEqual(fakes.git_log(self.root), before)
        self.assertIn("바뀌었어요", self.told(click))
        fresh = self.client.edits[-1]
        self.assertEqual([b.label for b in fresh.view.children], ["승인", "수정 요청"])
        self.press(card, "승인", custom_id=fresh.view.children[0].custom_id)
        self.assertEqual(self.status(), ("done", "@minji"))

    def test_an_old_report_of_work_that_grew_is_closed(self):
        msg = self.finished()
        card = self.card(msg)
        self.projects.add_line("PRJ-0002", "하나 더", MIKA)
        click = self.press(card, "승인")
        self.assertEqual(self.status(), ("active", ""))
        self.assertIsNone(self.client.edits[-1].view)
        self.assertIn("하나 더", self.client.edits[-1].embed.description)
        self.assertIn("다시 보고", self.told(click))

    def test_the_card_of_a_done_report_lists_the_closed_lines(self):
        self.llm.add(MIKA, says("초안이에요."), RuntimeError("boom"))
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), checks(1, "H1"), assigns(MIKA, "표지 문구", "a2"),
                     says("하나 더 맡겼어요."), reports(), says("보고 올릴게요."))
        with self.assertLogs(level="WARNING"):
            msg = self.ask(ASK)
            self.settle()
        (closed,) = [x for x in work_lines(self.doc()[1]) if x.box == "-"]
        text = self.card(msg).embed.description
        for part in ("작업 줄 1/1 체크", "닫은 작업 줄 (1)", "표지 문구", closed.why):
            self.assertIn(part, text)

    def test_changes_are_asked_for_when_the_card_cannot_be_edited(self):
        msg = self.finished()
        card = self.card(msg)
        with mock.patch.object(self.messenger, "update", side_effect=RuntimeError("no permission")):
            with self.assertLogs(level="WARNING"):
                self.press(card, "수정 요청")
        self.assertEqual(self.status(), ("active", ""))
        self.assertIn("무엇을 고칠지", " ".join(m.content or "" for m in self.client.posts_to(self.thread(msg))))

    def test_changes_reopen_the_work_and_ask_in_the_thread(self):
        msg = self.finished()
        self.press(self.card(msg), "수정 요청")
        self.assertEqual(self.status(), ("active", ""))
        asked = [m.content for m in self.client.posts_to(self.thread(msg)) if m.content]
        self.assertEqual(len([c for c in asked if f"<@{D_MINJI}>" in c and "적어 주세요" in c]), 1)
        self.press(self.card(msg), "수정 요청")
        self.assertEqual(len([m for m in self.client.posts_to(self.thread(msg)) if "적어 주세요" in (m.content or "")]),
                         1)
        self.check_clean()

    def test_buttons_still_work_after_a_restart(self):
        msg = self.finished()
        card = self.card(msg)
        self.build()
        self.settle()
        self.assertEqual(len(self.cards_in(self.thread(msg))), 1)
        self.press(card, "승인")
        self.assertEqual(self.status(), ("done", "@minji"))


class DeliveryTests(ReportBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_a_restart_while_posting_does_not_post_a_second_report(self):
        with mock.patch.object(type(self.collab.reports), "_posted", side_effect=RuntimeError("died")):
            with self.assertLogs("bot.reports", "ERROR"):
                msg = self.finished()
        self.build()
        self.settle()
        self.resettle()
        self.assertEqual(len(self.report_posts()), 1)
        self.assertEqual(len(self.cards_in(self.thread(msg))), 1)
        said = [m.content for m in self.client.posts_to(self.thread(msg)) if "다시 시작" in (m.content or "")]
        self.assertEqual(len(said), 1)

    def test_a_card_that_cannot_be_posted_goes_to_the_owner(self):
        real = self.messenger.post

        def post(channel, content, reply_to=None):
            if isinstance(content, cards.Card):
                raise RuntimeError("no permission")
            return real(channel, content, reply_to)

        with mock.patch.object(self.messenger, "post", side_effect=post):
            with self.assertLogs("bot.reports", "WARNING"):
                self.finished()
        self.resettle()
        (dm,) = self.dms()
        self.assertEqual(self.labels(dm), ["승인", "수정 요청"])
        self.assertEqual(len(self.report_posts()), 1)
        self.press(dm, "승인")
        self.assertEqual(self.status(), ("done", "@minji"))

    def test_a_report_that_reached_nobody_is_posted_later_once(self):
        def down(*_a, **_kw):
            raise RuntimeError("the messenger is down")

        with mock.patch.object(self.messenger, "post", side_effect=down), \
                mock.patch.object(self.messenger, "send_dm", side_effect=down), \
                mock.patch.object(self.collab.desk, "post_to", wraps=self.collab.desk.post_to) as post_to:
            real = self.messenger.post_as

            def no_report(channel, persona, text, thread=None):
                if "보고 ·" in text:
                    raise RuntimeError("the messenger is down")
                return real(channel, persona, text, thread)

            with mock.patch.object(self.messenger, "post_as", side_effect=no_report):
                with self.assertLogs("bot.reports", "WARNING"):
                    msg = self.finished()
            self.assertTrue(post_to.called)
        self.assertEqual(self.report_posts(), [])
        self.resettle()
        self.resettle()
        self.assertEqual(len(self.report_posts()), 1)
        self.assertEqual(len(self.cards_in(self.thread(msg))), 1)
        self.assertEqual(self.doc()[1].count("완료 · 순조"), 1)

    def test_a_card_that_arrived_is_counted_once_though_the_words_did_not(self):
        real = self.messenger.post_as

        def no_report(channel, persona, text_, thread=None):
            if "보고 ·" in text_:
                raise RuntimeError("the messenger is down")
            return real(channel, persona, text_, thread)

        with mock.patch.object(self.messenger, "post_as", side_effect=no_report), \
                mock.patch.object(self.messenger, "send_dm", side_effect=RuntimeError("DMs are closed")):
            with self.assertLogs("bot.reports", "WARNING"):
                msg = self.finished()
        self.assertEqual(self.report_posts(), [])
        self.assertEqual(len(self.cards_in(self.thread(msg))), 1)
        self.assertEqual(self.asks_made(), [("report", "@minji", 0)])   # the card is with the person already
        self.resettle()
        self.resettle()
        self.assertEqual(len(self.report_posts()), 1)
        self.assertEqual(self.asks_made(), [("report", "@minji", 0)])   # the card sent again is the same ask

    def test_a_report_that_cannot_be_written_is_said(self):
        real = self.bot.secretary.store.update

        def update(doc_id, fields, **kw):
            if "(report)" in (kw.get("message") or ""):
                from bot.store import WriteResult
                return WriteResult(False, errors=["disk full"])
            return real(doc_id, fields, **kw)

        with mock.patch.object(self.bot.secretary.store, "update", side_effect=update):
            with self.assertLogs("bot.projects", "WARNING"):
                msg = self.finished()
        self.resettle()
        self.assertEqual(self.report_posts(), [])
        said = [m.content for m in self.client.posts_to(self.thread(msg)) if "보고를 올리지 못했어요" in (m.content or "")]
        self.assertEqual(len(said), 1)
        self.assertEqual(self.status(), ("active", ""))


class CapTests(ReportBase):
    """Two staff turns are allowed, so the third (Mika's second hand-off) hits the cap."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(dispatcher, "MAX_TURNS_WITHOUT_PERSON", 2)
        patch.start()
        self.addCleanup(patch.stop)
        self.build()

    def capped(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), checks(1, "H1"), assigns(MIKA, "표지 문구", "a2"),
                     says("하나 더 맡겼어요."))
        msg = self.ask(ASK)
        self.settle()
        self.assertEqual(self.queue.paused(self.job(msg)), "turn_cap")
        return msg

    def waiting(self):
        return self.collab._where("state = 'done'")

    def test_cap_report_is_written_without_a_model_call_and_only_once(self):
        msg = self.capped()
        notices = "\n".join(self.notices())
        self.assertIn("카드의 [계속]", notices)   # one instruction: the card's, not "write in the thread" too
        self.assertNotIn("한마디 남겨", notices)
        card = self.card(msg)
        self.assertEqual(self.labels(card), ["계속", "멈춤"])
        text = card.embed.title + card.embed.description
        for part in ("PRJ-0002", "상한 도달", "끝낸 작업 줄 (1)", "소개 글 초안", "남은 작업 줄 (1)", "표지 문구", "2/2"):
            self.assertIn(part, text)
        self.assertIn("표지 문구 (Mika)", text)            # a person reads the name,
        self.assertNotIn("@mkt1", text)
        self.assertIn("(@mkt1)", self.section("작업"))       # the record keeps the handle
        (dm,) = self.dms()
        self.assertIn("PRJ-0002", dm.content)
        self.assertIn(f"<#{self.thread(msg)}>", dm.content)
        self.assertIn("상한 도달", self.section("보고"))
        before = self.llm_calls()
        self.resettle()
        self.build()
        self.settle()
        self.resettle()
        self.assertEqual(self.llm_calls(), before)
        self.assertEqual(len(self.cards_in(self.thread(msg))), 1)
        self.assertEqual(len(self.dms()), 1)
        self.assertEqual(len(self.section("보고").splitlines()), 1)
        self.check_clean()

    def test_the_card_and_the_dm_count_until_their_person_answers(self):
        msg = self.capped()
        unanswered = [("cap", "@minji", 0), ("cap", "@minji", 0)]   # the card and the DM
        self.assertEqual(self.asks_made(), unanswered)
        self.write_in(self.job(msg), "확인할게요", D_JUN)   # another owner: not the person who was asked
        self.settle()
        self.assertEqual(self.asks_made(), unanswered)
        self.write_in(self.job(msg), "보고 있어요")
        self.settle()
        self.assertEqual(self.asks_made()[:2], [("cap", "@minji", 1), ("cap", "@minji", 1)])

    def test_a_count_that_cannot_be_kept_does_not_stop_what_waited(self):
        msg = self.capped()
        self.llm.add(CASEY, says("표지 문구도 나왔어요."))
        with mock.patch.object(Projects, "job_of", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs("bot.reports", "WARNING"):
                self.press(self.card(msg), "계속")
        self.settle()
        self.assertEqual(self.waiting(), [])

    def test_a_press_of_the_cap_card_answers_it_and_a_refused_press_does_not(self):
        msg = self.capped()
        card = self.card(msg)
        self.press(card, "멈춤", D_SEO)
        self.assertEqual([x[2] for x in self.asks_made()], [0, 0])
        self.press(card, "멈춤", D_JUN)   # any owner's press answers the card
        self.assertEqual([x[2] for x in self.asks_made()], [1, 1])

    def test_continue_raises_the_limits_and_delivers_waiting_results(self):
        msg = self.capped()
        job = self.job(msg)
        self.assertEqual(len(self.waiting()), 1)
        card = self.card(msg)
        self.llm.add(CASEY, says("표지 문구도 나왔어요."))
        calls_before = len(self.llm.of(CASEY))
        click = self.press(card, "계속")
        self.settle()
        self.assertEqual(self.queue.limits(job), (2, 10.0, False), self.told(click))
        self.assertEqual(self.queue.paused(job), "")
        self.assertEqual(self.waiting(), [])
        self.assertEqual(len(self.llm.of(CASEY)), calls_before + 1)
        self.assertIsNone(self.client.edits[-1].view)
        again = self.press(card, "계속")
        self.press(card, "멈춤")
        self.assertIn("이미", self.told(again))
        self.assertEqual(self.queue.limits(job), (2, 10.0, False))

    def test_continue_goes_on_when_its_card_cannot_be_edited(self):
        msg = self.capped()
        self.llm.add(CASEY, says("표지 문구도 나왔어요."))
        with mock.patch.object(self.messenger, "update", side_effect=RuntimeError("no permission")):
            with self.assertLogs(level="WARNING"):
                self.press(self.card(msg), "계속")
        self.settle()
        self.assertEqual(self.queue.limits(self.job(msg)), (2, 10.0, False))
        self.assertEqual(self.waiting(), [])

    def test_continue_gives_as_many_turns_as_it_says(self):
        msg = self.capped()   # both allowed turns ran and the third was refused
        self.llm.add(CASEY, assigns(MIKA, "뒷면 문구", "a3"), says("또 맡겼어요."))
        before = len(self.llm.of(MIKA))
        self.press(self.card(msg), "계속")
        self.settle()
        self.assertEqual(len(self.llm.of(MIKA)), before + 1)   # the second of the two new turns

    def test_a_long_cap_card_keeps_its_buttons_explained_and_both_lists(self):
        with mock.patch.object(type(self.collab.reports), "settle", side_effect=RuntimeError("died")):
            with self.assertLogs("bot.collab", "ERROR"):
                msg = self.capped()
        prj = self.doc()[0]["id"]
        for n in range(30):
            self.collab.projects.add_line(prj, f"{n} " + "긴 작업 설명 " * 40, MIKA, key=f"T{n}")
        body = re.sub(r"- \[ \] (.*?) <!--", r"- [x] \1 — H1 <!--", self.doc()[1], count=15)
        res = self.bot.secretary.store.update(prj, {}, body=body, message="test: check lines")
        self.assertTrue(res.ok, res.errors)
        self.build()
        self.settle()
        text = self.card(msg).embed.description
        for part in ("[계속]", "[멈춤]", "끝낸 작업 줄 (", "남은 작업 줄 ("):
            self.assertIn(part, text)
        self.assertTrue(text.rstrip().endswith("줄"), text[-80:])   # "• 외 N줄": nothing was cut off

    def test_stop_runs_nothing_more(self):
        msg = self.capped()
        job = self.job(msg)
        before = self.llm_calls()
        self.press(self.card(msg), "멈춤")
        self.settle()
        self.resettle()
        self.build()
        self.settle()
        self.assertEqual(self.llm_calls(), before)
        self.assertEqual(self.queue.limits(job), (0, 0.0, True))
        self.assertEqual(self.queue.paused(job), "stopped")
        self.press(self.card(msg), "계속")
        self.assertEqual(self.queue.limits(job), (0, 0.0, True))
        self.assertEqual(len(self.cards_in(self.thread(msg))), 1)

    def test_only_an_owner_can_press_the_cap_card(self):
        msg = self.capped()
        click = self.press(self.card(msg), "계속", D_SEO)
        self.assertIn("@minji", self.told(click))
        self.assertEqual(self.queue.limits(self.job(msg)), (0, 0.0, False))

    def test_a_restart_before_the_cap_row_still_brings_the_card(self):
        with mock.patch.object(type(self.collab.reports), "settle", side_effect=RuntimeError("died")):
            with self.assertLogs("bot.collab", "ERROR"):
                msg = self.capped()
        self.assertEqual(self.cards_in(self.thread(msg)), [])
        self.build()
        self.settle()
        self.assertEqual(self.labels(self.card(msg)), ["계속", "멈춤"])

    def test_continue_still_works_after_a_restart(self):
        msg = self.capped()
        card = self.card(msg)
        self.build()
        self.settle()
        self.press(card, "계속")
        self.settle()
        self.assertEqual(self.queue.limits(self.job(msg)), (2, 10.0, False))
        self.assertEqual(self.waiting(), [])

    def test_a_cap_hit_again_after_a_person_wrote_gets_a_new_card(self):
        msg = self.capped()
        job = self.job(msg)
        first = self.card(msg)
        self.queue.person_said(job)   # as for a message that code turns into a discussion: no turn of its own
        self.queue.pause(job, "turn_cap")
        self.resettle()
        self.assertEqual(len(self.cards_in(self.thread(msg))), 2)
        click = self.press(first, "계속")
        self.assertIn("이미", self.told(click))
        self.assertEqual(self.queue.limits(job), (0, 0.0, False))

    def test_a_person_writing_starts_the_turn_count_again(self):
        msg = self.capped()
        job = self.job(msg)
        self.press(self.card(msg), "계속")
        self.settle()
        self.write_in(job, "고마워요")
        self.settle()
        self.assertEqual(self.queue.limits(job), (0, 10.0, False))


# the project's team keeps its $10 and the asked team has $1: the card must name the team that refused
UNEVEN = BOTH_ON.replace('lead = "@product-lead"\n', 'lead = "@product-lead"\nbudget_usd_per_project = 1.0\n')
assert UNEVEN != BOTH_ON


class UnevenBudgetTests(ReportBase):
    team_toml = UNEVEN

    def setUp(self):
        super().setUp()
        self.build()

    def test_the_cap_card_names_the_team_whose_budget_refused_and_continue_passes_what_is_spent(self):
        self.llm.add(CASEY, asks(), says("물었어요.", usage(inp=800_000)))
        msg = self.ask(ASK)
        self.settle()
        job = self.job(msg)
        card = self.card(msg)
        self.assertIn("Product팀 예산 $1.00", card.embed.description)
        spent = self.queue.spent_in(job)
        self.assertGreater(spent, 1.0)
        self.assertIn(f"${spent:.2f}을 더해요", card.embed.description)
        self.press(card, "계속")
        self.settle()
        self.assertAlmostEqual(1.0 + self.queue.limits(job)[1], spent + 1.0, delta=0.01)


class StopTests(ReportBase):
    """[멈춤], and a project a person set to `dropped`, end what waits: nothing held runs later. One staff turn is
    allowed, so the lead's result turn is refused and its member's finished work waits."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(dispatcher, "MAX_TURNS_WITHOUT_PERSON", 1)
        patch.start()
        self.addCleanup(patch.stop)
        self.build()

    def held(self):
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."))
        msg = self.ask(ASK)
        self.settle()
        self.assertEqual(self.queue.paused(self.job(msg)), "turn_cap")
        self.assertEqual(self.section("작업"), "- [ ] 소개 글 초안 (@mkt1)")
        return msg

    def assert_nothing_held_runs(self, msg):
        job = self.job(msg)
        self.llm.add(CASEY, says("네."))
        before = len(self.llm.of(MIKA))
        self.write_in(job, "고마워요")
        self.settle()
        self.resettle()
        self.build()
        self.settle()
        self.assertNotIn(("result", "done"), self.rows("kind, status"))
        self.assertEqual(len(self.llm.of(MIKA)), before)
        self.assertEqual([(h.state, h.outcome) for h in self.collab._where("job = ?", (job,))],
                         [("delivered", "dropped")])
        self.assertEqual(self.section("작업"), "- [-] 소개 글 초안 (@mkt1) — 접음")
        self.check_clean()

    def test_stop_drops_what_waited_even_after_the_person_writes_again(self):
        msg = self.held()
        card = self.card(msg)
        self.assertIn("새 메시지", card.embed.description)
        self.press(card, "멈춤")
        self.settle()
        self.assertEqual(self.section("작업"), "- [-] 소개 글 초안 (@mkt1) — 접음")
        self.assertIn("새 메시지", str(self.client.edits[-1].embed.footer))
        self.assert_nothing_held_runs(msg)

    def test_a_project_a_person_dropped_holds_nothing(self):
        msg = self.held()
        res = self.bot.secretary.store.update("PRJ-0002", {"status": "dropped", "reviewed_by": "@minji"},
                                              message="test: dropped by hand")
        self.assertTrue(res.ok, res.errors)
        job = self.job(msg)
        self.llm.add(CASEY, says("네."))
        self.write_in(job, "고마워요")
        self.settle()
        self.resettle()
        self.assertNotIn(("result", "done"), self.rows("kind, status"))
        self.assertEqual([(h.state, h.outcome) for h in self.collab._where("job = ?", (job,))],
                         [("delivered", "dropped")])
        self.assertEqual(self.files(), ["PRJ-0001", "PRJ-0002"])

    def test_work_given_after_a_project_was_dropped_opens_a_new_one(self):
        msg = self.held()
        res = self.bot.secretary.store.update("PRJ-0002", {"status": "dropped", "reviewed_by": "@minji"},
                                              message="test: dropped by hand")
        self.assertTrue(res.ok, res.errors)
        job = self.job(msg)
        self.llm.add(CASEY, assigns(MIKA, "표지 문구", "a2"), says("맡겼어요."))
        self.write_in(job, "@Casey 표지 문구를 만들어 주세요")
        self.settle()
        self.assertEqual(self.projects.of_job(job), "PRJ-0003")
        self.assertEqual(self.section("작업", "PRJ-0003"), "- [ ] 표지 문구 (@mkt1)")
        self.assertNotIn("소개 글", self.section("요청", "PRJ-0003") + self.section("목표", "PRJ-0003"))
        self.assertEqual([h.outcome for h in self.collab._where("job = ?", (job,))], ["dropped", "done"])
        self.assertEqual(len(self.llm.of(MIKA)), 2)

    def test_stop_closes_an_open_discussion(self):
        self.llm.add(CASEY, says("마케팅 1"))
        msg = self.ask("@Casey @Taylor 출시일을 의논해 주세요")
        self.settle()
        job = self.job(msg)
        self.press(self.card(msg), "멈춤")
        self.settle()
        self.assertEqual(self.collab.discussions.get(1).state, "closed")
        self.llm.add(CASEY, says("네."))
        self.write_in(job, "고마워요")
        self.settle()
        self.assertEqual([r for r in self.rows("id") if r[0].startswith("D")], [("D1-1",), ("D1-2",)])
        self.assertEqual(self.llm.of(TAYLOR), [])
        self.assertEqual([c for _, _, c in self.posts() if c.startswith("**협의 결론")], [])

    def test_a_turn_running_at_the_stop_hands_out_nothing_more(self):
        def stopped_meanwhile(kw):
            job = self.rows("job")[0][0]
            self.collab.queue.stop_job(job, once=lambda db: self.collab.drop_waiting(db, job) or True)
            return assigns(MIKA)
        self.llm.add(CASEY, stopped_meanwhile, says("네."))
        self.ask(ASK)
        self.settle()
        self.assertEqual(len(self.refusals()), 1)
        self.assertIn("stopped", self.refusals()[0])
        self.assertEqual(self.llm.of(MIKA), [])
        self.assertEqual(self.collab._where("1 = 1"), [])


class ReopenTests(ReportBase):
    """Once a person closed a job's project, more work in the same thread gets a project of its own."""

    def setUp(self):
        super().setUp()
        self.build()

    def approved(self):
        msg = self.finished()
        self.press(self.card(msg), "승인")
        self.assertEqual(self.status(), ("done", "@minji"))
        return msg

    def more_work(self, msg):
        job = self.job(msg)
        self.llm.add(CASEY, assigns(MIKA, "표지 문구", "a2"), says("맡겼어요."), checks(1, "H2"), reports("r2"),
                     says("보고 올릴게요."))
        before = len(self.llm.of(CASEY))
        self.write_in(job, "@Casey 표지 문구도 만들어 주세요")
        self.settle()
        return job, before

    def test_work_given_after_approval_gets_its_own_project_and_can_be_reported(self):
        msg = self.approved()
        job, before = self.more_work(msg)
        first = "\n".join(b.get("text", "") for b in self.llm.of(CASEY)[before]["messages"][-1]["content"])
        self.assertNotIn("[프로젝트 PRJ-0002]", first)
        self.assertEqual(self.files(), ["PRJ-0001", "PRJ-0002", "PRJ-0003"])
        self.assertEqual(self.projects.of_job(job), "PRJ-0003")
        self.assertEqual(self.projects.job_of("PRJ-0002"), job)
        self.assertEqual(self.section("목표", "PRJ-0003"), "표지 문구")
        self.assertNotIn("소개 글", self.section("요청", "PRJ-0003"))
        self.assertIn("- [x] 표지 문구", self.section("작업", "PRJ-0003"))
        self.assertEqual(self.status(), ("done", "@minji"))
        self.assertEqual(self.doc("PRJ-0003")[0]["status"], "review")
        self.assertEqual(len(self.report_posts()), 2)
        self.assertEqual(len(self.kickoffs()), 2)
        self.check_clean()

    def test_a_restart_while_opening_the_second_project_does_not_open_a_third(self):
        msg = self.approved()
        real, died = Projects._remember, []

        def dies_once(*args):
            if not died:
                died.append(True)
                raise RuntimeError("died")
            return real(*args)
        with mock.patch.object(Projects, "_remember", dies_once):
            with self.assertLogs("bot", "ERROR"):
                job, _ = self.more_work(msg)
        self.resettle()
        self.assertEqual(self.files(), ["PRJ-0001", "PRJ-0002", "PRJ-0003"])
        self.assertEqual(self.projects.of_job(job), "PRJ-0003")

    def test_a_discussion_after_approval_gets_its_own_project(self):
        msg = self.approved()
        self.llm.add(CASEY, says("마케팅 1"))
        self.write_in(self.job(msg), "@Casey @Taylor 출시일을 의논해 주세요")
        self.settle()
        self.assertEqual(self.projects.of_job(self.job(msg)), "PRJ-0003")
        self.assertIn("출시일을 의논해", self.section("목표", "PRJ-0003"))


class BudgetCapTests(ReportBase):
    team_toml = SMALL

    def setUp(self):
        super().setUp()
        self.build()
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."))
        self.llm.add(MIKA, says("끝", usage(inp=1_000_000)))

    def test_a_budget_cap_hit_again_after_its_card_was_replaced_gets_a_new_one(self):
        msg = self.ask(ASK)
        self.settle()
        job = self.job(msg)
        self.queue.pause(job, "turn_cap")   # a turn cap card replaces the budget one
        self.resettle()
        _, turns = self.cards_in(self.thread(msg))
        self.press(turns, "멈춤")
        self.write_in(job, "어떻게 됐어?")   # refused by the budget again
        self.settle()
        self.assertEqual(len(self.cards_in(self.thread(msg))), 3)
        third = self.cards_in(self.thread(msg))[-1]
        self.assertEqual(self.labels(third), ["계속", "멈춤"])
        self.assertIn("예산", third.embed.description)

    def test_the_job_budget_ends_in_one_cap_card(self):
        msg = self.ask(ASK)
        self.settle()
        job = self.job(msg)
        card = self.card(msg)
        self.assertEqual(self.labels(card), ["계속", "멈춤"])
        self.assertIn("예산", card.embed.description)
        self.write_in(job, "어떻게 됐어?")
        self.settle()
        self.assertEqual(len(self.cards_in(self.thread(msg))), 1)
        self.assertIn("[계속]", " ".join(self.notices()))
        self.llm.add(CASEY, says("초안이 나왔어요.", usage(inp=600_000)))
        spent = self.queue.spent_in(job)   # a little over $2 against $1
        self.press(card, "계속")
        self.settle()
        # [계속] goes past what is spent, so what waited runs at once
        self.assertAlmostEqual(1.0 + self.queue.limits(job)[1], spent + 1.0, delta=0.01)
        self.assertEqual([r[1:] for r in self.rows()][-1], ("result", "done"))
        self.assertEqual(len(self.cards_in(self.thread(msg))), 1)
        self.write_in(job, "고마워요")   # over again: a new cap with its own card
        self.settle()
        self.assertEqual([r[1:] for r in self.rows()][-1], ("ask", "refused_budget"))
        self.assertEqual(len(self.cards_in(self.thread(msg))), 2)

    def test_a_discussion_the_budget_cap_stopped_goes_on_after_continue(self):
        self.llm.queues.clear()
        self.llm.add(CASEY, says("마케팅 1", usage(inp=400_000)), concludes(), says("맞출게요."))
        self.llm.add(TAYLOR, says("개발 1"))
        msg = self.ask("@Casey @Taylor 출시일을 의논해 주세요")
        self.settle()
        self.assertEqual(self.rows()[-1], (CASEY, "discuss", "refused_cap"))
        self.assertEqual(self.collab.discussions.get(1).state, "open")
        self.assertEqual([c for _, _, c in self.posts() if c.startswith("**협의 결론")], [])
        self.press(self.card(msg), "계속")
        self.settle()
        (conclusion,) = [c for _, _, c in self.posts() if c.startswith("**협의 결론")]
        for part in ("합의", "출시일은 1월 11일이에요.", "개발 1"):
            self.assertIn(part, conclusion)


if __name__ == "__main__":
    unittest.main()
