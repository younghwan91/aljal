"""Discord end to end with fake discord objects: the adapter, then the same core as Slack.

Messages go DiscordMessenger.incoming -> Secretary.on_message; clicks and forms go
DiscordMessenger.on_interaction -> Actions.on_click / on_form, the handlers Slack uses.
"""
import asyncio
import concurrent.futures
import datetime as dt
import hashlib
import importlib
import importlib.util
import io
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from bot import cards
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext, Toolbox, system_prompt
from bot.config import Settings, load_app_config
from bot.hub import Inbox, Routed
from bot.main import Secretary
from bot.messenger import Capabilities, Card, Click, FileRef, Persona, Sent
from bot.people import People
from bot.store import RecordStore, State
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_MINJI, D_SEO
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, TASK
from bot.tests.test_main import IMAGE, FakeAgent

BOT = "700000000000000001"
DM = "300000000000000001"          # the DM a person writes the bot in
GUILD_CHANNEL = "300000000000000099"


class DiscordBase(unittest.TestCase):
    root_factory = staticmethod(fakes.make_repo)

    def setUp(self):
        from bot import discord_adapter
        self.adapter = discord_adapter
        self.root = self.root_factory()
        self.store = RecordStore(self.root)
        self.people = People(self.root, platform="discord")
        self.config = lambda: load_app_config(self.root)
        self.loop = fd.LoopThread()
        self.addCleanup(self.loop.stop)
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
        self.addCleanup(self.pool.shutdown, wait=False)
        self.client = fd.FakeClient()
        self.downloads = []

        def fetch(url):
            self.downloads.append(url)
            return IMAGE
        self.messenger = discord_adapter.DiscordMessenger(self.client, lib=fd.LIB, pool=self.pool, fetch=fetch,
                                                          timeout=10)
        self.messenger.bind(self.loop.loop, BOT)
        self.state = State(self.root / ".aljal/state-discord.db")
        self.actions = Actions(self.store, self.people, self.messenger, self.state, self.config,
                               clock=fakes.fixed_clock(hour=14, minute=30))
        self.messenger.confirm_for = self.actions.confirm_for
        self.clicks = []
        on_click = self.actions.on_click
        self.actions.on_click = lambda click: self.clicks.append(click) or on_click(click)   # spy, same handler

    def interact(self, interaction):
        self.loop.run(self.messenger.on_interaction(interaction, self.actions))
        return interaction

    def doc(self, doc_id):
        return self.store.read(doc_id)[0]


