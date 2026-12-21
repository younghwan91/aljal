"""Tests for scripts/prep.py (pre-meeting brief from the records index)."""
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import index  # noqa: E402
import prep  # noqa: E402
import search  # noqa: E402

EXAMPLES = ROOT / "examples" / "records"
TODAY = dt.date(2026, 12, 8)


def doc(type_, id_, title, date, status, fields="", body=""):
    return (f"---\ntype: {type_}\nid: {id_}\ntitle: \"{title}\"\ndate: {date}\nowner: \"@minji\"\n"
            f"status: {status}\ncreated_by: human\nreviewed_by: \"\"\n{fields}---\n\n# {title}\n\n{body}")


def ext(id_, date, company, counterparts, body, status="final", extra=""):
    people = ", ".join(json.dumps(c, ensure_ascii=False) for c in counterparts)
    return doc("external-meeting", id_, f"{company} · 미팅", date, status,
               f"company: \"{company}\"\ncounterparts: [{people}]\nattendees: [\"@minji\"]\n{extra}", body)


def decision(id_, title, date, status, extra=""):
    return doc("decision", id_, title, date, status, f"deciders: [\"@minji\"]\n{extra}",
               f"## 결정\n\n{title}\n")


def task(id_, title, status, due, source, body=""):
    return doc("task", id_, title, "2026-11-25", status,
               f"requested_by: \"@minji\"\ndue: {due}\nsource: {source}\n", f"## 할 일\n\n{body or title}\n")


RECORDS = {
    # the latest meeting with 한빛정밀: promises, one done
    "external-meetings/EXT-20261201-01.md": ext(
        "EXT-20261201-01", "2026-12-01", "(주)한빛정밀", ["박상훈 (생산기술팀 팀장)", "이수진 (품질보증팀 대리)"],
        "## 우리가 약속한 것\n\n- [x] 견적서 초안 (@minji, ~2026-12-03)\n"
        "- [ ] 데이터 삭제 기준 문서 (@jun, ~2026-12-05)\n\n"
        "## 다음 단계\n\n- [ ] PoC 일정 제안 (@minji, ~2026-12-10)\n", extra="followup_due: 2026-12-10\n"),
    # an old one with the same company, written without (주): older than --days, its promise still open
    "external-meetings/EXT-20260310-01.md": ext(
        "EXT-20260310-01", "2026-03-10", "한빛 정밀", ["박상훈 (팀장)"],
        "## 우리가 약속한 것\n\n- [ ] 레퍼런스 고객 소개 (@minji, ~2026-03-20)\n"),
    # another company with a 김 대표
    "external-meetings/EXT-20261120-01.md": ext(
        "EXT-20261120-01", "2026-11-20", "스타랩", ["김민수 (대표)"], "## 다음 단계\n\n- [ ] 데모 (@jun, ~2026-12-20)\n"),
    "external-meetings/EXT-20261115-01.md": ext(
        "EXT-20261115-01", "2026-11-15", "오션", ["김철수 (대표)"], "## 다음 단계\n\n- [ ] 견적 (@minji, ~2026-12-01)\n"),
    # internal meeting named after the customer: its decisions and tasks count
    "meetings/MTG-20261125-01.md": doc(
        "meeting", "MTG-20261125-01", "한빛정밀 PoC 준비 회의", "2026-11-25", "final",
        "attendees: [\"@minji\", \"@jun\"]\ndecisions: [DEC-0001]\ntasks: [TASK-0001, TASK-0002]\n",
        "## 액션아이템\n\n- [ ] 사본 줄은 TASK가 추적한다 (@jun, ~2026-11-30)\n"),
    # a weekly meeting that only mentions the customer once: listed, its other work is not pulled in
    "meetings/MTG-20261130-01.md": doc(
        "meeting", "MTG-20261130-01", "주간 회의", "2026-11-30", "final",
        "attendees: [\"@minji\", \"@jun\"]\ndecisions: [DEC-0009]\n",
        "## 논의\n\n- 한빛정밀 후속은 EXT-20261201-01 참고.\n- 사무실 이사 논의.\n\n## 액션아이템\n\n"
        "- [ ] 한빛정밀 PoC 계약서 검토 (@minji, ~2026-12-04)\n- [ ] 사무실 이사 견적 (@jun, ~2026-12-09)\n"),
    # supersedes chain: 0001 -> 0002 (0001 still says accepted: a person forgot to mark it) -> 0010
    "decisions/DEC-0001.md": decision("DEC-0001", "PoC는 4주로 한다", "2026-11-25", "accepted",
                                      "source: MTG-20261125-01\n"),
    "decisions/DEC-0002.md": decision("DEC-0002", "PoC는 6주로 한다", "2026-11-28", "superseded",
                                      "supersedes: DEC-0001\nsuperseded_by: DEC-0010\n"),
    "decisions/DEC-0010.md": decision("DEC-0010", "PoC는 8주로 한다", "2026-12-02", "accepted",
                                      "supersedes: DEC-0002\n"),
    # tied by source; amended by 0004 (accepted) and 0005 (proposed)
    "decisions/DEC-0003.md": decision("DEC-0003", "데이터는 계약 종료 90일 뒤 삭제", "2026-12-01", "accepted",
                                      "source: EXT-20261201-01\n"),
    "decisions/DEC-0004.md": decision("DEC-0004", "백업은 30일 뒤 삭제", "2026-12-03", "accepted",
                                      "amends: [DEC-0003]\n"),
    "decisions/DEC-0005.md": decision("DEC-0005", "사진은 60일 뒤 삭제", "2026-12-04", "proposed",
                                      "amends: [DEC-0003]\n"),
    # tied by text; it amends 0006, which comes with it although nothing ties 0006 directly
    "decisions/DEC-0006.md": decision("DEC-0006", "견적은 좌석제로 낸다", "2026-11-01", "accepted"),
    "decisions/DEC-0007.md": decision("DEC-0007", "한빛정밀은 공장 단위 할인", "2026-12-02", "accepted",
                                      "amends: [DEC-0006]\n"),
    # tied, but rejected
    "decisions/DEC-0008.md": decision("DEC-0008", "한빛정밀 무료 PoC", "2026-12-01", "rejected",
                                      "source: EXT-20261201-01\n"),
    # the weekly meeting's own decision: not about the customer
    "decisions/DEC-0009.md": decision("DEC-0009", "사무실을 옮긴다", "2026-11-30", "accepted",
                                      "source: MTG-20261130-01\n"),
    # marked superseded, its replacement still proposed
    "decisions/DEC-0011.md": decision("DEC-0011", "한빛정밀 담당은 @minji", "2026-11-02", "superseded",
                                      "superseded_by: DEC-0012\n"),
    "decisions/DEC-0012.md": decision("DEC-0012", "담당을 @jun으로", "2026-12-05", "proposed",
                                      "supersedes: DEC-0011\n"),
    "tasks/TASK-0001.md": task("TASK-0001", "PoC 계정 만들기", "doing", "2026-12-04", "MTG-20261125-01"),
    "tasks/TASK-0002.md": task("TASK-0002", "PoC 범위 문서", "done", "2026-11-30", "MTG-20261125-01"),
    "tasks/TASK-0003.md": task("TASK-0003", "QR 라벨 주문", "open", "2026-12-15", "slack", "한빛정밀 PoC용"),
    "tasks/TASK-0004.md": task("TASK-0004", "삭제 기준 문서 다듬기", "blocked", "2026-12-12", "DEC-0003"),
    "tasks/TASK-0005.md": task("TASK-0005", "이사 업체 고르기", "open", "2026-12-10", "MTG-20261130-01"),
    "tasks/TASK-0006.md": task("TASK-0006", "회신 메일", "proposed", "2026-12-09", "slack", "EXT-20261201-01 회신"),
}


