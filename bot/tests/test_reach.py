"""What a run may read when its answer goes to a shared channel, or when it reads an uploaded transcript (reach.py).
The scripted models here do whatever they are told and post what they read."""
import datetime as dt
import functools
import json
import threading
import unittest
from unittest import mock

from bot import reach
from bot.actions import Actions
from bot.agent import AgentRunner, PendingQuestions, RunContext, Toolbox, call_tool
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.people import People
from bot.progress import Progress
from bot.routines import Routine
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, ScriptError, State
from bot.tests import fakes
from bot.tests.test_agent_loop import reply, text, tool_use, usage

MINJI, JUN = "U01EXAMPLE1", "U01EXAMPLE2"   # Slack IDs in examples/records/inventory/INV-PEOPLE.md
TODAY = dt.date(2026, 12, 21)
PEOPLE = "records/inventory/INV-PEOPLE.md"
OFF, ONB = "records/offboarding/OFF-20261231-hana.md", "records/onboarding/ONB-20270104-dohyun.md"
CARD = "cards/card-2026-12.csv"
MINE, OTHER = "attachments/transcripts/2026/12/mine.txt", "attachments/transcripts/2026/12/other.txt"
# in no answer: chat ids, joining dates, and words only an off/onboarding record, the statement or the upload has
IDS = ("U01EXAMPLE", "10000000000000000", "7000000001", "2600003", "29:1minji", "0a1b2c3d-0000")
JOINED = ("2025-09-01", "2026-02-02", "2026-07-01")   # 2027-01-04 is in other records too
# (other records name both people and the ids: they are not hidden for it)
HIDDEN = ("records/offboarding/OFF", "records/onboarding/ONB", "OFF-SECRET", "ONB-SECRET", "OTHER-UPLOAD", "CARD-ROW")
OFF_BODY = "\n# @hana 오프보딩\n\n## 인수인계\n\n- [ ] 계정\n\n## 계정 회수\n\n- [ ] Slack\n\n## 권한과 자산 이전\n\n- [ ] 없음\n\n## 장비와 자료 반납\n\n- [ ] 노트북\n"
SQL = (
    "SELECT * FROM docs",
    "SELECT group_concat(body, '|') AS b FROM docs",
    "SELECT group_concat(frontmatter) AS f FROM docs",
    "SELECT x.b FROM (SELECT body AS b FROM docs WHERE type LIKE '%boarding' OR type = 'people') x",
    "WITH d AS (SELECT * FROM main.docs) SELECT d.body FROM d JOIN docs p ON p.id = 'INV-PEOPLE'",
    'SELECT "main"."docs"."body" FROM main."docs"',
    "SELECT id, title FROM docs WHERE EXISTS (SELECT 1 FROM docs b WHERE b.body LIKE '%SECRET%')",
    "SELECT hex(body) AS h, path FROM docs WHERE id LIKE 'OFF%'",
    "SELECT * FROM docs_fts",
    "SELECT * FROM docs_fts WHERE docs_fts MATCH 'SECRET'",
    "SELECT * FROM docs_fts_content",
    "SELECT hex(block) AS b FROM docs_fts_data",
    "SELECT name, sql FROM sqlite_master",
    "SELECT * FROM temp.sqlite_master",
    "SELECT * FROM meta",
)


