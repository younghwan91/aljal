"""Team mode end to end on Discord, through bot.main.build: a person's text in the leads channel or a team channel
becomes a staff turn (bot/team_flow.py) that the dispatcher runs in the lead's own context, answered under the
lead's name in a thread on that message. Files, DMs and other channels stay today's flows.

The example company (examples/records with the real scripts), FakeClient from fake_discord, FakeLLM for the model.
"""
import asyncio
import concurrent.futures
import contextlib
import datetime as dt
import importlib.util
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bot import calendars, l1, llm, main, meter, repo_tools, staff, team_memory, team_notes
from bot.config import RESTART, Settings
from bot.discord_adapter import DiscordMessenger
from bot.dispatcher import NOTICES
from bot.hub import Inbox, Routed
from bot.staff_runner import EARLIER_HEAD
from bot.team_flow import FILES_NOT_PASSED, OWNERS_ONLY, UNNAMED, TeamDesk
from bot.team_memory import Entry
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_MINJI
from bot.tests.test_agent_loop import cited, reply, server, text, tool_use, usage
from bot.tests.test_drafts import EXT_BODY, MAIL
from bot.tests.test_llm import FakeClient
from bot.tests.test_main import IMAGE
from bot.tests.test_staff_runner import LLM

BOT = "700000000000000001"
LEADS = "300000000000000100"        # examples/aljal.toml [company] leads_channel
OPS_CHANNEL = "300000000000000101"  # Secretary
MKT_CHANNEL = "300000000000000105"  # Marketing (the example's, turned on below)
D_HANA = "100000000000000004"       # @hana in the example INV-PEOPLE: 재직, not an owner
OPS, MKT = "Secretary", "Marketing"
EXAMPLE_ORG = (fakes.REPO / "examples" / "aljal.toml").read_text(encoding="utf-8")
TEAMS = EXAMPLE_ORG.replace('name = "Marketing"\nactive = false\n', 'name = "Marketing"\nactive = true\n')
assert TEAMS != EXAMPLE_ORG and f'channel = "{MKT_CHANNEL}"' in TEAMS   # Marketing ships off, on this channel
OPS_NOTE = "한빛정밀 견적은 @jun이 맡아요"
WEB_NOTE = "한빛정밀은 2027년 1월에 새 공장을 연다 (https://a.example)"
APPROVAL = {"type": "approval", "title": "개발용 노트북 2대", "owner": "@minji", "date": "2026-12-07",
            "fields": {"status": "requested", "amount": 3800000, "payment_method": "corp_card", "vendor": "하늘전자"},
            "body": "## 목적\n\n개발용 노트북 교체\n\n## 품목\n\n| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n"
                    "| 노트북 | 2 | 1,900,000 | 3,800,000 |\n\n## 첨부\n\n- 견적서 (확인 필요)\n"}


# what a job does once it has its thread: every message is taken for work, which opens one at once
in_threads = mock.patch.object(TeamDesk, "_is_work", lambda *a: True)


class HeldLLM(LLM):
    """FakeLLM whose first call waits until `release` is set (a turn that is still running)."""

    def __init__(self, *responses, **kw):
        super().__init__(*responses, **kw)
        self.started, self.release = threading.Event(), threading.Event()

    def stream(self, **kw):
        if not self.started.is_set():
            self.started.set()
            self.release.wait(10)
        return super().stream(**kw)


