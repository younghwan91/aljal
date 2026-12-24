"""What the adapters share from bot/messenger.py: plain text, message splitting and the in-memory history."""
import unittest
import urllib.request
from unittest import mock

from bot import discord_adapter, naverworks_adapter, slack_adapter, teams_adapter, telegram_adapter
from bot.messenger import BOLD, Card, History, Messenger, Persona, Said, Sent, chunks, plain
from bot.naverworks import render as naverworks_render
from bot.tests import fakes


def said(mid: str, time: float) -> Said:
    return Said(id=mid, user="u", text=mid, time=time)


class PlainTests(unittest.TestCase):
    def test_drops_bold_and_code_marks_only(self):
        self.assertEqual(plain("**EXP-1** `records/x.md` <@U1> *별표* > 인용"), "EXP-1 records/x.md <@U1> *별표* > 인용")
        self.assertEqual(plain(""), "")


class ChunksTests(unittest.TestCase):
    def test_a_short_message_is_one_piece_and_a_blank_one_is_none(self):
        self.assertEqual(chunks("한 줄\n두 줄", 100), ["한 줄\n두 줄"])
        self.assertEqual((chunks("", 10), chunks(None, 10), chunks(" \n ", 10)), ([], [], []))

    def test_splits_at_line_breaks_keeping_every_piece_within_the_limit(self):
        text = "aaaa\nbbbb\ncccc\ndd"
        self.assertEqual(chunks(text, 9), ["aaaa\nbbbb", "cccc\ndd"])
        self.assertEqual(chunks(text, 4), ["aaaa", "bbbb", "cccc", "dd"])
        self.assertEqual("\n".join(chunks(text, 9)), text)

    def test_a_line_longer_than_the_limit_is_cut_and_its_rest_joins_what_follows(self):
        self.assertEqual(chunks("ab\n" + "x" * 7 + "\ncd", 3), ["ab", "xxx", "xxx", "x", "cd"])
        self.assertEqual(chunks("x" * 6 + "\ny", 4), ["xxxx", "xx\ny"])

    def test_an_empty_line_between_pieces_is_kept_with_the_text_before_it(self):
        self.assertEqual(chunks("aaa\n\nbbb", 4), ["aaa\n", "bbb"])


class PersonaDefaultTests(unittest.TestCase):
    def test_default_post_as_writes_the_name_as_a_bold_first_line(self):
        class Plain(Messenger):
            posts = []

            def post(self, channel, content, reply_to=None):
                self.posts.append((channel, content))
                return Sent(channel, "1")

        m = Plain()
        sent = m.post_as("C1", Persona("Robin (Secretary · Lead)"), "안녕", thread="T1")
        self.assertEqual(Plain.posts, [("T1", "**Robin (Secretary · Lead)**\n안녕")])
        self.assertEqual(sent, Sent("T1", "1"))
        self.assertIsNone(m.open_thread("C1", "M1", "요청"))


class SlackOutsideTextTests(unittest.TestCase):
    """Text out of a document stays text in Slack, and the bot token goes to Slack only."""

    def test_document_text_is_no_link_and_calls_nobody(self):
        for given, want in {
            "<https://evil.example/login|홈택스 확인>": "&lt;https://evil.example/login|홈택스 확인>",
            "<!channel> A&B": "&lt;!channel> A&amp;B",
            "담당 <@U0JUN> <#C123>": "담당 <@U0JUN> <#C123>",
            "출처 <https://a.example/m>": "출처 <https://a.example/m>",
            "> 인용": "> 인용",
        }.items():
            with self.subTest(given=given):
                self.assertEqual(slack_adapter.literal(given), want)
                self.assertEqual(slack_adapter.literal(want), want)
        slack = fakes.FakeSlack()
        m = slack_adapter.SlackMessenger(slack)
        m.post("C1", "<!here> 안녕")
        m.post("C1", Card("t", "**<!channel>**", ("<https://e.example|x>",)))
        m.post("C1", Card("t", "t", footer="<!channel> <https://e.example|x>"))
        self.assertNotIn("<!", str(slack.calls))
        self.assertNotIn("<https", str(slack.calls))

    def test_the_token_goes_to_slack_only(self):
        with mock.patch("urllib.request.build_opener", side_effect=AssertionError("asked for")):
            for url in ("https://evil.example/f", "http://files.slack.com/f", "http://127.0.0.1/f",
                        "https://slack.com.evil.example/f", "https://evilslack.com/f"):
                with self.subTest(url=url), self.assertRaises(PermissionError):
                    slack_adapter.download(url, "xoxb-test")
        self.assertTrue(slack_adapter.slack_host("https://files.slack.com/files-pri/T1-F1/x.png"))
        req = urllib.request.Request("https://files.slack.com/f", headers={"Authorization": "Bearer xoxb-test"})
        with self.assertRaises(PermissionError):
            slack_adapter._SlackOnly().redirect_request(req, None, 302, "Found", {}, "https://evil.example/f")


