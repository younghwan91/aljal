"""내 할 일 and the weekly DM through the bot: Slack's App Home tab, Discord's pinned DM, `내 할 일`, and the
Monday summary, all on the real scripts (scripts/mywork.py, scripts/report.py) with the platform fakes."""
import concurrent.futures
import unittest
from types import SimpleNamespace

from bot import slack_adapter
from bot.actions import Actions
from bot.agent import PendingQuestions
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.mywork import MyWork
from bot.people import People
from bot.person_settings import SettingsDB
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_MINJI
from bot.tests.test_main import FakeAgent

TASK = {"type": "task", "date": "2026-12-07", "status": "open", "created_by": "human", "reviewed_by": "",
        "requested_by": "@minji", "source": "slack"}
TASK_BODY = "# 일\n\n## 할 일\n\n일\n\n## 완료 기준\n\n끝\n"


def records(root):
    fakes.write_record(root, "tasks", dict(TASK, id="TASK-0001", title="견적서 보내기", owner="@jun", due="2026-12-10"),
                       TASK_BODY)
    fakes.write_record(root, "tasks", dict(TASK, id="TASK-0002", title="계약서 검토", owner="@jun", due="2026-12-16"),
                       TASK_BODY)
    fakes.write_record(root, "tasks", dict(TASK, id="TASK-0003", title="다 한 일", owner="@jun", due="2026-12-09",
                                           status="done"), TASK_BODY)
    decision = {"type": "decision", "owner": "@minji", "status": "accepted", "created_by": "human",
                "reviewed_by": "", "deciders": ["@minji", "@jun"]}
    fakes.write_record(root, "decisions", dict(decision, id="DEC-0001", title="월 구독으로 판다", date="2026-12-01"))
    fakes.write_record(root, "decisions", dict(decision, id="DEC-0002", title="좌석제로 판다", date="2026-12-09",
                                               supersedes="DEC-0001"))
    fakes.write_record(root, "approvals", {
        "type": "approval", "id": "APR-0001", "title": "노트북", "date": "2026-12-11", "owner": "@jun",
        "status": "requested", "created_by": "agent", "reviewed_by": "", "approver": "@minji", "amount": 1500000,
        "payment_method": "corp_card"}, "# 노트북\n\n## 목적\n\n개발\n\n## 품목\n\n| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n")


class FakeApp:
    """Records Bolt listeners so a test can call them like Slack would."""

    def __init__(self):
        self.events, self.actions, self.views = {}, [], []

    def event(self, name):
        return lambda fn: self.events.setdefault(name, fn)

    def action(self, matcher):
        return lambda fn: self.actions.append(fn) or fn

    def view(self, matcher):
        return lambda fn: self.views.append(fn) or fn


class SlackTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.real_repo()
        records(self.root)
        self.slack = fakes.FakeSlack()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        config = lambda: load_app_config(self.root)
        self.messenger = SlackMessenger(self.slack, "UBOT")
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), config,
                               clock=fakes.fixed_clock(day=14, hour=10))
        questions = PendingQuestions()
        self.sec = Secretary(Settings("x", "y", self.root), self.store, self.people, self.messenger,
                             FakeAgent(self.store, self.people, config, questions), self.actions, questions, config)
        self.sec.mywork.clock = fakes.fixed_clock(day=14, hour=10)
        self.app = FakeApp()
        slack_adapter.register(self.app, SimpleNamespace(secretary=self.sec, actions=self.actions), self.messenger)

    def home_of(self, user):
        published = self.slack.named("views_publish")
        self.assertEqual(published[-1]["user_id"], user)
        return published[-1]["view"]

    def test_opening_the_home_tab_publishes_my_work(self):
        self.app.events["app_home_opened"]({"type": "app_home_opened", "user": "U0JUN", "tab": "home"})
        view = self.home_of("U0JUN")
        self.assertEqual(view["type"], "home")
        self.assertEqual(view["blocks"][0], {"type": "header", "text": {"type": "plain_text",
                                                                         "text": "내 할 일 2026-12-14"}})
        text = "\n".join(b["text"]["text"] for b in view["blocks"] if b["type"] == "section")
        self.assertIn("*오늘 (1)*", text)
        self.assertIn("TASK-0001 견적서 보내기 (~2026-12-10, 4일 지남)", text)
        self.assertIn("*이번 주 ~12/20 (1)*", text)
        self.assertIn("TASK-0002 계약서 검토", text)
        self.assertNotIn("TASK-0003", text)
        self.assertIn("12-14 10:00 기준", view["blocks"][-1]["elements"][0]["text"])
        # the approver sees what waits for them
        self.app.events["app_home_opened"]({"type": "app_home_opened", "user": "U0MINJI", "tab": "home"})
        minji = "\n".join(b["text"]["text"] for b in self.home_of("U0MINJI")["blocks"] if b["type"] == "section")
        self.assertIn("APR-0001 노트북 1,500,000원", minji)

    def test_messages_tab_and_strangers(self):
        self.app.events["app_home_opened"]({"type": "app_home_opened", "user": "U0JUN", "tab": "messages"})
        self.assertEqual(self.slack.named("views_publish"), [])
        self.app.events["app_home_opened"]({"type": "app_home_opened", "user": "U0NEW", "tab": "home"})
        self.assertIn("U0NEW", self.home_of("U0NEW")["blocks"][1]["text"]["text"])

    def test_my_work_by_message(self):
        dm = {"type": "message", "channel": "D1", "channel_type": "im", "user": "U0JUN", "text": "내 할 일", "ts": "1.1"}
        self.assertEqual(self.sec.on_message(self.messenger.incoming(dm)), "mywork")
        card = self.slack.posts_to("D1")[-1]
        self.assertIn("TASK-0001", card["blocks"][0]["text"]["text"])
        self.assertEqual(self.home_of("U0JUN")["type"], "home")                # the tab is fresh too

    def test_manifest_enables_the_home_tab(self):
        manifest = (fakes.REPO / "deploy" / "slack-manifest.yaml").read_text(encoding="utf-8")
        self.assertRegex(manifest, r"home_tab_enabled: true")
        self.assertRegex(manifest, r"(?m)^      - app_home_opened\b")


