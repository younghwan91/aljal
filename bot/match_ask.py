"""카드 내역의 이 결제가 맞나요?: the question about an expense whose card line is a guess (`match_state: candidate`).

`scripts/match.py` finds the line by amount and a near date only, so the person who spent decides, on an expense they
confirmed too. The card goes out when the statement is read (expense_chase.py), at most ASK_A_DAY a day for each person;
the others, and those that waited from before, go with the morning briefs of the next days (scheduler.py).

- [맞아요]: `matched`. The line is this expense's payment. When the approval number is the same but the amount is not
  (points, a refund), the card says so and the press also sets the amount to what was charged.
- [아니에요]: `unmatched`, and `match_ref` keeps the line that was refused, so match.py does not offer it again. The
  payment then goes on as one without a receipt (`ExpenseChase.refused`).

Nothing else of the expense changes (but `vat`, emptied with another amount), and only the spender's press decides.
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING, Callable

from . import cards
from .messenger import Card, Click, Messenger
from .people import People
from .store import RecordStore, State

if TYPE_CHECKING:
    from .actions import Actions

log = logging.getLogger(__name__)


ASK_A_DAY = 5


def waits(doc: dict) -> bool:
    return doc.get("type") == "expense" and doc.get("match_state") == "candidate" and bool(doc.get("match_ref"))


def file_of(ref: str) -> str:
    return ref.rsplit("#", 1)[0]


def read_files(store: RecordStore, names: list[str]) -> dict[str, list]:
    """{statement: its rows as match.py reads them}, without those that cannot be read."""
    match, out = store.script("match", "read_card_file"), {}
    for name in dict.fromkeys(names):
        path = store.root / name
        if match is None or not path.resolve().is_relative_to(store.root.resolve()):
            continue
        try:
            with store.reading():
                out[name] = match.read_card_file(path, match.config.load(start=store.root)["card_csv"], name)
        except (ValueError, OSError, AttributeError) as e:   # gone, broken, or a broken aljal.toml
            log.warning("the card statement %s cannot be read: %s", name, type(e).__name__)
    return out


def line_of(store: RecordStore, ref: str) -> dict:
    """The statement line `<file>#<row>`; {} when it cannot be read (the card then names it)."""
    return next((r.as_dict() for rows in read_files(store, [file_of(ref)]).values() for r in rows if r.ref == ref), {})


def holder_of(store: RecordStore, doc: dict) -> str | None:
    """The other expense that is matched to the payment of `doc`, also through another statement that repeats it."""
    ref = doc["match_ref"]
    matched = {e["id"]: e["match_ref"] for e in store.all_of("expense")
               if e["id"] != doc["id"] and e.get("match_state") == "matched" and e.get("match_ref")}
    same, match = {ref}, store.script("match", "read_card_file", "merge_overlaps")
    if match:
        files = read_files(store, [file_of(r) for r in (ref, *matched.values())])
        for r in match.merge_overlaps([r for rows in files.values() for r in rows]):
            if ref in (r.ref, *r.also):
                same.update((r.ref, *r.also))
    return next((i for i, r in matched.items() if r in same), None)


def repeated(store: RecordStore, doc: dict) -> list[dict]:
    """The owner's expenses matched in another statement whose payment may be the one `doc` was drafted from, under
    another name or a later day, or is that payment (two drafts from before match.py saw it); and their unmatched ones with
    the approval number another statement gives that payment, whatever the amount (points)."""
    match = store.script("match", "merge_overlaps", "may_be_one")
    if match is None:
        return []
    ref, days = doc["match_ref"], match.FAR_DAYS

    def near(e: dict) -> bool:
        try:
            return abs((dt.date.fromisoformat(str(e.get("date"))) - dt.date.fromisoformat(str(doc.get("date")))).days) <= days
        except ValueError:
            return False
    # the files are read only for these
    found = {e["match_ref"]: e for e in store.all_of("expense")
             if e["id"] != doc["id"] and e.get("match_state") == "matched" and e.get("match_ref")
             and file_of(e["match_ref"]) != file_of(ref) and e.get("payment_method") == "corp_card"
             and (e.get("owner"), e.get("amount")) == (doc.get("owner"), doc.get("amount")) and near(e)}
    numbered = [e for e in store.all_of("expense") if e.get("match_state") == "unmatched" and e.get("owner") == doc.get("owner")
                and cards.approval_number(e.get("approval_no")) and near(e)] if not cards.approval_number(doc.get("approval_no")) else []
    if not found and not numbered:
        return []
    every = [f"cards/{p.name}" for p in sorted((store.root / "cards").glob("*.csv"))] if numbered else []
    files = read_files(store, [*(file_of(r) for r in (ref, *found)), *every])
    rows = {x: r for r in match.merge_overlaps([r for rows in files.values() for r in rows]) for x in (r.ref, *r.also)}
    if ref not in rows:
        return []
    no = cards.approval_number(rows[ref].approval_no)
    return [e for e in numbered if no and no == cards.approval_number(e.get("approval_no")) and e.get("match_ref") != ref] + [
        e for r, e in found.items() if r in rows
            and (rows[r] is rows[ref] or match.may_be_one(rows[r], rows[ref]))]


_doubts: dict = {}   # {records repo: (its statements as they were, {payment's ref: the cancellation that may be its own}, files read)}


def cancel_line(store: RecordStore, doc: dict) -> str:
    """A line for the spender when a statement has a cancellation that may be this payment's, else ""."""
    match = store.script("match", "maybe_cancelled")
    if match is None or doc.get("match_state") != "matched" or not doc.get("match_ref") or doc.get("payment_method") != "corp_card":
        return ""
    files = sorted((store.root / "cards").glob("*.csv"))
    stamp = [(p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in [*files, store.root / "aljal.toml"] if p.exists()]
    known = _doubts.get(store.root)
    if not known or known[0] != stamp:
        read = read_files(store, [f"cards/{p.name}" for p in files])
        known = _doubts[store.root] = (stamp, match.maybe_cancelled([r for rows in read.values() for r in rows]), list(read))
    row = known[1].get(doc["match_ref"])
    if row is None:
        return ""
    try:   # a person may have settled it with another expense meanwhile: the records say
        with store.reading():
            found = match.run([store.root / name for name in known[2]], store.root / "records")
    except (ValueError, OSError):
        return ""
    if not any(doc["id"] in c["may"] for c in found["cancel_unpaired"]):
        return ""
    return (f"카드 내역에 이 결제의 취소일 수 있는 행이 있어요 ({row.date}, {cards.won(-row.amount)}). 취소됐으면 "
            + ("" if doc.get("status") == "recorded" else "확정하지 말고 ")
            + f"관리자에게 `{doc['id']}` 기록 파일을 지워 달라고 해 주세요. 취소가 아니면 그대로 두면 돼요.")


def asked_key(doc: dict) -> str:
    return f"match:{doc['id']}:{doc['match_ref']}:{doc.get('owner')}"   # a new owner has not been asked yet


def refused_key(doc_id: str, ref: str) -> str:
    """Marks a no: match_ref holds only the last one."""
    return f"match-no:{doc_id}:{ref}"


def look(store: RecordStore, doc: dict) -> dict:
    """The line of the question as it is now ({} when it cannot be read). When its amount is not the expense's, also
    `charged` (the expense's approval number: what the card paid in the end, refunds in any statement taken off),
    or `now`: "cancelled", or "other" (the file was replaced and another payment is there)."""
    ref = str(doc["match_ref"])
    line, match = line_of(store, ref), store.script("match", "merge_overlaps", "drop_cancellations")
    if not line or not match or doc.get("amount") == line["amount"]:
        return line
    files = read_files(store, [file_of(ref), *(f"cards/{p.name}" for p in sorted((store.root / "cards").glob("*.csv")))])
    stand, out = match.drop_cancellations(match.merge_overlaps([r for rows in files.values() for r in rows]))
    if any(ref in (r.ref, *r.also) for r in out):
        return {**line, "now": "cancelled"}
    net = next((r.net for r in stand if ref in (r.ref, *r.also)), line["amount"])
    if net == doc.get("amount"):
        return line
    mine, its = (cards.approval_number(x.get("approval_no")) for x in (doc, line))
    return {**line, "charged": net} if mine and mine == its else {**line, "now": "other"}


def card(store: RecordStore, doc: dict) -> Card:
    return cards.match_card(doc, look(store, doc))


def ask(store: RecordStore, people: People, messenger: Messenger, state: State, doc_id: str,
        today: dt.date) -> bool:
    """Send the spender the card, once for each line guessed. False when nothing went out, also when they got
    ASK_A_DAY of them today."""
    loaded = store.read(doc_id)
    if not loaded or not waits(loaded[0]):
        return False
    doc = loaded[0]
    user = people.user_for(doc.get("owner"))
    key = asked_key(doc)
    if not user or state.was_sent(key):
        return False
    turn = next((k for n in range(ASK_A_DAY)
                 if not state.was_sent(k := f"match-day:{today.isoformat()}:{doc.get('owner')}:{n}")), None)
    if turn is None:
        return False
    try:
        messenger.send_dm(user, card(store, doc))
    except Exception:   # not marked: the next brief tries again
        log.exception("could not ask about the card line of %s", doc_id)
        return False
    state.mark_sent(key)
    state.mark_sent(turn)
    return True


def ask_waiting(store: RecordStore, people: People, messenger: Messenger, state: State, handle: str,
                today: dt.date) -> int:
    """The questions `handle` has not got yet. Returns how many went out."""
    return sum(ask(store, people, messenger, state, e["id"], today) for e in store.all_of("expense")
               if e.get("owner") == handle and waits(e))


class Buttons:
    """[맞아요] [아니에요], dispatched by actions.py under the record's lock."""

    def __init__(self, actions: "Actions"):
        self.a = actions
        self.refused: Callable[[str, str], str] | None = None   # ExpenseChase.refused, set by main.Secretary

    def clicks(self) -> dict[str, Callable[[str, Click], str]]:
        return {cards.EXPENSE_MATCH_YES: self.yes, cards.EXPENSE_MATCH_NO: self.no}

    def _open(self, doc_id: str, click: Click) -> tuple[str | None, dict, Card | None, dict]:
        """(outcome, …) when the press decides nothing, else (None, the expense, its card, the line it shows)."""
        outcome, loaded = self.a._check(doc_id, "expense", click, "owner", "쓴 사람", ("needs_info", "recorded"))
        if outcome:
            return outcome, {}, None, {}
        doc = loaded[0]
        if not waits(doc):
            self.a.messenger.reply_private(click, f"`{doc_id}`의 카드 내역은 이미 정리됐어요.")
            return "stale", doc, None, {}
        line = look(self.a.store, doc)
        shown = cards.match_card(doc, line)
        if click.value not in (b.value for b in shown.buttons):
            return self.a._outdated(click, shown), doc, None, {}
        return None, doc, shown, line

    def _settle(self, doc: dict, click: Click, shown: Card, state: str, note: str, fields: dict | None = None) -> str:
        owner = doc["owner"]
        res = self.a.store.update(doc["id"], {"match_state": state, **(fields or {})}, message=f"records: {doc['id']} is "
                                  f"{'' if state == 'matched' else 'not '}card line {doc['match_ref']}, says {owner}")
        if not res.ok:
            return self.a._invalid(click, res.errors)
        self.a.state.unmark_sent(asked_key(doc))   # its card is closed: guessed again, it needs a new one
        self.a.redraw(click.channel, click.message, shown.closed(f"{note} — {owner}, {self.a._stamp()}"))
        return "ok"

    def yes(self, doc_id: str, click: Click) -> str:
        outcome, doc, shown, line = self._open(doc_id, click)
        if outcome:
            return outcome
        if other := holder_of(self.a.store, doc):   # one payment is one expense
            self.a.messenger.reply_private(click, f"그 결제는 이미 `{other}`와(과) 맞춰져 있어요. `{doc_id}`의 결제가 아니면 "
                                                  "[아니에요]를 눌러 주세요. 같은 결제가 두 번 기록됐으면 관리자에게 알려 주세요.")
            return "stale"
        paid = line.get("charged")
        if paid is None:
            return self._settle(doc, click, shown, "matched", "맞아요")
        outcome = self._settle(doc, click, shown, "matched", f"맞아요, 금액을 {cards.won(paid)}으로 고쳤어요",
                               {"amount": paid, "vat": None})
        if outcome == "ok":   # its own card shows the old amount
            again = self.a.try_card if doc.get("status") == "needs_info" else self.a.confirmed_again
            self.a.background(lambda: again(doc_id))
        return outcome

    def no(self, doc_id: str, click: Click) -> str:
        outcome, doc, shown, _ = self._open(doc_id, click)
        if outcome:
            return outcome
        outcome = self._settle(doc, click, shown, "unmatched", "아니에요")
        if outcome == "ok":
            self.a.state.mark_sent(refused_key(doc_id, doc["match_ref"]))
        if outcome == "ok" and self.refused:
            def go_on() -> None:
                from . import expense_checks   # it imports expense_chase, which imports this module
                said = self.refused(doc["match_ref"], doc["owner"])
                now = self.a.store.read(doc_id)
                same = expense_checks.twin_line(self.a.store, now[0]) if now else ""   # its number was misread
                if text := "\n".join(filter(None, (said, same))):
                    self.a.notify(doc["owner"], text)
            self.a.background(go_on)   # it matches the statement again: off the record's lock
        return outcome
