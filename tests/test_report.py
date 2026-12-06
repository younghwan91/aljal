"""Tests for scripts/report.py, using the shipped examples as fixtures."""
import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import report  # noqa: E402

DOCS = report.load(ROOT / "examples" / "records")
MONDAY = dt.date(2026, 12, 14)
TUESDAY = dt.date(2026, 12, 15)


def run(today=MONDAY, owner=None, weekly=False):
    return report.build(DOCS, today, 7, owner, weekly)


class ReportTests(unittest.TestCase):
    def test_overdue_and_upcoming_split_on_today(self):
        rep = run()
        self.assertTrue(rep["overdue"])
        self.assertTrue(all(x["due"] < "2026-12-14" for x in rep["overdue"]))
        self.assertTrue(all("2026-12-14" <= x["due"] <= "2026-12-21" for x in rep["upcoming"]))

    def test_unreviewed_agent_drafts_listed(self):
        ids = {x["doc"] for x in run()["review"]}
        self.assertIn("DEC-0003", ids)
        self.assertNotIn("DEC-0001", ids)  # agent-written but reviewed and accepted

    def test_single_admin_only_on_monday_or_weekly(self):
        self.assertTrue(run(MONDAY)["single_admin"])
        self.assertFalse(run(TUESDAY)["single_admin"])
        self.assertTrue(run(TUESDAY, weekly=True)["single_admin"])

    def test_renewal_cell_with_note_is_parsed(self):
        rep = run(dt.date(2027, 1, 20))
        self.assertIn("1Password", {x["service"] for x in rep["renewals"]})

    def test_saas_rows_are_read_by_header_name(self):
        # a company copy with columns in another order still parses
        body = ("## 목록\n\n| 서비스 | 관리자 | 용도 | 로그인 방식 | 결제수단 | 월 비용 | 갱신일 | 사용자 |\n"
                "|---|---|---|---|---|---|---|---|\n"
                "| Figma | @jun | 디자인 | Google SSO | 법인카드 4821 | 약 20,000원 | 2026-12-20 | @jun |\n")
        doc = {"path": Path("x.md"), "data": {"type": "saas-inventory", "id": "INV-SAAS"}, "body": body}
        rep = report.build([doc], MONDAY, 7, None)
        self.assertEqual(rep["renewals"], [{"service": "Figma", "renews": "2026-12-20", "admin": "@jun",
                                            "monthly": "약 20,000원"}])
        self.assertEqual(rep["single_admin"], [{"service": "Figma", "admin": "@jun"}])

    def test_shipped_saas_register_parses(self):
        rep = run(dt.date(2026, 12, 7), weekly=True)
        self.assertIn("Slack", {x["service"] for x in rep["single_admin"]})
        renewals = run(dt.date(2027, 3, 1))["renewals"]
        self.assertIn({"service": "Slack", "renews": "2027-03-15", "admin": "@seoyeon",
                       "monthly": "약 40,000원 (4명)"}, renewals)
        self.assertTrue(all(x["admin"].startswith("@") for x in rep["single_admin"]))

    def test_slack_format_has_no_headings(self):
        text = report.to_slack(report.to_markdown(run(), MONDAY, None))
        self.assertFalse(any(line.startswith("#") for line in text.split("\n")))
        self.assertIn("*운영 현황 2026-12-14*", text)

    def test_markdown_when_nothing_to_do(self):
        empty = {k: [] for k in report.TITLES}
        self.assertIn("챙길 것이 없습니다", report.to_markdown(empty, MONDAY, None))


if __name__ == "__main__":
    unittest.main()
