#!/usr/bin/env python3
"""One person's work, read-only: the "내 할 일" view, and the weekly summary sent on Mondays.

    python3 scripts/mywork.py --owner @jun                  # 내 할 일: 오늘, 이번 주, 승인할 것, 남은 초안
    python3 scripts/mywork.py --owner @jun --weekly         # 주간 정리: 밀린 업무, 이번 주 약속, 열린 업무, 지난주 결정
    python3 scripts/mywork.py --weekly                      # the same for the whole team
    python3 scripts/mywork.py examples/records --owner @jun --today 2026-12-14 --format json

Weeks start on Monday: 이번 주 is today to Sunday, 지난주 the Monday to Sunday before this week.

내 할 일 (`--owner`; Slack's App Home tab and a pinned Discord DM show it):
  - 오늘: tasks overdue or due today, expenses waiting for this person (as in the morning brief)
  - 이번 주: tasks due after today until Sunday; external-meeting follow-up dates this week
  - 승인할 것: approvals waiting for this person as approver
  - 남은 초안: agent-written records waiting for this person's review, and mail/SMS drafts under
    drafts/ written for this person (their `owner`, else the owner of the record they came from)
    in the last DRAFT_DAYS days
주간 정리 (`--weekly`):
  - 밀린 업무: open tasks past due
  - 이번 주 약속: what we promised outside, due today to Sunday: action lines of external meetings,
    tasks whose source is an external meeting, and the meeting's follow-up date (followup_due)
  - 열린 업무: the other open tasks, by due date
  - 지난주 결정: decisions recorded last week, team-wide, with the decision each replaces
    (supersedes) or changes in part (amends)

Tasks are those of scripts/report.py: TASK documents, and unchecked `- [ ] … (@who, ~date)` lines
of documents that have no TASK documents.
The chat formats (slack, discord, telegram, naverworks) turn @handles into mentions, like report.py.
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
import config  # noqa: E402
import report  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FAR = 3650          # days: every open task counts, however far its due date
DRAFT_DAYS = 14     # mail/SMS drafts older than this are no longer "남은 초안"
STATUS = {"proposed": "제안", "accepted": "확정", "rejected": "반려", "superseded": "대체됨"}
FILE_DATE = re.compile(r"-(\d{8})-")


def week(today: dt.date) -> tuple[dt.date, dt.date]:
    monday = today - dt.timedelta(days=today.weekday())
    return monday, monday + dt.timedelta(days=6)


def _md(d: dt.date) -> str:
    return f"{d.month}/{d.day}"


def _by_id(docs: list[dict]) -> dict[str, dict]:
    return {str(d["data"].get("id")): d["data"] for d in docs if d["data"].get("id")}


def external_source(item: dict, by_id: dict[str, dict]) -> str:
    """The external meeting a task item comes from ("" when none): its own EXT line, or a TASK's source."""
    doc = str(item.get("doc") or "")
    src = doc if doc.startswith("EXT-") else str(by_id.get(doc, {}).get("source") or "")
    return src if src.startswith("EXT-") else ""


def annotate(docs: list[dict], items: list[dict]) -> list[dict]:
    """Task items, those promised in an external meeting marked with it (`ext`) and its company."""
    by_id = _by_id(docs)
    out = []
    for x in items:
        ext = external_source(x, by_id)
        out.append({**x, "ext": ext, "company": by_id.get(ext, {}).get("company")} if ext else x)
    return out


def followups(docs: list[dict], start: dt.date, end: dt.date, owner: str | None) -> list[dict]:
    """External meetings whose follow-up date (followup_due) falls between start and end."""
    out = []
    for d in docs:
        data = d["data"]
        due = report._date(data.get("followup_due"))
        if (data.get("type") == "external-meeting" and due and start <= due <= end
                and owner in (None, data.get("owner"))):
            out.append({"doc": data.get("id"), "what": f"{data.get('company') or data.get('title')} 후속 연락",
                        "owner": data.get("owner"), "due": due.isoformat(), "status": "open",
                        "blocked_reason": None, "ext": data.get("id"), "company": data.get("company")})
    return out


def commitments(docs: list[dict], tasks: list[dict], today: dt.date, owner: str | None) -> list[dict]:
    """What we promised outside that is due today to Sunday (`tasks` annotated)."""
    sunday = week(today)[1]
    out = [x for x in tasks if x.get("ext") and today <= (report._date(x["due"]) or dt.date.min) <= sunday]
    out += followups(docs, today, sunday, owner)
    return sorted(out, key=lambda x: (x["due"], x["owner"] or "", x["doc"] or ""))


