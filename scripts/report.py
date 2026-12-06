#!/usr/bin/env python3
"""Operations digest: what needs a person's attention today.

Reads records/ and lists
  - overdue and upcoming action items (unchecked `- [ ] ... (@who, ~date)` lines)
  - agent-written drafts waiting for a person's review
  - decisions whose review_by date has come
  - external follow-ups coming due
  - open onboarding / offboarding checklists
  - services renewing soon and services with a single admin (inventory)

    python3 scripts/report.py                       # markdown, all owners
    python3 scripts/report.py --owner @jun          # one person's digest
    python3 scripts/report.py --format json --today 2026-12-14

Read-only. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ACTION = re.compile(r"^- \[ \] (?P<what>.+) \((?P<who>@[A-Za-z0-9_.-]+), ~(?P<due>\d{4}-\d{2}-\d{2})\)$")
KST = dt.timezone(dt.timedelta(hours=9))  # records are written in KST; CI runners are on UTC
FINAL = {"final", "accepted", "rejected", "posted", "done", "active"}


def _date(v) -> dt.date | None:
    """First YYYY-MM-DD in the value, so table cells like '2027-03-15 (연 결제)' work."""
    m = re.search(r"\d{4}-\d{2}-\d{2}", str(v))
    try:
        return dt.date.fromisoformat(m.group(0)) if m else None
    except ValueError:
        return None


def table(body: str, section: str) -> list[dict]:
    """Rows of the first table in `## section`, keyed by that table's own header row.

    Reading cells by column name keeps the digest working when a register gains a
    column, and on a company copy that has not added the new column yet.
    """
    content = validate.sections_of(body).get(section, [])
    head = next((line.strip() for line in content if line.strip().startswith("|")), None)
    if head is None:
        return []
    header = [c.strip() for c in head.strip("|").split("|")]
    return validate.table_rows(content, header) or []


def load(root: Path) -> list[dict]:
    docs = []
    for f in sorted(root.rglob("*.md")):
        if f.name == "README.md" or f.parent.name == "templates":
            continue
        try:
            data, body, _ = validate.parse_frontmatter(f.read_text(encoding="utf-8"))
        except validate.FrontmatterError:
            continue
        if data.get("type"):
            docs.append({"path": f, "data": data, "body": body})
    return docs


def build(docs: list[dict], today: dt.date, horizon: int, owner: str | None,
          weekly: bool = False) -> dict:
    soon = today + dt.timedelta(days=horizon)
    out = {k: [] for k in ("overdue", "upcoming", "review", "decisions_to_revisit",
                           "external_followups", "open_checklists", "renewals", "single_admin")}

    def mine(*who) -> bool:
        return owner is None or owner in who

    for d in docs:
        data, body = d["data"], d["body"]
        doc_id, typ, status = data.get("id"), data.get("type"), data.get("status")
        for line in validate._strip_html_comments(body).split("\n"):
            m = ACTION.match(line.strip())
            if not m or not mine(m["who"]):
                continue
            due = _date(m["due"])
            item = {"doc": doc_id, "what": m["what"], "owner": m["who"], "due": m["due"]}
            if due and due < today:
                out["overdue"].append(item)
            elif due and due <= soon:
                out["upcoming"].append(item)

        if (data.get("created_by") == "agent" and not data.get("reviewed_by")
                and status not in FINAL and mine(data.get("owner"))):
            out["review"].append({"doc": doc_id, "type": typ, "title": data.get("title"),
                                  "owner": data.get("owner"), "status": status})

        if typ == "decision" and status == "accepted":
            rb = _date(data.get("review_by", ""))
            if rb and rb <= soon and mine(data.get("owner")):
                out["decisions_to_revisit"].append({"doc": doc_id, "title": data.get("title"),
                                                    "review_by": str(rb)})

        if typ == "external-meeting":
            fd = _date(data.get("followup_due", ""))
            if fd and fd <= soon and mine(data.get("owner")):
                out["external_followups"].append({"doc": doc_id, "company": data.get("company"),
                                                  "followup_due": str(fd), "overdue": fd < today})

        if typ in ("onboarding", "offboarding") and status == "open" and mine(data.get("owner"), data.get("person")):
            boxes = re.findall(r"^- \[([ xX])\]", body, flags=re.M)
            out["open_checklists"].append({"doc": doc_id, "person": data.get("person"),
                                           "done": sum(b != " " for b in boxes), "total": len(boxes)})

        if typ == "saas-inventory":
            for r in table(body, "목록"):
                service, admin = r.get("서비스", ""), r.get("관리자", "")
                admins = re.findall(r"@[A-Za-z0-9_.-]+", admin)
                # structural, not urgent: list it in the Monday digest only, so the daily one stays short
                if len(admins) == 1 and owner is None and (today.weekday() == 0 or weekly):
                    out["single_admin"].append({"service": service, "admin": admins[0]})
                renew = _date(r.get("갱신일", ""))
                if renew and today <= renew <= today + dt.timedelta(days=30) and mine(*admins):
                    out["renewals"].append({"service": service, "renews": str(renew), "admin": admin,
                                            "monthly": r.get("월 비용", "")})

    for k in ("overdue", "upcoming"):
        out[k].sort(key=lambda x: x["due"])
    return out


TITLES = {
    "overdue": "기한 지난 액션아이템",
    "upcoming": "다가오는 액션아이템",
    "review": "사람 검토를 기다리는 에이전트 초안",
    "decisions_to_revisit": "다시 볼 결정",
    "external_followups": "외부 후속 연락",
    "open_checklists": "진행 중인 온보딩·오프보딩",
    "renewals": "30일 안에 갱신되는 서비스",
    "single_admin": "관리자가 한 명뿐인 서비스",
}


def to_markdown(rep: dict, today: dt.date, owner: str | None) -> str:
    lines = [f"# 운영 현황 {today.isoformat()}" + (f" · {owner}" if owner else ""), ""]
    fmt = {
        "overdue": lambda x: f"- {x['due']} {x['owner']} {x['what']} ({x['doc']})",
        "upcoming": lambda x: f"- {x['due']} {x['owner']} {x['what']} ({x['doc']})",
        "review": lambda x: f"- {x['doc']} {x['title']} — {x['owner']} 검토 필요",
        "decisions_to_revisit": lambda x: f"- {x['doc']} {x['title']} (검토일 {x['review_by']})",
        "external_followups": lambda x: f"- {x['followup_due']} {x['company']} ({x['doc']})"
                                        + (" — 기한 지남" if x["overdue"] else ""),
        "open_checklists": lambda x: f"- {x['doc']} {x['person']} {x['done']}/{x['total']}",
        "renewals": lambda x: f"- {x['renews']} {x['service']} {x['monthly']} (관리자 {x['admin']})",
        "single_admin": lambda x: f"- {x['service']}: {x['admin']}만 관리자. 그 사람이 없으면 아무도 못 고칩니다",
    }
    empty = True
    for key, title in TITLES.items():
        if rep[key]:
            empty = False
            lines += [f"## {title} ({len(rep[key])})", ""] + [fmt[key](x) for x in rep[key]] + [""]
    if empty:
        lines.append("챙길 것이 없습니다.")
    return "\n".join(lines).rstrip() + "\n"


def to_slack(markdown: str) -> str:
    """Slack mrkdwn has no headings: turn `#`/`##` lines into bold lines."""
    out = []
    for line in markdown.split("\n"):
        if line.startswith("#"):
            out.append("*" + line.lstrip("#").strip() + "*")
        else:
            out.append(line)
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Operations digest from records/.")
    ap.add_argument("root", nargs="?", default=str(ROOT / "records"))
    ap.add_argument("--today", default=dt.datetime.now(KST).date().isoformat(), help="YYYY-MM-DD (default: today in KST)")
    ap.add_argument("--days", type=int, default=7, help="how far ahead counts as upcoming (default 7)")
    ap.add_argument("--owner", help="only items for this @handle")
    ap.add_argument("--weekly", action="store_true", help="include the Monday-only structural checks")
    ap.add_argument("--format", choices=["markdown", "slack", "json"], default="markdown")
    args = ap.parse_args(argv)
    root = Path(args.root)
    if not root.exists():
        sys.exit(f"{root} does not exist")
    today = dt.date.fromisoformat(args.today)
    rep = build(load(root), today, args.days, args.owner, args.weekly)
    if args.format == "json":
        print(json.dumps({"today": str(today), "owner": args.owner, **rep}, ensure_ascii=False, indent=2))
    elif args.format == "slack":
        print(to_slack(to_markdown(rep, today, args.owner)), end="")
    else:
        print(to_markdown(rep, today, args.owner), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
