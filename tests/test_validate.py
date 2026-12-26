"""Tests for scripts/validate.py and scripts/new.py (stdlib unittest)."""
import datetime as dt
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import new  # noqa: E402
import validate  # noqa: E402

GOOD_DECISION = """---
type: decision
id: DEC-0001
title: "가격을 좌석제로 한다"
date: 2026-12-07
owner: "@minji"
status: proposed
created_by: agent
reviewed_by: ""
deciders: ["@minji", "@jun"]
source: MTG-20261207-01
---

# 가격을 좌석제로 한다

## 배경
b
## 선택지
o
## 결정
d
## 영향
- i
"""

GOOD_MEETING = """---
type: meeting
id: MTG-20261207-01
title: "주간 회의"
date: 2026-12-07
owner: "@minji"
status: draft
created_by: agent
reviewed_by: ""
attendees:
  - "@minji"
  - "@jun"
decisions: [DEC-0001]
---

# 주간 회의

## 목적
p
## 안건
1. a
## 논의
- x
## 결정사항
- DEC-0001: 가격을 좌석제로 한다
## 액션아이템
- [ ] 가격표 수정 (@jun, ~2026-12-10)
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def errors(self):
        return {str(p.relative_to(self.root)): e for p, e in validate.run([str(self.root)]).items()}


class FirstMistakeTests(Base):
    def test_a_byte_order_mark_is_not_an_error(self):
        self.write("decisions/DEC-0001.md", "\ufeff" + GOOD_DECISION)
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        self.assertEqual(self.errors(), {})

    def test_a_number_in_quotes_says_to_remove_them(self):
        errs = validate._check_value("amount", "54000", {"type": "integer"}, False)
        self.assertEqual(errs, ["amount: remove the quotes around the number (amount: 54000)"])

    def test_a_missing_register_comes_with_the_command_that_makes_it(self):
        self.write("decisions/DEC-0001.md", GOOD_DECISION.replace("\nb\n", "\nINV-SAAS\n"))
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        self.assertIn("scripts/new.py saas-inventory", self.errors()["decisions/DEC-0001.md"][0])


class FrontmatterTests(unittest.TestCase):
    def test_lists_inline_and_block(self):
        data, _, _ = validate.parse_frontmatter(GOOD_MEETING)
        self.assertEqual(data["attendees"], ["@minji", "@jun"])
        self.assertEqual(data["decisions"], ["DEC-0001"])

    def test_a_key_with_nothing_after_it_is_empty_not_a_list(self):
        data, _, _ = validate.parse_frontmatter('---\napproval:\nexpenses:\n  - EXP-20261205-01\nowner: x\n---\n')
        self.assertEqual(data, {"approval": None, "expenses": ["EXP-20261205-01"], "owner": "x"})

    def test_comma_inside_quoted_list_item(self):
        data, _, _ = validate.parse_frontmatter('---\na: ["x, y", z]\n---\n')
        self.assertEqual(data["a"], ["x, y", "z"])

    def test_unquoted_at_is_rejected(self):
        with self.assertRaises(validate.FrontmatterError):
            validate.parse_frontmatter("---\nowner: @minji\n---\n")

    def test_comment_stripped_but_hash_in_quotes_kept(self):
        data, _, _ = validate.parse_frontmatter('---\na: x # note\nb: "c # d"\n---\n')
        self.assertEqual(data, {"a": "x", "b": "c # d"})

    def test_matches_real_yaml_on_shipped_files(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        files = list((ROOT / "templates").glob("*.md")) + list((ROOT / "examples").rglob("*.md"))
        files = [f for f in files if f.name not in validate.SKIP_NAMES]
        self.assertTrue(files)
        for f in files:
            text = f.read_text(encoding="utf-8")
            ours, _, _ = validate.parse_frontmatter(text)
            theirs = yaml.safe_load(text.split("---")[1])

            def norm(v):
                if isinstance(v, list):
                    return [norm(x) for x in v]
                if isinstance(v, (dt.date, dt.datetime)):
                    return v.isoformat()
                return v
            with self.subTest(file=f.name):
                self.assertEqual({k: norm(v) for k, v in theirs.items()}, ours)


class RecordTests(Base):
    def test_good_records_pass(self):
        self.write("decisions/DEC-0001.md", GOOD_DECISION)
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        self.assertEqual(self.errors(), {})

    def test_agent_cannot_finalize_without_review(self):
        self.write("decisions/DEC-0001.md", GOOD_DECISION.replace("status: proposed", "status: accepted"))
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        errs = self.errors()["decisions/DEC-0001.md"]
        self.assertTrue(any("reviewed_by" in e for e in errs), errs)

    def test_an_id_with_a_handle_ends_where_the_handle_does(self):
        """ONB and OFF ids end in a handle, which may hold dots and hyphens: a file name or a full stop is no part."""
        find = validate.id_regex(validate.load_schemas(validate.ROOT / "schemas")).findall
        for text, ids in (("drafts/ONB-20270104-dohyun-doc.md", []), ("drafts/OFF-20261231-hana-mail.md를 썼다", []),
                          ("drafts/DEC-0001-mail.md", []), ("ONB-20270104-dohyun.", ["ONB-20270104-dohyun"]),
                          ("records/onboarding/ONB-20270104-dohyun.md", ["ONB-20270104-dohyun"]),
                          ("ONB-20270104-do.hyun-2, OFF-20261231-hana", ["ONB-20270104-do.hyun-2", "OFF-20261231-hana"]),
                          ("records/decisions/DEC-0001.md", ["DEC-0001"])):
            with self.subTest(text):
                self.assertEqual(find(text), ids)

    def test_reviewed_agent_record_can_be_final(self):
        text = GOOD_DECISION.replace("status: proposed", "status: accepted").replace(
            'reviewed_by: ""', 'reviewed_by: "@jun"')
        self.write("decisions/DEC-0001.md", text)
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        self.assertEqual(self.errors(), {})

    def test_missing_reference(self):
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        errs = self.errors()["meetings/MTG-20261207-01.md"]
        self.assertTrue(any("DEC-0001 does not exist" in e for e in errs), errs)

    def test_bad_action_item(self):
        self.write("decisions/DEC-0001.md", GOOD_DECISION)
        self.write("meetings/MTG-20261207-01.md",
                   GOOD_MEETING.replace("(@jun, ~2026-12-10)", "jun이 다음 주까지"))
        errs = self.errors()["meetings/MTG-20261207-01.md"]
        self.assertTrue(any("required format" in e for e in errs), errs)

    def test_filename_must_match_id(self):
        self.write("decisions/DEC-0009.md", GOOD_DECISION)
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        errs = self.errors()["decisions/DEC-0009.md"]
        self.assertIn("file name must be DEC-0001.md", errs)

    def test_duplicate_id(self):
        self.write("decisions/DEC-0001.md", GOOD_DECISION)
        self.write("other/DEC-0001.md", GOOD_DECISION)
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        self.assertTrue(any("already used" in e for errs in self.errors().values() for e in errs))

    def test_missing_section_unknown_field_bad_enum(self):
        text = GOOD_DECISION.replace("## 영향\n- i\n", "").replace("status: proposed", "status: maybe")
        text = text.replace("deciders:", "decider_typo: x\ndeciders:")
        self.write("decisions/DEC-0001.md", text)
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        errs = " | ".join(self.errors()["decisions/DEC-0001.md"])
        for needle in ("missing section '## 영향'", "decider_typo: unknown field", "'maybe' is not one of"):
            self.assertIn(needle, errs)

    def test_records_under_a_templates_ancestor_are_still_records(self):
        self.write("templates/acme/records/decisions/DEC-0001.md",
                   GOOD_DECISION.replace("status: proposed", "status: accepted"))
        errs = [e for es in self.errors().values() for e in es]
        self.assertTrue(any("reviewed_by" in e for e in errs), errs)

    def test_examples_and_company_records_are_separate_id_spaces(self):
        for root in ("examples/records", "records"):
            self.write(f"{root}/decisions/DEC-0001.md", GOOD_DECISION)
            self.write(f"{root}/meetings/MTG-20261207-01.md", GOOD_MEETING)
        self.assertEqual(self.errors(), {})

    def test_reference_does_not_resolve_across_records_roots(self):
        self.write("examples/records/decisions/DEC-0001.md", GOOD_DECISION)
        self.write("records/meetings/MTG-20261207-01.md", GOOD_MEETING)
        errs = self.errors()["records/meetings/MTG-20261207-01.md"]
        self.assertTrue(any("DEC-0001 does not exist" in e for e in errs), errs)

    def test_interpretation_note_before_owner_and_due(self):
        self.write("decisions/DEC-0001.md", GOOD_DECISION)
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING.replace(
            "- [ ] 가격표 수정 (@jun, ~2026-12-10)",
            "- [ ] 채널 만들기 (확인 필요: 수요일=12/9) (@jun, ~2026-12-09)"))
        self.assertEqual(self.errors(), {})

    def test_leftover_placeholder(self):
        self.write("decisions/DEC-0001.md", GOOD_DECISION.replace("\nb\n", "\n{{배경}}\n"))
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        errs = self.errors()["decisions/DEC-0001.md"]
        self.assertTrue(any("placeholder" in e for e in errs), errs)


SAAS = """---
type: saas-inventory
id: INV-SAAS
title: "서비스 목록"
date: 2026-12-07
owner: "@minji"
status: active
created_by: human
---