def decisions(docs: list[dict], today: dt.date) -> list[dict]:
    """Decisions recorded last week, with what each one replaces or changes."""
    monday = week(today)[0]
    start, end = monday - dt.timedelta(days=7), monday - dt.timedelta(days=1)
    by_id = _by_id(docs)
    out = []
    for d in docs:
        data = d["data"]
        day = report._date(data.get("date"))
        if data.get("type") != "decision" or not day or not start <= day <= end:
            continue
        changes = []
        if data.get("supersedes"):
            changes.append({"doc": str(data["supersedes"]), "how": "supersedes"})
        changes += [{"doc": str(x), "how": "amends"} for x in (data.get("amends") or []) if x]
        for c in changes:
            c["title"] = by_id.get(c["doc"], {}).get("title")
        out.append({"doc": data.get("id"), "title": data.get("title"), "status": data.get("status"),
                    "owner": data.get("owner"), "date": day.isoformat(), "changes": changes})
    return sorted(out, key=lambda x: (x["date"], x["doc"] or ""))


def mail_drafts(root: Path, docs: list[dict], today: dt.date, owner: str | None) -> list[dict]:
    """Drafts under drafts/ (status draft) written for `owner` in the last DRAFT_DAYS days."""
    folder = root.resolve().parent / "drafts"
    if not folder.is_dir():
        return []
    by_id = _by_id(docs)
    out = []
    for f in sorted(folder.glob("*.md")):
        try:
            data, _, _ = validate.parse_frontmatter(f.read_text(encoding="utf-8"))
        except (validate.FrontmatterError, OSError, UnicodeDecodeError):
            continue
        if data.get("status") != "draft":
            continue
        source = by_id.get(str(data.get("source") or ""), {})
        who = data.get("owner") or source.get("owner")   # who it was written for (write_draft), else the record's
        m = FILE_DATE.search(f.name)
        made = (dt.datetime.strptime(m.group(1), "%Y%m%d").date() if m else report._date(source.get("date")))
        if not who or owner not in (None, who) or not made or (today - made).days > DRAFT_DAYS:
            continue
        out.append({"doc": str(data.get("source")), "path": f"drafts/{f.name}", "owner": who,
                    "to": data.get("to"), "subject": data.get("subject"), "date": made.isoformat()})
    return out


def build(docs: list[dict], today: dt.date, owner: str | None, root: Path | None = None,
          rules: dict | None = None) -> dict:
    """The 내 할 일 view as data."""
    rep = report.build(docs, today, FAR, owner, None, rules)
    sunday = week(today)[1]
    later = [x for x in rep["tasks_week"] if report._date(x["due"]) <= sunday]
    week_items = sorted(annotate(docs, later) + followups(docs, today + dt.timedelta(days=1), sunday, owner),
                        key=lambda x: (x["due"], x["owner"] or "", x["doc"] or ""))
    return {
        "today_tasks": annotate(docs, rep["tasks_overdue"] + rep["tasks_today"]) + followups(docs, today, today, owner),
        "today_expenses": rep["explain_overdue"] + rep["expenses_to_confirm"] + rep["expenses_to_explain"],
        "week": week_items,
        "approvals": rep["approvals_pending"],
        "review": rep["review"],
        "mail_drafts": mail_drafts(root, docs, today, owner) if root else [],
    }


def build_weekly(docs: list[dict], today: dt.date, owner: str | None) -> dict:
    """The weekly summary as data."""
    rep = report.build(docs, today, FAR, owner, None, None)
    upcoming = annotate(docs, rep["tasks_today"] + rep["tasks_week"])
    promised = commitments(docs, upcoming, today, owner)
    shown = {(x["doc"], x["what"]) for x in promised}
    return {
        "overdue": annotate(docs, rep["tasks_overdue"]),
        "commitments": promised,
        "open": [x for x in upcoming if (x["doc"], x["what"]) not in shown],
        "decisions": decisions(docs, today),
    }


# --------------------------------------------------------------------------- text

def _task(x: dict, owner: str | None) -> str:
    x = report.shown(x)
    line = report._task_line(x)
    if x.get("company"):
        line += f" · {x['company']}"
    return line.replace(f"- {owner} ", "- ", 1) if owner else line


