"""`discuss`, `bring` and `conclude` (bot/discussion.py, bot/collab_tools.py): leads, and members they bring, talk in
turns in one thread of the leads channel, the chair concludes, and the conclusion comes back to the person's thread.

The same company and fakes as test_collab_assign. Secretary (aljal), Marketing (Casey, Mika, Quinn) and Product
(Taylor, Nora, ...) run; AllTeams turns Dev (Jordan, Alex, ...) and Infra on too.
"""
import dataclasses
import json
from unittest import mock

from bot import team_notes
from bot.discussion import asks_discussion
from bot.dispatcher import NOTICES, Turn
from bot.staff_memory import StaffTurns
from bot.staff_runner import NOT_HANDED
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_MINJI
from bot.tests.test_agent_loop import reply, server, text, usage
from bot.tests.test_collab_assign import (BOTH_ON, CASEY, CASEY_AS, MIKA, NORA, TAYLOR, CollabBase, assigns, calls,
                                          everything, result_of, said_in, says, tools_of)
from bot.tests.test_collab_requests import MKT_NOTE, PRODUCT_NOTE, asks
from bot.tests.test_team_mode import APPROVAL, LEADS

JORDAN, SEC = "@dev-lead", "@sec-lead"
ALL_ON = BOTH_ON
for team in ("Dev", "Infra"):
    ALL_ON = ALL_ON.replace(f'name = "{team}"\nactive = false\n', f'name = "{team}"\nactive = true\n')
assert ALL_ON.count("active = false") == BOTH_ON.count("active = false") - 2
ASKED = "@Casey @Taylor 출시일을 의논해서 결론을 알려 주세요"
RESULT = "협의 결론"


def discusses(leads=(TAYLOR,), question="출시일을 언제로 할까요?", needed="출시일 하나", id_="o1", **more):
    return calls("discuss", {"leads": list(leads), "question": question, "needed": needed, **more}, id_)


def brings(member: str, id_: str = "b1"):
    return calls("bring", {"member": member}, id_)


def concludes(outcome: str = "합의", text_: str = "출시일은 1월 11일이에요.", id_: str = "c1"):
    return calls("conclude", {"outcome": outcome, "text": text_}, id_)


CONTINUE = "이어서 진행하려면 이 스레드에 말해 주세요."


class DiscussBase(CollabBase):
    def speaking(self) -> list[Turn]:
        return [self.queue.get(i) for i, kind in self.rows("id, kind") if kind == "discuss"]

    def order(self) -> list[str]:
        return [t.staff for t in self.speaking()]

    def room(self) -> str:
        """The discussion thread."""
        return self.speaking()[0].thread

    def in_thread(self, thread) -> list[tuple]:
        return [(who, c) for who, t, c in self.posts() if t == int(thread)]

    def conclusions(self) -> list[tuple]:
        return [(who, t, c) for who, t, c in self.posts() if c.startswith(f"**{RESULT}")]

    def dms(self, user=D_MINJI) -> list[str]:
        return [m.content for m in self.client.posts_to(fd.dm_of(user)) if m.content]

    def discussion(self, did: int = 1):
        return self.collab.discussions.get(did)

    def write_in(self, thread, text_: str) -> None:
        self.assertEqual(self.send(fd.message(D_MINJI, text_, channel=thread, guild=True, thread_of=LEADS)), "team")

    def note(self, team: str, text_: str) -> None:
        path = self.root / team_notes.path(team)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# 팀 노트\n\n- {text_} (@mkt-lead, 2026-12-20)\n", encoding="utf-8")