class RouteTests(unittest.TestCase):
    def test_my_work_words(self):
        from bot.tests.test_router import BOT, classify, dm
        for text in ("내 할 일", "내 할일", "내 업무", "내 할 일 보여줘", "내 할 일 뭐야?"):
            with self.subTest(text=text):
                self.assertEqual(classify(dm(text), bot_user_id=BOT).kind, "mywork")
        self.assertEqual(classify(dm("이번 주 내 할 일 중에 급한 거 뭐야"), bot_user_id=BOT).kind, "ask")


class WeeklyTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.real_repo()
        records(self.root)
        self.slack = fakes.FakeSlack()
        self.state = State(self.root / ".aljal/state.db")
        cfg = self.root / "aljal.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace('channel = "#ops"', 'channel = ""'), encoding="utf-8")

    def scheduler(self, **clock):
        return Scheduler(RecordStore(self.root), People(self.root), SlackMessenger(self.slack), self.state,
                         lambda: load_app_config(self.root), clock=fakes.fixed_clock(**clock))

    def test_monday_brings_the_weekly_before_the_brief(self):
        s = self.scheduler(day=14, hour=8, minute=30)
        self.assertGreaterEqual(s.morning_brief(), 3)
        jun = [m["text"] for m in self.slack.posts_to("DU0JUN")]
        self.assertEqual(len(jun), 2)
        self.assertTrue(jun[0].startswith("*주간 정리 12/14~12/20"), jun[0][:80])
        self.assertIn("*밀린 업무 (1)*", jun[0])
        self.assertIn("TASK-0001 견적서 보내기", jun[0])
        self.assertIn("*열린 업무 (1)*", jun[0])
        self.assertIn("DEC-0002 좌석제로 판다 (확정, 12/9) · DEC-0001 월 구독으로 판다 대체", jun[0])
        self.assertTrue(jun[1].startswith("*아침 브리핑"), jun[1][:80])
        # seoyeon has no task, but last week's decisions are team news
        seo = [m["text"] for m in self.slack.posts_to("DU0SEO")]
        self.assertEqual(len(seo), 1)
        self.assertIn("지난주 결정", seo[0])
        self.assertEqual(s.morning_brief(), 0)

    def test_only_on_mondays(self):
        self.scheduler(day=15, hour=8, minute=30).morning_brief()
        self.assertFalse(any("주간 정리" in m["text"] for m in self.slack.named("chat_postMessage")))

    def test_the_weekly_keeps_the_persons_time_and_quiet_hours(self):
        prefs = SettingsDB(self.state.path)
        prefs.set("@jun", "brief_time", "09:30")
        prefs.set("@seoyeon", "quiet_hours", "07:00-10:00")
        self.scheduler(day=14, hour=8, minute=30).morning_brief()
        self.assertEqual(self.slack.posts_to("DU0JUN"), [])
        self.assertEqual(self.slack.posts_to("DU0SEO"), [])
        self.assertEqual(len(self.slack.posts_to("DU0MINJI")), 2)        # minji: weekly and brief at 08:30
        self.scheduler(day=14, hour=9, minute=30).morning_brief()
        self.assertIn("주간 정리", self.slack.posts_to("DU0JUN")[0]["text"])
        self.assertEqual(self.slack.posts_to("DU0SEO"), [])
        self.scheduler(day=14, hour=10).morning_brief()
        self.assertIn("주간 정리", self.slack.posts_to("DU0SEO")[0]["text"])

    def test_without_the_script_the_brief_still_goes(self):
        (self.root / "scripts" / "mywork.py").unlink()
        self.assertEqual(self.scheduler(day=14, hour=8, minute=30).morning_brief(), 2)   # jun's and minji's briefs
        self.assertTrue(self.slack.posts_to("DU0JUN")[0]["text"].startswith("*아침 브리핑"))
        self.assertFalse(any("주간 정리" in m["text"] for m in self.slack.named("chat_postMessage")))


