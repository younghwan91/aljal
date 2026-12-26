"""Purchase-approval follow-ups: spending numbers, the daily reminder, after-the-fact approvals.

- Money: approved / spent / remaining come from `scripts/spend.py`, the module the morning brief
  (scripts/report.py) uses too, so a card and the brief never disagree. The bot loads the copy that
  ships with it (the Docker image copies scripts/spend.py next to bot/).
- Reminder: an approval still `requested` 24 hours after its card went to the current approver gets
  the card again, at most once a day (`Scheduler.remind_approvals` adds weekdays and quiet hours).
  The old card loses its buttons, so one live card stays. What was sent is kept in the state db.
  When the approver left, the requester hears it once, with how to ask again.
- After-the-fact (사후 품의): an expense at or above [approval] threshold that no approval names, or only a
  rejected or cancelled one, gets a [사후 품의 올리기] button on its card. An unspent approval the spender has already
  (`unspent_for`) is named there first, with how to link it. `late_approval_draft` turns the expense into a
  requested approval; `actions.Actions.expense_late_approval` checks the clicker and writes it.

Nothing here calls the LLM or writes a record by itself.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import cards
from .config import ApprovalRules
from .messenger import Messenger
from .people import People
from .store import RecordStore, State

log = logging.getLogger(__name__)

REMIND_AFTER = dt.timedelta(hours=24)
SPEND_PY = Path(__file__).resolve().parents[1] / "scripts" / "spend.py"


def _load_spend():
    spec = importlib.util.spec_from_file_location("aljal_spend", SPEND_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


spend = _load_spend()


def _whole(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _day(v) -> dt.date | None:
    m = re.search(r"\d{4}-\d{2}-\d{2}", str(v or ""))
    try:
        return dt.date.fromisoformat(m.group(0)) if m else None
    except ValueError:
        return None


# --------------------------------------------------------------------------- money

def money(store: RecordStore, apr_id: str) -> dict | None:
    """spend.of(...) for one approval: approved, spent, recorded, pending, remaining, over."""
    return spend.table(store.all_of("approval") + store.all_of("expense")).get(apr_id)


def spend_line(store: RecordStore, apr_id: str) -> str:
    """"승인 64만 / 집행 42만 / 잔액 22만" for an approval, "" when it does not exist."""
    m = money(store, apr_id)
    return spend.line(m) if m else ""


def refresh_card(store: RecordStore, state: State, messenger: Messenger, apr_id: str) -> None:
    """Redraw a decided approval's card with its current spending (after a receipt is confirmed)."""
    known = state.card(apr_id)
    loaded = store.read(apr_id)
    if not known or not loaded or loaded[0].get("status") not in ("approved", "purchased"):
        return
    doc, body = loaded
    card = cards.approval_card(doc, body, buttons=False, spend=spend_line(store, apr_id))
    try:
        messenger.update(known[0], known[1], card.closed(f"승인됨 — {doc.get('decided_by')}, {doc.get('decided_at')}"))
    except Exception:  # an old or deleted card must not undo the write that already happened
        log.warning("could not refresh the card of %s", apr_id, exc_info=True)


# --------------------------------------------------------------------------- after-the-fact approval

def linked_approval(store: RecordStore, expense: dict) -> str | None:
    """The approval this expense counts toward: its own `approval`, or one whose `expenses` names it. One that was
    rejected or cancelled covers nothing: the spender may ask again."""
    return spend.standing(expense, store.all_of("approval"))


def unspent_for(store: RecordStore, expense: dict) -> list[dict]:
    """The approvals the spender already has that may be this purchase's: named before a second one is made."""
    return spend.unspent_for(expense, store.all_of("approval") + store.all_of("expense"))


def late_approver(store: RecordStore, rules: ApprovalRules, expense: dict) -> str:
    """Who an after-the-fact approval of `expense` goes to; "" when none is needed (below the
    threshold, or an approval that was not turned down already names it)."""
    amount = expense.get("amount")
    if not _whole(amount) or amount < rules.threshold or linked_approval(store, expense):
        return ""
    return rules.chain(amount)[0]


@dataclass(frozen=True)
class Draft:
    title: str
    fields: dict
    body: str


def late_approval_draft(expense: dict, body: str, approver: str) -> Draft:
    """A requested approval made from a recorded payment: same amount, vendor and payment method,
    one 품목 row, and 목적 marked as after-the-fact."""
    exp_id, amount = expense.get("id", ""), int(expense["amount"])
    title = str(expense.get("title") or expense.get("merchant") or exp_id).strip()
    purpose = cards.section(body, "용도", 1000) or title
    item = title.replace("|", "/")
    attachment = f" ({expense['attachment']})" if expense.get("attachment") else ""
    text = (f"## 목적\n\n{purpose}\n\n"
            f"사후 품의: {expense.get('date', '')}에 이미 결제했다 (`{exp_id}`).\n\n"
            "## 품목\n\n| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n"
            f"| {item} | 1 | {amount:,} | {amount:,} |\n\n"
            f"## 첨부\n\n- 영수증: `{exp_id}`{attachment}\n")
    fields = {"status": "requested", "approver": approver, "amount": amount,
              "payment_method": expense.get("payment_method"), "expenses": [exp_id]}
    if expense.get("merchant"):
        fields["vendor"] = expense["merchant"]
    return Draft(f"{title} (사후 품의)", fields, text)


