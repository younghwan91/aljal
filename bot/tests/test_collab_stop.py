"""A person's stop word (`멈춰`) typed in a job's thread: [멈춤] of a cap card, without the card, by code alone
(bot/team_flow.py, `Collab.stop`).

The same company and fakes as test_collab_report.
"""
import sqlite3
import contextlib
import threading
import time
import unittest
from unittest import mock

from bot import dispatcher
from bot.collab import ENDED_BY_PERSON
from bot.discussion import MAX_DISCUSS_ROUNDS
from bot.dispatcher import Turn
from bot.team_flow import NOTHING_TO_STOP, OWNERS_ONLY, STILL_RUNNING, STOP_WHERE, STOPPED
from bot.tests import fake_discord as fd
from bot.tests.fakes import D_MINJI, D_SEO
from bot.tests.test_collab_assign import CASEY, CASEY_AS, MIKA, MIKA_AS, TAYLOR, assigns, says
from bot.tests.test_collab_report import ReportBase, reports
from bot.tests.test_collab_requests import asks
from bot.tests.test_projects import ASK, checks
from bot.tests.test_team_mode import LEADS, MKT_CHANNEL, in_threads

GOT_IT = "맡겼어요."


class StopBase(ReportBase):
    def setUp(self):
        super().setUp()
        self.started, self.release = threading.Event(), threading.Event()
        self.addCleanup(self.release.set)   # a failed test must not leave a worker waiting
        self.build()

    def hold(self, answer):
        """An answer the model gives only once `release` is set: its turn runs meanwhile."""
        def held(kw):
            self.started.set()
            self.llm._lock.release()   # Staffed calls this under its lock, which other members' answers need
            try:
                self.release.wait(10)
            finally:
                self.llm._lock.acquire()
            return answer
        return held

    def running(self) -> None:
        self.assertTrue(self.started.wait(10))

    def type_in(self, thread, text_: str = "멈춰", user=D_MINJI, parent=LEADS) -> str:
        """The person writes in a thread; what the bot says to it, "" when nothing."""
        msg = fd.message(user, text_, channel=thread, guild=True, thread_of=parent)
        self.assertEqual(self.send(msg), "team")
        return "\n".join(self.answers(msg))

    def answers(self, msg) -> list[str]:
        return [m.content for m in self.client.sent
                if m.reference is not None and m.reference.message_id == msg.id]

    def go(self) -> None:
        self.release.set()
        self.settle()

    def handoffs(self, job) -> list[tuple]:
        return [(h.to_staff, h.state, h.outcome) for h in self.collab._where("job = ?", (job,))]


class WordTests(StopBase):
    @in_threads
    def test_the_stop_word_with_a_screenshot_stops_the_job(self):
        self.llm.add(CASEY, assigns(MIKA), self.hold(says(GOT_IT)))
        job = self.job(self.ask(ASK))
        self.running()
        msg = fd.message(D_MINJI, "멈춰", channel=job, guild=True, thread_of=LEADS,
                         attachments=[fd.attachment("r.png", "image/png")])
        self.assertEqual(self.send(msg), "team")
        self.assertIn(STOPPED, "\n".join(self.answers(msg)))
        self.go()
        self.assertEqual(self.llm.of(MIKA), [])
        self.assertEqual(self.bot.secretary.l1.runs, [])

    def test_only_a_whole_message_that_is_a_stop_word_counts(self):
        desk = self.bot.secretary.team
        for text_ in ("멈춰", "멈춰줘", "멈춰 줘", "멈춤", "멈춰!", "멈춰 줘...", "멈춰 주세요", " 멈춤. ", "@Casey 멈춰",
                      "@Casey 님, 멈춰 줘!", "@mkt-lead: 멈춤", "@Casey @Taylor 멈춰"):
            self.assertTrue(desk.stop_word(text_), text_)
        for text_ in ("라인이 멈춰 있어요", "멈춰 있어", "멈춰 주세요 라는 문구를 써 줘", "@Casey 라인이 멈춰", "멈춰라인",
                      "@minji 멈춰", "@Casey", "<@100000000000000001> 멈춰", "멈춰\n그리고 다시 해 줘", "그만", ""):
            self.assertFalse(desk.stop_word(text_), text_)

    @in_threads
    def test_a_sentence_holding_the_word_is_ordinary_work(self):
        self.llm.add(CASEY, says("네."), says("확인할게요."))
        msg = self.ask(ASK)
        self.settle()
        self.assertEqual(self.type_in(self.job(msg), "라인이 멈춰 있어요"), "")
        self.settle()
        self.assertEqual(self.rows(), [(CASEY, "ask", "done")] * 2)