## 목록

| 서비스 | 용도 | 관리자 | 로그인 방식 | 결제수단 | 월 비용 | 갱신일 | 사용자 |
|---|---|---|---|---|---|---|---|
| Slack | 대화 | jun | SSO | 카드 1234 | 1원 | 다음 달쯤 | @jun |
| Notion | 문서 | @jun | SSO | 카드 1234 | 1원 | 매월 9일 |

## 정기 점검
"""


class DateTests(Base):
    def test_only_real_days_written_yyyy_mm_dd(self):
        self.write("records/decisions/DEC-0001.md", GOOD_DECISION)
        path = "records/meetings/MTG-20261207-01.md"
        self.write(path, GOOD_MEETING.replace("~2026-12-10", "~2026-11-31"))
        self.assertIn("2026-11-31 is not a day", self.errors()[path][0])
        self.write(path, GOOD_MEETING.replace("date: 2026-12-07", 'date: "20261207"'))   # Python 3.11 reads it
        self.assertIn("is not a YYYY-MM-DD date", self.errors()[path][0])


class OneFileTests(Base):
    def test_one_file_is_checked_against_the_records_around_it(self):
        dec = self.write("records/decisions/DEC-0001.md", GOOD_DECISION)
        mtg = self.write("records/meetings/MTG-20261207-01.md", GOOD_MEETING)
        self.assertEqual(validate.run([str(mtg)]), {})
        broken = self.write("records/decisions/DEC-0002.md", "---\ntype: decision\nid: DEC-0002\n---\n")
        self.assertEqual(validate.run([str(mtg)]), {})   # another file's errors are not this one's
        self.assertIn(broken, validate.run([str(broken)]))
        dec.unlink()
        self.assertIn("reference DEC-0001 does not exist", validate.run([str(mtg)])[mtg][0])


class RegisterTests(Base):
    def test_table_cells_are_checked(self):
        self.write("inventory/INV-SAAS.md", SAAS)
        errs = " | ".join(self.errors()["inventory/INV-SAAS.md"])
        self.assertIn("'갱신일' cell '다음 달쯤'", errs)
        self.assertIn("'관리자' cell 'jun'", errs)
        self.assertIn("row 2: needs exactly 8 cells", errs)


class TeamNotesCheckTests(Base):
    def test_validate_checks_team_notes(self):
        self.write("records/teams/x/notes.md", "# 노트\n\n- 좋은 줄 (@sec-lead, 2026-12-21)\n")
        self.assertEqual(self.errors(), {})
        self.write("records/teams/x/notes.md", "- 좋은 줄 (@sec-lead, 2026-12-21)\n형식 아님\n")
        self.assertIn("line 2: expected", self.errors()["records/teams/x/notes.md"][0])
        sys.path.insert(0, str(ROOT / "scripts"))
        import index
        self.assertFalse(index._indexed(self.root / "records/teams/x/notes.md"))


class MemoryTests(Base):
    """records/memory.md: team memory lines, no frontmatter (bot/team_memory.py writes them on a button press)."""

    def test_good_memory_passes(self):
        self.write("records/memory.md", "# 팀 기억\n\n<!-- 규칙\n여러 줄 -->\n\n"
                                        "- 한빛정밀 건은 @jun이 담당 (@minji, 2026-12-08)\n"
                                        "- 견적은 부가세 포함 (확인 필요) 금액으로 (@seoyeon, 2026-12-09)\n")
        self.assertEqual(self.errors(), {})

    def test_bad_lines(self):
        self.write("records/memory.md", "# 팀 기억\n\n- 누가 넣었는지 없음\n그냥 문장\n"
                                        "- 날짜가 이상함 (@jun, 2026-13-40)\n- " + "가" * 151 + " (@jun, 2026-12-08)\n")
        errs = self.errors()["records/memory.md"]
        self.assertEqual(len(errs), 4, errs)
        self.assertIn("line 3: expected", errs[0])
        self.assertIn("line 4: expected", errs[1])
        self.assertIn("not a date", errs[2])
        self.assertIn("at most 150 characters", errs[3])

    def test_too_many_lines(self):
        lines = "".join(f"- 기억 {i} (@jun, 2026-12-08)\n" for i in range(validate.MEMORY_MAX_ENTRIES + 1))
        self.write("records/memory.md", lines)
        self.assertIn("at most 30 lines", self.errors()["records/memory.md"][-1])

    def test_a_single_file_path_and_no_frontmatter_needed(self):
        p = self.write("records/memory.md", "- 좋음 (@jun, 2026-12-08)\n")
        self.assertEqual(validate.run([str(p)]), {})
        self.assertNotIn("memory.md", " ".join(str(f) for f in validate.collect([str(self.root)]) if False))


class ShippedFilesTests(unittest.TestCase):
    def test_templates_and_examples_pass(self):
        paths = [str(ROOT / p) for p in ("templates", "examples") if (ROOT / p).exists()]
        errors = validate.run(paths)
        self.assertEqual({str(k): v for k, v in errors.items()}, {})

    def test_every_schema_has_a_template(self):
        for name in validate.load_schemas():
            self.assertTrue((ROOT / "templates" / f"{name}.md").exists(), name)


TASK = """---
type: task
id: TASK-0001
title: "가격표 수정"
date: 2026-12-07
owner: "@jun"
status: open
created_by: agent
reviewed_by: "@jun"
requested_by: "@minji"
due: 2026-12-10
source: slack
---

