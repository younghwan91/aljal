"""카드 내역의 이 결제가 맞나요?: the question about an expense whose card line is a guess (`match_state: candidate`).

`scripts/match.py` finds the line by amount and a near date only, so the person who spent decides, on an expense they
confirmed too. The card goes out when the statement is read (expense_chase.py), at most ASK_A_DAY a day for each person;
the others, and those that waited from before, go with the morning briefs of the next days (scheduler.py).

- [맞아요]: `matched`. The line is this expense's payment.
- [아니에요]: `unmatched`, and `match_ref` keeps the line that was refused, so match.py does not offer it again. The
  payment then goes on as one without a receipt (`ExpenseChase.refused`).

Nothing else of the expense changes, and only the spender's press decides.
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


def asked_key(doc: dict) -> str:
    return f"match:{doc['id']}:{doc['match_ref']}:{doc.get('owner')}"   # a new owner has not been asked yet


def refused_key(doc_id: str, ref: str) -> str:
    """Marks a no: match_ref holds only the last one."""
    return f"match-no:{doc_id}:{ref}"


def card(store: RecordStore, doc: dict) -> Card:
    return cards.match_card(doc, line_of(store, str(doc["match_ref"])))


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

    def _open(self, doc_id: str, click: Click) -> tuple[str | None, dict, Card | None]:
        """(outcome, …) when the press decides nothing, else (None, the expense, its card)."""
        outcome, loaded = self.a._check(doc_id, "expense", click, "owner", "쓴 사람", ("needs_info", "recorded"))
        if outcome:
            return outcome, {}, None
        doc = loaded[0]
        if not waits(doc):
            self.a.messenger.reply_private(click, f"`{doc_id}`의 카드 내역은 이미 정리됐어요.")
            return "stale", doc, None
        shown = card(self.a.store, doc)
        if click.value not in (b.value for b in shown.buttons):
            return self.a._outdated(click, shown), doc, None
        return None, doc, shown

    def _settle(self, doc: dict, click: Click, shown: Card, state: str, note: str) -> str:
        owner = doc["owner"]
        res = self.a.store.update(doc["id"], {"match_state": state}, message=f"records: {doc['id']} is "
                                  f"{'' if state == 'matched' else 'not '}card line {doc['match_ref']}, says {owner}")
        if not res.ok:
            return self.a._invalid(click, res.errors)
        self.a.state.unmark_sent(asked_key(doc))   # its card is closed: guessed again, it needs a new one
        self.a.redraw(click.channel, click.message, shown.closed(f"{note} — {owner}, {self.a._stamp()}"))
        return "ok"

    def yes(self, doc_id: str, click: Click) -> str:
        outcome, doc, shown = self._open(doc_id, click)
        if outcome:
            return outcome
        if other := holder_of(self.a.store, doc):   # one payment is one expense
            self.a.messenger.reply_private(click, f"그 결제는 이미 `{other}`와(과) 맞춰져 있어요. `{doc_id}`의 결제가 아니면 "
                                                  "[아니에요]를 눌러 주세요. 같은 결제가 두 번 기록됐으면 관리자에게 알려 주세요.")
            return "stale"
        return self._settle(doc, click, shown, "matched", "맞아요")

    def no(self, doc_id: str, click: Click) -> str:
        outcome, doc, shown = self._open(doc_id, click)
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