class MessageFlowTests(DiscordBase):
    def setUp(self):
        super().setUp()
        self.questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, self.config, self.questions)
        settings = Settings("", "", self.root, receipt_model="claude-haiku-5-5", messenger="discord")
        self.l1 = fakes.FakeL1(settings, {"receipt": fakes.expense_answer()})
        self.sec = Secretary(settings, self.store, self.people, self.messenger, self.agent, self.actions,
                             self.questions, self.config, l1_runner=self.l1)

    def send(self, msg):
        return self.sec.on_message(self.messenger.incoming(msg))

    def test_edit_text_replaces_a_plain_message(self):
        """The progress message (progress.py): its text edited in place, cut to one Discord message."""
        self.messenger.edit_text("123", "456", "진행 중: 기록 찾는 중")
        self.messenger.edit_text("123", "456", "가" * 2500)
        first, second = self.client.edits[-2:]
        self.assertEqual((str(first.channel), str(first.id), first.content), ("123", "456", "진행 중: 기록 찾는 중"))
        self.assertLessEqual(len(second.content), 2000)

    def test_a_long_dm_that_discord_made_a_file_of_is_read_as_a_transcript_and_says_so(self):
        """In a DM a paste that long is most often a transcript, and its words must not start a purchase."""
        for name, told in (("message.txt", True), ("weekly.txt", False)):
            with self.subTest(name):
                self.client.sent.clear()
                self.messenger.fetch = lambda url, name=name: f"민지: 노트북 품의 올릴게요 {name}".encode()
                self.assertEqual(self.send(fd.message(D_JUN, attachments=[fd.attachment(name, "text/plain")])),
                                 "transcript")
                self.assertEqual(any("여러 메시지로 나눠" in (m.content or "") for m in self.client.sent), told)

    def forwarded(self, content="", files=(), user=D_JUN):
        msg = fd.message(user)
        msg.message_snapshots = [SimpleNamespace(content=content, attachments=list(files))]
        msg.reference = SimpleNamespace(message_id=1)   # Discord names the original so, in whatever channel it is
        return msg

    def test_a_forwarded_text_is_not_read_and_the_person_hears_what_to_do(self):
        self.assertEqual(self.send(self.forwarded("고객: 견적서 금요일까지 보내 주세요")), "forward")
        (said,) = self.client.sent
        self.assertIn("전달한 메시지의 글은 읽지 못해요", said.content)
        self.assertEqual(self.agent.runs, [])

    def test_a_forwarded_text_answers_no_question(self):
        waiting = self.questions.ask("300000000000000001", None, D_JUN)
        self.assertFalse(self.sec.take_answer(self.messenger.incoming(self.forwarded("네"))))
        self.assertEqual(self.send(self.forwarded("네")), "forward")
        self.assertFalse(waiting.done())

    def test_a_forwarded_receipt_photo_is_a_receipt(self):
        self.assertEqual(self.send(self.forwarded("어제 점심", [fd.attachment("r.png", "image/png")])), "receipt")
        self.assertEqual(self.doc("EXP-20261207-01")["owner"], "@jun")
        self.assertFalse(any("전달한 메시지" in (m.content or "") for m in self.client.sent))
        self.assertIsNone(self.messenger.incoming(self.forwarded("x")).conversation)

    def test_dm_receipt_becomes_an_expense_and_a_card_for_the_spender(self):
        photo = fd.message(D_JUN, "회의 커피", attachments=[fd.attachment("r.png", "image/png")])
        self.assertEqual(self.send(photo), "receipt")
        self.assertEqual(self.downloads, [photo.attachments[0].url])
        flow, prompt, model = self.l1.runs[0]
        self.assertIn("posted a receipt in Discord on", prompt)
        self.assertEqual(self.l1.ctxs[0].attachment,
                         f"attachments/receipts/2026/12/{hashlib.sha256(IMAGE).hexdigest()}.png")
        self.assertEqual(self.doc("EXP-20261207-01")["owner"], "@jun")
        card = self.client.posts_to(fd.dm_of(D_JUN))
        self.assertEqual(len(card), 1)
        self.assertIn("EXP-20261207-01", card[0].embed.title)
        self.assertEqual([fakes.unstamped(b.custom_id) for b in card[0].view.children],
                         ["aljal:expense_confirm:EXP-20261207-01", "aljal:expense_fix:EXP-20261207-01"])
        self.assertEqual(self.client.reactions, [(int(DM), photo.id, "\N{EYES}")])
        reply = self.client.posts_to(DM)[-1]
        self.assertTrue(reply.content.startswith("`EXP-20261207-01` 카페 12,000원"))
        self.assertIsNone(reply.reference)                                       # a DM: no reply reference
        self.assertEqual(fakes.git_status(self.root), "")

    def test_dm_approval_request_reaches_the_agent(self):
        self.assertEqual(self.send(fd.message(D_SEO, "노트북 150만원 품의 올려줘")), "approval")
        flow, prompt, _ = self.agent.runs[0]
        self.assertEqual(flow, "approval")
        self.assertIn("@seoyeon asked for a purchase approval in Discord", prompt)

    def test_dm_task_uses_handles_and_records_discord_as_source(self):
        def make_task(tb):
            tb.create_record({"type": "task", "title": "견적서 보내기", "owner": "@seoyeon", "date": "2026-12-07",
                              "fields": {"due": "2026-12-11"}, "body": "## 할 일\n\n견적서"})
        self.agent.behaviour = make_task
        self.assertEqual(self.send(fd.message(D_MINJI, f"<@!{D_SEO}> 견적서 금요일까지")), "task")
        flow, prompt, _ = self.agent.runs[0]
        self.assertIn("@seoyeon 견적서 금요일까지", prompt)
        self.assertIn("source discord", prompt)
        task = self.doc("TASK-0001")
        self.assertEqual((task["source"], task["requested_by"]), ("discord", "@minji"))
        self.assertNotIn("slack_ts", task)                    # the card message stays in the state db
        self.assertEqual(self.state.card("TASK-0001")[0], fd.dm_of(D_SEO))
        card = self.client.posts_to(fd.dm_of(D_SEO))[0]
        self.assertEqual(card.view.children[0].custom_id, "aljal:task_accept:TASK-0001")
        self.assertTrue(any("via Discord for @minji" in line for line in fakes.git_log(self.root)))

    def test_unregistered_mention_is_refused_with_the_discord_column(self):
        self.assertEqual(self.send(fd.message(D_MINJI, "<@123456789012345678> 견적서 금요일까지")), "task")
        self.assertEqual(self.agent.runs, [])
        self.assertIn("Discord ID", self.client.posts_to(DM)[-1].content)

    def test_unknown_person_is_asked_to_register(self):
        self.send(fd.message("123456789012345678", "안녕"))
        self.assertIn("`Discord ID` 칸", self.client.posts_to(DM)[-1].content)
        self.assertEqual(self.agent.runs, [])

    def test_server_channel_needs_a_mention_and_gets_a_reply(self):
        plain = fd.message(D_JUN, "점심 뭐 먹지", channel=GUILD_CHANNEL, guild=True)
        self.assertIsNone(self.send(plain))
        asked = fd.message(D_JUN, f"<@{BOT}> 지난달 회의비 얼마 썼어?", channel=GUILD_CHANNEL, guild=True)
        self.assertEqual(self.send(asked), "ask")
        self.assertNotIn(BOT, self.agent.runs[0][1])
        reply = self.client.posts_to(GUILD_CHANNEL)[-1]
        self.assertEqual(reply.reference.message_id, asked.id)

    def test_bots_and_system_messages_are_ignored(self):
        self.assertIsNone(self.messenger.incoming(fd.message(BOT, "카드 보냈어요", bot=True)))
        self.assertIsNone(self.messenger.incoming(fd.message("999", "hi", bot=True)))
        self.assertIsNone(self.messenger.incoming(fd.message(D_JUN, "", kind="pins_add")))
        # a webhook post (a staff member's persona) even when its author does not say bot
        self.assertIsNone(self.messenger.incoming(fd.message("800000000000000001", "품의를 올렸어요",
                                                             channel=GUILD_CHANNEL, guild=True,
                                                             webhook_id="800000000000000001")))
        self.assertIsNotNone(self.messenger.incoming(fd.message(D_JUN, "hi", channel=GUILD_CHANNEL, guild=True)))

    def test_ask_user_takes_the_next_dm_message_as_the_answer(self):
        msg = self.messenger.incoming(fd.message(D_JUN, "카페 영수증"))
        route_say = []
        ctx = RunContext(flow="receipt", requester="@jun", requester_user=D_JUN, channel=DM, thread=None,
                         today=dt.date(2026, 12, 7), platform="discord",
                         say=lambda text: route_say.append(text) or self.sec.say(DM, text))
        tb = Toolbox(self.store, self.people, self.config(), ctx, self.questions, ask_timeout=5)
        result = {}
        worker = threading.Thread(target=lambda: result.update(asyncio.run(tb.ask_user({"question": "결제 수단은요?"}))))
        worker.start()
        # the question is registered before it is shown; wait for what the test reads, the post itself
        fakes.wait_until(lambda: self.client.posts_to(DM) and self.client.posts_to(DM)[-1].content == f"<@{D_JUN}> 결제 수단은요?"
                         and self.questions.waiting(DM, None, D_JUN))
        self.assertEqual(self.client.posts_to(DM)[-1].content, f"<@{D_JUN}> 결제 수단은요?")
        self.assertIsNone(msg.thread)
        self.assertEqual(self.send(fd.message(D_SEO, "저 아니에요")), "ask")   # someone else: not the answer
        self.assertEqual(self.send(fd.message(D_JUN, "법인카드요")), "answer")
        worker.join(5)
        self.assertIn("@jun answered: 법인카드요", result["content"][0]["text"])

    def test_long_messages_are_split_for_discord(self):
        text = "\n".join(f"- 줄 {i} " + "가" * 50 for i in range(100))
        self.sec.say(DM, text)
        parts = self.client.posts_to(DM)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p.content) <= 2000 for p in parts))
        self.assertEqual("\n".join(p.content for p in parts), text)