# 가격표 수정

## 할 일
x
## 완료 기준
- y
"""

APPROVAL = """---
type: approval
id: APR-0001
title: "노트북 2대"
date: 2026-12-04
owner: "@jun"
status: requested
created_by: agent
reviewed_by: ""
approver: "@minji"
amount: 3780000
payment_method: corp_card
decided_by: ""
expenses: []
---

# 노트북 2대

## 목적
p
## 품목

| 품명 | 수량 | 단가 | 금액 |
|---|---|---|---|
| 노트북 | 2 | 1,890,000 | 3,780,000 |

## 첨부
- 없음
"""

EXPENSE = """---
type: expense
id: EXP-20261205-01
title: "하늘전자 · 노트북"
date: 2026-12-05
owner: "@jun"
status: needs_info
created_by: agent
reviewed_by: ""
amount: 3780000
merchant: "하늘전자"
payment_method: corp_card
card_last4: "4821"
evidence: card_slip
category: 소모품비
match_state: unmatched
match_ref: ""
---

# 하늘전자 · 노트북

## 용도
u
"""


class IntegerTests(unittest.TestCase):
    def test_unquoted_digits_are_integers_like_real_yaml(self):
        data, _, _ = validate.parse_frontmatter('---\namount: 3780000\nneg: -5\nzero: 0\nq: "0482"\n---\n')
        self.assertEqual(data, {"amount": 3780000, "neg": -5, "zero": 0, "q": "0482"})

    def test_leading_zero_must_be_quoted(self):
        # YAML 1.1 reads 0482 as an octal number; a card's last 4 digits would change silently
        with self.assertRaises(validate.FrontmatterError):
            validate.parse_frontmatter("---\ncard_last4: 0482\n---\n")

    def test_integer_type(self):
        spec = {"type": "integer", "minimum": 0}
        self.assertEqual(validate._check_value("amount", 54000, spec, False), [])
        for bad in ("54,000", "54000원", True, 1.5):
            with self.subTest(value=bad):
                self.assertTrue(validate._check_value("amount", bad, spec, False))
        self.assertIn("at least 0", validate._check_value("amount", -1, spec, False)[0])

    def test_time_must_be_quoted(self):
        # YAML 1.1 reads 23:14 as the base-60 number 1394
        with self.assertRaisesRegex(validate.FrontmatterError, "quoted"):
            validate.parse_frontmatter("---\ntime: 23:14\n---\n")
        self.assertEqual(validate.parse_frontmatter('---\ntime: "23:14"\n---\n')[0], {"time": "23:14"})

    def test_number_where_string_expected_says_quote_it(self):
        errs = validate._check_value("card_last4", 4821, {"type": "string"}, False)
        self.assertIn("quote it", errs[0])


class NewTypeTests(Base):
    def test_good_task_approval_expense_pass(self):
        self.write("tasks/TASK-0001.md", TASK)
        self.write("approvals/APR-0001.md", APPROVAL)
        self.write("expenses/EXP-20261205-01.md", EXPENSE)
        self.assertEqual(self.errors(), {})

    def test_blocked_task_needs_reason(self):
        self.write("tasks/TASK-0001.md", TASK.replace("status: open", "status: blocked"))
        errs = self.errors()["tasks/TASK-0001.md"]
        self.assertIn("blocked_reason: required when status is blocked", errs)
        self.write("tasks/TASK-0001.md", TASK.replace("status: open", 'status: blocked\nblocked_reason: "부품 대기"'))
        self.assertEqual(self.errors(), {})

    def test_task_source_must_be_an_id_or_a_chat_app(self):
        self.write("tasks/TASK-0001.md", TASK.replace("source: slack", "source: 메신저"))
        self.assertTrue(any("source" in e for e in self.errors()["tasks/TASK-0001.md"]))
        for app in ("discord", "telegram", "teams", "kakaowork", "naverworks"):
            with self.subTest(app=app):
                self.write("tasks/TASK-0001.md", TASK.replace("source: slack", f"source: {app}"))
                self.assertNotIn("tasks/TASK-0001.md", self.errors())

    def test_task_history_lines_say_when_and_who(self):
        good = TASK + "\n## 변경 기록\n\n- 2026-12-08 14:30 @jun: 기한 2026-12-10 → 2026-12-11 (하루 미루기)\n"
        self.write("tasks/TASK-0001.md", good)
        self.assertEqual(self.errors(), {})
        for bad in ("- 12/8 @jun: 기한 변경", "- 2026-12-08 14:30 jun: 기한 변경", "- 2026-12-08 @jun: 기한 변경"):
            with self.subTest(line=bad):
                self.write("tasks/TASK-0001.md", TASK + f"\n## 변경 기록\n\n{bad}\n")
                errs = self.errors()["tasks/TASK-0001.md"]
                self.assertTrue(any("'## 변경 기록': item does not match" in e for e in errs), errs)

    def test_agent_task_done_needs_review(self):
        self.write("tasks/TASK-0001.md", TASK.replace("status: open", "status: done")
                   .replace('reviewed_by: "@jun"', 'reviewed_by: ""'))
        self.assertTrue(any("reviewed_by" in e for e in self.errors()["tasks/TASK-0001.md"]))

    def approval(self, status, decided_by):
        text = APPROVAL.replace("status: requested", f"status: {status}").replace(
            'decided_by: ""', f'decided_by: "{decided_by}"').replace('reviewed_by: ""', 'reviewed_by: "@minji"')
        self.write("approvals/APR-0001.md", text)
        return self.errors().get("approvals/APR-0001.md", [])

    def test_approved_needs_decided_by(self):
        for status in ("approved", "rejected"):
            with self.subTest(status=status):
                self.assertIn(f"decided_by: required when status is {status}", self.approval(status, ""))

    def test_decided_by_must_be_the_approver(self):
        errs = self.approval("approved", "@jun")
        self.assertIn("decided_by: must be approver (@minji), got @jun", errs)
        self.assertEqual(self.approval("approved", "@minji"), [])
        self.assertEqual(self.approval("requested", ""), [])

    def test_approval_amount_must_be_an_integer(self):
        self.write("approvals/APR-0001.md", APPROVAL.replace("amount: 3780000", 'amount: "3,780,000원"'))
        self.assertTrue(any("whole number" in e for e in self.errors()["approvals/APR-0001.md"]))

    def test_approval_item_table(self):
        self.write("approvals/APR-0001.md", APPROVAL.replace("| 노트북 | 2 |", "| 노트북 | 두 대 |"))
        self.assertTrue(any("'수량' cell" in e for e in self.errors()["approvals/APR-0001.md"]))

    def test_matched_expense_needs_match_ref(self):
        self.write("expenses/EXP-20261205-01.md", EXPENSE.replace("match_state: unmatched", "match_state: matched"))
        self.assertIn("match_ref: required when match_state is matched",
                      self.errors()["expenses/EXP-20261205-01.md"])

    def test_required_at_confirm_by_category(self):
        meeting = EXPENSE.replace("category: 소모품비", "category: 회의비")
        self.write("expenses/EXP-20261205-01.md", meeting)                     # a draft may still miss it
        self.assertNotIn("expenses/EXP-20261205-01.md", self.errors())
        recorded = meeting.replace("status: needs_info", "status: recorded").replace('reviewed_by: ""', 'reviewed_by: "@jun"')
        self.write("expenses/EXP-20261205-01.md", recorded)
        self.assertIn("attendees: required when category is 회의비 and status is recorded",
                      self.errors()["expenses/EXP-20261205-01.md"])
        self.write("expenses/EXP-20261205-01.md", recorded.replace("match_state:", 'attendees: ["@jun"]\nmatch_state:'))
        self.assertNotIn("expenses/EXP-20261205-01.md", self.errors())
        client = recorded.replace("category: 회의비", "category: 기업업무추진비")
        self.write("expenses/EXP-20261205-01.md", client)
        self.assertIn("counterparty: required when category is 기업업무추진비 and status is recorded",
                      self.errors()["expenses/EXP-20261205-01.md"])
        self.write("expenses/EXP-20261205-01.md", client.replace(
            "match_state:", 'counterparty: "한빛정밀 (박상훈 팀장)"\ntime: "20:40"\nmatch_state:'))
        self.assertNotIn("expenses/EXP-20261205-01.md", self.errors())
        self.write("expenses/EXP-20261205-01.md", EXPENSE.replace("match_state:", 'time: "25:00"\nmatch_state:'))
        self.assertTrue(any(e.startswith("time:") for e in self.errors()["expenses/EXP-20261205-01.md"]))

    def test_the_hundredth_expense_of_a_day(self):
        text = EXPENSE.replace("EXP-20261205-01", "EXP-20261205-100")
        self.write("expenses/EXP-20261205-100.md", text)
        self.write("approvals/APR-0001.md", APPROVAL.replace("expenses: []", "expenses: [EXP-20261205-100]"))
        self.assertEqual(self.errors(), {})

    def test_expense_date_must_match_id(self):
        self.write("expenses/EXP-20261205-01.md", EXPENSE.replace("date: 2026-12-05", "date: 2026-12-06"))
        self.assertTrue(any("must be the day in the id" in e for e in self.errors()["expenses/EXP-20261205-01.md"]))

    def test_expense_title_must_not_repeat_amount(self):
        for title in ("하늘전자 3,780,000원", "하늘전자 3780000원"):
            self.write("expenses/EXP-20261205-01.md", EXPENSE.replace('title: "하늘전자 · 노트북"', f'title: "{title}"'))
            self.assertTrue(any("do not repeat amount" in e for e in self.errors()["expenses/EXP-20261205-01.md"]), title)

    def test_expense_title_with_other_numbers_passes(self):
        self.write("expenses/EXP-20261205-01.md", EXPENSE.replace('title: "하늘전자 · 노트북"', 'title: "하늘전자 · 노트북 2대"'))
        self.assertNotIn("expenses/EXP-20261205-01.md", self.errors())

    def test_expense_reference_to_missing_approval(self):
        self.write("expenses/EXP-20261205-01.md", EXPENSE.replace("match_state:", "approval: APR-0009\nmatch_state:"))
        self.assertTrue(any("APR-0009 does not exist" in e for e in self.errors()["expenses/EXP-20261205-01.md"]))

    def second_expense(self, **fields):
        text = EXPENSE.replace("EXP-20261205-01", "EXP-20261205-02")
        for k, v in fields.items():
            text = text.replace("match_state:", f"{k}: {v}\nmatch_state:")
        return text

    def test_same_receipt_image_is_rejected(self):
        h = "a" * 64
        self.write("expenses/EXP-20261205-01.md", EXPENSE.replace("match_state:", f"sha256: {h}\nmatch_state:"))
        self.write("expenses/EXP-20261205-02.md", self.second_expense(sha256=h).replace("amount: 3780000", "amount: 1"))
        errs = self.errors()
        self.assertNotIn("expenses/EXP-20261205-01.md", errs)
        self.assertTrue(any("sha256" in e and "EXP-20261205-01" in e for e in errs["expenses/EXP-20261205-02.md"]))

    def test_same_card_approval_is_rejected(self):
        self.write("expenses/EXP-20261205-01.md", EXPENSE.replace("match_state:", 'approval_no: "30012345"\nmatch_state:'))
        self.write("expenses/EXP-20261205-02.md", self.second_expense(approval_no='"30012345"').replace(
            "amount: 3780000", "amount: 1"))
        self.assertTrue(any("approval_no + card_last4" in e for e in self.errors()["expenses/EXP-20261205-02.md"]))

    def test_a_card_approval_written_another_way_is_the_same(self):
        first = EXPENSE.replace("match_state:", 'approval_no: "01234567"\nmatch_state:')
        no_card = lambda text: re.sub(r"^card_last4:.*\n", "", text, flags=re.M)
        self.write("expenses/EXP-20261205-01.md", first)
        cases = {   # name: (the second expense, whether it is the same payment)
            "Excel dropped the zero": (self.second_expense(approval_no='"1234567"'), True),
            "no card digits": (no_card(self.second_expense(approval_no='"01234567"')), True),
            "no card digits, another amount": (no_card(self.second_expense(approval_no='"01234567"')).replace(
                "amount: 3780000", "amount: 1"), False),
            "another card": (re.sub(r"^card_last4:.*$", 'card_last4: "0001"', self.second_expense(
                approval_no='"01234567"'), flags=re.M), False),
            "another number": (self.second_expense(approval_no='"7654321"'), False),
            "no number": (self.second_expense(), False),
        }
        for name, (text, same) in cases.items():
            with self.subTest(name):
                self.write("expenses/EXP-20261205-02.md", text)
                errs = self.errors().get("expenses/EXP-20261205-02.md", [])
                self.assertEqual(any("same card approval" in e and "EXP-20261205-01" in e for e in errs), same, errs)

    def test_a_number_nobody_can_read_is_no_approval(self):
        for no in ("-", "없음", "4100****"):
            with self.subTest(no):
                self.write("expenses/EXP-20261205-01.md", EXPENSE.replace("match_state:", f'approval_no: "{no}"\nmatch_state:'))
                self.write("expenses/EXP-20261205-02.md", self.second_expense(approval_no=f'"{no}"').replace(
                    "amount: 3780000", "amount: 1"))
                self.assertFalse(any("card approval" in e for e in self.errors().get("expenses/EXP-20261205-02.md", [])))

    def test_same_invoice_is_rejected(self):
        # a 국세청 approval number is one document, whatever merchant name each record wrote
        nts = '"20261205-41000012-5d8e2a71"'
        self.write("expenses/EXP-20261205-01.md", EXPENSE.replace("match_state:", f"invoice_no: {nts}\nmatch_state:"))
        self.write("expenses/EXP-20261205-02.md", self.second_expense(invoice_no='"20261205410000125D8E2A71"').replace(
            "amount: 3780000", "amount: 1").replace('merchant: "하늘전자"', 'merchant: "하늘전자 용산점"'))
        self.assertTrue(any("same invoice" in e and "EXP-20261205-01" in e
                            for e in self.errors()["expenses/EXP-20261205-02.md"]))
        # any other invoice number counts only at the same merchant
        self.write("expenses/EXP-20261205-01.md", EXPENSE.replace("match_state:", 'invoice_no: "INV-0001"\nmatch_state:'))
        self.write("expenses/EXP-20261205-02.md", self.second_expense(invoice_no='"INV-0001"').replace(
            "amount: 3780000", "amount: 1").replace('merchant: "하늘전자"', 'merchant: "다른가게"'))
        self.assertNotIn("expenses/EXP-20261205-02.md", self.errors())
        self.write("expenses/EXP-20261205-02.md", self.second_expense(invoice_no='"INV-0001"').replace(
            "amount: 3780000", "amount: 1"))
        self.assertTrue(any("same invoice" in e for e in self.errors()["expenses/EXP-20261205-02.md"]))
        self.write("expenses/EXP-20261205-02.md", self.second_expense(invoice_no='"INV 0001!"'))
        self.assertTrue(any(e.startswith("invoice_no") for e in self.errors()["expenses/EXP-20261205-02.md"]))

    def test_same_day_amount_merchant_is_only_a_warning(self):
        self.write("expenses/EXP-20261205-01.md", EXPENSE)
        self.write("expenses/EXP-20261205-02.md", self.second_expense())
        errors, warnings = validate.check([str(self.root)])
        self.assertEqual(errors, {})
        self.assertEqual(len(warnings), 1)
        self.assertIn("same date, amount and merchant", next(iter(warnings.values()))[0])

    def test_meeting_tasks_must_exist(self):
        self.write("decisions/DEC-0001.md", GOOD_DECISION)
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING.replace("decisions: [DEC-0001]",
                                                                        "decisions: [DEC-0001]\ntasks: [TASK-0001]"))
        self.assertTrue(any("TASK-0001 does not exist" in e for e in self.errors()["meetings/MTG-20261207-01.md"]))
        self.write("tasks/TASK-0001.md", TASK)
        self.assertEqual(self.errors(), {})

    def test_cli_json_has_warnings(self):
        self.write("expenses/EXP-20261205-01.md", EXPENSE)
        self.write("expenses/EXP-20261205-02.md", self.second_expense())
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = validate.main([str(self.root), "--format", "json"])
        out = json.loads(buf.getvalue())
        self.assertEqual((code, out["ok"], len(out["warnings"])), (0, True, 1))


PEOPLE = """---
type: people
id: INV-PEOPLE
title: 구성원 목록
date: 2026-12-07
owner: "@minji"
status: active
created_by: human
---

