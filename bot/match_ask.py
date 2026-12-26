"""카드 내역의 이 결제가 맞나요?: the question about an expense whose card line is a guess (`match_state: candidate`).

`scripts/match.py` finds the line by amount and a near date only, so the person who spent decides, on an expense they
confirmed too. The card goes out when the statement is read (expense_chase.py) and, for one that waited from before,
once with their morning brief (scheduler.py).

- [맞아요]: `matched`. The line is this expense's payment.
- [아니에요]: `unmatched`, and `match_ref` keeps the line that was refused, so match.py does not offer it again. The
  payment then goes on as one without a receipt (`ExpenseChase.refused`).

Nothing else of the expense changes, and only the spender's press decides.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Callable

from . import cards
from .messenger import Card, Click, Messenger
from .people import People
from .store import RecordStore, State

if TYPE_CHECKING:
    from .actions import Actions

log = logging.getLogger(__name__)


def waits(doc: dict) -> bool:
    return doc.get("type") == "expense" and doc.get("match_state") == "candidate" and bool(doc.get("match_ref"))


def line_of(store: RecordStore, ref: str) -> dict:
    """The statement line `<file>#<row>` as match.py reads it; {} when it cannot be read (the card then names it)."""
    match = store.script("match", "read_card_file")
    path = store.root / ref.rsplit("#", 1)[0]
    if match is None or not path.resolve().is_relative_to(store.root.resolve()):
        return {}
    try:
        with store.reading():
            rows = match.read_card_file(path, match.config.load(start=store.root)["card_csv"], ref.rsplit("#", 1)[0])
    except (ValueError, OSError, AttributeError) as e:   # gone, broken, or a broken aljal.toml
        log.warning("the card line %s cannot be read: %s", ref, type(e).__name__)
        return {}
    return next((r.as_dict() for r in rows if r.ref == ref), {})


def card(store: RecordStore, doc: dict) -> Card:
    return cards.match_card(doc, line_of(store, str(doc["match_ref"])))


def ask(store: RecordStore, people: People, messenger: Messenger, state: State, doc_id: str) -> bool:
    """Send the spender the card, once for each line guessed. False when nothing went out."""
    loaded = store.read(doc_id)
    if not loaded or not waits(loaded[0]):
        return False
    doc = loaded[0]
    user = people.user_for(doc.get("owner"))
    key = f"match:{doc_id}:{doc['match_ref']}:{doc.get('owner')}"   # a new owner has not been asked yet
    if not user or state.was_sent(key):
        return False
    try:
        messenger.send_dm(user, card(store, doc))
    except Exception:   # not marked: the next brief tries again
        log.exception("could not ask about the card line of %s", doc_id)
        return False
    state.mark_sent(key)
    return True


def ask_waiting(store: RecordStore, people: People, messenger: Messenger, state: State, handle: str) -> int:
    """The questions `handle` has not got yet. Returns how many went out."""
    return sum(ask(store, people, messenger, state, e["id"]) for e in store.all_of("expense")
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
        self.a.redraw(click.channel, click.message, shown.closed(f"{note} — {owner}, {self.a._stamp()}"))
        return "ok"

    def yes(self, doc_id: str, click: Click) -> str:
        outcome, doc, shown = self._open(doc_id, click)
        if outcome:
            return outcome
        other = next((e["id"] for e in self.a.store.all_of("expense") if e["id"] != doc_id
                      and e.get("match_state") == "matched" and e.get("match_ref") == doc["match_ref"]), None)
        if other:   # one payment is one expense
            self.a.messenger.reply_private(click, f"그 결제는 이미 `{other}`와(과) 맞춰져 있어요. `{doc_id}`의 결제가 아니면 "
                                                  "[아니에요]를 눌러 주세요. 같은 결제가 두 번 기록됐으면 관리자에게 알려 주세요.")
            return "stale"
        return self._settle(doc, click, shown, "matched", "맞아요")

    def no(self, doc_id: str, click: Click) -> str:
        outcome, doc, shown = self._open(doc_id, click)
        if outcome:
            return outcome
        outcome = self._settle(doc, click, shown, "unmatched", "아니에요")
        if outcome == "ok" and self.refused:
            def go_on() -> None:
                if said := self.refused(doc["match_ref"], doc["owner"]):
                    self.a.notify(doc["owner"], said)
            self.a.background(go_on)   # it matches the statement again: off the record's lock
        return outcome