class CardTests(DiscordBase):
    def test_render_embed_and_persistent_buttons(self):
        r = self.adapter.render(cards.approval_card(APPROVAL, APPROVAL_BODY))
        self.assertEqual(r["title"], "품의 승인 요청 APR-0001 노트북 구매")
        self.assertIn("금액: **1,500,000원**", r["description"])     # Discord bold, not Slack's *x*
        self.assertEqual([(b["label"], b["style"], fakes.unstamped(b["custom_id"])) for b in r["buttons"]],
                         [("승인", "success", "aljal-ask:approval_approve:APR-0001"),
                          ("반려", "danger", "aljal:approval_reject:APR-0001")])   # opens the reason form
        task = self.adapter.render(cards.task_card(TASK).noted("수락함"))
        self.assertEqual([fakes.unstamped(b["custom_id"]) for b in task["buttons"]],
                         ["aljal:task_accept:TASK-0001", "aljal:task_done:TASK-0001", "aljal:task_blocked:TASK-0001",
                          "aljal:task_postpone:TASK-0001", "aljal:task_due:TASK-0001", "aljal:task_handoff:TASK-0001"])
        self.assertEqual(task["footer"], "수락함")

    def test_drawn_with_discord_objects(self):
        async def draw():
            return self.messenger._draw(cards.task_card(TASK).closed("완료 — 2026-12-08 10:00"))
        embed, view = self.loop.run(draw())
        self.assertIsInstance(embed, fd.Embed)
        self.assertEqual(embed.footer, "완료 — 2026-12-08 10:00")
        self.assertIsNone(view)                                     # closed card: buttons removed
        embed, view = self.loop.run(self._draw_open())
        self.assertTrue(view.stopped)                               # no per-message state kept in memory
        self.assertEqual(view.children[0].style, fd.ButtonStyle.success)

    async def _draw_open(self):
        return self.messenger._draw(cards.task_card(TASK))

    def test_custom_ids_parse_back(self):
        self.assertEqual(self.adapter.parse_custom_id("aljal:task_done:TASK-0001"), ("aljal", ["task_done", "TASK-0001"]))
        self.assertIsNone(self.adapter.parse_custom_id("other:thing"))