class Base(unittest.TestCase):
    tokenizer = "trigram"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "records"
        for rel, text in RECORDS.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text, encoding="utf-8")
        self.db = Path(self.tmp.name) / "index.db"
        result = index.build(self.root, self.db, tokenizer=self.tokenizer)
        self.assertEqual(result["warnings"], [])
        self.con = search.connect(self.db)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def brief(self, query, days=prep.DEFAULT_DAYS):
        return prep.brief(self.con, query, TODAY, days)


class CompanyBriefTests(Base):
    def setUp(self):
        super().setUp()
        self.b = self.brief("한빛정밀")

    def test_meetings_direct_and_mention_newest_first(self):
        b = self.b
        self.assertTrue(b["found"])
        self.assertEqual(b["companies"], ["(주)한빛정밀"])
        self.assertEqual([(m["id"], m["match"]) for m in b["meetings"]],
                         [("EXT-20261201-01", "direct"), ("MTG-20261130-01", "mention"),
                          ("MTG-20261125-01", "direct")])
        ext_ = b["meetings"][0]
        self.assertEqual(ext_["counterparts"], ["박상훈 (생산기술팀 팀장)", "이수진 (품질보증팀 대리)"])
        self.assertEqual(ext_["followup_due"], "2026-12-10")
        self.assertIn("한빛정밀", b["meetings"][1]["snippet"])
        # --days limits the list only; the old meeting is counted
        self.assertEqual([m["id"] for m in b["older_meetings"]], ["EXT-20260310-01"])
        self.assertEqual(b["older_count"], 1)

    def test_supersedes_chain_ends_at_the_newest_accepted(self):
        d = {x["id"]: x for x in self.b["decisions"]}
        self.assertIn("DEC-0010", d)
        self.assertNotIn("DEC-0001", d)       # accepted on paper, but replaced
        self.assertNotIn("DEC-0002", d)
        self.assertEqual(d["DEC-0010"]["replaces"], ["DEC-0002", "DEC-0001"])
        # DEC-0001 still says accepted: the brief says which record to fix
        self.assertEqual(self.b["stale"], [{"id": "DEC-0001", "title": "PoC는 4주로 한다", "by": "DEC-0010"}])
        self.assertIn("- DEC-0001 PoC는 4주로 한다: DEC-0010로 대체됐는데 아직 accepted", prep.to_text(self.b))

    def test_amends_come_together(self):
        d = {x["id"]: x for x in self.b["decisions"]}
        self.assertEqual([a["id"] for a in d["DEC-0003"]["amended_by"]], ["DEC-0004"])
        self.assertIn("DEC-0004", d)
        self.assertEqual(d["DEC-0004"]["amends"][0]["id"], "DEC-0003")
        self.assertTrue(d["DEC-0004"]["amends"][0]["in_force"])
        self.assertEqual(d["DEC-0003"]["proposed_changes"],
                         [{"id": "DEC-0005", "title": "사진은 60일 뒤 삭제", "kind": "amends"}])
        # DEC-0007 names the customer; the decision it amends comes with it
        self.assertIn("DEC-0007", d)
        self.assertIn("DEC-0006", d)
        self.assertEqual([a["id"] for a in d["DEC-0006"]["amended_by"]], ["DEC-0007"])

    def test_rejected_and_unrelated_decisions_stay_out(self):
        ids = {x["id"] for x in self.b["decisions"] + self.b["proposed"] + self.b["replaced"]}
        self.assertNotIn("DEC-0008", ids)     # rejected
        self.assertNotIn("DEC-0009", ids)     # the weekly meeting's office decision
        self.assertEqual([x["id"] for x in self.b["decisions"]],
                         ["DEC-0004", "DEC-0010", "DEC-0007", "DEC-0003", "DEC-0006"])

    def test_proposed_and_replaced(self):
        self.assertEqual([x["id"] for x in self.b["proposed"]], ["DEC-0012", "DEC-0005"])
        self.assertEqual(self.b["replaced"], [{"id": "DEC-0011", "title": "한빛정밀 담당은 @minji",
                                               "date": "2026-11-02", "path": self.b["replaced"][0]["path"],
                                               "by": ["DEC-0012"]}])

    def test_open_tasks(self):
        tasks = {t["id"]: t for t in self.b["tasks"]}
        # listed in the PoC meeting, named in text, sourced from a tied decision, mentioning the EXT
        self.assertEqual(list(tasks), ["TASK-0001", "TASK-0006", "TASK-0004", "TASK-0003"])
        self.assertEqual(tasks["TASK-0001"]["late_days"], 4)
        self.assertNotIn("late_days", tasks["TASK-0003"])
        # done tasks and the weekly meeting's other work stay out
        self.assertNotIn("TASK-0002", tasks)
        self.assertNotIn("TASK-0005", tasks)

    def test_action_items(self):
        items = [(x["doc"], x["what"], x.get("late_days")) for x in self.b["action_items"]]
        self.assertEqual(items, [
            ("EXT-20260310-01", "레퍼런스 고객 소개", 263),
            ("MTG-20261130-01", "한빛정밀 PoC 계약서 검토", 4),
            ("EXT-20261201-01", "데이터 삭제 기준 문서", 3),
            ("EXT-20261201-01", "PoC 일정 제안", None),
        ])
        # checked lines, the weekly meeting's other lines, and copies tracked by TASKs stay out
        self.assertNotIn("사무실 이사 견적", str(items))
        self.assertNotIn("사본 줄", str(items))
        self.assertEqual(self.b["action_items"][2]["section"], "우리가 약속한 것")

    def test_text(self):
        text = prep.to_text(self.b)
        self.assertIn("# 한빛정밀 미팅 준비 · 2026-12-08", text)
        self.assertIn("- DEC-0010 PoC는 8주로 한다 (2026-12-02) · 대체: DEC-0002, DEC-0001", text)
        self.assertIn("  - 일부 변경됨: DEC-0004 백업은 30일 뒤 삭제", text)
        self.assertIn("  - 바꾸자는 제안: DEC-0005 사진은 60일 뒤 삭제 (일부 변경)", text)
        self.assertIn("- TASK-0001 PoC 계정 만들기 (@minji, ~2026-12-04, doing, 4일 지남)", text)
        self.assertIn("- 그 전 1건: EXT-20260310-01 (2026-03-10)", text)


