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

from . import cards, expense_chase, match_ask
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
    no = cards.approval_number(a.get("approval_no"))
    if not no or no != cards.approval_number(b.get("approval_no")):
        return False
    if a.get("card_last4") and b.get("card_last4"):
        return str(a["card_last4"]) == str(b["card_last4"])
    return a.get("amount") == b.get("amount") and str(a.get("date")) == str(b.get("date"))


TWIN_DAYS = 3        # as scripts/match.py NEAR_DAYS


def same_number(a: dict, b: dict) -> bool:
    """Whether both hold the same approval number that can be read."""
    no = cards.approval_number(a.get("approval_no"))
    return bool(no) and no == cards.approval_number(b.get("approval_no"))


def may_be_same(doc: dict, draft: dict) -> bool:
    """Whether an expense may be the payment of a card statement's draft: nothing the two hold says otherwise. With
    the same approval number the amounts may differ: points used, a refund or a tip."""
    if draft.get("owner") != doc.get("owner") or (draft.get("amount") != doc.get("amount") and not same_number(doc, draft)):
        return False
    a, b = (cards.approval_number(x.get("approval_no")) for x in (doc, draft))
    if a and b and a != b and not _misread(doc, draft):   # two approvals are two payments
        return False
    if doc.get("card_last4") and draft.get("card_last4") and str(doc["card_last4"]) != str(draft["card_last4"]):
        return False
    try:
        days = dt.date.fromisoformat(str(doc.get("date"))) - dt.date.fromisoformat(str(draft.get("date")))
    except ValueError:
        return False
    return abs(days.days) <= TWIN_DAYS


def _misread(doc: dict, draft: dict) -> bool:
    """Whether the receipt's number may be a wrong reading of the draft's: its owner refused another payment for it
    (match_ask.py), so no payment has that number, and the two are of one day and shop."""
    a, b = (re.sub(r"\s", "", str(x.get("merchant") or "")).lower() for x in (doc, draft))
    return bool(doc.get("match_state") == "unmatched" and doc.get("match_ref") and doc["match_ref"] != draft.get("match_ref")
                and str(doc.get("date")) == str(draft.get("date")) and a and b and (a in b or b in a))


def twins(store: RecordStore, doc: dict) -> list[dict]:
    """The other expenses that may be this payment. For a receipt's expense: the payments drafted from a card statement
    that wait for their receipt (its photo came without [사진 보낼게요]), and a confirmed one with the same approval
    number. For such a draft: the receipts' expenses with its approval number, and those of the same payment as another
    statement may tell it (`match_ask.repeated`)."""
    if doc.get("payment_method") not in ("corp_card", "personal_card"):
        return []
    draft = expense_chase.is_card_draft(doc)
    if doc.get("match_state") == "matched" and not draft:   # with its receipt now, still maybe the second of two
        return match_ask.repeated(store, doc)[:3] if doc.get("status") == "needs_info" and doc.get("match_ref") else []

    def may(e: dict) -> bool:
        if e.get("id") == doc.get("id") or e.get("match_ref") and e["match_ref"] == doc.get("match_ref"):
            return False   # the owner said it is not that payment (match_ask.py)
        if draft:
            return (e.get("match_state") != "matched" and e.get("payment_method") in ("corp_card", "personal_card")
                    and same_number(e, doc) and may_be_same(e, doc))
        return (expense_chase.is_card_draft(e) or e.get("match_state") == "matched" and same_number(doc, e)) and may_be_same(doc, e)
    found = [e for e in store.all_of("expense") if may(e)]
    return (found + (match_ask.repeated(store, doc) if draft else []))[:3]


