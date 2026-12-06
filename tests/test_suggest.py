"""Tests for scripts/suggest.py (prefill from confirmed expenses at the same merchant)."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import suggest  # noqa: E402

EXPENSE = """---
type: expense
id: {id}
title: "{merchant} · 지출"
date: {date}
owner: "{owner}"
status: {status}
created_by: agent
reviewed_by: "{reviewer}"
amount: 12000
merchant: "{merchant}"
{extra}payment_method: {method}
card_last4: "{card}"
evidence: card_slip
category: {category}
{attendees}match_state: unmatched
match_ref: ""
---

# {merchant} · 지출

## 용도

<!-- 한 줄 -->
{purpose}
둘째 줄
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "records"
        (self.root / "expenses").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, id_, date, merchant, category="회의비", owner="@jun", status="recorded", method="corp_card",
            card="4821", attendees=None, purpose="주간 회의 커피", extra=""):
        att = f"attendees: [{', '.join(json.dumps(a) for a in attendees)}]\n" if attendees else ""
        text = EXPENSE.format(id=id_, date=date, merchant=merchant, owner=owner, status=status,
                              reviewer=owner if status == "recorded" else "", method=method, card=card,
                              category=category, attendees=att, purpose=purpose, extra=extra)
        (self.root / "expenses" / f"{id_}.md").write_text(text, encoding="utf-8")

    def suggest(self, *args, **kw):
        return suggest.suggest(suggest.load_recorded(self.root), *args, **kw)


