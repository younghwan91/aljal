"""Routines: '매주 월요일 9시에 지난주 지출 합계 알려줘' parsed in code, confirmed with a button, kept in the state db,
and run by the scheduler as a read-only ask, once per run slot."""
import datetime as dt
import unittest

from bot import cards, routines
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext, Toolbox, tool_defs, tool_names
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.people import People
from bot.person_settings import SettingsDB
from bot.routines import RoutineDB, Schedule, parse
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes
from bot.tests.test_actions import JUN, MINJI, press
from bot.tests.test_main import FakeAgent

KST = dt.timezone(dt.timedelta(hours=9))


def dm(text, user=JUN, ts="1796605200.000100"):
    return {"type": "message", "channel": "D1", "channel_type": "im", "user": user, "text": text, "ts": ts}


class ParseTests(unittest.TestCase):
    def test_schedules(self):
        cases = {
            "매주 월요일 9시에 지난주 지출 합계 알려줘": (Schedule("weekly", 0, "09:00"), "지난주 지출 합계 알려줘"),
            "매일 오후 6시 반에 오늘 마감인 일 알려줘": (Schedule("daily", 0, "18:30"), "오늘 마감인 일 알려줘"),
            "평일 아침 8:45 승인 대기 품의 알려줘": (Schedule("weekdays", 0, "08:45"), "승인 대기 품의 알려줘"),
            "매월 1일 10시에 지난달 지출 정리해줘": (Schedule("monthly", 1, "10:00"), "지난달 지출 정리해줘"),
            "매달 25일 오전 9시 30분에 이번 달 품의 목록": (Schedule("monthly", 25, "09:30"), "이번 달 품의 목록"),
            "매일 밤 10시에 내일 마감 알려줘": (Schedule("daily", 0, "22:00"), "내일 마감 알려줘"),
            "매주 금 17시 이번 주 결정 요약해줘": (Schedule("weekly", 4, "17:00"), "이번 주 결정 요약해줘"),
            "매일 오전 12시에 x": (Schedule("daily", 0, "00:00"), "x"),
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse(text), want)

    def test_not_a_routine(self):
        for text in ("매주 월요일 회의 언제야?", "매일 9시에", "매월 32일 9시에 지출", "매일 25시에 지출 알려줘",
                     "지난주 지출 알려줘", "매주 9시에 지출", "오늘 9시에 회의록 정리해줘"):
            with self.subTest(text=text):
                self.assertIsNone(parse(text))

    def test_describe_and_days(self):
        self.assertEqual(Schedule("weekly", 0, "09:00").describe(), "매주 월요일 09:00")
        self.assertEqual(Schedule("weekdays", 0, "08:45").describe(), "평일 08:45")
        self.assertEqual(Schedule("monthly", 31, "10:00").describe(), "매월 31일 10:00")
        self.assertTrue(Schedule("weekly", 0, "09:00").runs_on(dt.date(2026, 12, 14)))    # Monday
        self.assertFalse(Schedule("weekly", 0, "09:00").runs_on(dt.date(2026, 12, 15)))
        self.assertFalse(Schedule("weekdays", 0, "09:00").runs_on(dt.date(2026, 12, 12)))  # Saturday
        self.assertTrue(Schedule("monthly", 31, "09:00").runs_on(dt.date(2027, 2, 28)))   # the month's last day
        self.assertFalse(Schedule("monthly", 31, "09:00").runs_on(dt.date(2027, 3, 28)))

    def test_commands(self):
        self.assertEqual(routines.command("반복 목록"), ("list", None))
        self.assertEqual(routines.command("반복 요청 보여줘"), ("list", None))
        self.assertEqual(routines.command("반복 취소 3"), ("cancel", "3"))
        self.assertEqual(routines.command("반복 취소 #12번"), ("cancel", "12"))
        self.assertEqual(routines.command("반복 취소"), ("cancel", None))
        self.assertIsNone(routines.command("반복되는 일 알려줘"))