class NameTests(Base):
    def test_person_by_surname_and_role(self):
        for q in ("박팀장", "박 팀장님", "박상훈", "박상훈 팀장"):
            with self.subTest(q=q):
                b = self.brief(q)
                self.assertEqual(b["companies"], ["(주)한빛정밀"])
                self.assertIn("EXT-20261201-01", [m["id"] for m in b["meetings"]])

    def test_company_inside_a_longer_query(self):
        self.assertEqual(self.brief("한빛정밀 미팅")["companies"], ["(주)한빛정밀"])

    def test_two_kims(self):
        b = self.brief("김대표")
        self.assertEqual((b["companies"], b["people"]), (["스타랩", "오션"], ["김민수 (대표)", "김철수 (대표)"]))
        self.assertIn("회사: 스타랩, 오션 (둘 이상: 어느 쪽인지 확인)", prep.to_text(b))
        b = self.brief("김민수 대표님")
        self.assertEqual((b["companies"], b["people"]), (["스타랩"], ["김민수 (대표)"]))
        self.assertEqual([m["id"] for m in b["meetings"]], ["EXT-20261120-01"])
        self.assertEqual([x["what"] for x in b["action_items"]], ["데모"])
        self.assertEqual(b["decisions"], [])

    def test_person_names(self):
        self.assertEqual(prep.person_names("박상훈 (생산기술팀 팀장)"), {"박상훈", "박상훈팀장", "박팀장"})
        self.assertEqual(prep.person_names("남궁민수 (이사)"), {"남궁민수", "남궁민수이사", "남이사", "남궁이사"})
        self.assertEqual(prep.person_names("이수진"), {"이수진"})