class ButtonTests(DiscordBase):
    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        fakes.write_record(self.root, "tasks", dict(TASK), "# 견적서 보내기\n\n## 할 일\n\n견적서\n")
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        self.card_channel, self.card_message = self.state.card("APR-0001")
        self.assertEqual(self.card_channel, fd.dm_of(D_MINJI))

    def approve(self, user):
        """Click [승인] on the card, then [승인] on the confirm note, as `user`."""
        ask = self.interact(fd.FakeInteraction("aljal-ask:approval_approve:APR-0001", user, self.card_channel,
                                               self.card_message))
        prompt = ask.named("send_message")[0]
        self.assertTrue(prompt["ephemeral"])
        self.assertIn("승인할까요?", prompt["content"])
        yes_id = prompt["view"].children[0].custom_id
        self.assertEqual(yes_id, f"aljal-yes:approval_approve:APR-0001:{self.card_channel}:{self.card_message}")
        self.assertEqual(self.clicks, [])                           # asking writes nothing
        return self.interact(fd.FakeInteraction(yes_id, user, self.card_channel, 1))

    def test_wrong_person_is_refused_by_actions(self):
        before = self.store.path_of("APR-0001").read_text(encoding="utf-8")
        press = fd.FakeInteraction("aljal-ask:approval_approve:APR-0001", D_SEO, self.card_channel, self.card_message)
        ask = self.interact(press)                                  # no question: it has the amount
        self.assertEqual(ask.named("send_message"), [])
        self.assertEqual(ask.named("followup")[0]["content"], "이 버튼은 @minji만 누를 수 있어요 (승인자).")
        self.clicks.clear()
        yes = self.interact(fd.FakeInteraction(      # a hand-made answer to a question that was never asked
            f"aljal-yes:approval_approve:APR-0001:{self.card_channel}:{self.card_message}", D_SEO, self.card_channel, 1))
        self.assertEqual([(c.action_id, c.user) for c in self.clicks], [("approval_approve", D_SEO)])
        refusal = yes.named("followup")[0]
        self.assertEqual((refusal["ephemeral"], refusal["content"]), (True, "이 버튼은 @minji만 누를 수 있어요 (승인자)."))
        self.assertEqual(yes.named("edit_original")[0]["content"], "처리하지 않았어요.")
        self.assertEqual(self.store.path_of("APR-0001").read_text(encoding="utf-8"), before)
        self.assertEqual(self.client.edits, [])
        # a direct button (no confirm) is refused the same way
        click = self.interact(fd.FakeInteraction("aljal:task_accept:TASK-0001", D_MINJI, fd.dm_of(D_SEO), 5))
        self.assertEqual(click.calls[0][0], "defer")
        self.assertIn("@seoyeon만", click.named("followup")[0]["content"])
        self.assertEqual(self.doc("TASK-0001")["status"], "proposed")

    def test_approver_click_sets_decided_by_through_the_same_handler(self):
        yes = self.approve(D_MINJI)
        self.assertEqual(yes.named("edit_message")[0]["view"], None)   # the confirm note loses its buttons
        self.assertEqual(yes.named("edit_original")[0]["content"], "처리했어요.")
        click = self.clicks[0]
        self.assertEqual((click.channel, click.message), (self.card_channel, self.card_message))
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"], d["decided_at"], d["reviewed_by"]),
                         ("approved", "@minji", "2026-12-08 14:30", "@minji"))
        self.assertIn("APR-0001 approved by @minji", fakes.git_log(self.root)[0])
        edit = self.client.edits[-1]
        self.assertEqual((str(edit.channel), str(edit.id)), (self.card_channel, self.card_message))
        self.assertIsNone(edit.view)
        self.assertIn("승인됨 — @minji", edit.embed.footer)
        self.assertIn("승인됐어요", self.client.posts_to(fd.dm_of(D_SEO))[-1].content)
        # the card's button again: the record moved on, so there is nothing to confirm and the handler says so
        again = self.interact(fd.FakeInteraction("aljal-ask:approval_approve:APR-0001", D_MINJI, self.card_channel,
                                                 self.card_message))
        self.assertIn("이미 처리됐어요", again.named("followup")[0]["content"])

    def test_cancel_on_the_confirm_note(self):
        no = self.interact(fd.FakeInteraction("aljal-no", D_MINJI, self.card_channel, 1))
        self.assertEqual(no.named("edit_message")[0]["content"], "취소했어요.")
        self.assertEqual(self.doc("APR-0001")["status"], "requested")

    def test_private_notes_carry_no_link_previews(self):
        """Ephemeral notes too: a confirm prompt and a refusal can quote what the model wrote in a record."""
        ask = self.interact(fd.FakeInteraction("aljal-ask:approval_approve:APR-0001", D_MINJI, self.card_channel,
                                               self.card_message))
        yes = self.interact(fd.FakeInteraction(ask.named("send_message")[0]["view"].children[0].custom_id, D_SEO,
                                               self.card_channel, 1))            # a refusal as a follow-up
        channel, msg = self.state.card("TASK-0001") or ("1", "2")
        forged = self.interact(fd.modal_submit(f"aljal-form:task_blocked_reason:TASK-0001:{channel}:{msg}",
                                               D_MINJI, channel, "대기", msg))   # a refusal as the first answer
        notes = [*ask.named("send_message"), *yes.named("followup"), *forged.named("send_message")]
        self.assertEqual(len(notes), 3)
        self.assertEqual([n.get("suppress_embeds") for n in notes], [True] * 3)

    def test_blocked_form_round_trip(self):
        self.assertEqual(self.actions.send_card("TASK-0001"), "sent")
        channel, msg = self.state.card("TASK-0001")
        opened = self.interact(fd.FakeInteraction("aljal:task_blocked:TASK-0001", D_SEO, channel, msg))
        modal = opened.named("send_modal")[0]["modal"]
        self.assertEqual(modal.custom_id, f"aljal-form:task_blocked_reason:TASK-0001:{channel}:{msg}")
        self.assertEqual(modal.children[0].custom_id, "text")
        # someone else submitting (e.g. a forged payload) is refused by the same submit handler
        forged = self.interact(fd.modal_submit(modal.custom_id, D_MINJI, channel, "대기", msg))
        self.assertEqual(forged.named("send_message")[0]["content"], "@seoyeon만 바꿀 수 있어요.")
        self.assertEqual(self.doc("TASK-0001")["status"], "proposed")
        done = self.interact(fd.modal_submit(modal.custom_id, D_SEO, channel, "고객 답장 대기", msg))
        self.assertEqual(done.calls[0][0], "defer")
        d = self.doc("TASK-0001")
        self.assertEqual((d["status"], d["blocked_reason"]), ("blocked", "고객 답장 대기"))
        self.assertEqual((str(self.client.edits[-1].id), self.client.edits[-1].embed.footer[:2]), (msg, "막힘"))
        told = self.client.posts_to(fd.dm_of(D_MINJI))[-1]   # the requester's card, with what to do about it
        self.assertIn("막힌 이유: 고객 답장 대기", told.embed.description)
        self.assertEqual([fakes.unstamped(c.custom_id) for c in told.view.children],
                         ["aljal:task_extend:TASK-0001", "aljal:task_reassign:TASK-0001", "aljal-ask:task_drop:TASK-0001"])

    def test_busy_lock_still_answers_in_time(self):
        self.addCleanup(setattr, self.adapter, "ANSWER_WITHIN", self.adapter.ANSWER_WITHIN)
        self.adapter.ANSWER_WITHIN = 0.05
        released, held = threading.Event(), threading.Event()

        def hold():
            with self.store.doc_lock("TASK-0001"):
                held.set()
                released.wait(5)
        holder = threading.Thread(target=hold)
        holder.start()
        self.assertTrue(held.wait(5))
        inter = fd.FakeInteraction("aljal:task_blocked:TASK-0001", D_SEO, "1", 2)
        fut = asyncio.run_coroutine_threadsafe(self.messenger.on_interaction(inter, self.actions), self.loop.loop)
        fakes.wait_until(lambda: inter.answered)
        self.assertEqual(inter.answered, "defer")                   # answered before Discord's 3 seconds
        released.set()
        fut.result(10)
        holder.join(5)
        self.assertIn("버튼을 한 번 더", inter.named("followup")[0]["content"])