class RouteTests(unittest.TestCase):
    def test_routine_words(self):
        from bot.tests.test_router import BOT, classify, dm as router_dm, mention
        for text in ("매주 월요일 9시에 지난주 지출 합계 알려줘", "반복 목록", "반복 취소 2",
                     "매월 1일 9시에 품의 대기 목록 알려줘"):
            with self.subTest(text=text):
                self.assertEqual(classify(router_dm(text), bot_user_id=BOT).kind, "routine")
        self.assertEqual(classify(mention("매일 9시에 오늘 마감 알려줘"), bot_user_id=BOT).kind, "routine")
        for text in ("매주 월요일 회의 언제야?", "반복되는 일 알려줘"):
            with self.subTest(text=text):
                self.assertEqual(classify(router_dm(text), bot_user_id=BOT).kind, "ask")


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.questions = PendingQuestions()
        config = lambda: load_app_config(self.root)
        self.agent = FakeAgent(self.store, self.people, config, self.questions)
        self.messenger = SlackMessenger(self.slack, "UBOT")
        self.state = State(self.root / ".aljal/state.db")
        self.actions = Actions(self.store, self.people, self.messenger, self.state, config,
                               clock=fakes.fixed_clock(hour=10))
        self.sec = Secretary(Settings("x", "y", self.root), self.store, self.people, self.messenger, self.agent,
                             self.actions, self.questions, config)
        self.db = self.actions.routines
        self.n = 0

    def on_event(self, event):
        return self.sec.on_message(self.messenger.incoming(event))

    def say(self, text, user=JUN):
        self.n += 1
        return self.on_event(dm(text, user=user, ts=f"1796605{self.n:03d}.000100"))

    def card_value(self, post, action_id):
        return next(e["value"] for b in post["blocks"] if b["type"] == "actions" for e in b["elements"]
                    if e["action_id"].split(".")[0] == action_id)

    def register(self, text="매주 월요일 9시에 지난주 지출 합계 알려줘", user=JUN, dm_channel="DU0JUN"):
        self.assertEqual(self.say(text, user), "routine")
        card = self.slack.posts_to(dm_channel)[-1]
        return card, self.card_value(card, cards.ROUTINE_SAVE)

    def test_a_routine_is_saved_only_by_its_persons_click(self):
        card, rid = self.register()
        self.assertEqual(self.agent.runs, [])                                  # parsing is code, no LLM
        text = card["blocks"][0]["text"]["text"]
        self.assertIn("매주 월요일 09:00", text)
        self.assertIn("지난주 지출 합계 알려줘", text)
        self.assertEqual(self.card_value(card, cards.ROUTINE_SKIP), rid)
        self.assertEqual(self.db.active("@jun"), [])                           # nothing before the click
        self.assertEqual(self.actions.on_click(press(cards.ROUTINE_SAVE, rid, MINJI)), "denied")
        self.assertEqual(self.actions.on_click(press(cards.ROUTINE_SKIP, rid, MINJI)), "denied")
        self.assertEqual(self.db.active("@jun"), [])
        self.assertEqual(self.actions.on_click(press(cards.ROUTINE_SAVE, rid, JUN)), "ok")
        (r,) = self.db.active("@jun")
        self.assertEqual((r.schedule, r.text, r.channel), (Schedule("weekly", 0, "09:00"), "지난주 지출 합계 알려줘", ""))
        self.assertEqual(self.actions.on_click(press(cards.ROUTINE_SAVE, rid, JUN)), "stale")
        self.assertEqual(fakes.git_status(self.root), "")                       # state db only, no records
        self.assertEqual(len(fakes.git_log(self.root)), 1)

    def test_skip_saves_nothing(self):
        _, rid = self.register()
        self.assertEqual(self.actions.on_click(press(cards.ROUTINE_SKIP, rid, JUN)), "ok")
        self.assertEqual(self.db.active("@jun"), [])
        self.assertEqual(self.actions.on_click(press(cards.ROUTINE_SAVE, rid, JUN)), "stale")

    def test_list_and_cancel_only_your_own(self):
        _, rid = self.register()
        self.actions.on_click(press(cards.ROUTINE_SAVE, rid, JUN))
        self.assertEqual(self.say("반복 목록"), "routine")
        listing = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn(f"{rid}. 매주 월요일 09:00", listing)
        self.assertIn("반복 취소", listing)
        self.say(f"반복 취소 {rid}", user=MINJI)
        self.assertEqual(len(self.db.active("@jun")), 1)                        # not minji's to cancel
        self.say(f"반복 취소 {rid}")
        self.assertEqual(self.db.active("@jun"), [])
        self.assertIn("취소했어요", self.slack.posts_to("D1")[-1]["text"])
        self.say("반복 목록")
        self.assertIn("없어요", self.slack.posts_to("D1")[-1]["text"])

    def test_at_most_five_per_person(self):
        for i in range(routines.MAX_PER_PERSON):
            _, rid = self.register(f"매일 {9 + i}시에 오늘 마감 알려줘")
            self.assertEqual(self.actions.on_click(press(cards.ROUTINE_SAVE, rid, JUN)), "ok")
        before = len(self.slack.posts_to("DU0JUN"))
        self.assertEqual(self.say("매일 18시에 오늘 지출 알려줘"), "routine")
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), before)            # no card
        self.assertIn("5개", self.slack.posts_to("D1")[-1]["text"])

    def test_a_routine_whose_channel_is_gone_runs_no_model_and_tells_its_person_once(self):
        rid = self.db.propose("@jun", "C1", Schedule("daily", 0, "11:00"), "승인 대기 알려줘")
        seen = {"C1": False}
        self.messenger.reaches = lambda channel: seen[channel]
        for _ in range(3):
            self.sec.run_routine(self.db.get(rid))
        self.assertEqual((self.agent.runs, self.slack.posts_to("C1")), ([], []))
        (told,) = self.slack.posts_to("DU0JUN")
        for want in ("승인 대기 알려줘", f"`반복 취소 {rid}`", "초대"):
            self.assertIn(want, told["text"])
        seen["C1"] = None                                  # the messenger did not answer: it runs as ever
        self.sec.run_routine(self.db.get(rid))
        self.assertEqual(len(self.agent.runs), 1)
        seen["C1"] = False
        self.sec.run_routine(self.db.get(rid))
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), 1)   # and that was no sign of the channel
        seen["C1"] = True                                  # invited again
        self.sec.run_routine(self.db.get(rid))
        self.assertEqual((len(self.agent.runs), len(self.slack.posts_to("C1"))), (2, 2))

    def test_an_answer_its_channel_does_not_take_goes_to_the_person(self):
        rid = self.db.propose("@jun", "C1", Schedule("daily", 0, "11:00"), "승인 대기 알려줘")

        def refuse(*a, **kw):
            raise RuntimeError("channel_not_found")
        self.messenger.post = refuse
        with self.assertLogs("aljal", "ERROR"):
            self.sec.run_routine(self.db.get(rid))
        (told,) = self.slack.posts_to("DU0JUN")
        self.assertIn("routine 끝", told["text"])
        self.assertIn("채널에 올리지 못해서", told["text"])

    def test_in_a_channel_the_card_goes_by_dm_and_results_to_the_channel(self):
        e = {"type": "app_mention", "channel": "C1", "user": JUN, "ts": "7.7",
             "text": "<@UBOT> 평일 9시에 승인 대기 품의 알려줘"}
        self.assertEqual(self.on_event(e), "routine")
        rid = self.card_value(self.slack.posts_to("DU0JUN")[-1], cards.ROUTINE_SAVE)
        self.assertIn("DM", self.slack.posts_to("C1")[-1]["text"])
        self.actions.on_click(press(cards.ROUTINE_SAVE, rid, JUN))
        self.assertEqual(self.db.active("@jun")[0].channel, "C1")

    def test_a_scheduled_run_is_read_only(self):
        _, rid = self.register()
        self.actions.on_click(press(cards.ROUTINE_SAVE, rid, JUN))
        tries = []

        def behaviour(tb):
            tries.append(tb.create_record({"type": "task", "title": "x", "owner": "@jun", "date": "2026-12-14",
                                           "fields": {"due": "2026-12-15"}, "body": "## 할 일\n\nx"}))
            tries.append(tb.write_draft({"kind": "mail", "source": "slack", "name": "x", "text": "x"}))
            tries.append(tb.propose_setting({"key": "mail_tone", "value": "간결"}))
        self.agent.behaviour = behaviour
        self.sec.run_routine(self.db.get(rid))
        flow, prompt, _ = self.agent.runs[-1]
        self.assertEqual(flow, "routine")
        self.assertIn("지난주 지출 합계 알려줘", prompt)
        self.assertTrue(all(t.get("is_error") for t in tries), tries)
        self.assertEqual(list((self.root / "records").rglob("TASK-*.md")), [])
        self.assertEqual(len(fakes.git_log(self.root)), 1)
        out = self.slack.posts_to("DU0JUN")[-1]["text"]
        self.assertIn("routine 끝", out)
        self.assertIn("매주 월요일 09:00", out)