class ThreadTests(StopBase):
    @in_threads
    def test_a_running_answer_arrives_and_nothing_follows_it(self):
        self.llm.add(CASEY, self.hold(assigns(MIKA)), says("Mika 님께 맡길게요."))
        msg = self.ask(ASK)
        self.running()
        job = self.job(msg)
        self.type_in(job, "표지도 만들어 주세요")   # waits behind the running turn
        calls_before = self.llm_calls()
        said = self.type_in(job, "멈춰")
        self.assertEqual(said, STOPPED + STILL_RUNNING)
        self.assertEqual(self.llm_calls(), calls_before)
        self.go()
        self.assertEqual(self.rows(), [(CASEY, "ask", "done"), (CASEY, "ask", "refused_cap")])
        self.assertEqual(self.handoffs(job), [])
        self.assertIn("stopped", self.refusals()[0])
        self.assertIn((CASEY_AS, "Mika 님께 맡길게요."), [(w, c) for w, _, c in self.posts()])
        self.assertEqual(self.llm.of(MIKA), [])

        self.llm.add(CASEY, assigns(MIKA), says(GOT_IT))   # the next message is new work
        self.type_in(job, "소개 글을 다시 맡길게요")
        self.settle()
        self.assertEqual(len(self.llm.of(MIKA)), 1)

    def test_a_running_member_answers_and_the_lead_gets_no_result(self):
        self.llm.add(CASEY, assigns(MIKA), says(GOT_IT))
        self.llm.add(MIKA, self.hold(says("초안이에요.")))
        msg = self.ask(ASK)
        self.running()
        job = self.job(msg)
        self.assertIn(STOPPED, self.type_in(job))
        self.go()
        self.resettle()
        self.assertEqual(self.rows(), [(CASEY, "ask", "done"), (MIKA, "assign", "done")])
        self.assertIn((MIKA_AS, "초안이에요."), [(w, c) for w, _, c in self.posts()])
        self.assertEqual(self.handoffs(job), [(MIKA, "delivered", "dropped")])
        self.assertEqual(self.section("작업"), "- [-] 소개 글 초안 (@mkt1) — 접음")
        self.check_clean()

    def test_the_stop_word_works_in_the_teams_work_thread(self):
        self.llm.add(CASEY, assigns(MIKA), says(GOT_IT))
        self.llm.add(MIKA, self.hold(says("초안이에요.")))
        msg = self.ask(ASK)
        self.running()
        (work,) = [t for t in self.client.threads if t.parent == int(MKT_CHANNEL)]
        self.assertIn(STOPPED, self.type_in(work.id, parent=MKT_CHANNEL))
        self.go()
        self.assertEqual(self.handoffs(self.job(msg)), [(MIKA, "delivered", "dropped")])
        self.assertNotIn(("result", "done"), self.rows("kind, status"))

    def test_the_stop_word_works_in_a_requests_thread(self):
        self.llm.add(CASEY, asks(), says("물었어요."))
        self.llm.add(TAYLOR, self.hold(says("일정이에요.")))
        msg = self.ask(ASK)
        self.running()
        job = self.job(msg)
        (asked,) = self.collab._where("job = ? AND kind = 'request'", (job,))
        self.assertIn(STOPPED, self.type_in(asked.thread, "@Taylor 멈춰"))
        self.go()
        self.assertEqual(self.handoffs(job), [(TAYLOR, "delivered", "dropped")])
        self.assertNotIn(("result", "done"), self.rows("kind, status"))

    def test_an_open_discussion_ends_with_no_more_rounds(self):
        self.llm.add(CASEY, self.hold(says("마케팅 1")))
        msg = self.ask("@Casey @Taylor 출시일을 의논해 주세요")
        self.running()
        self.assertIn(STOPPED, self.type_in(self.job(msg)))
        self.go()
        self.resettle()
        self.assertEqual(self.collab.discussions.get(1).state, "closed")
        self.assertEqual(self.rows("id"), [("D1-1",)])
        self.assertEqual([c for _, _, c in self.posts() if c.startswith("**협의 결론")], [])

    def test_a_report_of_the_running_turn_is_not_posted(self):
        self.llm.add(CASEY, assigns(MIKA), says(GOT_IT), checks(1, "H1"), reports(), self.hold(says("보고 올릴게요.")))
        msg = self.ask(ASK)
        self.running()
        self.assertIn(STOPPED, self.type_in(self.job(msg)))
        self.go()
        self.assertEqual(self.report_posts(), [])
        self.assertEqual(self.cards_in(self.thread(msg)), [])
        self.assertEqual(self.status(), ("active", ""))

    @in_threads
    def test_nothing_to_stop_is_said_and_nothing_changes(self):
        self.llm.add(CASEY, says("네."))
        msg = self.ask(ASK)
        self.settle()
        job = self.job(msg)
        calls_before = self.llm_calls()
        self.assertIn(NOTHING_TO_STOP, self.type_in(job))
        self.settle()
        self.assertEqual(self.queue.paused(job), "")
        self.assertEqual(self.llm_calls(), calls_before)
        self.assertEqual(self.rows(), [(CASEY, "ask", "done")])

    def test_only_an_owner_stops(self):
        self.llm.add(CASEY, assigns(MIKA), says(GOT_IT), says("확인했어요."))
        self.llm.add(MIKA, self.hold(says("초안이에요.")))
        msg = self.ask(ASK)
        self.running()
        job = self.job(msg)
        self.assertIn(OWNERS_ONLY, self.type_in(job, user=D_SEO))
        self.go()
        self.assertIn(("result", "done"), self.rows("kind, status"))


