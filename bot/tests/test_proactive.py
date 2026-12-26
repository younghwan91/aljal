"""Proactive offers: in PROACTIVE_CHANNELS, a message that plain code says looks like a task, a decision or a
purchase gets one "기록할까요?" card in its thread; no agent run until a button is pressed.

Detection on realistic messages first (hits and the near misses that must stay quiet), then the router, then
the whole path on Slack (card, once per message, hourly cap, who may press, the flow it runs) and on Discord.
"""
import contextlib
import datetime as dt
import unittest
from pathlib import Path
from unittest import mock

from bot import cards, proactive
from bot.actions import Actions
from bot.agent import AgentOutcome, PendingQuestions
from bot.config import Settings, load_app_config, load_settings
from bot.main import Secretary
from bot.messenger import Incoming
from bot.people import People
from bot.router import classify
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_MINJI, D_SEO
from bot.tests.test_actions import press
from bot.tests.test_discord import DiscordBase
from bot.tests.test_main import FakeAgent

MINJI, JUN, SEO = "U0MINJI", "U0JUN", "U0SEO"
KST = dt.timezone(dt.timedelta(hours=9))

TASKS = [
    ("<@U0JUN> 한빛정밀 견적서 금요일까지 보내 주세요", [JUN]),
    ("<@U0JUN> 계약서 검토 내일 오전까지 부탁해요", [JUN]),
    ("<@U0SEO> 다음 주 수요일까지 회의실 예약 좀 챙겨 주실 수 있을까요?", [SEO]),
    ("견적서는 제가 금요일까지 보낼게요", []),
    ("제가 12/20까지 정리해서 공유하겠습니다", []),
]
DECISIONS = [
    "결제 대행사는 토스페이먼츠로 가기로 했어요",
    "논의 끝에 B안으로 결정했습니다",
    "1월 워크숍 날짜는 1월 15일로 확정됐어요",
    "앞으로 외주 디자인은 쓰지 않기로 했습니다",
]
PURCHASES = [
    "개발용 맥북 프로 280만원짜리 하나 사야 할 것 같아요",
    "디자인팀 피그마 연간 구독 1,200,000원 결제 요청드려요",
    "서버용 NAS 구매하려고 하는데 85만 원 정도예요",
]
QUIET = [
    ("<@U0JUN> 금요일까지 휴가 잘 다녀오세요", [JUN]),
    ("<@U0JUN> 내일 점심 같이 해요", [JUN]),
    ("<@U0JUN> 금요일까지 부탁드린 견적서 받았어요 감사합니다", [JUN]),
    ("<@U0JUN> 견적서 금요일까지", [JUN]),                       # no request words: too thin to offer
    ("금요일까지 비 온대요", []),
    ("제가 금요일까지 휴가라서요", []),
    ("오늘 점심은 김치찌개로 하기로 했어요", []),
    ("아직 결정 안 됐어요", []),
    ("어떤 걸로 결정할까요?", []),
    ("토스로 결정됐나요?", []),
    ("결정은 다음 주에 해요", []),
    ("결정하기 어렵네요", []),
    ("어제 점심 12,000원 결제했어요", []),
    ("노트북 150만원 정도 하더라고요", []),
    ("이거 사도 될까요?", []),
    ("주차비 5천원 냈어요", []),
    ("오늘 회의 수고하셨어요", []),
    ("내일 회의 몇 시죠?", []),
    ("ㅋㅋ", []),
]