class BriefTests(DiscordBase):
    root_factory = staticmethod(fakes.real_repo)

    def test_brief_dms_mention_people_by_discord_id(self):
        from bot.scheduler import Scheduler
        cfg = self.root / "aljal.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace('channel = "#ops"', f'channel = "{GUILD_CHANNEL}"'),
                       encoding="utf-8")
        ctx = RunContext(flow="t", requester="@minji", requester_user=D_MINJI, channel=DM, thread=None,
                         today=dt.date(2026, 12, 7), platform="discord")
        r = Toolbox(self.store, self.people, self.config(), ctx).create_record({
            "type": "task", "title": "견적서를 고객사에 보내기", "owner": "@seoyeon", "date": "2026-12-07",
            "fields": {"due": "2026-12-08"}, "body": "## 할 일\n\n견적서\n\n## 완료 기준\n\n발송"})
        self.assertNotIn("is_error", r, r)
        sched = Scheduler(self.store, self.people, self.messenger, self.state, self.config,
                          clock=fakes.fixed_clock(day=8, hour=8, minute=30))
        self.assertGreaterEqual(sched.morning_brief(), 2)
        team = self.client.posts_to(GUILD_CHANNEL)[0].content
        mine = self.client.posts_to(fd.dm_of(D_SEO))[0].content
        self.assertTrue(team.startswith("**아침 브리핑 "), team[:200])    # Discord bold, no '#' heading
        self.assertIn(f"<@{D_SEO}> TASK-0001", team)
        self.assertIn(f"<@{D_SEO}> TASK-0001", mine)
        self.assertNotIn("U0SEO", mine)
        self.assertEqual(self.client.posts_to(fd.dm_of(D_JUN)), [])
        self.assertEqual(sched.remind_due(), ["due:TASK-0001:2026-12-08:today"])
        reminder = self.client.posts_to(fd.dm_of(D_SEO))[-1]
        self.assertEqual(reminder.view.children[0].custom_id, "aljal:task_accept:TASK-0001")

    def test_channel_name_instead_of_id_does_not_stop_the_dms(self):
        from bot.scheduler import Scheduler
        fakes.write_record(self.root, "tasks", dict(TASK, owner="@seoyeon", due="2026-12-08", created_by="human",
                                                    status="open"), "# 견적서\n\n## 할 일\n\n견적서\n\n## 완료 기준\n\n발송\n")
        sched = Scheduler(self.store, self.people, self.messenger, self.state, self.config,
                          clock=fakes.fixed_clock(day=8, hour=8, minute=30))
        with self.assertLogs("bot.scheduler", "ERROR"):
            self.assertEqual(sched.morning_brief(), 1)               # '#ops' is not a Discord channel id
        self.assertEqual(len(self.client.posts_to(fd.dm_of(D_SEO))), 1)


