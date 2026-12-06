import datetime as dt
import hashlib
import unittest

from bot.store import Change, RecordStore, State, format_value, parse, set_fields
from bot.tests import fakes

DOC = """---
type: task
id: TASK-0001
title: "견적서"
owner: "@jun"
status: proposed  # proposed | open
tags:
  - a
  - b
---

# 견적서
"""


class FrontmatterTests(unittest.TestCase):
    def test_format_value(self):
        self.assertEqual(format_value(45000), "45000")
        self.assertEqual(format_value("1234"), '"1234"')            # would read as a number
        self.assertEqual(format_value("2026-12-07"), "2026-12-07")
        self.assertEqual(format_value("2026-12-07 14:30"), '"2026-12-07 14:30"')
        self.assertEqual(format_value("@jun"), '"@jun"')
        self.assertEqual(format_value("needs_info"), "needs_info")
        self.assertEqual(format_value("true"), '"true"')
        self.assertEqual(format_value('그가 "네" 했다'), "'그가 \"네\" 했다'")
        self.assertEqual(format_value(["@a", "TASK-0001"]), '["@a", TASK-0001]')
        self.assertEqual(format_value(None), '""')

    def test_parse_and_set_fields(self):
        data, body = parse(DOC)
        self.assertEqual(data["tags"], ["a", "b"])
        text = set_fields(DOC, {"status": "open", "reviewed_by": "@jun", "tags": ["x"], "title": None})
        data, body2 = parse(text)
        self.assertEqual(data["status"], "open")
        self.assertEqual(data["reviewed_by"], "@jun")
        self.assertEqual(data["tags"], ["x"])
        self.assertNotIn("title", data)
        self.assertEqual(body2, body)
        self.assertEqual(parse(set_fields(DOC, {"amount": 1200}))[0]["amount"], 1200)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)

    def expense_fields(self, **kw):
        f = {"status": "needs_info", "amount": 12000, "merchant": "카페", "payment_method": "corp_card",
             "evidence": "card_slip", "category": "회의비", "match_state": "unmatched"}
        f.update(kw)
        return f

    def test_valid_write_is_committed_with_repo_author(self):
        before = len(fakes.git_log(self.root))
        res = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07",
                                fields=self.expense_fields(), body="## 내용\n\n회의\n",
                                message="records: add {ids}")
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.id, "EXP-20261207-01")
        self.assertTrue(res.committed)
        log = fakes.git_log(self.root)
        self.assertEqual(len(log), before + 1)
        self.assertEqual(log[0], f"{fakes.author(self.root)}|records: add EXP-20261207-01")
        text = (self.root / "records/expenses/EXP-20261207-01.md").read_text(encoding="utf-8")
        self.assertNotIn("{{", text)            # optional placeholder line dropped, body replaced
        self.assertIn("# 카페", text)
        self.assertIn("amount: 12000", text)
        self.assertEqual(fakes.git_status(self.root), "")

    def test_invalid_write_is_refused_and_rolled_back(self):
        before = fakes.git_log(self.root)
        res = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07",
                                fields=self.expense_fields(amount="12,000원"), body="## 내용\n\nx\n")
        self.assertFalse(res.ok)
        self.assertTrue(any("amount" in e for e in res.errors), res.errors)
        self.assertFalse((self.root / "records/expenses/EXP-20261207-01.md").exists())
        self.assertEqual(fakes.git_log(self.root), before)
        self.assertEqual(fakes.git_status(self.root), "")

    def test_missing_required_field_is_reported(self):
        f = self.expense_fields()
        del f["merchant"]
        res = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07", fields=f, body="x")
        self.assertFalse(res.ok)
        self.assertTrue(any("merchant" in e for e in res.errors), res.errors)

    def test_invalid_update_restores_the_file(self):
        res = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07",
                                fields=self.expense_fields(), body="x")
        path = self.root / "records/expenses/EXP-20261207-01.md"
        original = path.read_text(encoding="utf-8")
        bad = self.store.update(res.id, {"status": "recorded"})   # agent-made, final, no reviewed_by
        self.assertFalse(bad.ok)
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        good = self.store.update(res.id, {"status": "recorded", "reviewed_by": "@jun"})
        self.assertTrue(good.ok, good.errors)
        self.assertEqual(self.store.read(res.id)[0]["reviewed_by"], "@jun")

    def test_multi_change_write_is_atomic(self):
        a = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07",
                              fields=self.expense_fields(), body="x")
        before = fakes.git_log(self.root)
        res = self.store.write([Change(doc_id=a.id, fields={"merchant": "다른 카페"}),
                                Change(doc_id=a.id, fields={"amount": "x"})], "records: two")
        self.assertFalse(res.ok)
        self.assertEqual(self.store.read(a.id)[0]["merchant"], "카페")
        self.assertEqual(fakes.git_log(self.root), before)

    def test_attachment_path_and_hash(self):
        data = b"\xff\xd8 fake jpeg"
        rel, sha = self.store.save_attachment(data, "JPG", "receipts", dt.date(2026, 12, 7))
        self.assertEqual(sha, hashlib.sha256(data).hexdigest())
        self.assertEqual(rel, f"attachments/receipts/2026/12/{sha}.jpg")
        self.assertEqual((self.root / rel).read_bytes(), data)
        self.store.discard_attachment(rel)
        self.assertFalse((self.root / rel).exists())

    def test_without_git_writes_are_kept_but_not_committed(self):
        root = fakes.make_repo(with_git=False)
        with self.assertLogs("bot.store", "WARNING"):
            res = RecordStore(root).create("expense", title="카페", owner="@jun", date="2026-12-07",
                                           fields=self.expense_fields(), body="x")
        self.assertTrue(res.ok, res.errors)
        self.assertFalse(res.committed)