class DiscordTests(unittest.TestCase):
    def test_register_through_discord_buttons(self):
        import concurrent.futures

        from bot import discord_adapter
        from bot.tests import fake_discord as fd
        from bot.tests.fakes import D_JUN, D_SEO
        root = fakes.make_repo()
        loop = fd.LoopThread()
        self.addCleanup(loop.stop)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self.addCleanup(pool.shutdown, wait=False)
        client = fd.FakeClient()
        messenger = discord_adapter.DiscordMessenger(client, lib=fd.LIB, pool=pool, timeout=10)
        messenger.bind(loop.loop, "700000000000000001")
        actions = Actions(RecordStore(root), People(root, platform="discord"), messenger,
                          State(root / ".aljal/state-discord.db"), lambda: load_app_config(root),
                          clock=fakes.fixed_clock(hour=10))
        rid = actions.routines.propose("@jun", "", Schedule("daily", 0, "09:00"), "오늘 마감 알려줘")
        messenger.send_dm(D_JUN, routines.proposal_card(actions.routines.get(rid)))
        msg = client.posts_to(fd.dm_of(D_JUN))[0]
        save = msg.view.children[0].custom_id
        self.assertEqual(save, f"aljal:routine_save:{rid}")
        wrong = fd.FakeInteraction(save, D_SEO, fd.dm_of(D_JUN), msg.id)
        loop.run(messenger.on_interaction(wrong, actions))
        self.assertIn("@jun만", wrong.named("followup")[0]["content"])
        self.assertEqual(actions.routines.active("@jun"), [])
        right = fd.FakeInteraction(save, D_JUN, fd.dm_of(D_JUN), msg.id)
        loop.run(messenger.on_interaction(right, actions))
        self.assertEqual(len(actions.routines.active("@jun")), 1)
        self.assertIsNone(client.edits[-1].view)


