"""Two current people with one chat id in INV-PEOPLE: the id proves nobody (bot/people.py), everybody else works on."""
import unittest
from unittest import mock

from bot import cards
from bot import main as bot_main
from bot.config import Settings
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.tests import fakes
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, TASK, press, submit

MINJI, JUN, SEO = "U0MINJI", "U0JUN", "U0SEO"
TASK_BODY = "# 견적서 보내기\n\n## 할 일\n\n견적서\n"


class SharedIdTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.path = self.root / "records/inventory/INV-PEOPLE.md"
        self.good = self.path.read_text(encoding="utf-8")
        fakes.write_record(self.root, "approvals", {**APPROVAL, "approver": "@jun"}, APPROVAL_BODY)
        fakes.write_record(self.root, "tasks", {**TASK, "status": "open"}, TASK_BODY)
        self.slack = fakes.FakeSlack()

    def register(self, text):
        self.path.write_text(text, encoding="utf-8")

    def share(self, jun=MINJI):
        """@jun's row holds @minji's Slack id."""
        self.register(self.good.replace(JUN, jun))

    def build(self, **settings):
        with mock.patch.object(bot_main, "LLM"):
            self.bot = bot_main.build(Settings("", "", self.root, **settings), SlackMessenger(self.slack, "UBOT"))
        return self.bot

    def private(self):
        return [p["text"] for p in self.slack.named("chat_postEphemeral")]

    def test_the_id_is_nobodys_and_the_others_work_on(self):
        self.share()
        p = People(self.root)
        self.assertEqual((p.by_user(MINJI), p.handle_for(MINJI)), (None, None))
        self.assertFalse(p.is_person(MINJI, "@minji") or p.is_person(MINJI, "@jun"))
        self.assertEqual((p.user_for("@minji"), p.user_for("@jun")), (None, None))   # no DM of one goes to the other
        self.assertTrue(p.is_person(SEO, "@seoyeon"))
        self.assertEqual([x.handle for x in p.reachable()], ["@seoyeon"])
        self.assertTrue(People(self.root, platform="discord").is_person(fakes.D_JUN, "@jun"))   # their own id there

    def test_a_messenger_where_the_id_is_their_own_still_reaches_them(self):
        self.share()
        p = People(self.root, platform="slack", order=("slack", "telegram"))
        self.assertEqual(p.user_for("@jun"), f"telegram:{fakes.T_JUN}")

    def test_who_left_or_has_two_rows_shares_nothing(self):
        self.share()
        fakes.set_status(self.root, "@jun", "퇴사 2020-01-01")
        self.assertTrue(People(self.root).is_person(MINJI, "@minji"))
        row = next(x for x in self.good.split("\n") if x.startswith("| @jun |"))
        self.register(self.good.replace(row, f"{row}\n{row}"))
        self.assertTrue(People(self.root).is_person(JUN, "@jun"))

    def test_a_press_is_refused_with_what_to_fix(self):
        self.build()
        self.share()
        for button, record in ((cards.APPROVAL_APPROVE, "APR-0001"), (cards.APPROVAL_REJECT, "APR-0001")):
            self.assertEqual(self.bot.actions.on_click(press(button, record, MINJI)), "denied")
        self.assertEqual(self.bot.store.read("APR-0001")[0]["status"], "requested")
        for text in self.private():
            for word in ("@minji", "@jun", "Slack ID", "INV-PEOPLE"):
                self.assertIn(word, text)
        self.assertEqual(len(self.private()), 2)
        with mock.patch.object(self.bot.actions, "_form") as form:
            self.assertEqual(self.bot.actions.on_form(submit(cards.VIEW_APPROVAL_REJECT, "APR-0001", MINJI, "x")), "denied")
        form.assert_not_called()
        self.assertEqual(self.bot.actions.on_click(press(cards.TASK_DONE, "TASK-0001", SEO)), "ok")   # everybody else

    def test_a_card_for_one_of_them_is_not_sent_and_the_note_says_why(self):
        self.build()
        self.share()
        sent = self.bot.actions.send_card("APR-0001")
        self.assertEqual(sent, "no_id:@jun")
        note = self.bot.actions.not_sent(sent, "@jun")
        self.assertIn("@minji", note)
        self.assertNotIn("ID가 없어", note)

    def test_a_message_in_a_dm_says_what_to_fix(self):
        self.build()
        self.share()
        msg = {"type": "message", "channel": "D1", "channel_type": "im", "user": MINJI, "text": "내 할 일",
               "ts": "1796605001.000100"}
        self.bot.secretary.on_message(self.bot.secretary.messenger.incoming(msg))
        text = self.slack.posts_to("D1")[-1]["text"]
        for word in ("@minji", "@jun", "Slack ID"):
            self.assertIn(word, text)

    def told(self):
        return [p for p in self.slack.named("chat_postMessage") if "INV-PEOPLE" in p["text"]]

    def test_the_admin_is_told_once(self):
        self.build(git_admin="@seoyeon")
        self.share()
        for _ in range(3):
            self.bot.people.by_user(SEO)
        (post,) = self.told()
        self.assertEqual(post["channel"], "DU0SEO")
        for word in ("@minji", "@jun", "Slack ID"):
            self.assertIn(word, post["text"])
        self.register(self.path.read_text(encoding="utf-8") + "\n")   # saved again, still wrong
        self.bot.people.by_user(SEO)
        self.assertEqual(len(self.told()), 1)
        self.register(self.good)
        self.assertTrue(self.bot.people.is_person(MINJI, "@minji"))

    def test_an_admin_who_is_one_of_them_is_told_all_the_same(self):
        self.build()   # aljal.toml's approver: @minji
        self.share()
        self.bot.people.by_user(SEO)
        self.assertEqual([p["channel"] for p in self.told()], ["DU0MINJI"])

    def test_one_there_at_the_start_is_told(self):
        self.share()
        self.build(git_admin="@seoyeon")
        self.bot.people.all()
        self.assertEqual(len(self.told()), 1)


if __name__ == "__main__":
    unittest.main()