class RealScriptsTests(unittest.TestCase):
    """The store against this repository's real new.py and validate.py, for a type that exists on main."""

    def setUp(self):
        self.root = fakes.real_repo()
        self.store = RecordStore(self.root)

    BODY = ("# 회의록 도구를 바꾼다\n\n## 배경\n\n녹취 정리가 늦다.\n\n## 선택지\n\n### 1. 바꾼다\n\n- 장점: 빠르다\n"
            "- 단점: (논의되지 않음)\n\n### 2. 바꾸지 않는다(현행 유지)\n\n- 장점: 비용 없음\n- 단점: 늦다\n\n"
            "## 결정\n\n1번을 고른다.\n\n## 영향\n\n- 회의록이 빨라진다\n")

    def test_create_validates_with_the_real_scripts(self):
        res = self.store.create("decision", title="회의록 도구를 바꾼다", owner="@minji", date="2026-12-07",
                                fields={"status": "proposed", "deciders": ["@minji"]}, body=self.BODY)
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.id, "DEC-0001")
        data, _ = self.store.read("DEC-0001")
        self.assertEqual((data["created_by"], data["deciders"]), ("agent", ["@minji"]))
        self.assertNotIn("supersedes", data)    # optional template lines were dropped

    def test_real_validator_refuses_agent_finalising(self):
        res = self.store.create("decision", title="회의록 도구를 바꾼다", owner="@minji", date="2026-12-07",
                                fields={"status": "accepted", "deciders": ["@minji"]}, body=self.BODY)
        self.assertFalse(res.ok)
        self.assertTrue(any("reviewed_by" in e for e in res.errors), res.errors)
        self.assertFalse((self.root / "records/decisions/DEC-0001.md").exists())


class StateTests(unittest.TestCase):
    def test_sent_and_cards(self):
        root = fakes.make_repo(with_git=False)
        st = State(root / ".aljalttak" / "state.db")
        self.assertFalse(st.was_sent("k"))
        st.mark_sent("k")
        st.mark_sent("k")
        self.assertTrue(State(root / ".aljalttak" / "state.db").was_sent("k"))
        st.set_card("TASK-0001", "D1", "1.2")
        self.assertEqual(st.card("TASK-0001"), ("D1", "1.2"))


if __name__ == "__main__":
    unittest.main()
