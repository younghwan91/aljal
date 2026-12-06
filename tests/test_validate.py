"""Tests for scripts/validate.py and scripts/new.py (stdlib unittest)."""
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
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


class FrontmatterTests(unittest.TestCase):
    def test_lists_inline_and_block(self):
        data, _, _ = validate.parse_frontmatter(GOOD_MEETING)
        self.assertEqual(data["attendees"], ["@minji", "@jun"])
        self.assertEqual(data["decisions"], ["DEC-0001"])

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
        files = [f for f in files if f.name != "README.md"]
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


class RegisterTests(Base):
    def test_table_cells_are_checked(self):
        self.write("inventory/INV-SAAS.md", SAAS)
        errs = " | ".join(self.errors()["inventory/INV-SAAS.md"])
        self.assertIn("'갱신일' cell '다음 달쯤'", errs)
        self.assertIn("'관리자' cell 'jun'", errs)
        self.assertIn("row 2: needs exactly 8 cells", errs)


class ShippedFilesTests(unittest.TestCase):
    def test_templates_and_examples_pass(self):
        paths = [str(ROOT / p) for p in ("templates", "examples") if (ROOT / p).exists()]
        errors = validate.run(paths)
        self.assertEqual({str(k): v for k, v in errors.items()}, {})

    def test_every_schema_has_a_template(self):
        for s in (ROOT / "schemas").glob("[!_]*.schema.json"):
            name = s.name.removesuffix(".schema.json")
            self.assertTrue((ROOT / "templates" / f"{name}.md").exists(), name)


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

    def test_new_file_parses_and_only_fails_on_placeholders(self):
        d = self.run_new("decision", "--title", "x", "--owner", "@minji")
        errs = validate.run([d["path"]])[Path(d["path"])]
        self.assertTrue(errs)
        allowed = ("placeholder", "does not match", "is not a YYYY-MM-DD", "does not exist")
        for e in errs:
            self.assertTrue(any(a in e for a in allowed), e)


if __name__ == "__main__":
    unittest.main()
