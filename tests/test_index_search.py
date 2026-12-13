"""Tests for scripts/index.py and scripts/search.py, using the shipped examples."""
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import index  # noqa: E402
import search  # noqa: E402
import validate  # noqa: E402

EXAMPLES = ROOT / "examples" / "records"


class Base(unittest.TestCase):
    tokenizer = "trigram"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / ".aljal" / "index.db"
        self.result = index.build(EXAMPLES, self.db, tokenizer=self.tokenizer)
        self.con = search.connect(self.db)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def ids(self, query, doc_type=None):
        return [h["id"] for h in search.search(self.con, query, doc_type)]


class IndexTests(Base):
    def test_every_record_is_indexed(self):
        n = sum(1 for f in EXAMPLES.rglob("*.md") if f.name not in validate.SKIP_NAMES)
        self.assertEqual(self.result["docs"], n)
        self.assertEqual(self.result["warnings"], [])

    def test_views(self):
        tasks = dict(self.con.execute("SELECT id, due FROM tasks").fetchall())
        self.assertEqual(tasks["TASK-0002"], "2026-12-11")
        apr = self.con.execute("SELECT amount, approved_amount, decided_by, expenses FROM approvals "
                               "WHERE id = 'APR-0001'").fetchone()
        self.assertEqual(tuple(apr), (3780000, 3780000, "@minji", '["EXP-20261205-01"]'))
        exp = self.con.execute("SELECT amount, merchant, match_state FROM expenses WHERE id = 'EXP-20261211-01'").fetchone()
        self.assertEqual(tuple(exp), (18700, "카카오모빌리티", "unmatched"))

    def test_docs_columns_and_frontmatter_json(self):
        row = self.con.execute("SELECT type, owner, status, path, frontmatter FROM docs WHERE id = 'TASK-0006'").fetchone()
        self.assertEqual((row["type"], row["owner"], row["status"]), ("task", "@jun", "blocked"))
        self.assertTrue(row["path"].endswith("examples/records/tasks/TASK-0006.md"))
        self.assertEqual(json.loads(row["frontmatter"])["blocked_reason"], "노트북 도착 전 (12/28 도착 예정, APR-0001)")

    def test_rebuild_is_idempotent(self):
        first = list(sqlite3.connect(self.db).iterdump())
        index.build(EXAMPLES, self.db, tokenizer=self.tokenizer)
        self.assertEqual(list(sqlite3.connect(self.db).iterdump()), first)
        self.assertFalse(self.db.with_name("index.db.tmp").exists())

    def test_rebuild_follows_the_records(self):
        copy = Path(self.tmp.name) / "records"
        shutil.copytree(EXAMPLES, copy)
        (copy / "approvals" / "APR-0002.md").unlink()
        index.build(copy, self.db, tokenizer=self.tokenizer)
        con = search.connect(self.db)
        self.assertEqual(con.execute("SELECT count(*) FROM approvals").fetchone()[0], 1)
        con.close()

    def test_unreadable_file_is_skipped_with_a_warning(self):
        copy = Path(self.tmp.name) / "records"
        shutil.copytree(EXAMPLES, copy)
        (copy / "tasks" / "broken.md").write_text("no frontmatter\n", encoding="utf-8")
        result = index.build(copy, self.db)
        self.assertEqual(len(result["warnings"]), 1)

    def test_cli(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            index.main([str(EXAMPLES), "--db", str(self.db), "--format", "json"])
        self.assertEqual(json.loads(buf.getvalue())["docs"], self.result["docs"])


class SearchTests(Base):
    def test_trigram_index_is_used_when_available(self):
        self.assertEqual(search._meta(self.con, "fts"), self.result["fts"])

    def test_three_or_more_characters(self):
        ids = self.ids("노트북")
        self.assertIn("APR-0001", ids)
        self.assertIn("EXP-20261205-01", ids)
        self.assertIn("TASK-0006", ids)

    def test_korean_substring_inside_a_word(self):
        # "노트북을", "노트북은" must still be found by "노트북": that is why the index uses trigrams
        self.assertIn("DEC-0003", self.ids("한빛정"))

    def test_short_word_uses_like(self):
        self.assertIn("EXP-20261209-01", self.ids("점심"))

    def test_frontmatter_values_are_searchable(self):
        self.assertEqual(self.ids("카카오모빌리티"), ["EXP-20261211-01"])
        self.assertIn("APR-0001", self.ids("하늘전자", "approval"))

    def test_all_words_must_match_and_type_filter(self):
        self.assertEqual(self.ids("노트북 택시"), [])
        self.assertEqual(self.ids("노트북 점심"), ["ONB-20270104-dohyun"])
        self.assertEqual(self.ids("노트북", "expense"), ["EXP-20261205-01"])

    def test_like_wildcards_are_literal(self):
        self.assertEqual(self.ids("%"), ["DEC-0001"])  # the only record with a literal %
        self.assertEqual(self.ids("__"), [])

    def test_short_word_does_not_match_field_names(self):
        self.assertEqual(self.ids("by"), [])  # every record has created_by/reviewed_by keys

    def test_search_by_id(self):
        self.assertIn("TASK-0002", self.ids("TASK-0002"))

    def test_cli_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = search.main(["노트북", "--type", "approval", "--json", "--db", str(self.db)])
        hits = json.loads(buf.getvalue())
        self.assertEqual((code, [h["id"] for h in hits]), (0, ["APR-0001"]))
        self.assertIn("노트북", hits[0]["snippet"])

    def test_missing_index(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = search.main(["x", "--db", str(Path(self.tmp.name) / "none.db")])
        self.assertEqual(code, 2)
        self.assertIn("index.py", err.getvalue())


class SearchWithoutTrigramTests(SearchTests):
    """Old SQLite without the trigram tokenizer: everything falls back to LIKE."""
    tokenizer = None

    def test_trigram_index_is_used_when_available(self):
        self.assertEqual(search._meta(self.con, "fts"), "none")


class SqlTests(Base):
    def test_select(self):
        names, rows = search.run_sql(self.con, "SELECT id, amount FROM expenses WHERE amount >= 300000")
        self.assertEqual((names, rows), (["id", "amount"], [("EXP-20261205-01", 3780000)]))
        names, rows = search.run_sql(self.con, "-- big ones\nWITH x AS (SELECT id FROM approvals) SELECT count(*) FROM x;")
        self.assertEqual(rows, [(2,)])

    def test_non_select_is_rejected(self):
        for sql in ("DELETE FROM docs", "UPDATE docs SET title = 'x'", "DROP TABLE docs", "PRAGMA writable_schema = 1",
                    "ATTACH DATABASE '/tmp/x.db' AS x", "INSERT INTO meta VALUES ('a', 'b')",
                    "SELECT 1; DROP TABLE docs", "/* SELECT */ DELETE FROM docs", "VACUUM"):
            with self.subTest(sql=sql):
                with self.assertRaises(search.SearchError):
                    search.run_sql(self.con, sql)
        self.assertGreater(self.con.execute("SELECT count(*) FROM docs").fetchone()[0], 0)

    def test_write_hidden_in_with_is_denied(self):
        with self.assertRaises(search.SearchError):
            search.run_sql(self.con, "WITH x AS (SELECT 1) DELETE FROM docs")
        self.assertGreater(self.con.execute("SELECT count(*) FROM docs").fetchone()[0], 0)

    def test_semicolon_inside_a_string_is_fine(self):
        self.assertEqual(search.run_sql(self.con, "SELECT ';' AS s")[1], [(";",)])

    def test_connection_itself_is_read_only(self):
        # even past our checks, SQLite refuses to write through this connection
        with self.assertRaises(sqlite3.OperationalError):
            self.con.execute("DELETE FROM docs")

    def test_cli_rejects_and_exits_nonzero(self):
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = search.main(["--sql", "DELETE FROM docs", "--db", str(self.db)])
        self.assertEqual(code, 2)
        self.assertIn("only a SELECT", err.getvalue())


if __name__ == "__main__":
    unittest.main()