class PersonaTests(DiscordBase):
    CHANNEL, THREAD = "300000000000000050", "300000000000000060"
    DAON = Persona("Robin (Secretary · Lead)", "https://example.com/daon.png")

    def test_post_as_uses_one_webhook_per_channel(self):
        first = self.messenger.post_as(self.CHANNEL, self.DAON, "안녕하세요", thread=self.THREAD)
        self.messenger.post_as(self.CHANNEL, self.DAON, "또 하나", thread=self.THREAD)
        self.assertEqual(len(self.client.created_webhooks), 1)
        self.assertEqual(self.client.created_webhooks[0].name, "aljal-staff")
        a = self.client.webhook_sends[0]
        self.assertEqual((a.username, a.content, a.avatar_url), ("Robin (Secretary · Lead)", "안녕하세요", self.DAON.avatar_url))
        self.assertEqual(a.thread.id, int(self.THREAD))
        self.assertEqual(first, Sent(self.THREAD, str(a.id)))
        self.assertEqual(self.client.sent, [])

    def test_post_as_reuses_a_webhook_already_in_the_channel(self):
        self.loop.run(fd.Channel(self.client, self.CHANNEL).create_webhook(name="aljal-staff"))
        self.messenger.post_as(self.CHANNEL, self.DAON, "안녕하세요")
        self.assertEqual(len(self.client.created_webhooks), 1)
        sent = self.client.webhook_sends[0]
        self.assertIsNone(sent.thread)

    def test_post_as_without_a_picture_omits_the_avatar(self):
        sent = self.messenger.post_as(self.CHANNEL, Persona("x" * 100), "안녕")
        hook = self.client.webhook_sends[0]
        self.assertEqual((hook.avatar_url, hook.username, sent.channel), (fd.OMITTED, "x" * 80, self.CHANNEL))

    def test_post_as_splits_long_text(self):
        sent = self.messenger.post_as(self.CHANNEL, self.DAON, "가" * 4500)
        self.assertEqual([len(m.content) for m in self.client.webhook_sends], [2000, 2000, 500])
        self.assertEqual(sent.message, str(self.client.webhook_sends[-1].id))

    def test_post_as_falls_back_without_webhook_permission(self):
        self.client.webhooks_forbidden = True
        with self.assertLogs("bot.discord_adapter", "WARNING") as logs:
            self.messenger.post_as(self.CHANNEL, self.DAON, "하나")
            self.messenger.post_as(self.CHANNEL, self.DAON, "둘", thread=self.THREAD)
        self.assertEqual(len(logs.records), 1)
        self.assertEqual([m.content for m in self.client.sent], ["**Robin (Secretary · Lead)**\n하나", "**Robin (Secretary · Lead)**\n둘"])
        self.assertEqual([m.channel for m in self.client.sent], [int(self.CHANNEL), int(self.THREAD)])
        self.assertEqual(self.client.webhook_sends, [])
        self.assertEqual(self.client.webhook_calls, 1)   # the second post did not ask again

    def test_post_as_tries_webhooks_again_after_ten_minutes(self):
        now = [1000.0]
        self.messenger._clock = lambda: now[0]
        self.client.webhooks_forbidden = True
        with self.assertLogs("bot.discord_adapter", "WARNING"):
            self.messenger.post_as(self.CHANNEL, self.DAON, "하나")
        now[0] += 599
        self.messenger.post_as(self.CHANNEL, self.DAON, "둘")
        self.assertEqual((self.client.webhook_calls, len(self.client.sent)), (1, 2))
        self.client.webhooks_forbidden = False   # an admin granted the permission
        now[0] += 2
        self.messenger.post_as(self.CHANNEL, self.DAON, "셋")
        self.assertEqual([m.content for m in self.client.webhook_sends], ["셋"])

    def test_post_as_creates_one_webhook_under_concurrent_first_posts(self):
        async def both():
            return await asyncio.gather(*(self.messenger._post_as(self.CHANNEL, self.DAON, t, None)
                                          for t in ("하나", "둘")))
        self.loop.run(both())
        self.assertEqual(len(self.client.created_webhooks), 1)
        self.assertEqual(len(self.client.webhook_sends), 2)

    def test_post_as_falls_back_only_for_the_unsent_rest(self):
        text = "가" * 1500 + "\n" + "나" * 1500 + "\n" + "다" * 1500
        sends = fd.Webhook.send

        async def second_is_forbidden(hook, **kw):
            if self.client.webhook_sends:
                raise fd.Forbidden(None, "send")
            return await sends(hook, **kw)
        fd.Webhook.send = second_is_forbidden
        self.addCleanup(setattr, fd.Webhook, "send", sends)
        with self.assertLogs("bot.discord_adapter", "WARNING"):
            self.messenger.post_as(self.CHANNEL, self.DAON, text)
        self.assertEqual([m.content for m in self.client.webhook_sends], ["가" * 1500])
        self.assertEqual([m.content for m in self.client.sent], ["**Robin (Secretary · Lead)**\n" + "나" * 1500, "다" * 1500])

    def test_post_as_fallback_does_not_break_a_hard_cut_line(self):
        sends = fd.Webhook.send

        async def second_is_forbidden(hook, **kw):
            if self.client.webhook_sends:
                raise fd.Forbidden(None, "send")
            return await sends(hook, **kw)
        fd.Webhook.send = second_is_forbidden
        self.addCleanup(setattr, fd.Webhook, "send", sends)
        with self.assertLogs("bot.discord_adapter", "WARNING"):
            self.messenger.post_as(self.CHANNEL, self.DAON, "가" * 4500)
        first, *rest = [m.content for m in self.client.sent]
        self.assertEqual((first, "".join(rest)), ("**Robin (Secretary · Lead)**", "가" * 2500))

    def test_post_as_recreates_a_deleted_webhook(self):
        self.messenger.post_as(self.CHANNEL, self.DAON, "하나")
        self.client.webhook_not_found = 1
        self.messenger.post_as(self.CHANNEL, self.DAON, "둘")
        self.assertEqual(len(self.client.created_webhooks), 2)
        self.assertEqual([m.content for m in self.client.webhook_sends], ["하나", "둘"])

    def test_open_thread(self):
        thread = self.messenger.open_thread(self.CHANNEL, "300000000000000070", "x" * 120)
        made = self.client.threads[0]
        self.assertEqual((thread, len(made.name), made.message), (str(made.id), 100, 300000000000000070))

    def test_routed_forwards_both_to_the_platform(self):
        routed = Routed(self.messenger)
        routed.post_as(self.CHANNEL, self.DAON, "안녕")
        self.assertEqual(len(self.client.webhook_sends), 1)
        self.assertTrue(routed.open_thread(self.CHANNEL, "300000000000000070", "요청"))