def _expense(x: dict, owner: str | None) -> str:
    x = report.shown(x)
    what = x.get("check") or (f"영수증 없는 카드 결제, {x['days']}일 지남" if x.get("days") else "영수증 없는 카드 결제")
    who = "" if owner else f"{x['owner']} "
    return f"- {who}{x['doc']} {x['title']} {report._won(x['amount'])} ({x['date']}): {what}{report._marks(x)}"


def _approval(x: dict, owner: str | None) -> str:
    x = report.shown(x)
    who = "" if owner else f"{x['approver']} "
    return (f"- {who}{x['doc']} {x['title']} {report._won(x['amount'])} ({x['owner']} 요청"
            + (f", {x['needed_by']}까지 필요" if x.get("needed_by") else "") + ")")


def _review(x: dict, owner: str | None) -> str:
    x = report.shown(x)
    who = "" if owner else f"{x['owner']} "
    return f"- {who}{x['doc']} {x['title']} ({x['status']}, 검토 대기)"


def _mail(x: dict, owner: str | None) -> str:
    who = "" if owner else f"{x['owner']} "
    return f"- {who}`{x['path']}` {x.get('subject') or ''} (받는 사람: {x.get('to') or '-'})".rstrip()


def _decision(x: dict) -> str:
    day = dt.date.fromisoformat(x["date"])
    line = f"- {x['doc']} {x['title']} ({STATUS.get(x['status'], x['status'])}, {_md(day)})"
    for c in x["changes"]:
        verb = "대체" if c["how"] == "supersedes" else "일부 변경"
        line += f" · {c['doc']}" + (f" {c['title']}" if c.get("title") else "") + f" {verb}"
    return line


def to_markdown(view: dict, today: dt.date, owner: str | None) -> str:
    sunday = week(today)[1]
    lines = [f"# 내 할 일 {today.isoformat()}" + (f" · {owner}" if owner else ""), ""]
    sections = [
        ("오늘", [_task(x, owner) for x in view["today_tasks"]] + [_expense(x, owner) for x in view["today_expenses"]]),
        (f"이번 주 ~{_md(sunday)}", [_task(x, owner) for x in view["week"]]),
        ("승인할 것", [_approval(x, owner) for x in view["approvals"]]),
        ("남은 초안", [_review(x, owner) for x in view["review"]] + [_mail(x, owner) for x in view["mail_drafts"]]),
    ]
    for title, items in sections:
        lines += [f"## {title} ({len(items)})", ""] + (items or ["- 없음"]) + [""]
    return "\n".join(lines).rstrip() + "\n"


def weekly_markdown(w: dict, today: dt.date, owner: str | None) -> str:
    monday, sunday = week(today)
    last = monday - dt.timedelta(days=7)
    lines = [f"# 주간 정리 {_md(monday)}~{_md(sunday)}" + (f" · {owner}" if owner else ""), ""]
    sections = [
        ("밀린 업무", [_task(x, owner) for x in w["overdue"]]),
        ("이번 주 약속", [_task(x, owner) for x in w["commitments"]]),
        ("열린 업무", [_task(x, owner) for x in w["open"]]),
        (f"지난주 결정 {_md(last)}~{_md(monday - dt.timedelta(days=1))}", [_decision(x) for x in w["decisions"]]),
    ]
    empty = True
    for title, items in sections:
        if items:
            empty = False
            lines += [f"## {title} ({len(items)})", ""] + items + [""]
    if empty:
        lines.append("이번 주 챙길 것이 없습니다.")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="One person's work: the 내 할 일 view or the weekly summary.")
    ap.add_argument("root", nargs="?", default=str(ROOT / "records"))
    ap.add_argument("--owner", help="@handle (the view needs one; the weekly without one covers the team)")
    ap.add_argument("--weekly", action="store_true", help="the weekly summary instead of the view")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today in aljal.toml's timezone)")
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
    docs = report.load(root)
    monday, sunday = week(today)
    if args.weekly:
        data = build_weekly(docs, today, args.owner)
        text = weekly_markdown(data, today, args.owner)
    else:
        data = build(docs, today, args.owner, root, cfg["expense_rules"])
        text = to_markdown(data, today, args.owner)
    if args.format == "json":
        print(json.dumps({"today": str(today), "owner": args.owner, "week_start": str(monday),
                          "week_end": str(sunday), **data}, ensure_ascii=False, indent=2))
    elif args.format in report.ID_COLUMNS:
        bold = "*" if args.format == "slack" else "**"
        print(report.to_chat(text, report.chat_ids(docs, report.ID_COLUMNS[args.format]), bold), end="")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
