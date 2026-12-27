"""Tests for scripts/spend.py (approved / spent / remaining) and how the morning brief shows it."""
import datetime as dt
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import report  # noqa: E402
import spend  # noqa: E402

APR = {"type": "approval", "id": "APR-0001", "title": "모니터", "owner": "@jun", "approver": "@minji",
       "status": "purchased", "amount": 640000, "date": "2026-12-01", "decided_at": "2026-12-01 10:00",
       "expenses": ["EXP-20261202-01"]}


def exp(i, amount, status="recorded", approval=None, date="2026-12-02"):
    x = {"type": "expense", "id": f"EXP-{date.replace('-', '')}-{i:02d}", "amount": amount, "status": status,
         "date": date, "owner": "@jun"}
    if approval:
        x["approval"] = approval
    return x


def doc(data):
    return {"path": Path(f"{data['id']}.md"), "data": data, "body": ""}


class MoneyTests(unittest.TestCase):
    def test_won_in_man(self):
        cases = {640000: "64만", 420000: "42만", 412500: "41.3만", 15000000: "1,500만", 8900: "8,900원",
                 0: "0", -60000: "-6만", None: "미상", "64만": "미상"}
        for n, text in cases.items():
            with self.subTest(n=n):
                self.assertEqual(spend.man(n), text)

    def test_either_side_links_and_each_expense_counts_once(self):
        both = exp(1, 300000, approval="APR-0001")                      # named on both sides
        own_side = exp(2, 120000, status="needs_info", approval="APR-0001", date="2026-12-05")
        unrelated = exp(3, 50000)
        m = spend.table([APR, both, own_side, unrelated])["APR-0001"]
        self.assertEqual((m["approved"], m["spent"], m["recorded"], m["pending"], m["remaining"]),
                         (640000, 420000, 300000, 120000, 220000))
        self.assertEqual(m["expenses"], ["EXP-20261202-01", "EXP-20261205-02"])
        self.assertEqual(m["last_spent"], "2026-12-05")
        self.assertFalse(m["over"])
        self.assertEqual(spend.line(m), "승인 64만 / 집행 42만 / 잔액 22만 (확인 전 12만 포함)")

    def test_approved_amount_wins_and_over_budget_is_past_110_percent(self):
        apr = {**APR, "approved_amount": 600000, "expenses": []}
        m = spend.table([apr, exp(1, 660000, approval="APR-0001")])["APR-0001"]
        self.assertEqual((m["approved"], m["remaining"], m["over"]), (600000, -60000, False))   # exactly 110%
        m = spend.table([apr, exp(1, 660001, approval="APR-0001")])["APR-0001"]
        self.assertTrue(m["over"])
        self.assertEqual(spend.line(m), "승인 60만 / 집행 66만 / 초과 6만")

    def test_a_closed_approval_keeps_its_approved_money(self):
        apr = {**APR, "status": "closed", "approved_amount": 600000, "expenses": []}
        m = spend.table([apr, exp(1, 700000, approval="APR-0001")])["APR-0001"]
        self.assertEqual((spend.line(m), m["over"]), ("승인 60만 / 집행 70만 / 초과 10만", True))

    def test_zero_approved_by_hand_is_zero(self):
        m = spend.table([{**APR, "approved_amount": 0, "expenses": []}])["APR-0001"]
        self.assertEqual(m["approved"], 0)

    def test_a_link_that_is_not_an_id_stops_nobody(self):
        docs = [{**APR, "expenses": [["x"], "EXP-20261202-01"]}, {**exp(1, 1000), "approval": []},
                {**exp(2, 1000), "approval": ["APR-0001"]}]
        self.assertEqual(spend.table(docs)["APR-0001"]["spent"], 1000)

    def test_amounts_that_are_not_whole_won_are_left_out(self):
        m = spend.table([{**APR, "amount": "64만"}, exp(1, "1,000원", approval="APR-0001")])["APR-0001"]
        self.assertEqual((m["approved"], m["spent"], m["remaining"], m["over"]), (None, 0, None, False))
        self.assertEqual(spend.line(m), "승인 미상 / 집행 0 / 잔액 미상")


class BriefTests(unittest.TestCase):
    def run_brief(self, docs, today, owner=None):
        return report.build([doc(d) for d in docs], today, 7, owner)

    def test_an_approval_nobody_decided_has_no_approved_money(self):
        for status in ("requested", "rejected", "cancelled"):
            m = spend.table([{**APR, "status": status}, exp(1, 120000, approval="APR-0001")])["APR-0001"]
            self.assertEqual((m["approved"], m["remaining"], m["over"]), (None, None, False), status)
            word = {"requested": "승인 전", "rejected": "반려됨", "cancelled": "취소됨"}[status]
            self.assertEqual(spend.line(m), f"{word} (요청 64만) / 집행 12만", status)

    def test_open_spending_shows_for_a_week_after_the_last_activity(self):
        docs = [APR, exp(1, 420000, date="2026-12-02")]
        rep = self.run_brief(docs, dt.date(2026, 12, 9))
        self.assertEqual([x["line"] for x in rep["approvals_open"]], ["승인 64만 / 집행 42만 / 잔액 22만"])
        self.assertIn("- @jun APR-0001 모니터: 승인 64만 / 집행 42만 / 잔액 22만",
                      report.to_markdown(rep, dt.date(2026, 12, 9), None))
        self.assertEqual(self.run_brief(docs, dt.date(2026, 12, 10))["approvals_open"], [])      # 8 days on
        later = docs + [exp(2, 100000, approval="APR-0001", date="2026-12-08")]
        self.assertEqual(len(self.run_brief(later, dt.date(2026, 12, 14))["approvals_open"]), 1)  # a new receipt

    def test_open_spending_is_the_requesters(self):
        docs = [APR, exp(1, 420000)]
        today = dt.date(2026, 12, 3)
        self.assertEqual(len(self.run_brief(docs, today, owner="@jun")["approvals_open"]), 1)
        self.assertEqual(self.run_brief(docs, today, owner="@minji")["approvals_open"], [])

    def test_fully_spent_or_undecided_is_not_open(self):
        today = dt.date(2026, 12, 3)
        self.assertEqual(self.run_brief([APR, exp(1, 640000)], today)["approvals_open"], [])
        self.assertEqual(self.run_brief([{**APR, "status": "requested"}], today)["approvals_open"], [])

    def test_over_budget_moves_to_reapproval_with_the_same_numbers(self):
        rep = self.run_brief([APR, exp(1, 720000)], dt.date(2026, 12, 3))
        self.assertEqual(rep["approvals_open"], [])
        over = rep["approvals_over"]
        self.assertEqual([(x["doc"], x["spent"], x["approved_amount"]) for x in over], [("APR-0001", 720000, 640000)])
        self.assertEqual(report.LINES["approvals_over"](over[0]),
                         "- @minji APR-0001 모니터: 승인 64만 / 집행 72만 / 초과 8만")


class CommandLineTests(unittest.TestCase):
    def test_examples(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(spend.main(["--root", str(ROOT / "examples" / "records")]), 0)
        self.assertEqual(out.getvalue(), "APR-0001 (purchased): 승인 378만 / 집행 378만 / 잔액 0\n")
        out = io.StringIO()
        with redirect_stdout(out):
            spend.main(["--root", str(ROOT / "examples" / "records"), "--json", "APR-0002"])
        asked = json.loads(out.getvalue())["APR-0002"]   # requested: the money is asked for, not approved
        self.assertEqual((asked["requested"], asked["approved"], asked["remaining"]), (1100000, None, None))


if __name__ == "__main__":
    unittest.main()
