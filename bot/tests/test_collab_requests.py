"""`ask_team` and `decline_request` (bot/collab.py, bot/collab_tools.py): one team's lead asks another team's lead,
and the answer comes back. Also what a person's message that names two teams does.

The same company and fakes as test_collab_assign: Secretary, Marketing (Casey, Mika, Quinn) and Product (Taylor,
Nora, ...) run, Dev and Infra are off.
"""
import threading
import time
import unittest
from unittest import mock

import aiohttp

from bot import collab, team_notes
from bot.dispatcher import Said, Turn
from bot.tests import fake_discord as fd
from bot.tests.fakes import D_JUN, D_MINJI
from bot.tests.test_agent_loop import reply, server, text, usage
from bot.tests.test_collab_assign import (BOTH_ON, CASEY, CASEY_AS, MIKA, MKT_CHANNEL, NORA, PRODUCT_CHANNEL, TAYLOR,
                                          CollabBase, assigns, calls, everything, result_of, said_in, says, tools_of)
from bot.tests.test_staff_runner import Crash
from bot.tests.test_team_mode import LEADS, TEAMS, in_threads

TAYLOR_AS, NORA_AS = "Taylor (Product · Lead)", "Nora (Product · Product manager)"
MKT_NOTE = "한빛정밀 견적 하한은 7천만 원이에요"
PRODUCT_NOTE = "QR 조회 화면은 내년 2월로 미뤄졌어요"


def asks(team: str = "Product", kind: str = "요청", outcome: str = "출시 일정 3줄", request: str = "출시 일정을 알려 주세요",
         id_: str = "q1", **more):
    return calls("ask_team", {"team": team, "kind": kind, "outcome": outcome, "request": request, **more}, id_)


def declines(kind: str = "거절", reason: str = "이번 주는 여력이 없어요", id_: str = "d1"):
    return calls("decline_request", {"kind": kind, "reason": reason}, id_)


class RequestBase(CollabBase):
    def thread_named(self, post_part: str):
        """(thread id) the line in the leads channel holding `post_part` got."""
        (message,) = [t.message for t in self.client.threads
                      if t.parent == int(LEADS) and any(str(m) == str(t.message) for m in self.leads_posts(post_part))]
        return next(t.id for t in self.client.threads if t.message == message)

    def leads_posts(self, part: str) -> list:
        return [p.id for p in self.client.webhook_sends if p.thread is None and p.webhook.channel == int(LEADS)
                and part in p.content]

    def say_in_the_job(self, text_: str) -> None:
        """A person writes in the thread of the first request's job."""
        thread = self.rows("conversation")[0][0]
        self.assertEqual(self.send(fd.message(D_MINJI, text_, channel=thread, guild=True, thread_of=LEADS)), "team")
        self.settle()

    def request_thread(self) -> int:
        return self.thread_named("Marketing → Product")

    def in_thread(self, thread) -> list[tuple]:
        return [(who, c) for who, t, c in self.posts() if t == int(thread)]

    def turns_of(self, handle: str) -> list:
        return [self.queue.get(i) for i, s in self.rows("id, staff") if s == handle]

    def note(self, team: str, text: str) -> None:
        path = self.root / team_notes.path(team)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# 팀 노트\n\n- {text} (@mkt-lead, 2026-12-20)\n", encoding="utf-8")


