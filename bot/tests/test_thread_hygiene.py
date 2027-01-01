"""End-to-end scenarios verifying that Discord does not accumulate redundant or orphaned active threads."""
import unittest

from bot.team_flow import _thread_name
from bot.tests import fake_discord as fd
from bot.tests.fakes import D_MINJI
from bot.tests.test_collab_assign import (CASEY, MIKA, MKT_CHANNEL, NORA, PRODUCT_CHANNEL, TAYLOR,
                                          assigns, says)
from bot.tests.test_collab_requests import RequestBase, asks, declines
from bot.tests.test_team_mode import LEADS, in_threads

SEC = "@sec-lead"


@in_threads
class ThreadHygieneTests(RequestBase):
    def setUp(self):
        super().setUp()
        self.build()

    def active(self) -> list:
        return [t for t in self.client.threads if not t.archived]

    def archived(self) -> list:
        return [t for t in self.client.threads if t.archived]

    def test_simple_ask_team_leaves_only_the_users_thread_active(self):
        self.llm.add(SEC, asks("Product", outcome="출시 일정 확인", request="출시 일정을 알려 주세요"),
                     says("Product팀에 물어볼게요."), says("다음 주 화요일이에요."))
        self.llm.add(TAYLOR, says("다음 주 화요일 출시 예정이에요."))
        msg = self.ask("제품팀한테 출시일 물어봐")
        self.settle()

        # No duplicate thread opened in the asking team's channel for kickoff.
        root_thread = int(self.thread_of(msg))
        self.assertEqual([t for t in self.client.threads if t.parent == int(self.org.teams["Secretary"].channel)], [])
        # Both side threads (leads request summary + Product work thread) are archived once answered.
        self.assertEqual([t.id for t in self.active()], [root_thread])
        self.assertEqual(len(self.archived()), 2)
        # Kickoff went into the user's own #leads thread.
        kickoffs = [(t, c) for _, t, c in self.posts() if c.startswith("PRJ-") and "시작해요" in c]
        self.assertEqual(len(kickoffs), 1)
        self.assertEqual(kickoffs[0][0], root_thread)
        # Request thread carries the receiving team prefix cleanly.
        req_thread = next(t for t in self.client.threads if t.parent == int(LEADS) and t.id != root_thread)
        self.assertTrue(req_thread.name.startswith("Product · "), req_thread.name)

    def test_ask_team_with_need_input_archives_side_threads(self):
        self.llm.add(SEC, asks("Product", outcome="gh 연결 상태 확인", request="gh 연결 여부를 알려 주세요"),
                     says("확인 요청했어요."), says("직접 확인해 주세요."))
        self.llm.add(TAYLOR, declines("입력 필요", "기록에 없어요"), says("기록에 없어요."))
        msg = self.ask("제품팀한테 gh연결됐나물어봐")
        self.settle()
        root_thread = int(self.thread_of(msg))
        self.assertEqual([t.id for t in self.active()], [root_thread])
        self.assertEqual(len(self.archived()), 2)

    def test_ask_team_with_member_delegation_archives_side_threads_when_done(self):
        self.llm.add(SEC, asks("Product", outcome="출시 일정 3줄", request="출시 일정을 정리해 주세요"),
                     says("Product팀에 맡겼어요."), says("정리됐어요: 1월 11일이에요."))
        self.llm.add(TAYLOR, assigns(NORA, "일정 정리"), says("Nora에게 맡겼어요."), says("1월 11일 시작이에요."))
        self.llm.add(NORA, says("1월 11일 시작이에요."))
        msg = self.ask("제품팀한테 출시 일정 정리 부탁해")
        self.settle()
        root_thread = int(self.thread_of(msg))
        self.assertEqual([t.id for t in self.active()], [root_thread])
        self.assertTrue(any(t.parent == int(PRODUCT_CHANNEL) for t in self.archived()))
        self.assertEqual([t for t in self.client.threads if t.parent == int(self.org.teams["Secretary"].channel)], [])

    def test_decision_request_thread_stays_active_for_sponsor(self):
        self.llm.add(CASEY, asks("Product", kind="결정 필요", outcome="광고비 부담 팀", request="어느 팀이 내나요?"),
                     says("스폰서에게 물었어요."))
        self.ask("@Casey 광고비 정해 줘")
        self.settle()
        room = self.thread_named("· 결정 필요")
        self.assertIn(room, [t.id for t in self.active()])

    def test_assign_inside_own_team_channel_uses_one_thread(self):
        self.llm.add(CASEY, assigns(MIKA, "초안 작성"), says("Mika에게 맡겼어요."), says("초안 나왔어요."))
        self.llm.add(MIKA, says("초안 본문이에요."))
        msg = fd.message(D_MINJI, "@Casey @Mika 소개 글 써 줘", channel=MKT_CHANNEL, guild=True)
        self.assertEqual(self.send(msg), "team")
        self.settle()
        self.assertEqual(len(self.client.threads), 1)
        self.assertEqual(len(self.active()), 1)

    def test_thread_name_cuts_at_word_boundary(self):
        long_text = "개발팀에서 gh(GitHub CLI) 연결 상태를 확인해 답해 주기를 바랍니다."
        name = _thread_name(long_text)
        self.assertLessEqual(len(name), 40)
        self.assertFalse(name.endswith("바"), name)
        self.assertEqual(name, "개발팀에서 gh(GitHub CLI) 연결 상태를 확인해 답해 주기를")
        self.assertEqual(_thread_name("데브팀한테 gh연결됐나물어봐"), "데브팀한테 gh연결됐나물어봐")
        self.assertEqual(_thread_name("  여러   공백  정리 "), "여러 공백 정리")


class TalkInChannelTests(RequestBase):
    """Production default: simple talk in #leads answers inline without opening any thread."""

    def setUp(self):
        super().setUp()
        self.build()

    def test_talk_in_leads_creates_zero_threads(self):
        self.llm.add(SEC, says("무엇을 도와드릴까요?"))
        self.send(self.leads("안녕"))
        self.settle()
        self.llm.add(SEC, says("어떤 걸 요청하실지 알려 주세요."))
        self.send(self.leads("데브팀장불러"))
        self.settle()
        self.assertEqual(self.client.threads, [])


if __name__ == "__main__":
    unittest.main()
