"""Tests for scripts/mywork.py (내 할 일 view and weekly summary), on the shipped examples and small fixtures."""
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

import mywork  # noqa: E402
import report  # noqa: E402

EXAMPLES = ROOT / "examples" / "records"
DOCS = report.load(EXAMPLES)
MONDAY = dt.date(2026, 12, 14)


def doc(data, body=""):
    return {"path": Path(f"{data['id']}.md"), "data": data, "body": body}


def decision(i, date, status="accepted", **kw):
    return doc({"type": "decision", "id": f"DEC-{i:04d}", "title": f"결정 {i}", "date": date, "owner": "@minji",
                "status": status, "created_by": "human", "deciders": ["@minji"], **kw})


def ids(items):
    return [x["doc"] for x in items]


def run(*argv):
    out = io.StringIO()
    with redirect_stdout(out):
        mywork.main([str(EXAMPLES), "--today", "2026-12-14", *argv])
    return out.getvalue()


class WeekTests(unittest.TestCase):
    def test_week_starts_on_monday(self):
        self.assertEqual(mywork.week(dt.date(2026, 12, 14)), (dt.date(2026, 12, 14), dt.date(2026, 12, 20)))
        self.assertEqual(mywork.week(dt.date(2026, 12, 20)), (dt.date(2026, 12, 14), dt.date(2026, 12, 20)))
        self.assertEqual(mywork.week(dt.date(2026, 12, 16))[0], dt.date(2026, 12, 14))


class WeeklyTests(unittest.TestCase):
    def test_overdue_open_and_commitments_of_one_person(self):
        w = mywork.build_weekly(DOCS, MONDAY, "@jun")
        self.assertEqual(ids(w["overdue"]), ["EXT-20261203-01", "EXT-20261203-01", "TASK-0002"])
        self.assertEqual({x["company"] for x in w["overdue"] if x.get("ext")}, {"한빛정밀"})
        self.assertEqual(ids(w["open"]), ["TASK-0005", "TASK-0006"])      # open, by due date, done ones left out
        self.assertEqual(w["commitments"], [])
        self.assertTrue(all(x["owner"] == "@jun" for x in w["overdue"] + w["open"]))

    def test_commitments_are_external_promises_due_this_week(self):
        w = mywork.build_weekly(DOCS, MONDAY, "@seoyeon")
        self.assertEqual([(x["doc"], x["due"]) for x in w["commitments"]], [("EXT-20261203-01", "2026-12-17")])
        self.assertEqual(w["open"], [])                                    # not listed twice
        # a TASK made from an external meeting counts too, and the meeting's follow-up date
        docs = DOCS + [doc({"type": "task", "id": "TASK-0100", "title": "견적서 보내기", "date": "2026-12-10",
                            "owner": "@minji", "status": "open", "created_by": "human", "requested_by": "@minji",
                            "due": "2026-12-16", "source": "EXT-20261203-01"}),
                       doc({"type": "external-meeting", "id": "EXT-20261211-01", "title": "미팅", "date": "2026-12-11",
                            "owner": "@minji", "status": "final", "created_by": "human", "company": "가온",
                            "followup_due": "2026-12-18"})]
        w = mywork.build_weekly(docs, MONDAY, "@minji")
        self.assertEqual([(x["doc"], x["company"]) for x in w["commitments"]],
                         [("TASK-0100", "한빛정밀"), ("EXT-20261211-01", "가온")])
        self.assertNotIn("TASK-0100", ids(w["open"]))

    def test_the_teams_summary_has_no_line_of_a_leavers_record(self):
        docs = [doc({"type": "offboarding", "id": "OFF-20261231-jun", "title": "@jun", "owner": "@minji",
                     "status": "open"}, "- [ ] 노트북 반납 (@minji, ~2026-12-16)\n")]
        self.assertEqual(mywork.build_weekly(docs, MONDAY, None)["open"], [])
        self.assertEqual(ids(mywork.build_weekly(docs, MONDAY, "@minji")["open"]), ["OFF-20261231-jun"])

    def test_last_weeks_decisions_with_changes(self):
        docs = [decision(1, "2026-12-01", "superseded", superseded_by="DEC-0004"),
                decision(2, "2026-12-02"),
                decision(3, "2026-12-07", "proposed"),
                decision(4, "2026-12-09", supersedes="DEC-0001"),
                decision(5, "2026-12-13", amends=["DEC-0002"]),
                decision(6, "2026-12-14")]                                  # this week: next Monday's summary
        w = mywork.build_weekly(docs, MONDAY, "@jun")                       # decisions are team-wide
        self.assertEqual(ids(w["decisions"]), ["DEC-0003", "DEC-0004", "DEC-0005"])
        self.assertEqual(w["decisions"][1]["changes"], [{"doc": "DEC-0001", "how": "supersedes", "title": "결정 1"}])
        text = mywork.weekly_markdown(w, MONDAY, "@jun")
        self.assertIn("## 지난주 결정 12/7~12/13 (3)", text)
        self.assertIn("- DEC-0003 결정 3 (제안, 12/7)", text)
        self.assertIn("- DEC-0004 결정 4 (확정, 12/9) · DEC-0001 결정 1 대체", text)
        self.assertIn("- DEC-0005 결정 5 (확정, 12/13) · DEC-0002 결정 2 일부 변경", text)

    def test_text_formats(self):
        md = run("--weekly", "--owner", "@jun")
        self.assertTrue(md.startswith("# 주간 정리 12/14~12/20 · @jun\n"))
        self.assertIn("## 밀린 업무 (3)", md)
        self.assertIn("- TASK-0002 월별", md)                             # one person: no handle on each line
        self.assertNotIn("## 이번 주 약속", md)                             # empty sections are left out
        team = run("--weekly")
        self.assertIn("- @seoyeon EXT-20261203-01 PoC용 QR 라벨 30장 출력 방법 확인 (~2026-12-17) · 한빛정밀", team)
        self.assertIn("**주간 정리", run("--weekly", "--owner", "@jun", "--format", "discord"))
        data = json.loads(run("--weekly", "--owner", "@jun", "--format", "json"))
        self.assertEqual((data["week_start"], data["week_end"]), ("2026-12-14", "2026-12-20"))
        self.assertEqual(set(data) - {"today", "owner", "week_start", "week_end"},
                         {"overdue", "commitments", "open", "decisions"})

    def test_nothing_to_say(self):
        w = mywork.build_weekly([], MONDAY, "@hana")
        self.assertEqual(mywork.weekly_markdown(w, MONDAY, "@hana").splitlines()[-1], "이번 주 챙길 것이 없습니다.")


