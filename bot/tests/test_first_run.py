"""A first deploy: each setup mistake ends the start with a message that says what to fix, not a traceback or a
bot that looks fine and fails on the first message."""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bot import main as bot_main
from bot.config import Settings
from bot.slack_adapter import SlackMessenger
from bot.tests import fakes

REPO = fakes.REPO
BOT_ID = "900000000000000000"


class StartTests(unittest.TestCase):
    """main() up to hub.run: nothing connects in these."""

    def setUp(self):
        self.root = fakes.make_repo()
        home = fakes.make_repo(with_git=False)   # no ~/.gitconfig: a container has only the records repo's settings
        self.env = {"PATH": os.environ["PATH"], "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1",
                    "ALJALTTAK_ENV_FILE": str(home / "none"), "MESSENGER": "discord", "DISCORD_BOT_TOKEN": "t",
                    "ANTHROPIC_API_KEY": "k", "RECORDS_DIR": str(self.root)}

    def start(self, **env) -> mock.MagicMock:
        with mock.patch.dict(os.environ, {**self.env, **env}, clear=True), \
                mock.patch("bot.hub.run") as run, mock.patch.object(logging, "basicConfig"):
            bot_main.main()
        return run

    def refused(self, *words: str, **env) -> str:
        with self.assertRaises(SystemExit) as ctx:
            self.start(**env)
        message = str(ctx.exception)
        for word in words:
            self.assertIn(word, message)
        return message

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

    def toml(self, text: str) -> None:
        (self.root / "aljal.toml").write_text(text, encoding="utf-8")

    def test_a_good_setup_starts(self):
        self.start().assert_called_once()

    def test_records_dir_that_is_not_a_git_repo(self):
        self.refused("git", "RECORDS_HOST_DIR", RECORDS_DIR=str(fakes.make_repo(with_git=False)))

    def test_no_commit_identity_in_the_records_repo(self):
        self.git("config", "--unset", "user.email")
        self.git("config", "--unset", "user.name")
        self.git("config", "user.useConfigOnly", "true")
        self.refused("config user.name", "config user.email")

    @unittest.skipIf(os.getuid() == 0, "root writes everywhere")
    def test_records_dir_this_user_cannot_write(self):
        self.root.chmod(0o500)
        self.addCleanup(self.root.chmod, 0o700)
        self.refused("cannot write", "BOT_UID")

    def test_aljal_toml_syntax_error(self):
        self.toml("[approval\n")
        self.refused("aljal.toml", "line 1")

    def test_aljal_toml_wrong_value(self):
        self.toml('[approval]\nthreshold = "300,000"\n')
        self.refused("aljal.toml", "approval.threshold")

    def test_no_api_key(self):
        self.refused("ANTHROPIC_API_KEY", "deploy/.env", ANTHROPIC_API_KEY="")

    def test_an_auth_token_is_a_credential_too(self):
        self.start(ANTHROPIC_API_KEY="", ANTHROPIC_AUTH_TOKEN="x").assert_called_once()

    def test_kakaowork_alone_calls_no_model_and_needs_no_key(self):
        self.start(ANTHROPIC_API_KEY="", MESSENGER="kakaowork", KAKAOWORK_APP_KEY="kw").assert_called_once()

    def test_only_model_typo(self):
        self.refused("ALJALTTAK_ONLY_MODEL", "claude-haiku-5-5", ALJALTTAK_ONLY_MODEL="haiku")

    def test_number_settings_that_are_not_numbers(self):
        for name in ("AGENT_MAX_TURNS", "AGENT_TIMEOUT", "ASK_TIMEOUT", "AGENT_CONCURRENCY", "L1_CONCURRENCY",
                     "DOWNLOAD_CONCURRENCY", "WEBHOOK_PORT"):
            with self.subTest(name):
                self.refused(name, "thirty", **{name: "thirty"})

    def test_channel_names_where_discord_needs_ids_are_warned_about(self):
        self.toml('[brief]\nchannel = "#ops"\n')
        with self.assertLogs("bot.preflight", "WARNING") as logs:
            self.start(RECEIPT_CHANNELS="300000000000000101,#receipts", PROACTIVE_CHANNELS="general")
        text = "\n".join(logs.output)
        for word in ("#ops", "#receipts", "general", "[brief] channel", "RECEIPT_CHANNELS", "PROACTIVE_CHANNELS"):
            self.assertIn(word, text)
        self.assertNotIn("300000000000000101", text)

    def test_a_one_digit_hour_ends_the_start_with_the_right_form(self):
        self.toml('[brief]\ntime = "9:00"\n')
        self.refused("brief.time", '"09:00"')

    def test_an_approver_nobody_can_reach_is_warned_about(self):
        self.toml('[approval]\napprover = "@template"\n')
        with self.assertLogs("bot.preflight", "WARNING") as logs:
            self.start(GIT_ADMIN="@gone")
        text = "\n".join(logs.output)
        for word in ("[approval] approver is @template", "GIT_ADMIN is @gone", "INV-PEOPLE"):
            self.assertIn(word, text)
        self.toml('[approval]\napprover = "@minji"\n')
        with self.assertNoLogs("bot.preflight", "WARNING"):
            self.start()

    def test_a_register_that_is_not_utf8(self):
        path = self.root / "records" / "inventory" / "INV-PEOPLE.md"
        path.write_bytes(path.read_text(encoding="utf-8").encode("cp949"))
        self.refused("INV-PEOPLE.md", "UTF-8")

    def test_slack_tokens_in_each_others_place(self):
        good = {"MESSENGER": "slack", "SLACK_BOT_TOKEN": "xoxb-1", "SLACK_APP_TOKEN": "xapp-1"}
        self.start(**good).assert_called_once()
        self.refused("SLACK_BOT_TOKEN", "xoxb-", **{**good, "SLACK_BOT_TOKEN": "xapp-1"})
        self.refused("SLACK_APP_TOKEN", "xapp-", **{**good, "SLACK_APP_TOKEN": "xoxb-1"})

    def test_a_settings_file_saved_by_notepad(self):
        path = self.root / "aljal.toml"
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
        self.start().assert_called_once()


