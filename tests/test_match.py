"""Tests for scripts/match.py (card statement <-> expense matching)."""
import datetime as dt
import io
import json
import shutil
import subprocess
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
        # Excel dropped the leading zeros of the approval number
        self.run_match(self.card(["2026-12-05,****4821,가게,1000,", "2026-12-06,****4821,전혀 다른 이름,1000,12345"]))
        self.assertEqual(self.state("EXP-20261205-01"), ("matched", "cards/card.csv#3"))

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


class StatementTests(Base):
    """Cancellations, replaced files and statements that overlap."""
    LUNCH = "2026-12-09,4821,정담한식,54000,30098811"

    def add_matched(self, ref, no="30098811", date="2026-12-09"):
        self.add(expense("EXP-20261209-01", date, 54000, "정담한식", state="matched", ref=ref,
                         extra=f'approval_no: "{no}"\n' if no else ""))

    def test_partial_cancellation_leaves_the_rest_of_the_payment(self):
        p = self.card(["2026-12-05,4821,쿠팡,540000,30010001", "2026-12-07,4821,쿠팡,-10000,30010001"])
        result = self.run_match(p)
        self.assertEqual([(r["amount"], r["refunded"]) for r in result["no_receipt"]], [(530000, 10000)])
        self.assertEqual(result["cancelled"], 1)
        for amount in (540000, 530000):   # the receipt shows what was paid, or what was left
            with self.subTest(amount=amount):
                self.add(expense("EXP-20261205-01", "2026-12-05", amount, "쿠팡"))
                self.run_match(p)
                self.assertEqual(self.state("EXP-20261205-01")[0], "matched")

    def test_partial_cancellations_that_add_up_cancel_the_payment(self):
        p = self.card(["2026-12-05,4821,쿠팡,30000,1", "2026-12-06,4821,쿠팡,-10000,1",
                       "2026-12-07,4821,쿠팡,-20000,1"])
        self.assertEqual(self.run_match(p)["no_receipt"], [])

    def test_cancelled_in_the_next_statement(self):
        dec = self.card(["2026-12-28,4821,쿠팡,540000,30010001"], name="dec.csv")
        jan = self.card(["2027-01-03,4821,쿠팡,-540000,30010001"], name="jan.csv")
        self.assertEqual(self.run_match(dec, jan)["no_receipt"], [])

    def test_an_expense_whose_payment_was_cancelled_is_named(self):
        self.card([self.LUNCH], name="dec.csv")
        self.add_matched("cards/dec.csv#2")
        jan = self.card(["2027-01-03,4821,정담한식,-54000,30098811"], name="jan.csv")
        result = self.run_match(jan)   # the bot matches only the statement it was sent
        self.assertEqual(result["cancelled_matched"], [{"id": "EXP-20261209-01", "ref": "cards/dec.csv#2"}])
        self.assertEqual(self.state("EXP-20261209-01"), ("matched", "cards/dec.csv#2"))   # a person decides

    def test_a_cancellation_with_another_number_hides_no_payment(self):
        p = self.card([self.LUNCH, "2026-12-12,4821,정담한식,-54000,999"])
        self.assertEqual(len(self.run_match(p)["no_receipt"]), 1)

    def test_replaced_file_moves_the_match_to_its_row(self):
        for no in ("30098811", ""):
            with self.subTest(approval_no=no):
                self.add_matched("cards/card.csv#2", no)
                p = self.card(["2026-12-20,4821,하늘전자,880000,30190000", self.LUNCH])
                result = self.run_match(p)
                self.assertEqual(self.state("EXP-20261209-01"), ("matched", "cards/card.csv#3"))
                self.assertEqual([r["amount"] for r in result["no_receipt"]], [880000])

    def test_a_match_a_person_made_stays_when_no_row_is_surely_right(self):
        self.add_matched("cards/card.csv#2", no="")
        p = self.card(["2026-12-20,4821,하늘전자,880000,1"])
        self.assertEqual(self.run_match(p)["changes"], [])
        self.assertEqual(self.state("EXP-20261209-01"), ("matched", "cards/card.csv#2"))

    def test_overlapping_statement_does_not_ask_again(self):
        for no in ("30098811", ""):
            with self.subTest(approval_no=no):
                row = f"2026-12-09,4821,정담한식,54000,{no}"
                a = self.card([row], name="a.csv")
                b = self.card(["2026-12-08,4821,새가게,1000,7", row], name="b.csv")
                self.add_matched("cards/a.csv#2", no)
                for files in ([a, b], [b]):   # the brief reads the folder, the bot the new file
                    self.assertEqual([r["merchant"] for r in self.run_match(*files)["no_receipt"]], ["새가게"])

    def test_overlapping_statement_does_not_ask_again_for_a_candidate(self):
        row = "2026-12-09,4821,정담한식,54000,1"
        self.card([row], name="a.csv")
        b = self.card(["2026-12-08,4821,새가게,1000,7", row], name="b.csv")
        self.add(expense("EXP-20261207-01", "2026-12-07", 54000, "다른 이름", "candidate", "cards/a.csv#2"))
        self.assertEqual([r["merchant"] for r in self.run_match(b)["no_receipt"]], ["새가게"])
        # the payment's own expense still gets the row
        self.add(expense("EXP-20261209-01", "2026-12-09", 54000, "정담한식", extra='approval_no: "1"\n'))
        self.run_match(b)
        self.assertEqual(self.state("EXP-20261209-01")[0], "matched")

    def test_recorded_approval_number_counts_without_its_statement(self):
        self.add_matched("cards/deleted.csv#2")
        self.assertEqual(self.run_match(self.card([self.LUNCH]))["no_receipt"], [])

    def test_equal_rows_in_one_file_are_two_payments(self):
        coffee = "2026-12-09,4821,카페,4500,"
        a, b = self.card([coffee, coffee], name="a.csv"), self.card([coffee, coffee], name="b.csv")
        self.assertEqual(len(self.run_match(a, b)["no_receipt"]), 2)

    def test_foreign_amounts_are_reported(self):
        p = self.card(["2026-12-09,4821,OPENAI,USD 31.20,5", "2026-12-09,4821,GITHUB,12.50,6", "합계,,,43.70,"])
        self.assertEqual([r["ref"] for r in self.run_match(p)["unread"]], ["cards/card.csv#2", "cards/card.csv#3"])


    def raw(self, text):
        p = self.dir / "cards" / "raw.csv"
        p.write_text(text, encoding="utf-8")
        return p

    def test_a_row_in_another_currency_is_never_won(self):
        for column in ("통화", "통화코드", "이용통화"):
            with self.subTest(column=column):
                rows = [f"2026.12.03,4821,가게{i},20.00,{i},{c}"
                        for i, c in enumerate(["USD", "JPY", "???", "KRW", "원화", "", "410"])]
                result = self.run_match(self.raw(HEADER.strip() + f",{column}\n" + "\n".join(rows) + "\n"))
                self.assertEqual([(r["merchant"], r["amount"], r["why"]) for r in result["unread"]],
                                 [("가게0", "20.00 (통화 칸: USD)", "currency"), ("가게1", "20.00 (통화 칸: JPY)", "currency"),
                                  ("가게2", "20.00 (통화 칸: ???)", "currency")])
                self.assertEqual([r["merchant"] for r in result["no_receipt"]], ["가게3", "가게4", "가게5", "가게6"])

    def test_every_way_a_statement_says_won(self):
        won = ["￦", "₩", "내국", "국내", "국내이용", "국내결제", "원화결제", "한화", "0", "KRW(원)"]
        rows = [f"2026.12.03,4821,가게{i},{1000 + i},{i},{c}" for i, c in enumerate(won)]
        result = self.run_match(self.raw(HEADER.strip() + ",통화\n" + "\n".join(rows) + "\n"))
        self.assertEqual((result["unread"], len(result["no_receipt"])), ([], len(won)))

    def test_a_payment_without_a_won_amount_is_reported(self):
        head = "이용일자,이용카드,가맹점명,이용금액,해외이용금액(US$),승인번호\n"
        result = self.run_match(self.raw(head + "2026.12.03,4821,새가게,12000,,111\n2026.12.04,4821,OPENAI,,20.00,222\n"
                                         "2026.12.05,4821,AWS,0,41.10,333\n2026.12.06,4821,카드 등록,0,,\n"))
        self.assertEqual([(r["ref"].split("#")[1], r["merchant"], r["amount"], r["why"]) for r in result["unread"]],
                         [("3", "OPENAI", "빈칸 (해외이용금액(US$): 20.00)", "amount"),
                          ("4", "AWS", "0 (해외이용금액(US$): 41.10)", "amount"), ("5", "카드 등록", "0", "amount")])
        self.assertEqual([r["merchant"] for r in result["no_receipt"]], ["새가게"])

    def test_foreign_amounts_come_first_among_the_unread(self):
        head = "이용일자,이용카드,가맹점명,이용금액,해외이용금액(US$),승인번호\n"
        result = self.run_match(self.raw(head + "12/05,4821,하늘전자,5000,,1\n2026.12.06,4821,자동승인,0,,2\n"
                                         "2026.12.07,4821,OPENAI,,20.00,3\n2026.12.08,4821,포인트몰,0,9.00,4\n"))
        self.assertEqual([r["merchant"] for r in result["unread"]], ["OPENAI", "포인트몰", "하늘전자", "자동승인"])

    def test_totals_headings_and_cancelled_rows_of_0_won_are_not_reported(self):
        head = "이용일자,이용카드,가맹점명,이용금액,승인번호,승인구분,취소금액\n"
        for name, rows in {
            "totals": "합계,,,0,,,\n,,소계,0,,,\n2026.12.31,4821,해외이용 소계,0,,,\n2026.12.31,,합계,,,,\n",
            "headings": "2026.12.01 ~ 2026.12.31,,이용내역,,3건,,\n2026.12.01,,해외 이용내역,,,,\n,,,,,,\n" + head,
            "totals with a count": "2026.12.31,4821,본인 일시불 합계(1건),0,,,0\n2026.12.31,4821,총 1건,0,,,0\n"
                                   "2026.12.31,4821,총 12 건 합계 (국내),0,,,0\n",
            "nothing to pay": "2026.12.02,4821,연회비 면제,0,,,\n2026.12.03,4821,포인트 사용,0,,,\n"
                              "2026.12.04,4821,할부이자,0,,,\n",
            "marked": "2026.12.03,4821,하늘전자,0,31,승인취소,\n",
            "an amount given back": "2026.12.03,4821,하늘전자,0,31,승인,900000\n",
            "its cancellation has a row": "2026.12.03,4821,하늘전자,0,31,승인,\n2026.12.04,4821,하늘전자,0,31,취소,\n",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.run_match(self.raw(head + rows))["unread"], [])

    def test_a_row_whose_date_cannot_be_read_is_reported(self):
        p = self.card(['12/05,4821,하늘전자,"200,000",1', "2026.12.06,4821,카페,5000,2", ",4821,택시,8000,3",
                       '합계,,,"213,000",', '총 3건,,합계,"213,000",', ",,,,"])
        result = self.run_match(p)
        self.assertEqual([(r["ref"], r["date"], r["merchant"], r["amount"], r["why"]) for r in result["unread"]],
                         [("cards/card.csv#2", "12/05", "하늘전자", "200,000", "date"),
                          ("cards/card.csv#4", "", "택시", "8000", "date")])
        buf = io.StringIO()
        with redirect_stdout(buf):
            match.main([str(p), "--root", str(self.root)])
        self.assertIn("- 12/05 200,000 하늘전자 (cards/card.csv#2, 날짜)", buf.getvalue())

    def test_a_cancellation_told_by_its_own_column(self):
        head = HEADER.strip() + ",승인구분\n"
        pay = "2026.12.03,4821,하늘전자,900000,31,승인\n"
        cases = {
            "both rows": (pay + "2026.12.04,4821,하늘전자,900000,31,취소\n", [], 2),
            "the payment's own row": (pay.replace("승인", "승인취소"), [], 1),
            "both marked": (pay.replace("승인", "취소") + "2026.12.04,4821,하늘전자,-900000,31,취소\n", [], 2),
            "a part": (pay + "2026.12.04,4821,하늘전자,100000,31,부분취소\n", [800000], 1),
            "not cancelled": (pay.replace("승인", "미취소"), [900000], 0),
        }
        for name, (rows, left, cancelled) in cases.items():
            with self.subTest(name):
                result = self.run_match(self.raw(head + rows))
                self.assertEqual([r["amount"] for r in result["no_receipt"]], left)
                self.assertEqual((result["cancelled"], result["cancel_unpaired"]), (cancelled, []))
        yes = self.run_match(self.raw(HEADER.strip() + ",취소여부\n2026.12.03,4821,가게,1000,1,Y\n"
                                      "2026.12.03,4821,가게,2000,2,N\n"))
        self.assertEqual([r["amount"] for r in yes["no_receipt"]], [2000])

    def test_a_partial_cancellation_never_settles_a_whole_payment(self):
        head = HEADER.strip() + ",승인상태\n"
        part = "2026.12.03,4821,하늘전자,900000,31,부분취소\n"
        cases = {   # rows -> (amounts without a receipt, rows named for a person)
            "only the payment's own row": (part, [], ["#2"]),
            "two of one amount": (part + part.replace(",31,", ",,"), [], ["#2", "#3"]),
            "the whole amount again": (part.replace("부분취소", "승인") + part, [900000], ["#3"]),
            "no approval number": (part.replace("부분취소", "승인").replace(",31,", ",,") + part, [900000], ["#3"]),
            "일부 취소": (part.replace("부분취소", "일부 취소"), [], ["#2"]),
        }
        for name, (rows, left, named) in cases.items():
            with self.subTest(name):
                result = self.run_match(p := self.raw(head + rows))
                self.assertEqual([r["amount"] for r in result["no_receipt"]], left)
                self.assertEqual([(c["ref"][-2:], c["partial"]) for c in result["cancel_unpaired"]],
                                 [(ref, True) for ref in named])
                self.assertEqual(result["cancelled"], 0)
        buf = io.StringIO()
        with redirect_stdout(buf):
            match.main([str(p), "--root", str(self.root)])
        self.assertIn("(cards/raw.csv#2): 맞는 결제 없음, 부분취소라 남은 금액 확인 필요", buf.getvalue())

    def test_a_cancellation_that_matches_no_payment_for_sure_is_named(self):
        p = self.card([self.LUNCH, "2026-12-12,4821,정담한식,-54000,999"])
        result = self.run_match(p)
        self.assertEqual((len(result["no_receipt"]), result["cancelled"]), (1, 0))
        self.assertEqual(result["cancel_unpaired"], [
            {"ref": "cards/card.csv#3", "date": "2026-12-12", "amount": 54000, "merchant": "정담한식",
             "partial": False, "payments": ["cards/card.csv#2"], "expenses": [], "may": []}])
        self.add_matched("cards/card.csv#2")
        result = self.run_match(p)
        self.assertEqual(result["cancel_unpaired"][0]["expenses"], ["EXP-20261209-01"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            match.main([str(p), "--root", str(self.root)])
        self.assertIn("- 2026-12-12 54,000원 정담한식 (cards/card.csv#3): cards/card.csv#2, EXP-20261209-01", buf.getvalue())
        self.assertNotIn("뺐습니다", buf.getvalue())


class CancelledUnmatchedTests(Base):
    """The payment and its cancellation came in the same first statement: no row is left to match the expense."""
    PAID, BACK = "2026-12-09,4821,정담한식,54000,111", "2026-12-11,4821,정담한식,-54000,111"

    def lunch(self, n, date="2026-12-09", no=None, **k):
        self.add(expense(f"EXP-20261209-0{n}", date, 54000, "정담한식", extra=f'approval_no: "{no}"\n' if no else "", **k))

    def told(self, *rows):
        result = self.run_match(self.card(rows))
        return [([i[-2:] for i in c["expenses"]], c["ref"][-2:], c["sure"]) for c in result["cancelled_unmatched"]]

    def test_the_expense_is_named_and_stays_as_it_is(self):
        for no, sure in (("111", True), (None, False)):
            for status in ("recorded", "needs_info"):
                with self.subTest(no=no, status=status):
                    self.lunch(1, no=no)
                    f = self.root / "expenses/EXP-20261209-01.md"
                    f.write_text(f.read_text(encoding="utf-8").replace("status: recorded", f"status: {status}"), encoding="utf-8")
                    before = f.read_bytes()
                    self.assertEqual(self.told(self.PAID, self.BACK), [(["01"], "#2", sure)])
                    self.assertEqual(f.read_bytes(), before)
        buf = io.StringIO()
        with redirect_stdout(buf):
            match.main([str(self.dir / "cards/card.csv"), "--root", str(self.root)])
        self.assertIn("- EXP-20261209-01 (cards/card.csv#2, 취소된 결제일 수 있음)", buf.getvalue())

    def test_an_expense_the_new_payment_explains_is_not_named(self):
        again = "2026-12-11,4821,정담한식,54000,222"
        self.lunch(1, no="111")
        self.assertEqual(self.told(self.PAID, self.BACK, again), [])     # its receipt is the only one: matched to the new one
        for first, second in (("111", "222"), (None, None)):
            with self.subTest(numbers=bool(first)):
                self.lunch(1, no=first)
                self.lunch(2, "2026-12-11", no=second)
                self.assertEqual(self.told(self.PAID, self.BACK, again), [(["01"], "#2", bool(first))])

    def test_one_of_two_like_payments_names_both_unless_a_number_tells(self):
        other = "2026-12-09,4821,정담한식,54000,222"
        for numbers, want in (((None, None), [(["01", "02"], "#2", False)]), (("222", None), [(["02"], "#2", False)]),
                              (("222", "111"), [(["02"], "#2", True)])):
            with self.subTest(numbers=numbers):
                self.lunch(1, no=numbers[0])
                self.lunch(2, no=numbers[1])
                self.assertEqual(self.told(self.PAID, other, self.BACK), want)
        self.lunch(1)
        self.lunch(2)
        self.assertEqual(self.told(self.PAID, other, self.BACK, "2026-12-11,4821,정담한식,-54000,222"),
                         [(["01"], "#2", False), (["02"], "#3", False)])   # both were cancelled

    def test_what_is_surely_another_payment_or_settled_is_not_named(self):
        cases = {"another number": dict(no="999"), "another day": dict(date="2026-12-01"),
                 "paid another way since": dict(method="personal_card"),
                 "a person said it is not this row": dict(ref="cards/card.csv#2")}
        for name, k in cases.items():
            with self.subTest(name):
                self.lunch(1, **k)
                self.assertEqual(self.told(self.PAID, self.BACK), [])
        self.lunch(1)
        self.assertEqual(self.told(self.PAID, "2026-12-11,4821,정담한식,-4000,111"), [])   # in part: matched, less that
        self.assertEqual(self.state("EXP-20261209-01")[0], "matched")

    def test_rows_the_cancel_column_marks_count_too(self):
        self.lunch(1, no="111")
        p = self.dir / "cards/m.csv"
        p.write_text("이용일자,이용카드,가맹점명,이용금액,승인번호,승인구분\n2026-12-09,4821,정담한식,54000,111,취소\n"
                     "2026-12-11,4821,정담한식,-54000,111,취소\n", encoding="utf-8")
        self.assertEqual([c["expenses"] for c in self.run_match(p)["cancelled_unmatched"]], [["EXP-20261209-01"]])

    def test_a_matched_expense_paid_another_way_since_is_settled(self):
        for method, named in (("corp_card", 1), ("personal_card", 0)):
            self.lunch(1, no="111", state="matched", ref="cards/card.csv#2", method=method)
            self.assertEqual(len(self.run_match(self.card([self.PAID, self.BACK]))["cancelled_matched"]), named)


class RefusedTests(Base):
    """`unmatched` with a match_ref: a person said the expense is not that row (the bot's [아니에요])."""
    ROW = "2026-12-09,4821,(주)에이치푸드,9000,111"

    def refuse(self, ref="cards/card.csv#2", **k):
        self.add(expense("EXP-20261209-01", "2026-12-09", 9000, k.pop("merchant", "할매국밥"), ref=ref, **k))

    def test_a_no_stays_a_no_and_the_row_has_no_receipt(self):
        self.refuse()
        again = self.card([self.ROW, "2026-12-11,4821,카페,5000,3"], name="later.csv")   # the same payment, another export
        for p in (self.card([self.ROW]), again):
            with self.subTest(p.name):
                result = self.run_match(p)
                self.assertEqual(result["changes"], [])
                self.assertIn(9000, [r["amount"] for r in result["no_receipt"]])
                self.assertEqual(self.state("EXP-20261209-01"), ("unmatched", "cards/card.csv#2"))

    def test_the_other_rows_of_that_statement_are_not_offered_one_by_one(self):
        self.refuse("cards/card.csv#3")
        p = self.card([self.ROW, "2026-12-09,4821,다른식당,9000,112"])
        self.assertEqual(self.run_match(p)["changes"], [])

    def test_a_surer_match_still_comes(self):
        cases = {"the shop, in another row": (["2026-12-09,4821,할매국밥,9000,112"], {}, "matched", "#3"),
                 "its number, read since": ([], {"extra": 'approval_no: "111"\n'}, "matched", "#2")}
        for name, (rows, k, state, ref) in cases.items():
            with self.subTest(name):
                self.refuse(**k)
                self.run_match(self.card([self.ROW, *rows]))
                self.assertEqual(self.state("EXP-20261209-01"), (state, f"cards/card.csv{ref}"))

    def test_another_statement_may_have_a_candidate(self):
        self.card([self.ROW])
        self.refuse()
        self.run_match(self.card(["2026-12-10,4821,에이치에프,9000,115"], name="later.csv"))
        self.assertEqual(self.state("EXP-20261209-01"), ("candidate", "cards/later.csv#2"))

    def test_a_refused_row_of_the_same_shop_is_not_matched_by_name(self):
        self.refuse(merchant="에이치푸드")
        self.assertEqual(self.run_match(self.card([self.ROW]))["changes"], [])


class OpenQuestionTests(Base):
    def test_a_payment_asked_about_in_another_statement_is_not_offered_to_a_second_expense(self):
        first, second = "2026-12-09,4821,(주)에이치푸드,9000,111", "2026-12-09,4821,(주)에이치푸드,9000,112"
        self.add(expense("EXP-20261209-01", "2026-12-09", 9000, "할매국밥"))
        self.run_match(self.card([first]))
        self.add(expense("EXP-20261209-02", "2026-12-09", 9000, "할매국밥"))
        result = self.run_match(self.card([first, second], name="later.csv"))
        self.assertEqual(self.state("EXP-20261209-01"), ("candidate", "cards/card.csv#2"))
        self.assertEqual(self.state("EXP-20261209-02"), ("candidate", "cards/later.csv#3"))
        self.assertEqual(result["no_receipt"], [])


class OtherNumberTests(Base):
    """Two approval numbers that differ are two payments, or one was misread from the photo: never a sure match."""
    FIRST, SECOND = "2026-12-08,4821,할매국밥,9000,41000001", "2026-12-09,4821,할매국밥,9000,41000002"

    def lunch(self, no="41000002", n=1, last4="4821", merchant="할매국밥", **k):
        text = expense(f"EXP-20261209-0{n}", "2026-12-09", 9000, merchant, **k,
                       extra=f'approval_no: "{no}"\n' if no else "")
        self.add(text if last4 else text.replace('card_last4: "4821"\n', ""))

    def test_the_lunch_of_the_day_before_is_a_question_and_its_own_line_takes_over(self):
        self.lunch()
        result = self.run_match(self.card([self.FIRST], name="a.csv"))
        self.assertEqual(self.state("EXP-20261209-01"), ("candidate", "cards/a.csv#2"))
        self.assertEqual(len(result["unasked"]), 1)
        result = self.run_match(self.card([self.FIRST, self.SECOND], name="b.csv"))   # nobody answered yet
        self.assertEqual(self.state("EXP-20261209-01"), ("matched", "cards/b.csv#3"))
        self.assertEqual([r["approval_no"] for r in result["no_receipt"]], ["41000001"])

    def test_a_number_written_another_way_is_no_other_number(self):
        for cell in ('"=""41000001"""', "'41000001", "41-000001", "4100 0001", "0041000001", "41000001.0", "41000001(신용)",
                     "4100****", "****", "-", "없음", ""):
            with self.subTest(cell):
                self.add(expense("EXP-20261207-01", "2026-12-07", 9000, "할매국밥", extra='approval_no: "41000001"\n'))
                self.run_match(self.card([f"2026-12-07,4821,할매국밥,9000,{cell}"]))
                self.assertEqual(self.state("EXP-20261207-01"), ("matched", "cards/card.csv#2"))

    def test_two_numbers_nobody_can_read_are_not_the_same_number(self):
        self.add(expense("EXP-20261201-01", "2026-12-01", 7000, "다른가게", extra='approval_no: "-"\n'))
        self.assertEqual(self.run_match(self.card(["2026-12-07,4821,할매국밥,9000,-"]))["changes"], [])

    def test_a_number_misread_by_one_digit_is_a_question(self):
        self.lunch("41000003")
        self.assertEqual(self.run_match(self.card([self.SECOND]))["no_receipt"], [])
        self.assertEqual(self.state("EXP-20261209-01"), ("candidate", "cards/card.csv#2"))

    def test_a_line_without_another_number_is_asked_about_first(self):
        self.lunch(merchant="다른이름")
        self.run_match(self.card([self.SECOND.replace("41000002", "41000009"), "2026-12-06,4821,할매국밥,9000,"]))
        self.assertEqual(self.state("EXP-20261209-01"), ("candidate", "cards/card.csv#3"))

    def test_a_match_that_is_there_stays(self):
        self.lunch(state="matched", ref="cards/card.csv#2")
        self.assertEqual(self.run_match(self.card([self.FIRST]))["changes"], [])

    def test_the_number_decides_when_the_receipt_hides_the_cards_digits(self):
        for merchant in ("할매국밥", "제이컴퍼니"):
            with self.subTest(merchant):
                self.lunch(last4="", merchant=merchant)
                self.run_match(self.card([self.SECOND.replace("41000002", "41000001"), self.SECOND]))
                self.assertEqual(self.state("EXP-20261209-01"), ("matched", "cards/card.csv#3"))

    def test_its_cancelled_payment_is_named_when_the_receipt_hides_the_cards_digits(self):
        self.lunch(last4="", merchant="제이컴퍼니")
        found = self.run_match(self.card([self.SECOND, "2026-12-10,4821,할매국밥,-9000,41000002"]))["cancelled_unmatched"]
        self.assertEqual([(c["expenses"], c["sure"]) for c in found], [(["EXP-20261209-01"], True)])


class SameNumberOtherAmountTests(Base):
    """Points or a refund: the receipt says 30,000, the card paid 27,000, and the receipt hides the card's digits."""
    ROW = "2026-12-03,4821,이마트,27000,41001000"

    def receipt(self, date="2026-12-03", merchant="이마트", no="41001000", last4="", **k):
        self.add(expense("EXP-20261203-01", date, 30000, merchant, extra=f'approval_no: "{no}"\n', **k)
                 .replace('card_last4: "4821"\n', f'card_last4: "{last4}"\n' if last4 else ""))

    def test_it_is_a_question_and_no_payment_without_a_receipt(self):
        for name, fields in {"same shop": {}, "another shop": {"merchant": "신세계"}, "a day 3 days off": {"date": "2026-12-06"}}.items():
            with self.subTest(name):
                self.receipt(**fields)
                found = self.run_match(self.card([self.ROW]))
                self.assertEqual(self.state("EXP-20261203-01"), ("candidate", "cards/card.csv#2"))
                self.assertEqual(found["no_receipt"], [])
                self.assertEqual(self.run_match(self.card([self.ROW]))["changes"], [])

    def test_the_same_card_digits_do_not_make_another_amount_right(self):
        """Points, a tip: the company paid what was charged, so the spender is asked, also when the day was misread."""
        for name, fields, rows, want in (
                ("points", {}, [self.ROW], "candidate"), ("a month off", {"date": "2026-11-03"}, [self.ROW], "candidate"),
                ("a tip", {}, [self.ROW.replace("27000", "33000")], "candidate"),
                ("gross", {}, [self.ROW.replace("27000", "30000"), "2026-12-05,4821,이마트,-5000,41001000"], "matched"),
                ("net", {}, [self.ROW.replace("27000", "35000"), "2026-12-05,4821,이마트,-5000,41001000"], "matched")):
            with self.subTest(name):
                self.receipt(last4="4821", **fields)
                found = self.run_match(self.card(rows))
                self.assertEqual(self.state("EXP-20261203-01"), (want, "cards/card.csv#2"))
                self.assertEqual(found["no_receipt"], [])
                self.assertEqual(self.run_match(self.card(rows))["changes"], [])

    def test_a_match_from_before_is_not_opened_again(self):
        self.receipt(last4="4821", state="matched", ref="cards/card.csv#2")
        for name in ("card.csv", "later.csv"):   # the same payment in a longer export
            found = self.run_match(self.card([self.ROW], name=name))
            self.assertEqual((found["changes"], found["no_receipt"]), ([], []))

    def test_a_question_is_not_asked_again_for_another_statement(self):
        for last4 in ("", "4821"):
            with self.subTest(last4=last4):
                self.receipt(last4=last4)
                self.run_match(self.card([self.ROW], name="a.csv"))
                found = self.run_match(self.card([self.ROW], name="b.csv"))
                self.assertEqual((found["changes"], found["no_receipt"]), ([], []))

    def test_the_number_and_the_card_take_over_a_guess_of_another_statement(self):
        self.receipt(last4="4821")
        self.run_match(self.card(["2026-12-05,4821,다른가게,30000,41009999"], name="a.csv"))
        self.assertEqual(self.state("EXP-20261203-01"), ("candidate", "cards/a.csv#2"))
        self.run_match(self.card([self.ROW], name="b.csv"))
        self.assertEqual(self.state("EXP-20261203-01"), ("candidate", "cards/b.csv#2"))

    def test_what_says_otherwise_is_another_payment(self):
        for name, fields in {"4 days off": {"date": "2026-12-07"}, "another card": {"last4": "1111"},
                             "another number": {"no": "41001001"}, "a masked number": {"no": "4100****"},
                             "refused": {"ref": "cards/card.csv#2"}}.items():
            with self.subTest(name):
                self.receipt(**fields)
                self.assertEqual(len(self.run_match(self.card([self.ROW]))["no_receipt"]), 1)
                self.assertEqual(self.state("EXP-20261203-01")[0], "unmatched")

    def test_its_cancelled_payment_is_named_as_a_possibility_until_a_yes(self):
        gone = "2026-12-05,4821,이마트,-27000,41001000"
        self.receipt()
        found = self.run_match(self.card([self.ROW, gone]))
        self.assertEqual([(c["expenses"], c["sure"]) for c in found["cancelled_unmatched"]], [(["EXP-20261203-01"], False)])
        self.receipt(state="matched", ref="cards/card.csv#2")
        found = self.run_match(self.card([self.ROW, gone]))
        self.assertEqual([c["id"] for c in found["cancelled_matched"]], ["EXP-20261203-01"])
        self.receipt(ref="cards/card.csv#2")   # refused
        self.assertEqual(self.run_match(self.card([self.ROW, gone]))["cancelled_unmatched"], [])

    def test_a_payment_that_fits_whole_comes_first(self):
        self.receipt()
        self.run_match(self.card([self.ROW, "2026-12-03,4821,이마트,30000,"]))
        self.assertEqual(self.state("EXP-20261203-01"), ("matched", "cards/card.csv#3"))


class PartialRefundTests(Base):
    PAID, BACK = "2026-12-07,4821,쿠팡,90000,1", "2026-12-09,4821,쿠팡,-30000,1"

    def refunded(self, *csvs):
        return [(c["id"][-2:], c["amount"], c["net"]) for c in self.run_match(*csvs)["refunded_matched"]]

    def test_named_until_the_amount_is_what_is_left(self):
        first, later = self.card([self.PAID], name="a.csv"), self.card([self.BACK], name="b.csv")
        for amount, want in ((90000, [("01", 90000, 60000)]), (60000, [])):
            with self.subTest(amount):
                self.add(expense("EXP-20261207-01", "2026-12-07", amount, "쿠팡", extra='approval_no: "1"\n'))
                self.run_match(first)
                self.assertEqual(self.refunded(later), want)
                self.assertEqual(self.refunded(first, later), want)

    def test_the_command_prints_it(self):
        self.add(expense("EXP-20261207-01", "2026-12-07", 90000, "쿠팡", extra='approval_no: "1"\n'))
        buf = io.StringIO()
        with redirect_stdout(buf):
            match.main([str(self.card([self.PAID, self.BACK])), "--root", str(self.root)])
        self.assertIn("- EXP-20261207-01 90,000원 -> 60,000원 (cards/card.csv#2, 30,000원 취소됨)", buf.getvalue())


    def test_a_refund_in_a_statement_no_expense_names_counts(self):
        """The amount was corrected after the first refund; then a second one, each in an export of its own."""
        self.add(expense("EXP-20261207-01", "2026-12-07", 90000, "쿠팡", extra='approval_no: "1"\n'))
        paid = self.card([self.PAID], name="a.csv")
        self.run_match(paid)
        self.run_match(self.card([self.BACK], name="b.csv"))
        self.add(expense("EXP-20261207-01", "2026-12-07", 60000, "쿠팡", state="matched", ref="cards/a.csv#2",
                         extra='approval_no: "1"\n'))
        again = self.run_match(self.card(["2026-12-06,4821,문구나라,5000,7", self.PAID], name="again.csv"))
        self.assertEqual([r["amount"] for r in again["no_receipt"]], [5000])
        self.assertEqual(again["refunded_matched"], [])
        second = self.card(["2026-12-12,4821,쿠팡,-10000,1"], name="c.csv")
        self.assertEqual(self.refunded(second), [("01", 60000, 50000)])

    def test_a_statement_no_expense_names_gives_only_its_cancellations(self):
        """Its own payment takes its cancellation, and its payments are nobody's here."""
        self.card(["2026-12-08,4821,할매국밥,9000,", "2026-12-09,4821,할매국밥,-9000,", "2026-12-08,4821,문구나라,5000,"],
                  name="other.csv")
        self.add(expense("EXP-20261207-01", "2026-12-07", 9000, "할매국밥"))
        self.add(expense("EXP-20261208-01", "2026-12-08", 5000, "문구나라"))
        result = self.run_match(self.card(["2026-12-07,4821,할매국밥,9000,"]))
        self.assertEqual((result["cancelled_matched"], result["cancelled_unmatched"]), ([], []))
        self.assertEqual([self.state(i) for i in ("EXP-20261207-01", "EXP-20261208-01")],
                         [("matched", "cards/card.csv#2"), ("unmatched", "")])

    def test_a_cancellation_finds_its_payment_there(self):
        self.card(["2026-12-07,4821,할매국밥,9000,1"], name="other.csv")
        self.add(expense("EXP-20261207-01", "2026-12-07", 9000, "할매국밥", extra='approval_no: "1"\n'))
        result = self.run_match(self.card(["2026-12-09,4821,할매국밥,-9000,1"]))
        self.assertEqual([(c["expenses"], c["sure"]) for c in result["cancelled_unmatched"]], [(["EXP-20261207-01"], True)])


class NoNumberCancellationTests(Base):
    def test_which_of_like_payments_it_was_is_a_possibility(self):
        for d in ("07", "08", "10"):
            self.add(expense(f"EXP-202612{d}-01", f"2026-12-{d}", 9000, "할매국밥"))
        rows = [f"2026-12-{d},4821,할매국밥,9000,{n}" for d, n in (("07", 1), ("08", 2), ("10", 3))]
        back = "2026-12-09,4821,할매국밥,-9000,"
        self.run_match(self.card(rows))
        for more, want in (([], [(["EXP-20261207-01", "EXP-20261208-01"], False)]), ([back], [])):
            with self.subTest(both=bool(more)):
                result = self.run_match(self.card([*rows, back, *more]))
                self.assertEqual([(c["expenses"], c["sure"]) for c in result["cancelled_unmatched"]], want)
                self.assertEqual([c["id"] for c in result["cancelled_matched"]],
                                 ["EXP-20261207-01", "EXP-20261208-01"] if more else [])   # both gone: no doubt
        for gone in ("EXP-20261207-01", "EXP-20261208-01"):   # whichever a person deletes, that settles it
            with self.subTest(deleted=gone):
                f = self.root / "expenses" / f"{gone}.md"
                text = f.read_text(encoding="utf-8")
                f.unlink()
                result = self.run_match(self.card([*rows, back]))
                self.assertEqual([result[k] for k in ("cancelled_matched", "cancelled_unmatched", "no_receipt")], [[], [], []])
                f.write_text(text, encoding="utf-8")

    def test_the_last_payment_before_it_is_the_cancelled_one(self):
        rows = ["2026-12-07,4821,할매국밥,9000,", "2026-12-09,4821,할매국밥,9000,", "2026-12-09,4821,할매국밥,-9000,",
                "2026-12-10,4821,할매국밥,9000,"]
        for order in (rows, rows[::-1]):
            with self.subTest(order[0]):
                left = self.run_match(self.card(order))["no_receipt"]
                self.assertEqual(sorted(r["date"] for r in left), ["2026-12-07", "2026-12-10"])


class TwoLayoutTests(Base):
    """One month told twice: the approval list (numbers), and the bill (none)."""
    LIST = ["2026-12-03,4821,이마트 성수점,33000,41000001", "2026-12-04,4821,할매국밥,9000,41000002"]

    def bill(self, rows, name="bill.csv", head="이용일자,이용카드,가맹점명,이용금액"):
        p = self.dir / "cards" / name
        p.write_text(head + "\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
        return p

    def left(self, *csvs):
        return [(r["ref"], r.get("maybe", [])) for r in self.run_match(*csvs)["no_receipt"]]

    def matched(self, n, ref, date="2026-12-03", amount=33000, merchant="이마트 성수점", no=None):
        self.add(expense(f"EXP-20261203-0{n}", date, amount, merchant, state="matched", ref=ref,
                         extra=f'approval_no: "{no}"\n' if no else ""))

    def test_a_payment_with_and_without_its_number_is_one(self):
        numbered = self.card(self.LIST, name="list.csv")
        bill = self.bill(["2026.12.03,****4821,이마트,33000", "2026.12.04,****4821,할매국밥,9000"])
        for first, second in ((numbered, bill), (bill, numbered)):
            with self.subTest(first=first.name):
                self.matched(1, f"cards/{first.name}#2")   # as its draft says, without the number
                self.matched(2, f"cards/{first.name}#3", "2026-12-04", 9000, "할매국밥")
                self.assertEqual(self.left(second), [])

    def test_a_number_that_comes_a_week_later(self):
        for early in ("", "-", "4100****"):
            with self.subTest(early):
                self.card([f"2026-12-03,4821,이마트 성수점,33000,{early}"], name="a.csv")
                self.matched(1, "cards/a.csv#2")
                self.assertEqual(self.left(self.card(self.LIST[:1], name="b.csv")), [])

    def test_two_rows_of_one_file_stay_two_payments(self):
        coffee = "2026-12-09,4821,카페,4500,"
        a, b = self.card([coffee + "1", coffee + "2"], name="a.csv"), self.card([coffee] * 2, name="b.csv")
        c = self.card([coffee] * 3, name="c.csv")
        for files, want in (((a, b), 2), ((b, a), 2), ((a, b, c), 3), ((c, a, b), 3)):
            with self.subTest([f.name for f in files]):
                self.assertEqual(len(self.left(*files)), want)

    def test_what_says_otherwise_is_another_payment(self):
        a = self.card(["2026-12-03,4821,카페,4500,4100****"], name="a.csv")
        for row in ("2026-12-03,1111,카페,4500,", "2026-12-03,4821,카페,4600,", "2026-12-03,4821,카페,4500,42000001"):
            with self.subTest(row):
                self.assertEqual(len(self.left(a, self.card([row], name="b.csv"))), 2)

    def test_the_number_an_expense_has_tells_like_rows_apart(self):
        """Matched to the first coffee of the bill, over the number on its receipt: the list's second one is its own."""
        coffee = "2026-12-09,4821,카페,4500,"
        self.bill(["2026.12.09,4821,카페,4500"] * 2)
        self.add(expense("EXP-20261209-01", "2026-12-09", 4500, "카페", state="matched", ref="cards/bill.csv#2",
                         extra='approval_no: "2"\n'))
        self.assertEqual([r["approval_no"] for r in self.run_match(
            self.card([coffee + "1", coffee + "2"], name="a.csv"))["no_receipt"]], ["1"])

    def test_a_match_moves_to_the_row_with_its_number(self):
        """Two equal days: the bill could not tell which. The payment without a receipt must not be lost."""
        self.bill(["2026.12.03,4821,이마트,33000"])
        self.matched(1, "cards/bill.csv#2", date="2026-12-04", no="2")
        a = self.card(["2026-12-03,4821,이마트,33000,1", "2026-12-04,4821,이마트,33000,2"], name="a.csv")
        self.assertEqual([r["approval_no"] for r in self.run_match(a)["no_receipt"]], ["1"])
        self.assertEqual(self.state("EXP-20261203-01"), ("matched", "cards/a.csv#3"))

    def test_another_name_or_a_later_day_is_told_as_a_possibility(self):
        self.card(self.LIST[:1], name="list.csv")
        self.matched(1, "cards/list.csv#2")
        for row, maybe in (("2026.12.03,4821,에스에스지,33000", True), ("2026.12.07,4821,이마트,33000", True),
                           ("2026.12.02,4821,이마트,33000", False), ("2026.12.20,4821,이마트,33000", False),
                           ("2026.12.07,1111,이마트,33000", False)):
            with self.subTest(row):
                self.assertEqual(self.left(self.bill([row])), [("cards/bill.csv#2", ["EXP-20261203-01"] if maybe else [])])
        # the bill has that payment too: the other row is another one
        self.assertEqual(self.left(self.bill(["2026.12.03,4821,이마트,33000", "2026.12.05,4821,이마트,33000"])),
                         [("cards/bill.csv#3", [])])
        buf = io.StringIO()
        with redirect_stdout(buf):
            match.main([str(self.bill(["2026.12.07,4821,이마트,33000"])), "--root", str(self.root)])
        self.assertIn("(cards/bill.csv#2, EXP-20261203-01의 결제와 같은 것일 수 있음)", buf.getvalue())

    def test_no_numbers_anywhere_and_another_day_is_no_question(self):
        self.bill(["2026.12.03,4821,할매국밥,9000"], name="a.csv")
        self.matched(1, "cards/a.csv#2", amount=9000, merchant="할매국밥")
        self.assertEqual(self.left(self.bill(["2026.12.04,4821,할매국밥,9000"])), [("cards/bill.csv#2", [])])

    def test_a_lower_amount_under_the_same_number_is_told(self):
        self.card(self.LIST[:1], name="list.csv")
        self.matched(1, "cards/list.csv#2", no="41000001")
        less = self.card(["2026-12-05,4821,이마트,23000,41000001"], name="bill.csv")
        want = {"id": "EXP-20261203-01", "ref": "cards/bill.csv#2", "amount": 33000, "refunded": 10000, "net": 23000}
        self.assertEqual(self.run_match(less)["refunded_matched"], [want])
        # with the refund's own row it is one refund, not two
        back = self.card([*self.LIST[:1], "2026-12-05,4821,이마트 성수점,-10000,41000001"], name="list.csv")
        for files in ((less, back), (back, less)):
            self.assertEqual([c["net"] for c in self.run_match(*files)["refunded_matched"]], [23000])
        self.matched(1, "cards/list.csv#2", no="41000001", amount=23000)
        self.assertEqual(self.run_match(less, back)["refunded_matched"], [])

    def test_a_corrected_amount_does_not_bring_the_payment_again(self):
        self.bill(["2026.12.03,4821,이마트,33000"], name="a.csv")
        self.matched(1, "cards/a.csv#2", amount=30000, merchant="이마트")
        longer = self.bill(["2026.12.03,4821,이마트,33000", "2026.12.04,4821,택시,8000"])
        self.assertEqual(self.left(longer), [("cards/bill.csv#3", [])])

    def test_a_partial_refund_without_numbers_names_the_expense(self):
        self.matched(1, "cards/bill.csv#2")
        result = self.run_match(self.bill(["2026.12.03,4821,이마트 성수점,33000", "2026.12.09,4821,이마트 성수점,-10000"]))
        self.assertEqual([(c["payments"], c["expenses"]) for c in result["cancel_unpaired"]],
                         [(["cards/bill.csv#2"], ["EXP-20261203-01"])])


class OwnRowMarkedTests(Base):
    """Without numbers, a row the column marks 취소 is the cancelled payment's own row, not another one's cancellation."""
    HEAD = "이용일자,카드번호,가맹점명,이용금액,승인상태\n"

    def marked(self, *rows, name="m.csv"):
        p = self.dir / "cards" / name
        p.write_text(self.HEAD + "".join(r + "\n" for r in rows), encoding="utf-8")
        return p

    def test_a_like_payment_stands(self):
        for day in ("20261203", "20261204"):
            with self.subTest(day):
                result = self.run_match(self.marked(f"{day},4821,커피볶는집,9000,정상", "20261204,4821,커피볶는집,9000,취소"))
                self.assertEqual([r["ref"] for r in result["no_receipt"]], ["cards/m.csv#2"])
                self.assertEqual([(c["ref"], c["payments"]) for c in result["cancel_unpaired"]],
                                 [("cards/m.csv#3", ["cards/m.csv#2"])])

    def test_two_marked_rows_do_not_settle_each_other_while_a_payment_stands(self):
        pay, back = "20261203,4821,코레일,59800,승인", "20261205,4821,코레일,59800,취소"
        result = self.run_match(self.marked(pay, pay, back, back))
        self.assertEqual((len(result["no_receipt"]), result["cancelled"]), (2, 0))
        self.assertEqual([c["ref"] for c in result["cancel_unpaired"]], ["cards/m.csv#4", "cards/m.csv#5"])

    def test_the_expense_a_marked_row_may_cancel_until_a_person_settles_it(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.dir), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True,
                           capture_output=True)
        git("init", "-q")
        p = self.marked("20261203,4821,코레일,59800,승인", "20261205,4821,코레일,59800,취소")
        self.assertEqual(self.run_match(p)["cancel_unpaired"][0]["may"], [])   # not drafted yet
        self.assertEqual(len(self.run_match(p)["no_receipt"]), 1)
        paid = expense("EXP-20261203-01", "2026-12-03", 59800, "코레일", state="matched", ref="cards/m.csv#2")
        f = self.add(paid)
        git("add", "-A")
        git("commit", "-qm", "x", "--no-verify")
        self.assertEqual(self.run_match(p)["cancel_unpaired"][0]["may"], ["EXP-20261203-01"])
        self.add(paid.replace("corp_card", "personal_card"))   # paid another way since
        self.assertEqual([self.run_match(p)[k] for k in ("cancel_unpaired", "no_receipt", "unasked")], [[], [], []])
        f.unlink()
        git("commit", "-qam", "y", "--no-verify")
        self.assertEqual([self.run_match(p)[k] for k in ("cancel_unpaired", "no_receipt", "unasked")], [[], [], []])

    def test_a_later_export_marks_the_payment_of_an_earlier_one(self):
        first = self.marked("20261204,4821,커피볶는집,9000,정상", name="a.csv")
        later = self.marked("20261203,4821,커피볶는집,9000,정상", "20261204,4821,커피볶는집,9000,취소")
        self.add(expense("EXP-20261204-01", "2026-12-04", 9000, "커피볶는집", state="matched", ref="cards/a.csv#2"))
        for files in ((later,), (first, later), (later, first)):
            with self.subTest([f.name for f in files]):
                result = self.run_match(*files)
                self.assertEqual([c["id"] for c in result["cancelled_matched"]], ["EXP-20261204-01"])
                self.assertEqual([r["date"] for r in result["no_receipt"]], ["2026-12-03"])

    def test_the_bills_row_of_that_cancellation_takes_no_other_payment(self):
        p = self.dir / "cards/n.csv"
        p.write_text(HEADER.strip() + ",승인상태\n2026.12.04,4821,카페,9000,7,취소\n2026.12.06,4821,카페,9000,8,정상\n", encoding="utf-8")
        early = self.card(["2026-12-04,4821,카페,9000,7"], name="early.csv")
        bill = self.card(["2026-12-04,4821,카페,9000,", "2026-12-06,4821,카페,9000,", "2026-12-07,4821,카페,-9000,"], name="bill.csv")
        for files in ((early, bill, p), (p, bill, early), (bill, p, early)):
            with self.subTest([f.name for f in files]):
                result = self.run_match(*files)
                self.assertEqual(([r["date"] for r in result["no_receipt"]], result["cancel_unpaired"]), (["2026-12-06"], []))

    def test_the_expense_of_the_marked_payment_is_named(self):
        p = self.dir / "cards/n.csv"
        p.write_text(HEADER.strip() + ",승인상태\n2026.12.04,4821,제이컴퍼니,9000,7,취소\n", encoding="utf-8")
        self.add(expense("EXP-20261204-01", "2026-12-04", 9000, "커피볶는집", extra='approval_no: "7"\n'))
        result = self.run_match(p)
        self.assertEqual([(c["expenses"], c["sure"]) for c in result["cancelled_unmatched"]], [(["EXP-20261204-01"], True)])
        self.assertEqual(result["cancel_unpaired"], [])
        bill = self.card(["2026-12-04,4821,제이컴퍼니,9000,", "2026-12-06,4821,제이컴퍼니,-9000,"], name="bill.csv")
        self.assertEqual([c["sure"] for c in self.run_match(p, bill)["cancelled_unmatched"]], [True])

    def test_a_cancellation_another_file_tells_with_its_own_row(self):
        pay = self.card(["2026-12-03,4821,커피볶는집,9000,1", "2026-12-05,4821,커피볶는집,-9000,1"], name="a.csv")
        result = self.run_match(self.marked("20261203,4821,커피볶는집,9000,취소"), pay)
        self.assertEqual((result["no_receipt"], result["cancel_unpaired"]), ([], []))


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

    def test_a_byte_order_mark_does_not_stop_the_others(self):
        p = self.add(expense("EXP-20261209-01", "2026-12-09", 54000, "정담한식"))
        p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
        self.add(expense("EXP-20261209-02", "2026-12-09", 4500, "카페"))
        self.run_match(self.card(["2026-12-09,4821,정담한식,54000,1", "2026-12-09,4821,카페,4500,2"]))
        self.assertEqual([self.state(f"EXP-20261209-0{i}")[0] for i in (1, 2)], ["matched", "matched"])

    def test_cli_text_lists_rows_without_receipt(self):
        csv = self.card(["2026-12-03,4821,AI업무도구,120000,1"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            match.main([str(csv), "--root", str(self.root)])
        self.assertIn("영수증 없는 카드 내역 (1)", buf.getvalue())
        self.assertIn("120,000원 AI업무도구 (cards/card.csv#2)", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
