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
  - confirmed expenses of the last UNAPPROVED_DAYS days at or above aljal.toml [approval] threshold that no
    approval covers, or only a rejected or cancelled one (사후 품의): only in the briefs (--owner)
    of the spender and of the approver, and not when the spender is the only approver
  - expenses waiting for the person who spent (needs_info, or a card match to confirm)
  - expenses whose card payment was cancelled (scripts/match.py), until a person removes or corrects the record
  - card payments drafted from a statement without a receipt (소명 대기), by person;
    those paid more than 7 days ago go to the top of the brief
  - expenses in those lists that touch a company rule (aljal.toml [expense_rules]) are marked
  - card statement rows that no expense explains (scripts/match.py, read-only here), and statements that
    could not be read: in the team's brief, or in the first approver's own (--owner) when aljal.toml [brief] channel
    is empty and so nobody gets the team's
  - agent-written drafts waiting for a person's review
  - services renewing in the next 30 days (INV-SAAS), and those whose renewal date has passed: until a person writes the
    next one, the next charge would come unannounced
  - records whose frontmatter cannot be read (a slip by hand): no other list, search or summary has them. In the
    team's brief, or in the first approver's own like the unreadable statements
While aljal.toml [brief] channel is empty, the first approver's own brief also has the tasks, approvals, open expenses
and renewals that wait on nobody but people who left (INV-PEOPLE).
Without --owner (the team's brief, for a channel) onboarding and offboarding records are left out; one that cannot be
read is named in the first approver's own brief.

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
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import expense_rules  # noqa: E402
import spend  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ENDED = re.compile(r"\(해지(\s*\d|\))")   # how skills/company-registers marks a service that was cancelled
ACTION = re.compile(r"^- \[ \] (?P<what>.+) \((?P<who>@[A-Za-z0-9_.-]+), ~(?P<due>\d{4}-\d{2}-\d{2})\)$")
OPEN_TASK = {"proposed", "open", "doing", "blocked"}
OVER_BUDGET = spend.OVER_BUDGET
OPEN_DAYS = 7   # an approval's spending shows this long after the decision or its last receipt
UNAPPROVED_DAYS = 7     # days after payment
EXPLAIN_WITHIN = 7      # days after payment before a card payment without a receipt goes to the top
# types with their own section: their drafts are not repeated under "review"
OWN_SECTION = {"task", "expense", "approval"}
PERSONAL = {"onboarding", "offboarding"}   # who joins or leaves: only in a person's own brief, never the team's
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


def _as_declared(data: dict, schemas: dict) -> dict:
    """`data` with each value of the kind its schema declares. validate.py names the hand edit; here a list where one
    value belongs, or a bare number as a name, must not stop everybody's brief."""
    schema = schemas.get(data["type"])
    kinds = {k: spec.get("type") for k, spec in schema.properties.items()} if schema else {}
    out = {}
    for k, v in data.items():
        kind = kinds.get(k)
        if isinstance(v, list):
            v = v if kind == "array" else None
        elif kind == "array" and v is not None:
            v = [v]
        elif kind == "string" and isinstance(v, int):
            v = str(v)
        out[k] = v
    return out


def _schemas() -> dict:
    try:
        return validate.load_schemas()
    except (OSError, ValueError, KeyError):
        return {}


def load(root: Path, unread: list[dict] | None = None) -> list[dict]:
    """The records under `root`. Those that cannot be read are left out, and added to `unread` when it is given."""
    docs = []
    schemas = _schemas()
    for f in sorted(root.rglob("*.md")):
        if f.name in validate.SKIP_NAMES or f.parent.name == "templates":
            continue
        try:
            data, body, _ = validate.parse_frontmatter(f.read_text(encoding="utf-8"))
        except (validate.FrontmatterError, UnicodeDecodeError, OSError):   # validate.py says what is wrong with it
            if unread is not None:
                rel = f.relative_to(root)
                unread.append({"file": (Path(root.resolve().name) / rel).as_posix(), "personal":
                               rel.parts[0] in PERSONAL or f.name.startswith(("ONB-", "OFF-"))})   # also misplaced
            continue
        if data.get("type") and isinstance(data["type"], str):
            docs.append({"path": f, "data": _as_declared(data, schemas), "body": body})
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


def leavers(docs: list[dict], today: dt.date) -> Callable[[str], bool]:
    """Whether a handle is nobody's any more: `퇴사` (the last working day still counts, as in bot/people.py) or no row.
    Without a register nobody has left."""
    rows = [r for d in docs if d["data"].get("type") == "people" for r in table(d["body"], "목록")]

    def here(status: str) -> bool:
        last = _date(status)
        return not status.startswith("퇴사") or (last is not None and today <= last)
    current = {r.get("핸들") for r in rows if here(r.get("상태", ""))}
    return lambda handle: bool(rows) and handle not in current


def waits_for_receipt(data: dict) -> bool:
    """A card payment drafted from a statement line that still has no receipt and no confirm (소명 대기)."""
    return (data.get("type") == "expense" and data.get("status") == "needs_info" and not data.get("attachment")
            and data.get("match_state") == "matched" and bool(data.get("match_ref")))


def _final_statuses() -> dict[str, set]:
    return {name: set(s.final_statuses) for name, s in _schemas().items()}


def build(docs: list[dict], today: dt.date, horizon: int = 7, owner: str | None = None,
          cards: list[dict] | None = None, rules: dict | None = None, approval: dict | None = None,
          bad_cards: list[str] | None = None, stands_in: bool = False, cancelled: list[dict] | None = None,
          unread: list[str] | None = None) -> dict:
    """The brief as data. `cards` are card rows without a receipt (match.run(...)["no_receipt"]), shown whoever
    `owner` is: the caller passes them only for a reader who may see them (`sees_cards`).
    `rules` is aljal.toml [expense_rules]: expenses listed here that touch one carry their warnings.
    `approval` is [approval]: without it no expense is held against the threshold. `bad_cards`: statements that
    could not be read. `stands_in`: `owner` also gets the tasks, approvals, open expenses and renewals of people
    who left (`sees_cards`). `cancelled`: every cancelled payment an expense stands for (`card_rows`); of these `owner` gets
    their own expenses. `unread`: records that could not be read, for this reader."""
    left = leavers(docs, today)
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
    asked = [d["data"] for d in docs if d["data"].get("type") == "approval"]
    spending = asked + [d["data"] for d in docs if d["data"].get("type") == "expense"]
    replaced = {str(d["data"].get("supersedes")) for d in docs   # str: a list written by hand stops no brief
                if d["data"].get("type") == "decision" and d["data"].get("status") != "rejected"}

    for d in docs:
        data, body = d["data"], d["body"]
        doc_id, typ, status = data.get("id"), data.get("type"), data.get("status")
        if owner is None and typ in PERSONAL:
            continue

        if typ == "task":
            nobody = left(data.get("owner"))
            if status in OPEN_TASK and (mine(data.get("owner")) or (stands_in and nobody)):
                add_task({"doc": doc_id, "what": data.get("title"), "owner": data.get("owner"),
                          "due": str(data.get("due")), "status": status,
                          "blocked_reason": data.get("blocked_reason"), **({"left": "owner"} if nobody else {})})
        elif typ != "project" and not (typ == "meeting" and data.get("tasks")):
            # documents without TASK documents: their unchecked action lines are the tasks (a project's work lines
            # are the AI staff's, not a person's to do)
            for line in validate._strip_html_comments(body).split("\n"):
                m = ACTION.match(line.strip())
                nobody = m and left(m["who"])
                if m and (mine(m["who"]) or (stands_in and nobody)):
                    add_task({"doc": doc_id, "what": m["what"], "owner": m["who"], "due": m["due"],
                              "status": "open", "blocked_reason": None, **({"left": "line"} if nobody else {})})

        if typ == "approval":
            amount = data.get("amount")
            nobody = left(data.get("approver"))
            if status == "requested" and (mine(data.get("approver")) or (stands_in and nobody)):
                out["approvals_pending"].append({"doc": doc_id, "title": data.get("title"),
                                                 "approver": data.get("approver"), "owner": data.get("owner"),
                                                 "amount": amount, "needed_by": _str(data.get("needed_by")),
                                                 **({"left": True} if nobody else {})})
            m = money.get(doc_id)
            if m and status in spend.OPEN and m["approved"] is not None:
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

        nobody = typ == "expense" and left(data.get("owner"))   # someone has to take it over
        whose = mine(data.get("owner")) or (stands_in and nobody)
        gone = {"left": _handover(data)} if nobody else {}
        if typ == "expense" and whose and waits_for_receipt(data):
            paid = _date(data.get("date"))
            days = (today - paid).days if paid else 0
            out["explain_overdue" if days > EXPLAIN_WITHIN else "expenses_to_explain"].append(
                {"doc": doc_id, "title": data.get("title"), "owner": data.get("owner"), "amount": data.get("amount"),
                 "date": _str(data.get("date")), "days": days, "ref": data.get("match_ref"),
                 "rules": _rule_texts(data, rules), **gone})
        elif typ == "expense" and whose:
            reasons = []
            if status == "needs_info":
                reasons.append("내용 확인")
            if data.get("match_state") == "candidate":
                reasons.append(f"카드 내역 {data.get('match_ref')} 이 맞는지")
            if reasons:
                out["expenses_to_confirm"].append({"doc": doc_id, "title": data.get("title"), "owner": data.get("owner"),
                                                   "amount": data.get("amount"), "date": _str(data.get("date")),
                                                   "check": ", ".join(reasons), "rules": _rule_texts(data, rules), **gone})

        if typ == "expense" and status == "recorded" and approval and isinstance(data.get("amount"), int):
            approver = next((a for a in config.approvers(data["amount"], {"approval": approval})
                             if a != data.get("owner")), None)   # nobody approves their own spending for the record
            paid = _date(data.get("date"))
            if (owner and approver and owner in (data.get("owner"), approver) and paid
                    and (today - paid).days <= UNAPPROVED_DAYS and not spend.standing(data, asked)):
                turned_down = [f"{a['id']} {spend.NOT_APPROVED[a['status']]}" for a in asked
                               if a.get("status") in spend.NOT_APPROVED
                               and (a.get("id") == data.get("approval") or doc_id in (a.get("expenses") or []))]
                out["expenses_unapproved"].append({"doc": doc_id, "title": data.get("title"), "owner": data.get("owner"),
                                                   "amount": data["amount"], "date": _str(data.get("date")),
                                                   "approver": approver, "why": ", ".join(turned_down) or "품의 없음",
                                                   "unspent": [a["id"] for a in spend.unspent_for(data, spending)]})

        final = finals.get(typ, {"final", "accepted", "rejected", "done", "active"})
        if (data.get("created_by") == "agent" and not data.get("reviewed_by") and status not in final
                and (typ not in OWN_SECTION or (typ == "approval" and status == "draft"))
                and (typ != "project" or status == "review")   # an active project is work going on, not a draft
                and (typ != "decision" or (status != "superseded" and doc_id not in replaced))
                and mine(data.get("owner"))):
            out["review"].append({"doc": doc_id, "type": typ, "title": data.get("title"),
                                  "owner": data.get("owner"), "status": status})

        if typ == "saas-inventory":
            for r in table(body, "목록"):
                admins = re.findall(r"@[A-Za-z0-9_.-]+", r.get("관리자", ""))
                renew = _date(r.get("갱신일", ""))
                nobody = bool(admins) and all(map(left, admins))
                passed = bool(renew and renew < today and re.match(r"\d{4}-", r["갱신일"]) and not ENDED.search(r.get("용도", "")))
                if (passed or renew and today <= renew <= today + dt.timedelta(days=30)) and (
                        mine(*admins) or (stands_in and nobody)):
                    out["renewals_passed" if passed else "renewals"].append({"service": r.get("서비스", ""), "renews": str(renew),
                                            "admin": r.get("관리자", ""), "monthly": r.get("월 비용", ""),
                                            **({"left": True} if nobody else {})})

    expenses = {d["data"].get("id"): d["data"] for d in docs if d["data"].get("type") == "expense"} if cancelled else {}
    for c in cancelled or []:
        partly = "net" in c
        for i in c["expenses"]:
            data = expenses.get(i, {})
            nobody = left(data.get("owner"))
            if data and (mine(data.get("owner")) or (stands_in and nobody)):
                out["expenses_refunded" if partly else "expenses_cancelled"].append(
                    {"doc": i, "title": data.get("title"), "owner": data.get("owner"), "amount": data.get("amount"),
                     "date": _str(data.get("date")), "ref": c["ref"], "sure": c["sure"], "row": c.get("row", False),
                     "others": [x for x in c["expenses"] if x != i],
                     "approvals": [a.get("id") for a in asked if i in (a.get("expenses") or [])],
                     **({"net": c["net"], "refunded": c["refunded"]} if partly else {}), **({"left": _handover(data)} if nobody else {})})
    out["cards_without_receipt"] = list(cards or [])
    out["cards_unreadable"] = [{"file": name} for name in bad_cards or []]
    out["records_unreadable"] = [{"file": name} for name in unread or []]

    def order(*keys):
        return lambda x: tuple(str(x[k] or "") for k in keys)
    for k in ("tasks_overdue", "tasks_today", "tasks_week"):
        out[k].sort(key=order("owner", "due", "doc"))
    out["approvals_pending"].sort(key=order("approver", "doc"))
    out["approvals_open"].sort(key=order("owner", "doc"))
    for k in ("expenses_unapproved", "expenses_cancelled", "expenses_refunded", "expenses_to_confirm", "explain_overdue", "expenses_to_explain"):
        out[k].sort(key=order("owner", "date", "doc"))
    out["cards_without_receipt"].sort(key=lambda x: (x["date"], x["ref"]))
    for k in ("renewals", "renewals_passed"):
        out[k].sort(key=lambda x: x["renews"])
    return out


def _rule_texts(data: dict, rules: dict | None) -> list[str]:
    return [w["text"] for w in expense_rules.warnings(data, rules)] if rules else []


def _handover(data: dict) -> str:
    """What works for an open expense of someone who left: the bot changes only a draft it made itself."""
    if data.get("status") == "needs_info":
        return "bot" if data.get("created_by") == "agent" else "owner"
    return "match" if data.get("match_state") == "candidate" else "none"


HANDOVER = {
    "bot": ": 봇에게 `{doc} 쓴 사람을 @핸들로 바꿔 줘`라고 해 주세요",
    "owner": ": `records/expenses/{doc}.md`의 `owner`를 새 담당의 `\"@핸들\"`로 바꿔 주세요",
    "match": ": `records/expenses/{doc}.md`의 `match_state`를 그 결제가 맞으면 `matched`로 (금액이 다르면 `amount`도 카드 내역대로), "
             "아니면 `unmatched`로 바꿔 주세요",
    "none": "",   # its line or its section says what to do
}


def _marks(x: dict) -> str:
    return ((f" · 회사 규칙: {', '.join(x['rules'])}" if x.get("rules") else "")
            + (f" · 쓴 사람 {x['owner']} 지금 구성원 아님" + HANDOVER[x["left"]].format(doc=x["doc"]) if x.get("left") else ""))


def _str(v):
    return None if v is None else str(v)


def _won(n) -> str:
    return f"{n:,}원" if isinstance(n, int) else "금액 미상"


def shown(x: dict) -> dict:
    """An item as its line prints it: a field left empty by hand says so."""
    return {k: "(비어 있음)" if v is None and k in ("doc", "title", "what", "owner", "approver", "date") else v
            for k, v in x.items()}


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
    handover = "" if not x.get("left") else (
        f" · 담당 {x['owner']} 지금 구성원 아님: `records/`에서 `{x['doc']}` 파일의 "
        + ("`owner`를 새 담당의 `\"@핸들\"`로" if x["left"] == "owner" else "이 줄을 새 담당으로") + " 바꿔 주세요")
    return f"- {x['owner']} {x['doc']} {x['what']} (~{x['due']}" + "".join(f", {n}" for n in notes) + ")" + handover


TITLES = {
    "explain_overdue": f"소명 대기, 결제 {EXPLAIN_WITHIN}일 넘음 (영수증 없는 카드 결제)",
    "tasks_overdue": "기한 지난 업무",
    "tasks_today": "오늘 마감 업무",
    "tasks_week": "이번 주 업무",
    "approvals_pending": "승인 대기 품의",
    "approvals_over": "재승인 필요 품의 (지출이 승인 금액의 110% 초과)",
    "expenses_unapproved": "사후 품의가 필요한 지출 (기준 금액 이상, 승인된 품의 없음. 쓴 사람이 확인 카드의 [사후 품의 올리기]로 올려요)",
    "approvals_open": "집행 중 품의",
    "expenses_cancelled": "카드 결제가 취소된 지출",
    "expenses_refunded": "카드 결제가 일부 취소된 지출",
    "expenses_to_confirm": "확인 대기 지출",
    "expenses_to_explain": "소명 대기 (영수증 없는 카드 결제)",
    "cards_without_receipt": "영수증 없는 카드 내역",
    "cards_unreadable": "읽지 못한 카드 내역 파일 (다른 파일은 그대로 봤어요)",
    "records_unreadable": "읽지 못한 기록 (검색, 브리핑, 요약에서 빠져 있어요)",
    "review": "검토 대기 초안",
    "renewals": "30일 안에 갱신되는 서비스",
    "renewals_passed": "갱신일이 지난 서비스",
}

PASSED_HOW = ("`records/inventory/INV-SAAS.md`의 '갱신일'을 다음 갱신 날짜로 고치면 빠지고, 그 30일 전에 다시 알려 드려요. "
              "해지한 서비스면 `-`로 적어 주세요.")

CANCELLED_HOW = ("취소가 맞으면 `records/expenses/`에서 그 ID의 파일을 지우고, 다른 방법으로 다시 냈으면 `payment_method`를 고치면 "
                 "빠져요. 봇은 지우지 않아요.")

UNREADABLE_HOW = ("파일을 열어 `python3 scripts/validate.py`가 알려 주는 줄을 고치면 다시 보여요. `@`로 시작하는 값은 "
                  "`\"@핸들\"`처럼 따옴표로 감싸야 해요.")

REFUNDED_HOW = "`records/expenses/`에서 그 ID의 파일을 열어 `amount`를 실제로 낸 금액으로 고치면 빠져요."


def _cancelled_line(x: dict) -> str:
    how = (f"카드 내역 {x['ref']} 결제가 취소됐어요" if x["sure"] else
           f"카드 내역 {x['ref']}" + (" 행이 이 결제의" if x["row"] else " 결제의") + " 취소일 수 있어요" + (f" ({', '.join(x['others'])}일 수도 있어요)" if x["others"] else ""))
    if x["approvals"]:   # it would block every later receipt of that approval
        how += f". 지울 때 {', '.join(x['approvals'])}의 `expenses`에서도 이 ID를 빼 주세요"
    return f"- {x['owner']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['date']}): {how}{_marks(x)}"


def _renewal_line(x: dict) -> str:
    return (f"- {x['renews']} {x['service']} {x['monthly']} (관리자 {x['admin']}"
            + (", 지금 구성원 아님: 새 관리자를 정해 주세요" if x.get("left") else "") + ")")


LINES = {
    "tasks_overdue": _task_line,
    "tasks_today": _task_line,
    "tasks_week": _task_line,
    "approvals_pending": lambda x: f"- {x['approver']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['owner']} 요청"
                                   + (f", {x['needed_by']}까지 필요" if x.get("needed_by") else "")
                                   + (f", 승인자 {x['approver']} 지금 구성원 아님: 요청자가 다시 올려야 해요" if x.get("left") else "") + ")",
    "approvals_over": lambda x: f"- {x['approver']} {x['doc']} {x['title']}: {x['line']}",
    "approvals_open": lambda x: f"- {x['owner']} {x['doc']} {x['title']}: {x['line']}",
    "expenses_unapproved": lambda x: f"- {x['owner']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['date']}): "
                                     f"{x['why']}, 승인자 {x['approver']}"
                                     + (f". {', '.join(x['unspent'])}로 산 것이면 사후 품의 대신 이 지출 파일의 `approval`에 "
                                        "그 ID를 적어 주세요" if x["unspent"] else ""),
    "expenses_cancelled": _cancelled_line,
    "expenses_refunded": lambda x: f"- {x['owner']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['date']}): 카드 내역 "
                                   f"{x['ref']} 결제에서 {_won(x['refunded'])}이 취소돼 낸 금액은 {_won(x['net'])}이에요{_marks(x)}",
    "expenses_to_confirm": lambda x: f"- {x['owner']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['date']}): "
                                     f"{x['check']}{_marks(x)}",
    "explain_overdue": lambda x: f"- {x['owner']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['date']}, "
                                 f"{x['days']}일 지남){_marks(x)}",
    "expenses_to_explain": lambda x: f"- {x['owner']} {x['doc']} {x['title']} {_won(x['amount'])} ({x['date']})"
                                     f"{_marks(x)}",
    "cards_without_receipt": lambda x: f"- {x['date']} {_won(x['amount'])} {x['merchant']} ({x['ref']})"
                                       + (f": {', '.join(x['maybe'])}과(와) 같은 결제일 수 있어요" if x.get("maybe") else ""),
    "cards_unreadable": lambda x: f"- {x['file']}",
    "records_unreadable": lambda x: f"- `{x['file']}`",
    "review": lambda x: f"- {x['owner']} {x['doc']} {x['title']} ({x['status']})",
    "renewals": _renewal_line,
    "renewals_passed": _renewal_line,
}


PER_PERSON = {"explain_overdue", "expenses_to_explain"}


def _review_how(items: list[dict]) -> str:
    """How the listed drafts leave the section: by hand in the file, except the types a button or the bot moves on."""
    types = {x["type"] for x in items}
    how = []
    if types - {"approval", "project"}:
        how.append("`records/`에서 그 ID의 파일을 열어 확인한 사람을 `reviewed_by: \"@핸들\"`처럼 따옴표까지 적고 `status`를 바꾸면 빠져요"
                   " (회의록 `final`, 결정 `accepted`나 `rejected`).")
    if "approval" in types:
        how.append("품의 초안은 요청한 사람이 봇에게 올려 달라고 말하면 돼요.")
    if "project" in types:
        how.append("프로젝트는 보고 카드의 [승인]으로 끝나요.")
    return " ".join(how)


def to_markdown(rep: dict, today: dt.date, owner: str | None) -> str:
    lines = [f"# 아침 브리핑 {today.isoformat()}" + (f" · {owner}" if owner else ""), ""]
    empty = True
    for key, title in TITLES.items():
        if rep.get(key):
            empty = False
            head = f"## {title} ({len(rep[key])})"
            if key in PER_PERSON:   # "소명 대기 N건" for each person
                counts = collections.Counter(shown(x)["owner"] for x in rep[key])
                head += ": " + ", ".join(f"{who} {n}건" for who, n in sorted(counts.items()))
            if key == "expenses_cancelled":
                head += "\n" + CANCELLED_HOW
            if key == "expenses_refunded":
                head += "\n" + REFUNDED_HOW
            if key == "records_unreadable":
                head += "\n" + UNREADABLE_HOW
            if key == "renewals_passed":
                head += "\n" + PASSED_HOW
            if key == "review":
                head += "\n" + _review_how(rep[key])
            lines += [head, ""] + [LINES[key](shown(x)) for x in rep[key]] + [""]
    if empty:
        lines.append("챙길 것이 없습니다.")
    return "\n".join(lines).rstrip() + "\n"


def to_chat(markdown: str, mentions: dict[str, str] | None, bold: str) -> str:
    """The brief as a chat message: `#` lines become bold (`bold`: "*" for Slack, "**" elsewhere), known @handles
    become <@id>. In Slack `<` of a record stays text: `<!channel>` in a title would call everyone."""
    if bold == "*":
        markdown = re.sub(r"&(?!(?:amp|lt|gt);)", "&amp;", markdown).replace("<", "&lt;")

    def mention(m: re.Match) -> str:
        handle = m.group(0)
        uid = (mentions or {}).get(handle) or (mentions or {}).get(handle.rstrip("."))
        return f"<@{uid}>" + handle[len(handle.rstrip(".")):] if uid else handle

    if bold == "**":   # as bot/cards.py no_link: a merchant like [홈택스](https://evil) would hide where it leads
        markdown = re.sub(r"\](?=[`*]*\()", "] ", markdown)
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


def sees_cards(owner: str | None, cfg: dict) -> bool:
    """Card rows name merchants and amounts of payments nobody owns yet. They are for the team's brief; without a
    [brief] channel nobody gets that one, so the first approver's own brief has them, and no other person's. What waits
    on people who left goes to the same reader."""
    return owner is None or (not cfg["brief"]["channel"] and owner == cfg["approval"]["approver"])


def card_rows(root: Path, files: list[Path], cfg: dict) -> tuple[list[dict], list[str], list[dict]]:
    """(card rows no record explains, not even as a guess, statements that cannot be read, payments cancelled, whole or in
    part (with `net`), that expenses still stand for), matching in memory only (nothing is written). A broken statement stops neither the brief nor the others."""
    if not files:
        return [], [], []
    import match  # only needed when there are statements
    good, bad = [], []
    for f in files:
        name = match.ref_name(f, root)
        try:
            match.read_card_file(f, cfg["card_csv"], name)
            good.append(f)
        except (match.CardFileError, OSError) as e:
            print(f"warning: card statement skipped: {e}", file=sys.stderr)
            bad.append(name)
    if not good:
        return [], bad, []
    found = match.run(good, root, cfg, write=False)
    doubtful = {tuple(sorted(set(c["may"]))): {"ref": c["ref"], "expenses": sorted(set(c["may"])), "sure": False, "row": True}
                for c in found["cancel_unpaired"] if c["may"]}
    return found["unasked"], bad, list(doubtful.values()) + [{"ref": c["ref"], "expenses": [c["id"]], "sure": True}
                                      for c in found["cancelled_matched"]] + found["cancelled_unmatched"] + [
        {"ref": c["ref"], "expenses": [c["id"]], "sure": True, "net": c["net"], "refunded": c["refunded"]}
        for c in found["refunded_matched"]]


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
    unread: list[dict] = []
    docs = load(root, unread)
    cards, bad, cancelled = [], [], []
    team = sees_cards(args.owner, cfg)
    if not args.no_cards:
        cards, bad, cancelled = card_rows(root, card_files(root, args.cards), cfg)
        if not team:
            cards, bad = [], []
    # who joins or leaves is never named to a channel: the first approver hears of such a file in their own brief
    first = args.owner is not None and args.owner == cfg["approval"]["approver"]
    rep = build(docs, today, args.days, args.owner, cards, cfg["expense_rules"], cfg["approval"], bad, team,
                cancelled, [x["file"] for x in unread if (first if x["personal"] else team)])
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
