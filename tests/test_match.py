"""Tests for scripts/match.py (card statement <-> expense matching)."""
import datetime as dt
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import config  # noqa: E402
import match  # noqa: E402
import validate  # noqa: E402

CFG = config.load(ROOT / "aljal.toml")
NAMES = CFG["card_csv"]
HEADER = "이용일자,이용카드,가맹점명,이용금액,승인번호\n"

EXPENSE = """---
type: expense
id: {id}
title: "{merchant}"
date: {date}
owner: "@jun"
status: recorded
created_by: human
reviewed_by: ""
amount: {amount}
merchant: "{merchant}"
payment_method: {method}
card_last4: "4821"
{extra}evidence: card_slip
category: 복리후생비
match_state: {state}
match_ref: "{ref}"
---

# {merchant}

## 용도

u
"""


def expense(id_, date, amount, merchant, state="unmatched", ref="", method="corp_card", extra=""):
    return EXPENSE.format(id=id_, date=date, amount=amount, merchant=merchant, state=state, ref=ref,
                          method=method, extra=extra)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "records"
        (self.root / "expenses").mkdir(parents=True)
        (self.dir / "cards").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, text):
        data, _, _ = validate.parse_frontmatter(text)
        p = self.root / "expenses" / f"{data['id']}.md"
        p.write_text(text, encoding="utf-8")
        return p

    def card(self, rows, name="card.csv", encoding="utf-8", preamble=""):
        p = self.dir / "cards" / name
        p.write_bytes((preamble + HEADER + "".join(r + "\n" for r in rows)).encode(encoding))
        return p

    def run_match(self, *csvs, write=True):
        return match.run(list(csvs), self.root, CFG, write=write)

    def state(self, id_):
        data, _, _ = validate.parse_frontmatter((self.root / "expenses" / f"{id_}.md").read_text(encoding="utf-8"))
        return data["match_state"], data["match_ref"]


class ParseTests(unittest.TestCase):
    def test_amounts(self):
        cases = {"3,780,000": 3780000, "54000원": 54000, "-25,000": -25000, "(25,000)": -25000,
                 "₩ 1,000": 1000, "3780000.00": 3780000, "합계": None, "": None}
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(match.parse_amount(raw), want)

    def test_dates(self):
        want = dt.date(2026, 12, 5)
        for raw in ("2026-12-05", "2026.12.05", "2026/12/5", "20261205", "2026-12-05 14:23", "26.12.05",
                    "2026년 12월 5일"):
            with self.subTest(raw=raw):
                self.assertEqual(match.parse_date(raw), want)
        self.assertIsNone(match.parse_date("소계"))
        self.assertIsNone(match.parse_date("2026-13-40"))

    def test_card_last4(self):
        self.assertEqual(match.card_last4("****-****-****-4821"), "4821")
        self.assertEqual(match.card_last4("신한(4821)"), "4821")
        self.assertIsNone(match.card_last4("4821-****-****-****"))
        self.assertIsNone(match.card_last4(""))

    def test_merchant_similarity(self):
        self.assertEqual(match.merchant_similarity("하늘전자 용산점", "하늘전자용산"), 1.0)
        self.assertEqual(match.merchant_similarity("(주)정담 한식", "정담한식"), 1.0)
        self.assertLess(match.merchant_similarity("카카오모빌리티", "카카오T택시"), match.SIMILAR)


