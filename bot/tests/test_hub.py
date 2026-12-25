"""hub.py: the core's stand-ins for missing capabilities, routing to another messenger, forms asked in messages."""
import unittest
from types import SimpleNamespace

from bot import cards
from bot.hub import Inbox, PendingForms, Routed, wire
from bot.messenger import Capabilities, Card, Click, FileRef, Form, Incoming, Messenger, Persona, Sent
from bot.people import People
from bot.tests import fakes

ALL = Capabilities(threads=True, edit=True, modal=True, home=True, pin=True, reactions=True, files_in=True, dm=True)


class Recorder(Messenger):
    """An adapter that only records what it was asked to do."""

    def __init__(self, name="slack", capabilities=Capabilities()):
        self.name, self.label, self.id_column = name, name.title(), f"{name.title()} ID"
        self.capabilities = capabilities
        self.calls = []
        self.thread_calls = []
        self.n = 0

    def open_thread(self, channel, message, name):
        self.thread_calls.append((channel, message, name))
        return None

    def _sent(self, channel):
        self.n += 1
        return Sent(channel, f"m{self.n}")

    def send_dm(self, user, content):
        self.calls.append(("dm", user, content))
        return self._sent(f"dm-{user}")

    def post(self, channel, content, reply_to=None):
        self.calls.append(("post", channel, content, reply_to))
        return self._sent(channel)

    def update(self, channel, message, card):
        self.calls.append(("update", channel, message, card))

    def react(self, channel, message, name="eyes"):
        self.calls.append(("react", channel, message))

    def pin(self, channel, message):
        self.calls.append(("pin", channel, message))

    def open_form(self, click, form):
        self.calls.append(("form", click.user, form.kind))

    def reply_private(self, click, text):
        self.calls.append(("private", click.user, text))

    def named(self, kind):
        return [c for c in self.calls if c[0] == kind]


CARD = Card("업무", "**업무 TASK-0001**", ("담당: <@U0SEO>",))
FORM = Form(cards.VIEW_TASK_BLOCKED, "무엇이 막혔나요?", "TASK-0001 막힌 이유", "예: 답변 대기",
            {"id": "TASK-0001", "channel": "C1", "ts": "m9"})


class CapabilityTests(unittest.TestCase):
    def test_home_tab_follows_capabilities(self):
        self.assertFalse(Messenger().home_tab)
        self.assertTrue(Recorder(capabilities=ALL).home_tab)
        from bot.discord_adapter import DiscordMessenger
        from bot.slack_adapter import SlackMessenger
        self.assertTrue(SlackMessenger.capabilities.home)
        self.assertFalse(DiscordMessenger.capabilities.home)
        self.assertTrue(DiscordMessenger.capabilities.modal)

    def test_full_platform_gets_every_call_as_is(self):
        own = Recorder(capabilities=ALL)
        r = Routed(own)
        r.update("C1", "m1", CARD)
        r.react("C1", "m1")
        r.pin("C1", "m1")
        r.open_form(Click("task_blocked", "TASK-0001", "U0SEO", "C1", "m1"), FORM)
        self.assertEqual([c[0] for c in own.calls], ["update", "react", "pin", "form"])
        self.assertEqual(len(r.forms), 0)
        self.assertTrue(r.home_tab)

    def test_no_edit_posts_the_new_card(self):
        own = Recorder()
        Routed(own).update("C1", "m1", CARD)
        self.assertEqual(own.calls, [("post", "C1", CARD, None)])

    def test_no_reactions_or_pins_are_skipped(self):
        own = Recorder()
        r = Routed(own)
        r.react("C1", "m1")
        r.pin("C1", "m1")
        self.assertEqual(own.calls, [])

    def test_no_modal_asks_in_a_message(self):
        own = Recorder()
        r = Routed(own)
        r.open_form(Click("task_blocked", "TASK-0001", "U0SEO", "C1", "m1"), FORM)
        kind, channel, text, reply_to = own.calls[0]
        self.assertEqual((kind, channel, reply_to), ("post", "C1", "m1"))
        self.assertIn("<@U0SEO> **무엇이 막혔나요?**", text)
        self.assertIn("`취소`", text)
        self.assertEqual(r.forms.get("U0SEO", "C1"), FORM)
        self.assertIsNone(r.forms.get("U0JUN", "C1"))                  # only the clicker's answer counts

    def test_a_question_that_was_not_sent_waits_for_nothing(self):
        own = Recorder()
        r = Routed(own)
        waiting = []

        def refused(channel, content, reply_to=None):
            waiting.append(r.forms.get("U0SEO", "C1"))   # an answer can arrive before the send call returns
            raise RuntimeError("Too Many Requests")
        own.post = refused
        with self.assertRaises(RuntimeError):
            r.open_form(Click("task_blocked", "TASK-0001", "U0SEO", "C1", "m1"), FORM)
        self.assertEqual((waiting, r.forms.get("U0SEO", "C1")), ([FORM], None))