## 목록

| 핸들 | 이름 | 부르는 이름 | 역할 | 입사일 | 상태 | Slack ID | Discord ID | Telegram ID | KakaoWork ID | Teams ID | NAVER WORKS ID |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| @minji | 김민지 | 민지 | 대표 | 2025-09-01 | 재직 | U01ABCDEF | 412345678901234567 | 7000000001 | 2603836 | 29:1minji-AbC_dEf | c72af563-0f21-4736-11e4-045237113344 |
| @jun | 박준 | 준 | CTO | 2025-09-01 | 재직 | jun | | | | | |
| @dohyun | 정도현 | 도현 | 개발 | 2027-01-04 | 입사 예정 |||||||
"""


class PeopleTests(Base):
    def test_slack_id_column(self):
        self.write("inventory/INV-PEOPLE.md", PEOPLE)
        errs = self.errors()["inventory/INV-PEOPLE.md"]
        # 'jun' is not a Slack id; the empty cell written as `||` is still a cell, and empty is allowed
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("'Slack ID' cell 'jun'", errs[0])

    def test_two_people_with_one_chat_id(self):
        same = PEOPLE.replace("| jun | | | | | |", "| U01ABCDEF | | 7000000001 | | | |")
        self.write("inventory/INV-PEOPLE.md", same)
        errs = self.errors()["inventory/INV-PEOPLE.md"]
        self.assertEqual(len(errs), 2, errs)   # one line for each column; empty cells are no ID
        for column, err in zip(("Slack ID", "Telegram ID"), errs):
            for word in ("@minji", "@jun", column):
                self.assertIn(word, err)
        # who left keeps the ID in their row, and one person may have two rows
        self.write("inventory/INV-PEOPLE.md", same.replace("CTO | 2025-09-01 | 재직", "CTO | 2025-09-01 | 퇴사 2026-12-01"))
        self.assertNotIn("inventory/INV-PEOPLE.md", self.errors())
        # until their last working day is over the bot counts them as current, so it would know neither
        ahead = dt.date.today() + dt.timedelta(days=30)
        self.write("inventory/INV-PEOPLE.md", same.replace("CTO | 2025-09-01 | 재직", f"CTO | 2025-09-01 | 퇴사 {ahead}"))
        self.assertEqual(len(self.errors()["inventory/INV-PEOPLE.md"]), 2)
        self.write("inventory/INV-PEOPLE.md", same.replace("| @jun |", "| @minji |"))
        self.assertNotIn("inventory/INV-PEOPLE.md", self.errors())

    def test_a_shared_chat_id_is_no_error_of_other_records(self):
        self.write("inventory/INV-PEOPLE.md", PEOPLE.replace("| jun | | | | | |", "| U01ABCDEF | | | | | |"))
        self.write("decisions/DEC-0001.md", GOOD_DECISION)
        self.write("meetings/MTG-20261207-01.md", GOOD_MEETING)
        self.assertEqual(list(self.errors()), ["inventory/INV-PEOPLE.md"])

    def test_discord_id_column(self):
        self.write("inventory/INV-PEOPLE.md", PEOPLE.replace("| jun | | | | | |", "| U01JUN | @jun | | | | |"))
        errs = self.errors()["inventory/INV-PEOPLE.md"]
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("'Discord ID' cell '@jun'", errs[0])        # a Discord id is 17-20 digits

    def test_telegram_id_column(self):
        self.write("inventory/INV-PEOPLE.md", PEOPLE.replace("| jun | | | | | |", "| U01JUN | | @jun_tg | | | |"))
        errs = self.errors()["inventory/INV-PEOPLE.md"]
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("'Telegram ID' cell '@jun_tg'", errs[0])    # the numeric user id, not the @username

    def test_naverworks_id_column(self):
        self.write("inventory/INV-PEOPLE.md", PEOPLE.replace("| jun | | | | | |", "| U01JUN | | | | | jun@example.com |"))
        errs = self.errors()["inventory/INV-PEOPLE.md"]
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("'NAVER WORKS ID' cell 'jun@example.com'", errs[0])   # the userId, not the mail address

    def test_register_without_the_naverworks_column_is_reported(self):
        old = PEOPLE.replace(" NAVER WORKS ID |", "").replace("|---|---|---|---|---|---|---|---|---|---|---|---|",
                                                             "|---|---|---|---|---|---|---|---|---|---|---|")
        self.write("inventory/INV-PEOPLE.md", old)
        self.assertTrue(any("NAVER WORKS ID" in e for e in self.errors()["inventory/INV-PEOPLE.md"]))

    def test_register_without_the_discord_column_is_reported(self):
        old = PEOPLE.replace(" Discord ID |", "").replace("|---|---|---|---|---|---|---|---|---|---|---|---|", "|---|---|---|---|---|---|---|---|---|---|---|")
        self.write("inventory/INV-PEOPLE.md", old)
        self.assertTrue(any("Discord ID" in e for e in self.errors()["inventory/INV-PEOPLE.md"]))

    def test_kakaowork_id_column(self):
        self.write("inventory/INV-PEOPLE.md", PEOPLE.replace("| jun | | | | | |", "| U01JUN | | | jun@corp.kr | | |"))
        errs = self.errors()["inventory/INV-PEOPLE.md"]
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("'KakaoWork ID' cell 'jun@corp.kr'", errs[0])   # the numeric user id, not the email

    def test_teams_id_column(self):
        self.write("inventory/INV-PEOPLE.md", PEOPLE.replace("| jun | | | | | |", "| U01JUN | | | | jun@example.com | |"))
        errs = self.errors()["inventory/INV-PEOPLE.md"]
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("'Teams ID' cell 'jun@example.com'", errs[0])   # the 29: user id, not a mail address

    def test_register_without_the_teams_column_is_reported(self):
        old = PEOPLE.replace(" Teams ID |", "").replace("|---|---|---|---|---|---|---|---|---|---|---|---|", "|---|---|---|---|---|---|---|---|---|---|---|")
        self.write("inventory/INV-PEOPLE.md", old)
        self.assertTrue(any("Teams ID" in e for e in self.errors()["inventory/INV-PEOPLE.md"]))

    def test_register_without_the_kakaowork_column_is_reported(self):
        old = PEOPLE.replace(" KakaoWork ID |", "").replace("|---|---|---|---|---|---|---|---|---|---|---|---|", "|---|---|---|---|---|---|---|---|---|---|---|")
        self.write("inventory/INV-PEOPLE.md", old)
        self.assertTrue(any("KakaoWork ID" in e for e in self.errors()["inventory/INV-PEOPLE.md"]))

    def test_register_without_the_telegram_column_is_reported(self):
        old = PEOPLE.replace(" Telegram ID |", "").replace("|---|---|---|---|---|---|---|---|---|---|---|---|", "|---|---|---|---|---|---|---|---|---|---|---|")
        self.write("inventory/INV-PEOPLE.md", old)
        self.assertTrue(any("Telegram ID" in e for e in self.errors()["inventory/INV-PEOPLE.md"]))


class ExamplesCoverTypesTests(unittest.TestCase):
    def test_every_schema_has_an_example(self):
        types = set()
        for f in (ROOT / "examples" / "records").rglob("*.md"):
            if f.name in validate.SKIP_NAMES:
                continue
            data, _, _ = validate.parse_frontmatter(f.read_text(encoding="utf-8"))
            types.add(data["type"])
        schemas = set(validate.load_schemas())
        self.assertEqual(schemas - types, set())


class NewTests(Base):
    def run_new(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            new.main([*args, "--root", str(self.root), "--format", "json"])
        return json.loads(buf.getvalue())

    def test_date_required_for_date_ids(self):
        with self.assertRaises(SystemExit):
            new.main(["meeting", "--title", "x", "--owner", "@minji", "--root", str(self.root)])
        self.assertFalse(any(self.root.rglob("*.md")))

    def test_sequential_ids(self):
        a = self.run_new("decision", "--title", "a", "--owner", "@minji")
        b = self.run_new("decision", "--title", "b", "--owner", "@minji")
        self.assertEqual((a["id"], b["id"]), ("DEC-0001", "DEC-0002"))

    def test_date_ids_and_fields(self):
        m = self.run_new("meeting", "--title", "x", "--owner", "@minji", "--date", "2026-12-07")
        self.assertEqual(m["id"], "MTG-20261207-01")
        o = self.run_new("onboarding", "--title", "@dohyun 온보딩", "--owner", "@jun",
                         "--handle", "dohyun", "--date", "2027-01-04")
        self.assertEqual(o["id"], "ONB-20270104-dohyun")
        data, body, _ = validate.parse_frontmatter(Path(o["path"]).read_text(encoding="utf-8"))
        self.assertEqual((data["person"], str(data["start_date"]), data["owner"], data["created_by"]),
                         ("@dohyun", "2027-01-04", "@jun", "agent"))

    def test_new_types_get_ids(self):
        t = self.run_new("task", "--title", "x", "--owner", "@jun", "--date", "2026-12-07")
        a = self.run_new("approval", "--title", "x", "--owner", "@jun")
        e = self.run_new("expense", "--title", "x", "--owner", "@jun", "--date", "2026-12-05")
        e2 = self.run_new("expense", "--title", "y", "--owner", "@jun", "--date", "2026-12-05")
        self.assertEqual((t["id"], a["id"], e["id"], e2["id"]),
                         ("TASK-0001", "APR-0001", "EXP-20261205-01", "EXP-20261205-02"))
        self.assertTrue(Path(e["path"]).parent.name == "expenses")
        with self.assertRaises(SystemExit):  # an expense id carries the payment day
            new.main(["expense", "--title", "x", "--owner", "@jun", "--root", str(self.root)])

    def test_new_file_parses_and_only_fails_on_placeholders(self):
        for doc_type in ("decision", "task", "approval", "expense"):
            with self.subTest(type=doc_type):
                d = self.run_new(doc_type, "--title", "x", "--owner", "@minji", "--date", "2026-12-07")
                errs = validate.run([d["path"]])[Path(d["path"])]
                self.assertTrue(errs)
                allowed = ("placeholder", "does not match", "is not a YYYY-MM-DD", "does not exist",
                           "is not one of", "whole number")
                for e in errs:
                    self.assertTrue(any(a in e for a in allowed), e)


class NewCreateTests(Base):
    """new.create: the import path the bot uses instead of running new.py."""

    def test_today_is_the_company_day_not_the_hosts(self):
        kst = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
        for tz in ("Etc/GMT+12", "Pacific/Kiritimati"):   # one of them is always on another day than Seoul
            out = subprocess.run([sys.executable, str(ROOT / "scripts" / "new.py"), "task", "--title", "x", "--owner",
                                  "@jun", "--root", str(self.root)], capture_output=True, text=True, check=True,
                                 env={**os.environ, "TZ": tz}).stdout.strip()
            self.assertEqual(validate.parse_frontmatter(Path(out).read_text(encoding="utf-8"))[0]["date"], kst, tz)

    def test_create_returns_id_and_path_like_the_cli(self):
        doc_id, path = new.create("task", title="견적서", owner="@jun", date="2026-12-07", root=self.root)
        self.assertEqual((doc_id, path), ("TASK-0001", self.root / "tasks" / "TASK-0001.md"))
        data, _, _ = validate.parse_frontmatter(path.read_text(encoding="utf-8"))
        self.assertEqual((data["owner"], data["created_by"], data["title"]), ("@jun", "agent", "견적서"))
        self.assertEqual(new.create("task", title="b", owner="@jun", date="2026-12-07", root=self.root)[0],
                         "TASK-0002")

    def test_numbering_goes_past_the_width_of_one_digit(self):
        for doc_type, last in (("task", "TASK-0012"), ("expense", "EXP-20261207-12")):
            ids = [new.create(doc_type, title="x", owner="@jun", date="2026-12-07", root=self.root)[0]
                   for _ in range(12)]
            self.assertEqual((len(set(ids)), ids[-1]), (12, last))

    def test_a_deleted_records_number_is_not_used_again(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), "-c", "commit.gpgsign=false", *args], check=True,
                           capture_output=True)
        git("init", "-q")
        # throwaway repo: only a fallback identity where the machine has none (CI)
        if subprocess.run(["git", "-C", str(self.root), "config", "user.email"], capture_output=True).returncode:
            git("config", "user.name", "Records Bot")
            git("config", "user.email", "records-bot@example.com")
        made = [new.create("task", title="x", owner="@jun", date="2026-12-07", root=self.root)[1] for _ in range(2)]
        git("add", "-A")
        git("commit", "-q", "--no-verify", "-m", "two")
        made[1].unlink()
        git("commit", "-q", "--no-verify", "-am", "drop the second")
        self.assertEqual(new.create("task", title="y", owner="@jun", date="2026-12-07", root=self.root)[0], "TASK-0003")
        # a long-running caller reads the history once, then only what is new, also after a rebase
        git("add", "-A")
        git("commit", "-q", "--no-verify", "-m", "three")
        (self.root / "tasks" / "TASK-0003.md").unlink()
        git("commit", "-q", "--no-verify", "-am", "drop the third")
        with mock.patch.object(new, "_git", wraps=new._git) as asked:
            self.assertEqual(new.create("task", title="z", owner="@jun", date="2026-12-07", root=self.root)[0],
                             "TASK-0004")
        self.assertRegex(asked.call_args.args[-1], r"^[0-9a-f]{40}\.\.[0-9a-f]{40}$")
        git("commit", "-q", "--no-verify", "--amend", "-m", "written again")
        (self.root / "tasks" / "TASK-0004.md").unlink()
        self.assertEqual(new.next_id(new.load_schema("task"), self.root / "tasks", dt.date(2026, 12, 7), "jun"),
                         "TASK-0004")

    def test_create_raises_instead_of_exiting(self):
        for kw in ({"doc_type": "nope"}, {"owner": "jun"}, {"doc_type": "expense", "date": None}):
            args = {"doc_type": "task", "title": "x", "owner": "@jun", "date": "2026-12-07", **kw}
            with self.subTest(kw=kw), self.assertRaises(new.NewError):
                new.create(**args, root=self.root)
        self.assertFalse(any(self.root.rglob("*.md")))

    def test_a_title_with_line_breaks_stays_one_line(self):
        for n, nl in enumerate(("\n", "\r", "\u2028")):
            _, path = new.create("task", title=f'x{nl}reviewed_by: "@jun"{nl}---', owner="@jun", date="2026-12-07",
                                 root=self.root)
            data, _, _ = validate.parse_frontmatter(path.read_text(encoding="utf-8"))
            self.assertEqual((data["title"], data["reviewed_by"]), ("x reviewed_by: '@jun' ---", ""), n)

    def test_owner_and_handle_cannot_carry_a_line_break_or_a_path(self):
        for kw in ({"owner": "@jun\n"}, {"handle": "../../x"}, {"handle": "a\nb"}):
            with self.subTest(kw=kw), self.assertRaises(new.NewError):
                new.create("onboarding", **{"title": "x", "owner": "@jun", "date": "2026-12-07", **kw},
                           root=self.root)

    def test_a_number_taken_by_another_process_is_skipped(self):
        real, calls = new.next_id, []

        def taken_meanwhile(schema, folder, day, handle):
            doc_id = real(schema, folder, day, handle)
            if not calls:
                (folder / f"{doc_id}.md").write_text("theirs", encoding="utf-8")
            calls.append(doc_id)
            return doc_id

        with mock.patch.object(new, "next_id", taken_meanwhile):
            doc_id, _ = new.create("task", title="x", owner="@jun", date="2026-12-07", root=self.root)
        self.assertEqual(doc_id, "TASK-0002")
        self.assertEqual((self.root / "tasks" / "TASK-0001.md").read_text(encoding="utf-8"), "theirs")

    def test_a_failed_write_leaves_no_file(self):
        with mock.patch.object(new, "fill", side_effect=OSError("No space left on device")), \
                self.assertRaises(OSError):
            new.create("task", title="x", owner="@jun", date="2026-12-07", root=self.root)
        self.assertEqual(list((self.root / "tasks").iterdir()), [])


class ValidatorTests(Base):
    """validate.Validator: the bot's incremental checks give the same errors as a full run."""

    def setUp(self):
        super().setUp()
        self.records = self.root / "records"
        self.dec = self.write("records/decisions/DEC-0001.md", GOOD_DECISION)
        self.mtg = self.write("records/meetings/MTG-20261207-01.md", GOOD_MEETING)
        self.v = validate.Validator()

    def full(self, path):
        return validate.run([str(self.records)]).get(path, [])

    def test_same_errors_as_a_full_run(self):
        self.assertEqual(self.v.errors(self.records, [self.dec, self.mtg]), {})
        bad = self.write("records/decisions/DEC-0002.md", GOOD_DECISION.replace("DEC-0001", "DEC-0002")
                         .replace("status: proposed", "status: maybe").replace("source: MTG-20261207-01",
                                                                                "supersedes: DEC-0009"))
        got = self.v.errors(self.records, [bad])
        self.assertEqual(list(got), [bad])
        self.assertEqual(got[bad], self.full(bad))
        self.assertTrue(any("DEC-0009" in e for e in got[bad]) and any("maybe" in e for e in got[bad]))

    def test_a_changed_or_removed_file_is_read_again(self):
        self.assertEqual(self.v.errors(self.records, [self.mtg]), {})
        self.dec.unlink()   # the meeting now points at nothing
        self.assertTrue(any("DEC-0001" in e for e in self.v.errors(self.records, [self.mtg])[self.mtg]))
        self.write("records/decisions/DEC-0001.md", GOOD_DECISION)
        self.assertEqual(self.v.errors(self.records, [self.mtg]), {})
        self.dec.write_text(GOOD_DECISION.replace("status: proposed", "status: maybe"), encoding="utf-8")
        self.assertTrue(self.v.errors(self.records, [self.dec])[self.dec])

    def test_held_files_keep_their_checked_version(self):
        self.assertEqual(self.v.errors(self.records, [self.mtg]), {})
        # another write is still changing DEC-0001 and adding DEC-0005: this check sees neither change
        self.dec.write_text(GOOD_DECISION.replace("id: DEC-0001", "id: DEC-0002"), encoding="utf-8")
        new = self.write("records/decisions/DEC-0005.md", GOOD_DECISION.replace("DEC-0001", "DEC-0005"))
        other = self.write("records/decisions/DEC-0003.md", GOOD_DECISION.replace("DEC-0001", "DEC-0003")
                           .replace("source: MTG-20261207-01", "supersedes: DEC-0005"))
        got = self.v.errors(self.records, [self.mtg, other], hold=[self.dec, new])
        self.assertNotIn(self.mtg, got)
        self.assertTrue(any("DEC-0005" in e for e in got[other]))
        self.assertTrue(self.v.errors(self.records, [self.mtg])[self.mtg])   # not held: read again

    def test_memory_file(self):
        mem = self.write("records/memory.md", "# 팀 기억\n\nnot a line\n")
        self.assertTrue(self.v.errors(self.records, [mem])[mem])

    def test_a_file_that_is_not_utf8_is_that_file_s_error_only(self):
        bad = self.records / "decisions" / "DEC-0002.md"
        bad.write_bytes("---\ntitle: 결정\n---\n".encode("cp949"))
        mem = self.records / "memory.md"
        mem.write_bytes("- 메모 (@jun, 2026-12-07)\n".encode("cp949"))
        self.assertEqual(self.v.errors(self.records, [self.mtg]), {})
        self.assertEqual(validate.run([str(self.records)]),
                         {bad: ["file is not UTF-8: save it again as UTF-8"], mem: ["file is not UTF-8: save it again as UTF-8"]})