class DirectTests(DiscussBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_two_named_leads_both_speak_and_the_conclusion_reaches_the_person(self):
        self.llm.add(CASEY, says("마케팅은 1월 5일에 글이 준비돼요."), concludes(), says("1월 11일에 맞출게요."))
        self.llm.add(TAYLOR, says("개발은 1월 11일이 가능해요."))
        msg = self.ask(ASKED)
        self.settle()

        self.assertEqual(self.rows(), [(CASEY, "discuss", "done"), (TAYLOR, "discuss", "done"),
                                       (CASEY, "discuss", "done")])
        mine, room = int(self.thread_of(msg)), self.room()
        self.assertNotEqual(int(room), mine)
        self.assertEqual({(t.channel, t.thread, t.job, t.source) for t in self.speaking()},
                         {(LEADS, room, str(mine), "staff")})
        self.assertEqual(self.in_thread(room)[1], ("Taylor (Product · Lead)", "개발은 1월 11일이 가능해요."))

        ((who, thread, conclusion),) = self.conclusions()
        self.assertEqual((who, thread), (CASEY_AS, mine))
        for part in ("합의", "출시일은 1월 11일이에요.", "Taylor(Product): 개발은 1월 11일이 가능해요.",
                     "Casey(Marketing): 마케팅은 1월 5일에 글이 준비돼요.", f"<#{room}>"):
            self.assertIn(part, conclusion)
        self.assertNotIn("1월 11일에 맞출게요.", conclusion)   # said with the conclusion, not a position before it
        self.assertTrue(conclusion.endswith(CONTINUE), conclusion)   # code opened it: nothing follows by itself
        self.assertNotIn("<@", conclusion)       # an agreement calls nobody
        self.assertEqual(self.dms(), [])
        opened = [c for _, t, c in self.posts() if t == mine and f"<#{room}>" in c]
        self.assertEqual(len(opened), 2)         # that it was opened, and the conclusion

        every = "\n".join([c for _, _, c in self.posts()] + [everything(kw) for _, kw in self.llm.by])
        for absent in ("주관:", "함께 부른 다른 팀", NOT_HANDED):
            self.assertNotIn(absent, every)
        given = said_in(self.llm.of(CASEY)[0])
        self.assertIn(f"[@minji · 사람] {ASKED}", given)
        self.assertEqual(self.llm.of(TAYLOR)[0]["messages"][-1]["content"][-1]["type"], "text")
        self.assertEqual(self.rows("source")[0], ("staff",))

    def test_a_message_that_only_looks_like_a_discussion_word_opens_none(self):
        self.ask("@Casey @Taylor 3개 이상의 후보를 뽑아 주세요")
        self.settle()
        self.assertEqual([r[:2] for r in self.rows()], [(CASEY, "ask")])

    def test_words_that_only_mention_or_refuse_a_discussion_leave_the_work_to_the_first_lead(self):
        said = ("@Casey @Taylor 지난번 논의 결과를 보고 품의를 만들어 주세요", "@Casey @Taylor 토론토 고객 메일 초안 써 주세요",
                "@Casey @Taylor 서로 의논하지 말고 각자 알려 주세요",
                "@Casey @Taylor https://github.com/aljal/aljal/discussions/3 확인해 주세요",
                "@Casey @Taylor 논의한 내용 정리해 줘")
        for words in said:
            self.ask(words)
            self.settle()
        self.assertEqual([r[:2] for r in self.rows()], [(CASEY, "ask")] * len(said))
        self.assertIsNone(self.discussion())

    def test_what_asks_for_a_discussion(self):
        for words in ("상의해서 결론만 알려줘", "의논해 주세요", "의논해주세요", "논의 부탁해요", "discuss and give me the conclusion",
                      "Please Discuss the launch date", "discuss해 주세요", ASKED, "둘이 토론해 봐", "협의하고 알려 주세요",
                      "협의하여 정해 주세요", "협의합시다", "논의하자", "상의 좀 해 주세요", "의논 좀", "토론해라", "협의해. 결론도",
                      "지난 논의 결과는 잊고 다시 논의해 주세요", "의논해서 메일은 보내지 말고 결론만 알려 줘",
                      "https://x.io/discussions/3 보고 의논해 주세요", "의논을 해 주세요", "논의를 부탁해요", "협의를 하고 알려 주세요",
                      "토론을 좀 해 봐", "논의해 주셔야 해요", "협의해 주기 바랍니다", "협의해 주시겠어요"):
            with self.subTest(words=words):
                self.assertTrue(asks_discussion(words))
        for words in ("지난번 논의 결과를 보고 품의를 만들어 주세요", "토론토 고객 메일 초안 써 주세요", "서로 의논하지 말고 각자 알려 주세요",
                      "https://github.com/o/r/discussions/3 확인해 주세요", "example.com/discuss/3 정리", "drafts 말고 www.discuss.io",
                      "논의한 내용 정리해 줘", "discussion notes 정리해 주세요", "3개 이상의 후보를 뽑아 주세요",
                      "의논할 필요 없어요", "의논 좀 하지 마", "상의해 볼 필요 없어", "논의해 주지 마세요", "협의해야 할 필요는 없어요",
                      "지난 협의 해지 건 확인", "협의 하자 보수 건 확인", "지난 논의 좀 정리해 줘", "의논해 주신 내용 정리해 줘",
                      "논의해 둔 것 정리해 줘", "논의하고 있는 건 알려 줘", "don't discuss, just tell me",
                      "no need to discuss this", "논의를 정리해 줘", "의논을 하지 말고 각자 알려 주세요", "논의를 한 내용 정리해 줘",
                      "협의를 해 줄 필요 없어요", "논의해 주셔서 감사합니다", "논의해 주었던 내용 정리해 줘",
                      "협의해 주기로 한 건", "협의해 주시던 건", "의논해 드린 내용", "협의해 놓고 잊은 일",
                      "상의해서 결정하지 말고", "상의 하자 접수 건"):
            with self.subTest(words=words):
                self.assertFalse(asks_discussion(words))

    def test_nobody_is_brought_after_the_conclusion(self):
        self.llm.add(CASEY, says("마케팅 1"), concludes(), brings(MIKA), says("끝"))
        self.llm.add(TAYLOR, says("개발 1"))
        self.ask(ASKED)
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[-1])
        self.assertTrue(is_error)
        self.assertIn("conclusion is already recorded", out)
        self.assertEqual(self.discussion().speakers, [CASEY, TAYLOR])
        self.assertNotIn("Mika", self.conclusions()[0][2])

    def test_one_named_lead_opens_no_discussion(self):
        self.ask("@Casey 이건 논의가 필요해요")
        self.settle()
        self.assertEqual([r[:2] for r in self.rows()], [(CASEY, "ask")])

    def test_a_member_the_person_named_joins_behind_its_lead(self):
        self.ask("@Casey @Taylor @Nora 같이 상의해 주세요")
        self.settle()
        self.assertEqual(self.order()[:3], [CASEY, TAYLOR, NORA])
        self.assertEqual({r[1] for r in self.rows()}, {"discuss"})       # no hand-off, no words kept for later
        self.assertEqual(self.collab._words(), [])
        self.assertEqual(self.collab._where("1 = 1"), [])
        self.assertIn("@Casey @Taylor @Nora 같이 상의해 주세요", "\n".join(said_in(self.llm.of(NORA)[0])))

    def test_a_named_member_whose_lead_takes_no_part_is_said_to_be_left_out(self):
        self.ask("@Casey @Taylor @aljal @Mika 토론해 주세요")
        self.settle()
        self.assertEqual(self.order()[:4], [CASEY, MIKA, TAYLOR, SEC])
        self.ask("@Taylor @aljal @Mika 토론해 주세요")
        self.settle()
        (notice,) = [n for n in self.notices() if "부르지 않았어요" in n]
        self.assertIn("Mika", notice)

    def test_conclude_is_refused_until_everyone_has_spoken(self):
        self.llm.add(CASEY, concludes(), says("먼저 마케팅 입장이에요."), concludes(id_="c2"), says("정리했어요."))
        self.llm.add(TAYLOR, says("개발 입장이에요."))
        self.ask(ASKED)
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[1])
        self.assertTrue(is_error)
        self.assertIn("Taylor", out)
        self.assertIn("end your turn", out)
        self.assertEqual(self.order(), [CASEY, TAYLOR, CASEY])
        self.assertEqual(len(self.conclusions()), 1)

    def test_only_the_opener_concludes(self):
        self.llm.add(CASEY, says("마케팅 입장"), concludes(), says("끝"))
        self.llm.add(TAYLOR, concludes("합의", "제가 정할게요"), says("개발 입장"))
        self.ask(ASKED)
        self.settle()
        out, is_error = result_of(self.llm.of(TAYLOR)[1])
        self.assertTrue(is_error)
        self.assertIn("Casey", out)
        ((_, _, conclusion),) = self.conclusions()
        self.assertNotIn("제가 정할게요", conclusion)

    def test_conclude_outside_a_discussion_is_refused(self):
        self.llm.add(CASEY, concludes(), says("네."))
        self.ask("@Casey 확인해 줘")
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[1])
        self.assertTrue(is_error)
        self.assertIn("not in a discussion", out)

    def test_the_chair_concludes_in_its_closing_turn_and_brings_nobody_there(self):
        self.llm.add(CASEY, says("m1"), says("m2"), says("m3"), brings(MIKA), concludes(), says("끝"))
        self.llm.add(TAYLOR, says("t1"), says("t2"), says("t3"))
        self.ask(ASKED)
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[4])
        self.assertTrue(is_error)
        self.assertIn("closing", out)
        self.assertEqual(len(self.speaking()), 7)
        self.assertEqual(self.discussion().outcome, "합의")

    def test_bring_outside_a_discussion_says_to_assign(self):
        self.llm.add(CASEY, brings(MIKA), says("네."))
        self.ask("@Casey 확인해 줘")
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[1])
        self.assertTrue(is_error)
        self.assertIn("assign", out)

    def test_every_conclusion_carries_each_participants_last_line(self):
        self.llm.add(CASEY, says("마케팅 첫 입장"), concludes("사람 결정 필요", "광고비를 누가 낼지 정해 주세요."),
                     says("마케팅 마지막 입장"))
        self.llm.add(TAYLOR, says("개발 마지막 입장\n둘째 줄"))
        msg = self.ask(ASKED)
        self.settle()
        ((_, thread, conclusion),) = self.conclusions()
        self.assertEqual(thread, int(self.thread_of(msg)))
        for part in ("사람 결정 필요", "광고비를 누가 낼지 정해 주세요.", "Casey(Marketing): 마케팅 첫 입장",
                     "Taylor(Product): 개발 마지막 입장 둘째 줄", f"<@{D_MINJI}>"):
            self.assertIn(part, conclusion)
        self.assertNotIn("마케팅 마지막 입장", conclusion)
        # Marketing's sponsor is who decides: the decision's card is the one message, and it links the thread
        self.assertEqual(self.dms(), [])
        (card,) = [m for m in self.client.posts_to(fd.dm_of(D_MINJI)) if m.embed]
        self.assertIn(f"<#{self.room()}>", card.embed.description)

    def test_a_long_conclusion_stays_short(self):
        long = "출시 준비 상황을 하나씩 설명할게요. " * 20
        question = "@Casey @Taylor 다음 분기 출시 일정과 광고 예산 배분 그리고 고객 안내 순서를 " + "차근차근 " * 30 + "의논해 주세요"
        self.llm.add(CASEY, says("마케팅 " + long), concludes("합의", "1월 11일이에요."), says("끝"))
        self.llm.add(TAYLOR, says("개발 " + long))
        self.ask(question)
        self.settle()
        ((_, _, conclusion),) = self.conclusions()
        lines = conclusion.splitlines()
        for name in ("- Casey(Marketing): 마케팅", "- Taylor(Product): 개발"):
            (line,) = [x for x in lines if x.startswith(name)]
            self.assertTrue(line.endswith("…"), line)
            self.assertLessEqual(len(line), 150)
        (asked,) = [x for x in lines if x.startswith("질문: ")]
        self.assertLessEqual(len(asked), 90)

    def test_three_rounds_without_a_conclusion_report_to_the_sponsor(self):
        self.llm.add(CASEY, *(says(f"마케팅 {n}") for n in range(1, 5)))
        self.llm.add(TAYLOR, *(says(f"개발 {n}") for n in range(1, 4)))
        self.ask(ASKED)
        self.settle()
        self.assertEqual(self.order(), [CASEY, TAYLOR] * 3 + [CASEY])
        closing = "\n".join(said_in(self.llm.of(CASEY)[-1]))
        self.assertIn("마지막 차례", closing)
        self.assertEqual(sum("마지막 차례" in "\n".join(said_in(kw)) for _, kw in self.llm.by), 1)
        ((_, _, conclusion),) = self.conclusions()
        for part in ("합의 못 함", "Casey(Marketing): 마케팅 4", "Taylor(Product): 개발 3", f"<@{D_MINJI}>"):
            self.assertIn(part, conclusion)
        self.assertEqual(len(self.dms()), 1)
        self.collab.settle()
        self.assertEqual((len(self.conclusions()), len(self.dms())), (1, 1))

    def test_a_lead_brings_its_member_who_speaks_from_its_own_history(self):
        self.llm.add(TAYLOR, assigns(NORA, "QR 화면 조사"), says("Nora 님에게 맡겼어요."), says("조사가 왔어요."),
                     brings(NORA), says("Nora를 불렀어요."))
        self.llm.add(NORA, says("QR 화면은 3개예요."), says("3개라서 2주 걸려요."))
        self.llm.add(CASEY, says("마케팅 입장"), concludes(), says("끝"))
        msg = self.ask("@Taylor Nora에게 QR 화면 조사를 시켜 줘")
        self.settle()
        self.write_in(self.thread_of(msg), "@Casey @Taylor 일정을 의논해 주세요")
        self.settle()

        self.assertEqual(self.order(), [CASEY, TAYLOR, NORA, CASEY])
        member = self.llm.of(NORA)[-1]
        self.assertIn("할 일: QR 화면 조사", everything(member))
        self.assertIn("Nora를 불렀어요.", "\n".join(said_in(member)))
        for call in self.llm.of(CASEY):
            self.assertNotIn("할 일: QR 화면 조사", everything(call))
        out, is_error = result_of(self.llm.of(TAYLOR)[-1])
        self.assertFalse(is_error, out)
        self.assertIn("after your turn", out)
        self.assertIn("Nora(Product): 3개라서 2주 걸려요.", self.conclusions()[0][2])

    def test_a_lead_cannot_bring_another_teams_member(self):
        self.llm.add(CASEY, brings(NORA), says("마케팅 입장"), concludes(), says("끝"))
        self.llm.add(TAYLOR, brings(MIKA), says("개발 입장"))
        self.ask(ASKED)
        self.settle()
        for handle, name in ((CASEY, "Nora"), (TAYLOR, "Mika")):
            out, is_error = result_of(self.llm.of(handle)[1])
            self.assertTrue(is_error)
            self.assertIn(name, out)
            self.assertIn("own", out)
        self.assertEqual(self.order(), [CASEY, TAYLOR, CASEY])

    def test_no_discuss_ask_team_or_assign_inside_a_discussion(self):
        self.llm.add(CASEY, says("마케팅 1"), says("마케팅 2"), concludes(), says("끝"))
        self.llm.add(TAYLOR, asks("Marketing"), assigns(NORA), says("개발 1"),
                     discusses([CASEY]), calls("forward", {"member": NORA}, "f1"), says("개발 2"))
        self.ask(ASKED)
        self.settle()
        for call in (1, 2, 4, 5):
            out, is_error = result_of(self.llm.of(TAYLOR)[call])
            self.assertTrue(is_error)
            self.assertIn("discussion turn", out)
        self.assertEqual(self.collab._where("1 = 1"), [])
        self.assertEqual({r[1] for r in self.rows()}, {"discuss"})
        self.assertIsNone(self.discussion(2))

    def test_a_speaking_turn_can_write_nothing(self):
        draft = {"source": "APR-0001", "kind": "doc", "text": "---\ntype: doc\ntitle: 글\n---\n\n글\n"}
        self.llm.add(CASEY, says("마케팅 1"), says("마케팅 2"), concludes(), says("끝"))
        self.llm.add(TAYLOR, calls("write_draft", draft, "w1"),
                     calls("team_note", {"text": "출시일은 1월 11일"}, "w2"), says("개발 1"),
                     calls("create_record", APPROVAL, "w3"), says("개발 2"))
        with mock.patch("bot.team_notes.write") as note:
            self.ask(ASKED)
            self.settle()
        for call in (1, 2, 4):
            out, is_error = result_of(self.llm.of(TAYLOR)[call])
            self.assertTrue(is_error, out)
        note.assert_not_called()
        self.assertEqual(fakes.git_status(self.root), "")
        self.assertFalse((self.root / "drafts" / "APR-0001-doc.md").exists())
        for call in self.llm.of(CASEY) + self.llm.of(TAYLOR):
            self.assertFalse({"web_search", "web_fetch"} & set(tools_of(call)))

    def test_a_discussion_counts_in_each_speakers_team_and_in_the_job(self):
        costly = usage(inp=100_000)
        self.llm.add(CASEY, says("마케팅", costly), concludes(), says("끝", costly))
        self.llm.add(TAYLOR, says("개발", costly))
        msg = self.ask(ASKED)
        self.settle()
        job = self.thread_of(msg)
        self.assertEqual(self.rows("team, job"), [("Marketing", job), ("Product", job), ("Marketing", job)])
        day, tz = self.bot.secretary.config().today(), self.bot.secretary.config().tz
        self.assertGreater(self.queue.spent_today("Marketing", day, tz), 0.39)
        self.assertGreater(self.queue.spent_today("Product", day, tz), 0.19)
        self.assertGreater(self.queue.spent_in(job), 0.59)

    def test_no_team_note_line_crosses_in_a_discussion(self):
        self.note("Marketing", MKT_NOTE)
        self.note("Product", PRODUCT_NOTE)
        self.llm.add(CASEY, says(f"마케팅 입장\n{MKT_NOTE}"), concludes("합의", f"1월 11일이에요.\n{MKT_NOTE}"),
                     says("끝"))
        self.llm.add(TAYLOR, says(f"참고로:\n{PRODUCT_NOTE}\n1월 11일이 가능해요."))
        self.ask(ASKED)
        self.settle()
        for _, _, posted in self.posts():
            self.assertNotIn(PRODUCT_NOTE, posted)
            self.assertNotIn(MKT_NOTE, posted)
        for call in self.llm.of(CASEY):
            self.assertNotIn(PRODUCT_NOTE, everything(call))
        self.assertIn("1월 11일이 가능해요.", "\n".join(said_in(self.llm.of(CASEY)[1])))
        self.assertIn("1월 11일이에요.", self.conclusions()[0][2])

    def test_no_team_note_line_crosses_in_the_question(self):
        self.note("Marketing", MKT_NOTE)
        self.llm.add(CASEY, discusses(question=f"출시일을 언제로 할까요?\n{MKT_NOTE}", needed=f"출시일 하나\n{MKT_NOTE}"),
                     says("열었어요."), says("마케팅 입장"), concludes(), says("끝"))
        self.llm.add(TAYLOR, says("1월 11일이 가능해요."))
        self.ask("@Casey 출시일 정해 줘")
        self.settle()
        heard = everything(self.llm.of(TAYLOR)[0])
        self.assertIn("출시일을 언제로 할까요?", heard)
        self.assertNotIn(MKT_NOTE, heard)
        self.assertNotIn(MKT_NOTE, "\n".join(c for _, _, c in self.posts()))

    def test_a_reply_that_names_colleagues_gets_no_hand_off_line(self):
        self.llm.add(CASEY, says("Taylor 님 일정이 먼저예요."), concludes(), says("끝"))
        self.llm.add(TAYLOR, says("Casey 님 말대로 Nora가 볼게요."))
        self.ask(ASKED)
        self.settle()
        self.assertNotIn(NOT_HANDED, "\n".join(c for _, _, c in self.posts()))

    def test_a_failing_speaker_is_skipped_and_nothing_stops(self):
        note = {"text": "x"}
        self.llm.add(CASEY, says("마케팅 1"), says("마케팅 2"), says("마케팅 3"), concludes(), says("끝"))
        self.llm.add(TAYLOR, RuntimeError("boom"),
                     calls("team_note", note, "1"), calls("team_note", {"text": "y"}, "2"),
                     calls("team_note", {"text": "z"}, "3"),
                     (reply(text("절반만"), stop="refusal"), usage()))
        with self.assertLogs("bot.staff_runner", "ERROR"):
            msg = self.ask(ASKED)
            self.settle()
        self.assertEqual(self.rows(), [(CASEY, "discuss", "done"), (TAYLOR, "discuss", "failed"),
                                       (CASEY, "discuss", "done"), (TAYLOR, "discuss", "failed"),
                                       (CASEY, "discuss", "done"), (TAYLOR, "discuss", "failed"),
                                       (CASEY, "discuss", "done")])
        self.assertEqual(self.queue.paused(self.thread_of(msg)), "")
        self.assertNotIn(NOTICES["failures"].format(n=3), "\n".join(self.notices()))
        ((_, _, conclusion),) = self.conclusions()
        self.assertIn("Taylor(Product): (말하지 못했어요)", conclusion)

    def test_a_refused_chair_closes_the_discussion_with_the_reason(self):
        self.llm.add(CASEY, says("마케팅", usage(inp=3_000_000)))     # past Marketing's day budget
        self.llm.add(TAYLOR, says("개발 입장"))
        msg = self.ask(ASKED)
        self.settle()
        self.assertEqual([r[::2] for r in self.rows()],
                         [(CASEY, "done"), (TAYLOR, "done"), (CASEY, "refused_budget")])
        ((_, thread, conclusion),) = self.conclusions()
        self.assertEqual(thread, int(self.thread_of(msg)))
        for part in ("합의 못 함", "예산", "Taylor(Product): 개발 입장"):
            self.assertIn(part, conclusion)
        self.assertEqual(self.discussion().state, "closed")

    def test_a_person_writing_in_the_discussion_reaches_the_chair_and_keeps_the_order(self):
        def person_writes(kw):
            self.write_in(self.room(), "예산은 100만 원이에요")
            return says("개발 1")
        self.llm.add(CASEY, says("마케팅 1"), says("알겠어요."), concludes(), says("끝"))
        self.llm.add(TAYLOR, person_writes)
        self.ask(ASKED)
        self.settle()
        self.assertEqual([r[:2] for r in self.rows()],
                         [(CASEY, "discuss"), (TAYLOR, "discuss"), (CASEY, "ask"), (CASEY, "discuss")])
        self.assertEqual(len(self.conclusions()), 1)
        self.assertIn("예산은 100만 원이에요", everything(self.llm.of(CASEY)[-1]))

    def test_a_follow_up_in_the_persons_thread_reaches_the_chair_who_knows_the_conclusion(self):
        self.llm.add(CASEY, says("마케팅 1"), concludes(), says("끝"), says("글 일정 때문이에요."))
        self.llm.add(TAYLOR, says("개발 1"))
        msg = self.ask(ASKED)
        self.settle()
        self.write_in(self.thread_of(msg), "왜 그렇게 정했어?")
        self.settle()
        self.assertEqual([r[:2] for r in self.rows()][-1], (CASEY, "ask"))
        self.assertIn("출시일은 1월 11일이에요.", everything(self.llm.of(CASEY)[-1]))

    def discuss_after_a_web_hand_off(self):
        """Mika researched on the web and then sits in a discussion: the job's thread and that history before it."""
        web = (reply(server("server_tool_use"), server("web_search_tool_result"), text("경쟁사는 1월에 낸대요")),
               usage())
        self.llm.add(CASEY, assigns(MIKA, "경쟁사 조사", web="예"), says("맡겼어요."), says("조사가 왔어요."),
                     brings(MIKA), says("Mika를 불렀어요."), says("마케팅 2"), concludes(), says("끝"))
        self.llm.add(MIKA, web, says("경쟁사가 1월이라 앞당겨야 해요."), says("1월 4일이 좋아요."))
        self.llm.add(TAYLOR, says("개발 1"), says("개발 2"))
        msg = self.ask("@Casey 경쟁사 조사해 줘")
        self.settle()
        job = self.thread_of(msg)
        memory = StaffTurns(self.bot.settings.state_db)
        history = memory.messages(MIKA, f"web:{job}")
        self.write_in(job, "@Casey @Taylor 출시일을 의논해 주세요")
        self.settle()

        return memory, job, history

    def test_web_read_follows_discussion_lines(self):
        self.discuss_after_a_web_hand_off()
        self.assertEqual(self.order(), [CASEY, MIKA, TAYLOR, CASEY, MIKA, TAYLOR, CASEY])
        first, second = self.llm.of(MIKA)[1:]
        for call in (first, second):
            self.assertIn("할 일: 경쟁사 조사", everything(call))           # it reads its web history
            self.assertNotIn("web_search_tool_result", everything(call))    # as text: no server tool in this turn
            self.assertFalse({"web_search", "web_fetch"} & set(tools_of(call)))
        for handle in (MIKA, TAYLOR, CASEY):                                # who heard Mika has read the web too
            self.assertTrue(self.collab.outside_reads.seen(handle, self.speaking()[self.order().index(handle)].history),
                            handle)

    def test_a_discussion_never_writes_into_a_web_history(self):
        memory, job, history = self.discuss_after_a_web_hand_off()
        self.assertEqual(memory.messages(MIKA, f"web:{job}"), history)      # nothing was added to the web history
        self.assertTrue(memory.messages(MIKA, self.room()))                 # what it said is kept by the discussion
        self.assertIn("경쟁사가 1월이라 앞당겨야 해요.", everything(self.llm.of(MIKA)[-1]))

    def test_a_restart_keeps_one_conclusion(self):
        self.llm.add(CASEY, says("마케팅 1"), concludes(), says("끝"))
        self.llm.add(TAYLOR, says("개발 1"))
        self.ask(ASKED)
        self.settle()
        self.build()
        self.settle()
        self.assertEqual((len(self.conclusions()), len(self.speaking())), (1, 3))


