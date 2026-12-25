"""Tests for scripts/index.py and scripts/search.py, using the shipped examples."""
import io
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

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


class SqlLimitTests(Base):
    """One statement is bounded in time, value size and result size (the bot hands it model-written SQL)."""

    def refused(self, sql):
        with self.assertRaises(search.SearchError):
            search.run_sql(self.con, sql, 200)

    def test_an_endless_query_is_stopped(self):
        before, search.SQL_SECONDS = search.SQL_SECONDS, 0.5
        self.addCleanup(setattr, search, "SQL_SECONDS", before)
        self.refused("WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r) SELECT count(*) FROM r")

    def test_huge_values_and_results_are_refused(self):
        self.refused("SELECT length(zeroblob(500000000))")
        self.refused("WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r) SELECT zeroblob(900000) FROM r")

    def test_the_connection_works_after_a_stopped_query(self):
        self.refused("SELECT length(zeroblob(500000000))")
        self.assertEqual(search.run_sql(self.con, "SELECT 1", 1)[1], [(1,)])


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
        undecided = self.con.execute("SELECT amount, approved_amount FROM approvals WHERE id = 'APR-0002'").fetchone()
        self.assertEqual(tuple(undecided), (1100000, None))   # requested: nobody approved any money yet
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


class UpdateTests(unittest.TestCase):
    """index.update: the bot replaces the rows of the files it wrote instead of rebuilding."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "records"
        shutil.copytree(EXAMPLES, self.root)
        self.db = Path(self.tmp.name) / ".aljal" / "index.db"

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self, db):
        con = sqlite3.connect(db)
        try:
            docs = con.execute("SELECT id, type, title, date, owner, status, path, frontmatter, body FROM docs"
                               " ORDER BY path").fetchall()
            fts = con.execute("SELECT d.path FROM docs_fts JOIN docs d ON d.rowid = docs_fts.rowid"
                              " WHERE docs_fts MATCH '\"새노트북\"' ORDER BY d.path").fetchall()
            return docs, fts, con.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            con.close()

    def test_changed_rows_equal_a_full_build(self):
        index.build(self.root, self.db)
        changed = self.root / "tasks" / "TASK-0002.md"
        changed.write_text(changed.read_text(encoding="utf-8").replace("\n## ", "\n새노트북 메모\n\n## ", 1),
                           encoding="utf-8")
        gone = self.root / "approvals" / "APR-0002.md"
        gone.unlink()
        added = self.root / "tasks" / "TASK-0099.md"
        added.write_text(changed.read_text(encoding="utf-8").replace("TASK-0002", "TASK-0099"), encoding="utf-8")
        result = index.update(self.root, self.db, [changed, gone, added])
        self.assertEqual((result["updated"], result["removed"]), (2, 1))
        fresh = Path(self.tmp.name) / "fresh.db"
        index.build(self.root, fresh)
        docs, fts, mode = self.rows(self.db)
        self.assertEqual((docs, fts), self.rows(fresh)[:2])
        self.assertEqual(len(fts), 2)
        self.assertEqual(mode, "wal")

    def test_missing_db_is_built(self):
        result = index.update(self.root, self.db, [self.root / "tasks" / "TASK-0002.md"])
        self.assertTrue(result["rebuilt"])
        self.assertEqual(self.rows(self.db)[0], self.rows(self.db)[0])
        con = search.connect(self.db)
        self.assertIn("TASK-0002", [h["id"] for h in search.search(con, "TASK-0002")])
        con.close()

    def test_full_build_over_a_wal_index(self):
        index.build(self.root, self.db)
        index.update(self.root, self.db, [self.root / "tasks" / "TASK-0002.md"])
        (self.root / "tasks" / "TASK-0002.md").unlink()
        index.build(self.root, self.db)
        self.assertFalse(self.db.with_name("index.db-wal").exists())
        con = search.connect(self.db)
        self.assertEqual(con.execute("SELECT count(*) FROM docs WHERE id = 'TASK-0002'").fetchone()[0], 0)
        con.close()

    def test_a_rebuild_while_a_reader_is_open_keeps_the_index_sound(self):
        index.build(self.root, self.db)
        task = self.root / "tasks" / "TASK-0002.md"
        index.update(self.root, self.db, [task])
        reader = sqlite3.connect(self.db)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        before = reader.execute("SELECT count(*) FROM docs").fetchone()[0]
        writer = sqlite3.connect(self.db)   # leaves pages in the -wal file while the reader holds its snapshot
        self.addCleanup(writer.close)
        with writer:
            writer.execute("UPDATE docs SET title = 'old'")
        task.unlink()
        index.build(self.root, self.db)
        self.assertEqual(reader.execute("SELECT count(*) FROM docs").fetchone()[0], before)   # its own snapshot
        reader.rollback()
        fresh = sqlite3.connect(self.db)
        self.addCleanup(fresh.close)
        self.assertEqual(fresh.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        self.assertEqual(fresh.execute("SELECT count(*), sum(title = 'old') FROM docs").fetchone(), (before - 1, 0))

    def test_builds_at_the_same_time_take_turns(self):
        errors = []

        def build():
            try:
                for _ in range(4):
                    index.build(self.root, self.db)
            except Exception as e:  # collected: a thread's exception does not fail the test by itself
                errors.append(repr(e))

        threads = [threading.Thread(target=build) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.rows(self.db)[0]), len(index.load_docs(self.root)[0]))

    def test_a_file_that_is_not_a_database_is_replaced(self):
        self.db.parent.mkdir(parents=True)
        self.db.write_bytes(b"not sqlite" * 200)
        self.assertEqual(index.build(self.root, self.db)["docs"], len(index.load_docs(self.root)[0]))

    def test_an_empty_or_odd_field_keeps_the_index(self):
        for key in ("title", "status", "owner"):
            for value in ("", " [a, b]"):
                with self.subTest(key=key, value=value):
                    text = "---\ntype: task\nid: TASK-0999\ntitle: t\nstatus: open\nowner: x\n---\n"
                    (self.root / "TASK-0999.md").write_text(
                        re.sub(rf"(?m)^{key}:.*$", f"{key}:{value}", text), encoding="utf-8")
                    self.assertEqual(index.build(self.root, self.db)["docs"], len(index.load_docs(self.root)[0]))

    def test_only_a_broken_file_is_thrown_away(self):
        index.build(self.root, self.db)
        before = self.db.read_bytes()
        with mock.patch.object(index, "_insert", side_effect=sqlite3.ProgrammingError("type 'list' is not supported")):
            with self.assertRaises(sqlite3.ProgrammingError):
                index.build(self.root, self.db)
        self.assertTrue(self.db.exists())
        self.assertEqual(self.db.read_bytes(), before)

    def test_doc_from_text_matches_load_docs(self):
        docs, _ = index.load_docs(self.root)
        first = docs[0]
        path = index.ROOT / first["path"] if not Path(first["path"]).is_absolute() else Path(first["path"])
        self.assertEqual(index.doc_from_text(path, path.read_text(encoding="utf-8")), first)
        self.assertIsNone(index.doc_from_text(path, "no frontmatter"))


class InMemorySearchTests(SearchTests):
    """search.search_docs: the bot's in-memory index gives the same hits as the SQLite index."""

    def setUp(self):
        super().setUp()
        self.docs = index.load_docs(EXAMPLES)[0]

    def ids(self, query, doc_type=None):
        return [h["id"] for h in search.search_docs(self.docs, query, doc_type)]

    def test_same_ids_as_sqlite(self):
        for q, t in (("노트북", None), ("한빛정", None), ("점심", None), ("하늘전자", "approval"), ("PoC", None)):
            with self.subTest(q=q):
                self.assertEqual(sorted(self.ids(q, t)), sorted(SearchTests.ids(self, q, t)))
        hit = search.search_docs(self.docs, "카카오모빌리티")[0]
        self.assertEqual(set(hit), {*search.COLUMNS, "snippet"})

    def test_trigram_index_is_used_when_available(self):
        pass

    def test_empty_query(self):
        with self.assertRaises(search.SearchError):
            search.search_docs(self.docs, "  ")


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