class NothingFoundTests(Base):
    def test_nothing_found(self):
        b = self.brief("하늘전자")
        self.assertFalse(b["found"])
        for k in ("meetings", "older_meetings", "decisions", "proposed", "replaced", "stale", "tasks",
                  "action_items", "companies", "people"):
            self.assertEqual(b[k], [], k)
        self.assertIn("찾지 못했습니다", prep.to_text(b))

    def test_empty_query(self):
        with self.assertRaises(search.SearchError):
            self.brief("  ")


class CliTests(Base):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = prep.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_json(self):
        code, out, _ = self.run_cli("한빛정밀", "--json", "--today", "2026-12-08", "--days", "5", "--db", str(self.db))
        self.assertEqual(code, 0)
        b = json.loads(out)
        self.assertEqual((b["since"], [m["id"] for m in b["meetings"]]), ("2026-12-03", []))
        self.assertEqual(b["older_count"], 4)
        self.assertTrue(b["found"])

    def test_text_nothing_found(self):
        code, out, _ = self.run_cli("하늘전자", "--today", "2026-12-08", "--db", str(self.db))
        self.assertEqual(code, 0)
        self.assertIn("찾지 못했습니다", out)

    def test_missing_index(self):
        code, _, err = self.run_cli("한빛정밀", "--db", str(Path(self.tmp.name) / "none.db"))
        self.assertEqual(code, 2)
        self.assertIn("index.py", err)


class LikeOnlyTests(CompanyBriefTests):
    """SQLite without the trigram tokenizer: search.py falls back to LIKE, the brief is the same."""
    tokenizer = "none"


class ExampleTests(unittest.TestCase):
    def test_shipped_examples(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "index.db"
            index.build(EXAMPLES, db)
            con = search.connect(db)
            b = prep.brief(con, "한빛정밀", TODAY)
            con.close()
        self.assertEqual([(m["id"], m["match"]) for m in b["meetings"]],
                         [("MTG-20261207-01", "mention"), ("EXT-20261203-01", "direct")])
        self.assertEqual(b["decisions"], [])          # the weekly meeting's DEC-0001/0002 are not about it
        self.assertEqual([d["id"] for d in b["proposed"]], ["DEC-0003"])
        self.assertEqual(b["tasks"], [])              # TASK-0004 is done
        self.assertEqual(len(b["action_items"]), 5)   # the EXT's unchecked promises and next steps



class InMemoryBriefTests(CompanyBriefTests):
    """prep.brief_docs: the bot passes its in-memory records; the brief is the same as from the index."""

    def brief(self, query, days=prep.DEFAULT_DAYS):
        return prep.brief_docs(index.load_docs(self.root)[0], query, TODAY, days)

    def test_same_as_the_index(self):
        for q in ("한빛정밀", "김대표", "박팀장", "없는회사"):
            with self.subTest(q=q):
                self.assertEqual(self.brief(q), prep.brief(self.con, q, TODAY))


class InMemoryNameTests(NameTests):
    brief = InMemoryBriefTests.brief


if __name__ == "__main__":
    unittest.main()