class ToolTests(DiscussBase):
    """A lead opens the discussion itself."""

    def setUp(self):
        super().setUp()
        self.build()

    def test_a_leads_discussion_comes_back_to_it_as_a_result(self):
        self.llm.add(CASEY, discusses(), says("Product팀과 협의를 열었어요."), says("마케팅 1"), concludes(), says("끝"),
                     discusses(id_="o2"), says("1월 11일로 진행할게요."))
        self.llm.add(TAYLOR, says("개발 1"))
        msg = self.ask("@Casey 출시일 맞춰 줘")
        self.settle()

        self.assertEqual([r[:2] for r in self.rows()], [(CASEY, "ask"), (CASEY, "discuss"), (TAYLOR, "discuss"),
                                                        (CASEY, "discuss"), (CASEY, "result")])
        out, is_error = result_of(self.llm.of(CASEY)[1])
        self.assertFalse(is_error, out)
        self.assertIn("do NOT have the conclusion", out)
        self.assertIn("end your turn", out)
        job = int(self.thread_of(msg))
        first = next(c for who, t, c in self.posts() if who == CASEY_AS and t == job)
        self.assertIn("협의", first)
        self.assertNotIn(NOT_HANDED, first)
        self.assertEqual([t for _, t, _ in self.conclusions()], [job])
        self.assertNotIn(CONTINUE, self.conclusions()[0][2])                # it goes on by itself
        self.assertIn("출시일을 언제로 할까요?", "\n".join(said_in(self.llm.of(TAYLOR)[0])))
        self.assertIn("출시일 하나", "\n".join(said_in(self.llm.of(TAYLOR)[0])))
        given = "\n".join(said_in(self.llm.of(CASEY)[5]))
        for part in ("협의가 끝났어요", "출시일은 1월 11일이에요.", "개발 1"):
            self.assertIn(part, given)
        out, is_error = result_of(self.llm.of(CASEY)[6])     # the result turn does not open it again
        self.assertTrue(is_error)
        self.assertIn("already", out)
        self.assertIsNone(self.discussion(2))
        self.assertEqual(self.posts()[-1][:2], (CASEY_AS, job))

    def test_the_tools_list_other_leads_and_own_members_and_only_leads_have_them(self):
        from bot import staff
        for member in self.org.staff.values():
            names = [d["name"] for d in staff.tool_defs_for(member, self.org)]
            self.assertEqual(("discuss" in names, "conclude" in names), (member.is_lead, member.is_lead),
                             member.handle)
            self.assertEqual("bring" in names, member.handle in (CASEY, TAYLOR), member.handle)
        specs = {d["name"]: d["input_schema"]["properties"]
                 for d in staff.tool_defs_for(self.org.staff[CASEY], self.org)}
        self.assertEqual(specs["discuss"]["leads"]["items"]["enum"], [SEC, TAYLOR])
        self.assertEqual(specs["discuss"]["members"]["items"]["enum"], [MIKA, "@mkt-review"])
        self.assertEqual(specs["bring"]["member"]["enum"], [MIKA, "@mkt-review"])
        self.assertEqual(specs["conclude"]["outcome"]["enum"], ["합의", "사람 결정 필요", "합의 못 함"])

    def test_discuss_refusals_say_what_to_do_instead(self):
        self.llm.add(CASEY, discusses([NORA], id_="1"), says("."), discusses([CASEY], id_="2"), says("."),
                     discusses(members=[NORA], id_="3"), says("."), discusses(question=" ", id_="4"), says("."))
        for n in range(4):
            self.ask(f"@Casey 확인 {n}")
            self.settle()
        for call, part in ((1, TAYLOR), (3, TAYLOR), (5, MIKA), (7, "question")):
            out, is_error = result_of(self.llm.of(CASEY)[call])
            self.assertTrue(is_error, out)
            self.assertIn(part, out)
        self.assertIsNone(self.discussion(1))

    def test_a_request_turn_cannot_discuss(self):
        self.llm.add(CASEY, asks(), says("물었어요."), says("답이 왔어요."))
        self.llm.add(TAYLOR, discusses([CASEY]), says("1월 11일이에요."))
        self.ask("@Casey 확인해 줘")
        self.settle()
        out, is_error = result_of(self.llm.of(TAYLOR)[1])
        self.assertTrue(is_error)
        self.assertIn("decline_request", out)
        self.assertIsNone(self.discussion(1))

    def test_members_brought_by_the_opener_speak_right_after_it(self):
        self.llm.add(CASEY, discusses(members=[MIKA]), says("열었어요."))
        self.ask("@Casey 출시일 맞춰 줘")
        self.settle()
        self.assertEqual(self.order()[:3], [CASEY, MIKA, TAYLOR])


