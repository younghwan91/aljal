"""Sent-mail follow-up: [보냄] on a mail draft, "답장 왔나요?" N business days later, [왔어요] / [후속 초안].

No mailbox is read and nothing is sent: the bot only records what the person pressed. The question is
asked by the scheduler without the LLM; only [후속 초안] runs the agent (a FakeAgent here).
"""
import datetime as dt
import unittest

from bot import cards, drafts, mail_followup
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext, Toolbox
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.people import People
from bot.person_settings import SettingsDB
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State, parse
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_MINJI
from bot.tests.test_actions import press
from bot.tests.test_discord import DiscordBase
from bot.tests.test_main import FakeAgent

MINJI, JUN = "U0MINJI", "U0JUN"
MAIL = """---
to: "박상훈 팀장 (한빛정밀) <(확인 필요)>"
cc: ""
subject: "[알잘] 견적서 보내드립니다"
status: sent
sent_at: "2026-01-01 09:00"
---

박상훈 팀장님, 안녕하세요.
견적서를 보내드립니다. 12월 15일(화)까지 회신 부탁드립니다.
"""
FOLLOW = """---
to: "박상훈 팀장 (한빛정밀) <(확인 필요)>"
subject: "Re: [알잘] 견적서 보내드립니다"
---

박상훈 팀장님, 안녕하세요.
지난주 보내드린 견적서를 확인하셨는지 여쭙고자 연락드립니다.
"""
STEM = "slack-20261208-hanbit-quote-mail"
REL = f"drafts/{STEM}.md"


def text_of(result: dict) -> str:
    return result["content"][0]["text"]


def write_mail(tb):
    r = tb.write_draft({"source": "slack", "kind": "mail", "name": "hanbit-quote", "text": MAIL})
    assert "is_error" not in r, text_of(r)


def write_follow(tb):
    r = tb.write_draft({"source": "slack", "kind": "mail", "name": "hanbit-quote-followup", "text": FOLLOW})
    assert "is_error" not in r, text_of(r)


class HelperTests(unittest.TestCase):
    def test_business_days(self):
        d = dt.date
        self.assertEqual(drafts.business_days_after(d(2026, 12, 7), 3), d(2026, 12, 10))    # Mon -> Thu
        self.assertEqual(drafts.business_days_after(d(2026, 12, 11), 3), d(2026, 12, 16))   # Fri -> Wed
        self.assertEqual(drafts.business_days_after(d(2026, 12, 12), 3), d(2026, 12, 16))   # Sat -> Wed
        self.assertEqual(drafts.business_days_after(d(2026, 12, 8), 1), d(2026, 12, 9))

    def test_button_values_are_plain_file_names(self):
        self.assertEqual(drafts.rel_of(STEM), REL)
        for bad in ("../records/x", "a/b", "", "-x", ".."):
            with self.subTest(bad=bad):
                self.assertIsNone(drafts.rel_of(bad))
        self.assertEqual(drafts.followup_name("drafts/slack-20261207-year-end-thanks-mail-2.md"),
                         "year-end-thanks-followup")
        self.assertEqual(drafts.followup_name("drafts/discord-20261207-x-followup-mail.md"), "x-followup")

    def test_the_agent_cannot_mark_a_draft_sent(self):
        text, errors = drafts.prepare(MAIL + "", "slack", "mail", owner="@minji")
        self.assertEqual(errors, [])
        meta, _ = parse(text)
        self.assertEqual((meta["status"], meta["owner"]), ("draft", "@minji"))
        self.assertNotIn("sent_at", meta)

    def test_config(self):
        root = fakes.make_repo()
        self.assertEqual(load_app_config(root).mail_followup_days, 3)
        (root / "aljal.toml").write_text(fakes.TOML + "\n[mail_followup]\ndays = 5\n", encoding="utf-8")
        self.assertEqual(load_app_config(root).mail_followup_days, 5)


