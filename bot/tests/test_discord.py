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
import sys
import threading
import time
import unittest

from bot import cards
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext, Toolbox, system_prompt
from bot.config import Settings, load_app_config
from bot.hub import Routed
from bot.main import Secretary
from bot.messenger import Persona, Sent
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
        self.assertEqual([b.custom_id for b in card[0].view.children],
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
        self.assertEqual([(b["label"], b["style"], b["custom_id"]) for b in r["buttons"]],
                         [("승인", "success", "aljal-ask:approval_approve:APR-0001"),
                          ("반려", "danger", "aljal:approval_reject:APR-0001")])   # opens the reason form
        task = self.adapter.render(cards.task_card(TASK).noted("수락함"))
        self.assertEqual([b["custom_id"] for b in task["buttons"]],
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
        yes = self.approve(D_SEO)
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
        self.assertEqual([c.custom_id for c in told.view.children],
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