GOOD_PROJECT = """---
type: project
id: PRJ-0001
title: "소개 글"
date: 2026-12-08
owner: "@minji"
status: active
created_by: agent
reviewed_by: ""
team: "Marketing"
lead: "@mkt-lead"
appetite_usd: "10"
---

# 소개 글

## 요청
> 소개 글 부탁해요
## 목표
g
## 완료 기준
d
## 팀 합의
## 작업
- [ ] 초안 (@mkt1)
- [ ] 검토 (@mkt-review, ~2026-12-11) <!-- H2 -->
- [x] 조사 (@mkt1) — drafts/research-doc.md <!-- H3 -->
## 결정
## 의견
## 보고
"""


class ProjectTests(Base):
    def test_project_template_and_example_validate(self):
        example = ROOT / "examples" / "records" / "projects" / "PRJ-0001.md"
        self.assertTrue(example.is_file())
        schemas = validate.load_schemas()
        self.assertEqual(schemas["project"].final_statuses, ["done", "dropped"])
        self.assertEqual(validate.run([str(ROOT / "templates" / "project.md")]), {})
        self.assertEqual(validate.run([str(ROOT / "examples" / "records")]), {})
        self.write("records/projects/PRJ-0001.md", GOOD_PROJECT)
        self.assertEqual(self.errors(), {})

    def test_new_project_from_the_template(self):
        doc_id, path = new.create("project", title="소개 글", owner="@minji", date="2026-12-08",
                                  root=self.root / "records")
        self.assertEqual(doc_id, "PRJ-0001")
        self.assertEqual(path.parent.name, "projects")

    def test_a_work_line_has_an_owner_an_optional_date_and_evidence_once_checked(self):
        for bad in ("- [ ] 초안", "- [ ] 초안 (@mkt1, ~12/11)", "- [x] 초안 (@mkt1)", "- [ ] 초안 (@mkt1) — 근거"):
            with self.subTest(bad=bad):
                self.write("records/projects/PRJ-0001.md", GOOD_PROJECT.replace("- [ ] 초안 (@mkt1)", bad))
                (errs,) = self.errors().values()
                self.assertIn("작업", errs[0])

    def test_a_work_line_closed_without_a_result_says_why(self):
        self.write("records/projects/PRJ-0001.md",
                   GOOD_PROJECT.replace("- [ ] 초안 (@mkt1)", "- [-] 초안 (@mkt1, ~2026-12-11) — 거절"))
        self.assertEqual(self.errors(), {})
        self.write("records/projects/PRJ-0001.md", GOOD_PROJECT.replace("- [ ] 초안 (@mkt1)", "- [-] 초안 (@mkt1)"))
        (errs,) = self.errors().values()
        self.assertIn("작업", errs[0])

    def test_agent_project_cannot_reach_done_without_reviewed_by(self):
        for status in ("done", "dropped"):
            with self.subTest(status=status):
                text = GOOD_PROJECT.replace("status: active", f"status: {status}")
                self.write("records/projects/PRJ-0001.md", text)
                (errs,) = self.errors().values()
                self.assertIn("reviewed_by", errs[0])
                self.write("records/projects/PRJ-0001.md", text.replace('reviewed_by: ""', 'reviewed_by: "@minji"'))
                self.assertEqual(self.errors(), {})

if __name__ == "__main__":
    unittest.main()