class CardFileTests(Base):
    def test_preamble_header_and_row_numbers(self):
        p = self.card(['2026.12.05,****4821,하늘전자,"3,780,000",30012345', "합계,,,3780000,"],
                      preamble="법인카드 이용내역\n\n")
        rows = match.read_card_file(p, NAMES, "cards/card.csv")
        self.assertEqual(len(rows), 1)  # the total line has no date
        r = rows[0]
        self.assertEqual((r.row, r.ref, r.amount, r.card_last4, r.approval_no),
                         (4, "cards/card.csv#4", 3780000, "4821", "30012345"))

    def test_payment_time(self):
        p = self.dir / "cards" / "time.csv"
        p.write_text("승인일시,가맹점명,승인금액,카드번호\n2026.12.05 23:14:02,하늘전자,1000,4821\n"
                     "2026-12-06,하늘전자,2000,4821\n", encoding="utf-8")
        self.assertEqual([r.time for r in match.read_card_file(p, NAMES, "x")], ["23:14", None])
        p.write_text("이용일자,승인시간,가맹점명,이용금액\n2026-12-05,9:05,하늘전자,1000\n", encoding="utf-8")
        row = match.read_card_file(p, NAMES, "x")[0]
        self.assertEqual((row.time, row.as_dict()["time"]), ("09:05", "09:05"))
        self.assertIsNone(match.parse_time("2026.12.05"))
        self.assertIsNone(match.parse_time("25:00"))

    def test_cp949_and_bom(self):
        for enc in ("cp949", "utf-8-sig"):
            with self.subTest(encoding=enc):
                p = self.card(['2026-12-09,4821,정담한식,54000,1'], name=f"{enc}.csv", encoding=enc)
                self.assertEqual(match.read_card_file(p, NAMES, "x")[0].merchant, "정담한식")

    def test_tab_separated(self):
        p = self.dir / "cards" / "tab.csv"
        p.write_text("승인일자\t가맹점\t승인금액\n2026-12-09\t정담한식\t54,000\n", encoding="utf-8")
        rows = match.read_card_file(p, NAMES, "x")
        self.assertEqual((rows[0].amount, rows[0].card_last4), (54000, None))

    def test_unknown_columns_and_xlsx(self):
        p = self.dir / "cards" / "bad.csv"
        p.write_text("날짜,금액원,상호\n2026-12-09,1,x\n", encoding="utf-8")
        with self.assertRaisesRegex(match.CardFileError, "aljal.toml"):
            match.read_card_file(p, NAMES, "x")
        with self.assertRaisesRegex(match.CardFileError, "CSV"):
            match.read_card_file(self.dir / "cards" / "card.xlsx", NAMES, "x")

    def test_full_card_number_is_refused(self):
        p = self.card(['2026.12.05,1234-5678-9012-4821,하늘전자,"3,780,000",30012345'])
        with self.assertRaisesRegex(match.CardFileError, "row 2: the card number is not masked"):
            match.read_card_file(p, NAMES, "x")
        for masked in ("****-****-****-4821", "1234-56**-****-4821", "신한(4821)", "4821"):
            with self.subTest(card=masked):
                p = self.card([f'2026.12.05,{masked},하늘전자,"3,780,000",30012345'], name="ok.csv")
                self.assertEqual(match.read_card_file(p, NAMES, "x")[0].card_last4, "4821")

    def test_cancellation_removes_both_rows(self):
        p = self.card(['2026-12-13,4821,하늘전자,"25,000",30140001', '2026-12-13,4821,하늘전자,"-25,000",30140001',
                       '2026-12-14,4821,하늘전자,"25,000",30150002'])
        keep, out = match.drop_cancellations(match.read_card_file(p, NAMES, "x"))
        self.assertEqual([r.approval_no for r in keep], ["30150002"])
        self.assertEqual(len(out), 2)


class ExampleTests(Base):
    """The shipped fixture, with every expense reset to unmatched."""

    def setUp(self):
        super().setUp()
        shutil.rmtree(self.root)
        shutil.copytree(ROOT / "examples" / "records", self.root)
        shutil.copy(ROOT / "examples" / "cards" / "card-2026-12.csv", self.dir / "cards")
        for f in (self.root / "expenses").glob("*.md"):
            text = f.read_text(encoding="utf-8")
            f.write_text(match.set_frontmatter(text, {"match_state": "unmatched", "match_ref": '""'}), encoding="utf-8")

    def test_fixture(self):
        result = self.run_match(self.dir / "cards" / "card-2026-12.csv")
        self.assertEqual(self.state("EXP-20261205-01"), ("matched", "cards/card-2026-12.csv#4"))  # approval no.
        # 54,000원 at 정담한식 twice (12/9 and 12/12): the receipt from 12/9 takes the 12/9 row
        self.assertEqual(self.state("EXP-20261209-01"), ("matched", "cards/card-2026-12.csv#5"))
        # 카카오모빌리티 vs 카카오T택시: same amount and day, different name -> a person checks
        self.assertEqual(self.state("EXP-20261211-01"), ("candidate", "cards/card-2026-12.csv#6"))
        self.assertEqual([r["row"] for r in result["no_receipt"]], [3, 7, 8])
        self.assertEqual(result["cancelled"], 2)
        self.assertEqual(validate.run([str(self.root)]), {})

    def test_shipped_examples_are_already_matched(self):
        # the shipped records are the state after a run: matching again changes nothing on disk
        result = match.run([ROOT / "examples" / "cards" / "card-2026-12.csv"], ROOT / "examples" / "records",
                           CFG, write=False)
        self.assertEqual([c["id"] for c in result["changes"]], ["EXP-20261211-01"])