@mock.patch("bot.collab.POST_RETRY_WAIT", 0)
class UnwritableTests(DiscussBase):
    """A post a discussion cannot go on without fails: the person is told, and nothing hangs."""

    def setUp(self):
        super().setUp()
        self.build()

    def refusing(self, wanted, times: int = 1000, error=None) -> list:
        """Webhook posts for which `wanted(channel, text, thread)` holds raise `error` (NotFound) `times` times."""
        post, tries = self.messenger.post_as, []

        def post_as(channel, persona, text_, thread=None):
            if wanted(str(channel), text_, thread):
                tries.append(text_)
                if len(tries) <= times:
                    raise error or fd.NotFound(None, "Unknown Channel")
            return post(channel, persona, text_, thread)
        patcher = mock.patch.object(self.messenger, "post_as", post_as)
        patcher.start()
        self.addCleanup(patcher.stop)
        return tries

    def test_a_leads_channel_that_cannot_be_written_opens_nothing_and_the_person_is_told(self):
        tries = self.refusing(lambda channel, text_, thread: channel == LEADS)
        with self.assertLogs("bot.team_flow", "ERROR"):
            self.ask(ASKED)
            self.settle()
        self.assertEqual((self.rows(), self.discussion(), len(tries)), ([], None, 1))
        (notice,) = [n for n in self.notices() if "협의 스레드를 열지 못" in n]
        self.assertIn("채널 ID", notice)

    def test_a_leads_discussion_that_cannot_open_is_refused_and_leaves_no_hand_off(self):
        self.refusing(lambda channel, text_, thread: channel == LEADS and text_.startswith("협의를 열어요"))
        self.llm.add(CASEY, discusses(), says("열지 못했어요."))
        with self.assertLogs("bot.collab_tools", "ERROR"):
            self.ask("@Casey 출시일 맞춰 줘")
            self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[1])
        self.assertTrue(is_error)
        self.assertIn("Do not call discuss again", out)
        self.assertEqual((self.collab._where("1 = 1"), self.discussion()), ([], None))
        self.assertEqual([r[:2] for r in self.rows()], [(CASEY, "ask")])

    def test_a_speech_that_cannot_be_posted_closes_the_discussion_with_a_notice(self):
        tries = self.refusing(lambda channel, text_, thread: text_ == "개발 1")
        self.llm.add(CASEY, says("마케팅 1"))
        self.llm.add(TAYLOR, says("개발 1"))
        with self.assertLogs("bot.staff_runner", "WARNING"):
            msg = self.ask(ASKED)
            self.settle()
        self.assertEqual([r[::2] for r in self.rows()], [(CASEY, "done"), (TAYLOR, "failed")])
        self.assertEqual([r[1] for r in self.rows("staff, stop_reason")], ["", "post_failed"])
        self.assertEqual(len(tries), 1)
        ((_, thread, conclusion),) = self.conclusions()
        self.assertEqual(thread, int(self.thread_of(msg)))
        for part in ("합의 못 함", "협의 스레드에 글을 쓸 수 없어서", "채널 ID"):
            self.assertIn(part, conclusion)
        self.assertEqual((self.discussion().state, len(self.dms())), ("closed", 1))

    def test_a_speech_that_loses_the_connection_once_is_posted_on_the_next_try(self):
        self.refusing(lambda channel, text_, thread: text_ == "개발 1", times=1, error=ConnectionResetError())
        self.llm.add(CASEY, says("마케팅 1"), concludes(), says("끝"))
        self.llm.add(TAYLOR, says("개발 1"))
        with self.assertLogs("bot.collab", "WARNING"):
            self.ask(ASKED)
            self.settle()
        self.assertEqual([c for _, c in self.in_thread(self.room())].count("개발 1"), 1)
        self.assertIn("합의", self.conclusions()[0][2])

    def test_a_conclusion_that_cannot_be_posted_is_sent_to_the_person_by_dm(self):
        self.refusing(lambda channel, text_, thread: text_.startswith(f"**{RESULT}"))
        self.llm.add(CASEY, says("마케팅 1"), concludes(), says("끝"))
        self.llm.add(TAYLOR, says("개발 1"))
        with self.assertLogs("bot.discussion", "ERROR"):
            self.ask(ASKED)
            self.settle()
        (dm,) = self.dms()
        self.assertIn("출시일은 1월 11일이에요.", dm)
        self.assertEqual(self.discussion().state, "closed")


