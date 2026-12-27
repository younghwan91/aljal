"""Work whose people or lead are gone before it ends: the asking team turned off or its requester taken out of `owners`
at a restart, and a requester marked 퇴사 while the job runs. What was finished is told once where it was asked, a
person who can still act hears it, and nothing new starts in a leaver's name."""
import contextlib
import sqlite3
import threading
import time
import unittest
from unittest import mock

from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_MINJI
from bot.tests.test_collab_assign import (BOTH_ON, CASEY, MIKA, TAYLOR, CollabBase, assigns, calls, says)
from bot.tests.test_team_mode import in_threads
from bot.tests.test_collab_report import DECIDE
from bot.tests.test_collab_requests import MKT_NOTE, asks

NO_MARKETING = BOTH_ON.replace('name = "Marketing"\nactive = true\n', 'name = "Marketing"\nactive = false\n')
ONLY_JUN = BOTH_ON.replace('owners = ["@minji", "@jun"]', 'owners = ["@jun"]').replace('sponsor = "@minji"',
                                                                                     'sponsor = "@jun"')
assert BOTH_ON not in (NO_MARKETING, ONLY_JUN)
LEFT = "퇴사 2026-12-01"
ANSWER = "출시는 1월 20일이에요."


class GoneBase(CollabBase):
    def in_thread(self, thread) -> list[str]:
        """What the bot itself wrote in a thread."""
        return [m.content for m in self.client.posts_to(thread) if m.content]

    def wait_for(self, what) -> None:
        deadline = time.monotonic() + 10
        while not what():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def restart(self, toml: str) -> None:
        self.bot.dispatcher.stop(5)
        (self.root / "aljal.toml").write_text(toml, encoding="utf-8")
        self.build()
        self.settle()


class RestartTests(GoneBase):
    def finished_request(self):
        """Casey asked Product, whose answer is there when the bot stops; Casey has not been given it."""
        self.build()
        self.llm.add(CASEY, asks("Product"), says("물었어요."))
        gate = threading.Event()
        self.llm.add(TAYLOR, gate, says(ANSWER))
        msg = self.ask("@Casey 출시 일정 확인해서 알려줘")
        self.wait_for(lambda: self.llm.of(TAYLOR))
        self.bot.dispatcher.settle = lambda: None   # the process dies before anything follows from the answer
        gate.set()
        self.wait_for(lambda: self.rows("staff, status")[-1] == (TAYLOR, "done"))
        return self.thread_of(msg)

    def assert_told_once(self, thread, why: str, mention: str) -> None:
        (notice,) = self.in_thread(thread)
        self.assertIn(why, notice)
        self.assertIn(ANSWER, notice)
        self.assertTrue(notice.startswith(f"<@{mention}>"), notice)
        self.bot.dispatcher.settle()
        self.settle()
        self.assertEqual(len(self.in_thread(thread)), 1)

    def test_the_answer_is_told_when_the_asking_team_was_turned_off(self):
        thread = self.finished_request()
        self.restart(NO_MARKETING)
        self.assert_told_once(thread, "팀이 꺼져서", D_MINJI)
        self.assertIn("(Casey)", self.in_thread(thread)[0])      # the name, not the handle

    def test_a_result_already_queued_for_a_lead_that_was_turned_off_is_told_too(self):
        self.build()
        self.llm.add(CASEY, asks("Product"), says("물었어요."))
        self.llm.add(TAYLOR, says(ANSWER))
        claim = self.bot.dispatcher.queue.claim

        def no_results(*args):   # the bot dies with the lead's result turn still in the queue
            with contextlib.closing(sqlite3.connect(self.bot.settings.state_db)) as db:
                waits = db.execute("SELECT 1 FROM turns WHERE kind = 'result' AND status = 'queued'").fetchone()
            return None if waits else claim(*args)
        self.bot.dispatcher.queue.claim = no_results
        msg = self.ask("@Casey 출시 일정 확인해서 알려줘")
        self.wait_for(lambda: self.rows()[-1] == (CASEY, "result", "queued"))
        self.restart(NO_MARKETING)
        self.assert_told_once(self.thread_of(msg), "팀이 꺼져서", D_MINJI)

    def test_the_answer_is_told_when_the_requester_is_no_longer_an_owner(self):
        thread = self.finished_request()
        self.restart(ONLY_JUN)
        self.assert_told_once(thread, "owners에 없어서", D_MINJI)

    def test_work_not_started_yet_is_told_too(self):
        self.stopped()
        self.ask("@Casey 소개 글 부탁해요")
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."))
        turn = self.queue.claim(set(), {})
        self.bot.dispatcher.run(turn)                            # and the bot dies before Mika's turn is queued
        self.restart(NO_MARKETING)
        (notice,) = self.in_thread(turn.thread)
        self.assertIn("시작하지 않았어요", notice)
        self.assertEqual(self.llm.of(MIKA), [])

    def test_a_notice_that_cannot_be_posted_goes_by_dm(self):
        self.finished_request()
        with mock.patch.object(self.messenger, "post", side_effect=PermissionError("locked")):
            self.restart(NO_MARKETING)
        self.assertIn(ANSWER, "\n".join(m.content for m in self.client.posts_to(fd.dm_of(D_MINJI))))

    @in_threads
    def test_a_queued_message_of_someone_no_longer_an_owner_starts_nothing(self):
        self.stopped()
        msg = self.ask("@Casey 새 품의 정리해 줘")
        self.restart(ONLY_JUN)
        self.assertEqual(self.llm.by, [])
        (notice,) = self.in_thread(self.thread_of(msg))
        self.assertIn("owners에 없어서", notice)
        self.assertIn("시작하지 않았어요", notice)