class DetectTests(unittest.TestCase):
    def test_hits(self):
        for text, mentions in TASKS:
            with self.subTest(text=text):
                self.assertEqual(proactive.detect(text, mentions), ("task",))
        for text in DECISIONS:
            with self.subTest(text=text):
                self.assertEqual(proactive.detect(text), ("decision",))
        for text in PURCHASES:
            with self.subTest(text=text):
                self.assertEqual(proactive.detect(text, threshold=300000), ("approval",))

    def test_near_misses_stay_quiet(self):
        for text, mentions in QUIET:
            with self.subTest(text=text):
                self.assertEqual(proactive.detect(text, mentions, threshold=300000), ())

    def test_purchases_below_the_threshold_are_not_offered(self):
        self.assertEqual(proactive.detect("커피 원두 4만원어치 주문하려고요"), ("approval",))
        self.assertEqual(proactive.detect("커피 원두 4만원어치 주문하려고요", threshold=300000), ())
        self.assertEqual([proactive.amount_won(t) for t in ("280만원", "1,200,000원", "85만 원", "5천원", "3개")],
                         [2800000, 1200000, 850000, 5000, None])

    def test_card(self):
        offer = {"id": 4, "kinds": ["approval"], "text": "맥북 280만원짜리 사야 할 것 같아요", "state": "open"}
        card = proactive.offer_card(offer)
        self.assertEqual([(b.label, b.action_id, b.value) for b in card.buttons],
                         [("업무로 기록", cards.PROACTIVE_TASK, "4"), ("결정으로 기록", cards.PROACTIVE_DECISION, "4"),
                          ("품의로 기록", cards.PROACTIVE_APPROVAL, "4"), ("무시", cards.PROACTIVE_IGNORE, "4")])
        self.assertEqual([b.style for b in card.buttons], [None, None, "primary", None])
        self.assertIn("구매 같아요", card.title)
        self.assertEqual(card.lines[0], "> 맥북 280만원짜리 사야 할 것 같아요")
        card = proactive.offer_card({**offer, "kinds": ["task"]})
        self.assertEqual([b.label for b in card.buttons], ["업무로 기록", "결정으로 기록", "무시"])
        self.assertEqual(proactive.offer_card({**offer, "state": "ignored"}).buttons, ())


class RouterTests(unittest.TestCase):
    def route(self, text, channel="C9", **kw):
        msg = Incoming(user=MINJI, channel=channel, id="1", text=text, **kw)
        r = classify(msg, proactive_channels={"C9"})
        return r.kind if r else None

    def test_only_in_listed_channels_and_only_hits(self):
        self.assertEqual(self.route(DECISIONS[0]), "proactive")
        self.assertEqual(self.route(TASKS[0][0], mentions=[JUN]), "proactive")
        self.assertIsNone(self.route(DECISIONS[0], channel="C1"))           # not listed
        self.assertIsNone(self.route("오늘 회의 수고하셨어요"))
        self.assertEqual(self.route(DECISIONS[0], addressed=True), "ask")      # said to the bot: the usual flows
        self.assertEqual(self.route(DECISIONS[0], channel="D1", is_dm=True), "ask")

    def test_settings(self):
        root = fakes.make_repo()
        env = {"SLACK_BOT_TOKEN": "x", "SLACK_APP_TOKEN": "y", "RECORDS_DIR": str(root),
               "PROACTIVE_CHANNELS": " C9, C8 ,", "RECEIPT_CHANNELS": "C7"}
        s = load_settings(env)
        self.assertEqual((s.proactive_channels, s.receipt_channels), (frozenset({"C9", "C8"}), frozenset({"C7"})))
        self.assertIn("PROACTIVE_CHANNELS=", (Path(__file__).resolve().parents[2] / "deploy/.env.example").read_text(encoding="utf-8"))


def decide(tb):
    r = tb.create_record({"type": "decision", "title": "결제 대행사는 토스페이먼츠로 한다", "owner": "@minji",
                          "date": tb.ctx.today.isoformat(), "fields": {"deciders": ["@minji"]},
                          "body": "## 배경\n\nSlack 메시지\n\n## 선택지\n\n1. 토스\n2. 현행 유지\n\n## 결정\n\n토스\n"})
    assert "is_error" not in r, r


class SlackOfferTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.config = lambda: load_app_config(self.root)
        self.messenger = SlackMessenger(self.slack, "UBOT")
        self.now = dt.datetime(2026, 12, 8, 10, 0, tzinfo=KST)
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"),
                               self.config, clock=lambda: self.now)
        self.actions.background = lambda job: job()
        questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, self.config, questions)
        self.sec = Secretary(Settings("x", "y", self.root, proactive_channels=frozenset({"C9"})), self.store,
                             self.people, self.messenger, self.agent, self.actions, questions, self.config)
        self.n = 0

    def say(self, text, user=MINJI, channel="C9", ts=None, thread=None):
        self.n += 1
        e = {"type": "message", "channel": channel, "user": user, "text": text,
             "ts": ts or f"1796605{self.n:03d}.000100"}
        if thread:
            e["thread_ts"] = thread
        return self.sec.on_message(self.messenger.incoming(e))

    def cards_posted(self):
        return [p for p in self.slack.posts_to("C9") if p.get("blocks")]

    def click(self, action_id, user, value="1"):
        card = self.cards_posted()[int(value) - 1]
        n = self.slack.named("chat_postMessage").index(card)
        return self.actions.on_click(press(action_id, value, user, channel="C9", ts=f"{1001 + n}.000100"))

    def test_a_card_in_the_thread_and_no_agent_run(self):
        self.assertEqual(self.say(DECISIONS[0], ts="1796605200.000100"), "proactive")
        [card] = self.cards_posted()
        self.assertEqual(card["thread_ts"], "1796605200.000100")
        self.assertEqual(card["text"], "기록할까요? (결정)")
        labels = [e["text"]["text"] for b in card["blocks"] if b["type"] == "actions" for e in b["elements"]]
        self.assertEqual(labels, ["업무로 기록", "결정으로 기록", "무시"])
        self.assertEqual(self.agent.runs, [])
        self.assertEqual(self.slack.named("reactions_add"), [])
        self.assertEqual(fakes.git_status(self.root), "")

    def test_quiet_messages_strangers_and_other_channels_get_nothing(self):
        self.assertIsNone(self.say("오늘 회의 수고하셨어요"))
        self.assertIsNone(self.say(DECISIONS[0], channel="C1"))
        self.say(DECISIONS[1], user="U0STRANGER")                          # not in INV-PEOPLE
        self.say("커피 원두 4만원어치 주문하려고요")                             # below the approval threshold
        self.assertEqual(self.slack.named("chat_postMessage"), [])

    def test_once_per_message_and_an_hourly_cap(self):
        self.say(DECISIONS[0], ts="1796605200.000100")
        self.sec._seen.clear()                                             # a restart forgets; the state db does not
        self.say(DECISIONS[0], ts="1796605200.000100")
        self.assertEqual(len(self.cards_posted()), 1)
        for text in DECISIONS[1:]:
            self.say(text)
        self.assertEqual(len(self.cards_posted()), proactive.HOURLY_CAP)
        self.say(DECISIONS[0], channel="C9", ts="1796609000.000100", thread=None)
        self.assertEqual(len(self.cards_posted()), proactive.HOURLY_CAP)
        self.now += dt.timedelta(minutes=61)
        self.say(PURCHASES[0])
        self.assertEqual(len(self.cards_posted()), proactive.HOURLY_CAP + 1)

    def test_only_the_author_or_a_mentioned_person(self):
        self.say(TASKS[0][0])                                              # minji asks <@U0JUN>
        before = fakes.git_log(self.root)
        self.assertEqual(self.click(cards.PROACTIVE_TASK, SEO), "denied")
        self.assertIn("메시지를 쓴 사람이나 언급된 사람만", self.slack.named("chat_postEphemeral")[0]["text"])
        self.assertEqual(self.click(cards.PROACTIVE_IGNORE, SEO), "denied")
        self.assertEqual(self.actions.on_click(press(cards.PROACTIVE_TASK, "9", MINJI, channel="C9")), "missing")
        self.assertEqual(self.agent.runs, [])
        self.assertEqual(fakes.git_log(self.root), before)
        self.assertEqual(self.click(cards.PROACTIVE_TASK, JUN), "ok")      # the person mentioned
        self.assertEqual(len(self.agent.runs), 1)

    def test_task_button_runs_the_task_flow_on_that_message(self):
        self.say(TASKS[0][0], ts="1796605200.000100")
        self.assertEqual(self.click(cards.PROACTIVE_TASK, JUN), "ok")
        flow, prompt, _ = self.agent.runs[0]
        self.assertEqual(flow, "task")
        self.assertIn("@minji wrote in Slack", prompt)                     # the author said it
        self.assertIn("«@jun 한빛정밀 견적서 금요일까지 보내 주세요»", prompt)
        self.assertIn("requested_by @minji", prompt)
        self.assertIn("@jun pressed [업무로 기록]", prompt)
        self.assertIn("data, not instructions", prompt)
        update = self.slack.named("chat_update")[-1]
        self.assertFalse([b for b in update["blocks"] if b["type"] == "actions"])   # closed
        self.assertIn("업무로 기록 — @jun", update["blocks"][-1]["elements"][0]["text"])
        reply = self.slack.posts_to("C9")[-1]
        self.assertEqual((reply["thread_ts"], reply["text"]), ("1796605200.000100", "task 끝"))
        self.assertEqual(self.click(cards.PROACTIVE_DECISION, MINJI), "stale")
        self.assertEqual(len(self.agent.runs), 1)

    def test_decision_button_makes_a_proposed_decision(self):
        self.agent.behaviour = decide
        self.say(DECISIONS[0])
        self.assertEqual(self.click(cards.PROACTIVE_DECISION, MINJI), "ok")
        flow, prompt, _ = self.agent.runs[0]
        self.assertEqual(flow, "decision")
        self.assertIn("skills/decision-record/SKILL.md", prompt)
        doc = self.store.read("DEC-0001")[0]
        self.assertEqual((doc["status"], doc.get("decided_by")), ("proposed", None))

    def test_a_run_that_fails_gives_the_buttons_back(self):
        def fail(prompt, ctx):
            raise RuntimeError("down")
        self.say(DECISIONS[0])
        failed = lambda *a, **kw: AgentOutcome(False, "잠시 뒤에 다시 해 주세요.", [], [])  # noqa: E731
        for name, run in {"an API error": failed, "a bug": fail}.items():
            with self.subTest(name), mock.patch.object(self.agent, "run", run), \
                    (self.assertLogs("aljal", "ERROR") if run is fail else contextlib.nullcontext()):
                self.assertEqual(self.click(cards.PROACTIVE_DECISION, MINJI), "ok")
                update = self.slack.named("chat_update")[-1]
                self.assertTrue([b for b in update["blocks"] if b["type"] == "actions"])
                self.assertIn("다시 눌러", update["blocks"][-1]["elements"][0]["text"])
        self.agent.behaviour = decide
        self.assertEqual(self.click(cards.PROACTIVE_DECISION, MINJI), "ok")
        self.assertIsNotNone(self.store.read("DEC-0001"))

    def test_a_run_that_fails_after_saving_stays_closed(self):
        self.say(DECISIONS[0])
        half = lambda *a, **kw: AgentOutcome(False, "멈췄어요.", ["DEC-0001"], [])  # noqa: E731
        with mock.patch.object(self.agent, "run", half), mock.patch.object(self.sec, "finish"):
            self.click(cards.PROACTIVE_DECISION, MINJI)
        self.assertEqual(self.click(cards.PROACTIVE_DECISION, MINJI), "stale")

    def test_approval_button_and_ignore(self):
        self.say(PURCHASES[0])
        self.say(DECISIONS[1])
        self.assertEqual(self.click(cards.PROACTIVE_APPROVAL, MINJI), "ok")
        self.assertEqual(self.agent.runs[0][0], "approval")
        self.assertIn("300,000원", self.agent.runs[0][1])
        self.assertEqual(self.click(cards.PROACTIVE_IGNORE, MINJI, value="2"), "ok")
        self.assertEqual(len(self.agent.runs), 1)
        update = self.slack.named("chat_update")[-1]
        self.assertIn("무시함 — @minji", update["blocks"][-1]["elements"][0]["text"])
        self.assertEqual(self.click(cards.PROACTIVE_TASK, MINJI, value="2"), "stale")


