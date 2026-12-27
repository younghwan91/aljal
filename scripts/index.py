#!/usr/bin/env python3
"""Build the SQLite index of every record: .aljal/index.db.

The Markdown records in git are the source of truth; this index is a cache that
can be deleted and rebuilt at any time. Each run replaces the whole content in one
SQLite transaction, so a reader never sees a half-built index, runs at the same
time take turns, and running it twice gives the same content.

Tables and views:
  docs       id, type, title, date, owner, status, path, frontmatter (JSON), body
  tasks      task documents with their fields as columns (due, requested_by, ...)
  approvals  approval documents (approver, amount, decided_by, ...)
  expenses   expense documents (amount, merchant, category, match_state, ...)
  docs_fts   full-text search over id, title, frontmatter values and body
             (FTS5 trigram, so Korean substrings match; absent when SQLite
             has no trigram tokenizer, and search.py then uses LIKE)
  meta       key/value: fts tokenizer, records root

    python3 scripts/index.py                    # records/ -> .aljal/index.db
    python3 scripts/index.py examples/records
    python3 scripts/index.py records --db /tmp/index.db

Standard library only.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / ".aljal" / "index.db"
SCHEMA_VERSION = "3"

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE docs (
    id TEXT NOT NULL,
    type TEXT NOT NULL,
    title TEXT,
    date TEXT,
    owner TEXT,
    status TEXT,
    path TEXT NOT NULL UNIQUE,
    frontmatter TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX docs_id ON docs(id);
CREATE INDEX docs_type ON docs(type, status);
CREATE VIEW tasks AS SELECT id, title, date, owner, status,
    json_extract(frontmatter, '$.requested_by') AS requested_by,
    json_extract(frontmatter, '$.due') AS due,
    json_extract(frontmatter, '$.due_text') AS due_text,
    json_extract(frontmatter, '$.source') AS source,
    json_extract(frontmatter, '$.done_at') AS done_at,
    json_extract(frontmatter, '$.blocked_reason') AS blocked_reason,
    json_extract(frontmatter, '$.created_by') AS created_by,
    json_extract(frontmatter, '$.reviewed_by') AS reviewed_by,
    path
  FROM docs WHERE type = 'task';
CREATE VIEW approvals AS SELECT id, title, date, owner, status,
    json_extract(frontmatter, '$.approver') AS approver,
    json_extract(frontmatter, '$.amount') AS amount,
    CASE WHEN status IN ('approved', 'purchased', 'closed') THEN
        coalesce(json_extract(frontmatter, '$.approved_amount'), json_extract(frontmatter, '$.amount'))
    END AS approved_amount,
    json_extract(frontmatter, '$.vendor') AS vendor,
    json_extract(frontmatter, '$.payment_method') AS payment_method,
    json_extract(frontmatter, '$.needed_by') AS needed_by,
    json_extract(frontmatter, '$.decided_by') AS decided_by,
    json_extract(frontmatter, '$.decided_at') AS decided_at,
    json_extract(frontmatter, '$.expenses') AS expenses,
    path
  FROM docs WHERE type = 'approval';
CREATE VIEW expenses AS SELECT id, title, date, owner, status,
    json_extract(frontmatter, '$.amount') AS amount,
    json_extract(frontmatter, '$.vat') AS vat,
    json_extract(frontmatter, '$.merchant') AS merchant,
    json_extract(frontmatter, '$.payment_method') AS payment_method,
    json_extract(frontmatter, '$.card_last4') AS card_last4,
    json_extract(frontmatter, '$.approval_no') AS approval_no,
    json_extract(frontmatter, '$.invoice_no') AS invoice_no,
    json_extract(frontmatter, '$.evidence') AS evidence,
    json_extract(frontmatter, '$.category') AS category,
    json_extract(frontmatter, '$.approval') AS approval,
    json_extract(frontmatter, '$.service') AS service,
    json_extract(frontmatter, '$.attendees') AS attendees,
    json_extract(frontmatter, '$.match_state') AS match_state,
    json_extract(frontmatter, '$.match_ref') AS match_ref,
    path
  FROM docs WHERE type = 'expense';
"""


