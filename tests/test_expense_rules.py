"""Tests for scripts/expense_rules.py (company-rule warnings and fields needed at confirm)."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import expense_rules  # noqa: E402
import validate  # noqa: E402

SCHEMA = validate.load_schemas()["expense"]
RULES = {"weekend": True, "late_night": [22, 6], "per_person": {"회의비": 30000, "복리후생비": 15000}}


def texts(data, rules=RULES):
    return [w["text"] for w in expense_rules.warnings(data, rules)]


class WarningTests(unittest.TestCase):
    def test_weekend(self):
        self.assertEqual(texts({"date": "2026-12-12"}), ["주말(토) 사용"])
        self.assertEqual(texts({"date": "2026-12-13"}), ["주말(일) 사용"])
        self.assertEqual(texts({"date": "2026-12-14"}), [])
        self.assertEqual(texts({"date": "2026-12-12"}, {**RULES, "weekend": False}), [])

    def test_late_night_across_midnight_and_within_a_day(self):
        for time, late in (("21:59", False), ("22:00", True), ("23:30", True), ("00:10", True), ("05:59", True),
                           ("06:00", False)):
            with self.subTest(time=time):
                self.assertEqual(bool(texts({"date": "2026-12-14", "time": time})), late)
        early = {**RULES, "late_night": [0, 5]}
        self.assertEqual(texts({"date": "2026-12-14", "time": "04:00"}, early), ["심야(04:00) 사용"])
        self.assertEqual(texts({"date": "2026-12-14", "time": "23:00"}, early), [])
        self.assertEqual(texts({"date": "2026-12-14"}), [])          # no time on the record: no claim

    def test_per_person(self):
        meal = {"date": "2026-12-14", "category": "회의비", "amount": 90000, "owner": "@jun"}
        self.assertEqual(texts(meal), ["회의비 1인당 90,000원 (1명 기준, 회사 기준 30,000원)"])
        # the owner counts once whether or not they are listed
        self.assertEqual(texts({**meal, "attendees": ["@jun", "@minji", "@seoyeon"]}), [])
        self.assertEqual(texts({**meal, "attendees": ["@minji", "@seoyeon"]}), [])
        self.assertEqual(texts({**meal, "category": "소모품비"}), [])          # no limit for that category
        self.assertEqual(texts({**meal, "category": "복리후생비", "amount": 45000, "attendees": ["@jun", "@minji"]}),
                         ["복리후생비 1인당 22,500원 (2명 기준, 회사 기준 15,000원)"])

    def test_no_rules_no_warnings(self):
        off = {"weekend": False, "late_night": [], "per_person": {}}
        self.assertEqual(texts({"date": "2026-12-12", "time": "23:00", "category": "회의비", "amount": 10 ** 6}, off), [])


class MissingTests(unittest.TestCase):
    def test_fields_needed_before_confirm(self):
        miss = lambda d: [m["label"] for m in expense_rules.missing(d, SCHEMA)]
        self.assertEqual(miss({"status": "needs_info", "category": "회의비"}), ["함께한 사람"])
        self.assertEqual(miss({"status": "needs_info", "category": "회의비", "attendees": ["@jun"]}), [])
        self.assertEqual(miss({"status": "needs_info", "category": "기업업무추진비"}), ["거래처"])
        self.assertEqual(miss({"status": "needs_info", "category": "기업업무추진비", "counterparty": "한빛정밀"}), [])
        self.assertEqual(miss({"status": "needs_info", "category": "소모품비"}), [])


class CliTests(unittest.TestCase):
    def test_folder_and_company_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "aljal.toml").write_text("[expense_rules]\nweekend = true\n", encoding="utf-8")
            (root / "records" / "expenses").mkdir(parents=True)
            src = (ROOT / "examples" / "records" / "expenses" / "EXP-20261205-01.md").read_text(encoding="utf-8")
            (root / "records" / "expenses" / "EXP-20261205-01.md").write_text(src, encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(expense_rules.main([str(root / "records")]), 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result, [{"id": "EXP-20261205-01", "warnings": [{"rule": "weekend", "text": "주말(토) 사용"}],
                                   "missing": []}])

    def test_shipped_examples_are_complete(self):
        out = io.StringIO()
        with redirect_stdout(out):
            expense_rules.main([str(ROOT / "examples" / "records" / "expenses")])
        self.assertTrue(all(x["missing"] == [] for x in json.loads(out.getvalue())))


if __name__ == "__main__":
    unittest.main()