# --------------------------------------------------------------------------- reminder

def waiting_since(state: State, doc: dict, tz: dt.tzinfo) -> dt.datetime | None:
    """When the approval's card went to its current approver. Without a card on record (state db
    lost), the end of the request day, so a fallback never reminds early."""
    at = state.card_sent_at(doc.get("id", ""))
    if at:
        return at
    day = _day(doc.get("date"))
    return dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0), tz) if day else None


def remind_waiting(store: RecordStore, people: People, messenger: Messenger, state: State,
                   now: dt.datetime, rules: ApprovalRules, held: Callable[[str], bool] = lambda handle: False) -> list[str]:
    """Send the card again to approvers of approvals waiting 24 hours or more, once per approval a day. When the
    approver left, the requester hears once instead. `held(handle)`: the reader's quiet hours (person_settings.py);
    the message waits for a later run."""
    sent = []
    for doc in store.all_of("approval"):
        doc_id = doc.get("id")
        if doc.get("status") != "requested" or not doc_id:
            continue
        left = people.gone(doc.get("approver"))
        key = f"approval-left:{doc_id}:{doc.get('approver')}" if left else f"approval-wait:{doc_id}:{now.date().isoformat()}"
        if state.was_sent(key):
            continue
        since = waiting_since(state, doc, now.tzinfo)
        if since is None or now - since < REMIND_AFTER or held(doc.get("owner" if left else "approver")):
            continue
        try:
            with store.doc_lock(doc_id):   # a click on the card is either done before this or sees the new card
                if _tell_left(store, people, messenger, doc_id, rules) if left \
                        else _remind_one(store, people, messenger, state, doc_id, now):
                    state.mark_sent(key)
                    sent.append(key)
        except Exception:  # one approver's failed DM must not stop the others
            log.exception("approval reminder for %s failed", doc_id)
    return sent


FIRST_APPROVAL = re.compile(r"\n*^> 1차 승인: @\S+ \(\d{4}-\d{2}-\d{2} \d{2}:\d{2}\)$", re.M)   # actions.approval_approve


def settings_first(people: People, rules: ApprovalRules, amount) -> str:
    """What to change before an approval of `amount` can be raised again: aljal.toml names an approver who left. Else ""."""
    left = [h for h in rules.chain(amount if _whole(amount) else 0) if people.gone(h)]
    if not left:
        return ""
    return (f"`aljal.toml`의 `[approval]`에 승인자로 적힌 {', '.join(left)}님이 지금 구성원이 아니에요. "
            "먼저 봇을 관리하는 분에게 승인자를 바꿔 달라고 해 주세요.")


def new_round(body: str) -> str:
    """The body of an approval raised again: it starts over at the first approver, so an earlier first approval goes."""
    return FIRST_APPROVAL.sub("", body)


def _tell_left(store: RecordStore, people: People, messenger: Messenger, doc_id: str, rules: ApprovalRules) -> bool:
    loaded = store.read(doc_id)
    if not loaded or loaded[0].get("status") != "requested" or not people.gone(loaded[0].get("approver")):
        return False
    doc = loaded[0]
    user = people.user_for(doc.get("owner"))
    if not user:
        return False
    # Toolbox._update_draft: raised again, it goes to the first approver aljal.toml names now
    first = settings_first(people, rules, doc.get("amount"))
    messenger.send_dm(user, f"`{doc_id}` {doc.get('title', '')}: 승인자 {doc.get('approver')}님이 지금 구성원이 아니라 "
                            "승인할 사람이 없어요. "
                      + (f"{first} 그다음 " if first else "")
                      + f"저에게 `{doc_id} 품의 다시 올려줘`라고 보내면 지금 승인자에게 다시 올릴게요.")
    return True


def _remind_one(store: RecordStore, people: People, messenger: Messenger, state: State, doc_id: str,
                now: dt.datetime) -> bool:
    loaded = store.read(doc_id)
    if not loaded or loaded[0].get("status") != "requested":
        return False
    doc, body = loaded
    user = people.user_for(doc.get("approver"))
    if not user:
        return False
    day = _day(doc.get("date"))
    waited = f"요청한 지 {(now.date() - day).days}일, " if day else ""
    card = cards.approval_card(doc, body).noted(f"{waited}아직 승인 대기 중이라 다시 보내요.")
    old = state.card(doc_id)
    new = messenger.send_dm(user, card)
    state.set_card(doc_id, new.channel, new.message, at=now)
    if old and old != (new.channel, new.message) and messenger.edits_old(old[0]):
        try:
            closed = cards.approval_card(doc, body, buttons=False).closed(
                f"{now:%m-%d} 다시 보냈어요. 아래 새 카드에서 눌러 주세요.")
            messenger.update(old[0], old[1], closed)
        except Exception:
            log.warning("could not close the old card of %s", doc_id, exc_info=True)
    return True