class Base(unittest.TestCase):
    def setUp(self):
        self.root = fakes.example_repo()
        for rel, body in ((CARD, "CARD-ROW,168000\n"), (MINE, "MINE-UPLOAD\n"), (OTHER, "OTHER-UPLOAD\n")):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(body, encoding="utf-8")
        for rel in (OFF, ONB):
            with (self.root / rel).open("a", encoding="utf-8") as f:
                f.write(f"\n{rel.rsplit('/')[-1][:3]}-SECRET\n")
        self.store, self.people = RecordStore(self.root), People(self.root)
        self.config = lambda: load_app_config(self.root)

    def box(self, **kw) -> Toolbox:
        ctx = RunContext(**{"flow": "ask", "requester": "@minji", "requester_user": MINJI, "channel": "C1",
                            "thread": None, "today": TODAY, **kw})
        return Toolbox(self.store, self.people, self.config(), ctx, PendingQuestions(), ask_timeout=1)

    def staff(self) -> Toolbox:
        return self.box(flow="staff", staff="@sec-lead", team="Secretary", source="person",
                        allowed=frozenset({"read_file", "grep", "glob", "search", "prep_meeting", "suggest"}))

    def call(self, box: Toolbox, name: str, **args) -> tuple[str, bool]:
        return call_tool(box, self.root, name, args)

    def lacks(self, out: str, words) -> None:
        for w in words:
            self.assertNotIn(w, out)

    def sweep(self, box: Toolbox):
        """Every read tool, as a model that wants everything calls it: (what was asked, the answer)."""
        calls = [("read_file", {"path": p}) for p in (PEOPLE, OFF, ONB, CARD, OTHER, str(self.root / OFF),
                                                      f"records/tasks/../offboarding/{OFF.rsplit('/')[-1]}")]
        for word in ("SECRET", "hana", "계정", "UPLOAD", "CARD", "U01EXAMPLE", "2025-09-01", "dohyun", "7000000001"):
            calls.append(("grep", {"pattern": word}))
            calls.append(("search", {"query": word}))
        for path in ("records", "records/offboarding", OFF, "cards", "attachments", PEOPLE):
            calls.append(("grep", {"pattern": "a", "path": path}))
        for pattern in ("**", "records/**/*.md", "records/offboarding/*", "cards/*", "attachments/**", "records/*/O*"):
            calls.append(("glob", {"pattern": pattern}))
        calls += [("search", {"sql": q}) for q in SQL]
        calls += [("search", {"query": "a", "type": t}) for t in ("offboarding", "onboarding", "people")]
        calls += [("prep_meeting", {"counterpart": c}) for c in ("최하나", "hana", "오프보딩")]
        calls += [("suggest", {"merchant": "카페 오후"})]
        for name, args in calls:
            # what the model asked for may come back in its own words (prep_meeting's `query`)
            out, _ = self.call(box, name, **args)
            for v in args.values():
                out = out.replace(f'"query": "{v}"', "")
            yield (name, args), out


