"""The admin hears when the bot works in a Discord channel that everyone in the server can read."""
import unittest
from types import SimpleNamespace

from bot import discord_adapter as da
from bot.people import People
from bot.store import State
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


if __name__ == "__main__":
    unittest.main()
