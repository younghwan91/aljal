"""Reply mail drafts after an external meeting: the write_draft tool, then the flow on Slack and Discord.

Nothing here can send mail: the bot has no such tool. The tests check the draft lands in drafts/
with `status: draft`, is committed, and that the uploader is told where it is.
"""
import datetime as dt
import unittest

from bot import drafts
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext, Toolbox
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State, parse
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.test_discord import DiscordBase
from bot.tests.test_main import FakeAgent, dm_photo

MAIL = """---
to: "박상훈 팀장 (한빛정밀) <(확인 필요)>"
cc: ""
subject: "[알잘] 12/7 미팅 감사드리며 후속 일정 정리해 드립니다"
---

박상훈 팀장님, 안녕하세요.
알잘 김민지입니다.

오늘 미팅에서 1월 PoC 4주를 진행하기로 했습니다.
저희는 12월 10일(목)까지 견적서와 데이터 보관 기준 문서를 보내드리겠습니다.
엑셀 점검표 샘플을 보내 주시면 가져오기 시험을 하겠습니다.

감사합니다.
김민지 드림
"""
EXT_BODY = ("## 목적\n\n도입 조건 확인\n\n## 상대가 원하는 것\n\n- 1월 PoC\n\n## 우리가 약속한 것\n\n"
            "- [ ] 견적서 (@minji, ~2026-12-10)\n\n## 다음 단계\n\n- [ ] 샘플 받기 (@seoyeon, ~2026-12-12)\n")


def text_of(result: dict) -> str:
    return result["content"][0]["text"]


def external_meeting(tb):
    r = tb.create_record({"type": "external-meeting", "title": "한빛정밀 · 도입 미팅", "owner": "@minji",
                          "date": "2026-12-07", "fields": {"company": "한빛정밀", "attendees": ["@minji", "@seoyeon"],
                                                           "counterparts": ["박상훈 (팀장)"]}, "body": EXT_BODY})
    assert "is_error" not in r, text_of(r)


def reply(tb):
    r = tb.write_draft({"source": "EXT-20261207-01", "kind": "mail", "text": MAIL})
    assert "is_error" not in r, text_of(r)


class WriteDraftToolTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        ctx = RunContext(flow="transcript", requester="@minji", requester_user="U0MINJI", channel="D1", thread=None,
                         today=dt.date(2026, 12, 7))
        self.tb = Toolbox(self.store, People(self.root), load_app_config(self.root), ctx, PendingQuestions())
        external_meeting(self.tb)

    def test_draft_is_written_committed_and_marked_draft(self):
        r = self.tb.write_draft({"source": "EXT-20261207-01", "kind": "mail",
                                 "text": MAIL.replace("---\n\n", "status: sent\n---\n\n", 1)})
        self.assertNotIn("is_error", r, text_of(r))
        self.assertIn("nothing was sent", text_of(r))
        self.assertEqual(self.tb.ctx.drafts, ["drafts/EXT-20261207-01-mail.md"])
        meta, body = parse((self.root / "drafts/EXT-20261207-01-mail.md").read_text(encoding="utf-8"))
        self.assertEqual((meta["source"], meta["status"]), ("EXT-20261207-01", "draft"))   # never "sent"
        self.assertEqual(meta["owner"], "@minji")                       # who may press [보냄]
        self.assertIn("12월 10일(목)까지", body)
        self.assertIn("drafts: mail for EXT-20261207-01 via Slack for @minji", fakes.git_log(self.root)[0])
        self.assertEqual(fakes.git_status(self.root), "")
        again = self.tb.write_draft({"source": "EXT-20261207-01", "kind": "mail", "text": MAIL})
        self.assertIn("drafts/EXT-20261207-01-mail-2.md", text_of(again))

    def test_without_a_record_the_platform_and_a_name(self):
        r = self.tb.write_draft({"source": "slack", "kind": "mail", "text": MAIL, "name": "year-end-thanks"})
        self.assertNotIn("is_error", r, text_of(r))
        self.assertTrue((self.root / "drafts/slack-20261207-year-end-thanks-mail.md").exists())

    def test_a_doc_needs_only_a_title_and_is_not_a_mail(self):
        doc = "---\ntitle: 협업툴 시장 조사\n---\n\n## 질문\n\n국내 시장 규모 (출처: <https://a.example>)\n"
        r = self.tb.write_draft({"source": "slack", "kind": "doc", "name": "market-size", "text": doc})
        self.assertNotIn("is_error", r, text_of(r))
        rel = "drafts/slack-20261207-market-size-doc.md"
        self.assertEqual(self.tb.ctx.drafts, [rel])
        self.assertFalse(drafts.is_mail(rel))   # no [보냄] card, no reply follow-up
        meta, body = parse((self.root / rel).read_text(encoding="utf-8"))
        self.assertEqual((meta["title"], meta["status"], meta["owner"]), ("협업툴 시장 조사", "draft", "@minji"))
        self.assertIn("국내 시장 규모", body)
        refused = self.tb.write_draft({"source": "slack", "kind": "doc", "name": "no-title",
                                       "text": "---\nsubject: s\n---\n\n본문\n"})
        self.assertIn("title is required", text_of(refused))

    def test_refusals(self):
        bad = {
            "kind must be": {"source": "EXT-20261207-01", "kind": "fax", "text": MAIL},
            "is not a record": {"source": "EXT-20991231-01", "kind": "mail", "text": MAIL},
            "give name": {"source": "slack", "kind": "mail", "text": MAIL, "name": "../../etc"},
            "frontmatter block": {"source": "EXT-20261207-01", "kind": "mail", "text": "박상훈 팀장님, 안녕하세요."},
            "subject is required": {"source": "EXT-20261207-01", "kind": "mail",
                                    "text": MAIL.replace('subject: "[알잘] 12/7 미팅 감사드리며 후속 일정 정리해 드립니다"\n', "")},
            "full card number": {"source": "EXT-20261207-01", "kind": "mail",
                                 "text": MAIL.replace("감사합니다.", "카드 1234-5678-9012-3456 으로 결제")},
            "channel is required": {"source": "EXT-20261207-01", "kind": "sms", "text": MAIL},
        }
        for words, args in bad.items():
            with self.subTest(words=words):
                r = self.tb.write_draft(args)
                self.assertTrue(r.get("is_error"))
                self.assertIn(words, text_of(r))
        self.assertFalse((self.root / "drafts").exists())
        self.assertEqual(self.tb.ctx.drafts, [])