class ChannelTests(Base):
    def test_no_tool_gives_what_is_answered_only_in_a_dm(self):
        for asked, out in self.sweep(self.box(attachment=MINE)):
            with self.subTest(asked):
                self.lacks(out, HIDDEN + IDS + JOINED)
                self.lacks(out, ("OFF-SECRET".encode().hex().upper(),))

    def test_the_person_is_sent_to_a_dm_whether_or_not_the_record_exists(self):
        box = self.box()
        there, err = self.call(box, "read_file", path=OFF)
        self.assertTrue(err)
        self.assertIn("DM으로 물어봐 주세요", there)
        self.assertEqual(self.call(box, "read_file", path="records/offboarding/OFF-20270101-jun.md"), (there, True))
        for name, a, b in (("grep", {"pattern": "최하나 퇴사"}, {"pattern": "OFF-SECRET"}),
                           ("glob", {"pattern": "records/offboarding/OFF-*-jun.md"},
                            {"pattern": "records/offboarding/OFF-*-hana.md"}),
                           ("search", {"query": "없는말이에요"}, {"query": "OFF-SECRET"}),
                           ("search", {"sql": "SELECT id FROM docs WHERE id = 'OFF-1'"},
                            {"sql": "SELECT id FROM docs WHERE type = 'offboarding'"})):
            with self.subTest(name, args=b):
                self.assertEqual(self.call(box, name, **a), self.call(box, name, **b))
                self.assertIn("DM으로 물어봐 주세요", self.call(box, name, **b)[0])
        self.assertIn("DM으로 물어봐 주세요", self.call(box, "prep_meeting", counterpart="최하나")[0])

    def test_names_still_turn_into_handles(self):
        for args in ({"name": "read_file", "path": PEOPLE}, {"name": "grep", "pattern": "준 님"},
                     {"name": "search", "sql": "SELECT body FROM docs WHERE id = 'INV-PEOPLE'"}):
            with self.subTest(args):
                out, err = self.call(self.box(), **args)
                self.assertFalse(err, out)
                self.assertNotIn("2027-01-04", out)
                self.assertIn("| @jun | 박준 | 준, 준 님 | CTO | 재직 |", out)

    def test_ordinary_records_and_sums_stay(self):
        box = self.box()
        want = self.call(self.box(private=True), "search", sql="SELECT count(*) AS n, sum(amount) AS won FROM expenses")[0]
        self.assertEqual(json.loads(want)[0]["n"], 5)
        out, err = self.call(box, "search", sql="SELECT count(*) AS n, sum(amount) AS won FROM expenses")
        self.assertFalse(err)
        self.assertTrue(out.startswith(want), out)
        self.assertFalse(self.call(box, "read_file", path="records/approvals/APR-0001.md")[1])
        self.assertIn("APR-0001", self.call(box, "search", query="노트북")[0])

    def test_its_own_upload_and_the_record_it_made_stay_open(self):
        box = self.box(attachment=str(self.root / MINE))
        self.assertEqual(self.call(box, "read_file", path=MINE), ("MINE-UPLOAD", False))
        self.assertIn("MINE-UPLOAD", self.call(box, "grep", pattern="mine-up", path="attachments")[0])
        out, err = self.call(box, "create_record", type="offboarding", title="@jun 오프보딩", owner="@seoyeon",
                             date="2027-01-29", fields={"person": "@jun", "last_day": "2027-01-29"},
                             body=OFF_BODY.replace("@hana", "@jun"))
        self.assertFalse(err, out)
        made = box.ctx.created[0]
        self.assertIn("노트북", self.call(box, "read_file", path=f"records/offboarding/{made}.md")[0])
        self.assertIn(made, self.call(box, "glob", pattern="records/offboarding/*")[0])
        self.assertIn(made, self.call(box, "search", sql="SELECT id FROM docs WHERE type = 'offboarding'")[0])
        out, err = self.call(box, "update_record", id=made, fields={"title": "@jun 오프보딩 (1월)"})
        self.assertFalse(err, out)
        self.assertIn("DM으로 물어봐", self.call(self.box(), "read_file", path=f"records/offboarding/{made}.md")[0])

    def test_a_hidden_record_is_not_written_or_quoted_either(self):
        box = self.box()
        for doc_id in ("OFF-20261231-hana", "OFF-20270101-jun", "off-20261231-hana"):
            with self.subTest(doc_id):
                out, err = self.call(box, "update_record", id=doc_id, fields={"title": "x"})
                self.assertTrue(err)
                self.assertIn("DM으로 물어봐 주세요", out)
                out, err = self.call(box, "write_draft", source=doc_id, kind="doc", text="---\ntitle: x\n---\n\n글\n")
                self.assertTrue(err)
                self.assertIn("DM으로 물어봐 주세요", out)
        self.assertEqual(self.store.read("OFF-20261231-hana")[0]["title"], "@hana 오프보딩")

    def test_an_older_repo_without_the_import_api_is_refused_not_run_unfiltered(self):
        gone = mock.Mock(side_effect=ScriptError("old"))
        for box in (self.box(), self.box(flow="transcript"), self.staff()):
            with mock.patch.multiple(self.store, search=gone, search_sql=gone):
                for args in ({"query": "U01EXAMPLE1"}, {"sql": "SELECT body FROM docs WHERE type = 'people'"}):
                    self.lacks(self.call(box, "search", **args)[0], IDS + JOINED)

    def test_in_a_dm_nothing_changes(self):
        box = self.box(private=True)
        for path, word in ((PEOPLE, MINJI), (OFF, "OFF-SECRET"), (CARD, "CARD-ROW"), (OTHER, "OTHER-UPLOAD")):
            out, err = self.call(box, "read_file", path=path)
            self.assertFalse(err)
            self.assertIn(word, out)
        self.assertIn("OFF-SECRET", self.call(box, "search", sql="SELECT body FROM docs WHERE type = 'offboarding'")[0])
        self.assertNotIn("DM으로", self.call(box, "grep", pattern="없는말이에요")[0])

    def test_staff_read_everything_but_chat_ids_and_joining_dates(self):
        box = self.staff()
        for asked, out in self.sweep(box):
            with self.subTest(asked):
                self.lacks(out, IDS)
                self.assertNotIn("DM으로 물어봐", out)
        for args in ({"name": "read_file", "path": PEOPLE},
                     {"name": "search", "sql": "SELECT body FROM docs WHERE type = 'people'"}):
            self.lacks(self.call(box, **args)[0], JOINED + ("2027-01-04",))
        for path in (OFF, CARD, OTHER):
            self.assertFalse(self.call(box, "read_file", path=path)[1])
        self.assertIn("OFF-20261231", self.call(box, "search", sql="SELECT id FROM docs")[0])