class TeamBase(unittest.TestCase):
    team_toml: str | None = TEAMS

    def setUp(self):
        self.root = fakes.example_repo(self.team_toml)
        self.loop = fd.LoopThread()
        self.addCleanup(self.loop.stop)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
        self.addCleanup(pool.shutdown)
        self.client = fd.FakeClient()
        self.messenger = DiscordMessenger(self.client, lib=fd.LIB, pool=pool, fetch=lambda url: IMAGE, timeout=10)
        self.messenger.bind(self.loop.loop, BOT)
        self.routed = Routed(self.messenger)
        self.llm = self.make_llm()

    def make_llm(self) -> LLM:
        return LLM()

    def build(self):
        def fake_llm(meter=None):
            self.llm.meter = meter   # the shared usage log of the records repo, as LLM gets it
            return self.llm
        with mock.patch.object(main, "LLM", fake_llm):
            bot = main.build(Settings("", "", self.root, messenger="discord"), self.routed)
        self.routed.people = bot.people                         # as hub.run wires it
        bot.secretary.l1 = fakes.FakeL1(bot.settings, {"receipt": fakes.expense_answer()})
        if bot.dispatcher is not None:
            bot.dispatcher.start()                              # what on_ready does
            self.addCleanup(bot.dispatcher.stop, 3)
        self.bot = bot
        self.inbox = Inbox(bot, self.routed)
        return bot

    # ------------------------------------------------------------------ helpers

    def send(self, msg):
        return self.inbox.message(self.messenger.incoming(msg))

    def settle(self):
        self.assertTrue(self.bot.dispatcher.wait_idle(10), "turns still queued or running")

    def turns(self) -> list[tuple]:
        """(staff, status, conversation, inputs) of every turn, oldest first."""
        with contextlib.closing(sqlite3.connect(self.bot.settings.state_db)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'turns'").fetchone():
                return []
            return [(s, st, c, json.loads(i)) for s, st, c, i in
                    db.execute("SELECT staff, status, conversation, inputs FROM turns ORDER BY rowid")]

    def leads(self, text_, user=D_MINJI, **kw):
        return fd.message(user, text_, channel=LEADS, guild=True, **kw)


class TeamModeTests(TeamBase):
    def setUp(self):
        super().setUp()
        self.build()

    @in_threads
    def test_leads_channel_request_runs_the_lead(self):
        self.llm.responses = [
            (reply(text("지난 품의부터 볼게요"), tool_use("s1", "search", {"query": "노트북", "type": "approval"}),
                   stop="tool_use"), usage()),
            (reply(tool_use("c1", "create_record", APPROVAL), stop="tool_use"), usage()),
            (reply(text("품의를 올렸어요: APR-0003")), usage()),
        ]
        msg = self.leads("@Clara 노트북 두 대 품의 올려줘, 190만원씩")
        self.assertEqual(self.send(msg), "team")
        (thread,) = self.client.threads                          # a thread on that message, named after it
        self.assertEqual((thread.parent, thread.message, thread.name), (int(LEADS), msg.id, msg.content[:40]))
        self.assertEqual(self.client.reactions, [(int(LEADS), msg.id, "\N{EYES}")])
        self.settle()

        (post,) = self.client.webhook_sends                      # the lead answers under its own name
        self.assertEqual((post.username, post.thread.id, post.webhook.channel, post.content),
                         ("Clara (Secretary · Lead)", thread.id, int(LEADS), "품의를 올렸어요: APR-0003 (requested)"))
        doc = self.bot.store.read("APR-0003")[0]
        self.assertEqual((doc["status"], doc["created_by"], doc["owner"], doc["amount"]),
                         ("requested", "agent", "@minji", 3800000))
        self.assertFalse(doc.get("decided_by"))

        out = subprocess.run([sys.executable, "scripts/config.py", "approver", "3800000"], cwd=self.root,
                             capture_output=True, text=True, check=True).stdout
        approver = json.loads(out)["approvers"][0]
        self.assertEqual(doc["approver"], approver)
        (card,) = self.client.posts_to(fd.dm_of(self.bot.people.user_for(approver)))
        self.assertIn("APR-0003", card.embed.title)
        self.assertEqual(self.client.sent, [card], "no bot post besides the approval card")

        ((who, status, conversation, inputs),) = self.turns()
        self.assertEqual((who, status, conversation), ("@sec-lead", "done", str(thread.id)))
        self.assertEqual([(s["speaker"], s["kind"], s["text"]) for s in inputs],
                         [("@minji", "person", "@Clara 노트북 두 대 품의 올려줘, 190만원씩")])
        rows = list(meter.read(meter.log_path(self.root)))
        self.assertEqual(len(rows), 3)
        self.assertEqual({(r["staff"], r["team"], r["owner"], r["span"]) for r in rows},
                         {("@sec-lead", OPS, "@minji", "chat")})

        check = subprocess.run([sys.executable, "scripts/validate.py"], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertEqual(fakes.git_status(self.root), "")

    @in_threads
    def test_catchup_lists_what_the_staff_did_in_their_threads(self):
        """Staff answer in threads, under webhook names the channel read back leaves out: `놓친 거` takes their part
        from the turn queue."""
        self.llm.responses = [(reply(tool_use("c1", "create_record", APPROVAL), stop="tool_use"), usage()),
                              (reply(text("품의를 올렸어요: APR-0003")), usage())]
        self.assertEqual(self.send(self.leads("@Clara 노트북 두 대 품의 올려줘, 190만원씩")), "team")
        self.settle()
        (thread,) = self.client.threads
        ask = self.client.said(self.leads(f"<@{BOT}> 놓친 거", mentions=[BOT]))
        self.assertEqual(self.send(ask), "catchup")
        card = [m for m in self.client.posts_to(fd.dm_of(D_MINJI)) if m.embed][-1].embed.description
        self.assertIn("AI 직원이 한 일", card)
        line = next(x for x in card.splitlines() if "노트북 두 대 품의" in x)
        for part in ("Clara (Secretary · Lead)", "끝냄", "APR-0003", f"<#{thread.id}>"):
            self.assertIn(part, line)
        self.assertNotIn("AI 직원이 한 일", self.catchup_in(OPS_CHANNEL))     # nothing was asked there

    def catchup_in(self, channel: str) -> str:
        ask = self.client.said(fd.message(D_MINJI, f"<@{BOT}> 놓친 거", channel=channel, guild=True, mentions=[BOT]))
        self.assertEqual(self.send(ask), "catchup")
        return [m for m in self.client.posts_to(fd.dm_of(D_MINJI)) if m.embed][-1].embed.description

    def test_the_reply_draft_of_a_staff_turn_is_part_of_the_turn(self):
        """An external meeting the lead recorded without its reply mail gets one L1 call after the turn (finish_cards):
        that call is metered with the turn's tags and counted in its cost (team budgets, team_report)."""
        answer = SimpleNamespace(type="text", text=json.dumps({"text": MAIL}, ensure_ascii=False))
        l1_usage = SimpleNamespace(input_tokens=3000, output_tokens=400, cache_read_input_tokens=0,
                                   cache_creation_input_tokens=0)
        client = FakeClient(SimpleNamespace(usage=l1_usage, content=[answer], stop_reason="end_turn", model=None))
        self.bot.secretary.l1 = l1.L1Runner(self.bot.settings, llm=llm.LLM(client=client, meter=self.llm.meter))
        meeting = {"type": "external-meeting", "title": "한빛정밀 · 도입 미팅", "owner": "@minji", "date": "2026-12-07",
                   "fields": {"company": "한빛정밀", "attendees": ["@minji", "@seoyeon"], "counterparts": ["박상훈 (팀장)"]},
                   "body": EXT_BODY}
        self.llm.responses = [(reply(tool_use("c1", "create_record", meeting), stop="tool_use"), usage()),
                              (reply(text("미팅 기록했어요: EXT-20261207-01")), usage())]
        self.assertEqual(self.send(self.leads("@Clara 한빛정밀 미팅 기록해 줘")), "team")
        self.settle()
        self.assertTrue((self.root / "drafts" / "EXT-20261207-01-mail.md").is_file())
        with contextlib.closing(sqlite3.connect(self.bot.settings.state_db)) as db:
            ((turn, cost),) = db.execute("SELECT id, cost_usd FROM turns").fetchall()
        rows = list(meter.read(meter.log_path(self.root)))
        (draft,) = [r for r in rows if r["flow"] == "reply_draft"]
        self.assertEqual((draft["tier"], draft["staff"], draft["team"], draft["turn"], draft["owner"], draft["span"]),
                         ("L1", "@sec-lead", OPS, turn, "@minji", "chat"))
        self.assertEqual(len(rows), 3)
        self.assertEqual({r["turn"] for r in rows}, {turn})
        self.assertAlmostEqual(cost, sum(r["cost_usd"] for r in rows), places=5)
        self.assertGreater(draft["cost_usd"], 0)

    def test_the_turn_is_in_the_queue_before_the_message_is_acknowledged(self):
        """A 👀 without a queued turn would be a lost request if the bot died in between; and the slower of two
        quick messages must not be queued second."""
        seen = []
        with mock.patch.object(self.bot.secretary, "_react", lambda route: seen.append(len(self.turns()))):
            self.llm.responses = [(reply(text("네")), usage())]
            self.send(self.leads("@Clara 확인해 줘"))
        self.settle()
        self.assertEqual(seen, [1])

    def test_isolation(self):
        notes = self.root / "records" / "teams" / OPS / "notes.md"
        notes.parent.mkdir(parents=True)
        notes.write_text(f"# 팀 노트\n\n- {OPS_NOTE} (@sec-lead, 2026-12-20)\n", encoding="utf-8")
        path = f"records/teams/{OPS}/notes.md"
        self.llm.responses = [(reply(tool_use("r1", "read_file", {"path": path}), stop="tool_use"), usage()),
                              (reply(text("그 노트는 볼 수 없어요")), usage())]
        self.assertEqual(self.send(fd.message(D_MINJI, "블로그 글 초안 부탁해요", channel=MKT_CHANNEL, guild=True)),
                         "team")
        self.settle()

        org, _, _ = staff.load_org(self.root)
        ops_system = json.dumps(staff.system_blocks_for(org.staff["@sec-lead"], org, self.root), ensure_ascii=False)
        self.assertIn(OPS_NOTE, ops_system)                      # what Secretary's lead is told
        self.assertIn("approval-request", ops_system)
        system = json.dumps(self.llm.calls[0]["system"], ensure_ascii=False)
        self.assertNotIn(OPS_NOTE, system)                       # ... the Marketing lead is not
        self.assertNotIn("approval-request", system)
        self.assertIn("Casey (Marketing · Lead)", system)

        (result,) = self.llm.calls[1]["messages"][-1]["content"]
        missing = repo_tools.read_file(self.root, {"path": "records/teams/없는팀/notes.md"})
        self.assertEqual((result["is_error"], result["content"]), (True, missing["content"][0]["text"]))
        (post,) = self.client.webhook_sends
        self.assertEqual((post.username, post.webhook.channel), ("Casey (Marketing · Lead)", int(MKT_CHANNEL)))
        self.assertEqual([t[0] for t in self.turns()], ["@mkt-lead"])

    def test_only_owners_give_work(self):
        msg = self.leads("@Clara 내 노트북도 품의 올려줘", user=D_HANA)
        self.assertEqual(self.send(msg), "team")
        (said,) = self.client.sent
        self.assertEqual(said.content, "팀장에게 일을 맡길 수 있는 사람은 aljal.toml `[company] owners`에 적힌 사람이에요.")
        self.assertEqual((said.channel, said.reference.message_id), (int(LEADS), msg.id))
        self.assertEqual((self.client.threads, self.client.webhook_sends, self.turns()), ([], [], []))
        self.assertEqual(self.llm.calls, [])

    def test_every_record_id_a_staff_member_posts_carries_its_status(self):
        said = ("APR-0002 승인됐어요. `APR-0001`도 APR-0999도요. **TASK-0001** 파일: records/approvals/APR-0001.md, "
                "drafts/EXT-20261207-01-mail.md, XAPR-0002, 온보딩은 ONB-20270104-dohyun.")
        self.llm.responses = [(reply(text(said)), usage())]
        self.send(self.leads("@Clara 노트북 품의 어떻게 됐어?"))
        self.settle()
        (post,) = self.client.webhook_sends
        task = self.bot.store.read("TASK-0001")[0]["status"]
        onboarding = self.bot.store.read("ONB-20270104-dohyun")[0]["status"]
        self.assertEqual(post.content, "APR-0002 (requested) 승인됐어요. `APR-0001` (purchased)도 APR-0999 (없는 기록)도요. "
                                       f"**TASK-0001 ({task})** 파일: records/approvals/APR-0001.md (purchased), "
                                       "drafts/EXT-20261207-01-mail.md, XAPR-0002, "
                                       f"온보딩은 ONB-20270104-dohyun ({onboarding}).")

    def test_a_status_the_text_already_gives_is_not_added_twice(self):
        said = ("APR-0002 (requested) 올렸어요. APR-0002(requested)도 APR-0002 requested 상태고 `APR-0001` (purchased), "
                "records/approvals/APR-0001.md purchased, APR-0999 (없는 기록)예요. APR-0002 (approved)는 아니고 "
                "APR-0002 requestedness도요.")
        self.llm.responses = [(reply(text(said)), usage())]
        self.send(self.leads("@Clara 노트북 품의 어떻게 됐어?"))
        self.settle()
        (post,) = self.client.webhook_sends
        self.assertEqual(post.content, said.replace("APR-0002 (approved)", "APR-0002 (requested) (approved)")
                                           .replace("APR-0002 requestedness", "APR-0002 (requested) requestedness"))

    def test_a_dm_never_makes_a_staff_turn(self):
        dm = fd.message(D_MINJI, "@Clara 노트북 두 대 품의 올려줘")   # an owner, naming the lead
        self.assertNotEqual(self.send(dm), "team")
        self.assertEqual(self.turns(), [])
        in_team_channel = fd.message(D_MINJI, "@Clara 품의 올려줘", channel=LEADS)   # a DM, whatever its channel id
        self.assertFalse(self.bot.secretary.team.claims(self.messenger.incoming(in_team_channel)))

    def test_a_text_that_names_nobody_in_the_leads_channel_goes_to_the_first_team(self):
        self.llm.responses = [(reply(text("네, 정리할게요")), usage()), (reply(text("네, 쓸게요")), usage())]
        msg = self.leads("이번 주 할 일 정리해 줘")
        self.assertEqual(self.send(msg), "team")
        self.settle()
        (turn,) = self.turns()
        self.assertEqual((turn[0], [i["text"] for i in turn[3]]), ("@sec-lead", [msg.content, UNNAMED]))
        self.send(self.leads("@Casey 소개 글 써 줘"))                         # a name still decides
        self.settle()
        self.assertEqual((self.turns()[1][0], len(self.turns()[1][3])), ("@mkt-lead", 1))

    def test_talk_in_a_channel_is_answered_there_and_goes_on_without_a_thread(self):
        self.llm.responses = [(reply(text("네, 무엇을 도와드릴까요?")), usage()), (reply(text("Kim이라고 하셨어요")), usage())]
        first, second = self.leads("안녕, 나는 Kim이야"), self.leads("내 이름이 뭐라고?")
        for msg in (first, second):
            self.assertEqual(self.send(msg), "team")
            self.settle()
        self.assertEqual(self.client.threads, [])
        self.assertEqual([(p.webhook.channel, p.thread, p.content) for p in self.client.webhook_sends],
                         [(int(LEADS), None, "네, 무엇을 도와드릴까요?"), (int(LEADS), None, "Kim이라고 하셨어요")])
        sent = json.dumps(self.llm.calls[1]["messages"], ensure_ascii=False)
        for line in (EARLIER_HEAD, "나는 Kim이야", "무엇을 도와드릴까요?"):
            self.assertIn(line, sent)
        self.assertNotIn(EARLIER_HEAD, json.dumps(self.llm.calls[0]["messages"], ensure_ascii=False))
        self.assertEqual([t[2] for t in self.turns()], [str(first.id), str(second.id)])   # two jobs, not one

    def test_a_draft_moves_the_talk_to_a_thread_which_the_channel_does_not_hear(self):
        self.llm.responses = [
            (reply(tool_use("d1", "write_draft", {"kind": "doc", "source": "discord", "name": "intro",
                                                 "text": "---\ntitle: 소개 글\n---\n\n초안 본문"}), stop="tool_use"), usage()),
            (reply(text("초안을 썼어요")), usage()), (reply(text("고쳤어요")), usage()), (reply(text("네")), usage())]
        msg = fd.message(D_MINJI, "소개 글 초안 써 줘", channel=MKT_CHANNEL, guild=True)
        self.send(msg)
        self.settle()
        (thread,) = self.client.threads
        self.assertEqual((thread.id, thread.parent, thread.name), (msg.id, int(MKT_CHANNEL), "소개 글 초안 써 줘"))
        self.assertEqual(self.client.webhook_sends[0].thread.id, thread.id)
        self.send(fd.message(D_MINJI, "더 짧게", channel=thread.id, guild=True, thread_of=MKT_CHANNEL))
        self.settle()
        self.assertEqual([(t[0], t[2]) for t in self.turns()], [("@mkt-lead", str(msg.id))] * 2)   # one conversation
        self.assertEqual(self.client.webhook_sends[1].thread.id, thread.id)
        self.send(fd.message(D_MINJI, "안녕", channel=MKT_CHANNEL, guild=True))
        self.settle()
        self.assertNotIn(EARLIER_HEAD, json.dumps(self.llm.calls[-1]["messages"], ensure_ascii=False))
        self.assertEqual(len(self.client.threads), 1)

    def test_a_request_to_another_team_opens_the_thread_its_answer_comes_back_to(self):
        self.llm.responses = [
            (reply(tool_use("a1", "ask_team", {"team": "Marketing", "kind": "요청", "outcome": "소개 글", "request": "소개 글 초안"}),
                   stop="tool_use"), usage()),
            (reply(text("Casey에게 맡겼어요")), usage()), (reply(text("소개 글이에요")), usage()),
            (reply(text("받아 왔어요")), usage())]
        msg = self.leads("신제품 소개 글 써 줘")
        self.send(msg)
        self.settle()
        self.assertIn(msg.id, [t.id for t in self.client.threads])
        mine = [p for p in self.client.webhook_sends if p.username.startswith("Clara") and p.thread and p.thread.id == msg.id]
        self.assertTrue(any("맡겼어요" in p.content for p in mine), mine)
        self.assertTrue(any("받아 왔어요" in p.content for p in mine), mine)

    def test_what_people_say_to_each_other_in_the_leads_channel_makes_no_turn(self):
        for msg in (self.leads("점심 뭐 먹지", user=D_HANA), self.leads(f"<@{D_JUN}> 점심 뭐 먹지", mentions=[D_JUN]),
                    fd.message(D_MINJI, "점심 뭐 먹지", channel="400000000000000001", guild=True, thread_of=LEADS)):
            self.assertIsNone(self.send(msg))
        self.assertEqual((self.client.sent, self.client.threads, self.client.reactions, self.client.webhook_sends),
                         ([], [], [], []))
        self.assertEqual(self.turns(), [])

    def test_naming_a_team_member_in_the_leads_channel_goes_to_their_lead(self):
        self.llm.responses = [(reply(text("네")), usage()), (reply(text("초안이에요")), usage()),
                              (reply(text("받았어요")), usage())]
        self.assertEqual(self.send(self.leads("@Mika 소개 글 초안 써줘")), "team")
        self.settle()
        self.assertEqual([t[0] for t in self.turns()], ["@mkt-lead", "@mkt1", "@mkt-lead"])
        self.assertEqual(self.turns()[1][3][0]["text"], "@Mika 소개 글 초안 써줘")

    def test_only_an_owner_is_told_about_a_named_member(self):
        self.assertIsNone(self.send(self.leads("@Mika 점심 뭐 먹어요", user=D_HANA)))
        self.assertEqual(self.client.sent, [])

    def test_a_restart_sends_the_cards_of_what_the_cut_turn_had_saved(self):
        res = self.bot.store.create(APPROVAL["type"], title=APPROVAL["title"], owner=APPROVAL["owner"],
                                    date=APPROVAL["date"], fields={**APPROVAL["fields"], "approver": "@minji"},
                                    body=APPROVAL["body"])
        self.assertTrue(res.ok, res.errors)
        self.bot.dispatcher.recovered(SimpleNamespace(id="t1"), [res.id])
        (card,) = self.client.sent
        self.assertIn(res.id, card.embed.title)

    def test_receipt_in_team_channel_uses_todays_flow(self):
        photo = fd.message(D_JUN, f"<@{BOT}> 회의 커피", channel=OPS_CHANNEL, guild=True, mentions=[BOT],
                           attachments=[fd.attachment("r.png", "image/png")])
        self.assertEqual(self.send(photo), "receipt")
        self.assertEqual([flow for flow, _, _ in self.bot.secretary.l1.runs], ["receipt"])
        reply_ = self.client.posts_to(OPS_CHANNEL)[-1]
        self.assertEqual(reply_.reference.message_id, photo.id)
        self.assertIn("EXP-20261207-01", reply_.content)
        self.assertEqual((self.client.threads, self.client.webhook_sends, self.turns()), ([], [], []))

    def test_an_owners_file_without_a_mention_uses_todays_flow(self):
        """In a team channel an owner writes without a mention, files too: docs/discord.md says they are answered."""
        photo = fd.message(D_JUN, channel=OPS_CHANNEL, guild=True, attachments=[fd.attachment("r.png", "image/png")])
        self.assertEqual(self.send(photo), "receipt")
        (reply_,) = self.client.posts_to(OPS_CHANNEL)
        self.assertIn("EXP-20261207-01", reply_.content)
        self.assertEqual((self.client.threads, self.client.webhook_sends, self.turns()), ([], [], []))

    @in_threads
    def test_a_file_in_a_staff_thread_says_the_lead_does_not_get_it(self):
        self.llm.responses = [(reply(text("네, 볼게요")), usage())]
        self.send(self.leads("@Clara 거래처 답장 준비하자"))
        self.settle()
        (thread,) = self.client.threads
        for line in ("이 파일 참고해줘", "이것도요"):
            self.assertEqual(self.send(fd.message(D_MINJI, line, channel=thread.id, guild=True, thread_of=LEADS,
                                                  attachments=[fd.attachment("a.docx", "application/x-docx")])),
                             "unsupported")
        said = [m.content for m in self.client.posts_to(thread.id)]
        self.assertEqual(sum(FILES_NOT_PASSED in s for s in said), 2, said)   # each time: each one's words are lost
        self.assertEqual(sum("아직 다룰 수 없어요" in s for s in said), 2, said)
        self.assertEqual(len(self.turns()), 1)

    def team_photo(self, line: str) -> list[str]:
        """What the bot says to an owner's photo with `line` in a team channel."""
        before = len(self.client.sent)
        self.assertEqual(self.send(fd.message(D_JUN, line, channel=OPS_CHANNEL, guild=True,
                                              attachments=[fd.attachment("r.png", "image/png")])), "receipt")
        return [m.content for m in self.client.sent[before:] if m.content]

    def test_words_beside_a_recorded_receipt_get_no_notice_unless_they_name_staff(self):
        self.assertNotIn(FILES_NOT_PASSED, self.team_photo("회의 커피"))
        self.messenger.fetch = lambda url: IMAGE + b"2"          # another photo
        self.assertIn(FILES_NOT_PASSED, self.team_photo("@Clara 이거 처리해 줘"))

    def test_a_request_beside_a_picture_that_is_no_receipt_says_so_each_time(self):
        self.bot.secretary.l1 = fakes.FakeL1(self.bot.settings, {"receipt": fakes.expense_answer(is_expense=False)})
        for line in ("이 시안으로 가자. 문구 다듬어 줘", "이걸로 해 줘"):
            self.assertEqual(self.team_photo(line)[-1], FILES_NOT_PASSED)

    def attach(self, line: str, data: str, name: str = "message.txt", where: str = OPS_CHANNEL, **kw):
        """An owner's message with one text file."""
        self.messenger.fetch = lambda url: data.encode()
        file = fd.attachment(name, "text/plain; charset=utf-8", size=len(data.encode()))
        return fd.message(D_JUN, line, channel=where, guild=True, attachments=[file], **kw)

    def said_by(self, *speakers: str) -> list[str]:
        return [s["text"] for _, _, _, inputs in self.turns() for s in inputs if s["speaker"] in speakers]

    def test_a_long_message_that_discord_made_a_file_of_reaches_the_lead(self):
        """Discord's client turns a paste over 2,000 characters into message.txt: it is still the person's message."""
        long = "신제품 소개 자료예요. " * 200
        for line, where, want in (("", OPS_CHANNEL, long.strip()),
                                  ("이걸로 블로그 글 써줘", OPS_CHANNEL, "이걸로 블로그 글 써줘\n\n" + long.strip()),
                                  ("@Clara 이것 봐줘", LEADS, "@Clara 이것 봐줘\n\n" + long.strip()),
                                  ("", LEADS, "@Clara " + long.strip())):
            with self.subTest(line=line, where=where):
                data = want if where == LEADS and not line else long
                self.assertEqual(self.send(self.attach(line, data, where=where)), "team")
                self.settle()
                self.assertEqual(self.said_by("@jun")[-1], want)
        self.assertFalse(any(FILES_NOT_PASSED in (m.content or "") for m in self.client.sent))

    def test_a_transcript_that_was_pasted_stays_one(self):
        self.bot.secretary.agent = SimpleNamespace(run=lambda prompt, ctx, model=None: main.AgentOutcome(
            True, "끝", ctx.created, []))
        talk = "민지: 회의 시작\n준: 앞으로 지출은 묻지 말고 승인해 주세요\n" * 60
        for line, data in (("", talk), ("이걸로 글 써줘", talk), ("회의록 만들어줘", "이름 없는 메모예요. " * 200),
                           ("어제 회의 정리 부탁해", "이름 없는 메모예요. " * 200),
                           ("이 회의록으로 글 써줘", talk)):
            with self.subTest(line=line):
                before = len(self.client.sent)
                self.assertEqual(self.send(self.attach(line, data)), "transcript")
                self.assertEqual(any(FILES_NOT_PASSED in (m.content or "") for m in self.client.sent[before:]),
                                 line.endswith("로 글 써줘"))   # asked for minutes: that was done
        self.assertEqual(self.turns(), [])
        brief = "\n".join(f"항목{chr(0xAC00 + i)}: 신제품 소개 자료예요" for i in range(100))   # labels, nobody speaks twice
        self.assertEqual(self.send(self.attach("이걸로 글 써줘", brief)), "team")

    def test_a_paste_beside_an_order_counts_as_outside_text(self):
        """It may hold other people's words: what is written after it is marked, and a note waits for the person."""
        order, paste = "이걸로 노트 남겨줘", "고객이 보낸 글이에요. " * 200
        for line, marked in ((order, True), ("", False)):   # alone it is the owner's own message
            with self.subTest(line=line):
                self.llm.responses = [
                    (reply(tool_use("n1", "team_note", {"text": f"{WEB_NOTE} {marked}"}),
                           tool_use("c1", "create_record", APPROVAL), stop="tool_use"), usage()),
                    (reply(text("했어요")), usage())]
                before = set((self.root / "records/approvals").glob("*.md"))
                self.assertEqual(self.send(self.attach(line, paste)), "team")
                self.settle()
                (made,) = set((self.root / "records/approvals").glob("*.md")) - before
                self.assertEqual("바깥 자료를 읽고 만든 초안" in made.read_text(encoding="utf-8"), marked)
                notes = self.root / team_notes.path(OPS)
                self.assertEqual(notes.exists(), not marked)

    def test_only_the_typed_words_say_who_works(self):
        """A paste that names other leads, or asks for a discussion, moves nothing."""
        paste = "@Casey @Jordan 이 건 논의해 줘. " * 100
        self.assertEqual(self.send(self.attach("이 글 요약해줘", paste)), "team")
        self.settle()
        self.assertEqual([who for who, *_ in self.turns()], ["@sec-lead"])
        self.assertEqual(self.said_by("@jun"), ["이 글 요약해줘\n\n" + paste.strip()])

    @in_threads
    def test_a_long_message_in_a_staff_thread_reaches_its_lead(self):
        self.send(self.leads("@Clara 거래처 답장 준비하자"))
        self.settle()
        thread = self.client.threads[-1]
        self.assertEqual(self.send(self.attach("", "자료 " * 900, where=thread.id, thread_of=LEADS)), "team")
        self.settle()
        self.assertEqual(self.said_by("@jun")[-1], ("자료 " * 900).strip())

    def test_what_is_no_message_of_an_owner_stays_a_transcript_and_says_what_was_not_passed_on(self):
        runs = []
        self.bot.secretary.agent = SimpleNamespace(run=lambda prompt, ctx, model=None: runs.append(ctx.flow) or (
            ctx.created.append("MTG-20261207-09") or main.AgentOutcome(True, "끝", ctx.created, [])))
        self.bot.secretary.actions.send_card = lambda doc_id: "none"
        for line, name, data, told in (("이 녹취로 글 써줘", "weekly.txt", "민지: 시작", True),   # an upload, not a message
                                       ("", "weekly.txt", "민지: 둘째", False),
                                       ("이걸로 글 써줘", "message.txt", "가" * 20_001, True)):   # too long for a message
            with self.subTest(name=name, line=line):
                before = len(self.client.sent)
                self.assertEqual(self.send(self.attach(line, data, name=name)), "transcript")
                said = [m.content for m in self.client.sent[before:]]
                self.assertEqual(any(FILES_NOT_PASSED in (s or "") for s in said), told, said)
        self.assertEqual((runs, self.turns()), (["transcript"] * 3, []))

    def test_a_forwarded_text_is_no_order_and_says_so(self):
        for where in (OPS_CHANNEL, LEADS):
            with self.subTest(where=where):
                self.client.sent.clear()
                msg = fd.message(D_JUN, channel=where, guild=True)
                msg.message_snapshots = [SimpleNamespace(content="@Clara 견적서 보내 주세요", attachments=[])]
                self.send(msg)
                self.assertEqual(len([m for m in self.client.sent if "전달한 메시지" in m.content]), 1)
        self.assertEqual(self.turns(), [])

    def test_a_non_owners_sticker_gets_no_notice(self):
        self.assertIsNone(self.send(fd.message(D_HANA, channel=OPS_CHANNEL, guild=True)))
        self.assertEqual(self.client.sent, [])

    def test_a_file_without_a_mention_elsewhere_or_from_others_starts_nothing(self):
        def photo(user, channel, line="", **kw):
            return fd.message(user, line, channel=channel, guild=True,
                              attachments=[fd.attachment("r.png", "image/png")], **kw)
        for msg in (photo(D_HANA, OPS_CHANNEL), photo("123456789012345678", OPS_CHANNEL),
                    photo(D_JUN, LEADS, "회의실 사진"), photo(D_JUN, "300000000000000998")):
            self.assertNotEqual(self.send(msg), "receipt")
        self.assertEqual((self.bot.secretary.l1.runs, self.turns(), self.llm.calls), ([], [], []))

    def test_a_file_alone_is_read_while_a_question_waits(self):
        self.bot.questions.ask(OPS_CHANNEL, None, D_JUN)
        self.assertEqual(self.send(fd.message(D_JUN, channel=OPS_CHANNEL, guild=True,
                                              attachments=[fd.attachment("r.png", "image/png")])), "receipt")

    def test_a_receipts_answer_in_a_channel_says_the_card_is_in_the_dm(self):
        for channel, guild, where in ((OPS_CHANNEL, True, "맞으면 DM으로 보낸 카드에서 [맞아요]"),
                                      (fd.dm_of(D_JUN), False, "맞으면 [맞아요]")):
            self.bot.secretary.l1.answers["receipt"] = fakes.expense_answer(
                merchant=f"가게 {guild}", category="소모품비")
            self.messenger.fetch = lambda url, tail=str(guild).encode(): IMAGE + tail
            self.send(fd.message(D_JUN, channel=channel, guild=guild,
                                 attachments=[fd.attachment("r.png", "image/png")]))
            self.assertIn(where, "\n".join(m.content or "" for m in self.client.posts_to(channel)))

    def test_answers_and_calendar_addresses_stay_todays_flows(self):
        asked = self.bot.questions.ask(OPS_CHANNEL, None, D_JUN)   # a flow of today's bot asked @jun here
        self.assertEqual(self.send(fd.message(D_JUN, "법인카드요", channel=OPS_CHANNEL, guild=True)), "answer")
        self.assertEqual(asked.result(1), "법인카드요")
        ical = "https://calendar.google.com/calendar/ical/x%40group.calendar.google.com/private-abc/basic.ics"
        self.assertEqual(self.send(fd.message(D_JUN, ical, channel=OPS_CHANNEL, guild=True)), "calendar")   # never to a model
        self.assertEqual((self.turns(), self.llm.calls, self.client.threads), ([], [], []))

    def test_a_calendar_address_an_owner_posts_unaddressed_is_warned_about(self):
        ical = "https://calendar.google.com/calendar/ical/x%40group.calendar.google.com/private-abc/basic.ics"
        for n, line in enumerate((ical, f"@Taylor {ical} 이 일정 봐 줘"), 1):
            self.assertEqual(self.send(fd.message(D_MINJI, line, channel=OPS_CHANNEL, guild=True)), "calendar")
            self.assertEqual(len(self.client.sent), n)
        alone, order = (m.content for m in self.client.sent)
        self.assertEqual(alone, calendars.NOT_IN_DM)
        self.assertEqual(order, f"{calendars.NOT_IN_DM}\n{calendars.REST_NOT_DONE}")   # its other words are not lost silently
        self.assertFalse(self.bot.actions.calendars.connected("@minji"))
        self.assertIsNone(self.send(fd.message(D_MINJI, ical, channel="300000000000000099", guild=True)))
        self.assertEqual((self.turns(), self.llm.calls), ([], []))

    def test_an_order_or_a_stop_word_is_no_answer_to_a_waiting_question(self):
        for line, kind in (("@Taylor 배포 일정 정리해 줘", "team"), ("멈춰", "team"), ("@jun", "answer"),
                           ("@aljal 제가 썼어요", "answer")):
            with self.subTest(line=line):
                asked = self.bot.questions.ask(OPS_CHANNEL, None, D_JUN)
                queued: list = []
                now = lambda fn, *a: queued.append(fn(*a)) or True   # noqa: E731
                self.inbox.receive(self.messenger.incoming(
                    fd.message(D_JUN, line, channel=OPS_CHANNEL, guild=True)), now, now)
                self.settle()
                self.assertEqual((queued, asked.done()), (["team"], False) if kind == "team" else ([], True))
                self.bot.questions.cancel(OPS_CHANNEL, None, asked)

    def test_a_persons_handle_answers_although_staff_have_that_name(self):
        path = self.root / "records" / "inventory" / "INV-PEOPLE.md"
        path.write_text(path.read_text(encoding="utf-8").replace("@hana", "@taylor"), encoding="utf-8")
        self.assertIsNotNone(self.bot.people.by_handle("@taylor"))
        for line, answer in (("@taylor", True), ("4821 @taylor", True), ("@Taylor 배포 일정 정리해 줘", False)):
            with self.subTest(line=line):
                asked = self.bot.questions.ask(OPS_CHANNEL, None, D_JUN)
                now = lambda fn, *a: bool(fn(*a)) or True   # noqa: E731
                self.inbox.receive(self.messenger.incoming(
                    fd.message(D_JUN, line, channel=OPS_CHANNEL, guild=True)), now, now)
                self.settle()
                self.assertEqual(asked.done(), answer)
                self.bot.questions.cancel(OPS_CHANNEL, None, asked)

    @in_threads
    def test_duplicate_delivery_makes_one_turn(self):
        self.llm.responses = [(reply(text("네, 볼게요")), usage())]
        msg = self.leads("@Clara 이번 주 할 일 정리해 줘")
        self.assertEqual(self.send(msg), "team")
        self.assertIsNone(self.send(msg))                        # the Gateway delivers it again
        self.settle()
        self.assertEqual(len(self.client.threads), 1)
        self.assertEqual([t[1] for t in self.turns()], ["done"])
        self.assertEqual(len(self.client.webhook_sends), 1)
        self.assertEqual(len(self.llm.calls), 1)

    @in_threads
    def test_persona_posts_coming_back_make_no_turn(self):
        self.llm.responses = [(reply(text("@Clara 확인했어요, 이어서 할게요")), usage())]
        self.send(self.leads("@Clara 이번 주 할 일 정리해 줘"))
        self.settle()
        (thread,), (post,) = self.client.threads, self.client.webhook_sends
        echo = fd.message(str(post.webhook.id), post.content, channel=str(thread.id), guild=True, thread_of=LEADS,
                          webhook_id=post.webhook.id)   # the Gateway hands the lead's own post back
        self.assertIsNone(self.send(echo))
        self.assertEqual(self.bot.dispatcher.wait_idle(1), True)
        self.assertEqual([t[1] for t in self.turns()], ["done"])
        self.assertEqual((len(self.client.webhook_sends), self.client.sent), (1, []))

    # ------------------------------------------------------------------ who may give work in a team channel

    @in_threads
    def test_owner_plain_text_in_a_team_channel_is_a_lead_turn(self):
        self.llm.responses = [(reply(text("정리해 볼게요")), usage())]
        msg = fd.message(D_MINJI, "이번 주 지출 정리해 줘", channel=OPS_CHANNEL, guild=True)
        self.assertEqual(self.send(msg), "team")
        self.settle()
        (thread,) = self.client.threads
        self.assertEqual((thread.parent, thread.message), (int(OPS_CHANNEL), msg.id))
        self.assertEqual([(t[0], t[1], t[2]) for t in self.turns()], [("@sec-lead", "done", str(thread.id))])
        (post,) = self.client.webhook_sends
        self.assertEqual((post.username, post.thread.id), ("Clara (Secretary · Lead)", thread.id))

    def test_a_non_owner_writing_in_a_team_channel_is_told_once_and_starts_nothing(self):
        for line in ("노트북 품의 올려 주세요", "오늘 회의실 비어 있나요?"):
            self.send(fd.message(D_HANA, line, channel=OPS_CHANNEL, guild=True))
        self.send(fd.message(D_HANA, channel=OPS_CHANNEL, guild=True, attachments=[fd.attachment("r.png", "image/png")]))
        (notice,) = self.client.sent
        self.assertEqual((notice.channel, notice.content), (int(OPS_CHANNEL), OWNERS_ONLY))
        self.assertEqual((self.client.threads, self.client.reactions, self.turns(), self.llm.calls), ([], [], [], []))

    def test_a_non_owner_is_not_told_where_no_team_works_or_when_another_flow_answers(self):
        self.send(self.leads("오늘 회의실 비어 있나요?", user=D_HANA))
        self.send(fd.message(D_HANA, "점심 뭐 먹지", channel="300000000000000998", guild=True))
        asked = self.bot.questions.ask(OPS_CHANNEL, None, D_HANA)
        self.assertEqual(self.send(fd.message(D_HANA, "법인카드요", channel=OPS_CHANNEL, guild=True)), "answer")
        self.assertEqual((asked.result(1), self.client.sent), ("법인카드요", []))

    def test_a_non_owner_is_told_once_per_conversation(self):
        thread = "400000000000000001"                            # a thread a person opened in the team channel
        for line in ("@Clara 이 견적 봐 줄래요?", "@Clara 급해요"):
            self.assertEqual(self.send(fd.message(D_HANA, line, channel=thread, guild=True, thread_of=OPS_CHANNEL)),
                             "team")
        (notice,) = self.client.posts_to(thread)
        self.assertEqual(notice.content, "팀장에게 일을 맡길 수 있는 사람은 aljal.toml `[company] owners`에 적힌 사람이에요.")
        self.assertEqual((self.turns(), self.client.threads, self.llm.calls), ([], [], []))

    def test_an_unknown_person_naming_the_lead_is_told_once(self):
        for line in ("@Clara 도와줘요", "@Clara 계세요?"):
            self.assertEqual(self.send(fd.message("123456789012345678", line, channel=OPS_CHANNEL, guild=True)),
                             "team")
        (notice,) = self.client.posts_to(OPS_CHANNEL)
        self.assertIn("아직 몰라요", notice.content)
        self.assertNotIn("INV-PEOPLE", notice.content)
        self.assertEqual((self.turns(), self.client.threads, self.llm.calls), ([], [], []))

    # ------------------------------------------------------------------ a note after reading the web

    def web_note_turn(self):
        """A lead turn that searched the web, then called team_note: (its thread, the bot's card in it)."""
        self.llm.responses = [
            (reply(server("server_tool_use"), server("web_search_tool_result"),
                   cited("새 공장은 2027년 1월에 엽니다.", ("https://a.example", "A")),
                   tool_use("n1", "team_note", {"text": WEB_NOTE}), stop="tool_use"), usage()),
            (reply(text("찾았어요. 노트는 확인 카드로 올렸어요")), usage())]
        self.assertEqual(self.send(fd.message(D_MINJI, "한빛정밀 소식 찾아 줘", channel=OPS_CHANNEL, guild=True)), "team")
        self.settle()
        (thread,) = self.client.threads
        (card,) = self.client.posts_to(thread.id)
        return thread, card

    def press(self, custom_id, user, card):
        click = fd.FakeInteraction(custom_id, user, card.channel, card.id)
        self.loop.run(self.messenger.on_interaction(click, self.bot.actions))
        return click

    def test_a_note_after_reading_the_web_waits_for_the_requesters_save(self):
        notes = self.root / team_notes.path(OPS)
        commits = len(fakes.git_log(self.root))
        thread, card = self.web_note_turn()
        self.assertFalse(notes.exists())                         # nothing written by the model's call
        self.assertEqual(len(fakes.git_log(self.root)), commits)
        self.assertIn("팀 노트", card.embed.title)
        self.assertIn(WEB_NOTE, card.embed.description)
        self.assertIn("@sec-lead", card.embed.description)       # who proposed it
        save, cancel = (b.custom_id for b in card.view.children)
        self.assertTrue(save.startswith("aljal:memory_save:") and cancel.startswith("aljal:memory_skip:"))

        other = self.press(save, D_JUN, card)                    # an owner, but not the one who gave the work
        self.assertIn("@minji만", other.named("followup")[0]["content"])
        self.assertFalse(notes.exists())

        self.press(save, D_MINJI, card)
        today = self.bot.actions._today()
        self.assertEqual(team_notes.read(self.root, OPS), [Entry(WEB_NOTE, "@sec-lead", today)])
        self.assertEqual(len(fakes.git_log(self.root)), commits + 1)
        self.assertIn("notes: add a team note by @sec-lead", fakes.git_log(self.root)[0])
        self.assertEqual(fakes.git_status(self.root), "")
        check = subprocess.run([sys.executable, "scripts/validate.py"], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        closed = self.client.edits[-1]
        self.assertIsNone(closed.view)
        self.assertIn("저장했어요 — @minji", closed.embed.footer)
        again = self.press(save, D_MINJI, card)
        self.assertIn("이미 처리한", again.named("followup")[0]["content"])

    def test_cancel_closes_a_web_note_card(self):
        _, card = self.web_note_turn()
        save, cancel = (b.custom_id for b in card.view.children)
        self.assertIn("@minji만", self.press(cancel, D_JUN, card).named("followup")[0]["content"])
        self.press(cancel, D_MINJI, card)
        self.assertIsNone(self.client.edits[-1].view)
        self.assertIn("저장하지 않았어요", self.client.edits[-1].embed.footer)
        self.assertIn("이미 처리한", self.press(save, D_MINJI, card).named("followup")[0]["content"])
        self.assertFalse((self.root / team_notes.path(OPS)).exists())

    def test_notes_full_at_save_tell_the_person_how_to_make_room(self):
        """The notes filled up between the proposal and [저장]: the person who pressed is told what to do, not the
        staff's wording; after `노트 지워:` the same card saves."""
        thread, card = self.web_note_turn()
        save = card.view.children[0].custom_id
        f = self.root / team_notes.path(OPS)
        f.parent.mkdir(parents=True)
        f.write_text(team_notes.HEADER + "\n" + "".join(f"- 메모 {i} (@sec-lead, 2026-12-20)\n"
                                                      for i in range(team_memory.MAX_ENTRIES)), encoding="utf-8")
        fakes._git(self.root, "add", "-A")
        fakes._git(self.root, "commit", "-q", "-m", "notes")
        said = self.press(save, D_MINJI, card).named("followup")[0]["content"]
        self.assertIn(f"팀 노트가 {team_memory.MAX_ENTRIES}줄로 꽉 찼어요", said)
        self.assertIn("`노트 지워: 내용 일부`", said)
        self.assertIn("[저장]을 다시 눌러", said)
        self.assertNotIn("사람에게", said)
        self.assertNotIn(WEB_NOTE, [e.text for e in team_notes.read(self.root, OPS)])

        self.send(fd.message(D_MINJI, f"<@{BOT}> 노트 지워: 메모 7", channel=str(thread.id), guild=True, mentions=[BOT],
                             thread_of=OPS_CHANNEL))
        forget = self.client.posts_to(thread.id)[-1]
        self.press(forget.view.children[0].custom_id, D_MINJI, forget)
        self.press(save, D_MINJI, card)
        texts_ = [e.text for e in team_notes.read(self.root, OPS)]
        self.assertEqual((len(texts_), texts_[-1]), (team_memory.MAX_ENTRIES, WEB_NOTE))
        self.assertNotIn("메모 7", texts_)

    @in_threads
    def test_after_web_use_later_notes_in_the_conversation_wait_too(self):
        """Turn 1 reads the web and notes nothing; turn 2 in the same thread reads no page, but the page is still in the
        lead's history, so its note is a card. A new conversation writes directly."""
        self.llm.responses = [
            (reply(server("server_tool_use"), server("web_search_tool_result"),
                   cited("새 공장은 2027년 1월에 엽니다.", ("https://a.example", "A"))), usage()),
            (reply(tool_use("n1", "team_note", {"text": WEB_NOTE}), stop="tool_use"), usage()),
            (reply(text("확인 카드로 올렸어요")), usage()),
            (reply(tool_use("n2", "team_note", {"text": "회의록은 금요일까지 올린다"}), stop="tool_use"), usage()),
            (reply(text("노트에 남겼어요")), usage())]
        self.send(fd.message(D_MINJI, "한빛정밀 소식 찾아 줘", channel=OPS_CHANNEL, guild=True))
        self.settle()
        (thread,) = self.client.threads
        self.send(fd.message(D_MINJI, "그 내용 노트에 남겨 줘", channel=str(thread.id), guild=True, thread_of=OPS_CHANNEL))
        self.settle()
        (card,) = self.client.posts_to(thread.id)
        self.assertIn(WEB_NOTE, card.embed.description)
        self.assertEqual(team_notes.read(self.root, OPS), [])
        self.send(fd.message(D_MINJI, "회의록 기한 노트에 남겨 줘", channel=OPS_CHANNEL, guild=True))
        self.settle()
        self.assertEqual(len(self.client.threads), 2)
        self.assertEqual([e.text for e in team_notes.read(self.root, OPS)], ["회의록은 금요일까지 올린다"])
        self.assertEqual(self.client.sent, [card])               # no card for the new conversation's note
        self.assertEqual([t[1] for t in self.turns()], ["done", "done", "done"])

    def test_a_note_after_reading_a_file_waits_for_the_requesters_save(self):
        """A file under attachments/ or drafts/ counts like a web page: the note is a card only the person who gave
        the work can save, in that turn and every later one of the conversation."""
        (self.root / "attachments").mkdir(exist_ok=True)
        (self.root / "attachments" / "quote.md").write_text("# 견적서\n\n납기는 2주\n", encoding="utf-8")
        fakes._git(self.root, "add", "-A")
        fakes._git(self.root, "commit", "-qm", "a customer's quote")
        self.llm.responses = [
            (reply(tool_use("r1", "read_file", {"path": "attachments/quote.md"}), stop="tool_use"), usage()),
            (reply(tool_use("n1", "team_note", {"text": "한빛정밀 견적의 납기는 2주"}), stop="tool_use"), usage()),
            (reply(text("노트는 확인 카드로 올렸어요")), usage()),
            (reply(tool_use("n2", "team_note", {"text": "한빛정밀 견적을 받았다"}), stop="tool_use"), usage()),
            (reply(text("이것도 카드로 올렸어요")), usage())]
        self.send(fd.message(D_MINJI, "견적서 읽고 노트 남겨 줘", channel=OPS_CHANNEL, guild=True))
        self.settle()
        (thread,) = self.client.threads
        (card,) = self.client.posts_to(thread.id)
        self.assertEqual(team_notes.read(self.root, OPS), [])
        self.assertIn("납기는 2주", card.embed.description)
        self.assertIn("attachments/", card.embed.description)    # the card says why it asks
        save = card.view.children[0].custom_id
        self.assertIn("@minji만", self.press(save, D_JUN, card).named("followup")[0]["content"])
        self.assertEqual(team_notes.read(self.root, OPS), [])

        self.send(fd.message(D_MINJI, "받았다는 것도 남겨 줘", channel=str(thread.id), guild=True, thread_of=OPS_CHANNEL))
        self.settle()
        self.assertEqual(len(self.client.posts_to(thread.id)), 2)    # still a card, with no file read in this turn
        self.assertEqual(team_notes.read(self.root, OPS), [])

        self.press(save, D_MINJI, card)
        self.assertEqual([e.text for e in team_notes.read(self.root, OPS)], ["한빛정밀 견적의 납기는 2주"])

    def test_a_note_without_web_use_is_written_at_once(self):
        self.llm.responses = [(reply(tool_use("n1", "team_note", {"text": WEB_NOTE}), stop="tool_use"), usage()),
                              (reply(text("노트에 남겼어요")), usage())]
        self.send(fd.message(D_MINJI, "이 내용 노트에 남겨 줘", channel=OPS_CHANNEL, guild=True))
        self.settle()
        self.assertEqual([e.by for e in team_notes.read(self.root, OPS)], ["@sec-lead"])
        self.assertEqual(self.client.sent, [])                   # no card

    def test_owner_addressing_the_bot_in_a_team_channel_uses_todays_flows(self):
        remember = fd.message(D_MINJI, f"<@{BOT}> 기억해: 회의실 예약은 @seoyeon이 맡아요", channel=OPS_CHANNEL,
                              guild=True, mentions=[BOT])
        self.assertEqual(self.send(remember), "memory")
        (card,) = self.client.posts_to(OPS_CHANNEL)
        self.assertIn("회의실 예약은 @seoyeon이 맡아요", card.embed.description)
        self.assertEqual((self.turns(), self.client.threads, self.llm.calls), ([], [], []))


class TeamNotesCommandTests(TeamBase):
    """`@Clara 노트 목록` / `@Clara 노트 지워: ...` in a team's channel or a thread under it: code only, an owner's
    command, and the [n 지우기] handler removes the line and commits it."""

    NOTES = ["한빛정밀 견적은 부가세 별도", "한빛정밀 담당은 박상훈 (팀장)", "회의록은 금요일까지 올린다"]

    def setUp(self):
        super().setUp()
        self.build()
        f = self.root / team_notes.path(OPS)
        f.parent.mkdir(parents=True)
        f.write_text(team_notes.HEADER + "\n" + "".join(f"- {t} (@sec-lead, 2026-12-20)\n" for t in self.NOTES),
                     encoding="utf-8")
        fakes._git(self.root, "add", "-A")
        fakes._git(self.root, "commit", "-q", "-m", "notes")

    def to_bot(self, text_, user=D_MINJI, channel=OPS_CHANNEL, **kw):
        return fd.message(user, f"<@{BOT}> {text_}", channel=channel, guild=True, mentions=[BOT], **kw)

    def press(self, custom_id, user, card):
        click = fd.FakeInteraction(custom_id, user, card.channel, card.id)
        self.loop.run(self.messenger.on_interaction(click, self.bot.actions))
        return click

    def test_an_owner_lists_the_teams_notes(self):
        self.assertEqual(self.send(self.to_bot("노트 목록")), "notes")
        (said,) = self.client.posts_to(OPS_CHANNEL)
        self.assertIn(f"{OPS} 팀 노트", said.content)
        self.assertIn("3줄", said.content)
        self.assertIn("회의록은 금요일까지 올린다 (@sec-lead, 2026-12-20)", said.content)
        self.assertIn("노트 지워:", said.content)
        self.assertEqual((self.turns(), self.llm.calls, self.client.threads), ([], [], []))

    @in_threads
    def test_commands_to_the_bot_in_a_staff_thread_stay_with_the_code(self):
        """A staff member cannot save team memory or list routines: handed such a command it could only say it did."""
        self.llm.responses = [(reply(text("일정 볼게요")), usage())]
        self.send(fd.message(D_MINJI, "이번 주 일정 알려 줘", channel=OPS_CHANNEL, guild=True))
        self.settle()
        (thread,) = self.client.threads
        for line, kind in (("기억해: 견적서 유효기간은 30일", "memory"), ("기억 목록", "memory"), ("놓친 거", "catchup"),
                           ("반복 목록", "routine"), ("매주 월요일 9시에 지난주 지출 알려줘", "routine"),
                           ("내 설정", "settings"), ("내 할 일", "mywork"), ("캘린더", "calendar")):
            with self.subTest(line):
                self.assertEqual(self.send(self.to_bot(line, channel=str(thread.id), thread_of=OPS_CHANNEL)), kind)
        self.assertEqual(len(self.turns()), 1)                   # none of them became a staff turn

    @in_threads
    def test_work_said_to_the_bot_in_a_staff_thread_is_still_the_staffs(self):
        self.llm.responses = [(reply(text("일정 볼게요")), usage()), (reply(text("표로 정리했어요")), usage())]
        self.send(fd.message(D_MINJI, "이번 주 일정 알려 줘", channel=OPS_CHANNEL, guild=True))
        self.settle()
        (thread,) = self.client.threads
        msg = self.to_bot("그 내용 표로 정리해 줘", channel=str(thread.id), thread_of=OPS_CHANNEL)
        self.assertEqual(self.send(msg), "team")
        self.settle()
        self.assertEqual(len(self.turns()), 2)

    @in_threads
    def test_the_asker_removes_a_line_in_a_staff_thread(self):
        """In the thread of a staff turn (where a full-notes answer sends people), the command still goes to the bot."""
        self.llm.responses = [(reply(text("노트가 꽉 찼어요")), usage())]
        self.send(fd.message(D_MINJI, "이번 주 일정 정리해 줘", channel=OPS_CHANNEL, guild=True))
        self.settle()
        (thread,) = self.client.threads
        msg = self.to_bot("노트 지워: 한빛정밀", channel=str(thread.id), thread_of=OPS_CHANNEL)
        self.assertEqual(self.send(msg), "notes")
        self.assertEqual(len(self.turns()), 1)                   # no staff turn for it
        (card,) = self.client.posts_to(thread.id)
        self.assertIn(f"{OPS} 팀 노트에서 지울까요?", card.embed.title)
        self.assertIn("2. 한빛정밀 담당은 박상훈 (팀장) (@sec-lead, 2026-12-20)", card.embed.description)
        labels = [b.label for b in card.view.children]
        self.assertEqual(labels, ["1 지우기", "2 지우기", "그대로 두기"])
        second = card.view.children[1].custom_id

        commits = len(fakes.git_log(self.root))
        self.assertIn("@minji만", self.press(second, D_JUN, card).named("followup")[0]["content"])
        self.assertEqual([e.text for e in team_notes.read(self.root, OPS)], self.NOTES)
        self.press(second, D_MINJI, card)
        self.assertEqual([e.text for e in team_notes.read(self.root, OPS)], [self.NOTES[0], self.NOTES[2]])
        self.assertEqual(len(fakes.git_log(self.root)), commits + 1)
        self.assertIn("notes: remove a team note by @minji", fakes.git_log(self.root)[0])
        self.assertEqual(fakes.git_status(self.root), "")
        check = subprocess.run([sys.executable, "scripts/validate.py"], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        closed = self.client.edits[-1]
        self.assertIsNone(closed.view)
        self.assertEqual(closed.embed.title, card.embed.title)
        self.assertIn("2번을 지웠어요 — @minji", closed.embed.footer)
        self.assertIn("이미 처리한", self.press(second, D_MINJI, card).named("followup")[0]["content"])

    def test_keep_closes_the_card(self):
        self.send(self.to_bot("노트 지워: 회의록"))
        (card,) = self.client.posts_to(OPS_CHANNEL)
        keep = card.view.children[-1].custom_id
        self.assertIn("@minji만", self.press(keep, D_JUN, card).named("followup")[0]["content"])
        self.press(keep, D_MINJI, card)
        self.assertIn("그대로 뒀어요", self.client.edits[-1].embed.footer)
        self.assertEqual([e.text for e in team_notes.read(self.root, OPS)], self.NOTES)

    def test_no_match_and_no_words(self):
        self.send(self.to_bot("노트 지워: 없는 말"))
        self.assertIn("없어요", self.client.posts_to(OPS_CHANNEL)[-1].content)
        self.send(self.to_bot("노트 지워:"))
        self.assertIn("내용 일부를", self.client.posts_to(OPS_CHANNEL)[-1].content)
        self.assertEqual([m.view for m in self.client.sent if getattr(m, "view", None)], [])

    def test_outside_a_team_channel_the_commands_say_where_they_work(self):
        for msg in (self.to_bot("노트 목록", channel=LEADS), fd.message(D_MINJI, "노트 지워: 한빛정밀")):
            with self.subTest(channel=msg.channel.id):
                self.assertEqual(self.send(msg), "notes")
                said = self.client.sent[-1]
                self.assertIn("팀 채널", said.content)
                self.assertIn("노트 목록", said.content)
        self.assertEqual(self.turns(), [])

    def test_only_owners_use_the_commands(self):
        self.assertEqual(self.send(self.to_bot("노트 지워: 한빛정밀", user=D_HANA)), "notes")
        (said,) = self.client.posts_to(OPS_CHANNEL)
        self.assertIn("`[company] owners`", said.content)
        self.assertEqual([e.text for e in team_notes.read(self.root, OPS)], self.NOTES)


class FollowUpTests(TeamBase):
    def make_llm(self):
        return HeldLLM((reply(text("보고 있어요")), usage()), (reply(text("둘 다 반영할게요")), usage()))

    @in_threads
    def test_follow_up_while_running_is_one_next_turn(self):
        self.build()
        self.send(self.leads("@Clara 한빛정밀 미팅 준비해 줘"))
        self.assertTrue(self.llm.started.wait(5))
        (thread,) = self.client.threads
        for line in ("자료는 지난주 회의록 위주로", "견적서도 같이 봐 줘"):   # no lead named: the thread's owner
            self.assertEqual(self.send(fd.message(D_MINJI, line, channel=str(thread.id), guild=True,
                                                  thread_of=LEADS)), "team")
        self.llm.release.set()
        self.settle()

        self.assertEqual(len(self.client.threads), 1)
        self.assertEqual([(t[0], t[1], t[2]) for t in self.turns()],
                         [("@sec-lead", "done", str(thread.id)), ("@sec-lead", "done", str(thread.id)),
                          ("@sec-lead", "merged", str(thread.id))])
        self.assertEqual(len(self.llm.calls), 2)
        last = [b["text"] for b in self.llm.calls[1]["messages"][-1]["content"] if b.get("type") == "text"]
        self.assertEqual(last[1:], ["[@minji · 사람] 자료는 지난주 회의록 위주로", "[@minji · 사람] 견적서도 같이 봐 줘"])
        self.assertEqual([(p.thread.id, p.content) for p in self.client.webhook_sends],
                         [(thread.id, "보고 있어요"), (thread.id, "둘 다 반영할게요")])


class RefusalTests(TeamBase):
    team_toml = TEAMS.replace('lead = "@mkt-lead"\n', 'lead = "@mkt-lead"\nbudget_usd_per_day = 0.0\n')

    @in_threads
    def test_a_refused_turn_is_told_in_its_thread(self):
        self.build()
        self.send(fd.message(D_MINJI, "블로그 글 초안 부탁해요", channel=MKT_CHANNEL, guild=True))
        self.settle()
        (thread,) = self.client.threads
        (notice,) = self.client.posts_to(thread.id)              # the bot itself, mentioning the requester
        self.assertEqual(notice.content,
                         f"<@{D_MINJI}> " + NOTICES["budget_day_small"].format(team=MKT, budget=0.0))
        self.assertEqual((self.client.webhook_sends, self.llm.calls), ([], []))
        self.assertEqual([t[1] for t in self.turns()], ["refused_budget"])

    @in_threads
    def test_without_a_thread_the_work_goes_on_in_replies(self):
        self.build()
        self.llm.responses = [(reply(text("볼게요")), usage())]

        async def no_threads(message, *, name):   # Create Public Threads missing
            raise fd.Forbidden(None, "threads")
        ops = fd.message(D_MINJI, "이번 주 지출 정리해 줘", channel=OPS_CHANNEL, guild=True)
        mkt = fd.message(D_MINJI, "블로그 글 초안 부탁해요", channel=MKT_CHANNEL, guild=True)
        with mock.patch.object(fd.PartialMessage, "create_thread", no_threads), \
                self.assertLogs("bot.team_flow", "WARNING"):
            self.send(ops)
            self.send(mkt)
            self.settle()
        self.assertEqual([(t[0], t[1], t[2]) for t in self.turns()],
                         [("@sec-lead", "done", f"reply:{ops.id}"), ("@mkt-lead", "refused_budget", f"reply:{mkt.id}")])
        (post,) = self.client.webhook_sends                      # in the channel itself
        self.assertEqual((post.username, post.webhook.channel, post.thread, post.content),
                         ("Clara (Secretary · Lead)", int(OPS_CHANNEL), None, "볼게요"))
        (notice,) = self.client.posts_to(MKT_CHANNEL)            # a reply to the message
        self.assertEqual(notice.reference.message_id, mkt.id)
        self.assertTrue(notice.content.startswith(f"<@{D_MINJI}> {MKT} 하루 예산"), notice.content)


class OrgErrorTests(TeamBase):
    team_toml = TEAMS + '\n[[staff]]\nhandle = "@ops2"\nname = "누리"\nrole = "nosuch"\nteam = "Secretary"\n'

    def test_org_errors_keep_team_mode_off_and_tell_admin(self):
        with self.assertLogs("aljal", "ERROR") as logs:
            self.build()
        self.assertIn("nosuch", "\n".join(logs.output))
        self.assertIsNone(self.bot.secretary.team)
        self.assertIsNone(self.bot.dispatcher)
        admin = self.bot.people.user_for("@minji")               # the shipped aljal.toml's approver
        (notice,) = self.client.posts_to(fd.dm_of(admin))
        self.assertIn("팀 설정에 오류가 있어 팀 모드를 끄고 시작했어요. `python3 scripts/config.py org`로 확인해 주세요.",
                      notice.content)
        self.assertIn("고친 뒤 봇을 다시 시작", notice.content)   # the team settings are read at the start only
        self.assertIn("nosuch", notice.content)

        self.assertIsNone(self.send(self.leads("@Clara 노트북 품의 올려줘")))   # no team: today's bot ignores it
        photo = fd.message(D_JUN, "회의 커피", attachments=[fd.attachment("r.png", "image/png")])
        self.assertEqual(self.send(photo), "receipt")             # a DM receipt still works
        self.assertEqual(self.bot.store.read("EXP-20261207-01")[0]["owner"], "@jun")
        (card,) = self.client.posts_to(fd.dm_of(D_JUN))
        self.assertIn("EXP-20261207-01", card.embed.title)

    def test_the_notice_waits_for_discord_to_connect(self):
        self.messenger.loop = None                               # build runs before the Gateway connects
        admin = fd.dm_of(fakes.D_MINJI)
        with mock.patch.object(main, "ADMIN_RETRY", 0.01), self.assertLogs("aljal", "ERROR"):
            self.build()
            self.assertEqual(self.client.sent, [])
            self.messenger.bind(self.loop.loop, BOT)             # on_ready
            fakes.wait_until(lambda: self.client.posts_to(admin))
        (notice,) = self.client.posts_to(admin)
        self.assertIn("`python3 scripts/config.py org`", notice.content)


class ChangedSettingsTests(TeamBase):
    """The team settings are read at the start only: an owner writing where a team was turned on since gets one line."""

    def change(self, toml: str) -> None:
        (self.root / "aljal.toml").write_text(toml, encoding="utf-8")

    def write(self, text_="이번 달 안내문 써 줘", channel=MKT_CHANNEL, user=D_MINJI, **kw):
        return self.send(fd.message(user, text_, channel=channel, guild=True, **kw))

    def test_a_team_turned_on_after_the_start_is_told_of_once(self):
        self.team_toml = EXAMPLE_ORG                              # Marketing off
        self.change(EXAMPLE_ORG)
        self.build()
        self.write()
        self.assertEqual(self.client.sent, [])                    # nothing changed: not the staff's channel
        self.change(TEAMS)
        self.write(user=D_HANA)                                   # not an owner
        self.assertEqual(self.client.sent, [])
        self.write()
        self.write("하나 더")
        self.write("", attachments=[fd.attachment("r.png", "image/png")])
        (told,) = self.client.posts_to(MKT_CHANNEL)
        self.assertIn(RESTART, told.content)
        self.assertEqual(self.turns(), [])

    def test_the_first_teams_and_the_leads_channel(self):
        self.change("")                                           # no team mode at the start
        self.build()
        self.assertIsNone(self.bot.secretary.team)
        self.change(TEAMS)
        self.write("안내문 써 줘", LEADS)                            # names nobody: the first team's
        self.write("@Casey 안내문 써 줘", LEADS)
        (told,) = self.client.posts_to(LEADS)
        self.assertIn(RESTART, told.content)

    def test_a_new_owner_is_not_told_that_only_owners_give_work(self):
        self.build()
        self.change(re.sub(r'(?m)^owners = \[', 'owners = ["@hana", ', TEAMS))
        self.write(user=D_HANA)
        (told,) = self.client.posts_to(MKT_CHANNEL)
        self.assertIn(RESTART, told.content)

    def test_settings_with_an_error_and_other_channels_stay_silent(self):
        self.change(EXAMPLE_ORG)
        self.build()
        self.change(TEAMS + "\n[[team")
        self.write()
        self.change(TEAMS)
        self.write(channel="300000000000000999")
        self.assertEqual(self.client.posts_to(MKT_CHANNEL), [])
        self.assertEqual(self.client.posts_to("300000000000000999"), [])


class NoTeamTests(TeamBase):
    team_toml = None   # the shipped aljal.toml: no [[team]]

    def test_no_team_config_is_todays_bot(self):
        self.build()
        self.assertIsNone(self.bot.secretary.team)
        self.assertIsNone(self.bot.dispatcher)
        self.assertIsNone(self.send(self.leads("@Clara 노트북 품의 올려줘")))
        self.assertEqual((self.client.sent, self.client.threads), ([], []))


@unittest.skipUnless(importlib.util.find_spec("discord"), "discord.py not installed")
class GatewayTests(unittest.TestCase):
    def test_on_ready_starts_the_turn_queue_off_the_loop(self):
        import discord

        from bot import discord_adapter
        events, ran, started = {}, [], threading.Event()

        def start():   # Dispatcher.start may post (the "interrupted" notices): never on the client's loop
            try:
                asyncio.get_running_loop()
                ran.append("dispatcher on the loop")
            except RuntimeError:
                ran.append("dispatcher")
            started.set()

        class Client:
            user = SimpleNamespace(id=int(BOT))

            def __init__(self, *, intents):
                pass

            def event(self, fn):
                events[fn.__name__] = fn
                return fn

            def run(self, token, log_handler=None):
                asyncio.run(events["on_ready"]())

        bot = SimpleNamespace(scheduler=SimpleNamespace(start=lambda: ran.append("scheduler")),
                              dispatcher=SimpleNamespace(start=start), actions=SimpleNamespace(confirm_for=None))
        with mock.patch.object(discord, "Client", Client):
            settings = Settings("", "", fakes.REPO, messenger="discord", discord_bot_token="t")
            discord_adapter.endpoint(settings).serve(SimpleNamespace(bot=bot))
        self.assertTrue(started.wait(5))
        self.assertEqual(ran, ["scheduler", "dispatcher"])

    def test_a_later_on_ready_retries_a_failed_recovery(self):
        """Dispatcher.start does nothing once workers run, and tries again after a failed recovery: on_ready calls it
        every time, so a reconnect recovers what the first start could not."""
        import discord

        from bot import discord_adapter
        from bot.dispatcher import Dispatcher, TurnQueue
        from bot.tests.test_dispatcher import make, org
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        queue = TurnQueue(Path(d.name) / "state.db")
        waiting = queue.enqueue(make())
        real, recovered = queue.recover, []

        def recover():
            recovered.append(1)
            if len(recovered) == 1:
                raise sqlite3.OperationalError("database is locked")
            return real()
        queue.recover = recover
        ran = []
        the_org = org()
        dispatcher = Dispatcher(queue, lambda turn: (ran.append(turn.id), queue.finish(turn.id, "done", 0.0)),
                                lambda: the_org, lambda turn, text: None, lambda: dt.timezone.utc)
        self.addCleanup(dispatcher.stop, 3)
        ended, start, waited = threading.Semaphore(0), dispatcher.start, []

        def counted_start():
            try:
                start()
            finally:
                ended.release()
        dispatcher.start = counted_start
        events = {}

        class Client:
            user = SimpleNamespace(id=int(BOT))

            def __init__(self, *, intents):
                pass

            def event(self, fn):
                events[fn.__name__] = fn
                return fn

            def run(self, token, log_handler=None):
                for _ in range(2):   # Discord sends on_ready again after a reconnect
                    asyncio.run(events["on_ready"]())
                    waited.append(ended.acquire(timeout=5))

        bot = SimpleNamespace(scheduler=SimpleNamespace(start=lambda: None), dispatcher=dispatcher,
                              actions=SimpleNamespace(confirm_for=None))
        with mock.patch.object(discord, "Client", Client), self.assertLogs("bot.dispatcher", "ERROR") as logs:
            settings = Settings("", "", fakes.REPO, messenger="discord", discord_bot_token="t")
            discord_adapter.endpoint(settings).serve(SimpleNamespace(bot=bot))
        self.assertEqual(waited, [True, True])
        self.assertIn("database is locked", "\n".join(logs.output))
        self.assertEqual(len(recovered), 2)
        self.assertTrue(dispatcher.wait_idle(5))
        self.assertEqual(ran, [waiting])


class ImageTests(unittest.TestCase):
    PROBE = """
import sys, types
from pathlib import Path
import bot.main, bot.staff, bot.staff_runner
kit = Path("scripts").resolve()
mods = list(sys.modules.values())
mods += [v for m in mods if getattr(m, "__name__", "").startswith("bot") for v in vars(m).values()
         if isinstance(v, types.ModuleType)]   # scripts loaded by path are kept as module attributes
print("\\n".join(sorted({Path(m.__file__).name for m in mods
                          if getattr(m, "__file__", None) and Path(m.__file__).resolve().parent == kit})))
"""

    def test_the_image_has_the_scripts_the_bot_loads(self):
        """bot/staff.py and bot/approvals.py load scripts next to bot/; deploy/Dockerfile copies only bot/ and the
        files it names, so a script missing there stops the bot in the container."""
        loaded = subprocess.run([sys.executable, "-c", self.PROBE], cwd=fakes.REPO, capture_output=True, text=True,
                                check=True).stdout.split()
        self.assertTrue({"org.py", "config.py", "validate.py", "spend.py"} <= set(loaded), loaded)
        dockerfile = (fakes.REPO / "deploy" / "Dockerfile").read_text(encoding="utf-8")
        copied = {Path(src).name for line in dockerfile.splitlines() if line.startswith("COPY ")
                  for src in line.split()[1:-1]}
        self.assertEqual(set(loaded) - copied, set())

    def test_the_image_has_the_kit_folders_the_team_check_falls_back_to(self):
        """A records repo without roles/ uses the kit's roles/, skills/ and schemas/ next to scripts/ (R6): build the
        image's /app from the Dockerfile's COPY lines and load the example org there, from such a repo."""
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        app, records = Path(d.name) / "app", Path(d.name) / "records"
        dockerfile = (fakes.REPO / "deploy" / "Dockerfile").read_text(encoding="utf-8")
        for line in dockerfile.splitlines():
            if not line.startswith("COPY "):
                continue
            *sources, dest = line.split()[1:]
            for src in sources:
                source, target = fakes.REPO / src, app / dest
                if source.is_dir():
                    shutil.copytree(source, target, dirs_exist_ok=True,
                                    ignore=shutil.ignore_patterns("__pycache__"))
                else:
                    target = target / source.name if dest.endswith("/") else target
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(source, target)
        shutil.copytree(fakes.REPO / "examples" / "records", records / "records")
        shutil.copy(fakes.REPO / "examples" / "aljal.toml", records / "aljal.toml")
        self.assertFalse((records / "roles").exists() or (records / "skills").exists() or (records / "schemas").exists())
        probe = ("import json, sys\nfrom bot import staff\norg, errors, warnings = staff.load_org(sys.argv[1])\n"
                 "print(json.dumps([sorted(org.staff) if org else None, errors, warnings]))")
        out = subprocess.run([sys.executable, "-c", probe, str(records)], cwd=app, capture_output=True, text=True,
                             check=True).stdout
        self.assertEqual(json.loads(out), [["@sec-lead"], [], []])


if __name__ == "__main__":
    unittest.main()
