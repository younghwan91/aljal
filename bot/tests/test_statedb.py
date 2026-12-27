import sqlite3
import tempfile
import unittest
from pathlib import Path

from bot.statedb import StateDB

BOT = Path(__file__).resolve().parents[1]


class Notes(StateDB):
    TABLES = ("CREATE TABLE IF NOT EXISTS notes (k TEXT PRIMARY KEY)",)


class StateDBTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "deep" / "state.db"

    def keys(self, notes: Notes) -> list[str]:
        with notes._db() as db:
            return [k for (k,) in db.execute("SELECT k FROM notes ORDER BY k")]

    def test_builds_the_folder_and_its_tables_and_can_be_built_again(self):
        Notes(self.path)
        self.assertTrue(self.path.parent.is_dir())
        self.assertEqual(self.keys(Notes(self.path)), [])

    def test_only_its_owner_may_read_it(self):
        self.path.parent.mkdir()
        self.path.touch(mode=0o644)   # a file from before
        Notes(self.path)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_a_block_that_ends_is_committed(self):
        notes = Notes(self.path)
        with notes._db() as db:
            db.execute("INSERT INTO notes (k) VALUES ('kept')")
        self.assertEqual(self.keys(Notes(self.path)), ["kept"])

    def test_a_block_that_raises_is_rolled_back_and_the_connection_closed(self):
        notes = Notes(self.path)
        with self.assertRaises(RuntimeError):
            with notes._db() as db:
                db.execute("INSERT INTO notes (k) VALUES ('lost')")
                raise RuntimeError("stop")
        self.assertEqual(self.keys(notes), [])
        with self.assertRaises(sqlite3.ProgrammingError):   # closed
            db.execute("SELECT 1")

    def test_now_is_utc_to_the_second(self):
        self.assertRegex(Notes._now(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")

    def test_only_statedb_opens_sqlite(self):
        """A feature keeps its tables through a StateDB subclass, not with its own copy of the connection code."""
        this = Path(__file__).resolve()
        hits = [
            f"{p.relative_to(BOT)}:{n}"
            for p in BOT.rglob("*.py")
            if p.resolve() != this and p.name != "statedb.py" and "tests" not in p.relative_to(BOT).parts
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
            if "sqlite3.connect" in line
        ]
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
