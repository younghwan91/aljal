import hashlib
import unittest
from dataclasses import replace
from unittest import mock

from bot.actions import Actions
from bot.agent import AgentOutcome, PendingQuestions, Toolbox
from bot.cards import OUTSIDE_LINE, outside
from bot.config import Settings, load_app_config
from bot.main import Secretary, build
from bot.messenger import Card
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


RECEIPT = fakes.expense_answer()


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


class SlackSendTests(unittest.TestCase):
    def test_messages_are_posted_without_link_previews(self):
        """Slack unfurls a link unasked, so a URL the model wrote would carry what is in it out. A card's lines
        are model-written too."""
        slack = fakes.FakeSlack()
        messenger = SlackMessenger(slack, BOT)
        link = "https://example.com/?d=1"
        messenger.post("C1", link)
        messenger.post("C1", link, reply_to="1.0")
        messenger.send_dm("U0JUN", link)
        messenger.post("C1", Card(link, "카드", (link,)))
        sent = slack.named("chat_postMessage")
        self.assertEqual(len(sent), 4)
        self.assertEqual([(m.get("unfurl_links"), m.get("unfurl_media")) for m in sent], [(False, False)] * 4)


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
        self.l1 = fakes.FakeL1(self.settings)
        self.downloads = []

        def fetch(url):
            self.downloads.append(url)
            return IMAGE
        self.messenger = SlackMessenger(self.slack, BOT, fetch=fetch)
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), config)
        self.sec = Secretary(self.settings, self.store, self.people, self.messenger, self.agent, self.actions,
                             self.questions, config, l1_runner=self.l1)

    def on_event(self, event):
        """A Slack event through the Slack adapter into the core."""
        return self.sec.on_message(self.messenger.incoming(event))

    def test_receipt_creates_expense_and_sends_card_to_spender(self):
        self.l1.answers["receipt"] = RECEIPT
        self.assertEqual(self.on_event(dm_photo()), "receipt")
        flow, prompt, model = self.l1.runs[0]
        sha = hashlib.sha256(IMAGE).hexdigest()
        self.assertEqual((flow, model), ("receipt", "claude-haiku-5-5"))
        self.assertEqual(self.l1.ctxs[0].attachment, f"attachments/receipts/2026/12/{sha}.png")   # sent along
        self.assertIn("회의 커피", prompt)
        self.assertEqual(self.agent.runs, [])
        doc, body = self.store.read("EXP-20261207-01")
        self.assertEqual(doc["sha256"], sha)
        self.assertEqual((doc["status"], doc["owner"], doc["amount"], doc["category"]),
                         ("needs_info", "@jun", 12000, "회의비"))
        self.assertIn("## 용도\n\n회의", body)
        card = self.slack.posts_to("DU0JUN")
        self.assertEqual(len(card), 1)
        self.assertEqual(card[0]["blocks"][-1]["elements"][0]["action_id"], "expense_confirm")
        self.assertIn("`EXP-20261207-01` 카페 12,000원", self.slack.posts_to("D1")[-1]["text"])
        self.assertEqual(fakes.git_status(self.root), "")

    def test_l1_receipt_writes_the_same_record_as_the_agent_did(self):
        """The L1 flow and the old agent flow (the same fields through create_record) give the same file."""
        self.l1.answers["receipt"] = RECEIPT
        self.on_event(dm_photo())
        l1_text = (self.root / "records/expenses/EXP-20261207-01.md").read_text(encoding="utf-8")
        other = fakes.make_repo()
        store = RecordStore(other)
        sha = hashlib.sha256(IMAGE).hexdigest()
        rel = f"attachments/receipts/2026/12/{sha}.png"
        ctx = self.l1.ctxs[0].__class__(flow="receipt", requester="@jun", requester_user="U0JUN", channel="D1",
                                        thread=None, today=self.l1.ctxs[0].today, attachment=rel, sha256=sha)
        Toolbox(store, People(other), load_app_config(other), ctx).create_record(
            {"type": "expense", "title": "카페 · 회의 커피", "owner": "@jun", "date": "2026-12-07",
             "fields": {"amount": 12000, "merchant": "카페", "payment_method": "corp_card", "evidence": "card_slip",
                        "category": "회의비"}, "body": "# 카페 · 회의 커피\n\n## 용도\n\n회의\n"})
        agent_text = (other / "records/expenses/EXP-20261207-01.md").read_text(encoding="utf-8")
        self.assertEqual(l1_text, agent_text)

    def test_schema_invalid_answer_writes_nothing_and_says_so(self):
        """A real L1Runner over a fake client whose answer breaks the schema (card_last4 of 5 digits)."""
        import json
        from types import SimpleNamespace

        from bot.l1 import INVALID, L1Runner
        from bot.llm import LLM
        from bot.tests.test_llm import FakeClient
        bad = json.dumps(fakes.expense_answer(card_last4="48211"), ensure_ascii=False)
        message = SimpleNamespace(usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                                                        cache_creation_input_tokens=0),
                                  content=[SimpleNamespace(type="text", text=bad)], stop_reason="end_turn",
                                  model="claude-haiku-5-5")
        client = FakeClient(message)
        self.sec.l1 = L1Runner(self.settings, LLM(client))
        import io

        from PIL import Image
        png = io.BytesIO()
        Image.new("RGB", (8, 8)).save(png, "PNG")
        with mock.patch(__name__ + ".IMAGE", png.getvalue()):   # a real image: an unreadable one never gets here
            self.on_event(dm_photo())
        call = client.messages.calls[0]   # Haiku: the plain endpoint, structured output, no tools
        self.assertEqual(call["output_config"]["format"]["type"], "json_schema")
        self.assertNotIn("tools", call)
        self.assertEqual(self.slack.posts_to("D1")[-1]["text"], INVALID)
        self.assertFalse(list((self.root / "records/expenses").glob("*.md")))
        self.assertFalse(list((self.root / "attachments").rglob("*.png")))
        self.assertEqual(fakes.git_status(self.root), "")

    def test_suggestion_and_approval_from_code(self):
        """Past confirmed expenses fill what the message did not say; an approval id not of the owner is dropped."""
        fakes.write_record(self.root, "expenses", {"type": "expense", "id": "EXP-20261201-01", "title": "카페 · 커피",
                                                   "date": "2026-12-01", "owner": "@jun", "status": "recorded",
                                                   "created_by": "human", "reviewed_by": "@jun", "amount": 9000,
                                                   "merchant": "카페", "payment_method": "corp_card",
                                                   "evidence": "card_slip", "category": "복리후생비",
                                                   "match_state": "unmatched"})
        self.l1.answers["receipt"] = fakes.expense_answer(approval="APR-0099")
        found = {"latest": "EXP-20261201-01", "category": {"value": "복리후생비"}}
        with mock.patch.object(self.store, "suggest", lambda **kw: found):
            self.on_event(dm_photo())
        doc, _ = self.store.read("EXP-20261207-01")
        self.assertEqual(doc["category"], "복리후생비")
        self.assertNotIn("approval", doc)
        said = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("지난번(`EXP-20261201-01`)처럼 복리후생비", said)
        self.assertIn("`APR-0099`", said)

    def test_same_receipt_twice_is_refused_without_the_agent(self):
        self.l1.answers["receipt"] = RECEIPT
        self.on_event(dm_photo())
        self.on_event(dm_photo(ts="1796605999.000100"))
        self.assertEqual(len(self.l1.runs), 1)
        self.assertIn("이미 등록된 영수증", self.slack.posts_to("D1")[-1]["text"])
        self.assertEqual(len(list((self.root / "records/expenses").glob("*.md"))), 1)

    def cards_to(self, channel):
        return [p for p in self.slack.posts_to(channel) if p.get("blocks")]

    def test_a_receipt_sent_again_brings_the_card_that_never_came(self):
        """The bot stopped just after the receipt was saved: the owner was told to send it again."""
        self.l1.answers["receipt"] = {**RECEIPT, "owner": "@minji", "from_message": ["owner"]}
        photo = dict(dm_photo(), text="@minji가 산 회의 커피")
        with mock.patch.object(self.actions, "send_card", side_effect=RuntimeError("stopped")):
            self.on_event(photo)
        self.assertEqual(self.store.read("EXP-20261207-01")[0]["owner"], "@minji")
        self.assertEqual(self.cards_to("DU0MINJI"), [])
        self.on_event(dict(photo, ts="1796605999.000100"))
        self.assertEqual(len(self.cards_to("DU0MINJI")), 1)
        said = self.slack.posts_to("D1")[-1]["text"]          # @jun sent it: not a word about whose or what it is
        self.assertIn("확인 카드를 다시 보냈어요", said)
        for word in ("@minji", "카페", "12,000"):
            self.assertNotIn(word, said)
        self.on_event(dict(photo, ts="1796606999.000100"))   # once more: one card with buttons
        self.assertEqual(len(self.cards_to("DU0MINJI")), 2)
        self.assertEqual([b for b in self.slack.named("chat_update")[-1]["blocks"] if b["type"] == "actions"], [])
        self.store.update("EXP-20261207-01", {"status": "recorded", "reviewed_by": "@minji", "attendees": ["@minji"]})
        self.on_event(dict(photo, ts="1796607999.000100"))
        self.assertEqual(len(self.cards_to("DU0MINJI")), 2)
        self.assertNotIn("다시 보냈어요", self.slack.posts_to("D1")[-1]["text"])

    def test_same_event_delivered_twice_runs_once(self):
        self.on_event(dm_photo())
        self.on_event(dm_photo())
        self.assertEqual(len(self.l1.runs), 1)

    def test_unused_receipt_image_is_not_left_behind(self):
        self.l1.answers["receipt"] = fakes.not_an_expense()   # not a receipt
        self.on_event(dm_photo())
        self.assertFalse(list((self.root / "attachments").rglob("*.png")))
        self.assertIn("영수증이 아니에요", self.slack.posts_to("D1")[-1]["text"])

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

    def test_records_made_from_a_transcript_have_the_outside_line(self):
        """Whether or not the model opened the file with read_file."""
        def minutes(tb):
            out = tb.create_record({"type": "task", "title": "견적서 보내기", "owner": "@jun", "date": "2026-12-07",
                                    "fields": {"due": "2026-12-11"}, "body": "## 할 일\n\n견적서\n\n## 완료 기준\n\n- 보냄\n"})
            self.assertFalse(out.get("is_error"), out)
        self.agent.behaviour = minutes
        e = dm_photo()
        e["files"] = [{"id": "F8", "name": "weekly.txt", "mimetype": "text/plain", "filetype": "text",
                       "url_private": "https://files.example/F8"}]
        self.messenger.fetch = lambda url: "민지: 시작할게요".encode("utf-8")
        self.assertEqual(self.on_event(e), "transcript")
        self.assertTrue(outside(self.store.read("TASK-0001")[1]))
        self.assertIn(OUTSIDE_LINE, self.slack.posts_to("DU0JUN")[-1]["blocks"][0]["text"]["text"])

    def test_answer_reaches_the_waiting_question(self):
        fut = self.questions.ask("D1", None, "U0JUN")
        e = {"type": "message", "channel": "D1", "channel_type": "im", "user": "U0JUN", "text": "법인카드요",
             "ts": "7.7"}
        self.assertEqual(self.on_event(e), "answer")
        self.assertEqual(fut.result(timeout=1), "법인카드요")
        self.assertEqual(self.agent.runs, [])

    def test_fix_expense_reruns_agent_and_sends_new_card(self):
        self.l1.answers["receipt"] = RECEIPT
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