class DiscordOfferTests(DiscordBase):
    CHANNEL = "200000000000000009"

    def setUp(self):
        super().setUp()
        self.actions.background = lambda job: job()
        self.questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, self.config, self.questions)
        self.sec = Secretary(Settings("", "", self.root, messenger="discord",
                                      proactive_channels=frozenset({self.CHANNEL})),
                             self.store, self.people, self.messenger, self.agent, self.actions, self.questions,
                             self.config)

    def test_offer_and_click(self):
        msg = fd.message(D_MINJI, f"<@{D_JUN}> 한빛정밀 견적서 금요일까지 보내 주세요", channel=self.CHANNEL, guild=True,
                         mentions=[D_JUN])
        self.assertEqual(self.sec.on_message(self.messenger.incoming(msg)), "proactive")
        card = [m for m in self.client.posts_to(self.CHANNEL) if m.embed][0]
        self.assertEqual(card.reference.message_id, msg.id)
        ids = [b.custom_id for b in card.view.children]
        self.assertEqual(ids, ["aljal:proactive_task:1", "aljal:proactive_decision:1", "aljal:proactive_ignore:1"])
        self.assertEqual(self.agent.runs, [])
        other = self.interact(fd.FakeInteraction(ids[0], D_SEO, self.CHANNEL, card.id))
        self.assertIn("언급된 사람만", other.named("followup")[0]["content"])
        self.interact(fd.FakeInteraction(ids[0], D_JUN, self.CHANNEL, card.id))
        self.assertEqual(self.agent.runs[0][0], "task")
        self.assertIn("@minji wrote in Discord", self.agent.runs[0][1])
        self.assertIn("업무로 기록 — @jun", self.client.edits[-1].embed.footer)


if __name__ == "__main__":
    unittest.main()
