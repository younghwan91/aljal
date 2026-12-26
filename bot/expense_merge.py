"""One payment that became two drafts: `draft`, made from a card statement line, and `twin`, made from the receipt photo
sent before [사진 보낼게요]. When the owner presses the button and sends the receipt again, the photo and what the twin
says move to the draft, and the twin goes in the same commit (expense_chase.py). Here: which expense is that twin, why
one must stay, and what moves.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import re

from . import approvals, cards, expense_chase, expense_checks
from .calendars import with_purpose
from .store import Change, RecordStore

UNSURE = "(확인 필요)"
WORDS = {"category": "계정", "attendees": "함께한 사람", "counterparty": "거래처"}
READ = {"service": "서비스", "invoice_no": "문서 번호", "vat": "부가세", "merchant_biz_no": "사업자번호", "time": "결제 시각",
        "approval_no": "승인번호", "evidence": "증빙"}
STATEMENT = {"merchant": "가맹점", "payment_method": "결제 방법", "date": "결제일"}   # the statement's stand


def twin_of(store: RecordStore, read: dict, draft: dict) -> tuple[dict | None, list[dict]]:
    """(the unconfirmed expense made from another photo of the receipt just `read`, others the person has to look at).
    Only the same approval number shows that two photos are one receipt: equal coffees of one day look the same."""
    same, left = [], []
    for e in store.all_of("expense"):
        if (e.get("id") == draft.get("id") or e.get("status") != "needs_info" or not e.get("attachment")
                or e.get("owner") != draft.get("owner")
                or e.get("amount") != draft.get("amount") and not expense_checks.same_number(e, draft)):
            continue
        if expense_checks.same_approval(read, e):
            same.append(e)
        elif any(t.get("id") == draft.get("id") for t in expense_checks.twins(store, e)):
            left.append(e)
    return (same[0], left) if len(same) == 1 else (None, same + left)


def approvals_naming(store: RecordStore, doc_id: str) -> list[tuple[dict, str]]:
    """The approvals that name this expense, in `expenses` or in their text (an after-the-fact one does both)."""
    found = (store.read(i) for i in store.referring(doc_id) if i.startswith("APR-"))
    return [x for x in found if x and x[0].get("type") == "approval"]


def relinked(store: RecordStore, gone: str, kept: str) -> list[Change]:
    """The changes that make every approval naming the removed expense name the one that stays."""
    out = []
    for apr, body in approvals_naming(store, gone):
        listed = apr.get("expenses") or []
        fields = {"expenses": list(dict.fromkeys(kept if x == gone else x for x in listed))} if gone in listed else {}
        named = re.sub(rf"(?<![\w-]){re.escape(gone)}(?![\w-])", kept, body)
        out.append(Change(doc_id=apr["id"], fields=fields, body=named if named != body else None))
    return out


def kept_because(store: RecordStore, doc: dict, kept: dict) -> str:
    """Why the bot may not remove `doc` as a double of `kept` (a Korean clause), "" when it may: only an unconfirmed
    one it made itself, that nothing but an approval needs and git can bring back. One approval moves to `kept`
    (`carry`, `relinked`); with two, a person has to say which one was spent."""
    doc_id = str(doc.get("id"))
    if doc.get("status") != "needs_info" or doc.get("reviewed_by"):
        return "이미 확정된 지출이라"
    if doc.get("created_by") != "agent":
        return "사람이 만든 기록이라"
    its, other = (approvals.linked_approval(store, x) for x in (doc, kept))
    if its and other and its != other:
        return f"`{doc_id}`에는 품의 `{its}`, `{kept.get('id')}`에는 `{other}`이(가) 이어져 있어"
    if doc.get("payment_method") not in ("corp_card", "personal_card"):
        return "카드로 낸 지출이 아니라고 적혀 있어"
    if doc.get("match_state") == "matched":
        return "다른 카드 내역과 맞춰진 지출이라"
    if doc.get("match_state") == "candidate" and doc.get("match_ref") != kept.get("match_ref"):
        return "다른 카드 내역이 맞는지 먼저 답해 주셔야 해서"
    approving = {a["id"] for a, _ in approvals_naming(store, doc_id)}
    if used := [i for i in store.referring(doc_id) if i not in approving]:
        return ", ".join(f"`{i}`" for i in used[:3]) + "에 적혀 있는 기록이라"
    path = store.path_of(doc_id)
    if path is None or not store.in_git(path):
        return "아직 커밋되지 않은 내용이 있어"
    return ""


@dataclass
class Carried:
    fields: dict = field(default_factory=dict)
    body: str | None = None
    told: list[str] = field(default_factory=list)       # what moved, for the person
    stays: list[str] = field(default_factory=list)      # what the statement says otherwise and stays as it is
    differ: list[str] = field(default_factory=list)     # words on both that differ: then nothing moves


def _purpose(body: str) -> str:
    return "\n".join(x for x in expense_chase.purpose_lines(body)
                     if not x.startswith((expense_chase.NO_RECEIPT, expense_chase.REFUNDED)))


def _rest(body: str) -> str:
    """The body without its title and '## 용도'."""
    out, skip = [], False
    for line in body.split("\n"):
        if line.startswith("## "):
            skip = line.strip() == "## 용도"
        if not skip and not line.startswith("# "):
            out.append(line)
    return "\n".join(out).strip()


def _shown(value) -> str:
    text = ", ".join(map(str, value)) if isinstance(value, list) else " ".join(str(value).split())
    return text[:60] + ("…" if len(text) > 60 else "")


def _same(a, b) -> bool:
    return set(map(str, a)) == set(map(str, b)) if isinstance(a, list) and isinstance(b, list) else str(a) == str(b)


def carry(store: RecordStore, draft: tuple[dict, str], twin: tuple[dict, str], stated=()) -> Carried:
    """What the twin says that the draft only guesses or lacks. The draft's own value is a person's when it is not
    what the bot first wrote there (git has that). Of the twin's nobody can tell, as the words sent with a photo are
    in its first version already: two values that differ count as two people's words. `stated`: what the message with
    this photo says, which is newer than both."""
    (a, a_body), (b, b_body) = draft, twin
    a_first, b_first = store.first_version(a["id"]), store.first_version(b["id"])
    out = Carried()

    def clash(label: str, mine, other) -> None:
        out.differ.append(f"{label}: `{a['id']}` {_shown(mine)}, `{b['id']}` {_shown(other)}")

    def edited(key: str) -> bool:
        return b_first is None or not _same(b.get(key), b_first[0].get(key))

    for key, label in WORDS.items():
        mine, other = a.get(key), b.get(key)
        if key in stated or not other or _same(mine, other):
            continue
        if mine and (a_first is None or not _same(mine, a_first[0].get(key))):
            clash(label, mine, other)
        elif not (key == "category" and other == "기타" and mine and not edited(key)):
            out.fields[key] = other
            out.told.append(f"{label} {_shown(other)}")
    apr = approvals.linked_approval(store, b)   # two different ones never come here (`kept_because`)
    if apr and a.get("approval") != apr and not approvals.linked_approval(store, a):
        out.fields["approval"] = apr
        out.told.append(f"품의 `{apr}`")
    mine, other = _purpose(a_body), _purpose(b_body)
    if "purpose" not in stated and other.replace(UNSURE, "").strip() and mine != other:
        guess = UNSURE in other and b_first is not None and _purpose(b_first[1]) == other
        if mine and (a_first is None or _purpose(a_first[1]) != mine):
            if not guess:
                clash("용도", mine, other)
        elif not (guess and mine and UNSURE not in mine):
            out.body = with_purpose(a_body, other)
            out.told.append(f"용도 “{_shown(other)}”")
    if _rest(b_body) and _rest(b_body) != _rest(a_body):
        out.differ.append(f"`{b['id']}`에 따로 적은 내용이 있어요")
    for key, label in READ.items():
        mine, other = a.get(key), b.get(key)
        # the photo is read again: only what that does not give, or a person corrected, has to move
        if other in (None, "") or _same(mine, other) or not (edited(key) or key in ("service", "invoice_no")):
            continue
        if mine in (None, "") or key == "evidence":
            out.fields[key] = other
            out.told.append(f"{label} {cards.EVIDENCE.get(other, other) if key == 'evidence' else _shown(other)}")
        else:
            out.stays.append(label)
    out.stays += [label for key, label in STATEMENT.items() if edited(key) and not _same(a.get(key), b.get(key))]
    return out