class AskTeamTests(RequestBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_ask_team_runs_the_other_lead_and_returns_the_answer(self):
        self.llm.add(CASEY, asks(due="2026-12-31"), says("Product팀에 물었어요."), says("1월 11일이래요."))
        self.llm.add(TAYLOR, says("1월 11일에 시작해요."))
        msg = self.ask("@Casey 블로그에 쓸 출시 일정 확인해 줘")
        self.settle()

        self.assertEqual(self.rows(), [(CASEY, "ask", "done"), (TAYLOR, "request", "done"), (CASEY, "result", "done")])
        job = self.thread_of(msg)
        self.assertEqual({r[0] for r in self.rows("job")}, {job})
        room = self.request_thread()
        (line,) = [p for p in self.client.webhook_sends if p.id in self.leads_posts("Marketing → Product")]
        self.assertEqual(line.username, CASEY_AS)
        for part in ("요청", "출시 일정 3줄", "2026-12-31"):
            self.assertIn(part, line.content)
        (work,) = [t for t in self.client.threads if t.parent == int(PRODUCT_CHANNEL)]
        self.assertEqual(self.rows("conversation")[1], (str(work.id),))

        given = said_in(self.llm.of(TAYLOR)[0])
        self.assertIn("[@minji · 사람] @Casey 블로그에 쓸 출시 일정 확인해 줘", given)
        for part in ("출시 일정을 알려 주세요", "출시 일정 3줄", "2026-12-31", "decline_request"):
            self.assertIn(part, given[-1])
        self.assertTrue(all(x.startswith("> ") for x in given[-1].splitlines()[1:]), given[-1])

        self.assertEqual(self.in_thread(room), [(TAYLOR_AS, "1월 11일에 시작해요.")])
        answer = "\n".join(said_in(self.llm.of(CASEY)[-1]))
        for part in ("요청한 일의 답", "상태: 완료", "1월 11일에 시작해요.", "처음 부탁에 남은 일(초안 등)이 있으면 지금",
                     "write_draft", "(확인 필요)"):
            self.assertIn(part, answer)
        self.assertEqual(self.posts()[-1][:2], (CASEY_AS, int(job)))
        first = next(c for who, t, c in self.posts() if who == CASEY_AS and t == int(job))
        self.assertIn("요청한 팀: Product", first)
        self.assertNotIn("팀원: Taylor", first)

    def test_requests_whose_turn_the_budget_refused_do_not_bar_the_team(self):
        for n in (1, 2, 3):
            self.llm.add(CASEY, asks(id_=f"q{n}"), says("물었어요."), says("확인"))
        msg = self.ask("@Casey 출시 일정 확인해 줘")
        self.settle()
        for words in ("@Casey 다시 물어봐 줘", "@Casey 한 번 더 물어봐 줘"):
            with self.collab._db() as db:   # as the team's budget would have left it
                db.execute("UPDATE turns SET status = 'refused_budget' WHERE kind = 'request'")
                db.execute("UPDATE handoffs SET outcome = '실패' WHERE kind = 'request'")
            self.send(fd.message(D_MINJI, words, channel=self.thread_of(msg), guild=True, thread_of=LEADS))
            self.settle()
        self.assertEqual(len(self.llm.of(TAYLOR)), 3)

    def test_an_interrupted_request_does_not_ask_the_person_to_say_it_again(self):
        self.llm.add(CASEY, asks(), says("물었어요."))
        self.stopped()
        self.ask("@Casey 출시 일정 확인해 줘")
        lead = self.queue.claim(set(), {})
        self.collab.hand_off(lead, self.org.staff[TAYLOR], kind="request", task="일정", deliver="3줄")
        self.queue.finish(lead.id, "done", 0.01)
        self.collab.settle()
        turn = self.queue.claim(set(), {})
        self.queue.mark_side_effect(turn.id)
        with self.assertLogs("bot.dispatcher", "INFO"):
            self.build()
            self.settle()
        notices = "\n".join(self.notices())
        self.assertIn("팀장이 이어서", notices)
        self.assertNotIn("다시 말씀해", notices)

    def test_ask_team_result_says_the_answer_is_not_available_yet(self):
        self.llm.add(CASEY, asks(), says("물었어요."))
        self.ask("@Casey 확인해 줘")
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[1])
        self.assertFalse(is_error)
        self.assertIn("do NOT have the answer", out)
        self.assertIn("end your turn", out)

    def test_the_tools_list_only_other_running_teams_and_only_leads_have_them(self):
        for member in self.org.staff.values():
            from bot import staff
            names = [d["name"] for d in staff.tool_defs_for(member, self.org)]
            self.assertEqual(("ask_team" in names, "decline_request" in names), (member.is_lead, member.is_lead),
                             member.handle)
        from bot import staff
        (spec,) = [d for d in staff.tool_defs_for(self.org.staff[CASEY], self.org) if d["name"] == "ask_team"]
        self.assertEqual(spec["input_schema"]["properties"]["team"]["enum"], ["Secretary", "Product"])

    def test_the_receiving_lead_assigns_and_the_request_closes_after_its_members(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("Product팀 답이 왔어요."))
        self.llm.add(TAYLOR, assigns(NORA, "일정 정리"), says("Nora 님에게 맡겼어요."), says("Nora 확인: 1월 11일이에요."))
        self.llm.add(NORA, says("1월 11일 시작이에요."))
        self.ask("@Casey 출시 일정 확인해 줘")
        self.settle()

        self.assertEqual(self.rows(), [(CASEY, "ask", "done"), (TAYLOR, "request", "done"), (NORA, "assign", "done"),
                                       (TAYLOR, "result", "done"), (CASEY, "result", "done")])
        (answer,) = self.in_thread(self.request_thread())
        self.assertEqual(answer, (TAYLOR_AS, "Nora 확인: 1월 11일이에요."))   # the reply holds the content: alone
        last = everything(self.llm.of(TAYLOR)[-1])
        self.assertIn("출시 일정을 알려 주세요", last)     # the result turn still has the request
        given = "\n".join(said_in(self.llm.of(CASEY)[-1]))
        self.assertIn("Nora 확인: 1월 11일이에요.", given)
        self.assertNotIn("Nora 님에게 맡겼어요.", given)    # one answer: the last reply
        self.assertEqual(len(self.llm.of(CASEY)), 3)

    def test_no_ask_team_while_working_on_a_request(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("끝이에요."))
        self.llm.add(TAYLOR, asks("Marketing", id_="q2"), assigns(NORA), says("맡겼어요."),
                     asks("Secretary", id_="q3"), says("끝났어요."))
        self.llm.add(NORA, says("초안"))
        self.ask("@Casey 확인해 줘")
        self.settle()
        for call in (1, 4):     # in the request turn, and in its result turn
            out, is_error = result_of(self.llm.of(TAYLOR)[call])
            self.assertTrue(is_error)
            self.assertIn("decline_request", out)
        self.assertEqual(len(self.leads_posts("→")), 1)
        self.assertEqual([r[:2] for r in self.rows()][-1], (CASEY, "result"))

    def test_a_declined_request_is_not_asked_again(self):
        self.llm.add(CASEY, asks(), says("물었어요."), asks(id_="q2"), asks(kind="결정 필요", id_="q3"),
                     says("sponsor에게 물었어요."))
        self.llm.add(TAYLOR, declines(), says("미안해요, 이번 주는 어려워요."))
        self.ask("@Casey 확인해 줘")
        self.settle()
        given = "\n".join(said_in(self.llm.of(CASEY)[2]))
        for part in ("상태: 거절", "이번 주는 여력이 없어요", "다시 요청하지 말고"):
            self.assertIn(part, given)
        out, is_error = result_of(self.llm.of(CASEY)[3])
        self.assertTrue(is_error)
        self.assertIn("do not ask", out)
        self.assertFalse(result_of(self.llm.of(CASEY)[4])[1])    # the sponsor may still be asked
        self.assertEqual([r[:2] for r in self.rows()].count((TAYLOR, "request")), 1)
        (answer,) = self.in_thread(self.thread_named("· 요청"))
        self.assertIn("거절", answer[1])
        self.assertIn("이번 주는 여력이 없어요", answer[1])

        self.llm.add(CASEY, asks(id_="q4"), says("못 물어요."))
        self.say_in_the_job("그래도 다시 물어봐 줘")
        out, is_error = result_of(self.llm.of(CASEY)[-1])      # 거절 stays final, also after a person writes
        self.assertTrue(is_error)
        self.assertIn("declined", out)
        self.assertEqual([r[:2] for r in self.rows()].count((TAYLOR, "request")), 1)

    def test_a_request_that_needs_input_is_asked_again_only_after_a_person_writes(self):
        self.llm.add(CASEY, asks(), says("물었어요."), asks(id_="q2"), says("기간을 알려 주세요."))
        self.llm.add(TAYLOR, declines("입력 필요", "어느 제품인지 필요해요"), says("어느 제품인가요?"))
        self.ask("@Casey 확인해 줘")
        self.settle()
        self.assertIn("상태: 입력 필요", "\n".join(said_in(self.llm.of(CASEY)[2])))
        out, is_error = result_of(self.llm.of(CASEY)[3])
        self.assertTrue(is_error)
        self.assertIn("after the person writes", out)
        self.assertEqual([r[:2] for r in self.rows()].count((TAYLOR, "request")), 1)

        self.llm.add(CASEY, asks(id_="q3", request="태블릿 앱이에요"), says("다시 물었어요."), says("답이 왔어요."))
        self.llm.add(TAYLOR, says("1월 11일이에요."))
        self.say_in_the_job("태블릿 앱이에요")
        self.assertEqual([r[:2] for r in self.rows()].count((TAYLOR, "request")), 2)
        self.assertIn("1월 11일이에요.", "\n".join(said_in(self.llm.of(CASEY)[-1])))

    def test_an_answer_given_while_another_team_still_works_counts(self):
        """The asking lead hears of `입력 필요` only when every team it asked has answered; the person sees it at once."""
        held = threading.Event()
        self.llm.add(CASEY, asks(), asks(team="Secretary", id_="q2"), says("물었어요."), asks(id_="q3"),
                     says("다시 물었어요."))
        self.llm.add(TAYLOR, declines("입력 필요", "어느 제품인지 필요해요"), says("어느 제품인가요?"), says("1월 11일이에요."))
        self.llm.add("@sec-lead", held, says("확인했어요."))
        self.ask("@Casey 확인해 줘")
        self.wait_for(lambda: any("입력 필요:" in c for _, _, c in self.posts()))
        thread = self.rows("conversation")[0][0]
        self.send(fd.message(D_MINJI, "태블릿 앱이에요", channel=thread, guild=True, thread_of=LEADS))
        self.wait_for(lambda: len(self.llm.of(CASEY)) >= 5)
        held.set()
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[4])
        self.assertFalse(is_error, out)

    def wait_for(self, done) -> None:
        end = time.monotonic() + 8
        while not done():
            self.assertLess(time.monotonic(), end, "it did not happen")
            time.sleep(0.02)

    def test_decline_outside_a_request_is_refused(self):
        self.llm.add(CASEY, declines(), says("네."))
        self.ask("@Casey 확인해 줘")
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[1])
        self.assertTrue(is_error)
        self.assertIn("not working on", out)

    def test_a_message_does_not_answer_what_its_own_turn_asks(self):
        dispatcher = self.bot.secretary.team.dispatcher
        submit = dispatcher.submit

        def fast_worker(turn):   # the turn asks the person something before `submit` returns
            submit(turn)
            self.collab.person_asked(turn.job, "sponsor", "@minji")

        self.llm.add(CASEY, says("네."))
        with mock.patch.object(dispatcher, "submit", fast_worker):
            self.ask("@Casey 광고비는 누가 내는지 정해 줘")
        self.settle()
        with self.collab._db() as db:
            self.assertEqual(db.execute("SELECT answered_at FROM person_asks").fetchall(), [("",)])

    def test_fyi_and_needs_decision_start_no_turn(self):
        self.llm.add(CASEY, asks(kind="알림", request="금요일에 블로그를 올려요"), says("알렸어요."),
                     asks(kind="결정 필요", request="광고비를 어느 팀이 내나요?", outcome="한 팀으로 정하기"),
                     says("sponsor에게 물었어요."), asks(kind="결정 필요", id_="q9"), says("기다릴게요."))
        self.ask("@Casey Product팀에 알려 줘")
        self.settle()
        self.ask("@Casey 광고비는 누가 내는지 정해 줘")
        self.settle()
        self.assertEqual([r[0] for r in self.rows()], [CASEY, CASEY])
        self.assertEqual(self.llm.of(TAYLOR), [])
        (fyi,) = [p for p in self.client.webhook_sends if p.id in self.leads_posts("· 알림")]
        for part in ("Marketing → Product", "금요일에 블로그를 올려요"):
            self.assertIn(part, fyi.content)
        (question,) = [p for p in self.client.webhook_sends if p.id in self.leads_posts("· 결정 필요")]
        for part in (f"<@{D_MINJI}>", "Marketing", "Product", "광고비를 어느 팀이 내나요?"):
            self.assertIn(part, question.content)

        self.ask("@Casey 다시 물어봐 줘")
        self.settle()
        self.assertFalse(result_of(self.llm.of(CASEY)[5])[1])   # another job: may ask
        with self.collab._db() as db:   # what team_report counts
            self.assertEqual(db.execute("SELECT from_team, to_team, kind FROM team_asks ORDER BY id").fetchall(),
                             [("Marketing", "Product", k) for k in ("알림", "결정 필요", "결정 필요")])
            self.assertEqual(db.execute("SELECT kind, person, answered_at FROM person_asks").fetchall(),
                             [("sponsor", "@minji", "")] * 2)

    def test_the_sponsor_is_asked_once_in_a_job(self):
        self.llm.add(CASEY, asks(kind="결정 필요"), asks(kind="결정 필요", outcome="다시", id_="q2"), says("물었어요."))
        self.ask("@Casey 정해 줘")
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[2])
        self.assertTrue(is_error)
        self.assertIn("already", out)
        self.assertEqual(len(self.leads_posts("· 결정 필요")), 1)

    def test_a_person_in_the_request_thread_reaches_the_asking_lead(self):
        self.llm.add(CASEY, asks(kind="결정 필요", request="광고비를 어느 팀이 내나요?"), says("물었어요."), says("네."))
        msg = self.ask("@Casey 광고비 정해 줘")
        self.settle()
        room = self.thread_named("· 결정 필요")
        answer = fd.message(D_MINJI, "Product팀이 내요", channel=str(room), guild=True, thread_of=LEADS)
        self.assertEqual(self.send(answer), "team")
        self.settle()
        self.assertEqual(self.rows("staff, conversation, job")[-1], (CASEY, str(room), self.thread_of(msg)))
        self.assertIn("광고비 정해 줘", everything(self.llm.of(CASEY)[-1]))

    def test_an_off_team_is_refused_with_the_reason(self):
        self.llm.add(CASEY, asks("Dev"), asks("Marketing", id_="q2"), says("못 물었어요."),
                     asks("없는팀", id_="q3"), says("못 물었어요."))
        self.ask("@Casey 확인해 줘")
        self.settle()
        self.ask("@Casey 다시 확인해 줘")
        self.settle()
        off, is_error = result_of(self.llm.of(CASEY)[1])
        self.assertTrue(is_error)
        for part in ("Dev", "active = false", "aljal.toml"):
            self.assertIn(part, off)
        self.assertIn("assign", result_of(self.llm.of(CASEY)[2])[0])
        self.assertIn("Product", result_of(self.llm.of(CASEY)[4])[0])
        self.assertEqual([r[0] for r in self.rows()], [CASEY, CASEY])
        self.assertEqual(self.leads_posts("→"), [])

    def test_a_second_request_to_a_busy_team_is_refused(self):
        self.llm.add(CASEY, asks(), asks(outcome="하나 더", id_="q2"), says("물었어요."))
        self.ask("@Casey 확인해 줘")
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[2])
        self.assertTrue(is_error)
        self.assertIn("already", out)
        self.assertEqual(len(self.llm.of(TAYLOR)), 1)

    def test_two_failed_requests_stop_a_third(self):
        self.llm.add(CASEY, asks(outcome="1"), says("물었어요."), asks(outcome="2", id_="q2"), says("다시 물었어요."),
                     asks(outcome="3", id_="q3"), says("그만할게요."))
        self.llm.add(TAYLOR, RuntimeError("boom"), RuntimeError("boom"))
        with self.assertLogs("bot.staff_runner", "ERROR"):
            self.ask("@Casey 확인해 줘")
            self.settle()
        self.assertIn("상태: 실패", "\n".join(said_in(self.llm.of(CASEY)[2])))
        out, is_error = result_of(self.llm.of(CASEY)[-1])
        self.assertTrue(is_error)
        self.assertIn("did not finish", out)
        self.assertEqual([r[0] for r in self.rows()].count(TAYLOR), 2)

    def test_the_other_team_never_sees_notes_through_a_request_or_answer(self):
        self.note("Marketing", MKT_NOTE)
        self.note("Product", PRODUCT_NOTE)
        self.llm.add(CASEY, asks(request=f"블로그에 쓸 일정\n참고: {MKT_NOTE}", outcome=f"일정 3줄\n({MKT_NOTE})"),
                     says("물었어요."), says("답이 왔어요."))
        self.llm.add(TAYLOR, calls("search", {"query": "견적"}, "s1"), declines("입력 필요", PRODUCT_NOTE),
                     says(f"1월 11일이에요.\n- {PRODUCT_NOTE} (@mkt-lead, 2026-12-20)"))
        self.ask("@Casey 확인해 줘")
        self.settle()
        mine, theirs = (self.org.staff[h].role.text.splitlines() for h in (CASEY, NORA))
        role = next(line for line in theirs if len(line) > 20 and line not in mine)
        for call in self.llm.of(CASEY):
            self.assertNotIn(PRODUCT_NOTE, everything(call))
            self.assertNotIn(role, everything(call))
        for call in self.llm.of(TAYLOR):
            self.assertNotIn(MKT_NOTE, everything(call))
        self.assertIn(PRODUCT_NOTE, everything(self.llm.of(TAYLOR)[0]))
        in_leads = [p.content for p in self.client.webhook_sends if p.webhook.channel == int(LEADS)]
        self.assertFalse([c for c in in_leads if PRODUCT_NOTE in c or MKT_NOTE in c], in_leads)
        self.assertIn("1월 11일이에요.", "\n".join(said_in(self.llm.of(CASEY)[-1])))

    def test_forward_removes_team_note_lines(self):
        self.note("Marketing", MKT_NOTE)
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), calls("forward", {"member": MIKA}, "f1"), says("옮겼어요."))
        self.llm.add(MIKA, says(f"초안이에요.\n{MKT_NOTE}"))
        msg = self.ask("@Casey 소개 글 부탁해요")
        self.settle()
        (posted,) = [c for who, c in self.in_thread(self.thread_of(msg)) if who.startswith("Mika")]
        self.assertIn("초안이에요.", posted)
        self.assertNotIn(MKT_NOTE, posted)

    @in_threads
    def test_another_team_called_into_a_thread_does_not_hear_note_lines(self):
        self.note("Marketing", MKT_NOTE)
        self.llm.add(CASEY, says(f"확인했어요.\n{MKT_NOTE}"))
        msg = self.ask("@Casey 견적 확인해 줘")
        self.settle()
        self.assertEqual(self.send(fd.message(D_MINJI, "@Taylor 너도 봐 줘", channel=self.thread_of(msg), guild=True,
                                              thread_of=LEADS)), "team")
        self.settle()
        heard = everything(self.llm.of(TAYLOR)[0])
        self.assertIn("확인했어요.", heard)
        self.assertNotIn(MKT_NOTE, heard)

    def test_the_deadline_of_a_request_carries_no_note_line(self):
        self.note("Marketing", MKT_NOTE)
        self.llm.add(CASEY, asks(due=f"2026-12-31\n{MKT_NOTE}"), says("물었어요."), says("끝"))
        self.llm.add(TAYLOR, says("답이에요"))
        self.ask("@Casey 확인해 줘")
        self.settle()
        heard = everything(self.llm.of(TAYLOR)[0])
        self.assertIn("2026-12-31", heard)
        self.assertNotIn(MKT_NOTE, heard)
        self.assertNotIn(MKT_NOTE, "\n".join(c for _, _, c in self.posts()))

    def test_request_turns_count_in_the_receiving_teams_budget(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("끝"))
        self.llm.add(TAYLOR, says("답이에요", usage(inp=1_000_000)))
        msg = self.ask("@Casey 확인해 줘")
        self.settle()
        self.assertEqual(self.rows("team, kind")[1], ("Product", "request"))
        tz = self.bot.secretary.config().tz
        import datetime as dt
        today = dt.datetime.now(tz).date()
        cost = self.turns_of(TAYLOR)[0].cost_usd
        self.assertGreater(cost, 1.0)
        self.assertEqual(self.queue.spent_today("Product", today, tz), cost)
        self.assertLess(self.queue.spent_today("Marketing", today, tz), cost)
        self.assertGreaterEqual(self.queue.spent_in(self.thread_of(msg)), cost)

    def test_a_request_runs_under_the_person_who_asked(self):
        approval = {"type": "approval", "title": "광고비", "owner": "@minji", "date": "2026-12-07",
                    "fields": {"status": "requested", "amount": 400000, "payment_method": "corp_card",
                               "vendor": "하늘전자"}, "body": "## 목적\n\n광고\n\n## 품목\n\n없음\n\n## 첨부\n\n- 없음\n"}
        self.llm.add(CASEY, asks(), says("물었어요."), says("끝"))
        self.llm.add(TAYLOR, calls("create_record", approval), says("못 올렸어요."))
        self.ask("@Casey 광고비 품의 부탁해", user=D_JUN)
        self.settle()
        turn = self.turns_of(TAYLOR)[0]
        self.assertEqual((turn.source, turn.requester, turn.requester_user), ("staff", "@jun", D_JUN))
        self.assertTrue(result_of(self.llm.of(TAYLOR)[1])[1])    # a staff turn makes a draft approval only
        self.assertIn("ask_team", tools_of(self.llm.of(TAYLOR)[0]))

    def test_the_job_thread_of_another_team_is_not_the_receiving_teams_work_thread(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("끝"))
        msg = fd.message(D_MINJI, "@Casey 일정 확인해 줘", channel=PRODUCT_CHANNEL, guild=True)
        self.assertEqual(self.send(msg), "team")
        self.settle()
        conversations = self.rows("staff, conversation")
        self.assertNotEqual(conversations[0][1], conversations[1][1])


    # ------------------------------------------------------------------ review, round 1

    def test_the_asked_leads_three_failures_go_to_the_asker_without_pausing_the_job(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("Product팀이 못 끝냈어요."))
        self.llm.add(TAYLOR, *[calls("read_file", {"path": f"records/none{n}.md"}, f"r{n}") for n in range(3)])
        msg = self.ask("@Casey 확인해 줘")
        self.settle()
        self.assertEqual(self.rows(), [(CASEY, "ask", "done"), (TAYLOR, "request", "failed"),
                                       (CASEY, "result", "done")])
        self.assertEqual(self.queue.paused(self.thread_of(msg)), "")
        self.assertNotIn("연속 3번 실패", "".join(self.notices()))
        given = "\n".join(said_in(self.llm.of(CASEY)[-1]))
        for part in ("상태: 실패", "도구가 연속 세 번 실패해서"):
            self.assertIn(part, given)
        self.assertEqual(self.queue.failures(TAYLOR), 0)    # the next turn is not cut at its first failed call

    def test_three_failures_while_collecting_for_a_request_do_not_pause_the_job(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("Product팀이 못 끝냈어요."))
        self.llm.add(TAYLOR, assigns(NORA), says("맡겼어요."),
                     *[calls("read_file", {"path": f"records/none{n}.md"}, f"r{n}") for n in range(3)])
        msg = self.ask("@Casey 확인해 줘")
        self.settle()
        self.assertEqual(self.rows()[-2:], [(TAYLOR, "result", "failed"), (CASEY, "result", "done")])
        self.assertEqual(self.queue.paused(self.thread_of(msg)), "")
        self.assertNotIn("연속 3번 실패", "".join(self.notices()))

    def test_the_asker_gets_what_the_members_answered_when_the_lead_only_points_at_it(self):
        self.note("Product", PRODUCT_NOTE)
        self.llm.add(CASEY, asks(), says("물었어요."), says("답이 왔어요."))
        self.llm.add(TAYLOR, assigns(NORA), says("맡겼어요."), calls("forward", {"member": NORA}, "f1"),
                     says("위에 있어요."))
        self.llm.add(NORA, says(f"화면은 3개예요.\n{PRODUCT_NOTE}"))
        self.ask("@Casey 화면 확인해 줘")
        self.settle()
        collecting = "\n".join(said_in(self.llm.of(TAYLOR)[2]))
        for part in ("이 답이 그 팀이 받는 답 전부", "내용"):
            self.assertIn(part, collecting)
        self.assertNotIn("맡긴 사람에게 알려 주세요", collecting)
        out, is_error = result_of(self.llm.of(TAYLOR)[3])
        self.assertTrue(is_error)
        self.assertIn("cannot see this thread", out)
        self.assertNotIn("a line or two", out)
        (answer,) = self.in_thread(self.request_thread())
        given = "\n".join(said_in(self.llm.of(CASEY)[-1]))
        for text_ in (answer[1], given):
            self.assertIn("화면은 3개예요.", text_)
            self.assertNotIn(PRODUCT_NOTE, text_)

    def test_a_member_answer_the_lead_copied_is_not_attached_again(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("답이 왔어요."))
        self.llm.add(TAYLOR, assigns(NORA), says("맡겼어요."), says("확인했어요.\n- 화면은 3개예요.\n- 1월에 나와요."))
        self.llm.add(NORA, says("화면은 3개예요.\n1월에 나와요."))
        self.ask("@Casey 화면 확인해 줘")
        self.settle()
        (answer,) = self.in_thread(self.request_thread())
        self.assertEqual(answer[1], "확인했어요.\n- 화면은 3개예요.\n- 1월에 나와요.")

    def answer_after(self, *lead, member=NORA, answers=("네",)) -> str:
        """The answer posted for a request the asked lead handed to `member`: the lead's answers in order."""
        self.llm.add(CASEY, asks(), says("물었어요."), says("답이 왔어요."))
        self.llm.add(TAYLOR, *lead)
        self.llm.add(member, *answers)
        self.ask("@Casey 확인해 줘")
        self.settle()
        (answer,) = self.in_thread(self.request_thread())
        return answer[1]

    def test_a_paraphrase_of_similar_length_is_sent_alone(self):
        answer = self.answer_after(assigns(NORA), says("맡겼어요."), says("시작일은 1월 11일이에요."),
                                   answers=(says("1월 11일에 시작해요."),))
        self.assertEqual(answer, "시작일은 1월 11일이에요.")

    def test_after_a_re_assign_only_the_newer_answer_is_appended(self):
        old, new = "예전 확인으로는 3월 2일 시작이라고 해요.", "다시 확인해 보니 1월 11일에 시작해요."
        answer = self.answer_after(assigns(NORA), says("맡겼어요."), assigns(NORA, "다시 확인", id_="a2"),
                                   says("다시 맡겼어요."), says("위에 있어요."), answers=(says(old), says(new)))
        self.assertEqual(answer, f"위에 있어요.\n\nNora 답:\n{new}")

    def test_a_members_short_answer_reaches_the_asking_lead_when_its_own_lead_says_nothing(self):
        silent = (reply(stop="end_turn"), usage())
        answer = self.answer_after(assigns(NORA), says("맡겼어요."), silent, answers=(says("1월 11일이에요."),))
        self.assertEqual(answer, "Nora 답:\n1월 11일이에요.")
        given = "\n".join(said_in(self.llm.of(CASEY)[-1]))
        self.assertIn("1월 11일이에요.", given)
        self.assertIn("상태: 완료", given)

    def test_a_request_nobody_answered_reads_as_failed(self):
        self.answer_after((reply(stop="end_turn"), usage()))
        self.assertIn("상태: 실패", "\n".join(said_in(self.llm.of(CASEY)[-1])))

    def web_answer_after(self, said: str) -> str:
        found = (reply(server("server_tool_use"), server("web_search_tool_result"),
                       text("협업툴 출시는 1월에 몰려 있어요.")), usage())
        return self.answer_after(assigns("@research1", "시장 조사", web="예"), says("맡겼어요."), says(said),
                                 member="@research1", answers=(found,))

    def test_a_web_members_copied_answer_is_not_sent_twice(self):
        said = "협업툴 출시는 1월에 몰려 있어요."     # without the `검색어:` line code wrote under it
        self.assertEqual(self.web_answer_after(said), said)

    def test_the_search_queries_line_does_not_make_a_reply_look_short(self):
        self.assertEqual(self.web_answer_after("출시는 1월이 많대요."), "출시는 1월이 많대요.")

    def test_a_web_answer_the_reply_only_points_at_is_appended_with_its_queries(self):
        self.assertEqual(self.web_answer_after("위에 있어요."),
                         "위에 있어요.\n\nVera 답:\n협업툴 출시는 1월에 몰려 있어요.\n\n검색어: `협업툴 시장 규모`")

    def test_a_declined_request_hands_no_words_to_the_named_member(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("거절됐어요."))
        self.llm.add(TAYLOR, declines(), says("이번 주는 어려워요."))
        self.ask("@Casey @Nora 에게 기획서 시켜 줘")
        self.settle()
        self.assertEqual(self.llm.of(NORA), [])
        self.assertEqual([r[:2] for r in self.rows()], [(CASEY, "ask"), (TAYLOR, "request"), (CASEY, "result")])
        (notice,) = [n for n in self.notices() if "전하지 않았어요" in n]
        for part in ("Nora", f"<@{D_MINJI}>"):
            self.assertIn(part, notice)
        self.assertNotIn("넘긴 팀원", "".join(c for who, _, c in self.posts() if who == TAYLOR_AS))
        self.collab.settle()
        self.assertEqual(len([n for n in self.notices() if "전하지 않았어요" in n]), 1)

    def test_a_request_that_is_only_team_note_text_is_refused(self):
        self.note("Marketing", MKT_NOTE)
        self.llm.add(CASEY, asks(request=MKT_NOTE), asks(outcome=f"- {MKT_NOTE}", id_="q2"), says("못 물었어요."))
        self.ask("@Casey 확인해 줘")
        self.settle()
        for call in (1, 2):
            out, is_error = result_of(self.llm.of(CASEY)[call])
            self.assertTrue(is_error)
            self.assertIn("without the team note", out)
        self.assertEqual(self.leads_posts("→"), [])
        self.assertEqual([r[0] for r in self.rows()], [CASEY])


