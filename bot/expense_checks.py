"""Company-rule warnings and confirm-blocking gaps of an expense, from the records repo's own rules.

`scripts/expense_rules.py` holds the one implementation (aljal.toml [expense_rules] and the schema's
required-at-confirm fields); the morning brief imports it and the bot calls it, so a card and the brief
never disagree. A records repo without the script simply shows no warnings.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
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


def may_be_same(doc: dict, draft: dict) -> bool:
    """Whether an expense may be the payment of a card statement's draft: nothing the two hold says otherwise."""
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


def twins(store: RecordStore, doc: dict) -> list[dict]:
    """The payments drafted from a card statement that wait for their receipt and may be this expense (its photo came
    without [사진 보낼게요])."""
    if doc.get("match_state") == "matched" or doc.get("payment_method") not in ("corp_card", "personal_card"):
        return []
    return [e for e in store.all_of("expense") if e.get("id") != doc.get("id") and expense_chase.is_card_draft(e)
            and may_be_same(doc, e)][:3]


def twin_line(store: RecordStore, doc: dict) -> str:
    """A line for the owner that names the `twins`; "" when there is none. Two equal payments are real, so the person
    decides and nothing is refused."""
    found = twins(store, doc)
    if not found:
        return ""
    names = ", ".join(f"`{e['id']}` ({e.get('merchant') or '가맹점 미상'}, {e.get('date')})" for e in found)
    return (f"카드 내역으로 만든 {names}과(와) 같은 결제일 수 있어요. 같은 결제면 이 지출은 확정하지 말고, 그 카드의 "
            "[사진 보낼게요]를 누른 뒤 이 영수증을 다시 보내 주세요. 하나로 합쳐 드려요. 다른 결제면 그대로 확정하면 돼요.")


def _same_receipt(read: dict, doc: dict) -> bool:
    """Whether a photo just read (`read`) shows the receipt an expense was made from."""
    if read["amount"] != doc.get("amount") or read["date"] != str(doc.get("date")):
        return False
    if any(read[k] and doc.get(k) and read[k] != str(doc[k]) for k in ("card_last4", "time")):
        return False
    a, b = (expense_chase._approval(x.get("approval_no")) for x in (read, doc))
    if a and b and a != b:
        return False
    a, b = (re.sub(r"\W", "", str(x.get("merchant") or "")).lower() for x in (read, doc))
    return a in b or b in a


def receipt_twins(store: RecordStore, read: dict, draft: dict) -> tuple[dict | None, list[dict]]:
    """(the unconfirmed expense made from an earlier photo of this receipt, others the person has to look at) for a
    new photo sent for a statement's `draft`: the one with the same approval, else the one whose warning named the
    draft when the two photos say the same."""
    same, named, left = [], [], []
    for e in store.all_of("expense"):
        if (e.get("id") == draft.get("id") or e.get("status") != "needs_info" or not e.get("attachment")
                or e.get("owner") != draft.get("owner") or e.get("amount") != draft.get("amount")):
            continue
        if same_approval(read, e):
            same.append(e)
        elif any(t.get("id") == draft.get("id") for t in twins(store, e)):
            (named if _same_receipt(read, e) else left).append(e)
    sure = same or named
    return (sure[0], left) if len(sure) == 1 else (None, sure + left)


def kept_because(store: RecordStore, doc: dict) -> str:
    """Why the bot may not remove this expense as a double (a Korean clause), "" when it may: only an unconfirmed one
    it made itself, that nothing else needs and git can bring back."""
    doc_id = str(doc.get("id"))
    if doc.get("status") != "needs_info" or doc.get("reviewed_by"):
        return "이미 확정된 지출이라"
    if doc.get("created_by") != "agent":
        return "사람이 만든 기록이라"
    if doc.get("approval"):
        return f"품의 `{doc['approval']}`이(가) 이어져 있어"
    if doc.get("match_state") == "matched":
        return "다른 카드 내역과 맞춰진 지출이라"
    if used := store.referring(doc_id):
        return ", ".join(f"`{i}`" for i in used[:3]) + "에 적혀 있는 기록이라"
    path = store.path_of(doc_id)
    if path is None or not store.in_git(path):
        return "아직 커밋되지 않은 내용이 있어"
    return ""