class UnpostedTests(GoneBase):
    """The thread takes no staff post (locked, or Discord times out), neither the answer nor the failure notice."""

    def setUp(self):
        super().setUp()
        self.build()

    def dms(self) -> list[str]:
        return [m.content for m in self.client.posts_to(fd.dm_of(D_MINJI))]

    @in_threads
    def test_an_answer_that_cannot_be_posted_goes_to_the_person_by_dm(self):
        self.llm.add(CASEY, says(ANSWER))
        with mock.patch.object(self.messenger, "post_as", side_effect=TimeoutError("slow")):
            msg = self.ask("@Casey 출시 일정 알려줘")
            self.settle()
        (dm,) = self.dms()
        self.assertIn(ANSWER, dm)
        self.assertIn(f"<#{self.thread_of(msg)}>", dm)
        self.assertEqual(self.rows("status, stop_reason"), [("failed", "post_failed")])

    def test_the_answer_goes_by_dm_also_when_the_error_notice_was_posted(self):
        real, tries = self.messenger.post_as, []

        def first_fails(*args, **kw):
            tries.append(1)
            if len(tries) == 1:
                raise TimeoutError("slow")
            return real(*args, **kw)
        self.llm.add(CASEY, says(ANSWER))
        with mock.patch.object(self.messenger, "post_as", side_effect=first_fails):
            self.ask("@Casey 출시 일정 알려줘")
            self.settle()
        self.assertEqual(len(self.posts()), 1)      # the notice
        (dm,) = self.dms()
        self.assertIn(ANSWER, dm)

    def test_a_failure_that_cannot_be_posted_is_told_by_dm(self):
        self.llm.add(CASEY, RuntimeError("boom"))
        with mock.patch.object(self.messenger, "post_as", side_effect=TimeoutError("slow")):
            self.ask("@Casey 출시 일정 알려줘")
            self.settle()
        self.assertEqual(len(self.dms()), 1)

    def test_a_members_answer_is_not_sent_by_dm(self):
        real = self.messenger.post_as

        def only_mika_fails(channel, persona, *args, **kw):
            if persona.name.startswith("Mika"):
                raise TimeoutError("slow")
            return real(channel, persona, *args, **kw)
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), says("받았어요."))
        self.llm.add(MIKA, says("초안이에요."))
        with mock.patch.object(self.messenger, "post_as", side_effect=only_mika_fails):
            self.ask("@Casey 소개 글 부탁해요")
            self.settle()
        self.assertEqual(self.dms(), [])   # Casey gets it as the result
        self.assertIn("받았어요.", self.posts()[-1][2])