class HistoryTests(unittest.TestCase):
    def test_keeps_the_newest_messages_of_the_newest_chats(self):
        h = History(per_chat=2, chats=1)
        for n in range(3):
            h.add("a", said(str(n), n))
        self.assertEqual([s.id for s in h.since("a", -1, 10)], ["1", "2"])
        h.add("b", said("x", 1))
        self.assertEqual((h.since("a", -1, 10), [s.id for s in h.since("b", 0, 10)]), ([], ["x"]))

    def test_since_is_after_the_time_and_the_newest_limit(self):
        h = History()
        for n in (10, 20, 30):
            h.add("c", said(str(n), n))
        h.add("c", Said(id="untimed", user="u", text=""))
        self.assertEqual([s.id for s in h.since("c", 10, 10)], ["20", "30"])
        self.assertEqual([s.id for s in h.since("c", 0, 2)], ["20", "30"])
        self.assertEqual(h.since("other", 0, 10), [])

    def test_a_reply_chain_is_read_from_its_first_message_with_the_replies_to_it(self):
        h = History()
        h.add("c", said("1", 10))
        h.add("c", said("2", 20), "1")
        h.add("c", said("3", 30), "2")
        h.add("c", said("4", 40), "1")       # another reply to the first message
        h.add("c", said("5", 50))            # not part of the chain
        self.assertEqual([s.id for s in h.conversation("c", "reply:2", 10)], ["1", "2", "3", "4"])
        self.assertEqual([s.id for s in h.conversation("c", "reply:2", 2)], ["1", "2"])
        self.assertEqual(h.conversation("c", "reply:unknown", 10), [])
        self.assertEqual(h.conversation("c", "dm:1", 10), [])

    def test_a_reply_loop_ends(self):
        h = History()
        h.add("c", said("1", 10), "2")
        h.add("c", said("2", 20), "1")
        self.assertEqual([s.id for s in h.conversation("c", "reply:2", 10)], ["1", "2"])

    def test_a_thread_is_its_first_message_and_what_was_said_under_it_and_stays_out_of_the_channel(self):
        h = History()
        h.add("c", said("top", 10))
        h.add("c", said("r1", 20), "top", in_thread=True)
        h.add("c", said("other", 25))
        h.add("c", said("r2", 30), "top", in_thread=True)
        self.assertEqual([s.id for s in h.conversation("c", "thread:c:top", 10)], ["top", "r1", "r2"])
        self.assertEqual([s.id for s in h.conversation("c", "thread:c:top", 2)], ["r1", "r2"])
        self.assertEqual([s.id for s in h.since("c", 0, 10)], ["top", "other"])


class OneCopyTests(unittest.TestCase):
    def test_adapters_use_the_shared_helpers(self):
        """An adapter that needs these takes them from messenger.py, not from its own or another adapter's copy."""
        for module in (telegram_adapter, teams_adapter, naverworks_adapter):
            self.assertIs(module.History, History, module.__name__)
        for module in (discord_adapter, telegram_adapter, teams_adapter, naverworks_adapter):
            self.assertIs(module.chunks, chunks, module.__name__)
        for module in (discord_adapter, telegram_adapter, naverworks_render):
            self.assertIs(module.plain, plain, module.__name__)
        for module in (slack_adapter, telegram_adapter):
            self.assertIs(module.BOLD, BOLD, module.__name__)


if __name__ == "__main__":
    unittest.main()
