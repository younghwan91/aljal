#!/usr/bin/env python3
"""Approved, spent and remaining money of each 품의서 (approval): one rule for the brief and the bot.

    python3 scripts/spend.py                   # every approved or purchased approval in records/
    python3 scripts/spend.py APR-0001          # one approval
    python3 scripts/spend.py --json

The rule:
  - approved  = `approved_amount`, or `amount` when there is none, once the approval is `approved`,
    `purchased` or `closed`; otherwise nothing is approved, `amount` is what was asked for
  - an expense counts toward an approval when either side names the other
    (the expense's `approval`, or the approval's `expenses` list); each counts once
  - spent     = every linked expense with a whole-won amount; `recorded` (confirmed by the
    spender) and `pending` (still needs_info) split it
  - remaining = approved - spent (negative: over budget)
  - over      = spent passed 110% of approved: the purchase needs re-approval (재승인 필요)

scripts/report.py (morning brief) and the bot's cards both use `table()` and `line()`.
Read-only. Standard library only; the functions take frontmatter dicts.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

OVER_BUDGET = 1.10


def _whole(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _ids(v) -> list[str]:
    """The ids in a list field, whatever a hand edit left there: one bad record must not stop the numbers of the
    others."""
    return [x for x in v if x and isinstance(x, str)] if isinstance(v, list) else []


def links(docs: list[dict]) -> dict[str, list[dict]]:
    """approval id -> the expenses that count toward it (frontmatter dicts of any type in, in file order)."""
    listed: dict[str, set] = {}
    for d in docs:
        if d.get("type") == "approval":
            for e in _ids(d.get("expenses")):
                listed.setdefault(e, set()).update(_ids([d.get("id")]))
    out: dict[str, list[dict]] = {}
    for x in docs:
        if x.get("type") == "expense":
            named = [a for i in _ids([x.get("id")]) for a in listed.get(i, ())]
            for a in sorted({*_ids([x.get("approval")]), *named}):
                out.setdefault(a, []).append(x)
    return out


OPEN = ("approved", "purchased")       # money still being spent
DECIDED = (*OPEN, "closed")            # approved once
NOT_APPROVED = {"rejected": "반려됨", "cancelled": "취소됨"}   # any other status: 승인 전


def standing(expense: dict, approvals: list[dict]) -> str | None:
    """The approval that covers this expense or still may: linked from either side, and not rejected or cancelled."""
    status = {a["id"]: str(a.get("status")) for a in approvals if isinstance(a.get("id"), str)}
    named = _ids([expense.get("approval")]) + [i for a in approvals if expense.get("id") in _ids(a.get("expenses"))
                                               for i in _ids([a.get("id")])]
    return next((i for i in named if status.get(i) not in NOT_APPROVED), None)


def unspent_for(expense: dict, docs: list[dict]) -> list[dict]:
    """The approvals the spender has that may be this purchase's though nothing links the two, newest first: waiting or
    approved, with nothing spent on them, for an amount this expense does not go over (OVER_BUDGET)."""
    owner, amount, used = expense.get("owner"), expense.get("amount"), links(docs)

    def covers(a: dict) -> bool:
        limit = a.get("approved_amount") if _whole(a.get("approved_amount")) else a.get("amount")
        return _whole(limit) and _whole(amount) and amount <= limit * OVER_BUDGET
    return sorted((a for a in docs if a.get("type") == "approval" and _ids([a.get("id")]) and owner and a.get("owner") == owner
                   and a.get("status") in ("requested", "approved") and covers(a) and not used.get(a["id"])),
                  key=lambda a: a["id"], reverse=True)[:3]


def of(approval: dict, expenses: list[dict]) -> dict:
    """The money of one approval, given the expenses linked to it."""
    decided = approval.get("status") in DECIDED   # before that, `amount` is only what was asked for
    approved = next((v for v in (approval.get("approved_amount"), approval.get("amount")) if _whole(v)),
                    None) if decided else None
    recorded = pending = 0
    last = ""
    for x in expenses:
        if not _whole(x.get("amount")):
            continue
        if x.get("status") == "recorded":
            recorded += x["amount"]
        else:
            pending += x["amount"]
        last = max(last, str(x.get("date") or ""))
    spent = recorded + pending
    return {"decided": decided, "status": approval.get("status"), "requested": approval.get("amount"),
            "approved": approved, "spent": spent, "recorded": recorded, "pending": pending,
            "remaining": None if approved is None else approved - spent,
            "over": approved is not None and spent > approved * OVER_BUDGET,
            "expenses": [x.get("id") for x in expenses], "last_spent": last or None}


def table(docs: list[dict]) -> dict[str, dict]:
    """approval id -> of(...) for every approval among `docs` (frontmatter dicts)."""
    linked = links(docs)
    return {d["id"]: of(d, linked.get(d["id"], [])) for d in docs
            if d.get("type") == "approval" and _ids([d.get("id")])}


def man(n) -> str:
    """Won in 만 for chat: 640000 -> "64만", 412500 -> "41.3만", 8900 -> "8,900원", 0 -> "0"."""
    if not _whole(n):
        return "미상"
    if n == 0:
        return "0"
    sign, n = ("-" if n < 0 else ""), abs(n)
    if n < 10000:
        return f"{sign}{n:,}원"
    tenths = (n + 500) // 1000
    whole, part = divmod(tenths, 10)
    return f"{sign}{whole:,}" + (f".{part}" if part else "") + "만"


def line(s: dict) -> str:
    """"승인 64만 / 집행 42만 / 잔액 22만", or "... / 초과 6만" over budget; unconfirmed spending noted."""
    if not s["decided"]:
        return f"{NOT_APPROVED.get(str(s['status']), '승인 전')} (요청 {man(s['requested'])}) / 집행 {man(s['spent'])}"
    rest = s["remaining"]
    tail = "잔액 미상" if rest is None else (f"초과 {man(-rest)}" if rest < 0 else f"잔액 {man(rest)}")
    out = f"승인 {man(s['approved'])} / 집행 {man(s['spent'])} / {tail}"
    if s["pending"]:
        out += f" (확인 전 {man(s['pending'])} 포함)"
    return out


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import report  # noqa: E402  (report imports this module; import it only for the command line)

    ap = argparse.ArgumentParser(description="Approved, spent and remaining money of approvals.")
    ap.add_argument("ids", nargs="*", help="APR ids (default: every approved or purchased approval)")
    ap.add_argument("--root", default=str(report.ROOT / "records"))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.root)
    if not root.exists():
        sys.exit(f"{root} does not exist")
    docs = [d["data"] for d in report.load(root)]
    status = {d.get("id"): d.get("status") for d in docs if d.get("type") == "approval"}
    money = table(docs)
    missing = [i for i in args.ids if i not in money]
    if missing:
        sys.exit(f"no such approval: {', '.join(missing)}")
    wanted = args.ids or [i for i in money if status.get(i) in OPEN]
    if args.json:
        print(json.dumps({i: {**money[i], "status": status[i]} for i in wanted}, ensure_ascii=False, indent=2))
    else:
        for i in wanted:
            print(f"{i} ({status[i]}): {line(money[i])}" + (" — 재승인 필요" if money[i]["over"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