def _fields_text(data: dict) -> str:
    """Frontmatter values as plain text, so a merchant or vendor name is searchable."""
    out = []
    for key, value in data.items():
        if key in ("type", "id", "title"):
            continue
        for v in value if isinstance(value, list) else [value]:
            if v not in (None, ""):
                out.append(str(v))
    return " ".join(out)


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def doc_from_text(path: Path, text: str) -> dict | None:
    """One record as the index holds it ({path, data, body}); None when it has no frontmatter, type or id."""
    try:
        data, body, _ = validate.parse_frontmatter(text)
    except validate.FrontmatterError:
        return None
    if not data.get("type") or not data.get("id"):
        return None
    return {"path": _rel(Path(path)), "data": data, "body": validate._strip_html_comments(body).strip() + "\n"}


def _indexed(f: Path) -> bool:
    return f.name not in validate.SKIP_NAMES and f.parent.name != "templates"


def load_docs(root: Path) -> tuple[list[dict], list[str]]:
    """Every record under `root` as dicts; plus warnings for files that could not be read."""
    docs, warnings = [], []
    for f in sorted(root.rglob("*.md")):
        if not _indexed(f):
            continue
        try:
            data, _, _ = validate.parse_frontmatter(text := f.read_text(encoding="utf-8"))
        except (validate.FrontmatterError, UnicodeDecodeError) as e:
            warnings.append(f"{_rel(f)}: skipped ({e})")
            continue
        doc = doc_from_text(f, text)
        if doc is None:
            warnings.append(f"{_rel(f)}: skipped (no type or id)")
            continue
        docs.append(doc)
    return docs, warnings


def create_fts(con: sqlite3.Connection, tokenizer: str | None = "trigram") -> str:
    """Create docs_fts. Returns the tokenizer used, or 'none' when SQLite cannot do it."""
    if not tokenizer or tokenizer == "none":
        return "none"
    try:
        con.execute(f"CREATE VIRTUAL TABLE docs_fts USING fts5(id, title, fields, body, tokenize='{tokenizer}')")
        return tokenizer
    except sqlite3.OperationalError:
        # SQLite older than 3.34 (no trigram) or built without FTS5: search.py falls back to LIKE
        return "none"


def _insert(con: sqlite3.Connection, fts: str, d: dict) -> None:
    x = d["data"]
    cur = con.execute(
        "INSERT INTO docs (id, type, title, date, owner, status, path, frontmatter, body)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (str(x["id"]), str(x["type"]), _str(x.get("title")), _str(x.get("date")), _str(x.get("owner")),
         _str(x.get("status")), d["path"], json.dumps(x, ensure_ascii=False, sort_keys=True), d["body"]))
    if fts != "none":
        con.execute("INSERT INTO docs_fts (rowid, id, title, fields, body) VALUES (?, ?, ?, ?, ?)",
                    (cur.lastrowid, str(x["id"]), _str(x.get("title")) or "", _fields_text(x), d["body"]))


def in_memory(docs) -> sqlite3.Connection:
    """The index of only `docs` (dicts as doc_from_text gives them) in memory, for a query that must not reach the
    others; without docs_fts, which search.run_sql refuses to read."""
    con = sqlite3.connect(":memory:")
    con.executescript(SCHEMA)
    for d in docs:
        _insert(con, "none", d)
    con.commit()
    return con


def _replace_content(db: Path, root: Path, tokenizer: str | None) -> tuple[int, str, list[str]]:
    """Drop and refill every table of `db` in one write transaction. Never swaps the file: a new file next to
    the -wal of an open reader corrupts the index."""
    con = sqlite3.connect(db, timeout=30, isolation_level=None)
    try:
        con.execute("BEGIN IMMEDIATE")   # before reading the records, so an update() meanwhile comes after us
        docs, warnings = load_docs(root)
        old = con.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
        # virtual tables first (their shadow tables go with them), then views, then what is left
        old.sort(key=lambda r: (not str(r[2]).startswith("CREATE VIRTUAL"), r[0] != "view"))
        for kind, name, _ in old:
            if kind in ("table", "view"):
                con.execute(f'DROP {kind.upper()} IF EXISTS "{name}"')
        for statement in SCHEMA.split(";"):
            if statement.strip():
                con.execute(statement)
        fts = create_fts(con, tokenizer)
        con.executemany("INSERT INTO meta VALUES (?, ?)", [
            ("schema_version", SCHEMA_VERSION), ("fts", fts), ("root", _rel(root))])
        for d in docs:
            _insert(con, fts, d)
        con.execute("COMMIT")
        with contextlib.suppress(sqlite3.OperationalError):   # open readers: it stays in WAL mode
            con.execute("PRAGMA busy_timeout=0")
            con.execute("PRAGMA journal_mode=DELETE")
    finally:
        con.close()   # an open transaction is rolled back
    return len(docs), fts, warnings