class RuleTests(Base):
    def test_approval_number_beats_amount(self):
        self.add(expense("EXP-20261205-01", "2026-12-05", 1000, "가게", extra='approval_no: "0012345"\n'))
        # Excel dropped the leading zeros of the approval number; the amount differs (tip added)
        p = self.card(["2026-12-06,****4821,전혀 다른 이름,1100,12345"])
        self.run_match(p)
        self.assertEqual(self.state("EXP-20261205-01"), ("matched", "cards/card.csv#2"))

    def test_days_and_merchant(self):
        cases = [("2026-12-08", "정담한식", "matched"),      # 3 days, same shop
                 ("2026-12-09", "정담한식", "candidate"),    # 4 days
                 ("2026-12-08", "다른가게", "candidate"),    # 3 days, other name
                 ("2026-12-12", "정담한식", "candidate"),    # 7 days
                 ("2026-12-13", "정담한식", "unmatched")]    # 8 days
        for date, merchant, want in cases:
            with self.subTest(date=date, merchant=merchant):
                for f in (self.root / "expenses").glob("*.md"):
                    f.unlink()
                self.add(expense(f"EXP-{date.replace('-', '')}-01", date, 54000, merchant))
                p = self.card(["2026-12-05,4821,정담한식,54000,1"])
                self.run_match(p)
                self.assertEqual(self.state(f"EXP-{date.replace('-', '')}-01")[0], want)

    def test_a_row_is_used_once(self):
        self.add(expense("EXP-20261209-01", "2026-12-09", 54000, "정담한식"))
        self.add(expense("EXP-20261209-02", "2026-12-09", 54000, "정담한식"))
        p = self.card(["2026-12-09,4821,정담한식,54000,1"])
        self.run_match(p)
        states = sorted([self.state("EXP-20261209-01"), self.state("EXP-20261209-02")])
        self.assertEqual(states, [("matched", "cards/card.csv#2"), ("unmatched", "")])

    def test_duplicate_amounts_get_distinct_rows(self):
        self.add(expense("EXP-20261209-01", "2026-12-09", 54000, "정담한식"))
        self.add(expense("EXP-20261209-02", "2026-12-09", 54000, "정담한식"))
        p = self.card(["2026-12-09,4821,정담한식,54000,1", "2026-12-09,4821,정담한식,54000,2"])
        result = self.run_match(p)
        refs = {self.state("EXP-20261209-01")[1], self.state("EXP-20261209-02")[1]}
        self.assertEqual(refs, {"cards/card.csv#2", "cards/card.csv#3"})
        self.assertEqual(result["no_receipt"], [])

    def test_closest_date_wins(self):
        self.add(expense("EXP-20261210-01", "2026-12-10", 54000, "정담한식"))
        p = self.card(["2026-12-08,4821,정담한식,54000,1", "2026-12-10,4821,정담한식,54000,2",
                       "2026-12-11,4821,정담한식,54000,3"])
        self.run_match(p)
        self.assertEqual(self.state("EXP-20261210-01"), ("matched", "cards/card.csv#3"))

    def test_other_card_and_other_payment_methods_are_ignored(self):
        self.add(expense("EXP-20261209-01", "2026-12-09", 54000, "정담한식"))
        self.add(expense("EXP-20261209-02", "2026-12-09", 54000, "정담한식", method="personal_card"))
        p = self.card(["2026-12-09,****7305,정담한식,54000,1"])
        result = self.run_match(p)
        self.assertEqual(self.state("EXP-20261209-01"), ("unmatched", ""))
        self.assertEqual(self.state("EXP-20261209-02"), ("unmatched", ""))
        self.assertEqual(len(result["no_receipt"]), 1)

    def test_matched_row_stays_taken(self):
        self.add(expense("EXP-20261209-01", "2026-12-09", 54000, "정담한식", state="matched", ref="cards/card.csv#2"))
        self.add(expense("EXP-20261209-02", "2026-12-09", 54000, "정담한식"))
        p = self.card(["2026-12-09,4821,정담한식,54000,1"])
        result = self.run_match(p)
        self.assertEqual(self.state("EXP-20261209-02"), ("unmatched", ""))
        self.assertEqual(result["changes"], [])

    def test_candidate_is_reset_when_its_row_is_gone(self):
        self.add(expense("EXP-20261209-01", "2026-12-09", 54000, "x", state="candidate", ref="cards/card.csv#9"))
        p = self.card(["2026-12-09,4821,정담한식,99000,1"])
        self.run_match(p)
        self.assertEqual(self.state("EXP-20261209-01"), ("unmatched", ""))

    def test_candidate_from_another_statement_is_left_alone(self):
        self.add(expense("EXP-20261209-01", "2026-12-09", 54000, "x", state="candidate", ref="cards/nov.csv#3"))
        p = self.card(["2026-12-09,4821,x,54000,1"])
        self.run_match(p)
        self.assertEqual(self.state("EXP-20261209-01"), ("candidate", "cards/nov.csv#3"))