class AllTeams(DiscussBase):
    team_toml = ALL_ON

    def setUp(self):
        super().setUp()
        self.build()

    def test_speaking_order_is_fixed_and_each_speaker_has_read_what_was_said(self):
        self.llm.add(CASEY, says("c1"), says("c2"), concludes(), says("c3"))
        self.llm.add(TAYLOR, says("t1"), says("t2"))
        self.llm.add(JORDAN, says("j1"), says("j2"))
        self.ask("@Casey @Taylor @Jordan 토론해 주세요")
        self.settle()
        self.assertEqual(self.order(), [CASEY, TAYLOR, JORDAN, CASEY, TAYLOR, JORDAN, CASEY])
        second = "\n".join(said_in(self.llm.of(TAYLOR)[1]))
        for part in ("[@dev-lead · Jordan (Dev · Lead)] j1", "[@mkt-lead · Casey (Marketing · Lead)] c2"):
            self.assertIn(part, second)
        self.assertNotIn("] c1", second)      # heard on its first turn
        self.assertNotIn("] t1", second)      # its own
        first = "\n".join(said_in(self.llm.of(JORDAN)[0]))
        self.assertIn("] c1", first)
        self.assertIn("] t1", first)

    def test_member_and_speaking_turn_caps_hold(self):
        self.llm.add(CASEY, brings(MIKA), brings("@mkt-review", "b2"), says("c1"))
        self.llm.add(TAYLOR, brings(NORA), says("t1"))
        self.llm.add(JORDAN, brings("@dev1"), says("j1"))
        self.ask("@Casey @Taylor @Jordan @aljal 협의해 주세요")
        self.settle()
        out, is_error = result_of(self.llm.of(JORDAN)[1])
        self.assertTrue(is_error)
        self.assertIn("3", out)
        self.assertEqual(self.order()[:7], [CASEY, MIKA, "@mkt-review", TAYLOR, NORA, JORDAN, SEC])
        self.assertEqual(len(self.speaking()), 13)
        self.assertEqual(self.order()[-1], CASEY)
        self.assertEqual((self.discussion().state, self.discussion().outcome), ("closed", "합의 못 함"))
        self.assertEqual(len(self.conclusions()), 1)

    def test_a_fifth_lead_is_left_out_and_said(self):
        self.llm.add(CASEY, discusses([TAYLOR, JORDAN, SEC, "@infra-lead"]), says("."))
        self.ask("@Casey 맞춰 줘")
        self.settle()
        out, is_error = result_of(self.llm.of(CASEY)[1])
        self.assertTrue(is_error)
        self.assertIn("3", out)