class DiscordTests(unittest.TestCase):
    def setUp(self):
        from bot import discord_adapter
        self.root = fakes.real_repo()
        records(self.root)
        self.loop = fd.LoopThread()
        self.addCleanup(self.loop.stop)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self.addCleanup(pool.shutdown, wait=False)
        self.client = fd.FakeClient()
        self.messenger = discord_adapter.DiscordMessenger(self.client, lib=fd.LIB, pool=pool, timeout=10)
        self.messenger.bind(self.loop.loop, "700000000000000001")
        self.state = State(self.root / ".aljal/state-discord.db")
        self.people = People(self.root, platform="discord")

    def scheduler(self, **clock):
        return Scheduler(RecordStore(self.root), self.people, self.messenger, self.state,
                         lambda: load_app_config(self.root), clock=fakes.fixed_clock(**clock))

    def test_pinned_view_is_sent_once_then_edited_in_place(self):
        s = self.scheduler(day=14, hour=10)
        self.assertEqual(sorted(s.refresh_homes()), ["sent:@jun", "sent:@minji", "sent:@seoyeon"])
        mine = self.client.posts_to(fd.dm_of(D_JUN))
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0].embed.title, "내 할 일 2026-12-14 · <@100000000000000002>")
        self.assertIn("TASK-0001 견적서 보내기", mine[0].embed.description)
        self.assertIn((int(fd.dm_of(D_JUN)), mine[0].id), self.client.pins)
        self.assertEqual(MyWork(RecordStore(self.root), self.people, self.messenger, self.state.path,
                                s.clock).homes.get("@jun"), (fd.dm_of(D_JUN), str(mine[0].id)))
        # later the same message is edited; no new DM
        self.assertEqual(sorted(self.scheduler(day=14, hour=10, minute=30).refresh_homes()),
                         ["updated:@jun", "updated:@minji", "updated:@seoyeon"])
        self.assertEqual(len(self.client.posts_to(fd.dm_of(D_JUN))), 1)
        self.assertIn(mine[0].id, [e.id for e in self.client.edits])

    def test_a_deleted_view_comes_back(self):
        self.scheduler(day=14, hour=10).refresh_homes()
        first = self.client.posts_to(fd.dm_of(D_JUN))[0]
        self.client.deleted.add(first.id)
        self.assertIn("sent:@jun", self.scheduler(day=14, hour=11).refresh_homes())
        again = self.client.posts_to(fd.dm_of(D_JUN))
        self.assertEqual(len(again), 2)
        self.assertIn((int(fd.dm_of(D_JUN)), again[1].id), self.client.pins)

    def test_the_first_view_waits_for_day_and_quiet_hours(self):
        SettingsDB(self.state.path).set("@minji", "quiet_hours", "09:00-12:00")
        self.assertEqual(self.scheduler(day=14, hour=22).refresh_homes(), [])     # night: no new DM
        self.assertEqual(self.client.sent, [])
        done = self.scheduler(day=14, hour=10).refresh_homes()
        self.assertNotIn("sent:@minji", done)
        self.assertEqual(self.client.posts_to(fd.dm_of(D_MINJI)), [])
        self.assertIn("sent:@minji", self.scheduler(day=14, hour=12).refresh_homes())
        # once there, edits go on at night (an edit does not notify)
        self.assertIn("updated:@jun", self.scheduler(day=14, hour=23).refresh_homes())


if __name__ == "__main__":
    unittest.main()