class NoJobTests(StopBase):
    def assert_only_told(self, msg):
        self.assertEqual(self.send(msg), "team")
        self.settle()
        self.assertEqual([x.endswith(STOP_WHERE) for x in self.answers(msg)], [True], self.answers(msg))
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.client.threads, [])
        self.assertEqual(self.llm_calls(), 0)

    def test_in_the_bare_leads_channel(self):
        self.assert_only_told(self.leads("멈춰"))

    def test_with_a_lead_named_in_the_bare_leads_channel(self):
        self.assert_only_told(self.leads("@Casey 멈춰 줘"))

    def test_in_a_bare_team_channel(self):
        self.assert_only_told(fd.message(D_MINJI, "멈춤", channel=MKT_CHANNEL, guild=True))

    def test_in_a_thread_with_no_job(self):
        self.assert_only_told(fd.message(D_MINJI, "멈춰", channel="300000000000000999", guild=True, thread_of=LEADS))


class HeldTests(StopBase):
    """One staff turn is allowed, so the lead's result turn is refused and its member's finished work waits."""

    def setUp(self):
        patch = mock.patch.object(dispatcher, "MAX_TURNS_WITHOUT_PERSON", 1)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def test_the_word_answers_the_cap_card_and_drops_what_waited(self):
        self.llm.add(CASEY, assigns(MIKA), says(GOT_IT))
        msg = self.ask(ASK)
        self.settle()
        job = self.job(msg)
        card = self.card(msg)
        said = self.type_in(job)
        self.assertIn(STOPPED, said)
        self.assertNotIn(STILL_RUNNING.strip(), said)
        self.settle()
        self.assertEqual(self.section("작업"), "- [-] 소개 글 초안 (@mkt1) — 접음")
        self.assertIn("[멈춤]", self.told(self.press(card, "계속")))
        self.llm.add(CASEY, says("네."))
        self.type_in(job, "고마워요")
        self.settle()
        self.resettle()
        self.assertNotIn(("result", "done"), self.rows("kind, status"))
        self.assertEqual(self.handoffs(job), [(MIKA, "delivered", "dropped")])
        self.check_clean()


class ReportRaceTests(StopBase):
    def test_a_stop_while_the_report_is_checked_posts_nothing(self):
        real = self.collab.reports._finished

        def stopped_meanwhile(*args):
            self.collab.stop(self.rows("job")[0][0])
            return real(*args)

        self.llm.add(CASEY, assigns(MIKA), says(GOT_IT), checks(1, "H1"), reports(), says("보고 올릴게요."))
        with mock.patch.object(self.collab.reports, "_finished", stopped_meanwhile):
            msg = self.ask(ASK)
            self.settle()
        self.assertIn("stopped", self.refusals()[0])
        self.assertEqual(self.report_posts(), [])
        self.assertEqual(self.cards_in(self.thread(msg)), [])
        self.assertEqual(self.status(), ("active", ""))


