#!/usr/bin/env python3
"""Morning brief: what needs a person's attention today.

Reads the records and lists, person by person:
  - tasks overdue, due today and due this week (TASK documents, plus unchecked
    `- [ ] ... (@who, ~date)` lines in documents that have no TASK documents;
    a meeting that lists `tasks` is tracked through those, not its lines)
  - approvals waiting for their approver, approvals whose spending passed
    110% of the approved amount (재승인 필요), and approved money still being spent
    ("승인 64만 / 집행 42만 / 잔액 22만", for OPEN_DAYS after the decision or the last receipt;
    the numbers come from scripts/spend.py, as on the bot's cards)
  - expenses waiting for the person who spent (needs_info, or a card match to confirm)
  - card payments drafted from a statement without a receipt (소명 대기), by person;
    those paid more than 7 days ago go to the top of the brief
  - expenses in those lists that touch a company rule (aljal.toml [expense_rules]) are marked
  - card statement rows that no expense explains (scripts/match.py, read-only here)
  - agent-written drafts waiting for a person's review
  - services renewing in the next 30 days (INV-SAAS)

    python3 scripts/report.py                          # records/, markdown
    python3 scripts/report.py examples/records --today 2026-12-14
    python3 scripts/report.py --owner @jun --format slack      # or --format discord, telegram, naverworks
    python3 scripts/report.py --format json --cards cards/card-2026-12.csv

Card statements: every CSV in `<records>/../cards/` unless --cards is given.
The chat formats (slack, discord, telegram, naverworks) turn @handles into mentions using INV-PEOPLE's
Slack ID, Discord ID, Telegram ID or NAVER WORKS ID column.
Read-only. Standard library only.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import expense_rules  # noqa: E402
import spend  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ACTION = re.compile(r"^- \[ \] (?P<what>.+) \((?P<who>@[A-Za-z0-9_.-]+), ~(?P<due>\d{4}-\d{2}-\d{2})\)$")
OPEN_TASK = {"proposed", "open", "doing", "blocked"}
OVER_BUDGET = spend.OVER_BUDGET
OPEN_DAYS = 7   # an approval's spending shows this long after the decision or its last receipt
EXPLAIN_WITHIN = 7      # days after payment before a card payment without a receipt goes to the top
# types with their own section: their drafts are not repeated under "review"
OWN_SECTION = {"task", "expense", "approval"}
ID_COLUMNS = {"slack": "Slack ID", "discord": "Discord ID", "telegram": "Telegram ID",
              "kakaowork": "KakaoWork ID", "teams": "Teams ID", "naverworks": "NAVER WORKS ID"}   # INV-PEOPLE column per chat format


def _date(v) -> dt.date | None:
    """First YYYY-MM-DD in the value, so table cells like '2027-03-15 (연 결제)' work."""
    m = re.search(r"\d{4}-\d{2}-\d{2}", str(v))
    try:
        return dt.date.fromisoformat(m.group(0)) if m else None
    except ValueError:
        return None


def table(body: str, section: str) -> list[dict]:
    """Rows of the first table in `## section`, keyed by that table's own header row.

    Reading cells by column name keeps the brief working when a register gains a
    column (INV-PEOPLE's Slack ID, Discord ID), and on a company copy that has not added it yet.
    """
    content = validate.sections_of(body).get(section, [])
    head = next((line.strip() for line in content if line.strip().startswith("|")), None)
    if head is None:
        return []
    header = [c.strip() for c in validate._row_cells(head)]
    return validate.table_rows(content, header) or []


def load(root: Path) -> list[dict]:
    docs = []
    for f in sorted(root.rglob("*.md")):
        if f.name == "README.md" or f.parent.name == "templates":
            continue
        try:
            data, body, _ = validate.parse_frontmatter(f.read_text(encoding="utf-8"))
        except (validate.FrontmatterError, UnicodeDecodeError, OSError):   # validate.py names such a file
            continue
        if data.get("type"):
            docs.append({"path": f, "data": data, "body": body})
    return docs


def chat_ids(docs: list[dict], column: str = "Slack ID") -> dict[str, str]:
    """@handle -> user id from INV-PEOPLE's `column` (rows with an empty cell are left out)."""
    out = {}
    for d in docs:
        if d["data"].get("type") == "people":
            for r in table(d["body"], "목록"):
                if r.get("핸들", "").startswith("@") and r.get(column):
                    out[r["핸들"]] = r[column]
    return out


def slack_ids(docs: list[dict]) -> dict[str, str]:
    return chat_ids(docs, "Slack ID")


def waits_for_receipt(data: dict) -> bool:
    """A card payment drafted from a statement line that still has no receipt and no confirm (소명 대기)."""
    return (data.get("type") == "expense" and data.get("status") == "needs_info" and not data.get("attachment")
            and data.get("match_state") == "matched" and bool(data.get("match_ref")))


def _final_statuses() -> dict[str, set]:
    try:
        return {name: set(s.final_statuses) for name, s in validate.load_schemas().items()}
    except (OSError, ValueError, KeyError):
        return {}


def build(docs: list[dict], today: dt.date, horizon: int = 7, owner: str | None = None,
          cards: list[dict] | None = None, rules: dict | None = None) -> dict:
    """The brief as data. `cards` are card rows without a receipt (match.run(...)["no_receipt"]).
    `rules` is aljal.toml [expense_rules]: expenses listed here that touch one carry their warnings."""
    soon = today + dt.timedelta(days=horizon)
    finals = _final_statuses()
    out = {k: [] for k in TITLES}

    def mine(*who) -> bool:
        return owner is None or owner in who

    def add_task(item: dict) -> None:
        due = _date(item["due"])
        if not due or due > soon:
            return
        if due < today:
            item["late_days"] = (today - due).days
            out["tasks_overdue"].append(item)
        elif due == today:
            out["tasks_today"].append(item)
        else:
            out["tasks_week"].append(item)

    # approved, spent and remaining per approval: the same numbers the bot's cards show
    money = spend.table([d["data"] for d in docs])

    for d in docs:
        data, body = d["data"], d["body"]
        doc_id, typ, status = data.get("id"), data.get("type"), data.get("status")

        if typ == "task":
            if status in OPEN_TASK and mine(data.get("owner")):
                add_task({"doc": doc_id, "what": data.get("title"), "owner": data.get("owner"),
                          "due": str(data.get("due")), "status": status,
                          "blocked_reason": data.get("blocked_reason")})
        elif typ != "project" and not (typ == "meeting" and data.get("tasks")):
            # documents without TASK documents: their unchecked action lines are the tasks (a project's work lines
            # are the AI staff's, not a person's to do)
            for line in validate._strip_html_comments(body).split("\n"):
                m = ACTION.match(line.strip())
                if m and mine(m["who"]):
                    add_task({"doc": doc_id, "what": m["what"], "owner": m["who"], "due": m["due"],
                              "status": "open", "blocked_reason": None})

        if typ == "approval":
            amount = data.get("amount")
            if status == "requested" and mine(data.get("approver")):
                out["approvals_pending"].append({"doc": doc_id, "title": data.get("title"),
                                                 "approver": data.get("approver"), "owner": data.get("owner"),
                                                 "amount": amount, "needed_by": _str(data.get("needed_by"))})
            m = money.get(doc_id)
            if m and status in ("approved", "purchased") and m["approved"] is not None:
                item = {"doc": doc_id, "title": data.get("title"), "approver": data.get("approver"),
                        "owner": data.get("owner"), "approved_amount": m["approved"], "spent": m["spent"],
                        "recorded": m["recorded"], "pending": m["pending"], "remaining": m["remaining"],
                        "line": spend.line(m)}
                if m["over"]:
                    if mine(data.get("approver"), data.get("owner")):
                        out["approvals_over"].append(item)
                elif m["remaining"] > 0 and mine(data.get("owner")):
                    seen = [x for x in (_date(data.get("decided_at")), _date(data.get("date")),
                                        _date(m["last_spent"])) if x]
                    if seen and (today - max(seen)).days <= OPEN_DAYS:
                        out["approvals_open"].append(item)

        if typ == "expense" and mine(data.get("owner")) and waits_for_receipt(data):
            paid = _date(data.get("date"))
            days = (today - paid).days if paid else 0
            out["explain_overdue" if days > EXPLAIN_WITHIN else "expenses_to_explain"].append(
                {"doc": doc_id, "title": data.get("title"), "owner": data.get("owner"), "amount": data.get("amount"),
                 "date": _str(data.get("date")), "days": days, "ref": data.get("match_ref"),
                 "rules": _rule_texts(data, rules)})
        elif typ == "expense" and mine(data.get("owner")):
            reasons = []
            if status == "needs_info":
                reasons.append("내용 확인")
            if data.get("match_state") == "candidate":
                reasons.append(f"카드 내역 {data.get('match_ref')} 이 맞는지")
            if reasons:
                out["expenses_to_confirm"].append({"doc": doc_id, "title": data.get("title"), "owner": data.get("owner"),
                                                   "amount": data.get("amount"), "date": _str(data.get("date")),
                                                   "check": ", ".join(reasons), "rules": _rule_texts(data, rules)})

        final = finals.get(typ, {"final", "accepted", "rejected", "done", "active"})
        if (data.get("created_by") == "agent" and not data.get("reviewed_by") and status not in final
                and (typ not in OWN_SECTION or (typ == "approval" and status == "draft"))
                and (typ != "project" or status == "review")   # an active project is work going on, not a draft
                and mine(data.get("owner"))):
            out["review"].append({"doc": doc_id, "type": typ, "title": data.get("title"),
                                  "owner": data.get("owner"), "status": status})

        if typ == "saas-inventory":
            for r in table(body, "목록"):
                admins = re.findall(r"@[A-Za-z0-9_.-]+", r.get("관리자", ""))
                renew = _date(r.get("갱신일", ""))
                if renew and today <= renew <= today + dt.timedelta(days=30) and mine(*admins):
                    out["renewals"].append({"service": r.get("서비스", ""), "renews": str(renew),
                                            "admin": r.get("관리자", ""), "monthly": r.get("월 비용", "")})

    if owner is None:
        out["cards_without_receipt"] = list(cards or [])

    for k in ("tasks_overdue", "tasks_today", "tasks_week"):
        out[k].sort(key=lambda x: (x["owner"] or "", x["due"], x["doc"] or ""))
    out["approvals_pending"].sort(key=lambda x: (x["approver"] or "", x["doc"]))
    out["approvals_open"].sort(key=lambda x: (x["owner"] or "", x["doc"]))
    out["expenses_to_confirm"].sort(key=lambda x: (x["owner"] or "", x["date"] or "", x["doc"]))
    for k in ("explain_overdue", "expenses_to_explain"):
        out[k].sort(key=lambda x: (x["owner"] or "", x["date"] or "", x["doc"]))
    out["cards_without_receipt"].sort(key=lambda x: (x["date"], x["ref"]))
    out["renewals"].sort(key=lambda x: x["renews"])
    return out


def _rule_texts(data: dict, rules: dict | None) -> list[str]:
    return [w["text"] for w in expense_rules.warnings(data, rules)] if rules else []


def _marks(x: dict) -> str:
    return f" · 회사 규칙: {', '.join(x['rules'])}" if x.get("rules") else ""


def _str(v):
    return None if v is None else str(v)


def _won(n) -> str:
    return f"{n:,}원" if isinstance(n, int) else "금액 미상"


def _task_line(x: dict) -> str:
    notes = []
    if x.get("late_days"):
        notes.append(f"{x['late_days']}일 지남")
    if x["status"] == "proposed":
        notes.append("수락 전")
    elif x["status"] == "doing":
        notes.append("진행 중")
    elif x["status"] == "blocked":
        notes.append(f"막힘: {x.get('blocked_reason') or '사유 없음'}")
    return f"- {x['owner']} {x['doc']} {x['what']} (~{x['due']}" + "".join(f", {n}" for n in notes) + ")"


TITLES = {
    "explain_overdue": f"소명 대기, 결제 {EXPLAIN_WITHIN}일 넘음 (영수증 없는 카드 결제)",
    "tasks_overdue": "기한 지난 업무",
    "tasks_today": "오늘 마감 업무",
    "tasks_week": "이번 주 업무",
    "approvals_pending": "승인 대기 품의",
    "approvals_over": "재승인 필요 품의 (지출이 승인 금액의 110% 초과)",
    "approvals_open": "집행 중 품의",
    "expenses_to_confirm": "확인 대기 지출",
    "expenses_to_explain": "소명 대기 (영수증 없는 카드 결제)",
    "cards_without_receipt": "영수증 없는 카드 내역",
    "review": "검토 대기 초안",
    "renewals": "30일 안에 갱신되는 서비스",
}

LINES = {
    "tasks_overdue": _task_line,
    "tasks_today": _task_line,
    "tasks_week": _task_line,
    "approvals_pending": lambda x: f"- {x['approver']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['owner']} 요청"
                                   + (f", {x['needed_by']}까지 필요" if x.get("needed_by") else "") + ")",
    "approvals_over": lambda x: f"- {x['approver']} {x['doc']} {x['title']}: {x['line']}",
    "approvals_open": lambda x: f"- {x['owner']} {x['doc']} {x['title']}: {x['line']}",
    "expenses_to_confirm": lambda x: f"- {x['owner']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['date']}): "
                                     f"{x['check']}{_marks(x)}",
    "explain_overdue": lambda x: f"- {x['owner']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['date']}, "
                                 f"{x['days']}일 지남){_marks(x)}",
    "expenses_to_explain": lambda x: f"- {x['owner']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['date']})"
                                     f"{_marks(x)}",
    "cards_without_receipt": lambda x: f"- {x['date']} {_won(x['amount'])} {x['merchant']} ({x['ref']})",
    "review": lambda x: f"- {x['owner']} {x['doc']} {x['title']} ({x['status']})",
    "renewals": lambda x: f"- {x['renews']} {x['service']} {x['monthly']} (관리자 {x['admin']})",
}


PER_PERSON = {"explain_overdue", "expenses_to_explain"}


def to_markdown(rep: dict, today: dt.date, owner: str | None) -> str:
    lines = [f"# 아침 브리핑 {today.isoformat()}" + (f" · {owner}" if owner else ""), ""]
    empty = True
    for key, title in TITLES.items():
        if rep.get(key):
            empty = False
            head = f"## {title} ({len(rep[key])})"
            if key in PER_PERSON:   # "소명 대기 N건" for each person
                counts = collections.Counter(x["owner"] for x in rep[key])
                head += ": " + ", ".join(f"{who} {n}건" for who, n in sorted(counts.items()))
            lines += [head, ""] + [LINES[key](x) for x in rep[key]] + [""]
    if empty:
        lines.append("챙길 것이 없습니다.")
    return "\n".join(lines).rstrip() + "\n"


def to_slack(markdown: str, mentions: dict[str, str] | None = None) -> str:
    """Slack mrkdwn has no headings: `#` lines become bold. Known @handles become <@U…> mentions.
    `<` in a record stays text: `<!channel>` in a title would call everyone."""
    markdown = re.sub(r"&(?!(?:amp|lt|gt);)", "&amp;", markdown).replace("<", "&lt;")
    return to_chat(markdown, mentions, bold="*")


def to_discord(markdown: str, mentions: dict[str, str] | None = None) -> str:
    """Discord: `#` lines become **bold** (a heading is too loud for a DM); known @handles become <@id>."""
    return to_chat(markdown, mentions, bold="**")


def to_chat(markdown: str, mentions: dict[str, str] | None, bold: str) -> str:
    def mention(m: re.Match) -> str:
        handle = m.group(0)
        uid = (mentions or {}).get(handle) or (mentions or {}).get(handle.rstrip("."))
        return f"<@{uid}>" + handle[len(handle.rstrip(".")):] if uid else handle

    out = []
    for line in markdown.split("\n"):
        if mentions:
            line = re.sub(r"(?<![\w<@])@[A-Za-z0-9_.-]+", mention, line)
        out.append(bold + line.lstrip("#").strip() + bold if line.startswith("#") else line)
    return "\n".join(out)


def card_files(root: Path, given: list[str] | None) -> list[Path]:
    paths = [Path(p) for p in given] if given else [root.resolve().parent / "cards"]
    files = []
    for p in paths:
        if p.is_dir():
            files += sorted(p.glob("*.csv"))
        elif p.is_file():
            files.append(p)
        elif given:
            print(f"warning: {p} does not exist", file=sys.stderr)
    return files


def unreceipted_cards(root: Path, files: list[Path], cfg: dict) -> list[dict]:
    """Card rows no expense explains, matching in memory only (nothing is written)."""
    if not files:
        return []
    import match  # only needed when there are statements
    try:
        return match.run(files, root, cfg, write=False)["no_receipt"]
    except (match.CardFileError, OSError) as e:
        # a broken statement must not stop the morning brief
        print(f"warning: card statements skipped: {e}", file=sys.stderr)
        return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Morning brief from the records.")
    ap.add_argument("root", nargs="?", default=str(ROOT / "records"))
    ap.add_argument("--today", help="YYYY-MM-DD (default: today in aljal.toml's timezone)")
    ap.add_argument("--days", type=int, default=7, help="how far ahead counts as this week (default 7)")
    ap.add_argument("--owner", help="only items for this @handle")
    ap.add_argument("--cards", action="append", help="card statement CSV or folder (default: <records>/../cards/)")
    ap.add_argument("--no-cards", action="store_true", help="skip card statements")
    ap.add_argument("--format", choices=["markdown", "slack", "discord", "telegram", "kakaowork", "teams", "naverworks",
                                         "json"],
                    default="markdown")
    args = ap.parse_args(argv)
    root = Path(args.root)
    if not root.exists():
        sys.exit(f"{root} does not exist")
    try:
        cfg = config.load(start=root)
    except config.ConfigError as e:
        sys.exit(f"config error: {e}")
    today = dt.date.fromisoformat(args.today) if args.today else config.today(cfg)
    docs = load(root)
    cards = [] if args.no_cards or args.owner else unreceipted_cards(root, card_files(root, args.cards), cfg)
    rep = build(docs, today, args.days, args.owner, cards, cfg["expense_rules"])
    if args.format == "json":
        print(json.dumps({"today": str(today), "owner": args.owner, **rep}, ensure_ascii=False, indent=2))
    elif args.format in ID_COLUMNS:
        bold = "*" if args.format == "slack" else "**"
        print(to_chat(to_markdown(rep, today, args.owner), chat_ids(docs, ID_COLUMNS[args.format]), bold), end="")
    else:
        print(to_markdown(rep, today, args.owner), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
