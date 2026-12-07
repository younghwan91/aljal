"""Per-person settings: values, the state-db store, the agent's proposal card, `내 설정`, and how the
scheduler and the agent prompt use them. Slack and Discord go through the same actions.py handler."""
import concurrent.futures
import datetime as dt
import logging
import unittest

from bot import cards, person_settings
from bot.actions import Actions
from bot.agent import PendingQuestions
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.people import People
from bot.person_settings import Prefs, SettingsDB, brief_due, normalize
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_SEO
from bot.tests.test_actions import JUN, MINJI, press
from bot.tests.test_main import FakeAgent

KST = dt.timezone(dt.timedelta(hours=9))


def dm(text, user=JUN, ts="1796605200.000100"):
    return {"type": "message", "channel": "D1", "channel_type": "im", "user": user, "text": text, "ts": ts}


class ValueTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize("brief_time", "9:30"), ("09:30", ""))
        self.assertEqual(normalize("brief_time", "07:05"), ("07:05", ""))
        self.assertEqual(normalize("quiet_hours", "22:00-8:00"), ("22:00-08:00", ""))
        self.assertEqual(normalize("quiet_hours", "12:00 ~ 13:30"), ("12:00-13:30", ""))
        self.assertEqual(normalize("mail_tone", "간결"), ("brief", ""))
        self.assertEqual(normalize("mail_tone", "formal"), ("formal", ""))
        for key, bad in (("brief_time", "25:00"), ("brief_time", "아침"), ("quiet_hours", "22:00"),
                         ("quiet_hours", "09:00-09:00"), ("mail_tone", "다정하게"), ("birthday", "12-24")):
            with self.subTest(key=key, value=bad):
                value, error = normalize(key, bad)
                self.assertEqual(value, "")
                self.assertTrue(error)

    def test_quiet_hours_cross_midnight(self):
        night = Prefs(quiet_hours="22:00-08:00")
        self.assertTrue(night.quiet_at(dt.time(23, 0)))
        self.assertTrue(night.quiet_at(dt.time(7, 59)))
        self.assertFalse(night.quiet_at(dt.time(8, 0)))
        self.assertFalse(night.quiet_at(dt.time(21, 59)))
        lunch = Prefs(quiet_hours="12:00-13:00")
        self.assertTrue(lunch.quiet_at(dt.time(12, 30, tzinfo=KST)))
        self.assertFalse(lunch.quiet_at(dt.time(13, 0)))
        self.assertFalse(Prefs().quiet_at(dt.time(3, 0)))

    def test_brief_waits_for_the_end_of_quiet_hours(self):
        day = dt.date(2026, 12, 8)
        self.assertEqual(brief_due(day, Prefs(), "08:30", KST), dt.datetime(2026, 12, 8, 8, 30, tzinfo=KST))
        self.assertEqual(brief_due(day, Prefs(brief_time="09:30"), "08:30", KST),
                         dt.datetime(2026, 12, 8, 9, 30, tzinfo=KST))
        self.assertEqual(brief_due(day, Prefs(quiet_hours="22:00-09:00"), "08:30", KST),
                         dt.datetime(2026, 12, 8, 9, 0, tzinfo=KST))

    def test_tone_note_only_for_a_chosen_tone(self):
        self.assertIn("간결", person_settings.tone_note("@jun", "brief"))
        self.assertIn("@jun", person_settings.tone_note("@jun", "formal"))
        self.assertEqual(person_settings.tone_note("@jun", "normal"), "")
        self.assertEqual(person_settings.tone_note("@jun", ""), "")

    def test_follow_up_mail_drafts_get_the_tone_too(self):
        self.assertIn("mail_followup", person_settings.TONE_FLOWS)


class RouteTests(unittest.TestCase):
    def test_my_settings_words(self):
        from bot.tests.test_router import BOT, classify, dm as router_dm
        for text in ("내 설정", "내설정", "내 설정 보여줘", "설정 보기", "내 설정?"):
            with self.subTest(text=text):
                self.assertEqual(classify(router_dm(text), bot_user_id=BOT).kind, "settings")
        for text in ("내 설정에 9시 브리핑 넣어줘", "알림 설정 어떻게 해?"):
            with self.subTest(text=text):
                self.assertEqual(classify(router_dm(text), bot_user_id=BOT).kind, "ask")