def twin_line(store: RecordStore, doc: dict) -> str:
    """A line for the owner that names the `twins`; "" when there is none. Two equal payments are real, so the person
    decides and nothing is refused."""
    found = twins(store, doc)
    if not found:
        return ""
    from_line = expense_chase.is_card_draft(doc)
    lined = doc.get("match_state") == "matched"
    waiting = [e for e in found if e.get("status") == "needs_info" and e.get("match_state") != "matched"] if lined else [
        e for e in found if expense_chase.is_card_draft(e)]
    found = waiting or found
    names = ", ".join(f"`{e['id']}` ({e.get('merchant') or '가맹점 미상'}, "
                      + (f"{cards.won(e.get('amount'))}, " if e.get("amount") != doc.get("amount") else "")
                      + f"{e.get('date')})" for e in found)
    other = next((e for e in found if e.get("amount") != doc.get("amount")), None)
    paid = "" if other is None else (" 승인번호가 같고 금액만 다른 것은 포인트나 부분취소 때문일 수 있어요. 회사가 낸 돈은 카드에서 나간 "
                                     f"{cards.won((doc if from_line else other).get('amount'))}이에요.")
    if from_line and waiting:
        return (f"영수증으로 적은 {names}과(와) 같은 결제일 수 있어요. 같은 결제면 [사진 보낼게요]를 누른 뒤 그 영수증 사진을 다시 보내 "
                f"주세요. 하나로 합쳐 드려요. 다른 결제면 그대로 확정하면 돼요.{paid}")
    if lined and not waiting and found[0].get("status") == "needs_info":   # both cards may say so
        return (f"다른 카드 내역으로 적은 {names}과(와) 같은 결제일 수 있어요. 같은 결제면 둘 중 하나만 확정하고, 나머지 하나는 관리자에게 "
                f"기록 파일을 지워 달라고 해 주세요. 다른 결제면 그대로 확정하면 돼요.{paid}")
    if not waiting:
        return (f"이미 적은 {names}과(와) 같은 결제일 수 있어요. 같은 결제면 "
                + ("둘 중 하나만 남도록" if doc.get("status") == "recorded" else "이 지출은 확정하지 말고,")
                + f" 관리자에게 `{doc['id']}` 기록 파일을 지워 달라고 해 주세요."
                + (f" `{other['id']}`의 금액도 고쳐 달라고 해 주세요." if other and from_line else "") + paid)
    if doc.get("status") == "recorded":
        return (f"확정한 `{doc['id']}`이(가) 카드 내역으로 만든 {names}과(와) 같은 결제일 수 있어요. 같은 결제면 그 초안은 "
                f"확정하지 말고, 관리자에게 그 기록 파일을 지워 달라고 해 주세요.{paid}")
    return (f"카드 내역으로 만든 {names}과(와) 같은 결제일 수 있어요. 같은 결제면 이 지출은 확정하지 말고, 그 카드의 "
            "[사진 보낼게요]를 누른 뒤 이 사진 파일을 그대로 다시 보내 주세요. 하나로 합쳐 드려요. 다른 결제면 그대로 확정하면 돼요." + paid)


DUPLICATE = re.compile(r"(?:(?P<id>EXP-\d{8}-\d+)\.md: )?duplicate: the same (?P<what>receipt image|card approval|invoice)\b.* as "
                       r"(?P<other>EXP-\d{8}-\d+)")


def for_person(error: str) -> str:
    """A validate.py error as a person reads it: a double (two records from before they were compared this way) names
    the other record and what to do. Any other error stays as it is."""
    m = DUPLICATE.search(error)
    if not m:
        return error
    what = {"receipt image": "같은 영수증 파일", "card approval": "같은 카드 승인", "invoice": "같은 인보이스 번호"}[m["what"]]
    mine = f"`{m['id']}`은(는) " if m["id"] else ""
    return (f"{mine}`{m['other']}`와(과) {what}이에요. 같은 결제면 둘 중 하나만 남기도록 관리자에게 기록 파일을 지워 달라고 해 "
            "주세요. 다른 결제면 잘못 적힌 번호를 고친 뒤 다시 해 주세요.")