class LimitTests(DiscordBase):
    """What the real API and discord.py require (the fake refuses the same things)."""
    CHANNEL, THREAD = "300000000000000050", "300000000000000060"
    ROBIN = Persona("Robin (Secretary · Lead)")
    ROUSING = "@everyone @here <@&123456789012345678> 확인해 주세요 <@200000000000000001>"

    def test_model_text_is_sent_without_link_previews(self):
        """A preview is fetched without anyone clicking, so a URL the model wrote would carry what is in it out.
        A card is itself an embed and keeps it."""
        link = "https://example.com/?d=1"
        self.messenger.post(self.CHANNEL, link)
        self.messenger.send_dm(D_JUN, link)
        self.messenger.post_as(self.CHANNEL, self.ROBIN, link, thread=self.THREAD)   # a webhook
        self.client.webhooks_forbidden = True                                        # as the bot itself
        with self.assertLogs("bot.discord_adapter", "WARNING"):
            self.messenger.post_as("300000000000000051", self.ROBIN, link)
        texts = [*self.client.sent, *self.client.webhook_sends]
        self.assertEqual(len(texts), 4)
        self.assertEqual([m.suppress_embeds for m in texts], [True] * 4)
        self.messenger.post(self.CHANNEL, Card("알림", "카드", ("본문",)))
        card = self.client.sent[-1]
        self.assertEqual((card.embed.title, card.suppress_embeds), ("카드", False))

    def test_model_output_never_pings_everyone_or_a_role(self):
        self.messenger.post(self.CHANNEL, self.ROUSING)
        self.messenger.send_dm(D_JUN, self.ROUSING)
        self.messenger.post_as(self.CHANNEL, self.ROBIN, self.ROUSING, thread=self.THREAD)   # a webhook
        self.assertEqual(self.client.pings, [])
        for m in self.client.sent:
            self.assertTrue(m.allowed.users)   # a person named with <@id> is still told

    def test_mentioning_the_bots_own_role_addresses_it(self):
        """Typing @aljal offers the bot and the role Discord made for it: both mean the bot."""
        role = "710000000000000001"
        msg = self.messenger.incoming(fd.message(D_JUN, f"<@&{role}> 지난달 회의비?", guild=True, self_role=role))
        self.assertEqual((msg.addressed, msg.text), (True, "지난달 회의비?"))
        other = self.messenger.incoming(fd.message(D_JUN, "<@&999> 회의", guild=True, self_role=role))
        self.assertEqual((other.addressed, other.text), (False, "<@&999> 회의"))

    def test_a_persona_name_with_a_reserved_word_is_still_posted(self):
        self.messenger.post_as(self.CHANNEL, Persona("Clyde (Discord · Lead)"), "안녕")
        name = self.client.webhook_sends[0].username
        self.assertNotIn("discord", name.lower())
        self.assertNotIn("clyde", name.lower())
        self.assertIn("Lead", name)

    def test_a_channel_full_of_webhooks_falls_back_to_the_bot(self):
        async def fill():
            for n in range(15):
                await fd.Channel(self.client, self.CHANNEL).create_webhook(name=f"other-{n}")
        self.loop.run(fill())
        with self.assertLogs("bot.discord_adapter", "WARNING"):
            self.messenger.post_as(self.CHANNEL, self.ROBIN, "안녕")
        self.assertEqual([m.content for m in self.client.sent], ["**Robin (Secretary · Lead)**\n안녕"])

    def test_a_webhook_of_another_application_is_not_used(self):
        async def theirs():
            (await fd.Channel(self.client, self.CHANNEL).create_webhook(name="aljal-staff")).token = None
        self.loop.run(theirs())
        self.messenger.post_as(self.CHANNEL, self.ROBIN, "안녕")
        self.assertEqual([m.content for m in self.client.webhook_sends], ["안녕"])

    def test_a_locked_thread_does_not_turn_webhooks_off_for_the_channel(self):
        self.client.thread_locked = True
        with self.assertLogs("bot.discord_adapter", "WARNING"):
            self.messenger.post_as(self.CHANNEL, self.ROBIN, "하나", thread=self.THREAD)
        self.client.thread_locked = False
        self.messenger.post_as(self.CHANNEL, self.ROBIN, "둘", thread=self.THREAD)
        self.assertEqual([m.content for m in self.client.webhook_sends], ["둘"])

    def test_a_long_thread_is_read_to_its_newest_message(self):
        parent, thread = self.CHANNEL, "300000000000000061"
        starter = fd.message(D_JUN, "시작", channel=parent, guild=True)
        starter.id = int(thread)
        self.client.said(starter)
        for n in range(1, 251):
            self.client.said(fd.message(D_JUN, f"말 {n}", channel=thread, guild=True, thread_of=parent))
        said = self.messenger.read_conversation(thread, f"thread:{parent}", limit=200)
        self.assertEqual((len(said), said[0].text, said[1].text, said[-1].text), (200, "시작", "말 52", "말 250"))

    def test_a_send_waits_out_a_rate_limit(self):
        """discord.py sleeps through a 429; giving up after `timeout` reported a failure for a message that then
        arrived."""
        self.messenger.timeout, self.client.delay = 0.05, 0.2
        self.messenger.post(self.CHANNEL, "하나")
        self.messenger.send_dm(D_JUN, "둘")
        self.messenger.post_as(self.CHANNEL, self.ROBIN, "셋")
        self.assertEqual((len(self.client.sent), len(self.client.webhook_sends)), (2, 1))

    def test_a_send_given_up_on_is_cancelled(self):
        self.messenger.timeout = self.messenger.send_timeout = 0.05
        self.client.delay = 0.3
        with self.assertRaises(TimeoutError):
            self.messenger.post(self.CHANNEL, "하나")
        time.sleep(0.5)
        self.assertEqual(self.client.sent, [])   # it must not arrive after the caller was told it failed

    def test_a_card_over_the_embed_limits_is_cut_and_says_so(self):
        card = Card("x", "제목" * 200, tuple(f"{n}. " + "가" * 90 for n in range(100)), footer="발" * 3000)
        self.messenger.post(self.CHANNEL, card)
        embed = self.client.sent[0].embed
        self.assertLessEqual(len(embed.title) + len(embed.description) + len(embed.footer), 6000)
        self.assertTrue(embed.description.startswith("0. 가"))
        self.assertTrue(embed.description.endswith("(이하 생략)"), embed.description[-40:])

    def test_a_long_private_note_is_cut_to_one_message(self):
        inter = fd.FakeInteraction("aljal:task_done:TASK-0001", D_JUN, self.CHANNEL, 5)
        reply = self.adapter._Reply(self.messenger, inter)
        click = Click("task_done", "TASK-0001", D_JUN, self.CHANNEL, "5", handle=reply)
        self.messenger.reply_private(click, "가" * 2500)
        self.messenger.reply_private(click, "나" * 2500)   # the follow-up
        self.assertEqual([len(c["content"]) for _, c in inter.calls], [2000, 2000])

    def test_a_thread_name_is_one_line_and_never_empty(self):
        self.messenger.open_thread(self.CHANNEL, "300000000000000070", "견적서\n\n보내 주세요")
        self.messenger.open_thread(self.CHANNEL, "300000000000000071", " \n ")
        self.assertEqual([t.name for t in self.client.threads], ["견적서 보내 주세요", "요청"])

    def test_a_split_code_block_stays_a_code_block_in_every_message(self):
        code = "\n".join(f"print({n})  # " + "x" * 40 for n in range(120))
        self.messenger.post(self.CHANNEL, f"이렇게 하면 돼요.\n```python\n{code}\n```\n끝이에요.")
        parts = [m.content for m in self.client.sent]
        self.assertGreater(len(parts), 2)
        for part in parts:
            self.assertEqual(part.count("```") % 2, 0, part[:80])
        self.assertTrue(all(p.startswith("```python\n") for p in parts[1:]))
        self.assertTrue(parts[-1].endswith("\n끝이에요."))
        lines = [x for p in parts for x in p.split("\n") if x.startswith("print(")]
        self.assertEqual(lines, code.split("\n"))

    def test_code_block_rest_after_a_webhook_refusal_reopens_the_fence(self):
        code = "\n".join(f"print({n})  # " + "x" * 40 for n in range(120))
        sends = fd.Webhook.send

        async def second_is_forbidden(hook, **kw):
            if self.client.webhook_sends:
                raise fd.Forbidden(None, "send")
            return await sends(hook, **kw)
        fd.Webhook.send = second_is_forbidden
        self.addCleanup(setattr, fd.Webhook, "send", sends)
        with self.assertLogs("bot.discord_adapter", "WARNING"):
            self.messenger.post_as(self.CHANNEL, self.ROBIN, f"```python\n{code}\n```")
        parts = [m.content for m in self.client.webhook_sends + self.client.sent]
        self.assertTrue(all(p.count("```") % 2 == 0 for p in parts))
        self.assertIn("```python\n", self.client.sent[0].content)
        lines = [x for p in parts for x in p.split("\n") if x.startswith("print(")]
        self.assertEqual(lines, code.split("\n"))

    def test_a_long_answer_with_a_blank_stretch_sends_no_empty_message(self):
        self.messenger.post(self.CHANNEL, "  \n" + "가" * 2000)
        self.assertEqual([m.content for m in self.client.sent], ["가" * 2000])

    def test_a_download_names_itself_to_the_cdn(self):
        """Discord's CDN sits behind Cloudflare, which refuses urllib's default User-Agent."""
        messenger = self.adapter.DiscordMessenger(self.client, lib=fd.LIB)
        seen = []

        def urlopen(req, timeout=None):
            seen.append(req.get_header("User-agent"))
            response = io.BytesIO(b"data")
            response.headers = {"Content-Type": "image/png"}
            return response
        file = FileRef(url="https://cdn.discordapp.com/a/b.png", size=4)
        with mock.patch("urllib.request.urlopen", urlopen):
            self.assertEqual(messenger.download(file), b"data")
            messenger.download_to(file, self.root / "b.png", 100)
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(agent and agent.startswith("DiscordBot") for agent in seen), seen)