class LeaverTests(GoneBase):
    def setUp(self):
        super().setUp()
        self.build()

    def leaves(self):
        fakes.set_status(self.root, "@jun", LEFT)

    def test_a_finished_hand_off_of_a_leaver_goes_to_the_sponsor(self):
        gate = threading.Event()
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."))
        self.llm.add(MIKA, gate, says("초안이에요."))
        msg = self.ask("@Casey 소개 글 부탁해요", user=D_JUN)
        self.wait_for(lambda: self.llm.of(MIKA))
        self.leaves()
        gate.set()
        self.settle()
        self.assertEqual([r[0] for r in self.rows()], [CASEY, MIKA])   # no result turn in @jun's name
        (notice,) = self.in_thread(self.thread_of(msg))
        self.assertTrue(notice.startswith(f"<@{D_MINJI}>"), notice)    # Marketing's sponsor
        for part in ("퇴사해서", "Mika", "> 초안이에요."):
            self.assertIn(part, notice)

    def test_the_notice_holds_no_team_note_line(self):
        notes = self.root / "records" / "teams" / "Marketing" / "notes.md"
        notes.parent.mkdir(parents=True, exist_ok=True)
        notes.write_text(f"# 팀 노트\n\n- {MKT_NOTE} (@mkt-lead, 2026-12-20)\n", encoding="utf-8")

        def answer(kw):
            self.leaves()
            return says(f"초안이에요.\n{MKT_NOTE}")
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."))
        self.llm.add(MIKA, answer)
        msg = self.ask("@Casey 소개 글 부탁해요", user=D_JUN)
        self.settle()
        (notice,) = self.in_thread(self.thread_of(msg))
        self.assertIn("> 초안이에요.", notice)
        self.assertNotIn(MKT_NOTE, notice)

    def test_nothing_is_handed_out_in_a_leavers_name(self):
        def last(kw):
            self.leaves()
            return says("맡겼어요.")
        self.llm.add(CASEY, assigns(MIKA), last)
        msg = self.ask("@Casey 소개 글 부탁해요", user=D_JUN)
        self.settle()
        self.assertEqual(self.llm.of(MIKA), [])
        (notice,) = self.in_thread(self.thread_of(msg))
        self.assertIn("시작하지 않았어요", notice)

    def test_a_decision_report_of_a_leavers_job_reaches_the_sponsor(self):
        def last(kw):
            self.leaves()
            return says("여쭤봤어요.")
        self.llm.add(CASEY, assigns(MIKA), says("맡겼어요."), calls("report", DECIDE), last)
        self.ask("@Casey 소개 글 부탁해요", user=D_JUN)
        self.settle()
        (report,) = [c for _, _, c in self.posts() if "보고 ·" in c]
        self.assertTrue(report.startswith(f"<@{D_MINJI}>"), report)
        self.assertIn("어느 제목으로 갈까요?", self.client.posts_to(fd.dm_of(D_MINJI))[-1].content)
        self.assertEqual(self.client.posts_to(fd.dm_of(D_JUN)), [])

    def test_a_request_under_a_leaver_is_told_once_with_the_other_teams_answer(self):
        gate = threading.Event()
        self.llm.add(CASEY, asks("Product"), says("물었어요."))
        self.llm.add(TAYLOR, assigns("@pm1", "일정"), says("Nora 님에게 맡겼어요."))
        self.llm.add("@pm1", gate, says(ANSWER))
        msg = self.ask("@Casey 출시 일정 알려줘", user=D_JUN)
        self.wait_for(lambda: self.llm.of("@pm1"))
        self.leaves()
        gate.set()
        self.settle()
        (notice,) = self.in_thread(self.thread_of(msg))
        self.assertIn(ANSWER, notice)

    def test_a_discussion_of_a_leaver_tells_the_sponsor(self):
        gate = threading.Event()
        self.llm.add(CASEY, gate, says("제 생각은요"))
        msg = self.ask("@Casey @Taylor 출시 일정 논의해 줘", user=D_JUN)
        self.wait_for(lambda: self.llm.of(CASEY))
        self.leaves()
        gate.set()
        self.settle()
        (notice,) = self.in_thread(self.thread_of(msg))
        self.assertTrue(notice.startswith(f"<@{D_MINJI}>"), notice)
        self.assertIn("퇴사해서", notice)
        self.assertEqual(self.llm.of(TAYLOR), [])


if __name__ == "__main__":
    unittest.main()
