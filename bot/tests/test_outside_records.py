"""The outside-text mark goes with a record: whoever reads a record whose body has `cards.OUTSIDE_LINE` has read
outside text (repo_tools.reads_outside, agent.Toolbox._heard_from)."""
import datetime as dt
import subprocess
import unittest
from unittest import mock

from bot import cards, repo_tools, team_notes
from bot.agent import PendingQuestions, RunContext, Toolbox, call_tool
from bot.config import load_app_config
from bot.people import People
from bot.store import RecordStore, ScriptError
from bot.tests import fakes

NOTE = "한빛정밀 견적은 부가세 별도로 받는다"
TOOLS = frozenset({"team_note", "search", "suggest", "prep_meeting", "read_file", "glob", "grep", "create_record",
                   "list_open_items"})


class OutsideRecordTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.real_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.config = load_app_config(self.root)
        self.clean = self.decision("바다상사 단가 유지", self.box())
        self.marked = self.decision("한빛정밀 단가 인상", self.box(staff="@web", outside_read=True))
        self.assertTrue(cards.outside(self.store.read(self.marked)[1]))
        self.assertFalse(cards.outside(self.store.read(self.clean)[1]))

    def box(self, **kw) -> Toolbox:
        kw = {"staff": "@sec-lead", "team": "Secretary", "allowed": TOOLS, "source": "person", **kw}
        ctx = RunContext(flow="ask" if kw["staff"] is None else "staff", requester="@jun", requester_user="U0JUN",
                         channel="D1", thread=None, today=dt.date(2026, 12, 21), **kw)
        return Toolbox(self.store, self.people, self.config, ctx, PendingQuestions(), ask_timeout=1)

    def decision(self, title: str, box: Toolbox) -> str:
        out, err = call_tool(box, self.root, "create_record", {
            "type": "decision", "title": title, "owner": "@jun", "date": "2026-12-20",
            "fields": {"deciders": ["@jun"]}, "body": f"# {title}\n\n## 배경\n\n{title} 이야기\n\n## 선택지\n\n- 없음\n\n## 결정\n\n{title}\n\n"
                    "## 영향\n\n- 없음\n"})
        self.assertFalse(err, out)
        return box.ctx.created[-1]

    def path(self, doc_id: str) -> str:
        return self.store.path_of(doc_id).relative_to(self.root).as_posix()

    def marks(self, name: str, args: dict, box: Toolbox | None = None) -> bool:
        """Whether the call marks a fresh conversation; it has to work."""
        box = box or self.box()
        out, err = call_tool(box, self.root, name, args)
        self.assertFalse(err, out)
        return box.ctx.outside_read

    def sql(self, statement: str) -> bool:
        return self.marks("search", {"sql": statement})

    def test_a_note_after_reading_a_marked_record_waits_for_a_person(self):
        for name, args in (("read_file", {"path": self.path(self.marked)}), ("grep", {"pattern": "한빛정밀"}),
                           ("search", {"query": "한빛정밀"}), ("prep_meeting", {"counterpart": "한빛정밀"})):
            with self.subTest(name):
                box = self.box()
                out, err = call_tool(box, self.root, name, args)
                self.assertFalse(err, out)
                self.assertIn(self.marked, out + str(args))
                out, err = call_tool(box, self.root, "team_note", {"text": NOTE})
                self.assertFalse(err, out)
                self.assertIn("not saved yet", out)
                self.assertEqual(box.ctx.notes, [NOTE])
                self.assertFalse((self.root / team_notes.path("Secretary")).exists())

    def test_a_record_without_the_line_does_not_mark(self):
        for name, args in (("read_file", {"path": self.path(self.clean)}), ("grep", {"pattern": "바다상사"}),
                           ("search", {"query": "바다상사"}), ("prep_meeting", {"counterpart": "바다상사"}),
                           ("search", {"query": "없는말이에요"}), ("glob", {"pattern": "records/**/*.md"})):
            with self.subTest(name, args=args):
                self.assertFalse(self.marks(name, args))

    def test_a_part_of_a_marked_file_marks_and_a_failed_read_does_not(self):
        self.assertTrue(self.marks("read_file", {"path": self.path(self.marked), "limit": 1}))
        box = self.box(deny=("records/decisions",))
        _, err = call_tool(box, self.root, "read_file", {"path": self.path(self.marked)})
        self.assertTrue(err)
        self.assertFalse(box.ctx.outside_read)

    def test_grep_checks_each_record_once(self):
        with mock.patch.object(repo_tools, "_holds_line", return_value=False) as holds:
            self.marks("grep", {"pattern": "단가"})
        self.assertEqual(holds.call_count, 2)

    def test_sql_that_names_a_marked_record_marks(self):
        for q in (f"SELECT id, status FROM docs WHERE id = '{self.marked}'", "SELECT path FROM docs",
                  "SELECT * FROM docs", "SELECT title FROM docs"):
            with self.subTest(q):
                self.assertTrue(self.sql(q))

    def test_sql_text_that_cannot_be_told_marks(self):
        for q in ("SELECT substr(body, 1, 40) AS b FROM docs", "SELECT group_concat(title) AS t FROM docs",
                  # the row names a clean record, the text is another's
                  f"SELECT a.id, b.body FROM docs a, docs b WHERE a.id = '{self.clean}' AND b.id = '{self.marked}'"):
            with self.subTest(q):
                self.assertTrue(self.sql(q))

    def test_sql_over_clean_records_and_aggregates_do_not_mark(self):
        for q in ("SELECT count(*) AS n, max(date) AS d FROM docs",
                  "SELECT type, status, owner, count(*) AS n FROM docs WHERE type = 'decision' GROUP BY 1, 2, 3",
                  "SELECT substr(date, 1, 7) AS month, count(*) AS n FROM docs WHERE date IS NOT NULL GROUP BY 1",
                  f"SELECT * FROM docs WHERE id = '{self.clean}'",
                  f"SELECT id, substr(body, 1, 40) AS b FROM docs WHERE id = '{self.clean}'",
                  "SELECT id FROM docs WHERE id = 'x'"):
            with self.subTest(q):
                self.assertFalse(self.sql(q))

    def test_sql_marks_nothing_while_no_record_has_the_line(self):
        self.store.path_of(self.marked).unlink()
        self.store.refresh()
        self.assertFalse(self.sql("SELECT substr(body, 1, 40) AS b FROM docs"))

    def test_an_older_records_repo_marks_the_same(self):
        """Its scripts run as subprocesses: the same results come as text."""
        gone = mock.Mock(side_effect=ScriptError("old"))
        with mock.patch.multiple(self.store, search=gone, search_sql=gone, prep=gone):
            self.assertTrue(self.marks("search", {"query": "한빛정밀"}))
            self.assertFalse(self.marks("search", {"query": "바다상사"}))
            self.assertTrue(self.marks("prep_meeting", {"counterpart": "한빛정밀"}))
            self.assertTrue(self.sql("SELECT substr(body, 1, 40) AS b FROM docs"))

    def test_a_brief_marks_for_a_meeting_it_only_counts(self):
        """Five older meetings are listed; the people of the others still show."""
        for n in range(7):
            fakes.write_record(self.root, "external-meetings", {
                "type": "external-meeting", "id": f"EXT-2025010{n + 1}-01", "title": f"미팅 {n}", "owner": "@jun",
                "date": f"2025-01-0{n + 1}", "status": "final", "company": "새벽물산",
                "counterparts": ["나쁜말 (팀장)"] if n == 0 else ["김하나 (팀장)"]},
                body=(cards.OUTSIDE_LINE if n == 0 else "메모") + "\n", commit=False)
        self.store.refresh()
        self.assertFalse(self.marks("prep_meeting", {"counterpart": "새벽물산"}))   # nothing of it shows
        self.assertTrue(self.marks("prep_meeting", {"counterpart": "나쁜말"}))

    def test_suggest_marks_when_its_newest_expense_has_the_line(self):
        for day, line in (("05", "메모"), ("06", cards.OUTSIDE_LINE)):
            fakes.write_record(self.root, "expenses", {
                "type": "expense", "id": f"EXP-202612{day}-01", "title": "커피", "owner": "@jun",
                "date": f"2026-12-{day}", "status": "recorded", "amount": 5000, "merchant": "카페 오후",
                "category": "복리후생비"}, body=f"{line}\n\n## 용도\n\n커피\n", commit=False)
            self.store.refresh()
            with self.subTest(line):
                self.assertEqual(self.marks("suggest", {"merchant": "카페 오후"}), line == cards.OUTSIDE_LINE)

    def test_a_run_outside_the_team_is_as_before(self):
        box = self.box(staff=None, team=None, allowed=None)
        self.marks("search", {"query": "한빛정밀"}, box)
        self.marks("read_file", {"path": self.path(self.marked)}, box)
        made = self.decision("새 결정", box)
        self.assertFalse(cards.outside(self.store.read(made)[1]))


if __name__ == "__main__":
    unittest.main()