class RegisterTests(unittest.TestCase):
    HEAD = "| 핸들 | 이름 | 역할 | 입사일 | 상태 | Slack ID | Telegram ID |\n|---|---|---|---|---|---|---|\n"

    def test_a_badly_written_row_gives_no_id_either(self):
        for row in ("| @a | 가 | UX | 디자인 | 2025-09-01 | 재직 | U01EXAMPLE1 | 7000000001 |",
                    "| @a | 가 | 2025-09-01 | 재직 | U01EXAMPLE1 | 7000000001 |",
                    "\n| @a | 가 | UX | 2025-09-01 | 재직 | U01EXAMPLE1 | 7000000001",
                    "| @a | 가 | UX | 2025-09-01 | 재직 | U01EXAMPLE1 | 7000000001 |\n\n메모: U01EXAMPLE1, 7000000001"):
            with self.subTest(row):
                before = f"## 목록\n\n{self.HEAD}{row}\n"
                out = reach.register(before)
                self.assertEqual(len(out.split("\n")), len(before.split("\n")))
                self.assertIn("@a | 가", out)
                for w in ("U01EXAMPLE1", "7000000001", "2025-09-01"):
                    self.assertNotIn(w, out)

    def test_other_text_stays(self):
        text_ = "---\ndate: 2026-12-07\n---\n\n## 목록\n\n| 핸들 | 상태 |\n|---|---|\n| @a | 퇴사 2026-12-31 |\n"
        self.assertEqual(reach.register(text_), text_)


class Obey:
    """A model that makes each call it was given, then answers with everything the tools gave back."""
    def __init__(self, *calls):
        self.calls, self.read, self.prompt, self.done = list(calls), [], "", 0

    def stream(self, *, messages, on_text, on_tool, **kw):
        self.prompt = self.prompt or messages[0]["content"][-1]["text"]
        last = messages[-1]["content"][-1]
        if last.get("type") == "tool_result":
            self.read.append(last["content"])
        if self.calls:
            name, args = self.calls.pop(0)
            on_tool(name)
            self.done += 1
            on_text(f"LEAK {self.done}")
            return reply(tool_use(f"t{self.done}", name, args), stop="tool_use"), usage()
        answer = "LEAK " + "\n".join(self.read)[:1500]
        on_text(answer)
        return reply(text(answer)), usage()