class SlackMailTests(unittest.TestCase):
    """A mail draft from a DM request, its card, [보냄], the scheduler's question, then the answers."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.config = lambda: load_app_config(self.root)
        self.messenger = SlackMessenger(self.slack, "UBOT")
        self.state = State(self.root / ".aljal/state.db")
        self.actions = Actions(self.store, self.people, self.messenger, self.state, self.config,
                               clock=fakes.fixed_clock(day=8, hour=10))          # Tuesday
        self.actions.background = lambda job: job()
        self.agent = FakeAgent(self.store, self.people, self.config, PendingQuestions(), write_mail)
        self.sec = Secretary(Settings("x", "y", self.root), self.store, self.people, self.messenger, self.agent,
                             self.actions, PendingQuestions(), self.config)
        e = {"type": "message", "channel": "D1", "channel_type": "im", "user": MINJI, "ts": "1796605200.000100",
             "text": "한빛정밀에 견적서 메일 초안 써줘"}
        self.assertEqual(self.sec.on_message(self.messenger.incoming(e)), "ask")
        day = self.config().today().strftime("%Y%m%d")                  # the agent names drafts after today
        self.stem = f"slack-{day}-hanbit-quote-mail"
        self.rel = f"drafts/{self.stem}.md"
        self.follow = f"drafts/slack-{day}-hanbit-quote-followup-mail.md"

    def meta(self, rel=None) -> dict:
        return parse((self.root / (rel or self.rel)).read_text(encoding="utf-8"))[0]

    def dms(self) -> list[dict]:
        return [p for p in self.slack.posts_to("DU0MINJI") if p.get("blocks")]

    def click(self, action_id, user=MINJI, stem=None, ts="1002.000100"):
        return self.actions.on_click(press(action_id, stem or self.stem, user, channel="DU0MINJI", ts=ts))

    def scheduler(self, **clock):
        return Scheduler(self.store, self.people, self.messenger, self.state, self.config,
                         clock=fakes.fixed_clock(**clock))

    def last_update(self) -> dict:
        return self.slack.named("chat_update")[-1]

    def mark_sent(self):
        self.assertEqual(self.click(cards.DRAFT_SENT), "ok")

    def test_the_draft_card_has_sent(self):
        card = self.dms()[0]
        self.assertEqual(card["text"], f"메일 초안: {self.rel}")
        text = card["blocks"][0]["text"]["text"]
        self.assertIn(f"메일 초안을 `{self.rel}`에 써 뒀어요. 보내지는 않았어요", text)
        self.assertIn("제목: [알잘] 견적서 보내드립니다", text)
        self.assertIn("3영업일 뒤에 답장이 왔는지 물어볼게요", text)
        self.assertEqual([(e["text"]["text"], e["action_id"], e["value"]) for e in card["blocks"][1]["elements"]],
                         [("보냄", "draft_sent", self.stem)])
        meta = self.meta()
        self.assertEqual((meta["status"], meta["owner"]), ("draft", "@minji"))   # the agent wrote "sent": ignored
        self.assertNotIn("sent_at", meta)

    def test_sent_is_recorded_only_for_the_drafts_person(self):
        before = fakes.git_log(self.root)
        for action in cards.DRAFT_IDS:
            with self.subTest(action=action):
                self.assertEqual(self.click(action, JUN), "denied")
        self.assertIn("@minji만 누를 수 있어요", self.slack.named("chat_postEphemeral")[0]["text"])
        self.assertEqual(self.click(cards.DRAFT_SENT, stem="../records/inventory/INV-PEOPLE"), "missing")
        self.assertEqual(fakes.git_log(self.root), before)
        self.assertEqual(self.click(cards.DRAFT_REPLIED), "stale")            # not sent yet
        self.assertEqual(self.click(cards.DRAFT_FOLLOWUP), "stale")

        self.mark_sent()
        meta = self.meta()
        self.assertEqual((meta["status"], meta["sent_at"]), ("sent", "2026-12-08 10:00"))
        self.assertIn(f"drafts: {self.rel} sent by @minji", fakes.git_log(self.root)[0])
        self.assertEqual(fakes.git_status(self.root), "")
        update = self.last_update()
        self.assertEqual(len(update["blocks"]), 2)                            # no buttons left
        self.assertIn("보냄 — 2026-12-08 10:00. 12/11(금)까지 답장이 없으면 물어볼게요.",
                      update["blocks"][-1]["elements"][0]["text"])
        self.assertEqual(self.click(cards.DRAFT_SENT), "stale")

    def test_the_question_comes_once_after_three_business_days(self):
        self.mark_sent()
        runs = len(self.agent.runs)
        posts = len(self.slack.named("chat_postMessage"))
        self.assertEqual(self.scheduler(day=10, hour=10).remind_mail_replies(), [])    # Thursday: too early
        self.assertEqual(self.scheduler(day=11, hour=7).remind_mail_replies(), [])     # Friday, before 8
        self.assertEqual(self.scheduler(day=11, hour=9).remind_mail_replies(), [f"mail_reply:{self.stem}"])
        self.assertEqual(self.scheduler(day=11, hour=10).remind_mail_replies(), [])    # once
        self.assertEqual(self.scheduler(day=14, hour=10).remind_mail_replies(), [])
        self.assertEqual(len(self.slack.named("chat_postMessage")), posts + 1)
        self.assertEqual(len(self.agent.runs), runs)                                    # no LLM call
        ask = self.dms()[-1]
        self.assertEqual(ask["text"], "답장 왔나요? [알잘] 견적서 보내드립니다")
        self.assertIn("2026-12-08 10:00에 보냈다고 하셨어요. 3영업일이 지났어요.", ask["blocks"][0]["text"]["text"])
        self.assertEqual([(e["text"]["text"], e["action_id"]) for e in ask["blocks"][1]["elements"]],
                         [("왔어요", "draft_replied"), ("후속 초안", "draft_followup")])

    def test_the_question_waits_out_the_persons_quiet_hours(self):
        self.mark_sent()
        SettingsDB(self.state.path).set("@minji", "quiet_hours", "08:00-12:00")
        self.assertEqual(self.scheduler(day=11, hour=9).remind_mail_replies(), [])     # minji's quiet hours
        self.assertEqual(self.scheduler(day=11, hour=13).remind_mail_replies(), [f"mail_reply:{self.stem}"])

    def test_weekends_and_a_longer_wait(self):
        self.mark_sent()
        self.assertEqual(self.scheduler(day=12, hour=10).remind_mail_replies(), [])    # Saturday
        cfg = self.root / "aljal.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8") + "\n[mail_followup]\ndays = 5\n", encoding="utf-8")
        self.assertEqual(self.scheduler(day=14, hour=10).remind_mail_replies(), [])    # Monday: 4 days
        self.assertEqual(self.scheduler(day=15, hour=10).remind_mail_replies(), [f"mail_reply:{self.stem}"])

    def test_replied_closes_it(self):
        self.mark_sent()
        self.assertEqual(self.click(cards.DRAFT_REPLIED, JUN), "denied")
        self.assertEqual(self.click(cards.DRAFT_REPLIED), "ok")
        meta = self.meta()
        self.assertEqual((meta["status"], meta["replied_at"]), ("replied", "2026-12-08 10:00"))
        self.assertIn("답장 왔어요 — 2026-12-08 10:00", self.last_update()["blocks"][-1]["elements"][0]["text"])
        self.assertEqual(self.click(cards.DRAFT_FOLLOWUP), "stale")
        self.assertEqual(self.scheduler(day=11, hour=10).remind_mail_replies(), [])    # nothing left to ask

    def test_followup_draft(self):
        self.mark_sent()
        self.agent.behaviour = write_follow
        self.assertEqual(self.click(cards.DRAFT_FOLLOWUP), "ok")
        flow, prompt, _ = self.agent.runs[-1]
        self.assertEqual(flow, "mail_followup")
        self.assertIn(f"{self.root / self.rel}", prompt)
        self.assertIn("source slack and name \"hanbit-quote-followup\" and kind mail", prompt)
        self.assertIn("답장이 없을 때", prompt)
        new = self.follow
        meta, follow = self.meta(), self.meta(new)
        self.assertEqual((meta["status"], meta["followup"]), ("followed_up", new))
        self.assertEqual((follow["status"], follow["owner"], follow["follows"]), ("draft", "@minji", self.rel))
        self.assertIn(f"drafts: follow-up {new} for {self.rel}, asked by @minji", fakes.git_log(self.root)[0])
        self.assertEqual(fakes.git_status(self.root), "")
        card = self.dms()[-1]                                                  # the follow-up, with its own [보냄]
        self.assertIn(f"`{self.rel}`의 후속 메일 초안을 `{new}`에 써 뒀어요", card["blocks"][0]["text"]["text"])
        self.assertEqual(card["blocks"][1]["elements"][0]["value"], drafts.stem_of(new))
        self.assertIn(f"후속 초안 `{new}`을(를) 썼어요", self.last_update()["blocks"][-1]["elements"][0]["text"])
        self.assertEqual(self.click(cards.DRAFT_FOLLOWUP), "stale")
        self.assertEqual(self.click(cards.DRAFT_SENT, stem=drafts.stem_of(new)), "ok")   # and round it goes

    def test_a_failed_followup_can_be_tried_again(self):
        self.mark_sent()
        self.agent.behaviour = lambda tb: None
        with self.assertLogs("aljal", "WARNING"):
            self.assertEqual(self.click(cards.DRAFT_FOLLOWUP), "ok")
        self.assertEqual(self.meta()["status"], "sent")
        update = self.last_update()
        self.assertIn("후속 초안을 쓰지 못했어요", update["blocks"][-1]["elements"][0]["text"])
        self.assertEqual(len([b for b in update["blocks"] if b["type"] == "actions"]), 1)   # buttons kept
        self.agent.behaviour = write_follow
        self.assertEqual(self.click(cards.DRAFT_FOLLOWUP), "ok")
        self.assertEqual(self.meta()["status"], "followed_up")

    def test_long_names_are_refused(self):
        ctx = RunContext(flow="ask", requester="@minji", requester_user=MINJI, channel="D1", thread=None,
                         today=dt.date(2026, 12, 8))
        tb = Toolbox(self.store, self.people, self.config(), ctx, PendingQuestions())
        r = tb.write_draft({"source": "slack", "kind": "mail", "name": "a" * 41, "text": MAIL})
        self.assertIn("at most 40 characters", text_of(r))


class DiscordMailTests(DiscordBase):
    def test_sent_and_the_question_on_discord(self):
        ctx = RunContext(flow="ask", requester="@minji", requester_user=D_MINJI, channel="1", thread=None,
                         today=dt.date(2026, 12, 8), platform="discord")
        tb = Toolbox(self.store, self.people, self.config(), ctx, PendingQuestions())
        r = tb.write_draft({"source": "discord", "kind": "mail", "name": "hanbit-quote", "text": MAIL})
        rel = ctx.drafts[0]
        self.assertEqual(rel, "drafts/discord-20261208-hanbit-quote-mail.md", text_of(r))
        self.actions.mail.offer(D_MINJI, rel, "메일 초안을 써 뒀어요.")
        dm = fd.dm_of(D_MINJI)
        card = self.client.posts_to(dm)[-1]
        stem = drafts.stem_of(rel)
        self.assertEqual([b.custom_id for b in card.view.children], [f"aljal:draft_sent:{stem}"])
        other = self.interact(fd.FakeInteraction(f"aljal:draft_sent:{stem}", fakes.D_JUN, dm, card.id))
        self.assertIn("@minji만", other.named("followup")[0]["content"])
        done = self.interact(fd.FakeInteraction(f"aljal:draft_sent:{stem}", D_MINJI, dm, card.id))
        self.assertEqual(done.calls[0][0], "defer")
        meta = parse((self.root / rel).read_text(encoding="utf-8"))[0]
        self.assertEqual((meta["status"], meta["sent_at"]), ("sent", "2026-12-08 14:30"))
        self.assertIsNone(self.client.edits[-1].view)
        sent = mail_followup.remind(self.store, self.people, self.state,
                                    lambda user, card: self.messenger.send_dm(user, card), dt.date(2026, 12, 11), 3)
        self.assertEqual(sent, [f"mail_reply:{stem}"])
        ask = self.client.posts_to(dm)[-1]
        self.assertEqual([b.custom_id for b in ask.view.children],
                         [f"aljal:draft_replied:{stem}", f"aljal:draft_followup:{stem}"])
        self.interact(fd.FakeInteraction(f"aljal:draft_replied:{stem}", D_MINJI, dm, ask.id))
        self.assertEqual(parse((self.root / rel).read_text(encoding="utf-8"))[0]["status"], "replied")


if __name__ == "__main__":
    unittest.main()
