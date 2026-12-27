#!/usr/bin/env python3
"""Search the records index (.aljal/index.db, built by scripts/index.py).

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
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / ".aljal" / "index.db"
COLUMNS = ("id", "type", "title", "date", "owner", "status", "path")
# limits of one --sql statement: a recursive CTE runs forever and zeroblob() allocates whatever it is told to
SQL_SECONDS = 5.0
SQL_MAX_BYTES = 1_000_000        # one value
SQL_MAX_COLUMNS = 64
SQL_MAX_RESULT = 2_000_000       # characters of all rows together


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


def _field_values(data: dict) -> list[str]:
    """Frontmatter values a search can hit (as index.py's `fields` column: not type, id or title)."""
    out = []
    for key, value in data.items():
        if key in ("type", "id", "title"):
            continue
        for v in value if isinstance(value, list) else [value]:
            if v not in (None, ""):
                out.append(str(v))
    return out


def search_docs(docs, query: str, doc_type: str | None = None, limit: int = 20) -> list[dict]:
    """`search` over records already in memory: `docs` as index.load_docs gives them ({path, data, body}).

    The import path for a long-running caller (the bot) that keeps its own index; the CLI keeps using
    index.db. Same matching (every word somewhere in id, title, frontmatter values or body, ignoring case);
    hits come newest first, then by id, where the SQLite index ranks full-text hits by relevance."""
    terms = [t.lower() for t in query.split() if t]
    if not terms:
        raise SearchError("empty query")
    hits = []
    for d in docs:
        x = d["data"]
        if doc_type and x.get("type") != doc_type:
            continue
        text = "\n".join([str(x.get("id") or ""), str(x.get("title") or ""), d["body"], *_field_values(x)]).lower()
        if all(t in text for t in terms):
            hits.append(d)
    hits.sort(key=lambda d: str(d["data"].get("id")))
    hits.sort(key=lambda d: "" if d["data"].get("date") is None else str(d["data"]["date"]), reverse=True)
    out = []
    for d in hits[:limit]:
        x = d["data"]
        row = {"id": str(x["id"]), "type": str(x["type"]), "title": x.get("title"),
               "date": None if x.get("date") is None else str(x["date"]), "owner": x.get("owner"),
               "status": x.get("status"), "path": d["path"]}
        out.append({**row, "snippet": _snippet(d["body"], terms)})
    return out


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
    if hasattr(con, "setlimit"):   # Python 3.11+
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, SQL_MAX_BYTES)
        con.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, SQL_MAX_COLUMNS)
    deadline = time.monotonic() + SQL_SECONDS
    con.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
    try:
        cur = con.execute(body)
        names = [d[0] for d in cur.description or []]
        rows, size = [], 0
        for row in cur:
            size += sum(len(v) if isinstance(v, (str, bytes)) else 8 for v in row)
            if size > SQL_MAX_RESULT:
                raise SearchError("sql error: the result is too large; select fewer columns or add LIMIT")
            rows.append(row)
            if limit and len(rows) >= limit:
                break
    except sqlite3.DatabaseError as e:
        raise SearchError(f"sql error: {e}") from None
    finally:
        con.set_authorizer(None)
        con.set_progress_handler(None, 0)
    return names, [tuple(r) for r in rows]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Search the records index.")
    ap.add_argument("query", nargs="*", help="words to find (all must appear)")
    ap.add_argument("--type", help="only this document type (task, approval, expense, meeting, ...)")
    ap.add_argument("--sql", help="run one read-only SELECT against the index instead")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="index file (default: .aljal/index.db)")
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