class WriteTests(Base):
    def test_only_two_lines_change(self):
        text = expense("EXP-20261209-01", "2026-12-09", 54000, "정담한식").replace("\n", "\r\n").replace(
            "match_state: unmatched", "match_state: unmatched  # match.py가 쓴다")
        p = self.root / "expenses" / "EXP-20261209-01.md"
        p.write_bytes(text.encode("utf-8"))
        before = p.read_bytes()
        self.run_match(self.card(["2026-12-09,4821,정담한식,54000,1"]))
        after = p.read_bytes()
        old, new = before.split(b"\r\n"), after.split(b"\r\n")
        self.assertEqual(len(old), len(new))
        diff = [(a, b) for a, b in zip(old, new) if a != b]
        self.assertEqual([b.decode() for _, b in diff],
                         ["match_state: matched  # match.py가 쓴다", 'match_ref: "cards/card.csv#2"'])

    def test_missing_match_ref_line_is_added_after_match_state(self):
        text = expense("EXP-20261209-01", "2026-12-09", 54000, "정담한식").replace('match_ref: ""\n', "")
        p = self.root / "expenses" / "EXP-20261209-01.md"
        p.write_text(text, encoding="utf-8")
        self.run_match(self.card(["2026-12-09,4821,정담한식,54000,1"]))
        lines = p.read_text(encoding="utf-8").split("\n")
        i = lines.index("match_state: matched")
        self.assertEqual(lines[i + 1], 'match_ref: "cards/card.csv#2"')
        self.assertEqual(validate.run([str(p)]), {})

    def test_dry_run_and_second_run_write_nothing(self):
        p = self.add(expense("EXP-20261209-01", "2026-12-09", 54000, "정담한식"))
        csv = self.card(["2026-12-09,4821,정담한식,54000,1"])
        before = p.read_bytes()
        buf = io.StringIO()
        with redirect_stdout(buf):
            match.main([str(csv), "--root", str(self.root), "--dry-run", "--json"])
        out = json.loads(buf.getvalue())
        self.assertEqual((out["dry_run"], len(out["changes"])), (True, 1))
        self.assertEqual(p.read_bytes(), before)
        self.run_match(csv)
        once = p.read_bytes()
        self.assertEqual(self.run_match(csv)["changes"], [])
        self.assertEqual(p.read_bytes(), once)

    def test_cli_text_lists_rows_without_receipt(self):
        csv = self.card(["2026-12-03,4821,AI업무도구,120000,1"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            match.main([str(csv), "--root", str(self.root)])
        self.assertIn("영수증 없는 카드 내역 (1)", buf.getvalue())
        self.assertIn("120,000원 AI업무도구 (cards/card.csv#2)", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