class StoreTests(unittest.TestCase):
    def test_settings_stay_in_the_state_db(self):
        root = fakes.make_repo()
        db = SettingsDB(root / ".aljal/state.db")
        db.set("@jun", "brief_time", "09:30")
        db.set("@jun", "mail_tone", "brief")
        self.assertEqual(db.get("@jun"), Prefs(brief_time="09:30", mail_tone="brief"))
        self.assertEqual(db.get("@minji"), Prefs())
        self.assertTrue(db.clear("@jun", "brief_time"))
        self.assertFalse(db.clear("@jun", "brief_time"))
        self.assertEqual(db.get("@jun"), Prefs(mail_tone="brief"))
        self.assertEqual(fakes.git_status(root), "")                 # .aljal/ is gitignored
        self.assertEqual(len(fakes.git_log(root)), 1)                  # nothing committed
        self.assertFalse(any("09:30" in p.read_text(encoding="utf-8") for p in (root / "records").rglob("*.md")))

    def test_a_proposal_is_closed_once(self):
        db = SettingsDB(fakes.make_repo() / ".aljal/state.db")
        pid = db.propose("@jun", "quiet_hours", "22:00-08:00")
        p = db.proposal(pid)
        self.assertEqual((p.handle, p.key, p.value, p.state), ("@jun", "quiet_hours", "22:00-08:00", "open"))
        db.close(pid, "skipped")
        self.assertEqual(db.proposal(pid).state, "skipped")
        self.assertIsNone(db.proposal("999"))
        self.assertIsNone(db.proposal("@jun|brief_time"))


class SlackFlowTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.questions = PendingQuestions()
        config = lambda: load_app_config(self.root)
        self.agent = FakeAgent(self.store, self.people, config, self.questions)
        self.messenger = SlackMessenger(self.slack, "UBOT")
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), config,
                               clock=fakes.fixed_clock(hour=10))
        self.sec = Secretary(Settings("x", "y", self.root), self.store, self.people, self.messenger, self.agent,
                             self.actions, self.questions, config)
        self.prefs = self.actions.prefs

    def on_event(self, event):
        return self.sec.on_message(self.messenger.incoming(event))

    def card_value(self, post, action_id):
        return next(e["value"] for b in post["blocks"] if b["type"] == "actions" for e in b["elements"]
                    if e["action_id"].split(".")[0] == action_id)

    def propose(self, key="brief_time", value="09:30"):
        self.agent.behaviour = lambda tb: tb.propose_setting({"key": key, "value": value})
        self.assertEqual(self.on_event(dm("나 아침 9시 반에 브리핑 줘")), "ask")
        card = self.slack.posts_to("DU0JUN")[-1]
        return card, self.card_value(card, cards.SETTING_SAVE)

    def test_agent_proposal_becomes_a_card_only_the_person_can_save(self):
        card, pid = self.propose()
        self.assertIn("브리핑 시간", card["blocks"][0]["text"]["text"])
        self.assertIn("평일 09:30", card["blocks"][0]["text"]["text"])
        self.assertEqual(self.card_value(card, cards.SETTING_SKIP), pid)
        self.assertEqual(self.prefs.get("@jun"), Prefs())              # nothing saved before the click
        self.assertEqual(self.actions.on_click(press(cards.SETTING_SAVE, pid, MINJI)), "denied")
        self.assertIn("@jun만", self.slack.named("chat_postEphemeral")[-1]["text"])
        self.assertEqual(self.prefs.get("@jun"), Prefs())
        with self.assertLogs("bot", logging.INFO) as logs:
            self.assertEqual(self.actions.on_click(press(cards.SETTING_SAVE, pid, JUN)), "ok")
        self.assertEqual(self.prefs.get("@jun").brief_time, "09:30")
        self.assertFalse(any("09:30" in line for line in logs.output), logs.output)   # the key only
        self.assertTrue(any("brief_time" in line for line in logs.output))
        closed = self.slack.named("chat_update")[-1]
        self.assertNotIn("actions", [b["type"] for b in closed["blocks"]])
        self.assertIn("저장했어요", closed["blocks"][-1]["elements"][0]["text"])
        self.assertEqual(self.actions.on_click(press(cards.SETTING_SAVE, pid, JUN)), "stale")
        self.assertEqual(fakes.git_status(self.root), "")
        self.assertEqual(len(fakes.git_log(self.root)), 1)

    def test_skip_saves_nothing(self):
        _, pid = self.propose("quiet_hours", "22:00-08:00")
        self.assertEqual(self.actions.on_click(press(cards.SETTING_SKIP, pid, JUN)), "ok")
        self.assertEqual(self.prefs.get("@jun"), Prefs())
        self.assertEqual(self.actions.on_click(press(cards.SETTING_SAVE, pid, JUN)), "stale")

    def test_a_wrong_value_never_reaches_a_card(self):
        self.agent.behaviour = lambda tb: self.assertTrue(tb.propose_setting({"key": "birthday", "value": "x"})
                                                          ["is_error"])
        self.on_event(dm("내 생일 기억해줘"))
        self.assertEqual(self.slack.posts_to("DU0JUN"), [])

    def test_my_settings_shows_and_clears_only_my_own(self):
        self.prefs.set("@jun", "quiet_hours", "22:00-08:00")
        self.prefs.set("@minji", "quiet_hours", "23:00-07:00")
        self.assertEqual(self.on_event(dm("내 설정")), "settings")
        self.assertEqual(self.agent.runs, [])                          # no LLM for this
        card = self.slack.posts_to("DU0JUN")[-1]
        text = card["blocks"][0]["text"]["text"]
        self.assertIn("조용한 시간: 22:00~08:00 (다음 날)", text)
        self.assertIn("브리핑 시간: 평일 08:30 (회사 기본)", text)
        value = self.card_value(card, cards.SETTING_RESET)
        self.assertEqual(value, "@jun|quiet_hours")
        self.assertEqual(self.actions.on_click(press(cards.SETTING_RESET, value, MINJI)), "denied")
        self.assertEqual(self.actions.on_click(press(cards.SETTING_RESET, "@minji|quiet_hours", JUN)), "denied")
        self.assertEqual(self.prefs.get("@minji").quiet_hours, "23:00-07:00")
        self.assertEqual(self.actions.on_click(press(cards.SETTING_RESET, value, JUN)), "ok")
        self.assertEqual(self.prefs.get("@jun"), Prefs())
        updated = self.slack.named("chat_update")[-1]
        self.assertNotIn("actions", [b["type"] for b in updated["blocks"]])   # nothing left to clear

    def test_my_settings_in_a_channel_goes_by_dm(self):
        e = {"type": "app_mention", "channel": "C1", "user": JUN, "ts": "7.7", "text": "<@UBOT> 내 설정"}
        self.assertEqual(self.on_event(e), "settings")
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), 1)
        self.assertIn("DM", self.slack.posts_to("C1")[-1]["text"])

    def test_mail_tone_goes_into_the_prompts_that_write_mail(self):
        self.prefs.set("@jun", "mail_tone", "brief")
        self.on_event(dm("한빛정밀에 감사 메일 초안 써줘"))
        flow, prompt, _ = self.agent.runs[-1]
        self.assertEqual(flow, "ask")
        self.assertIn("tone 간결", prompt)
        self.on_event(dm("모니터 50만원 품의 올려줘", ts="1796605300.000100"))
        self.assertNotIn("tone", self.agent.runs[-1][1])               # an approval writes no mail
        self.on_event(dm("메일 초안 써줘", user=MINJI, ts="1796605400.000100"))
        self.assertNotIn("tone", self.agent.runs[-1][1])               # minji chose no tone