class RestartTests(DiscussBase):
    """A process that died: turns are claimed and finished by hand, then a new bot starts on the same state db."""

    def speak(self, line: str = "한 말") -> Turn:
        turn = self.queue.claim(set(), {})
        self.collab.discussions.said(turn, line, False, True)
        self.queue.finish(turn.id, "done", 0.01)
        return turn

    def test_restart_mid_discussion_continues_from_the_same_speaker_once(self):
        self.stopped()
        self.ask(ASKED)
        self.speak("마케팅 1")
        self.collab.settle()
        self.assertEqual(self.rows("id"), [("D1-1",), ("D1-2",)])
        self.assertIsNotNone(self.queue.claim(set(), {}))      # Taylor's turn runs, the process dies
        self.llm.add(TAYLOR, says("개발 1"))
        self.llm.add(CASEY, concludes(), says("끝"))
        with self.assertLogs("bot.dispatcher", "INFO"):
            self.build()
            self.settle()
        self.assertEqual(self.rows("id, staff, status"),
                         [("D1-1", CASEY, "done"), ("D1-2", TAYLOR, "done"), ("D1-3", CASEY, "done")])
        self.assertEqual((len(self.llm.of(TAYLOR)), len(self.conclusions())), (1, 1))

    def test_restart_between_a_turn_and_the_next_one_adds_it_once(self):
        self.stopped()
        self.ask(ASKED)
        self.speak()                    # finished, and the process died before anything followed
        self.build()
        self.settle()
        self.build()
        self.settle()
        ids = [i for i, in self.rows("id")]
        self.assertEqual(ids, [f"D1-{n}" for n in range(1, 8)])

    def test_an_interrupted_turn_passes_to_the_next_speaker(self):
        self.stopped()
        self.ask(ASKED)
        turn = self.queue.claim(set(), {})
        self.queue.mark_side_effect(turn.id)      # bring ran, then the process died
        self.llm.add(TAYLOR, says("개발 1"))
        with self.assertLogs("bot.dispatcher", "INFO"):
            self.build()
            self.settle()
        self.assertEqual([r[::2] for r in self.rows()][:2], [(CASEY, "interrupted"), (TAYLOR, "done")])
        self.assertNotIn("이어서 하려면", "\n".join(self.notices()))
        self.assertEqual(len(self.conclusions()), 1)

    def test_a_paused_job_gets_no_speaking_turn_until_a_person_writes(self):
        self.stopped()
        msg = self.ask(ASKED)
        job = self.thread_of(msg)
        self.speak()
        self.queue.pause(job, "turn_cap")
        self.collab.settle()
        self.assertEqual(self.rows("id"), [("D1-1",)])
        self.queue.person_said(job)
        self.collab.settle()
        self.assertEqual(self.rows("id"), [("D1-1",), ("D1-2",)])

    def test_a_turn_refused_by_the_turn_cap_is_given_again(self):
        self.stopped()
        msg = self.ask(ASKED)
        job = self.thread_of(msg)
        self.speak()
        for _ in range(30):
            self.queue.count_staff_turn(job)
        self.collab.settle()
        self.collab.settle()
        self.assertEqual(self.rows("id, status"), [("D1-1", "done"), ("D1-2", "refused_cap")])
        self.queue.person_said(job)
        self.collab.settle()
        self.assertEqual(self.rows("id, status")[-1], ("D1-2.2", "queued"))
        self.assertEqual(self.queue.get("D1-2.2").staff, TAYLOR)


