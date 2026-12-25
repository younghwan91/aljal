import datetime as dt
import unittest
from pathlib import Path

from bot.config import AppConfig, ApprovalRules, load_app_config, load_settings, read_env_file
from bot.people import People, parse_people
from bot.tests import fakes


class ConfigTests(unittest.TestCase):
    def test_settings_scrub_slack_tokens_from_the_environment(self):
        root = fakes.make_repo(with_git=False)
        env = {"SLACK_BOT_TOKEN": "xoxb-test", "SLACK_APP_TOKEN": "xapp-test", "RECORDS_DIR": str(root),
               "ANTHROPIC_API_KEY": "test", "GIT_PUSH": "1", "RECEIPT_CHANNELS": "C1, C2"}
        s = load_settings(env)
        self.assertEqual((s.slack_bot_token, s.git_push, s.receipt_channels), ("xoxb-test", True, {"C1", "C2"}))
        self.assertEqual((s.model, s.receipt_model), ("claude-sonnet-5-5", "claude-haiku-5-5"))
        self.assertNotIn("SLACK_BOT_TOKEN", env)   # children (agent CLI, scripts, git) never see them
        self.assertNotIn("SLACK_APP_TOKEN", env)
        self.assertIn("ANTHROPIC_API_KEY", env)

    def test_git_admin(self):
        root = fakes.make_repo(with_git=False)
        env = {"SLACK_BOT_TOKEN": "x", "SLACK_APP_TOKEN": "y", "RECORDS_DIR": str(root)}
        self.assertEqual(load_settings(dict(env)).git_admin, "")              # empty: the approval approver
        self.assertEqual(load_settings({**env, "GIT_ADMIN": " @jun "}).git_admin, "@jun")
        with self.assertRaises(SystemExit):
            load_settings({**env, "GIT_ADMIN": "jun"})

    def test_concurrency_settings(self):
        root = fakes.make_repo(with_git=False)
        env = {"SLACK_BOT_TOKEN": "x", "SLACK_APP_TOKEN": "y", "RECORDS_DIR": str(root), "ANTHROPIC_API_KEY": "k"}
        s = load_settings(dict(env))
        self.assertEqual((s.agent_concurrency, s.download_concurrency), (4, 4))
        s = load_settings({**env, "AGENT_CONCURRENCY": "0", "DOWNLOAD_CONCURRENCY": "2"})
        self.assertEqual((s.agent_concurrency, s.download_concurrency), (1, 2))

    def test_discord_settings(self):
        root = fakes.make_repo(with_git=False)
        env = {"MESSENGER": "Discord", "DISCORD_BOT_TOKEN": "discord-test", "RECORDS_DIR": str(root),
               "ANTHROPIC_API_KEY": "test"}
        s = load_settings(env)
        self.assertEqual((s.messenger, s.discord_bot_token, s.slack_bot_token), ("discord", "discord-test", ""))
        self.assertEqual(s.state_db.name, "state-discord.db")      # its card ids are not Slack's
        self.assertNotIn("DISCORD_BOT_TOKEN", env)
        with self.assertRaises(SystemExit):                          # Slack tokens do not start a Discord bot
            load_settings({"MESSENGER": "discord", "SLACK_BOT_TOKEN": "x", "SLACK_APP_TOKEN": "y",
                           "RECORDS_DIR": str(root)})
        with self.assertRaises(SystemExit):
            load_settings({"MESSENGER": "teams", "RECORDS_DIR": str(root)})

    def test_settings_need_tokens_and_a_records_repo(self):
        with self.assertRaises(SystemExit):
            load_settings({"RECORDS_DIR": "/nowhere"})
        with self.assertRaises(SystemExit):
            load_settings({"SLACK_BOT_TOKEN": "x", "SLACK_APP_TOKEN": "y", "RECORDS_DIR": "/nowhere",
                           "ANTHROPIC_API_KEY": "k"})

    def test_env_file_does_not_override(self):
        root = fakes.make_repo(with_git=False)
        (root / ".env").write_text("# comment\nA=1\nexport B='two'\nC=3\n", encoding="utf-8")
        env = {"C": "kept"}
        read_env_file(root / ".env", env)
        self.assertEqual(env, {"A": "1", "B": "two", "C": "kept"})

    def test_toml(self):
        cfg = load_app_config(fakes.make_repo(with_git=False))
        self.assertEqual((cfg.approval.threshold, cfg.approval.second_approver, cfg.brief.hour_minute),
                         (300000, "@jun", (8, 30)))
        self.assertEqual(load_app_config(Path("/nowhere")), AppConfig())
        self.assertEqual(str(cfg.now().utcoffset()), "9:00:00")

    def test_a_one_digit_hour_and_what_the_scripts_refuse(self):
        """The same check as scripts/config.py: report.py reads the file too, and refused what the bot took."""
        root = fakes.make_repo(with_git=False)
        path = root / "aljal.toml"
        path.write_text('[brief]\ntime = "9:00"\n', encoding="utf-8")
        brief = load_app_config(root).brief
        self.assertEqual((brief.time, brief.hour_minute), ("09:00", (9, 0)))
        for key, text in (("brief.time", '[brief]\ntime = "25:00"'), ("approval.approver", '[approval]\napprover = "jun"'),
                          ("approval.threshold", '[approval]\nthreshold = "300,000"'), ("timezone", 'timezone = "Asia/Seol"'),
                          ("expense_rules.weekend", '[expense_rules]\nweekend = "yes"'),
                          ("expense_rules.late_night", "[expense_rules]\nlate_night = [22]"),
                          ("mail_followup.days", "[mail_followup]\ndays = 0")):
            with self.subTest(key=key):
                path.write_text(text + "\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, key):
                    load_app_config(root)

    def test_approval_chain(self):
        r = ApprovalRules(threshold=300000, approver="@minji", second_approver="@jun", second_over=3000000)
        self.assertEqual(r.chain(500000), ["@minji"])
        self.assertEqual(r.chain(3000000), ["@minji", "@jun"])
        self.assertEqual(ApprovalRules(second_approver="").chain(9000000), ["@minji"])
        self.assertEqual(ApprovalRules(second_approver="@minji").chain(9000000), ["@minji"])


class PeopleTests(unittest.TestCase):
    def test_slack_ids(self):
        people = People(fakes.make_repo(with_git=False))
        self.assertEqual(people.handle_for("U0JUN"), "@jun")
        self.assertEqual(people.user_for("@minji"), "U0MINJI")
        self.assertIsNone(people.user_for("@hana"))                     # empty cell
        self.assertTrue(people.is_person("U0JUN", "@jun"))
        self.assertFalse(people.is_person("U0JUN", "@minji"))
        self.assertFalse(people.is_person("", "@hana"))
        self.assertEqual([p.handle for p in people.reachable()], ["@minji", "@jun", "@seoyeon"])

    def test_discord_ids(self):
        people = People(fakes.make_repo(with_git=False), platform="discord")
        self.assertEqual(people.handle_for(fakes.D_JUN), "@jun")
        self.assertEqual(people.user_for("@minji"), fakes.D_MINJI)
        self.assertIsNone(people.user_for("@hana"))
        self.assertTrue(people.is_person(fakes.D_JUN, "@jun"))
        self.assertFalse(people.is_person("U0JUN", "@jun"))            # a Slack id never passes on Discord
        self.assertIsNone(people.handle_for("U0JUN"))
        self.assertEqual([p.handle for p in people.reachable()], ["@minji", "@jun", "@seoyeon"])
        bad = parse_people("## 목록\n\n| 핸들 | 상태 | Discord ID |\n|---|---|---|\n| @a | 재직 | jun#1234 |\n")
        self.assertEqual(bad[0].discord_id, "")                         # not a Discord id: unreachable

    def test_telegram_ids(self):
        people = People(fakes.make_repo(with_git=False), platform="telegram")
        self.assertEqual(people.handle_for(fakes.T_JUN), "@jun")
        self.assertEqual(people.user_for("@minji"), fakes.T_MINJI)
        self.assertFalse(people.is_person(fakes.D_JUN, "@jun"))
        bad = parse_people("## 목록\n\n| 핸들 | 상태 | Telegram ID |\n|---|---|---|\n| @a | 재직 | @a_tg |\n")
        self.assertEqual(bad[0].user_id("telegram"), "")                 # a username is not a user id

    def test_routing_to_each_persons_first_messenger(self):
        text = ("## 목록\n\n| 핸들 | 상태 | Slack ID | Telegram ID |\n|---|---|---|---|\n"
                "| @both | 재직 | U0BOTH | 5000000001 |\n| @tg | 재직 | | 5000000002 |\n| @sl | 재직 | U0SL | |\n"
                "| @none | 재직 | | |\n")
        root = fakes.make_repo(with_git=False)
        (root / "records/inventory/INV-PEOPLE.md").write_text(text, encoding="utf-8")
        slack = People(root, platform="slack", order=("slack", "telegram"))
        tg = People(root, platform="telegram", order=("slack", "telegram"))
        # DMs go to the first messenger in MESSENGER order that has the person's id
        self.assertEqual([slack.user_for(h) for h in ("@both", "@tg", "@sl", "@none")],
                         ["U0BOTH", "telegram:5000000002", "U0SL", None])
        self.assertEqual([tg.user_for(h) for h in ("@both", "@tg", "@sl", "@none")],
                         ["slack:U0BOTH", "5000000002", "slack:U0SL", None])
        # a click is checked against the column of the platform it came from, not the DM route
        self.assertTrue(tg.is_person("5000000001", "@both"))
        self.assertFalse(tg.is_person("slack:U0BOTH", "@both"))
        self.assertEqual(tg.handle_for("slack:U0BOTH"), "@both")         # a routed id still names its person
        # each platform's scheduler reaches only the people whose first messenger it is
        self.assertEqual([p.handle for p in slack.own().reachable()], ["@both", "@sl"])
        self.assertEqual([p.handle for p in tg.own().reachable()], ["@tg"])
        self.assertIsNone(tg.own().user_for("@both"))
        self.assertEqual(tg.own().user_for("@tg"), "5000000002")
        # one messenger: exactly as before
        self.assertEqual(People(root, platform="telegram").user_for("@both"), "5000000001")

    def test_a_person_whose_last_day_is_ahead_still_gets_their_own_brief(self):
        root = fakes.make_repo(with_git=False)
        people = People(root, today=lambda: dt.date(2026, 12, 8))
        for status, reached in (("재직", True), ("퇴사 2026-12-31", True), ("퇴사 2026-12-08", True),
                                ("퇴사 2026-12-07", False), ("퇴사", False), ("휴직", False), ("입사 예정", False)):
            with self.subTest(status=status):
                fakes.set_status(root, "@jun", status)
                self.assertEqual("@jun" in [p.handle for p in people.reachable()], reached)

    def test_register_without_slack_column_still_loads(self):
        text = "## 목록\n\n| 핸들 | 이름 | 부르는 이름 | 역할 | 입사일 | 상태 |\n|---|---|---|---|---|---|\n" \
               "| @minji | 김민지 | 민지 | 대표 | 2025-09-01 | 재직 |\n"
        people = parse_people(text)
        self.assertIn("@minji", [p.handle for p in people])
        self.assertTrue(all(p.slack_id == "" for p in people))

    def test_shipped_example_register_has_slack_ids(self):
        text = (fakes.REPO / "examples/records/inventory/INV-PEOPLE.md").read_text(encoding="utf-8")
        if "Slack ID" not in text:
            self.skipTest("Slack ID column not on this branch")
        self.assertTrue(any(p.slack_id for p in parse_people(text)))
        self.assertTrue(any(p.discord_id for p in parse_people(text)))

    def test_reload_on_change(self):
        root = fakes.make_repo(with_git=False)
        people = People(root)
        self.assertIsNone(people.handle_for("U0HANA"))
        path = root / "records/inventory/INV-PEOPLE.md"
        path.write_text(path.read_text(encoding="utf-8").replace("| 재직 | |", "| 재직 | U0HANA |"), encoding="utf-8")
        import os
        os.utime(path, (1, 2))
        self.assertEqual(people.handle_for("U0HANA"), "@hana")


if __name__ == "__main__":
    unittest.main()


class MessengerSourceTests(unittest.TestCase):
    def test_every_messenger_is_an_allowed_task_source(self):
        # A task made from a chat message gets `source: <messenger>`; a new messenger
        # missing from the schema would make the bot write records validate.py rejects.
        import json
        import re

        from bot.config import MESSENGERS
        schema = json.loads((Path(__file__).resolve().parents[2] / "schemas/task.schema.json").read_text())
        pattern = re.compile(schema["properties"]["source"]["pattern"])
        for name in MESSENGERS:
            with self.subTest(messenger=name):
                self.assertTrue(pattern.match(name), f"schemas/task.schema.json source must allow {name!r}")

    def test_every_messenger_is_listed_where_people_pick_one(self):
        # The .env template and the README install line are where people learn the MESSENGER values;
        # teams and kakaowork were missing from both until 2026-12-22.
        from bot.config import MESSENGERS
        root = Path(__file__).resolve().parents[2]
        env = (root / "deploy/.env.example").read_text(encoding="utf-8")
        env_comment = env.split("# Which chat apps", 1)[1].split("\nMESSENGER=", 1)[0]
        readme_line = next(line for line in (root / "README.md").read_text(encoding="utf-8").splitlines()
                           if "# MESSENGER=" in line)
        for name in MESSENGERS:
            with self.subTest(messenger=name):
                self.assertIn(name, env_comment, f"deploy/.env.example must list MESSENGER {name!r}")
                self.assertIn(name, readme_line, f"README.md's install line must list MESSENGER {name!r}")