class RefusedTokenTests(unittest.TestCase):
    """The service says no to a token: the message names the setting."""

    @unittest.skipUnless(importlib.util.find_spec("slack_bolt"), "slack_bolt is not installed")
    def test_slack(self):
        from slack_bolt.error import BoltError
        from slack_sdk.errors import SlackApiError

        from bot import hub, slack_adapter
        settings = Settings("xoxb-1", "xapp-1", fakes.REPO)
        with mock.patch("slack_bolt.App", side_effect=BoltError("token is invalid")), \
                self.assertRaisesRegex(hub.StartError, "SLACK_BOT_TOKEN"):
            slack_adapter.endpoint(settings)
        app = mock.MagicMock()
        app.client.auth_test.return_value = {"user_id": "UBOT"}
        for error, raised in (("invalid_auth", hub.StartError), ("internal_error", SlackApiError)):
            handler = mock.MagicMock()
            handler.start.side_effect = SlackApiError("no", {"ok": False, "error": error})
            with self.subTest(error=error), mock.patch("slack_bolt.App", return_value=app), \
                    mock.patch("slack_bolt.adapter.socket_mode.SocketModeHandler", return_value=handler), \
                    self.assertRaises(raised):
                slack_adapter.endpoint(settings).serve(mock.MagicMock())

    def test_telegram(self):
        from bot import hub, telegram_adapter
        settings = Settings("", "", fakes.REPO, messenger="telegram", telegram_bot_token="t")
        for code, raised in ((401, hub.StartError), (502, telegram_adapter.TelegramError)):
            error = telegram_adapter.TelegramError("getMe", "no", code)
            with self.subTest(code=code), self.assertRaises(raised), \
                    mock.patch.object(telegram_adapter.BotAPI, "call", side_effect=error):
                telegram_adapter.endpoint(settings, None)

    def test_the_start_ends_without_a_traceback(self):
        from bot import hub
        settings = Settings("", "", fakes.make_repo(), messenger="telegram", telegram_bot_token="t")
        with mock.patch("bot.telegram_adapter.endpoint", side_effect=hub.StartError("fix TELEGRAM_BOT_TOKEN")), \
                self.assertRaisesRegex(SystemExit, "telegram did not start: fix TELEGRAM_BOT_TOKEN"):
            hub.run(settings)


