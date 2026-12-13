#!/usr/bin/env python3
"""Pre-meeting brief from the records: the past meetings with a company or person, the
decisions still in force, and the open tasks and promises tied to them. Records only.

    python3 scripts/index.py                     # build the index first
    python3 scripts/prep.py 한빛정밀
    python3 scripts/prep.py 김대표 --json
    python3 scripts/prep.py 한빛정밀 --days 30 --today 2026-12-08

What counts as tied to the counterpart:
  direct meetings   external meetings (EXT) whose `company` or `counterparts` match, every other
                    EXT of the companies found that way, and meetings whose title or tags name it
  mention meetings  meetings that only mention it, or a direct meeting's id, in their text (a weekly
                    meeting with one agenda item on it). They are listed with a snippet; their other
                    decisions and tasks are not pulled in.
  decisions, tasks  listed in a direct meeting (`decisions`, `tasks`), with a direct meeting as
                    `source`, or naming the counterpart or a direct meeting id in their own text

Printed (--json gives the same as data):
  meetings          tied meetings of the last --days days (default 90), newest first;
                    `older_meetings` the five newest before that
  decisions         in force: accepted and not replaced. `supersedes` / `superseded_by` chains are
                    followed to the newest accepted decision (`replaces` lists what it replaced, newest
                    first); a decision that amends another comes with it (`amends`, and `amended_by` on
                    the other), even when only one of them is tied directly
  proposed          decisions still waiting for a person: tied ones, and proposed changes to a decision
                    in force (`proposed_changes` on that decision)
  replaced          tied decisions marked superseded whose replacement is not accepted yet
  stale             replaced decisions still marked accepted: a person should set them superseded
  tasks             open TASK documents (proposed, open, doing, blocked), soonest due first
  action_items      unchecked `- [ ] … (@who, ~date)` lines of tied meetings that have no TASK documents
                    (an EXT's 우리가 약속한 것 and 다음 단계); from a mention meeting only the lines
                    that name the counterpart. `late_days` when the due date has passed
Decisions, tasks and promises come from every tied meeting, however old: --days limits only the
meeting list.

Names: a company matches without spaces, punctuation or (주). A person matches an EXT counterpart
written "이름 (직함)" by the name, or by surname + the last word of the role as people say it:
"박팀장" and "박상훈 팀장님" both find "박상훈 (생산기술팀 팀장)". `companies` says which companies
matched; two or more means the name is ambiguous.

`brief(con, query, today, days)` reads the SQLite index (this CLI); `brief_docs(docs, query, today, days)`
takes records already in memory (the bot's index, shaped as index.load_docs gives them). Read-only.
Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import match  # noqa: E402
import report  # noqa: E402
import search  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = search.DEFAULT_DB
DEFAULT_DAYS = 90
OLDER_SHOWN = 5
SEARCH_LIMIT = 1000
MEETING_TYPES = ("external-meeting", "meeting")
LIVE = {"accepted", "superseded"}     # decision statuses that took effect at some point
HONORIFIC = re.compile(r"(님|씨)$")
ROLE = re.compile(r"\s*\(.*$")         # '박상훈 (생산기술팀 팀장)' -> '박상훈'


# --------------------------------------------------------------------------- loading and names

def load(con: sqlite3.Connection) -> dict[str, dict]:
    """Every indexed record: id -> {id, type, title, date, status, owner, path, fields, body}."""
    out: dict[str, dict] = {}
    for r in con.execute("SELECT id, type, title, date, owner, status, path, frontmatter, body FROM docs"
                         " ORDER BY path"):
        out.setdefault(r["id"], {"id": r["id"], "type": r["type"], "title": r["title"], "date": r["date"],
                                 "owner": r["owner"], "status": r["status"], "path": r["path"],
                                 "fields": json.loads(r["frontmatter"]), "body": r["body"]})
    return out


def from_docs(docs) -> dict[str, dict]:
    """`load` for records already in memory ({path, data, body} as index.load_docs gives them)."""
    out: dict[str, dict] = {}
    for d in sorted(docs, key=lambda d: d["path"]):
        x = d["data"]
        i = str(x["id"])
        out.setdefault(i, {"id": i, "type": str(x["type"]), "title": x.get("title"),
                           "date": None if x.get("date") is None else str(x["date"]), "owner": x.get("owner"),
                           "status": x.get("status"), "path": d["path"], "fields": x, "body": d["body"]})
    return out


def _norm(text) -> str:
    """Lowercase, without spaces, punctuation or (주): '(주)한빛 정밀' -> '한빛정밀'."""
    return match._norm_merchant(str(text or ""))


def _norm_query(query: str) -> str:
    return HONORIFIC.sub("", _norm(query))


def _ids(value) -> list[str]:
    if value in (None, ""):
        return []
    return [str(v) for v in (value if isinstance(value, list) else [value]) if v not in (None, "")]


def person_names(counterpart: str) -> set[str]:
    """How people call an EXT counterpart, normalized:
    '박상훈 (생산기술팀 팀장)' -> {'박상훈', '박상훈팀장', '박팀장'}."""
    m = re.match(r"^\s*([^()]+?)\s*(?:\(([^()]*)\))?\s*$", str(counterpart or ""))
    if not m:
        return {_norm(counterpart)} - {""}
    name, role = m.group(1).strip(), (m.group(2) or "").split()
    out = {_norm(name)}
    if role and name:
        title = role[-1]
        out |= {_norm(name + title), _norm(name[0] + title)}
        if len(name) >= 4:             # two-syllable surnames: 남궁, 선우, 제갈
            out.add(_norm(name[:2] + title))
    return out - {""}


def _person_hit(q: str, counterpart: str) -> bool:
    names = person_names(counterpart)
    return q in names or any(len(n) >= 3 and n in q for n in names)


def _company_hit(q: str, company) -> bool:
    c = _norm(company)
    if not c or not q:
        return False
    return (len(q) >= 2 and q in c) or (len(c) >= 3 and c in q)


def _names_it(label: str, text: str) -> bool:
    words = [_norm(w) for w in label.split()]
    words = [w for w in words if w]
    return bool(words) and all(w in _norm(text) for w in words)


def _name_text(doc: dict) -> str:
    """The parts of a record that say who it is about: title, tags, company, counterparts."""
    f = doc["fields"]
    return " ".join([doc.get("title") or ""] + _ids(f.get("tags")) + _ids(f.get("company"))
                    + _ids(f.get("counterparts")))


def _text_hits(find, terms: list[str], types: tuple[str, ...]) -> dict[str, str]:
    """id -> snippet of every record of `types` whose text contains one of `terms` (scripts/search.py).
    `find(term, type)` is search.search on the index or search.search_docs on records in memory."""
    out: dict[str, str] = {}
    for term in terms:
        for t in types:
            try:
                hits = find(term, t)
            except search.SearchError:
                continue
            for h in hits:
                out.setdefault(h["id"], h["snippet"])
    return out


def _unique(items) -> list:
    seen, out = set(), []
    for x in items:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _date(value) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _newest_first(docs: list[dict]) -> list[dict]:
    return sorted(docs, key=lambda d: (str(d.get("date") or ""), d["id"]), reverse=True)


# --------------------------------------------------------------------------- decisions

class Decisions:
    """Which decisions are in force, following `supersedes` / `superseded_by` and `amends`."""

    def __init__(self, docs: dict[str, dict]):
        self.docs = {i: d for i, d in docs.items() if d["type"] == "decision"}
        self.succ: dict[str, set] = defaultdict(set)      # id -> decisions that replace it
        self.pred: dict[str, set] = defaultdict(set)      # id -> decisions it replaced
        self.amenders: dict[str, set] = defaultdict(set)  # id -> decisions that change a part of it
        for i, d in self.docs.items():
            f = d["fields"]
            for old in _ids(f.get("supersedes")):
                self._link(old, i)
            for new in _ids(f.get("superseded_by")):
                self._link(i, new)
            for base in _ids(f.get("amends")):
                self.amenders[base].add(i)

    def _link(self, old: str, new: str) -> None:
        if old in self.docs and new in self.docs and old != new:
            self.succ[old].add(new)
            self.pred[new].add(old)

    def status(self, i: str) -> str | None:
        return self.docs[i]["status"] if i in self.docs else None

    def heads(self, start: str) -> list[str]:
        """Where `start` ends up after every replacement that took effect (itself when none did)."""
        heads, seen, todo = [], set(), [start]
        while todo:
            cur = todo.pop()
            if cur in seen:
                continue
            seen.add(cur)
            nxt = [s for s in self.succ.get(cur, ()) if self.status(s) in LIVE]
            if nxt:
                todo += nxt
            else:
                heads.append(cur)
        return heads

    def in_force_from(self, start: str) -> set[str]:
        return {h for h in self.heads(start) if self.status(h) == "accepted"}

    def replaced(self, i: str) -> list[str]:
        """Everything `i` replaced, directly or down the chain, newest first."""
        seen, todo = set(), list(self.pred.get(i, ()))
        while todo:
            cur = todo.pop()
            if cur not in seen:
                seen.add(cur)
                todo += self.pred.get(cur, ())
        seen.discard(i)
        return [d["id"] for d in _newest_first([self.docs[x] for x in seen])]

    def view(self, tied: set[str]) -> dict:
        tied = {t for t in tied if t in self.docs}
        in_force: set[str] = set()
        replaced: set[str] = set()
        for t in tied:
            if self.status(t) not in LIVE:
                continue
            for h in self.heads(t):
                if self.status(h) == "accepted":
                    in_force.add(h)
                elif self.status(h) == "superseded":
                    replaced.add(h)
        # a decision that amends another comes with it, both ways, until nothing new comes in
        todo = list(in_force)
        while todo:
            i = todo.pop()
            related = set(_ids(self.docs[i]["fields"].get("amends"))) | self.amenders.get(i, set())
            for r in related:
                for h in self.in_force_from(r) - in_force:
                    in_force.add(h)
                    todo.append(h)

        proposed = {t for t in tied if self.status(t) == "proposed"}
        changes: dict[str, list[dict]] = defaultdict(list)
        for i, d in self.docs.items():
            if d["status"] != "proposed":
                continue
            f = d["fields"]
            for kind, targets in (("supersedes", _ids(f.get("supersedes"))), ("amends", _ids(f.get("amends")))):
                for target in targets:
                    if target in in_force | replaced | tied:
                        proposed.add(i)
                    if target in in_force:
                        changes[target].append({"id": i, "title": d["title"], "kind": kind})

        def brief_of(i: str) -> dict:
            d = self.docs.get(i)
            return {"id": i, "title": d["title"] if d else None, "status": d["status"] if d else None,
                    "in_force": i in in_force}

        def entry(i: str) -> dict:
            d, f = self.docs[i], self.docs[i]["fields"]
            return {"id": i, "title": d["title"], "date": d["date"], "status": d["status"],
                    "source": f.get("source"), "path": d["path"], "replaces": self.replaced(i),
                    "amends": [brief_of(b) for b in _ids(f.get("amends"))],
                    "amended_by": [brief_of(a) for a in sorted(self.amenders.get(i, set()) & in_force)],
                    "proposed_changes": sorted(changes.get(i, []), key=lambda c: c["id"])}

        def pending(i: str) -> dict:
            d, f = self.docs[i], self.docs[i]["fields"]
            return {"id": i, "title": d["title"], "date": d["date"], "status": d["status"],
                    "source": f.get("source"), "path": d["path"],
                    "supersedes": [brief_of(x) for x in _ids(f.get("supersedes"))],
                    "amends": [brief_of(x) for x in _ids(f.get("amends"))]}

        def gone(i: str) -> dict:
            d, f = self.docs[i], self.docs[i]["fields"]
            waiting = sorted(s for s in self.succ.get(i, ()) if self.status(s) == "proposed")
            return {"id": i, "title": d["title"], "date": d["date"], "path": d["path"],
                    "by": _unique(_ids(f.get("superseded_by")) + waiting)}

        order = [d["id"] for d in _newest_first([self.docs[i] for i in in_force | proposed | replaced])]
        stale = {}
        for i in order:
            for r in self.replaced(i) if i in in_force else []:
                if self.status(r) == "accepted":
                    stale.setdefault(r, {"id": r, "title": self.docs[r]["title"], "by": i})
        return {"decisions": [entry(i) for i in order if i in in_force],
                "proposed": [pending(i) for i in order if i in proposed],
                "replaced": [gone(i) for i in order if i in replaced],
                "stale": sorted(stale.values(), key=lambda x: x["id"])}


# --------------------------------------------------------------------------- the brief

def _action_items(doc: dict, today: dt.date, only: list[str] | None = None) -> list[dict]:
    """Unchecked action lines of a meeting; with `only`, just the lines naming one of those."""
    out = []
    for section, lines in validate.sections_of(validate._strip_html_comments(doc["body"])).items():
        for line in lines:
            m = report.ACTION.match(line.strip())
            if not m or (only is not None and not any(_names_it(o, m["what"]) for o in only)):
                continue
            item = {"doc": doc["id"], "section": section, "what": m["what"], "owner": m["who"], "due": m["due"]}
            due = _date(m["due"])
            if due and due < today:
                item["late_days"] = (today - due).days
            out.append(item)
    return out


def _meeting(doc: dict, how: str, snippet: str | None) -> dict:
    f = doc["fields"]
    out = {"id": doc["id"], "type": doc["type"], "date": doc["date"], "title": doc["title"],
           "status": doc["status"], "match": how, "path": doc["path"]}
    if doc["type"] == "external-meeting":
        out.update(company=f.get("company"), counterparts=_ids(f.get("counterparts")),
                   followup_due=f.get("followup_due"))
    if snippet:
        out["snippet"] = re.sub(r"#+ ", "", snippet)
    return out


def brief(con: sqlite3.Connection, query: str, today: dt.date, days: int = DEFAULT_DAYS) -> dict:
    """The pre-meeting brief for `query` (a company, a person, or a keyword) as data, from the index."""
    _query(query)
    return _brief(load(con), lambda term, t: search.search(con, term, t, limit=SEARCH_LIMIT), query, today, days)


def brief_docs(docs, query: str, today: dt.date, days: int = DEFAULT_DAYS) -> dict:
    """`brief` over records already in memory ({path, data, body} as index.load_docs gives them)."""
    _query(query)
    docs = list(docs)
    return _brief(from_docs(docs), lambda term, t: search.search_docs(docs, term, t, limit=SEARCH_LIMIT),
                  query, today, days)


def _query(query: str) -> None:
    if not _norm_query(" ".join(str(query or "").split())):
        raise search.SearchError("empty query")


def _brief(docs: dict[str, dict], find, query: str, today: dt.date, days: int) -> dict:
    query = " ".join(str(query or "").split())
    q = _norm_query(query)
    meetings = {i: d for i, d in docs.items() if d["type"] in MEETING_TYPES}

    # 1. external meetings with this company or person, then every EXT of the companies found
    found: dict[str, str] = {}         # company, normalized -> as the newest meeting writes it
    people, direct = [], {}
    for d in _newest_first(list(meetings.values())):
        i, f = d["id"], d["fields"]
        if d["type"] != "external-meeting":
            continue
        if _company_hit(q, f.get("company")):
            direct[i] = "company"
        for c in _ids(f.get("counterparts")):
            if _person_hit(q, c):
                direct.setdefault(i, "counterpart")
                people.append(c)
        if i in direct and _norm(f.get("company")):
            found.setdefault(_norm(f["company"]), str(f["company"]))
    people = _unique(people)
    for i, d in meetings.items():
        if d["type"] == "external-meeting" and _norm(d["fields"].get("company")) in found:
            direct.setdefault(i, "company")
    companies = list(found.values())
    # 2. meetings whose title or tags name it
    labels = _unique([query] + companies)
    for i, d in meetings.items():
        if any(_names_it(label, _name_text(d)) for label in labels):
            direct.setdefault(i, "title")

    # 3. what else names it, or a direct meeting, in its text
    terms = _unique([query] + companies + [ROLE.sub("", p) for p in people])
    refs = sorted(direct)
    mention = _text_hits(find, terms + refs, MEETING_TYPES)
    mention = {i: s for i, s in mention.items() if i not in direct and i in meetings}

    decisions = Decisions(docs)
    tied = set(_text_hits(find, terms + refs, ("decision",)))
    for i in direct:
        tied |= set(_ids(meetings[i]["fields"].get("decisions")))
    tied |= {i for i, d in decisions.docs.items() if d["fields"].get("source") in direct}
    dec = decisions.view(tied)

    sources = set(direct) | {d["id"] for d in dec["decisions"] + dec["proposed"]}
    task_ids = set(_text_hits(find, terms + refs, ("task",)))
    for i in direct:
        task_ids |= set(_ids(meetings[i]["fields"].get("tasks")))
    task_ids |= {i for i, d in docs.items() if d["type"] == "task" and d["fields"].get("source") in sources}
    tasks = []
    for i in task_ids:
        d = docs.get(i)
        if not d or d["type"] != "task" or d["status"] not in report.OPEN_TASK:
            continue
        f = d["fields"]
        item = {"id": i, "title": d["title"], "owner": d["owner"], "due": f.get("due"), "status": d["status"],
                "source": f.get("source"), "path": d["path"]}
        if f.get("blocked_reason"):
            item["blocked_reason"] = f["blocked_reason"]
        due = _date(f.get("due"))
        if due and due < today:
            item["late_days"] = (today - due).days
        tasks.append(item)
    tasks.sort(key=lambda t: (str(t["due"] or "9999"), t["id"]))

    items = []
    for i in direct:
        if not (meetings[i]["type"] == "meeting" and meetings[i]["fields"].get("tasks")):
            items += _action_items(meetings[i], today)
    for i in mention:
        if not (meetings[i]["type"] == "meeting" and meetings[i]["fields"].get("tasks")):
            items += _action_items(meetings[i], today, only=terms + refs)
    items.sort(key=lambda x: (x["due"], x["doc"], x["what"]))

    since = today - dt.timedelta(days=days)
    listed = [_meeting(meetings[i], "direct" if i in direct else "mention", mention.get(i))
              for i in list(direct) + list(mention)]
    listed = _newest_first(listed)
    recent = [m for m in listed if (_date(m["date"]) or dt.date.min) >= since]
    older = [{"id": m["id"], "date": m["date"], "title": m["title"], "match": m["match"]}
             for m in listed if m not in recent]
    out = {"query": query, "today": today.isoformat(), "days": days, "since": since.isoformat(),
           "companies": companies, "people": people, "meetings": recent,
           "older_meetings": older[:OLDER_SHOWN], "older_count": len(older), **dec,
           "tasks": tasks, "action_items": items}
    out["found"] = any(out[k] for k in ("meetings", "older_meetings", "decisions", "proposed", "replaced",
                                        "tasks", "action_items"))
    return out


# --------------------------------------------------------------------------- text

def _late(x: dict) -> str:
    return f", {x['late_days']}일 지남" if x.get("late_days") else ""


def to_text(b: dict) -> str:
    if not b["found"]:
        return (f"기록에서 '{b['query']}'와 관련된 미팅·결정·업무를 찾지 못했습니다.\n"
                "회사 정식 이름이나 상대 이름(기록에 적힌 대로)으로 다시 찾아 보세요.\n")
    lines = [f"# {b['query']} 미팅 준비 · {b['today']}", "기록에서만 모았습니다."]
    if b["companies"]:
        lines.append("회사: " + ", ".join(b["companies"]) + (" (둘 이상: 어느 쪽인지 확인)"
                                                            if len(b["companies"]) > 1 else ""))
    lines += ["", f"## 최근 미팅 ({b['days']}일)"]
    for m in b["meetings"]:
        kind = "외부" if m["type"] == "external-meeting" else "내부"
        text = f"- {m['id']} {m['date']} {kind} · {m['title']}"
        if m.get("counterparts"):
            text += " · 상대 " + ", ".join(m["counterparts"])
        if m.get("followup_due"):
            text += f" · 다음 연락 ~{m['followup_due']}"
        if m["match"] == "mention":
            text += f" · 언급: {m.get('snippet') or ''}"
        lines.append(text)
    if not b["meetings"]:
        lines.append("- 없음")
    if b["older_count"]:
        lines.append(f"- 그 전 {b['older_count']}건: " + ", ".join(f"{m['id']} ({m['date']})"
                                                                  for m in b["older_meetings"]))
    lines += ["", "## 지금 유효한 결정"]
    for d in b["decisions"]:
        text = f"- {d['id']} {d['title']} ({d['date']})"
        if d["replaces"]:
            text += " · 대체: " + ", ".join(d["replaces"])
        if d["amends"]:
            text += " · 일부 변경: " + ", ".join(f"{a['id']} {a['title'] or ''}".strip() for a in d["amends"])
        lines.append(text)
        for a in d["amended_by"]:
            lines.append(f"  - 일부 변경됨: {a['id']} {a['title']}")
        for c in d["proposed_changes"]:
            lines.append(f"  - 바꾸자는 제안: {c['id']} {c['title']} ({'대체' if c['kind'] == 'supersedes' else '일부 변경'})")
    if not b["decisions"]:
        lines.append("- 없음")
    if b["proposed"]:
        lines += ["", "## 결정 대기 (제안, 아직 확정 전)"]
        for d in b["proposed"]:
            text = f"- {d['id']} {d['title']} ({d['date']})"
            if d["supersedes"] or d["amends"]:
                text += " · 대상: " + ", ".join(x["id"] for x in d["supersedes"] + d["amends"])
            lines.append(text)
    if b["replaced"]:
        lines += ["", "## 대체된 결정 (대신할 결정이 아직 확정 전)"]
        for d in b["replaced"]:
            lines.append(f"- {d['id']} {d['title']}" + (" → " + ", ".join(d["by"]) if d["by"] else ""))
    if b["stale"]:
        lines += ["", "## 고칠 기록"]
        for d in b["stale"]:
            lines.append(f"- {d['id']} {d['title']}: {d['by']}로 대체됐는데 아직 accepted (superseded로 바꿀 것)")
    lines += ["", "## 열린 업무"]
    for t in b["tasks"]:
        lines.append(f"- {t['id']} {t['title']} ({t['owner']}, ~{t['due']}, {t['status']}{_late(t)})")
    if not b["tasks"]:
        lines.append("- 없음")
    lines += ["", "## 열린 약속·다음 단계"]
    for x in b["action_items"]:
        lines.append(f"- {x['what']} ({x['owner']}, ~{x['due']}{_late(x)}) · {x['doc']} {x['section']}")
    if not b["action_items"]:
        lines.append("- 없음")
    return "\n".join(lines) + "\n"


def _today() -> dt.date:
    try:
        return config.today(config.load(start=ROOT))
    except config.ConfigError:
        return dt.date.today()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pre-meeting brief from the records index.")
    ap.add_argument("query", nargs="+", help="company or person as the records write it (한빛정밀, 김대표)")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS,
                    help=f"list meetings of the last N days (default {DEFAULT_DAYS})")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today in aljal.toml's timezone)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="index file (default: .aljal/index.db)")
    args = ap.parse_args(argv)
    if args.days < 1:
        ap.error("--days must be 1 or more")
    try:
        today = dt.date.fromisoformat(args.today) if args.today else _today()
    except ValueError:
        ap.error("--today is YYYY-MM-DD")
    try:
        con = search.connect(args.db)
        result = brief(con, " ".join(args.query), today, args.days)
    except search.SearchError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(to_text(result), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
