#!/usr/bin/env python3
"""Build the SQLite index of every record: .aljal/index.db.

The Markdown records in git are the source of truth; this index is a cache that
can be deleted and rebuilt at any time. Each run builds a fresh database in a
temporary file and swaps it in, so a reader never sees a half-built index and
running it twice gives the same database.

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
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / ".aljal" / "index.db"
SCHEMA_VERSION = "1"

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
    coalesce(json_extract(frontmatter, '$.approved_amount'), json_extract(frontmatter, '$.amount')) AS approved_amount,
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


def load_docs(root: Path) -> tuple[list[dict], list[str]]:
    """Every record under `root` as dicts; plus warnings for files that could not be read."""
    docs, warnings = [], []
    for f in sorted(root.rglob("*.md")):
        if f.name in validate.SKIP_NAMES or f.parent.name == "templates":
            continue
        try:
            data, body, _ = validate.parse_frontmatter(f.read_text(encoding="utf-8"))
        except (validate.FrontmatterError, UnicodeDecodeError) as e:
            warnings.append(f"{_rel(f)}: skipped ({e})")
            continue
        if not data.get("type") or not data.get("id"):
            warnings.append(f"{_rel(f)}: skipped (no type or id)")
            continue
        docs.append({"path": _rel(f), "data": data,
                     "body": validate._strip_html_comments(body).strip() + "\n"})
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


def build(root: Path, db: Path = DEFAULT_DB, tokenizer: str | None = "trigram") -> dict:
    """(Re)build the index at `db` from the records under `root`. Returns counts and warnings."""
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a folder")
    docs, warnings = load_docs(root)
    db = Path(db)
    db.parent.mkdir(parents=True, exist_ok=True)
    tmp = db.with_name(db.name + ".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        con.executescript(SCHEMA)
        fts = create_fts(con, tokenizer)
        con.executemany("INSERT INTO meta VALUES (?, ?)", [
            ("schema_version", SCHEMA_VERSION), ("fts", fts), ("root", _rel(root))])
        for d in docs:
            x = d["data"]
            cur = con.execute(
                "INSERT INTO docs (id, type, title, date, owner, status, path, frontmatter, body)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(x["id"]), str(x["type"]), x.get("title"), _str(x.get("date")), x.get("owner"),
                 x.get("status"), d["path"], json.dumps(x, ensure_ascii=False, sort_keys=True), d["body"]))
            if fts != "none":
                con.execute("INSERT INTO docs_fts (rowid, id, title, fields, body) VALUES (?, ?, ?, ?, ?)",
                            (cur.lastrowid, str(x["id"]), x.get("title") or "", _fields_text(x), d["body"]))
        con.commit()
    finally:
        con.close()
    os.replace(tmp, db)
    return {"db": str(db), "docs": len(docs), "fts": fts, "warnings": warnings}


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
