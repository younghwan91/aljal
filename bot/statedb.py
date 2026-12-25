"""The bot's state db: one SQLite file (`Settings.state_db`) for what the bot itself keeps between restarts.

Not records: never committed, safe to delete. Every feature keeps its own tables in that one file through a
`StateDB` subclass, so the connection handling lives here once.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import sqlite3
from pathlib import Path


class StateDB:
    """Subclass it and list the feature's `CREATE ... IF NOT EXISTS` statements in `TABLES`."""

    TABLES: tuple[str, ...] = ()   # tables and indexes, created when the object is built

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # its owner only: it holds calendar addresses (as good as passwords) and what people wrote
        self.path.touch(mode=0o600, exist_ok=True)
        with contextlib.suppress(PermissionError):   # one made before this, or by another user
            self.path.chmod(0o600)
        with self._db() as db:
            for statement in self.TABLES:
                db.execute(statement)

    @contextlib.contextmanager
    def _db(self, timeout: float = 10):
        """A connection for one step (`timeout`: seconds to wait while another one writes): committed when the block
        ends, rolled back when it raises, then closed.
        What it deletes or replaces is overwritten in the file (retention.py: removed text must not stay readable)."""
        db = sqlite3.connect(self.path, timeout=timeout)
        try:
            db.execute("PRAGMA secure_delete = ON")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _now() -> str:
        """The `at` of a row: now in UTC, to the second."""
        return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