class DroppedTests(DiscussBase):
    """Nobody is left to conclude, or to run it for: the person was told a conclusion would come."""

    def setUp(self):
        super().setUp()
        self.stopped()
        msg = self.ask(ASKED)
        self.job = int(self.thread_of(msg))
        turn = self.queue.claim(set(), {})
        self.queue.finish(turn.id, "done", 0.01)

    def dropped_with(self, changes) -> str:
        org = self.collab.org()
        with mock.patch.object(self.collab, "org", lambda: dataclasses.replace(org, **changes(org))), \
                self.assertLogs("bot.discussion", "WARNING"):
            self.collab.settle()
            self.collab.settle()
        self.assertEqual((self.discussion().state, self.rows("id")), ("closed", [("D1-1",)]))
        (notice,) = [m.content for m in self.client.sent if m.content and "협의를 닫았어요" in m.content]
        (there,) = [m.content for m in self.client.posts_to(self.job) if m.content and "협의를 닫았어요" in m.content]
        self.assertEqual(there, notice)
        self.assertTrue(notice.startswith(f"<@{D_MINJI}> "), notice)
        return notice

    def test_a_chair_that_left_is_said_once_where_the_person_asked(self):
        notice = self.dropped_with(lambda org: {"staff": {h: s for h, s in org.staff.items() if h != CASEY}})
        self.assertIn("진행자(@mkt-lead)", notice)

    def test_a_requester_who_is_no_longer_an_owner_is_told_too(self):
        notice = self.dropped_with(lambda org: {"owners": tuple(o for o in org.owners if o != "@minji")})
        self.assertIn("owners", notice)


class StoredTests(DiscussBase):
    def setUp(self):
        super().setUp()
        self.build()

    def test_the_discussion_row_keeps_who_asked(self):
        self.ask(ASKED)
        self.settle()
        found = self.discussion()
        self.assertEqual((found.from_turn, found.requester, found.requester_user, found.chair),
                         ("", "@minji", D_MINJI, CASEY))
        self.assertEqual(found.speakers, [CASEY, TAYLOR])
        self.assertEqual({(t.requester, t.requester_user) for t in self.speaking()}, {("@minji", D_MINJI)})
        self.assertEqual(json.loads(json.dumps(found.speakers)), found.speakers)