class DiscordFlowTests(unittest.TestCase):
    def setUp(self):
        from bot import discord_adapter
        self.root = fakes.make_repo()
        self.loop = fd.LoopThread()
        self.addCleanup(self.loop.stop)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self.addCleanup(pool.shutdown, wait=False)
        self.client = fd.FakeClient()
        self.messenger = discord_adapter.DiscordMessenger(self.client, lib=fd.LIB, pool=pool, timeout=10)
        self.messenger.bind(self.loop.loop, "700000000000000001")
        self.actions = Actions(RecordStore(self.root), People(self.root, platform="discord"), self.messenger,
                               State(self.root / ".aljal/state-discord.db"), lambda: load_app_config(self.root),
                               clock=fakes.fixed_clock(hour=10))

    def test_save_through_discord_buttons(self):
        db = self.actions.prefs
        sent = person_settings.offer(db, self.messenger, "@jun", D_JUN, [("mail_tone", "formal")], "08:30")
        self.assertEqual(sent, 1)
        msg = self.client.posts_to(fd.dm_of(D_JUN))[0]
        save = msg.view.children[0].custom_id
        self.assertEqual(save, "aljal:setting_save:1")
        wrong = fd.FakeInteraction(save, D_SEO, fd.dm_of(D_JUN), msg.id)
        self.loop.run(self.messenger.on_interaction(wrong, self.actions))
        self.assertIn("@jun만", wrong.named("followup")[0]["content"])
        self.assertEqual(db.get("@jun"), Prefs())
        right = fd.FakeInteraction(save, D_JUN, fd.dm_of(D_JUN), msg.id)
        self.loop.run(self.messenger.on_interaction(right, self.actions))
        self.assertEqual(db.get("@jun").mail_tone, "formal")
        self.assertIsNone(self.client.edits[-1].view)                 # the card lost its buttons
        self.assertTrue(self.root.joinpath(".aljal/state-discord.db").exists())


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        task = {"type": "task", "title": "일", "date": "2026-12-01", "status": "open", "created_by": "human",
                "reviewed_by": "", "requested_by": "@minji", "source": "slack"}
        fakes.write_record(self.root, "tasks", dict(task, id="TASK-0001", owner="@jun", due="2026-12-08"))
        fakes.write_record(self.root, "tasks", dict(task, id="TASK-0002", owner="@seoyeon", due="2026-12-08"))
        fakes.write_record(self.root, "tasks", dict(task, id="TASK-0003", owner="@seoyeon", due="2026-12-04"))
        self.slack = fakes.FakeSlack()
        self.state = State(self.root / ".aljal/state.db")
        self.prefs = SettingsDB(self.state.path)

    def scheduler(self, **clock):
        return Scheduler(RecordStore(self.root), People(self.root), SlackMessenger(self.slack), self.state,
                         lambda: load_app_config(self.root), clock=fakes.fixed_clock(**clock))

    def test_each_person_gets_the_brief_at_their_own_time(self):
        self.prefs.set("@jun", "brief_time", "09:30")
        self.assertEqual(self.scheduler(hour=8, minute=30).morning_brief(), 1)   # the team post only
        self.assertEqual(len(self.slack.posts_to("#ops")), 1)
        self.assertEqual(self.slack.posts_to("DU0JUN"), [])
        self.assertEqual(self.scheduler(hour=9, minute=29).morning_brief(), 0)
        self.assertEqual(self.scheduler(hour=9, minute=30).morning_brief(), 1)
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), 1)
        self.assertEqual(self.scheduler(hour=9, minute=31).morning_brief(), 0)   # once a day
        self.assertEqual(len(self.slack.posts_to("#ops")), 1)

    def test_quiet_hours_hold_the_brief_until_they_end(self):
        self.prefs.set("@jun", "quiet_hours", "07:00-10:00")
        self.assertEqual(self.scheduler(hour=8, minute=30).morning_brief(), 1)   # team only
        self.assertEqual(self.slack.posts_to("DU0JUN"), [])
        self.assertEqual(self.scheduler(hour=10).morning_brief(), 1)
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), 1)

    def test_a_missed_brief_is_not_sent_hours_later(self):
        self.assertEqual(self.scheduler(hour=11).morning_brief(), 0)
        self.assertEqual(self.slack.calls, [])

    def test_an_older_version_already_sent_today(self):
        self.state.mark_sent("brief:2026-12-08")
        self.assertEqual(self.scheduler(hour=8, minute=30).morning_brief(), 0)

    def test_quiet_hours_hold_reminders_until_they_end(self):
        self.prefs.set("@jun", "quiet_hours", "09:00-11:00")
        self.prefs.set("@minji", "quiet_hours", "09:00-11:00")
        self.assertEqual(self.scheduler(hour=10).remind_due(), ["due:TASK-0002:2026-12-08:today"])
        self.assertEqual(self.scheduler(hour=10).remind_overdue(), [])      # minji asked for TASK-0003
        self.assertEqual(self.slack.posts_to("DU0JUN"), [])
        self.assertEqual(self.scheduler(hour=11).remind_due(), ["due:TASK-0001:2026-12-08:today"])
        self.assertEqual(self.scheduler(hour=11).remind_overdue(), ["overdue:TASK-0003:2026-12-08"])

    def test_quiet_hours_hold_approval_reminders(self):
        fakes.write_record(self.root, "approvals", {
            "type": "approval", "id": "APR-0001", "title": "노트북", "date": "2026-12-06", "owner": "@jun",
            "status": "requested", "created_by": "agent", "reviewed_by": "", "approver": "@minji",
            "amount": 1500000, "payment_method": "corp_card"})
        self.prefs.set("@minji", "quiet_hours", "09:00-11:00")
        self.assertEqual(self.scheduler(hour=10).remind_approvals(), [])
        self.assertEqual(self.scheduler(hour=11).remind_approvals(), ["approval-wait:APR-0001:2026-12-08"])


if __name__ == "__main__":
    unittest.main()
