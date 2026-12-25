#!/usr/bin/env python3
"""What changed in the records while a person was away, read-only: the records half of '놓친 거'.

    python3 scripts/catchup.py --owner @jun                              # the last 7 days
    python3 scripts/catchup.py --owner @jun --since 2026-12-10
    python3 scripts/catchup.py --owner @jun --since 2026-12-10T14:03:00+09:00 --format slack
    python3 scripts/catchup.py examples/records --since 2026-12-01 --today 2026-12-14 --format json

Since `--since` (a day, or a moment with its UTC offset; default 7 days before today):
  (since then: by their `date`, or first committed after --since, as minutes written up on Monday are)
  새 결정          decisions recorded since then, team-wide, with what each replaces (supersedes) or
                   changes in part (amends)
  내게 온 업무     tasks given to --owner since then (their `date`), with who asked and the due date
  내게 온 품의     approvals waiting for --owner as approver, requested since then
  상태 바뀐 기록   records whose status is not what it was at --since, and that concern --owner (owner,
                   approver, requested_by or deciders; without --owner, every record). Read from git:
                   the status in the last commit before --since against the files as they are now
                   (uncommitted edits included). Outside a git repository, only what the records say
                   themselves: `decided_at` and `done_at` since then.

The bot's `놓친 거` runs this with the moment the person last spoke in the channel; the chat part of
that answer (a summary of the channel) is the bot's, not this script's.
The chat formats (slack, discord, telegram, naverworks) turn @handles into mentions, like report.py.
Read-only (git is only read). Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import report  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DAYS = 7
STATUS = {
    "proposed": "제안", "accepted": "확정", "rejected": "반려", "superseded": "대체됨",
    "open": "열림", "doing": "진행 중", "blocked": "막힘", "done": "완료", "dropped": "취소",
    "draft": "초안", "requested": "승인 대기", "approved": "승인", "cancelled": "취소", "purchased": "구매함",
    "closed": "닫힘", "final": "확정", "needs_info": "확인 대기", "recorded": "확정", "active": "사용 중",
}
PEOPLE_FIELDS = ("owner", "approver", "requested_by", "deciders")


def label(status) -> str:
    return STATUS.get(str(status), str(status)) if status not in (None, "") else "없음"


def parse_since(text: str, tz: dt.tzinfo) -> dt.datetime:
    """`YYYY-MM-DD` (the start of that day in the company's timezone) or an ISO moment."""
    if len(text) == 10:
        return dt.datetime.combine(dt.date.fromisoformat(text), dt.time(), tz)
    moment = dt.datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=tz)


def _md(d: dt.date) -> str:
    return f"{d.month}/{d.day}"


def _people(data: dict) -> set[str]:
    out = set()
    for key in PEOPLE_FIELDS:
        v = data.get(key)
        out |= {str(x) for x in (v if isinstance(v, list) else [v]) if x}
    return out


# --------------------------------------------------------------------------- status at --since (git)

def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8")


def git_before(root: Path, since: dt.datetime) -> dict[Path, str | None] | None:
    """Resolved path -> status at `since` of every record file changed after it (None: the file is new).
    None when `root` is not in a git repository."""
    if _git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        return None
    base = _git(root, "rev-list", "-1", f"--before={since.isoformat()}", "HEAD").stdout.strip()
    if base:
        changed = _git(root, "diff", "--name-only", "--relative", base, "--", ".").stdout.split("\n")
    else:   # nothing committed before --since: every record is new
        changed = []
    out: dict[Path, str | None] = {}
    for rel in filter(None, changed):
        if not rel.endswith(".md"):
            continue
        old = _git(root, "show", f"{base}:./{rel}")
        status = None
        if old.returncode == 0:
            try:
                status = validate.parse_frontmatter(old.stdout)[0].get("status")
            except validate.FrontmatterError:
                pass
        out[(root / rel).resolve()] = status
    return out


# --------------------------------------------------------------------------- what changed