class RunningTests(unittest.TestCase):
    def test_a_typo_in_aljal_toml_keeps_the_last_settings_and_tells_the_admin_once(self):
        root = fakes.make_repo()
        messenger = mock.MagicMock()
        messenger.name = "slack"
        with mock.patch.object(bot_main, "LLM"):
            bot = bot_main.build(Settings("", "", root), messenger)
        good = bot.secretary.config()
        (root / "aljal.toml").write_text("[approval]\napprover = @jun\n", encoding="utf-8")
        with mock.patch.object(bot_main, "_tell_admin_soon") as tell, self.assertLogs("aljal", "ERROR"):
            self.assertEqual([bot.secretary.config(), bot.secretary.config()], [good, good])
        tell.assert_called_once()
        self.assertIn("line 2", tell.call_args.args[3])
        (root / "aljal.toml").write_text('[approval]\napprover = "@jun"\n', encoding="utf-8")
        self.assertEqual(bot.secretary.config().approval.approver, "@jun")


    def test_a_value_only_the_scripts_refused_is_told_too_and_the_file_is_read_once_per_change(self):
        root = fakes.make_repo()
        messenger = mock.MagicMock()
        messenger.name = "slack"
        with mock.patch.object(bot_main, "LLM"):
            bot = bot_main.build(Settings("", "", root), messenger)
        good = bot.secretary.config()
        with mock.patch.object(bot_main, "load_app_config", wraps=bot_main.load_app_config) as load, \
                mock.patch.object(bot_main, "_tell_admin_soon") as tell:
            for _ in range(5):
                self.assertEqual(bot.secretary.config(), good)
            load.assert_not_called()
            for key, text in (("approval.approver", '[approval]\napprover = "jun"\n'),
                              ("expense_rules.weekend", '[expense_rules]\nweekend = "yes"\n')):
                tell.reset_mock()
                load.reset_mock()
                (root / "aljal.toml").write_text(text, encoding="utf-8")
                with self.assertLogs("aljal", "ERROR"):
                    self.assertEqual([bot.secretary.config() for _ in range(5)], [good] * 5)
                load.assert_called_once()
                tell.assert_called_once()
                self.assertEqual(tell.call_args.args[2], "@minji")   # the admin of the settings that still hold
                self.assertIn(key, tell.call_args.args[3])
            (root / "aljal.toml").write_text('[brief]\ntime = "09:00"\n', encoding="utf-8")
            self.assertEqual(bot.secretary.config().brief.time, "09:00")


    def test_scripts_older_than_the_bot_are_told_once_over_restarts(self):
        root = fakes.real_repo()
        slack = fakes.FakeSlack()

        def start():
            with mock.patch.object(bot_main, "LLM"):
                bot_main.build(Settings("", "", root, git_admin="@seoyeon"), SlackMessenger(slack, "UBOT"))
            return [p["text"] for p in slack.posts_to("DU0SEO")]
        self.assertEqual(start(), [])   # this repository's own
        spend = root / "scripts" / "spend.py"
        spend.write_text(spend.read_text(encoding="utf-8").replace("def standing(", "def before("), encoding="utf-8")
        self.assertEqual(len(start()), 1)
        self.assertEqual(len(start()), 1)
        self.assertIn("`spend.standing`", start()[0])
        self.assertIn("`scripts/`", start()[0])

    def test_a_brief_the_companys_own_scripts_refuse_is_told_once(self):
        """An older scripts/report.py may refuse what the bot takes: the briefs stopped and only the log knew."""
        root = fakes.make_repo()
        slack = fakes.FakeSlack()
        with mock.patch.object(bot_main, "LLM"):
            bot = bot_main.build(Settings("", "", root, git_admin="@seoyeon"), SlackMessenger(slack, "UBOT"))
        report = root / "scripts" / "report.py"
        good = report.read_text(encoding="utf-8")

        def brief(day):
            bot.scheduler.clock = fakes.fixed_clock(day=day, hour=8, minute=30)
            try:
                bot.scheduler.morning_brief()   # the team's brief
            except Exception:
                pass
            bot.scheduler.morning_brief()       # everybody's own
            return [p["text"] for p in slack.posts_to("DU0SEO") if "brief.time" in p["text"]]
        report.write_text("import sys\nsys.exit('config error: brief.time: no')\n", encoding="utf-8")
        (text,) = brief(8)
        for word in ("aljal.toml", "scripts/"):
            self.assertIn(word, text)
        self.assertEqual(len(brief(9)), 1)
        report.write_text(good, encoding="utf-8")
        self.assertEqual(len(brief(10)), 1)
        report.write_text("import sys\nsys.exit('config error: brief.time: no')\n", encoding="utf-8")
        self.assertEqual(len(brief(11)), 2)     # broken again
        report.write_text("raise ValueError('brief.time')\n", encoding="utf-8")
        self.assertEqual(len(brief(14)), 2)     # not about the settings: the log has it


