#!/usr/bin/env python3
"""Search the records index (.aljalttak/index.db, built by scripts/index.py).

Each word must appear somewhere in a document (id, title, frontmatter values or
body). Words of three or more characters use the FTS5 trigram index; shorter
words ("회식", "PoC" is fine, "QR" is short) use LIKE, since a trigram needs three.

    python3 scripts/search.py 노트북
    python3 scripts/search.py 한빛정밀 견적 --type decision
    python3 scripts/search.py 점심 --json
    python3 scripts/search.py --sql "SELECT id, amount FROM expenses WHERE amount >= 300000"

The index is always opened read-only; --sql accepts one SELECT (or WITH ... SELECT)
statement and nothing else. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / ".aljalttak" / "index.db"
COLUMNS = ("id", "type", "title", "date", "owner", "status", "path")


class SearchError(Exception):
    pass


def connect(db: Path | str) -> sqlite3.Connection:
    """Open the index read-only. Writes fail in SQLite itself, not only in our checks."""
    db = Path(db)
    if not db.is_file():
        raise SearchError(f"{db} does not exist; build it first: python3 scripts/index.py")
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _meta(con: sqlite3.Connection, key: str) -> str | None:
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _like(term: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", term) + "%"


def _snippet(body: str, terms: list[str], width: int = 40) -> str:
    body = re.sub(r"^# .*\n", "", body)  # the title is printed already
    text = re.sub(r"\s+", " ", body).strip()
    low = text.lower()
    for t in terms:
        i = low.find(t.lower())
        if i >= 0:
            start, end = max(0, i - width), min(len(text), i + len(t) + width)
            return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
    return text[: width * 2] + ("…" if len(text) > width * 2 else "")


def search(con: sqlite3.Connection, query: str, doc_type: str | None = None, limit: int = 20) -> list[dict]:
    terms = [t for t in query.split() if t]
    if not terms:
        raise SearchError("empty query")
    fts = _meta(con, "fts") not in (None, "none")
    long_terms = [t for t in terms if len(t) >= 3] if fts else []
    short_terms = [t for t in terms if t not in long_terms]

    where, params = [], []
    for t in short_terms:
        # frontmatter values only: matching the raw JSON would hit key names ("by" in every created_by)
        where.append("(d.id LIKE ? ESCAPE '\\' OR d.title LIKE ? ESCAPE '\\' OR d.body LIKE ? ESCAPE '\\'"
                     " OR EXISTS (SELECT 1 FROM json_each(d.frontmatter) j"
                     " WHERE j.key NOT IN ('type', 'id', 'title') AND j.value LIKE ? ESCAPE '\\'))")
        params += [_like(t)] * 4
    if doc_type:
        where.append("d.type = ?")
        params.append(doc_type)
    cols = ", ".join(f"d.{c}" for c in COLUMNS) + ", d.body"
    if long_terms:
        match = " AND ".join('"' + t.replace('"', '""') + '"' for t in long_terms)
        sql = (f"SELECT {cols} FROM docs_fts JOIN docs d ON d.rowid = docs_fts.rowid"
               f" WHERE docs_fts MATCH ?" + "".join(f" AND {w}" for w in where) +
               " ORDER BY docs_fts.rank, d.date DESC, d.id LIMIT ?")
        params = [match] + params + [limit]
    else:
        sql = (f"SELECT {cols} FROM docs d" + (" WHERE " + " AND ".join(where) if where else "") +
               " ORDER BY d.date DESC, d.id LIMIT ?")
        params.append(limit)
    rows = con.execute(sql, params).fetchall()
    return [{**{c: r[c] for c in COLUMNS}, "snippet": _snippet(r["body"], terms)} for r in rows]


READ_ONLY_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                     getattr(sqlite3, "SQLITE_RECURSIVE", 33)}


def _strip_sql_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"--[^\n]*", " ", sql)


def check_select(sql: str) -> str:
    """Return the statement if it is a single SELECT; raise SearchError otherwise."""
    body = _strip_sql_comments(sql).strip().rstrip(";").strip()
    if not re.match(r"^(SELECT|WITH)\b", body, flags=re.I):
        raise SearchError("--sql accepts only a SELECT statement")
    if not sqlite3.complete_statement(body + ";") or ";" in re.sub(r"'(?:[^']|'')*'", "''", body):
        raise SearchError("--sql accepts exactly one statement")
    return body


def run_sql(con: sqlite3.Connection, sql: str, limit: int | None = None) -> tuple[list[str], list[tuple]]:
    body = check_select(sql)

    def authorizer(action, *_):
        # a second guard behind the read-only connection: only reads and functions
        return sqlite3.SQLITE_OK if action in READ_ONLY_ACTIONS else sqlite3.SQLITE_DENY
    con.set_authorizer(authorizer)
    try:
        cur = con.execute(body)
        names = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(limit) if limit else cur.fetchall()
    except sqlite3.DatabaseError as e:
        raise SearchError(f"sql error: {e}") from None
    finally:
        con.set_authorizer(None)
    return names, [tuple(r) for r in rows]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Search the records index.")
    ap.add_argument("query", nargs="*", help="words to find (all must appear)")
    ap.add_argument("--type", help="only this document type (task, approval, expense, meeting, ...)")
    ap.add_argument("--sql", help="run one read-only SELECT against the index instead")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="index file (default: .aljalttak/index.db)")
    args = ap.parse_args(argv)
    try:
        con = connect(args.db)
        if args.sql:
            names, rows = run_sql(con, args.sql)
            if args.json:
                print(json.dumps([dict(zip(names, r)) for r in rows], ensure_ascii=False, indent=2))
            else:
                print("\t".join(names))
                for r in rows:
                    print("\t".join("" if v is None else str(v) for v in r))
            return 0
        if not args.query:
            ap.error("give words to search, or --sql")
        hits = search(con, " ".join(args.query), args.type, args.limit)
    except SearchError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
    elif not hits:
        print("찾은 문서가 없습니다.")
    else:
        for h in hits:
            print(f"{h['id']}  {h['type']}  {h['date'] or ''}  {h['title'] or ''}")
            print(f"  {h['path']}")
            print(f"  {h['snippet']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
