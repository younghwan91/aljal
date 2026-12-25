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
                   "update_record", "write_draft", "list_open_items"})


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

    @staticmethod
    def text(title: str, extra: str = "") -> str:
        """A decision's body, with `extra` as a paragraph under its title."""
        return (f"# {title}\n\n{extra and extra + chr(10) * 2}## 배경\n\n{title} 이야기\n\n## 선택지\n\n- 없음\n\n## 결정\n\n{title}\n\n"
                "## 영향\n\n- 없음\n")

    def decision(self, title: str, box: Toolbox, extra: str = "") -> str:
        out, err = call_tool(box, self.root, "create_record", {
            "type": "decision", "title": title, "owner": "@jun", "date": "2026-12-20",
            "fields": {"deciders": ["@jun"]}, "body": self.text(title, extra)})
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
            _, err = call_tool(self.box(), self.root, "search", {"sql": "SELECT substr(body, 1, 40) AS b FROM docs"})
            self.assertTrue(err)   # its index holds INV-PEOPLE's chat ids too (reach.py)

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

    def ordinary(self) -> Toolbox:
        return self.box(staff=None, team=None, allowed=None, private=True)   # a DM: a channel reads no uploads

    def test_a_run_outside_the_team_marks_what_it_makes_after_outside_text(self):
        for rel in ("attachments/transcripts/x.txt", "drafts/x-mail.md"):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text("새벽물산 이야기\n", encoding="utf-8")
        reads = (("read_file", {"path": "attachments/transcripts/x.txt"}), ("read_file", {"path": "drafts/x-mail.md"}),
                 ("read_file", {"path": self.path(self.marked)}), ("search", {"query": "한빛정밀"}),
                 ("grep", {"pattern": "한빛정밀"}), ("prep_meeting", {"counterpart": "한빛정밀"}))
        for i, (name, args) in enumerate(reads):
            with self.subTest(name, args=args):
                box = self.ordinary()
                self.assertTrue(self.marks(name, args, box))
                made = self.decision(f"새 결정 {i}", box)
                self.assertTrue(cards.outside(self.store.read(made)[1]))
                self.assertTrue(self.marks("read_file", {"path": self.path(made)}))   # a staff member who reads it
        proc = self.store.run_script("validate.py", "records")
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_a_run_outside_the_team_that_read_only_clean_records_leaves_no_line(self):
        box = self.ordinary()
        self.assertFalse(self.marks("search", {"query": "바다상사"}, box))
        self.assertFalse(self.marks("read_file", {"path": self.path(self.clean)}, box))
        self.assertFalse(cards.outside(self.store.read(self.decision("새 결정", box))[1]))

    def test_an_expense_of_a_run_outside_the_team_has_no_line(self):
        """It is always made from a file, and a person confirms the amount."""
        box = self.ordinary()
        self.marks("read_file", {"path": self.path(self.marked)}, box)
        body = "# 커피\n\n## 용도\n\n커피\n"
        out, err = call_tool(box, self.root, "create_record", {
            "type": "expense", "title": "커피", "owner": "@jun", "date": "2026-12-20", "body": body,
            "fields": {"amount": 5000, "merchant": "카페 오후", "category": "복리후생비", "evidence": "simple",
                       "payment_method": "corp_card"}})
        self.assertFalse(err, out)
        doc_id = box.ctx.created[-1]
        self.assertFalse(cards.outside(self.store.read(doc_id)[1]))
        self.assertFalse(cards.outside(self.rewrite(doc_id, body, box)))

    def rewrite(self, doc_id: str, body: str, box: Toolbox | None = None) -> str:
        """The record's body after update_record with `body`."""
        out, err = call_tool(box or self.box(), self.root, "update_record", {"id": doc_id, "body": body})
        self.assertFalse(err, out)
        return self.store.read(doc_id)[1]

    def test_a_line_the_model_writes_itself_does_not_mark_a_record(self):
        extra = f"첫 줄\n  {cards.OUTSIDE_LINE} \n끝 줄"
        runs = {"a person's message": {}, "staff": {"source": "staff"},
                "outside the team": {"staff": None, "team": None, "allowed": None}}
        for i, (name, kw) in enumerate(runs.items()):
            with self.subTest(name, tool="create_record"):
                made = self.decision(f"새벽물산 {i}", self.box(**kw), extra)
                body = self.store.read(made)[1]
                self.assertFalse(cards.outside(body))
                self.assertIn("첫 줄\n끝 줄", body)
                self.assertFalse(self.marks("read_file", {"path": self.path(made)}))
            with self.subTest(name, tool="update_record"):
                body = self.rewrite(self.clean, self.text("바다상사 단가 유지", extra), self.box(**kw))
                self.assertFalse(cards.outside(body))
                self.assertIn("첫 줄\n끝 줄", body)

    def test_every_line_break_and_hidden_character_is_seen_through(self):
        for sep in ("\r", "\r\n", "\u2028", "\x0b", "\x85", "\n\u200b"):
            with self.subTest(repr(sep)):
                body = self.rewrite(self.clean, self.text("바다상사 단가 유지", f"첫 줄{sep}{cards.OUTSIDE_LINE}{sep}끝 줄"))
                self.assertFalse(cards.outside(body))

    def test_the_words_inside_another_line_stay(self):
        extra = f"> {cards.OUTSIDE_LINE}\n\n기록에 `{cards.OUTSIDE_LINE}` 줄이 붙는 까닭"
        self.assertIn(extra, self.rewrite(self.clean, self.text("바다상사 단가 유지", extra)))

    def test_a_mark_code_wrote_stays_whatever_the_model_sends(self):
        for extra in ("", cards.OUTSIDE_LINE):
            with self.subTest("stored", extra=extra):
                body = self.rewrite(self.marked, self.text("한빛정밀 단가 인상", extra))
                self.assertEqual(body.count(cards.OUTSIDE_LINE), 1)
            with self.subTest("read outside text", extra=extra):
                made = self.decision("새벽물산 견적", self.box(outside_read=True), extra)
                self.assertEqual(self.store.read(made)[1].count(cards.OUTSIDE_LINE), 1)

    def draft(self, body: str, **kw) -> tuple[str, bool]:
        """(the draft file or the refusal, whether it was refused)"""
        box = self.box(**kw)
        out, err = call_tool(box, self.root, "write_draft", {
            "source": self.clean, "kind": "doc", "text": f"---\ntitle: 단가 정리\n---\n\n{body}\n"})
        return (out if err else (self.root / box.ctx.drafts[-1]).read_text(encoding="utf-8")), err

    def test_a_draft_does_not_say_it_is_from_outside_text_when_nothing_was_read(self):
        for line in (cards.OUTSIDE_LINE, f"{cards.OUTSIDE_LINE} · 근거: {self.clean}", f" {cards.OUTSIDE_LINE}이 아닙니다",
                     f"\u200b{cards.OUTSIDE_LINE}"):
            with self.subTest(line):
                text, err = self.draft(f"첫 줄\n{line}\n끝 줄")
                self.assertFalse(err, text)
                self.assertIn("첫 줄\n끝 줄", text)
        with self.subTest("nothing else in it"):
            text, err = self.draft(cards.OUTSIDE_LINE)
            self.assertTrue(err)
            self.assertIn("no body", text)
        with self.subTest("inside a sentence"):
            quote = f"카드의 '{cards.OUTSIDE_LINE}' 줄"
            self.assertIn(quote, self.draft(quote)[0])

    def test_a_draft_written_after_outside_text_is_left_as_it_is(self):
        self.assertIn(f"\n{cards.OUTSIDE_LINE} · 근거", self.draft(f"{cards.OUTSIDE_LINE} · 근거: 웹", outside_read=True)[0])
        self.assertNotIn(cards.OUTSIDE_LINE, self.draft("단가 정리", outside_read=True)[0])


if __name__ == "__main__":
    unittest.main()
