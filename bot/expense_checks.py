"""Company-rule warnings and confirm-blocking gaps of an expense, from the records repo's own rules.

`scripts/expense_rules.py` holds the one implementation (aljal.toml [expense_rules] and the schema's
required-at-confirm fields); the morning brief imports it and the bot calls it, so a card and the brief
never disagree. A records repo without the script simply shows no warnings.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import subprocess
from dataclasses import dataclass

from . import expense_chase
from .store import RecordStore, ScriptError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Checks:
    warnings: tuple[str, ...] = ()   # "주말(토) 사용": shown with a request for a reason; never blocks
    missing: tuple[str, ...] = ()    # "함께한 사람": needed before the expense can be confirmed


def _entry(store: RecordStore, path) -> dict | None:
    """The script's entry for one expense file. In process (expense_rules.check_paths: no interpreter start for
    every card drawn); an older records repo's script is run as a script."""
    rules = store.script("expense_rules", "check_paths")
    if rules is None:
        proc = store.run_script("expense_rules.py", str(path), timeout=60)
        return json.loads(proc.stdout)[0] if proc.returncode == 0 else None
    try:
        entries = rules.check_paths([str(path)])
    except Exception as e:  # where the script would exit with an error (a broken aljal.toml): no warnings
        log.warning("expense_rules.py on %s failed: %s: %s", path.name, type(e).__name__, e)
        return None
    return entries[0]


def check(store: RecordStore, doc_id: str) -> Checks:
    path = store.path_of(doc_id)
    if path is None or not (store.scripts / "expense_rules.py").exists():
        return Checks()
    try:
        found = _entry(store, path)
    except (ScriptError, subprocess.TimeoutExpired, json.JSONDecodeError, IndexError) as e:
        log.warning("expense_rules.py on %s failed: %s", doc_id, e)
        found = None
    if not found:
        return Checks()
    return Checks(tuple(w["text"] for w in found.get("warnings", [])),
                  tuple(m["label"] for m in found.get("missing", [])))


# --------------------------------------------------------------------------- the same payment, recorded twice

def same_approval(a: dict, b: dict) -> bool:
    """The same rule as scripts/validate.py `same_approval`: the approval number and the card's last 4 digits, or
    (one has no card digits) the number with the same amount and day."""
    no = expense_chase._approval(a.get("approval_no"))
    if not no or no != expense_chase._approval(b.get("approval_no")):
        return False
    if a.get("card_last4") and b.get("card_last4"):
        return str(a["card_last4"]) == str(b["card_last4"])
    return a.get("amount") == b.get("amount") and str(a.get("date")) == str(b.get("date"))


TWIN_DAYS = 3        # as scripts/match.py NEAR_DAYS


def _may_be_same(doc: dict, draft: dict) -> bool:
    if draft.get("owner") != doc.get("owner") or draft.get("amount") != doc.get("amount"):
        return False
    a, b = (expense_chase._approval(x.get("approval_no")) for x in (doc, draft))
    if a and b and a != b:   # two approvals are two payments
        return False
    if doc.get("card_last4") and draft.get("card_last4") and str(doc["card_last4"]) != str(draft["card_last4"]):
        return False
    try:
        days = dt.date.fromisoformat(str(doc.get("date"))) - dt.date.fromisoformat(str(draft.get("date")))
    except ValueError:
        return False
    return abs(days.days) <= TWIN_DAYS


def twin_line(store: RecordStore, doc: dict) -> str:
    """A line for the owner when this expense may be a payment already drafted from a card statement that waits for
    its receipt (the photo came without [사진 보낼게요]); "" when there is none. Two equal payments are real, so the
    person decides and nothing is refused."""
    if doc.get("match_state") == "matched" or doc.get("payment_method") not in ("corp_card", "personal_card"):
        return ""
    twins = [e for e in store.all_of("expense") if e.get("id") != doc.get("id") and expense_chase.is_card_draft(e)
             and _may_be_same(doc, e)]
    if not twins:
        return ""
    names = ", ".join(f"`{e['id']}` ({e.get('merchant') or '가맹점 미상'}, {e.get('date')})" for e in twins[:3])
    return (f"카드 내역으로 만든 {names}과(와) 같은 결제일 수 있어요. 같은 결제면 이 지출은 확정하지 말고, 그 카드의 "
            "[사진 보낼게요]를 누른 뒤 영수증을 새로 찍어 보내 주세요. 다른 결제면 그대로 확정하면 돼요.")