@unittest.skipUnless(importlib.util.find_spec("discord"), "discord.py is not installed")
class DiscordStartTests(unittest.TestCase):
    def serve(self, run, **settings):
        import discord

        from bot import discord_adapter
        bot = SimpleNamespace(scheduler=SimpleNamespace(start=lambda: None), dispatcher=None,
                              actions=SimpleNamespace(confirm_for=None))
        with mock.patch.object(discord.Client, "run", run), \
                mock.patch.object(discord.Client, "user", new_callable=mock.PropertyMock) as user:
            user.return_value = SimpleNamespace(id=int(BOT_ID))
            endpoint = discord_adapter.endpoint(Settings("", "", fakes.REPO, messenger="discord",
                                                         discord_bot_token="t", **settings))
            endpoint.serve(SimpleNamespace(bot=bot, message=lambda msg: None))

    def fails_with(self, error: Exception):
        from bot import hub

        def run(client, token, log_handler=None):
            raise error

        with self.assertRaises(hub.StartError) as ctx:
            self.serve(run)
        return str(ctx.exception)

    def test_a_wrong_token(self):
        import discord
        self.assertIn("DISCORD_BOT_TOKEN", self.fails_with(discord.LoginFailure("Improper token has been passed.")))

    def test_the_message_content_intent_is_off(self):
        import discord
        self.assertIn("Message Content Intent", self.fails_with(discord.PrivilegedIntentsRequired(None)))

    def test_a_start_error_is_logged_without_a_traceback_and_ends_the_process(self):
        from bot import hub

        def serve():
            raise hub.StartError("fix DISCORD_BOT_TOKEN")

        with mock.patch.object(os, "_exit") as exit_, self.assertLogs("bot.hub", "ERROR") as logs:
            hub._fatal("discord", serve)()
        exit_.assert_called_once_with(1)
        self.assertIn("fix DISCORD_BOT_TOKEN", logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)

    def test_the_up_line_names_the_model_that_is_used(self):
        def run(client, token, log_handler=None):
            asyncio.run(client.on_ready())

        for only, shown in (("", "claude-sonnet-5-5"), ("claude-haiku-5-5", "claude-haiku-5-5")):
            with self.subTest(only=only), mock.patch.dict(os.environ, {"ALJALTTAK_ONLY_MODEL": only}), \
                    self.assertLogs("bot.discord_adapter", "INFO") as logs:
                self.serve(run)
                self.assertIn(f"model {shown},", "\n".join(logs.output))


class TeamBlockTests(unittest.TestCase):
    def test_staff_without_a_team_is_warned_about(self):
        """A half-uncommented team block turned team mode off without a word."""
        from bot import staff
        root = fakes.make_repo(with_git=False)
        (root / "aljal.toml").write_text('[[staff]]\nhandle = "@sec-lead"\n', encoding="utf-8")
        org, errors, warnings = staff.load_org(root)
        self.assertEqual((org, errors), (None, []))
        self.assertIn("[[team]]", " ".join(warnings))


class DeployFileTests(unittest.TestCase):
    """The image is not built here; these hold the lines a first deploy needs."""

    def read(self, name: str) -> str:
        return (REPO / "deploy" / name).read_text(encoding="utf-8")

    def test_the_image_user_can_take_the_records_owner_s_uid(self):
        dockerfile, compose = self.read("Dockerfile"), self.read("compose.yaml")
        for name in ("BOT_UID", "BOT_GID"):
            self.assertIn(f"ARG {name}=1000", dockerfile)
            self.assertIn(f'{name}: "${{{name}:-1000}}"', compose)

    def test_ssh_push_mounts_known_hosts_next_to_the_key(self):
        """With only the key mounted, a push stops at "Host key verification failed"."""
        self.assertIn(":/home/bot/.ssh/known_hosts:ro", self.read("compose.yaml"))


if __name__ == "__main__":
    unittest.main()