def build(docs: list[dict], since: dt.datetime, owner: str | None,
          before: dict[Path, str | None] | None = None) -> dict:
    """The four lists. `before` is git_before()'s answer (None: not a git repository)."""
    start = since.date()
    by_id = {str(d["data"].get("id")): d["data"] for d in docs if d["data"].get("id")}
    decisions, tasks, approvals, changes = [], [], [], []
    for d in docs:
        data = d["data"]
        t, day = data.get("type"), report._date(data.get("date"))
        key = Path(d["path"]).resolve()
        new = bool(day and (day >= start or (before is not None and key in before and before[key] is None)))
        if t == "decision" and new:
            links = []
            if data.get("supersedes"):
                links.append({"doc": str(data["supersedes"]), "how": "supersedes"})
            links += [{"doc": str(x), "how": "amends"} for x in (data.get("amends") or []) if x]
            for c in links:
                c["title"] = by_id.get(c["doc"], {}).get("title")
            decisions.append({"doc": data.get("id"), "title": data.get("title"), "status": data.get("status"),
                              "owner": data.get("owner"), "date": day.isoformat(), "changes": links})
        elif t == "task" and new and owner and data.get("owner") == owner:
            tasks.append({"doc": data.get("id"), "title": data.get("title"), "status": data.get("status"),
                          "requested_by": data.get("requested_by"), "due": str(data.get("due") or ""),
                          "date": day.isoformat()})
        elif (t == "approval" and new and owner and data.get("approver") == owner
              and data.get("status") == "requested"):
            approvals.append({"doc": data.get("id"), "title": data.get("title"), "owner": data.get("owner"),
                              "amount": data.get("amount"), "needed_by": str(data.get("needed_by") or ""),
                              "date": day.isoformat()})
        if owner and owner not in _people(data) or owner is None and t in report.PERSONAL:
            continue
        now = data.get("status")
        if before is not None:
            if key in before and before[key] is not None and before[key] != now:
                changes.append({"doc": data.get("id"), "type": t, "title": data.get("title"), "from": before[key],
                                "to": now})
        else:
            when = report._date(data.get("decided_at") or data.get("done_at") or "")
            if when and when >= start:
                changes.append({"doc": data.get("id"), "type": t, "title": data.get("title"), "from": None,
                                "to": now})
    by_day = lambda x: (x["date"], x["doc"] or "")  # noqa: E731
    return {"decisions": sorted(decisions, key=by_day), "tasks": sorted(tasks, key=by_day),
            "approvals": sorted(approvals, key=by_day), "changes": sorted(changes, key=lambda x: x["doc"] or ""),
            "source": "git" if before is not None else "fields"}


# --------------------------------------------------------------------------- text

def _decision(x: dict) -> str:
    line = f"- {x['doc']} {x['title']} ({label(x['status'])}, {_md(dt.date.fromisoformat(x['date']))})"
    for c in x["changes"]:
        verb = "대체" if c["how"] == "supersedes" else "일부 변경"
        line += f" · {c['doc']}" + (f" {c['title']}" if c.get("title") else "") + f" {verb}"
    return line


def _task(x: dict) -> str:
    notes = [f"~{x['due']}" if x["due"] else "기한 없음"]
    if x.get("requested_by"):
        notes.append(f"{x['requested_by']} 요청")
    notes.append(label(x["status"]))
    return f"- {x['doc']} {x['title']} ({', '.join(notes)})"


def _approval(x: dict) -> str:
    return (f"- {x['doc']} {x['title']} {report._won(x['amount'])} ({x['owner']} 요청"
            + (f", {x['needed_by']}까지 필요" if x["needed_by"] else "") + ")")


def _change(x: dict) -> str:
    move = f"{label(x['from'])} → {label(x['to'])}" if x["from"] is not None else f"지금 {label(x['to'])}"
    return f"- {x['doc']} {x['title']}: {move}"


def to_markdown(data: dict, since: dt.datetime, owner: str | None) -> str:
    when = _md(since.date()) + ("" if since.time() == dt.time() else f" {since:%H:%M}")
    lines = [f"# 놓친 기록 {when} 이후" + (f" · {owner}" if owner else ""), ""]
    sections = [
        ("새 결정", [_decision(x) for x in data["decisions"]]),
        ("내게 온 업무", [_task(x) for x in data["tasks"]]),
        ("내게 온 품의", [_approval(x) for x in data["approvals"]]),
        ("상태 바뀐 기록", [_change(x) for x in data["changes"]]),
    ]
    empty = True
    for title, items in sections:
        if items:
            empty = False
            lines += [f"## {title} ({len(items)})", ""] + items + [""]
    if empty:
        lines.append("그동안 바뀐 기록이 없습니다.")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="What changed in the records since a day or moment (read-only).")
    ap.add_argument("root", nargs="?", default=str(ROOT / "records"))
    ap.add_argument("--owner", help="@handle: their tasks, approvals and status changes (decisions are team-wide)")
    ap.add_argument("--since", help="YYYY-MM-DD or an ISO moment (default: 7 days before today)")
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
    tz = config.timezone(cfg)
    today = dt.date.fromisoformat(args.today) if args.today else config.today(cfg)
    try:
        since = (parse_since(args.since, tz) if args.since
                 else dt.datetime.combine(today - dt.timedelta(days=DEFAULT_DAYS), dt.time(), tz))
    except ValueError:
        sys.exit(f"--since must be YYYY-MM-DD or an ISO date and time, not {args.since!r}")
    docs = report.load(root)
    data = build(docs, since, args.owner, git_before(root, since))
    if args.format == "json":
        print(json.dumps({"since": since.isoformat(), "today": str(today), "owner": args.owner, **data},
                         ensure_ascii=False, indent=2))
        return 0
    text = to_markdown(data, since, args.owner)
    if args.format in report.ID_COLUMNS:
        bold = "*" if args.format == "slack" else "**"
        print(report.to_chat(text, report.chat_ids(docs, report.ID_COLUMNS[args.format]), bold), end="")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