class SuggestTests(Base):
    def test_newest_confirmed_expense_wins_and_counts_back_it(self):
        self.add("EXP-20261201-01", "2026-12-01", "카페 오후 역삼점", category="복리후생비", purpose="팀 간식")
        self.add("EXP-20261203-01", "2026-12-03", "카페 오후 역삼점", attendees=["@jun", "@minji"])
        self.add("EXP-20261205-01", "2026-12-05", "카페 오후 역삼점", attendees=["@minji", "@jun"])
        s = self.suggest("카페 오후 역삼점")
        self.assertEqual((s["precedents"], s["latest"], s["date"]), (3, "EXP-20261205-01", "2026-12-05"))
        self.assertEqual(s["category"], {"value": "회의비", "count": 2, "of": 3})
        # the same people in another order are the same attendees
        self.assertEqual(s["attendees"], {"value": ["@minji", "@jun"], "count": 2, "of": 3})
        self.assertEqual(s["purpose"], {"value": "주간 회의 커피", "count": 2, "of": 3})   # first line only

    def test_a_correction_is_used_next_time(self):
        self.add("EXP-20261201-01", "2026-12-01", "정담 한식", category="복리후생비")
        self.add("EXP-20261208-01", "2026-12-08", "정담 한식", category="기업업무추진비",
                 purpose="한빛정밀 미팅 뒤 점심 (박상훈 팀장)")
        s = self.suggest("정담 한식")
        self.assertEqual(s["category"]["value"], "기업업무추진비")
        self.assertEqual(s["purpose"]["value"], "한빛정밀 미팅 뒤 점심 (박상훈 팀장)")

    def test_drafts_never_count(self):
        self.add("EXP-20261209-01", "2026-12-09", "카페 오후", status="needs_info")
        s = self.suggest("카페 오후", card="4821")
        self.assertEqual((s["precedents"], s["category"], s["payment_method"]), (0, None, None))

    def test_owner_scope(self):
        self.add("EXP-20261201-01", "2026-12-01", "카페 오후", owner="@minji", category="복리후생비")
        self.add("EXP-20261202-01", "2026-12-02", "카페 오후", owner="@jun")
        self.assertEqual(self.suggest("카페 오후", owner="@minji")["category"]["value"], "복리후생비")
        self.assertEqual(self.suggest("카페 오후", owner="@jun")["category"]["value"], "회의비")
        self.assertEqual(self.suggest("카페 오후", owner="@seoyeon")["precedents"], 0)
        self.assertEqual(self.suggest("카페 오후")["precedents"], 2)

    def test_same_merchant_rules(self):
        self.assertTrue(suggest.same_merchant("정담 한식", "정담한식"))
        self.assertTrue(suggest.same_merchant("(주)하늘전자", "하늘전자"))
        self.assertTrue(suggest.same_merchant("하늘전자", "하늘전자 용산점"))        # a statement cuts names short
        self.assertFalse(suggest.same_merchant("카페", "카페 오후 역삼점"))          # too short to count inside
        self.assertFalse(suggest.same_merchant("스타벅스 강남점", "스타벅스 역삼점"))
        self.assertFalse(suggest.same_merchant("", "카페"))

    def test_business_number_finds_a_renamed_shop(self):
        self.add("EXP-20261201-01", "2026-12-01", "구 상호", extra='merchant_biz_no: "123-45-67890"\n')
        self.assertEqual(self.suggest("새 상호")["precedents"], 0)
        self.assertEqual(self.suggest("새 상호", biz_no="123-45-67890")["latest"], "EXP-20261201-01")

    def test_payment_method_by_card_across_merchants(self):
        self.add("EXP-20261201-01", "2026-12-01", "문구점", method="personal_card", card="1111", category="소모품비")
        self.add("EXP-20261202-01", "2026-12-02", "택시", method="corp_card", card="4821", category="여비교통비")
        s = self.suggest("처음 가는 가게", card="4821")
        self.assertEqual(s["precedents"], 0)
        self.assertEqual(s["payment_method"], {"value": "corp_card", "count": 1, "of": 1, "card_last4": "4821",
                                               "latest": "EXP-20261202-01"})
        self.assertEqual(self.suggest(card="1111")["payment_method"]["value"], "personal_card")
        self.assertIsNone(self.suggest(card="9999")["payment_method"])

    def test_card_owner(self):
        self.add("EXP-20261201-01", "2026-12-01", "택시", card="4821", owner="@jun")
        self.add("EXP-20261202-01", "2026-12-02", "카페", card="4821", owner="@jun")
        self.add("EXP-20261203-01", "2026-12-03", "카페", card="1111", owner="@jun")
        self.add("EXP-20261204-01", "2026-12-04", "카페", card="1111", owner="@minji")
        self.add("EXP-20261205-01", "2026-12-05", "카페", card="2222", owner="@minji", status="needs_info")
        self.assertEqual(self.suggest(card="4821")["card_owner"], {"value": "@jun", "owners": {"@jun": 2}, "of": 2})
        shared = self.suggest(card="1111")["card_owner"]
        self.assertIsNone(shared["value"])                       # a shared card: nobody to pick
        self.assertEqual(set(shared["owners"]), {"@jun", "@minji"})
        self.assertIsNone(self.suggest(card="2222")["card_owner"])   # only a draft: not known yet
        self.assertIsNone(self.suggest("카페")["card_owner"])

    def test_no_attendees_or_purpose_is_null(self):
        self.add("EXP-20261201-01", "2026-12-01", "주차장", category="차량유지비", purpose="")
        s = self.suggest("주차장")
        self.assertEqual(s["category"]["value"], "차량유지비")
        self.assertIsNone(s["attendees"])
        self.assertEqual(s["purpose"]["value"], "둘째 줄")


class CliTests(Base):
    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(suggest.main([*argv, "--root", str(self.root)]), 0)
        return json.loads(out.getvalue())

    def test_json(self):
        self.add("EXP-20261201-01", "2026-12-01", "카페 오후")
        s = self.run_cli("카페 오후", "--owner", "@jun", "--card", "4821")
        self.assertEqual((s["merchant"], s["owner"], s["category"]["value"]), ("카페 오후", "@jun", "회의비"))
        self.assertEqual(s["payment_method"]["value"], "corp_card")

    def test_needs_something_to_look_up(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            suggest.main(["--root", str(self.root)])
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            suggest.main(["--card", "4821-1234", "--root", str(self.root)])

    def test_shipped_examples(self):
        out = io.StringIO()
        with redirect_stdout(out):
            suggest.main(["정담한식", "--card", "4821", "--root", str(ROOT / "examples" / "records")])
        s = json.loads(out.getvalue())
        self.assertEqual((s["latest"], s["category"]["value"]), ("EXP-20261209-01", "복리후생비"))
        self.assertEqual(s["attendees"]["value"], ["@minji", "@jun", "@seoyeon"])
        self.assertEqual(s["payment_method"]["count"], 2)   # EXP-20261211-01 waits for its spender: not counted


if __name__ == "__main__":
    unittest.main()
