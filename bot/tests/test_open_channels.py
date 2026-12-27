"""The admin hears when the bot works in a Discord channel that everyone in the server can read."""
import asyncio
import unittest
from types import SimpleNamespace

from bot import discord_adapter as da
from bot.people import People
from bot.store import State
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_MINJI


class OpenChannelTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.sent = []
        self.open = {"11", "22"}   # what @everyone can see
        team = SimpleNamespace(org=SimpleNamespace(leads_channel="22", teams={
            "A": SimpleNamespace(channel="33"), "B": SimpleNamespace(channel="")}))
        config = SimpleNamespace(brief=SimpleNamespace(channel="11"), approval=SimpleNamespace(approver="@minji"))
        self.bot = SimpleNamespace(
            settings=SimpleNamespace(receipt_channels=frozenset({"44"}), proactive_channels=frozenset({"nope"}),
                                     git_admin=""),
            scheduler=SimpleNamespace(config=lambda: config), secretary=SimpleNamespace(team=team),
            people=People(self.root, platform="discord"), state=State(self.root / ".aljal/state-discord.db"),
            actions=SimpleNamespace(messenger=SimpleNamespace(send_dm=lambda user, text: self.sent.append((user, text)))))

    def get_channel(self, cid):
        if str(cid) == "44":   # not in a server the bot is in
            return None
        role = object()

        def permissions_for(who):
            self.assertIs(who, role)
            return SimpleNamespace(view_channel=str(cid) in self.open)
        return SimpleNamespace(id=cid, guild=SimpleNamespace(default_role=role), permissions_for=permissions_for)

    def warn(self):
        da.warn_open_channels(self.bot, self)

    def test_the_admin_hears_once_for_the_same_channels(self):
        self.warn()
        self.warn()
        [(user, text)] = self.sent
        self.assertEqual(user, D_MINJI)
        self.assertIn("<#11>, <#22>", text)
        self.assertNotIn("33", text)

    def test_another_open_channel_is_told_again(self):
        self.warn()
        self.open.add("33")
        self.warn()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("<#33>", self.sent[1][1])

    def test_private_channels_say_nothing(self):
        self.open.clear()
        self.warn()
        self.assertEqual(self.sent, [])

    def test_a_dm_that_fails_is_tried_at_the_next_start(self):
        def fail(user, text):
            raise RuntimeError("not connected")
        good, self.bot.actions.messenger.send_dm = self.bot.actions.messenger.send_dm, fail
        with self.assertLogs("bot.discord_adapter" if da.log.name == "bot.discord_adapter" else da.log.name, "ERROR"):
            self.warn()
        self.bot.actions.messenger.send_dm = good
        self.warn()
        self.assertEqual(len(self.sent), 1)


class UnseenChannelTests(unittest.TestCase):
    """The admin hears which setting names a channel the bot cannot find or write in: there it would stay silent."""

    LEADS, OPS, BRIEF, RECEIPTS = ("30000000000000010" + n for n in "0123")

    def setUp(self):
        OpenChannelTests.setUp(self)
        self.loop = fd.LoopThread()
        self.addCleanup(self.loop.stop)
        self.client = fd.FakeClient()
        messenger = da.DiscordMessenger(self.client, lib=fd.LIB, timeout=10)
        messenger.bind(self.loop.loop, "700000000000000001")
        team = SimpleNamespace(org=SimpleNamespace(leads_channel=self.LEADS, teams={
            "Ops": SimpleNamespace(name="Ops", channel=self.OPS), "B": SimpleNamespace(name="B", channel="")}))
        config = SimpleNamespace(brief=SimpleNamespace(channel=self.BRIEF), approval=SimpleNamespace(approver="@minji"))
        self.bot.settings = SimpleNamespace(receipt_channels=frozenset({self.RECEIPTS}), proactive_channels=frozenset(),
                                            git_admin="", platforms=("discord",))
        self.bot.scheduler.config = lambda: config
        self.bot.secretary.team = team
        self.bot.actions.messenger = messenger
        self.gone: dict[str, Exception] = {}    # channel id -> what Discord answers
        self.locked: set[str] = set()           # channels the bot sees in its server but may not enter
        self.client.get_channel = self.get_channel
        self.client.fetch_channel = self.fetch_channel

    def get_channel(self, cid):
        if str(cid) not in self.locked:
            return None                         # nothing cached: Discord is asked
        allowed = SimpleNamespace(view_channel=False, send_messages=True, send_messages_in_threads=True)
        return SimpleNamespace(id=cid, guild=SimpleNamespace(me=object()), permissions_for=lambda who: allowed)

    async def fetch_channel(self, cid):
        if str(cid) in self.gone:
            raise self.gone[str(cid)]
        return fd.Channel(self.client, cid)

    def told(self) -> list[str]:
        before = len(self.client.sent)
        da.warn_unseen_channels(self.bot)
        return [m.content for m in self.client.sent[before:]]

    def test_the_admin_hears_once_which_setting_is_wrong(self):
        self.gone = {self.OPS: fd.NotFound(None, "Unknown Channel", 10003),
                     self.RECEIPTS: fd.Forbidden(None, "Missing Access", 50001)}
        self.locked = {self.LEADS}
        with self.assertLogs("bot.discord_adapter", "ERROR"):
            (text,) = self.told()
        for want in ("`leads_channel`", self.LEADS, "Ops", self.OPS, "RECEIPT_CHANNELS", self.RECEIPTS,
                     "ID를 다시 복사", "초대"):
            self.assertIn(want, text)
        self.assertNotIn(self.BRIEF, text)
        self.assertEqual(self.client.sent[0].channel, int(fd.dm_of(D_MINJI)))
        self.assertEqual(self.told(), [])                     # the next start
        self.gone[self.BRIEF] = fd.NotFound(None, "Unknown Channel", 10003)
        (text,) = self.told()                                 # another problem
        self.assertIn("[brief]", text)
        self.assertNotIn(self.OPS, text)

    def test_no_alarm_when_discord_does_not_answer(self):
        self.gone = {self.OPS: fd.HTTPException(None, "server error"), self.BRIEF: TimeoutError()}
        self.assertEqual(self.told(), [])

    def test_a_lookup_that_never_ends_is_no_answer(self):
        async def hang(cid):
            await asyncio.sleep(5)
        self.client.fetch_channel = hang
        self.bot.actions.messenger.timeout = 0.05
        self.assertIsNone(self.bot.actions.messenger.reaches(self.OPS))
        self.locked = {self.LEADS}                            # the check goes on to the others
        with self.assertLogs("bot.discord_adapter", "ERROR"):
            self.bot.actions.messenger.send_dm = lambda user, text: self.client.sent.append(SimpleNamespace(content=text))
            (text,) = self.told()
        self.assertIn(self.LEADS, text)

    def test_a_channel_lost_again_is_told_again(self):
        gone = {self.OPS: fd.NotFound(None, "Unknown Channel", 10003)}
        counts = []
        for self.gone in (gone, {self.OPS: TimeoutError()}, gone, {}, gone):   # no answer is not "fixed"
            counts.append(len(self.told()))
        self.assertEqual(counts, [1, 0, 0, 0, 1])

    def test_the_channels_of_another_messenger_are_not_discords(self):
        self.bot.settings.platforms = ("slack", "discord")    # [brief] channel is Slack's then
        self.bot.settings.receipt_channels = frozenset({"C0123", self.RECEIPTS})
        self.gone = {self.BRIEF: fd.NotFound(None, "Unknown Channel", 10003)}
        self.assertEqual(self.told(), [])


if __name__ == "__main__":
    unittest.main()