@unittest.skipUnless(importlib.util.find_spec("discord"), "discord.py is not installed")
class EndpointTests(unittest.TestCase):
    def serve(self, run, inbox=None):
        """endpoint().serve with a client whose `run` is `run(events)` instead of the Gateway."""
        import discord

        from bot import discord_adapter
        events, clients = {}, []

        class Client:
            user = SimpleNamespace(id=int(BOT))

            def __init__(self, *, intents):
                clients.append(self)

            def event(self, fn):
                events[fn.__name__] = fn
                return fn

            def run(self, token, log_handler=None):
                asyncio.run(run(events))

        bot = SimpleNamespace(scheduler=SimpleNamespace(start=lambda: None), dispatcher=None,
                              actions=SimpleNamespace(confirm_for=None))
        with mock.patch.object(discord, "Client", Client):
            settings = Settings("", "", fakes.REPO, messenger="discord", discord_bot_token="t")
            endpoint = discord_adapter.endpoint(settings)
            endpoint.serve(inbox or SimpleNamespace(bot=bot, message=lambda msg: None))
        return endpoint.messenger, clients[0]

    def test_the_client_never_pings_everyone_or_roles(self):
        async def nothing(events):
            pass
        _, client = self.serve(nothing)
        allowed = client.allowed_mentions.to_dict()   # edits and interaction answers use the client's default
        self.assertEqual(allowed["parse"], ["users"])

    def test_an_answer_someone_waits_for_does_not_queue_behind_the_runs(self):
        free, answered = threading.Event(), threading.Event()
        taken = lambda msg: msg.text == "54000원" and (answered.set() or True)
        bot = SimpleNamespace(scheduler=SimpleNamespace(start=lambda: None), dispatcher=None,
                              actions=SimpleNamespace(confirm_for=None),
                              secretary=SimpleNamespace(take_answer=taken, on_message=lambda msg: free.wait(20)))
        inbox = Inbox(bot, Routed(SimpleNamespace(name="discord", label="", id_column="", card_field="",
                                                  capabilities=Capabilities())))

        async def busy(events):
            await events["setup_hook"]()
            for text in ["지출 알려줘"] * 12 + ["54000원"]:
                await events["on_message"](fd.message(D_JUN, text))
            got = await asyncio.to_thread(answered.wait, 5)
            free.set()
            self.assertTrue(got)
        self.serve(busy, inbox)

    def test_the_messenger_is_bound_before_the_first_event(self):
        """Messages and clicks can arrive before on_ready (discord.py waits for the guilds first)."""
        seen = []

        async def log_in(events):
            await events["setup_hook"]()

        messenger, _ = self.serve(log_in)
        seen.append((messenger.bot_user_id, messenger.loop is not None))
        self.assertEqual(seen, [(BOT, True)])


class WiringTests(unittest.TestCase):
    def test_core_and_adapter_import_without_discord_py(self):
        if importlib.util.find_spec("discord") is not None:
            self.skipTest("discord.py is installed here")
        importlib.import_module("bot.discord_adapter")
        importlib.import_module("bot.main")
        self.assertNotIn("discord", sys.modules)

    def test_prompt_names_the_platform_and_its_formatting(self):
        p = system_prompt("discord")
        self.assertIn("inside a Discord bot", p)
        self.assertIn("**bold**", p)
        self.assertNotIn("Slack", p)
        self.assertIn("*bold*", system_prompt("slack"))


if __name__ == "__main__":
    unittest.main()