class ViewTests(unittest.TestCase):
    def test_today_week_approvals_drafts(self):
        v = mywork.build(DOCS, MONDAY, "@jun", EXAMPLES)
        self.assertEqual(ids(v["today_tasks"]), ["EXT-20261203-01", "EXT-20261203-01", "TASK-0002"])
        self.assertEqual(ids(v["week"]), ["TASK-0005"])                     # TASK-0006 is due after Sunday
        self.assertEqual(v["approvals"], [])
        self.assertEqual(ids(v["review"]), ["DEC-0003", "ONB-20270104-dohyun"])
        minji = mywork.build(DOCS, MONDAY, "@minji", EXAMPLES)
        self.assertEqual(ids(minji["approvals"]), ["APR-0002"])
        seo = mywork.build(DOCS, MONDAY, "@seoyeon", EXAMPLES)
        self.assertEqual(ids(seo["today_expenses"]), ["EXP-20261211-01"])

    def test_every_section_shows_even_when_empty(self):
        text = run("--owner", "@minji")
        self.assertTrue(text.startswith("# 내 할 일 2026-12-14 · @minji\n"))
        for head in ("## 오늘 (1)", "## 이번 주 ~12/20 (0)", "## 승인할 것 (1)", "## 남은 초안 (0)"):
            self.assertIn(head, text)
        self.assertIn("- 없음", text)
        self.assertIn("- APR-0002 한빛정밀 현장과 같은 기종의 시험용 태블릿 2대 1,100,000원 (@seoyeon 요청", text)

    def test_mail_drafts_of_my_records_in_the_last_two_weeks(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        shutil.copytree(EXAMPLES, tmp / "records")
        drafts = tmp / "drafts"
        drafts.mkdir()
        head = '---\nsource: {src}\nto: "박상훈 팀장 (한빛정밀)"\nsubject: "{subject}"\nstatus: {status}\n---\n\n본문\n'
        (drafts / "EXT-20261203-01-mail.md").write_text(head.format(src="EXT-20261203-01", subject="미팅 감사",
                                                                    status="draft"), encoding="utf-8")
        (drafts / "TASK-0002-mail.md").write_text(head.format(src="TASK-0002", subject="범위", status="draft"),
                                                  encoding="utf-8")
        (drafts / "TASK-0005-mail.md").write_text(head.format(src="TASK-0005", subject="계정", status="sent"),
                                                  encoding="utf-8")
        (drafts / "slack-20261201-old-mail.md").write_text(head.format(src="slack", subject="옛날", status="draft"),
                                                           encoding="utf-8")
        chat = head.format(src="slack-20261211-quote", subject="견적", status="draft").replace("---\n\n", 'owner: "@jun"\n---\n\n')
        (drafts / "slack-20261211-quote-mail.md").write_text(chat, encoding="utf-8")   # asked in chat, no record
        docs = report.load(tmp / "records")
        jun = mywork.build(docs, MONDAY, "@jun", tmp / "records")["mail_drafts"]
        self.assertEqual([x["path"] for x in jun],    # its record is @jun's (12/7); the chat draft names @jun
                         ["drafts/TASK-0002-mail.md", "drafts/slack-20261211-quote-mail.md"])
        minji = mywork.build(docs, MONDAY, "@minji", tmp / "records")["mail_drafts"]
        self.assertEqual([x["subject"] for x in minji], ["미팅 감사"])     # the EXT of 12/3 is @minji's
        later = mywork.build(docs, dt.date(2026, 12, 18), "@minji", tmp / "records")["mail_drafts"]
        self.assertEqual(later, [])                                        # 15 days on, no longer listed
        text = mywork.to_markdown(mywork.build(docs, MONDAY, "@jun", tmp / "records"), MONDAY, "@jun")
        self.assertIn("- `drafts/TASK-0002-mail.md` 범위 (받는 사람: 박상훈 팀장 (한빛정밀))", text)

    def test_read_only(self):
        before = {p: p.stat().st_mtime_ns for p in EXAMPLES.rglob("*")}
        run("--owner", "@jun", "--format", "json")
        run("--weekly", "--format", "slack")
        self.assertEqual({p: p.stat().st_mtime_ns for p in EXAMPLES.rglob("*")}, before)


if __name__ == "__main__":
    unittest.main()