class NamedTogetherTests(RequestBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_co_named_leads_leave_one_line_each(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("끝"))
        msg = self.ask("@Casey @Taylor 랜딩페이지 준비해 줘")
        self.settle()
        thread = int(self.thread_of(msg))
        lines = [(who, c) for who, t, c in self.posts() if t == thread and c.startswith("주관:")]
        self.assertEqual(lines, [(TAYLOR_AS, "주관: Casey(Marketing). Product 몫은 요청이 오면 맡습니다")])
        self.assertEqual([r[:2] for r in self.rows()][:2], [(CASEY, "ask"), (TAYLOR, "request")])
        given = "\n".join(said_in(self.llm.of(CASEY)[0]))
        for part in ("Taylor(Product팀)", "ask_team"):
            self.assertIn(part, given)
        self.assertEqual(said_in(self.llm.of(CASEY)[0])[1], "[@minji · 사람] @Casey @Taylor 랜딩페이지 준비해 줘")

    def test_a_named_member_of_another_team_gets_the_words_through_the_request(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("끝"))
        self.llm.add(TAYLOR, says("확인할게요."), says("Nora가 끝냈어요."))
        self.llm.add(NORA, says("기획서 초안이에요"))
        self.ask("@Casey @Nora 에게 기획서 시켜 줘")
        self.settle()
        self.assertIn("Nora(Product팀)", "\n".join(said_in(self.llm.of(CASEY)[0])))
        self.assertIn("[@minji · 사람] @Casey @Nora 에게 기획서 시켜 줘", said_in(self.llm.of(NORA)[0]))
        self.assertEqual([r[:2] for r in self.rows()],
                         [(CASEY, "ask"), (TAYLOR, "request"), (NORA, "assign"), (TAYLOR, "result"),
                          (CASEY, "result")])
        self.assertNotIn("전하지 않았어요", "".join(c for _, _, c in self.posts()))

    def test_a_named_member_of_another_team_that_was_not_asked_is_said(self):
        self.llm.add(CASEY, says("제가 볼게요."))
        self.ask("@Casey @Nora 에게 기획서 시켜 줘")
        self.settle()
        ((_, _, content),) = self.posts()
        self.assertEqual(content, "제가 볼게요.\n\n(Nora 님은 Product팀이라 아직 전하지 않았어요. @Taylor 님을 불러 주세요.)")

    def test_an_off_team_named_beside_a_lead_gets_a_notice(self):
        self.llm.add(CASEY, says("네."))
        self.ask("@Casey @Alex 배포 스크립트 봐 줘")
        self.settle()
        (notice,) = self.notices()
        for part in ("Alex", "Dev", "꺼져"):
            self.assertIn(part, notice)
        self.assertEqual([r[0] for r in self.rows()], [CASEY])


class ScrubTests(RequestBase):
    def test_note_lines_are_removed_and_the_marks_before_them_stay(self):
        self.build()
        self.note("Marketing", MKT_NOTE)
        scrub = self.collab.scrub
        said = f"확인했어요.\n> - **참고** {MKT_NOTE}.\n[@mkt-lead · Casey] {MKT_NOTE}\n끝"
        self.assertEqual(scrub("Marketing", said).splitlines(),
                         ["확인했어요.", "> - (팀 노트 줄은 뺐어요)", "[@mkt-lead · Casey] (팀 노트 줄은 뺐어요)", "끝"])
        self.assertEqual(scrub("Product", said), said)     # only the sending team's notes
        self.note("Marketing", "비밀")                      # too short to match inside a sentence
        self.assertEqual(scrub("Marketing", "비밀번호는 아니에요\n- 비밀"),
                         "비밀번호는 아니에요\n- (팀 노트 줄은 뺐어요)")

    def test_a_state_db_from_before_gets_the_new_columns(self):
        import contextlib
        import sqlite3

        from bot.collab import ADDED, Collab
        self.stopped()
        path = self.bot.settings.state_db
        with contextlib.closing(sqlite3.connect(path)) as db:
            for column in ADDED:
                db.execute(f"ALTER TABLE handoffs DROP COLUMN {column}")
            db.commit()
        again = Collab(path, queue=self.queue, dispatcher=self.bot.dispatcher, org=self.collab.org,
                       desk=self.bot.secretary.team)
        self.assertEqual(again.of("j", TAYLOR), [])


class MergeTests(RequestBase):
    def test_result_turns_of_different_requests_do_not_merge(self):
        self.stopped()
        base = dict(staff=TAYLOR, team="Product", conversation="c", channel=PRODUCT_CHANNEL, thread="c",
                    source="staff", requester="@minji", requester_user=D_MINJI, kind="result", memory="j", job="j")
        line = [Said(NORA, "staff", "Nora", "x")]
        for i, ref in enumerate(("R1", "R2", "5", "6", "R1")):
            self.queue.enqueue(Turn(id=f"m{i}", inputs=line, ref=ref, **base))
        first = self.queue.claim(set(), {})
        self.assertEqual((first.id, len(first.inputs)), ("m0", 2))
        self.assertEqual(self.queue.claim(set(), {}).id, "m1")
        self.assertEqual(len(self.queue.claim(set(), {}).inputs), 2)     # other results still merge


class RequestRestartTests(RequestBase):
    def asked(self):
        """A lead turn that called `ask_team`, then ended; its request turn queued."""
        self.stopped()
        msg = self.ask("@Casey 확인해 줘")
        turn = self.queue.claim(set(), {})
        self.collab.hand_off(turn, self.org.staff[TAYLOR], kind="request", task="일정", deliver="3줄")
        self.queue.finish(turn.id, "done", 0.01)
        self.collab.settle()
        return msg

    def collecting(self):
        """The asked lead's result turn, running, after a request turn that answered for now."""
        msg = self.asked()
        turn = self.queue.claim(set(), {})
        self.collab.hand_off(turn, self.org.staff[NORA], task="확인", deliver="1줄")
        self.collab.answered(turn, "Nora 님에게 맡겼어요.", [], False)
        self.queue.finish(turn.id, "done", 0.01)
        self.collab.settle()
        member = self.queue.claim(set(), {})
        self.collab.answered(member, "Nora 확인 끝", [], False)
        self.queue.finish(member.id, "done", 0.01)
        self.collab.settle()
        result = self.queue.claim(set(), {})
        self.assertEqual((result.staff, result.kind), (TAYLOR, "result"))
        return msg, result

    def test_the_mark_is_kept_with_a_refusal_whose_turn_dies(self):
        """The asked lead read a file and declined, and the process died before the turn ended: the reason still
        reaches the asking lead as outside text."""
        def run_next() -> None:
            self.collab.settle()
            self.collab.dispatcher.run(self.queue.claim(set(), {}))

        (self.root / "drafts").mkdir(exist_ok=True)
        (self.root / "drafts" / "q.md").write_text("납기는 2주\n", encoding="utf-8")
        self.stopped()
        self.llm.add(CASEY, asks(), says("물었어요."))
        self.llm.add(TAYLOR, calls("read_file", {"path": "drafts/q.md"}, "r1"), declines(reason="납기가 2주라서요"),
                     Crash())
        self.ask("@Casey 확인해 줘")
        run_next()
        with self.assertRaises(Crash):
            run_next()
        self.llm.add(CASEY, says("끝"))
        with self.assertLogs("bot.dispatcher", "INFO"):
            self.build()
            self.settle()
        (result,) = [t for t in self.turns_of(CASEY) if t.kind == "result"]
        self.assertIn("납기가 2주라서요", "\n".join(said_in(self.llm.of(CASEY)[-1])))
        self.assertTrue(self.collab.outside_reads.seen(CASEY, result.history))

    def test_a_result_turn_that_dies_without_a_reply_does_not_send_the_interim_answer(self):
        _, result = self.collecting()
        self.queue.finish(result.id, "failed", 0.01)
        self.build()
        self.settle()
        given = "\n".join(said_in(self.llm.of(CASEY)[0]))
        self.assertNotIn("맡겼어요", given)
        for part in ("상태: 실패", "일하다 실패해서 답이 없어요.", "Nora 확인 끝"):
            self.assertIn(part, given)

    def test_the_answer_of_a_team_turned_off_before_it_closes_is_still_scrubbed(self):
        self.note("Product", PRODUCT_NOTE)
        self.asked()
        turn = self.queue.claim(set(), {})
        self.collab.answered(turn, f"1월 11일이에요.\n{PRODUCT_NOTE}", [], False)
        self.queue.finish(turn.id, "done", 0.01)
        (self.root / "aljal.toml").write_text(TEAMS, encoding="utf-8")      # Product off
        self.build()
        self.settle()
        self.assertNotIn("Product", self.org.teams)
        given = "\n".join(said_in(self.llm.of(CASEY)[0]))
        self.assertIn("1월 11일이에요.", given)
        self.assertIn("요청한 팀: Product", given)
        self.assertNotIn(PRODUCT_NOTE, given)

    @in_threads
    def test_a_line_of_a_team_turned_off_since_is_heard_without_its_notes(self):
        self.note("Product", PRODUCT_NOTE)
        self.build()
        self.llm.add(TAYLOR, says(f"1월 11일이에요.\n{PRODUCT_NOTE}"))
        msg = self.ask("@Taylor 출시일 알려 줘")
        self.settle()
        (self.root / "aljal.toml").write_text(TEAMS, encoding="utf-8")      # Product off
        self.build()
        self.assertNotIn("Product", self.org.teams)
        self.llm.add(CASEY, says("봤어요."))
        self.send(fd.message(D_MINJI, "@Casey 이어서 봐 줘", channel=self.thread_of(msg), guild=True, thread_of=LEADS))
        self.settle()
        heard = everything(self.llm.of(CASEY)[0])
        self.assertIn("1월 11일이에요.", heard)
        self.assertNotIn(PRODUCT_NOTE, heard)

    def test_restart_with_an_open_request_closes_it_once(self):
        self.asked()
        turn = self.queue.claim(set(), {})
        self.assertEqual((turn.staff, turn.kind), (TAYLOR, "request"))
        self.collab.answered(turn, "1월 11일", [], False)
        self.queue.finish(turn.id, "done", 0.01)        # the process dies before settle
        self.build()
        self.settle()
        self.build()
        self.settle()
        self.collab.settle()
        self.assertEqual(self.rows(), [(CASEY, "ask", "done"), (TAYLOR, "request", "done"), (CASEY, "result", "done")])
        self.assertEqual([c for who, _, c in self.posts() if who == TAYLOR_AS and not c.startswith("팀 작업:")],
                         ["1월 11일"])
        self.assertIn("1월 11일", "\n".join(said_in(self.llm.of(CASEY)[0])))
        self.assertEqual(self.llm.of(TAYLOR), [])

    @in_threads
    def test_a_request_turn_faster_than_settle_keeps_its_answer_and_decline(self):
        self.stopped()
        msg = self.ask("@Casey 확인해 줘")
        turn = self.queue.claim(set(), {})
        self.collab.hand_off(turn, self.org.staff[TAYLOR], kind="request", task="일정", deliver="3줄")
        self.queue.finish(turn.id, "done", 0.01)
        submit = self.bot.dispatcher.submit

        def at_once(queued):     # a worker runs the turn before settle has marked the request running
            tid = submit(queued)
            if queued.kind == "request":
                running = self.queue.claim(set(), {})
                self.collab.declined(self.collab.request_of(running), "거절", "바빠요")
                self.collab.answered(running, "못 해요", [], False)
                self.queue.finish(running.id, "done", 0.01)
            return tid
        with mock.patch.object(self.bot.dispatcher, "submit", at_once):
            self.collab.settle()
        self.collab.settle()
        (request,) = self.collab.of(self.thread_of(msg), TAYLOR)
        self.assertEqual((request.state, request.outcome, request.answer), ("delivered", "거절", "못 해요"))

    def test_a_request_turn_cut_off_after_a_tool_closes_as_not_done(self):
        self.asked()
        turn = self.queue.claim(set(), {})
        self.queue.mark_side_effect(turn.id)
        with self.assertLogs("bot.dispatcher", "INFO"):
            self.build()
            self.settle()
        self.assertEqual([r[1:] for r in self.rows()][-2:], [("request", "interrupted"), ("result", "done")])
        given = "\n".join(said_in(self.llm.of(CASEY)[0]))
        self.assertIn("상태: 실패", given)
        self.assertIn("끊겨서", given)


@mock.patch("bot.collab.POST_RETRY_WAIT", 0)
class UnwritableChannelTests(RequestBase):
    """A team channel the bot cannot post to (a wrong id, a missing permission): the hand-off ends and says so."""

    def setUp(self):
        super().setUp()
        self.build()

    def refusing(self, channel: str, times: int = 1000, error=None) -> list:
        """Posts to `channel` raise `error` (NotFound) for the first `times` tries; the list gets one entry per try."""
        post, tries = self.messenger.post_as, []

        def post_as(where, *args, **kwargs):
            if str(where) == channel:
                tries.append(where)
                if len(tries) <= times:
                    raise error or fd.NotFound(None, "Unknown Channel")
            return post(where, *args, **kwargs)
        patcher = mock.patch.object(self.messenger, "post_as", post_as)
        patcher.start()
        self.addCleanup(patcher.stop)
        return tries

    def handoffs(self) -> list[tuple]:
        return [(h.state, h.outcome) for h in self.collab._where("1 = 1")]

    def test_a_request_to_a_team_whose_channel_cannot_be_written_comes_back_as_failed(self):
        tries = self.refusing(PRODUCT_CHANNEL)
        self.llm.add(CASEY, asks(), says("Product팀에 물었어요."), says("Product팀 채널에 글을 쓸 수 없대요."))
        with self.assertLogs("bot.collab", "WARNING"):
            self.ask("@Casey 출시 일정 확인해 줘")
            self.settle()
        self.assertEqual(self.rows(), [(CASEY, "ask", "done"), (CASEY, "result", "done")])
        self.assertEqual(self.handoffs(), [("delivered", "실패")])
        given = "\n".join(said_in(self.llm.of(CASEY)[-1]))
        for part in ("상태: 실패", "채널 ID", "권한"):
            self.assertIn(part, given)
        self.collab.settle()
        self.collab.settle()
        self.assertEqual((len(tries), len(self.rows())), (1, 2))     # a wrong id is not asked twice

    def test_a_post_that_loses_the_connection_once_is_tried_again(self):
        self.refusing(PRODUCT_CHANNEL, times=1, error=ConnectionResetError())
        self.llm.add(CASEY, asks(), says("물었어요."), says("답이 왔어요."))
        self.llm.add(TAYLOR, says("1월 11일이에요."))
        with self.assertLogs("bot.collab", "WARNING"):
            self.ask("@Casey 확인해 줘")
            self.settle()
        self.assertEqual([r[:2] for r in self.rows()], [(CASEY, "ask"), (TAYLOR, "request"), (CASEY, "result")])
        self.assertEqual(self.handoffs(), [("delivered", "완료")])

    def test_only_a_lost_connection_is_tried_again(self):
        """`retried` runs under the settle lock: a send that timed out has waited SEND_TIMEOUT already."""
        def tries(error) -> int:
            made = []

            def post():
                made.append(1)
                raise error
            with self.assertRaises(type(error)):
                collab.retried(post)
            return len(made)

        for error in (fd.NotFound(None, "Unknown Channel"), fd.Forbidden(None, "Missing Permissions"),
                      fd.HTTPException(None, "server error"), TimeoutError(), aiohttp.ServerTimeoutError(),
                      RuntimeError("the Discord client is not connected yet")):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(tries(error), 1)
        for error in (ConnectionResetError(), aiohttp.ClientConnectionError(), aiohttp.ServerDisconnectedError()):
            with self.subTest(error=type(error).__name__), self.assertLogs("bot.collab", "WARNING"):
                self.assertEqual(tries(error), 3)

    def test_an_assignment_that_cannot_be_started_is_failed_too(self):
        self.refusing(MKT_CHANNEL)
        self.llm.add(CASEY, says("."), says("못 넘겼어요."))
        with mock.patch.object(self.collab, "settle"):      # the lead's turn ends, nothing follows yet
            self.ask("@Casey 소개 글 부탁해요")
            self.assertTrue(self.bot.dispatcher.wait_idle(10))
        turn = self.queue.get(self.rows("id")[0][0])
        self.collab.hand_off(turn, self.org.staff[MIKA], task="초안", deliver="글")
        with self.assertLogs("bot.collab", "WARNING"):
            self.collab.settle()
            self.settle()
        self.assertEqual(self.handoffs(), [("delivered", "failed")])
        self.assertIn("채널 ID", "\n".join(said_in(self.llm.of(CASEY)[-1])))


if __name__ == "__main__":
    unittest.main()