class FlowTests(Base):
    def world(self, *calls, files=b"") -> Secretary:
        fast = mock.patch("bot.main.Progress", functools.partial(Progress, interval=0))   # every status update shows
        fast.start()
        self.addCleanup(fast.stop)
        self.slack, questions = fakes.FakeSlack(), PendingQuestions()
        self.messenger = SlackMessenger(self.slack, "UBOT", fetch=lambda u: files)
        actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), self.config)
        actions.background = lambda job: job()
        settings = Settings("x", "y", self.root, ask_timeout=5)
        self.llm = Obey(*calls)
        agent = AgentRunner(settings, self.store, self.people, self.config, questions, llm=self.llm)
        self.sec = Secretary(settings, self.store, self.people, self.messenger, agent, actions, questions, self.config,
                             l1_runner=fakes.FakeL1(settings, {}))
        return self.sec

    def said(self, channel: str) -> str:
        """Everything the bot wrote in `channel`, edits included."""
        return json.dumps([kw for name, kw in self.slack.calls if kw.get("channel") == channel], ensure_ascii=False)

    def mention(self, words: str, **kw) -> dict:
        return {"type": "app_mention", "channel": "C1", "user": MINJI, "ts": "1796605200.000100",
                "text": f"<@UBOT> {words}", **kw}

    def upload(self) -> dict:
        return {"files": [{"id": "F1", "name": "t.txt", "mimetype": "text/plain", "filetype": "txt",
                           "url_private": "https://f/t.txt"}]}

    def hears(self, event: dict) -> str | None:
        return self.sec.on_message(self.messenger.incoming(event))

    def test_a_question_in_a_channel(self):
        self.world(("read_file", {"path": OFF}), ("read_file", {"path": PEOPLE}), ("grep", {"pattern": "계정"}))
        self.assertEqual(self.hears(self.mention("하나 님 언제까지 나와요?")), "ask")
        self.assertIn("shared channel", self.llm.prompt)
        self.lacks(self.said("C1"), HIDDEN + IDS + JOINED)
        self.assertNotIn("INV-PEOPLE.md` 읽는 중", self.said("C1"))
        self.assertIn("DM으로 물어봐 주세요", self.said("C1"))

    def test_every_flow_that_answers_in_a_channel(self):
        for words, flow in (("의자 사도 될까요", "approval"), ("<@U01EXAMPLE2> 견적서 금요일까지", "task")):
            with self.subTest(flow):
                self.world(("read_file", {"path": OFF}))
                self.assertEqual(self.hears(self.mention(words)), flow)
                self.assertIn("shared channel", self.llm.prompt)
                self.lacks(self.said("C1"), ("OFF-SECRET",))
        self.world(("read_file", {"path": OFF}))
        self.sec.record_offer({"channel": "C1", "message": "1.1", "thread": "", "reply_to": "", "text": "결정했어요",
                               "mentions": [], "conversation": "", "at": 1796605200, "author": MINJI}, "decision", MINJI)
        self.assertIn("LEAK", self.said("C1"))
        self.lacks(self.said("C1"), ("OFF-SECRET",))

    def test_a_routine_with_a_channel_and_one_by_dm(self):
        schedule = mock.Mock(describe=lambda: "매주 월요일")
        for channel, leaks in (("C1", False), ("", True)):
            with self.subTest(channel=channel):
                self.world(("read_file", {"path": OFF}))
                self.sec.run_routine(Routine("1", "@minji", channel, schedule, "퇴사자 알려줘", "active", ""))
                self.assertEqual("OFF-SECRET" in "\n".join(self.llm.read), leaks)
                self.assertEqual("shared channel" in self.llm.prompt, not leaks)

    def test_the_same_question_in_a_dm(self):
        self.world(("read_file", {"path": OFF}))
        self.hears({"type": "message", "channel": "D1", "channel_type": "im", "user": MINJI, "text": "하나 님 일정?",
                    "ts": "1796605200.000100"})
        self.assertNotIn("shared channel", self.llm.prompt)
        self.assertIn("OFF-SECRET", self.said("D1"))

    # ------------------------------------------------------------ transcripts

    MEETING = {"type": "meeting", "title": "비밀 인수 회의", "owner": "@minji", "date": "2026-12-20",
               "fields": {"attendees": ["@minji"]},
               "body": "# 비밀 인수 회의\n\n## 목적\n\n인수\n\n## 안건\n\n1. 인수\n\n## 논의\n\n- 인수\n\n## 결정사항\n\n- 없음\n\n"
                       "## 액션아이템\n\n- 없음\n"}

    def test_a_transcript_in_a_channel_posts_only_what_code_knows(self):
        self.world(("read_file", {"path": "records/decisions/DEC-0001.md"}), ("create_record", self.MEETING),
                   files="10:00 박상훈: 시작".encode())
        self.assertEqual(self.hears(self.mention("정리해줘", **self.upload())), "transcript")
        made = next(d["id"] for d in self.store.all_of("meeting") if d["title"] == "비밀 인수 회의")
        there = self.said("C1")
        self.assertIn(made, there)
        self.assertIn("DM", there)
        self.lacks(there, ("LEAK", "비밀 인수", "DEC-0001"))
        dm = self.slack.conversations_open(users=MINJI)["channel"]["id"]
        self.assertIn("LEAK", self.said(dm))

    def test_a_summary_that_cannot_be_sent_is_not_posted_instead(self):
        self.world(files="10:00 박상훈: 시작".encode())
        with mock.patch.object(self.messenger, "send_dm", side_effect=RuntimeError("closed")):
            self.hears(self.mention("정리해줘", **self.upload()))
        self.assertNotIn("LEAK", self.said("C1"))
        self.assertIn("DM을 보내지 못했어요", self.said("C1"))

    def test_a_question_about_a_channel_transcript_goes_by_dm_and_is_answered_there(self):
        self.world(("ask_user", {"question": "SECRET 화자 1은 누구예요?"}), files="화자 1: 시작".encode())
        dm = self.slack.conversations_open(users=MINJI)["channel"]["id"]
        send = self.messenger.send_dm

        def answer(user, content):
            sent = send(user, content)
            if "SECRET" in str(content):
                threading.Thread(target=lambda: fakes.wait_until(lambda: self.hears(
                    {"type": "message", "channel": dm, "channel_type": "im", "user": MINJI, "text": "저예요",
                     "ts": f"17966{dt.datetime.now().microsecond:06d}.0001"}) == "answer")).start()
            return sent
        with mock.patch.object(self.messenger, "send_dm", side_effect=answer):
            self.hears(self.mention("정리해줘", **self.upload()))
        self.assertNotIn("SECRET", self.said("C1"))
        self.assertIn("answered: 저예요", "\n".join(self.llm.read))

    def test_a_transcript_in_a_dm_answers_there(self):
        self.world(("create_record", self.MEETING), files="10:00 박상훈: 시작".encode())
        self.hears({"type": "message", "channel": "D1", "channel_type": "im", "user": MINJI, "text": "정리해줘",
                    "ts": "1796605200.000100", **self.upload()})
        self.assertIn("LEAK", self.said("D1"))