def build(root: Path, db: Path = DEFAULT_DB, tokenizer: str | None = "trigram") -> dict:
    """(Re)build the index at `db` from the records under `root`. Returns counts and warnings."""
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a folder")
    db = Path(db)
    db.parent.mkdir(parents=True, exist_ok=True)
    try:
        count, fts, warnings = _replace_content(db, root, tokenizer)
    except sqlite3.DatabaseError as e:
        # a record it cannot store says nothing about the file: that one keeps its last content
        if "locked" in str(e) or "busy" in str(e) or isinstance(e, (sqlite3.ProgrammingError, sqlite3.IntegrityError)):
            raise
        for suffix in ("", "-wal", "-shm", "-journal"):   # not a database any more: start over
            db.with_name(db.name + suffix).unlink(missing_ok=True)
        count, fts, warnings = _replace_content(db, root, tokenizer)
    return {"db": str(db), "docs": count, "fts": fts, "warnings": warnings}


def update(root: Path, db: Path = DEFAULT_DB, paths: list[Path] = ()) -> dict:
    """Replace the rows of `paths` (written, changed or deleted files under `root`) in place, in WAL mode
    so readers never wait. Builds the whole index instead when it is missing, of another schema version
    or of another records root."""
    root, db = Path(root), Path(db)
    try:
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True, timeout=10) if db.exists() else None
    except sqlite3.DatabaseError:
        con = None
    meta = {}
    if con is not None:
        try:
            meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
        except sqlite3.DatabaseError:
            meta = {}
    if con is None or meta.get("schema_version") != SCHEMA_VERSION or meta.get("root") != _rel(root):
        if con is not None:
            con.close()
        result = build(root, db)
        return {**result, "rebuilt": True, "updated": 0, "removed": 0}
    updated = removed = 0
    try:
        con.execute("PRAGMA journal_mode=WAL")
        fts = meta.get("fts", "none")
        with con:
            for f in paths:
                f = Path(f)
                rel = _rel(f)
                old = [r[0] for r in con.execute("SELECT rowid FROM docs WHERE path = ?", (rel,))]
                for rowid in old:
                    if fts != "none":
                        con.execute("DELETE FROM docs_fts WHERE rowid = ?", (rowid,))
                    con.execute("DELETE FROM docs WHERE rowid = ?", (rowid,))
                doc = None
                if f.is_file() and _indexed(f):
                    try:
                        doc = doc_from_text(f, f.read_text(encoding="utf-8"))
                    except (OSError, UnicodeDecodeError):
                        doc = None
                if doc is not None:
                    _insert(con, fts, doc)
                    updated += 1
                elif old:
                    removed += 1
    finally:
        con.close()
    return {"db": str(db), "rebuilt": False, "updated": updated, "removed": removed}


def _str(v):
    return None if v is None else str(v)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build .aljal/index.db from the records.")
    ap.add_argument("root", nargs="?", default=str(ROOT / "records"), help="records folder (default: records/)")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="index file (default: .aljal/index.db)")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)
    try:
        result = build(Path(args.root), Path(args.db))
    except FileNotFoundError as e:
        sys.exit(str(e))
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False))
    else:
        for w in result["warnings"]:
            print(f"warning: {w}", file=sys.stderr)
        search = "trigram full-text" if result["fts"] != "none" else "LIKE only (SQLite has no trigram tokenizer)"
        print(f"{result['docs']} documents -> {result['db']} ({search})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