class StaleWriteTests(StopBase):
    """[멈춤] takes no settle lock, so it can land between what `settle` read and what it writes. Nothing moves on by
    itself here: each test drives one step of `settle` and presses in the middle of it."""

    def setUp(self):
        super().setUp()
        self.bot.dispatcher.settle = lambda: None

    def press_stop(self, job) -> None:
        self.queue.stop_job(job, once=lambda db: self.collab.drop_waiting(db, job) or True)

    @contextlib.contextmanager
    def stop_during(self, obj, name: str, job):
        """Press [멈춤] at the first call of `obj.name`; fails when it is never called."""
        real, pressed = getattr(obj, name), []

        def wrapped(*args, **kw):
            if not pressed:
                pressed.append(True)
                self.press_stop(job)
            return real(*args, **kw)
        with mock.patch.object(obj, name, wrapped):
            yield
        self.assertTrue(pressed, f"{name} was not called")

    def handed(self, answer=None, text_: str = ASK) -> str:
        """A lead's turn that handed work over has ended; the hand-off is `new`."""
        self.llm.add(CASEY, answer or assigns(MIKA), says(GOT_IT))
        msg = self.ask(text_)
        self.settle()
        return self.job(msg)

    def member_done(self) -> str:
        job = self.handed()
        self.collab._start_new()
        self.settle()
        return job

    def assert_dropped(self, job, to=MIKA) -> None:
        self.assertEqual(self.handoffs(job), [(to, "delivered", "dropped")])
        self.assertEqual([h.result for h in self.collab._where("job = ?", (job,))], [""])

    def test_a_hand_off_being_started(self):
        job = self.handed()
        with self.stop_during(self.collab.desk, "work_thread", job):
            self.collab._start_new()
        self.settle()
        self.assert_dropped(job)
        self.assertEqual(self.rows("staff"), [(CASEY,)])

    def test_a_finished_hand_off_being_collected(self):
        job = self.member_done()
        with self.stop_during(self.queue, "outcome_of", job):
            self.collab._collect()
        self.assert_dropped(job)

    def test_a_result_being_delivered(self):
        job = self.member_done()
        self.collab._collect()
        with self.stop_during(self.collab, "_result_input", job):
            self.collab._deliver()
        self.settle()
        self.assert_dropped(job)
        self.assertNotIn(("result",), self.rows("kind"))

    def test_a_refused_result_being_taken_back(self):
        job = self.member_done()
        lead = self.queue.get(self.rows("id")[0][0])
        self.queue.enqueue(Turn("X1", lead.staff, lead.team, lead.conversation, lead.channel, lead.thread, "staff",
                                lead.requester, lead.requester_user, [], status="refused_budget", job=job,
                                kind="result"))
        self.collab._update(1, state="delivered", outcome="done", result="X1")
        with self.stop_during(self.queue, "outcome_of", job):
            self.collab._take_back_refused()
        self.assert_dropped(job)

    def test_a_request_being_closed(self):
        self.llm.add(TAYLOR, says("일정이에요."))
        job = self.handed(asks())
        self.collab._start_new()
        self.settle()
        (asked,) = self.collab._where("job = ?", (job,))
        before = len(self.posts())
        with self.stop_during(self.collab, "_not_in", job):
            self.collab._close_requests([asked.id])
        self.assert_dropped(job, TAYLOR)
        self.assertEqual(self.posts()[before:], [])

    def test_a_work_line_being_settled(self):
        job = self.member_done()
        self.collab._collect()
        with self.stop_during(self.collab.projects, "_finish", job):
            self.collab.projects.settle(job)
        self.collab.projects.settle(job)   # what the next turn's end would do
        self.assertEqual(self.section("작업"), "- [-] 소개 글 초안 (@mkt1) — 접음")

    def test_words_being_handed_to_a_named_member(self):
        self.llm.add(CASEY, says("네."))
        msg = self.ask("@Casey @Mika 소개 글 부탁해요")
        self.settle()
        job = self.job(msg)
        with self.stop_during(self.collab.desk, "post_to", job):
            self.collab._hand_named()
        self.assert_dropped(job)

    def discussing(self) -> str:
        self.llm.add(CASEY, says("마케팅 1"))
        msg = self.ask("@Casey @Taylor 출시일을 의논해 주세요")
        self.settle()
        return self.job(msg)

    def test_a_discussion_moving_to_its_closing_turn(self):
        job = self.discussing()
        self.collab.discussions._update(1, round=MAX_DISCUSS_ROUNDS, next=1)   # its end closes the last round
        with self.stop_during(self.collab.discussions, "_move", job):
            self.collab.discussions.advance()
        self.assertEqual(self.collab.discussions.get(1).state, "closed")
        # written over the closed row, it would be open again, and closed once more with a conclusion
        self.assertEqual([c for _, _, c in self.posts() if c.startswith("**협의 결론")], [])

    def test_a_discussion_being_concluded(self):
        job = self.discussing()
        self.collab.discussions._update(1, outcome="합의", text="출시일은 1월 11일이에요.")
        with self.stop_during(self.collab.discussions, "_conclusion", job):
            self.collab.discussions.advance()
        self.assertEqual(self.collab.discussions.get(1).text, ENDED_BY_PERSON)
        self.assertEqual([c for _, _, c in self.posts() if c.startswith("**협의 결론")], [])


