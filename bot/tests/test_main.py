import hashlib
import unittest
from dataclasses import replace

from bot.actions import Actions
from bot.agent import AgentOutcome, PendingQuestions, Toolbox
from bot.config import Settings, load_app_config
from bot.main import Secretary, build
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes

BOT = "UBOT"
IMAGE = b"\x89PNG fake receipt bytes"


class FakeAgent:
    """Stands in for AgentRunner: runs a scripted behaviour against the real toolbox."""

    def __init__(self, store, people, config, questions, behaviour=None):
        self.store, self.people, self.config, self.questions = store, people, config, questions
        self.behaviour = behaviour or (lambda tb: None)
        self.runs = []

    def run(self, prompt, ctx, model=None):
        self.runs.append((ctx.flow, prompt, model))
        tb = Toolbox(self.store, self.people, self.config(), ctx, self.questions)
        self.behaviour(tb)
        return AgentOutcome(True, f"{ctx.flow} 끝", ctx.created, ctx.updated)


def receipt_behaviour(tb):
    tb.create_record({"type": "expense", "title": "카페", "owner": tb.ctx.requester, "date": "2026-12-07",
                      "fields": {"amount": 12000, "merchant": "카페", "payment_method": "corp_card",
                                 "evidence": "card_slip", "category": "회의비"}, "body": "## 용도\n\n회의"})


def dm_photo(user="U0JUN", ts="1796605200.000100"):
    return {"type": "message", "subtype": "file_share", "channel": "D1", "channel_type": "im", "user": user,
            "text": "회의 커피", "ts": ts, "files": [{"id": "F1", "name": "r.png", "mimetype": "image/png",
                                                     "filetype": "png", "url_private": "https://files.example/F1"}]}


class BuildTests(unittest.TestCase):
    def test_a_sync_failure_goes_to_the_admin_by_dm(self):
        root = fakes.make_repo()
        slack = fakes.FakeSlack()
        settings = Settings("xoxb-test", "xapp-test", root, git_push=True)
        bot = build(settings, SlackMessenger(slack, BOT))
        bot.store.on_sync_failure("원격 동기화 실패: 충돌")
        self.assertEqual(slack.posts_to("DU0MINJI")[0]["text"], "원격 동기화 실패: 충돌")   # aljal.toml's approver
        bot = build(replace(settings, git_admin="@jun"), SlackMessenger(slack, BOT))
        bot.store.on_sync_failure("원격 동기화 실패: 충돌")
        self.assertEqual(len(slack.posts_to("DU0JUN")), 1)
        self.assertEqual(bot.scheduler.git_admin, "@jun")


class SecretaryTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.questions = PendingQuestions()
        config = lambda: load_app_config(self.root)
        self.settings = Settings("xoxb-test", "xapp-test", self.root, receipt_model="claude-haiku-5-5")
        self.agent = FakeAgent(self.store, self.people, config, self.questions)
        self.downloads = []

        def fetch(url):
            self.downloads.append(url)
            return IMAGE
        self.messenger = SlackMessenger(self.slack, BOT, fetch=fetch)
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), config)
        self.sec = Secretary(self.settings, self.store, self.people, self.messenger, self.agent, self.actions,
                             self.questions, config)

    def on_event(self, event):
        """A Slack event through the Slack adapter into the core."""
        return self.sec.on_message(self.messenger.incoming(event))

    def test_receipt_creates_expense_and_sends_card_to_spender(self):
        self.agent.behaviour = receipt_behaviour
        self.assertEqual(self.on_event(dm_photo()), "receipt")
        flow, prompt, model = self.agent.runs[0]
        sha = hashlib.sha256(IMAGE).hexdigest()
        self.assertEqual(model, "claude-haiku-5-5")
        self.assertIn(f"attachments/receipts/2026/12/{sha}.png", prompt)
        doc, _ = self.store.read("EXP-20261207-01")
        self.assertEqual(doc["sha256"], sha)
        card = self.slack.posts_to("DU0JUN")
        self.assertEqual(len(card), 1)
        self.assertEqual(card[0]["blocks"][-1]["elements"][0]["action_id"], "expense_confirm")
        self.assertIn("receipt 끝", self.slack.posts_to("D1")[-1]["text"])
        self.assertEqual(fakes.git_status(self.root), "")

    def test_same_receipt_twice_is_refused_without_the_agent(self):
        self.agent.behaviour = receipt_behaviour
        self.on_event(dm_photo())
        self.on_event(dm_photo(ts="1796605999.000100"))
        self.assertEqual(len(self.agent.runs), 1)
        self.assertIn("이미 등록된 영수증", self.slack.posts_to("D1")[-1]["text"])
        self.assertEqual(len(list((self.root / "records/expenses").glob("*.md"))), 1)

    def test_same_event_delivered_twice_runs_once(self):
        self.on_event(dm_photo())
        self.on_event(dm_photo())
        self.assertEqual(len(self.agent.runs), 1)

    def test_unused_receipt_image_is_not_left_behind(self):
        self.on_event(dm_photo())                       # agent decides it is not a receipt
        self.assertFalse(list((self.root / "attachments").rglob("*.png")))

    def test_unknown_person_is_asked_to_register(self):
        self.assertEqual(self.on_event(dm_photo(user="U0STRANGER")), "receipt")
        self.assertEqual(self.agent.runs, [])
        self.assertIn("Slack ID", self.slack.posts_to("D1")[-1]["text"])

    def test_task_with_unregistered_mention_is_not_sent_to_agent(self):
        e = {"type": "app_mention", "channel": "C1", "user": "U0MINJI", "ts": "5.5",
             "text": f"<@{BOT}> <@U0NEW> 견적서 금요일까지"}
        self.assertEqual(self.on_event(e), "task")
        self.assertEqual(self.agent.runs, [])
        self.assertIn("U0NEW", self.slack.posts_to("C1")[-1]["text"])

    def test_task_prompt_uses_handles(self):
        e = {"type": "app_mention", "channel": "C1", "user": "U0MINJI", "ts": "6.6",
             "text": f"<@{BOT}> <@U0SEO> 견적서 금요일까지"}
        self.on_event(e)
        flow, prompt, _ = self.agent.runs[0]
        self.assertEqual(flow, "task")
        self.assertIn("@seoyeon 견적서 금요일까지", prompt)
        self.assertNotIn("<@U0SEO>", prompt)
        self.assertEqual(self.slack.posts_to("C1")[-1]["thread_ts"], "6.6")

    def test_audio_without_whisper_asks_for_text(self):
        e = dm_photo()
        e["files"] = [{"id": "F9", "name": "meeting.m4a", "mimetype": "audio/x-m4a", "filetype": "m4a"}]
        self.assertEqual(self.on_event(e), "audio")
        self.assertEqual(self.agent.runs, [])
        self.assertIn(".txt", self.slack.posts_to("D1")[-1]["text"])

    def test_audio_is_transcribed_when_whisper_is_there(self):
        e = dm_photo()
        e["files"] = [{"id": "F9", "name": "meeting.m4a", "mimetype": "audio/x-m4a", "filetype": "m4a",
                       "url_private": "https://files.example/F9"}]
        heard = []
        self.sec.transcriber = lambda path: heard.append(path.read_bytes()) or "[00:00] 민지: 시작할게요"
        self.assertEqual(self.on_event(e), "audio")
        self.assertEqual(heard, [IMAGE])
        flow, prompt, _ = self.agent.runs[0]
        self.assertEqual(flow, "transcript")
        self.assertIn("meeting.txt", prompt)
        saved = list((self.root / "attachments/transcripts").rglob("*.txt"))
        self.assertEqual(saved, [])            # the fake agent made no record, so the transcript is not kept

    def test_transcript_is_saved_and_given_to_the_agent(self):
        e = dm_photo()
        e["files"] = [{"id": "F8", "name": "weekly.vtt", "mimetype": "text/vtt", "filetype": "vtt",
                       "url_private": "https://files.example/F8"}]
        self.messenger.fetch = lambda url: "민지: 시작할게요".encode("utf-8")
        self.assertEqual(self.on_event(e), "transcript")
        flow, prompt, _ = self.agent.runs[0]
        self.assertIn("skills/meeting-notes/SKILL.md", prompt)
        self.assertIn("attachments/transcripts/", prompt)

    def test_answer_reaches_the_waiting_question(self):
        fut = self.questions.ask("D1", None, "U0JUN")
        e = {"type": "message", "channel": "D1", "channel_type": "im", "user": "U0JUN", "text": "법인카드요",
             "ts": "7.7"}
        self.assertEqual(self.on_event(e), "answer")
        self.assertEqual(fut.result(timeout=1), "법인카드요")
        self.assertEqual(self.agent.runs, [])

    def test_fix_expense_reruns_agent_and_sends_new_card(self):
        self.agent.behaviour = receipt_behaviour
        self.on_event(dm_photo())
        seen = []
        self.agent.behaviour = lambda tb: (seen.append(tb.ctx.attachment),
                                           tb.update_record({"id": "EXP-20261207-01", "fields": {"amount": 11000}}))
        self.sec.fix_expense("EXP-20261207-01", "@jun", "U0JUN", "금액 11,000원", "DU0JUN")
        self.assertEqual(self.agent.runs[-1][0], "receipt_fix")
        self.assertEqual(seen, [self.store.read("EXP-20261207-01")[0]["attachment"]])   # the image goes with it
        self.assertEqual(self.store.read("EXP-20261207-01")[0]["amount"], 11000)
        self.assertEqual(len([p for p in self.slack.posts_to("DU0JUN") if p.get("blocks")]), 2)


if __name__ == "__main__":
    unittest.main()