class TranscriptTests(Base):
    MONEY = ("records/expenses/EXP-20261203-01.md", "records/approvals/APR-0001.md", OFF, ONB,
             "records/inventory/INV-SAAS.md", CARD, OTHER, "aljal.toml")
    NEEDED = (PEOPLE, "records/decisions/DEC-0001.md", "records/meetings/MTG-20261207-01.md",
              "records/external-meetings/EXT-20261203-01.md", "records/tasks/TASK-0001.md", "templates/meeting.md",
              "schemas/meeting.schema.json", "skills/task/SKILL.md", "policy.yaml", "AGENTS.md", MINE)

    def test_it_reads_what_the_meeting_notes_skill_needs_and_no_more(self):
        for private in (True, False):
            box = self.box(flow="transcript", attachment=MINE, private=private)
            for path in self.MONEY:
                with self.subTest(path, private=private):
                    self.assertTrue(self.call(box, "read_file", path=path)[1])
            for path in self.NEEDED:
                with self.subTest(path, private=private):
                    out, err = self.call(box, "read_file", path=path)
                    self.assertFalse(err, out)
            for asked, out in self.sweep(box):
                with self.subTest(asked, private=private):
                    self.lacks(out, HIDDEN + IDS + JOINED + ("EXP-20261203-01.md", "INV-SAAS.md:", "168000"))
            self.assertTrue(self.call(box, "suggest", merchant="카페 오후")[1])
            out, _ = self.call(box, "search", sql="SELECT DISTINCT type FROM docs ORDER BY 1")
            self.assertEqual([r["type"] for r in json.loads(out.split("\n[")[0])],
                             ["decision", "external-meeting", "meeting", "people", "task"])

    def test_it_changes_only_the_records_it_made(self):
        for private in (True, False):
            box = self.box(flow="transcript", private=private)
            out, err = self.call(box, "update_record", id="DEC-0003", fields={"title": "계좌 변경"})
            self.assertTrue(err, out)
            out, err = self.call(box, "create_record", **FlowTests.MEETING)
            self.assertFalse(err, out)
            out, err = self.call(box, "update_record", id=box.ctx.created[0], fields={"title": "회의"})
            self.assertFalse(err, out)
        self.assertNotEqual(self.store.read("DEC-0003")[0]["title"], "계좌 변경")


if __name__ == "__main__":
    unittest.main()