class SettleBusyTests(StopBase):
    """`settle` holds its lock across Discord posts, while workers go on claiming turns."""

    def start_stop(self, job):
        """Type the stop word while the lock is held; returns once it waits for the lock."""
        said: list = []
        typing = threading.Thread(target=lambda: said.append(self.type_in(job)), daemon=True)
        typing.start()
        return typing, said

    def wait_for(self, what) -> bool:
        deadline = time.monotonic() + 5
        while not what():
            if time.monotonic() > deadline:
                return False
            time.sleep(0.01)
        return True

    def queued_behind_a_running_turn(self) -> str:
        self.llm.add(CASEY, self.hold(says("네.")))
        msg = self.ask(ASK)
        self.running()
        job = self.job(msg)
        self.type_in(job, "표지도 만들어 주세요")
        return job

    def statuses(self) -> list[str]:
        return [s for (s,) in self.rows("status")]

    @in_threads
    def test_the_stop_applies_before_the_lock_is_free(self):
        job = self.queued_behind_a_running_turn()
        with self.collab._lock:
            typing, said = self.start_stop(job)
            refused = self.wait_for(lambda: self.statuses() == ["running", "refused_cap"])
        typing.join(10)
        self.assertTrue(refused, self.statuses())
        self.assertEqual(said, [STOPPED + STILL_RUNNING])
        self.go()

    @in_threads
    def test_what_the_person_writes_while_the_stop_waits_is_new_work(self):
        job = self.queued_behind_a_running_turn()
        with self.collab._lock:
            typing, _ = self.start_stop(job)
            self.wait_for(lambda: self.statuses() == ["running", "refused_cap"])
            self.type_in(job, "표지는 다음 주에 해 주세요")
        typing.join(10)
        self.go()
        self.assertEqual(self.statuses(), ["done", "refused_cap", "done"])


class CapButtonTests(StopBase):
    def setUp(self):
        patch = mock.patch.object(dispatcher, "MAX_TURNS_WITHOUT_PERSON", 1)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def test_the_cards_stop_refuses_the_persons_queued_turn(self):
        self.llm.add(CASEY, assigns(MIKA), says(GOT_IT), self.hold(says("네.")))
        msg = self.ask(ASK)
        self.settle()
        job = self.job(msg)
        card = self.card(msg)
        self.type_in(job, "표지도 만들어 주세요")
        self.running()
        self.type_in(job, "제목도 바꿔 주세요")
        self.press(card, "멈춤")
        self.go()
        said = [(st, i[0]["text"]) for _, st, _, i in self.turns() if i[0]["kind"] == "person"]
        self.assertEqual(said[-2:], [("done", "표지도 만들어 주세요"), ("refused_cap", "제목도 바꿔 주세요")])


class AfterTests(StopBase):
    @in_threads
    def test_a_hand_off_kept_after_the_stop_by_a_stopped_turn_never_runs(self):
        """A tool that passed its check just before the word was typed writes its row just after."""
        self.llm.add(CASEY, self.hold(says("네.")))
        msg = self.ask(ASK)
        self.running()
        job = self.job(msg)
        self.type_in(job)
        turn = self.queue.get(self.rows("id")[0][0])
        self.collab.hand_off(turn, self.org.staff[MIKA], task="소개 글", deliver="초안")
        self.go()
        self.llm.add(CASEY, says("네."))
        self.type_in(job, "고마워요")
        self.settle()
        self.assertEqual(self.handoffs(job), [(MIKA, "delivered", "dropped")])
        self.assertEqual(self.llm.of(MIKA), [])

    def test_a_stopped_turn_a_restart_queued_again_does_not_run(self):
        self.bot.dispatcher.stop(3)
        self.stopped()
        self.ask(ASK)
        with self.collab._db() as db:
            db.execute("INSERT INTO stopped_turns SELECT id FROM turns")
        self.build()
        self.settle()
        self.assertEqual(self.rows("status"), [("refused_cap",)])
        self.assertEqual(self.llm_calls(), 0)


if __name__ == "__main__":
    unittest.main()
