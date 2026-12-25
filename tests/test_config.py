"""Tests for scripts/config.py (aljal.toml loader)."""
import datetime as dt
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import config  # noqa: E402


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        # no stray $ALJALTTAK_CONFIG, and no fallback to this repo's own aljal.toml
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        os.environ.pop("ALJALTTAK_CONFIG", None)
        self.root = mock.patch.object(config, "ROOT", self.dir / "nowhere")
        self.root.start()

    def tearDown(self):
        self.root.stop()
        self.env.stop()
        self.tmp.cleanup()

    def write(self, text):
        (self.dir / "aljal.toml").write_text(text, encoding="utf-8")

    def test_a_file_saved_by_notepad(self):
        path = self.dir / "aljal.toml"
        path.write_bytes("\ufeff# 승인\n[approval]\nthreshold = 5\n".encode())
        self.assertEqual(config.load(path)["approval"]["threshold"], 5)
        path.write_bytes("# 승인\n".encode("cp949"))
        with self.assertRaisesRegex(config.ConfigError, "UTF-8"):
            config.load(path)

    def test_defaults_when_file_missing(self):
        self.assertIsNone(config.find(self.dir))
        self.assertEqual(config.load(start=self.dir), config.DEFAULTS)

    def test_shipped_file_equals_defaults(self):
        # the documented file and the built-in defaults must not drift apart
        self.assertEqual(config.load(ROOT / "aljal.toml"), config.DEFAULTS)

    def test_partial_file_keeps_other_defaults(self):
        self.write("[approval]\nthreshold = 500000\n")
        cfg = config.load(start=self.dir)
        self.assertEqual(cfg["approval"]["threshold"], 500000)
        self.assertEqual(cfg["approval"]["approver"], "@minji")
        self.assertEqual(cfg["card_csv"], config.DEFAULTS["card_csv"])

    def test_found_from_a_subfolder(self):
        self.write('[brief]\nchannel = "#general"\n')
        sub = self.dir / "records" / "tasks"
        sub.mkdir(parents=True)
        self.assertEqual(config.load(start=sub)["brief"]["channel"], "#general")

    def test_env_var_wins(self):
        other = self.dir / "other.toml"
        other.write_text('timezone = "UTC"\n', encoding="utf-8")
        self.write('timezone = "Asia/Seoul"\n')
        with mock.patch.dict(os.environ, {"ALJALTTAK_CONFIG": str(other)}):
            self.assertEqual(config.load(start=self.dir)["timezone"], "UTC")

    def test_named_file_must_exist(self):
        with self.assertRaises(config.ConfigError):
            config.load(self.dir / "typo.toml")

    def test_bad_values_are_errors(self):
        for text in ('[approval]\nthreshold = "30만"\n', '[approval]\napprover = "minji"\n',
                     'approval = 3\n', '[brief]\ntime = "8시"\n', '[card_csv]\ndate = [1]\n', "threshold = \n"):
            with self.subTest(text=text):
                self.write(text)
                with self.assertRaises(config.ConfigError):
                    config.load(start=self.dir)

    def test_brief_time(self):
        for time in ("08:30", "23:59", "00:05"):
            with self.subTest(time=time):
                self.write(f'[brief]\ntime = "{time}"\n')
                self.assertEqual(config.load(start=self.dir)["brief"]["time"], time)
        # "9:00" too: older copies of the scripts in a company's repo refuse it, and its briefs would stop
        for text in ('"9:00"', '"0:05"', '"24:00"', '"25:00"', '"08:60"', '"8:5"', '"아침 9시"', "9"):
            with self.subTest(text=text):
                self.write(f"[brief]\ntime = {text}\n")
                with self.assertRaisesRegex(config.ConfigError, 'brief.time: .*like "09:00"'):
                    config.load(start=self.dir)

    def test_an_unknown_timezone(self):
        self.write('timezone = "Asia/Seol"\n')
        with self.assertRaisesRegex(config.ConfigError, "timezone"):
            config.load(start=self.dir)

    def test_expense_rules(self):
        self.write('[expense_rules]\nweekend = true\nlate_night = [22, 6]\nper_person = { "회의비" = 30000 }\n')
        rules = config.load(start=self.dir)["expense_rules"]
        self.assertEqual(rules, {"weekend": True, "late_night": [22, 6], "per_person": {"회의비": 30000}})
        for text in ('weekend = "yes"', "late_night = [22]", "late_night = [6, 6]", "late_night = [22, 24]",
                     'per_person = { "회의비" = "3만" }', 'per_person = { "회의비" = 0 }'):
            with self.subTest(text=text):
                self.write(f"[expense_rules]\n{text}\n")
                with self.assertRaises(config.ConfigError):
                    config.load(start=self.dir)

    def test_mail_followup_days(self):
        self.write("[mail_followup]\ndays = 5\n")
        self.assertEqual(config.load(start=self.dir)["mail_followup"], {"days": 5})
        for text in ('days = "3일"', "days = 0", "days = 31", "days = true"):
            with self.subTest(text=text):
                self.write(f"[mail_followup]\n{text}\n")
                with self.assertRaises(config.ConfigError):
                    config.load(start=self.dir)

    def test_single_column_name_becomes_a_list(self):
        self.write('[card_csv]\ndate = "거래일"\n')
        self.assertEqual(config.load(start=self.dir)["card_csv"]["date"], ["거래일"])

    def test_approvers(self):
        cfg = config.load(start=self.dir)
        self.assertFalse(config.needs_approval(299999, cfg))
        self.assertEqual(config.approvers(299999, cfg), [])
        self.assertEqual(config.approvers(300000, cfg), ["@minji"])
        self.assertEqual(config.approvers(9000000, cfg), ["@minji"])  # no second approver set
        self.write('[approval]\nsecond_approver = "@jun"\n')
        cfg = config.load(start=self.dir)
        self.assertEqual(config.approvers(2999999, cfg), ["@minji"])
        self.assertEqual(config.approvers(3000000, cfg), ["@minji", "@jun"])

    def test_timezone_and_today(self):
        cfg = config.load(start=self.dir)
        offset = dt.datetime(2026, 12, 7, tzinfo=config.timezone(cfg)).utcoffset()
        self.assertEqual(offset, dt.timedelta(hours=9))
        self.assertIsInstance(config.today(cfg), dt.date)

    def test_cli_approver(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            config.main(["--config", str(ROOT / "aljal.toml"), "approver", "450000"])
        self.assertEqual(json.loads(buf.getvalue())["approvers"], ["@minji"])

    def test_cli_org(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = config.main(["--config", str(ROOT / "examples" / "aljal.toml"), "org"])
        self.assertEqual(rc, 0)
        self.assertIn("aljal (Secretary · Lead)", buf.getvalue())
        self.assertIn("ok", buf.getvalue())
        shutil.copytree(ROOT / "examples" / "records", self.dir / "records")
        self.write('[company]\nowners = ["@minji"]\nleads_channel = ""\n'
                   '[[team]]\nname = "T"\nchannel = "2"\nlead = "@l"\n')
        buf = io.StringIO()
        with self.assertRaises(SystemExit) as cm, redirect_stdout(buf):
            config.main(["--config", str(self.dir / "aljal.toml"), "org"])
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("error:", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