class PendingFormTests(unittest.TestCase):
    def test_expire_and_bound(self):
        now = [0.0]
        forms = PendingForms(ttl=10, limit=2, clock=lambda: now[0])
        forms.wait("a", "c", FORM)
        now[0] = 11
        self.assertIsNone(forms.get("a", "c"))
        for user in ("a", "b", "c"):
            forms.wait(user, "c", FORM)
        self.assertEqual(len(forms), 2)
        self.assertIsNone(forms.get("a", "c"))                          # the oldest made room


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.own = Recorder()
        self.routed = Routed(self.own)
        self.subs, self.messages = [], []

        def on_form(sub):
            self.subs.append(sub)
            if sub.text == "몰라요":
                sub.reject("날짜로 적어 주세요.")
                return "invalid"
            sub.accept()
            return "ok"
        self.bot = SimpleNamespace(actions=SimpleNamespace(on_form=on_form),
                                   secretary=SimpleNamespace(on_message=lambda m: self.messages.append(m) or "ask"))
        self.inbox = Inbox(self.bot, self.routed)
        self.routed.open_form(Click("task_blocked", "TASK-0001", "U0SEO", "C1", "m1"), FORM)

    def msg(self, user, text, channel="C1"):
        return Incoming(user=user, channel=channel, id="x", text=text, reply_to="x")

    def test_the_clickers_next_message_is_the_answer(self):
        self.assertEqual(self.inbox.message(self.msg("U0JUN", "저 아니에요")), "ask")   # someone else: a message
        self.assertEqual(self.inbox.message(self.msg("U0SEO", "다른 채널", channel="C2")), "ask")
        self.assertEqual(self.inbox.message(self.msg("U0SEO", "고객 답장 대기")), "form")
        sub = self.subs[0]
        self.assertEqual((sub.form, sub.user, sub.text, sub.meta), (FORM.kind, "U0SEO", "고객 답장 대기", FORM.meta))
        self.assertIsNone(self.routed.forms.get("U0SEO", "C1"))
        self.assertEqual(self.inbox.message(self.msg("U0SEO", "그다음 말")), "ask")

    def test_a_file_is_not_the_answer_and_is_not_lost(self):
        photo = Incoming(user="U0SEO", channel="C1", id="x", text="어제 거래처 점심", reply_to="x", files=[FileRef(id="F1")])
        self.assertEqual(self.inbox.message(photo), "ask")
        self.assertEqual((self.subs, self.messages), ([], [photo]))
        self.assertEqual(self.routed.forms.get("U0SEO", "C1"), FORM)                 # the question still waits, and says so
        self.assertIn("무엇이 막혔나요?", self.own.named("post")[-1][2])
        said = len(self.own.named("post"))
        for _ in range(4):                                                           # an album: said once
            self.inbox.message(photo)
        self.assertEqual(len(self.own.named("post")), said)

        def refused(*args):
            raise RuntimeError("Too Many Requests")
        self.own.post = refused
        self.routed.forms.wait("U0SEO", "C1", FORM)
        self.assertEqual(self.inbox.message(photo), "ask")                           # the note failed: the file is still read

    def test_rejected_answer_waits_for_another(self):
        self.inbox.message(self.msg("U0SEO", "몰라요"))
        self.assertIn("날짜로 적어 주세요.\n다시 적어 주세요.", self.own.named("post")[-1][2])
        self.assertEqual(self.routed.forms.get("U0SEO", "C1"), FORM)
        self.inbox.message(self.msg("U0SEO", "2026-12-24"))
        self.assertEqual([s.text for s in self.subs], ["몰라요", "2026-12-24"])
        self.assertIsNone(self.routed.forms.get("U0SEO", "C1"))

    def test_cancel(self):
        self.assertEqual(self.inbox.message(self.msg("U0SEO", "취소")), "form")
        self.assertEqual(self.subs, [])
        self.assertEqual(self.own.named("post")[-1][2], "취소했어요.")
        self.assertIsNone(self.routed.forms.get("U0SEO", "C1"))


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo(with_git=False)
        self.slack, self.tg = Recorder("slack", ALL), Recorder("telegram", Capabilities(edit=True, dm=True))
        self.routed = {"slack": Routed(self.slack), "telegram": Routed(self.tg)}
        wire(self.routed)
        self.routed["slack"].people = People(self.root, "slack", ("slack", "telegram"))
        self.routed["telegram"].people = People(self.root, "telegram", ("slack", "telegram"))

    def test_prefixed_ids_go_through_their_platform(self):
        tg = self.routed["telegram"]
        sent = tg.send_dm("slack:U0MINJI", CARD)
        self.assertEqual(sent, Sent("slack:dm-U0MINJI", "m1"))
        self.assertEqual(self.tg.calls, [])
        tg.update(sent.channel, sent.message, CARD.closed("승인됨"))
        self.assertEqual(self.slack.calls[-1][:3], ("update", "dm-U0MINJI", "m1"))
        tg.post("slack:C1", "안녕")
        self.assertEqual(self.slack.calls[-1], ("post", "C1", "안녕", None))
        tg.send_dm(fakes.T_JUN, "직접")                                   # a native id stays on Telegram
        self.assertEqual(self.tg.calls, [("dm", fakes.T_JUN, "직접")])
        tg.send_dm(f"telegram:{fakes.T_JUN}", "접두어")
        self.assertEqual(self.tg.calls[-1], ("dm", fakes.T_JUN, "접두어"))

    def test_persona_posts_resolve_prefixed_ids_like_posts(self):
        tg, daon = self.routed["telegram"], Persona("Robin")
        sent = tg.post_as("slack:C1", daon, "안녕", "slack:T1")
        self.assertEqual(self.slack.calls[-1], ("post", "T1", "**Robin**\n안녕", None))
        self.assertEqual(sent, Sent("slack:T1", "m1"))
        tg.post_as("telegram:C2", daon, "여기")
        self.assertEqual(self.tg.calls[-1], ("post", "C2", "**Robin**\n여기", None))
        self.assertIsNone(tg.open_thread("slack:C1", "m1", "요청"))
        self.assertEqual(self.slack.thread_calls, [("C1", "m1", "요청")])   # the slack: prefix was stripped
        self.assertEqual(self.tg.thread_calls, [])

    def test_mentions_are_rewritten_for_the_other_platform(self):
        tg = self.routed["telegram"]
        card = Card("업무", f"**업무** <@{fakes.T_SEO}>", (f"요청: <@{fakes.T_MINJI}>", "모름: <@999999>"))
        tg.send_dm("slack:U0MINJI", card)
        drawn = self.slack.calls[-1][2]
        self.assertEqual(drawn.title, "**업무** <@U0SEO>")
        self.assertEqual(drawn.lines, ("요청: <@U0MINJI>", "모름: <@999999>"))
        self.routed["slack"].send_dm(f"telegram:{fakes.T_JUN}", "<@U0SEO> 님이 맡겼어요")
        self.assertEqual(self.tg.calls[-1][2], f"<@{fakes.T_SEO}> 님이 맡겼어요")
        # a person without an id there is named by handle
        path = self.root / "records/inventory/INV-PEOPLE.md"
        path.write_text(path.read_text(encoding="utf-8").replace("| 재직 | | | |", "| 재직 | | | 5000000004 |"),
                        encoding="utf-8")
        tg.send_dm("slack:U0MINJI", "<@5000000004> 님 영수증")
        self.assertEqual(self.slack.calls[-1][2], "@hana 님 영수증")


if __name__ == "__main__":
    unittest.main()