class ReplyFlowTests(unittest.TestCase):
    """A transcript that becomes an external meeting gets a reply draft, and the uploader a DM about it."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        config = lambda: load_app_config(self.root)
        self.messenger = SlackMessenger(self.slack, "UBOT", fetch=lambda url: "박상훈: 반갑습니다".encode("utf-8"))
        actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), config)
        questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, config, questions)
        settings = Settings("x", "y", self.root)
        self.l1 = fakes.FakeL1(settings)
        self.sec = Secretary(settings, self.store, self.people, self.messenger, self.agent,
                             actions, questions, config, l1_runner=self.l1)

    def upload(self):
        e = dm_photo(user="U0MINJI")
        e["files"] = [{"id": "F8", "name": "hanbit.txt", "mimetype": "text/plain", "filetype": "text",
                       "url_private": "https://files.example/F8"}]
        self.assertEqual(self.sec.on_message(self.messenger.incoming(e)), "transcript")

    def note(self) -> str:
        """The last DM to the uploader: a draft card's text, or a plain note."""
        post = self.slack.posts_to("DU0MINJI")[-1]
        return post["blocks"][0]["text"]["text"] if post.get("blocks") else post["text"]

    def test_written_in_the_same_run(self):
        self.agent.behaviour = lambda tb: (external_meeting(tb), reply(tb))
        self.upload()
        self.assertEqual([r[0] for r in self.agent.runs], ["transcript"])
        self.assertIn("skills/mail-draft/SKILL.md", self.agent.runs[0][1])
        note = self.note()
        self.assertIn("`EXT-20261207-01` 회신 메일 초안을 `drafts/EXT-20261207-01-mail.md`에 써 뒀어요", note)
        self.assertIn("보내지는 않았어요", note)
        self.assertIn("제목: [알잘] 12/7 미팅 감사드리며", note)
        self.assertIn("```\n박상훈 팀장님, 안녕하세요.", note)
        card = self.slack.posts_to("DU0MINJI")[-1]
        self.assertEqual(card["text"], "메일 초안: drafts/EXT-20261207-01-mail.md")
        self.assertEqual([(e["action_id"], e["value"]) for e in card["blocks"][1]["elements"]],
                         [("draft_sent", "EXT-20261207-01-mail")])               # [보냄] (bot/mail_followup.py)
        self.assertEqual(fakes.git_status(self.root), "")

    def test_written_in_a_follow_up_call_when_missing(self):
        self.agent.behaviour = external_meeting
        self.l1.answers["reply_draft"] = {"text": MAIL}
        self.upload()
        self.assertEqual([r[0] for r in self.agent.runs], ["transcript"])
        self.assertEqual([r[0] for r in self.l1.runs], ["reply_draft"])   # one L1 call, not a second agent run
        prompt = self.l1.runs[0][1]
        self.assertIn('<record id="EXT-20261207-01">', prompt)
        self.assertIn("type: external-meeting", prompt)                     # the record, inline
        self.assertIn("<transcript>\n박상훈: 반갑습니다", prompt)             # and its transcript
        self.assertIn("drafts/EXT-20261207-01-mail.md", self.note())
        meta, _ = parse((self.root / "drafts/EXT-20261207-01-mail.md").read_text(encoding="utf-8"))
        self.assertEqual((meta["source"], meta["status"], meta["owner"]), ("EXT-20261207-01", "draft", "@minji"))
        self.assertEqual(fakes.git_status(self.root), "")

    def test_says_so_when_no_draft_came(self):
        self.agent.behaviour = external_meeting      # and the L1 call gives nothing
        self.upload()
        self.assertIn("회신 메일 초안은 쓰지 못했어요", self.note())
        self.assertFalse((self.root / "drafts").exists())

    def test_internal_meetings_get_no_reply(self):
        self.agent.behaviour = lambda tb: tb.create_record({
            "type": "meeting", "title": "주간 회의", "owner": "@minji", "date": "2026-12-07",
            "fields": {"attendees": ["@minji"]}, "body": "## 목적\n\nx"})
        self.upload()
        self.assertEqual([r[0] for r in self.agent.runs], ["transcript"])
        self.assertEqual(self.slack.posts_to("DU0MINJI"), [])            # no DM about a reply


class DiscordReplyTests(DiscordBase):
    def test_the_note_reaches_the_uploader_on_discord(self):
        questions = PendingQuestions()
        agent = FakeAgent(self.store, self.people, self.config, questions,
                          lambda tb: (external_meeting(tb), reply(tb)))
        sec = Secretary(Settings("", "", self.root, messenger="discord"), self.store, self.people, self.messenger,
                        agent, self.actions, questions, self.config)
        self.messenger.fetch = lambda url: "박상훈: 반갑습니다".encode("utf-8")
        msg = fd.message(fakes.D_MINJI, "한빛정밀 미팅", attachments=[fd.attachment("hanbit.txt", "text/plain")])
        self.assertEqual(sec.on_message(self.messenger.incoming(msg)), "transcript")
        dm = fd.dm_of(fakes.D_MINJI)
        cards_ = [m for m in self.client.posts_to(dm) if m.embed and "메일 초안" in m.embed.title]
        self.assertIn("drafts/EXT-20261207-01-mail.md", cards_[-1].embed.description)
        self.assertEqual([b.custom_id for b in cards_[-1].view.children], ["aljal:draft_sent:EXT-20261207-01-mail"])
        self.assertIn("via Discord for @minji", fakes.git_log(self.root)[0])


if __name__ == "__main__":
    unittest.main()