class ReadOnlyToolsTests(unittest.TestCase):
    def test_the_routine_flow_gets_only_read_tools(self):
        self.assertEqual(set(tool_names("routine")), {"search", "suggest", "prep_meeting"})
        self.assertIn("create_record", tool_names("ask"))
        self.assertEqual([t["name"] for t in tool_defs("routine")],
                         ["read_file", "glob", "grep", "search", "suggest", "prep_meeting"])


class SchedulerTests(unittest.TestCase):
    """2026-12-14 is a Monday."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.slack = fakes.FakeSlack()
        self.state = State(self.root / ".aljal/state.db")
        self.db = RoutineDB(self.state.path)
        self.ran = []
        rid = self.db.propose("@jun", "", Schedule("weekly", 0, "09:00"), "지난주 지출 합계 알려줘")
        self.db.activate(rid, dt.datetime(2026, 12, 10, 12, 0, tzinfo=KST))
        self.rid = rid

    def run_at(self, day=14, hour=9, minute=0):
        s = Scheduler(RecordStore(self.root), People(self.root), SlackMessenger(self.slack), self.state,
                      lambda: load_app_config(self.root), clock=fakes.fixed_clock(day=day, hour=hour, minute=minute))
        s.run_routine = lambda r: self.ran.append((r.id, day, hour, minute))
        s.background = lambda job: job()
        return s.run_routines()

    def test_runs_once_per_slot_even_across_restarts(self):
        self.assertEqual(self.run_at(hour=8, minute=59), [])
        self.assertEqual(self.run_at(hour=9), [f"routine:{self.rid}:2026-12-14"])
        self.assertEqual(self.run_at(hour=9, minute=1), [])                      # a new Scheduler = a restart
        self.assertEqual(self.run_at(day=15, hour=9), [])                        # Tuesday
        self.assertEqual(self.run_at(day=21, hour=9, minute=30), [f"routine:{self.rid}:2026-12-21"])
        self.assertEqual(len(self.ran), 2)

    def test_a_long_missed_slot_is_skipped(self):
        self.assertEqual(self.run_at(hour=12), [])

    def test_quiet_hours_hold_it_until_they_end(self):
        SettingsDB(self.state.path).set("@jun", "quiet_hours", "08:00-10:00")
        self.assertEqual(self.run_at(hour=9), [])
        self.assertEqual(self.run_at(hour=10), [f"routine:{self.rid}:2026-12-14"])

    def test_not_before_it_was_saved_and_not_after_cancel(self):
        self.db.close(self.rid, "cancelled")
        self.assertEqual(self.run_at(hour=9), [])
        rid = self.db.propose("@jun", "", Schedule("daily", 0, "09:00"), "오늘 마감 알려줘")
        self.db.activate(rid, dt.datetime(2026, 12, 14, 9, 30, tzinfo=KST))
        self.assertEqual(self.run_at(hour=9, minute=40), [])                     # today's 09:00 came before it
        self.assertEqual(self.run_at(day=15, hour=9), [f"routine:{rid}:2026-12-15"])
        self.db.close(rid, "cancelled")
        self.assertEqual(self.run_at(day=16, hour=9), [])

    def test_someone_who_left_is_skipped(self):
        rid = self.db.propose("@nobody", "", Schedule("daily", 0, "09:00"), "x")
        self.db.activate(rid, dt.datetime(2026, 12, 1, tzinfo=KST))
        self.assertEqual(self.run_at(hour=9), [f"routine:{self.rid}:2026-12-14"])


if __name__ == "__main__":
    unittest.main()
