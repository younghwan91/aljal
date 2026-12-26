#!/usr/bin/env python3
"""Match a corporate card statement (CSV) against expense records.

For every corp_card expense that is not matched yet, in this order:
  1. same approval number and card last 4 digits        -> matched
     (one side has no card digits: the number, the amount and, from a receipt, a day within 3)
     With another amount than what was paid, before or after refunds: candidate. The company paid what was charged.
  2. same amount, within 3 days, similar merchant name   -> matched
  3. same amount, within 7 days                          -> candidate (a person checks)
Before 3: the same approval number with another amount (points used, a refund, a tip), within 3 days and with no card digits
to compare on one side, is a candidate too, also at a shop of another name: numbers can repeat between card companies.
Two approval numbers that differ are never 2: they are two payments, or one was misread from the photo. In 3
such a row comes last. A number masked with * or without a digit (-) is none. A candidate of another statement still gets the row with its own approval number.
A card row is used by one expense at most. Rows already matched stay as they are.
A match moves only when its file was replaced and the row is another payment now, or when the row turns out to have
another approval number and its own is on another row.
A cancellation (a negative amount, or 취소 in the [card_csv] cancel column) cancels its original row, in this
or another statement (every one in cards/ is read for that); both are left out. Without a number it may be another
payment's of the same amount, card and shop: then it is told as a possibility, with the expenses of all of them, until one of
those payments has no expense. After a partial one the payment stays, less what was given back.
One that is not surely a payment's (its own approval number, no payment here) takes nothing out: it is
printed with the payments and expenses it may be about. A payment that two overlapping statements hold
counts once: rows of one day, amount and card with the same number, or (one has none) shops of similar names. One that
may be another statement's by another name or a later day (a bill's) is printed with that one's expense. An `unmatched` expense whose match_ref names a row is one a person said is not that row: it does not
get that row again (but by the approval number), nor another row of that statement as a candidate. An expense nothing matches whose payment was cancelled is printed: by its approval number, or as a
possibility by amount, date and merchant (all the expenses it may be). A matched expense whose payment was given back
in part is printed until its amount is what is left. A row whose currency is not won, or whose amount or date
cannot be read, is printed too, and so is one with a blank or 0 won amount that was not cancelled.

The result goes into each expense's frontmatter: `match_state` and `match_ref`
(`<csv path>#<row>`, the row number a spreadsheet shows). Only those two lines
change; every other byte of the file stays as it was. Card rows that no expense
explains are printed: someone has to record what they were.

    python3 scripts/match.py cards/card-2026-12.csv
    python3 scripts/match.py examples/cards/card-2026-12.csv --root examples/records --dry-run
    python3 scripts/match.py cards/*.csv --json

Column names come from aljal.toml [card_csv]. The CSV may be UTF-8 or
CP949 (what Korean card sites and Excel usually produce). Save .xlsx as CSV first.
Standard library only.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SIMILAR = 0.6          # merchant-name similarity that counts as "the same shop"
NEAR_DAYS, FAR_DAYS = 3, 7
CANCEL_DAYS = 90       # how far back an expense may be the one a cancellation is about
SUBTOTAL = re.compile(r"(합\s*계|소\s*계|누\s*계|총\s*계|총\s*액|일\s*계)\s*(\(.*\))?\s*$"   # "해외이용 소계", "합계(3건)"
                      r"|^총\s*[\d,]+\s*건")
FREE = re.compile(r"연회비|포인트|할부\s*이자")   # rows that are 0 won by nature
TOTAL = re.compile(r"^(총\s*)?(합\s*계|소\s*계|누\s*계|총\s*계|총\s*액)")   # a line that sums up, not a shop


class CardFileError(ValueError):
    pass


@dataclass(eq=False)  # identity: two identical rows are still two payments
class CardRow:
    ref: str                  # "cards/card-2026-12.csv#4"
    row: int                  # physical row number, as a spreadsheet shows it
    date: dt.date
    amount: int
    merchant: str
    approval_no: str | None = None
    card_last4: str | None = None
    time: str | None = None   # "HH:MM" when the statement has it
    used_by: str | None = None
    refunded: int = 0         # given back by partial cancellations
    marked: bool = False      # a positive amount the cancel column calls 취소 (`amount` is negative here)
    partial: bool = False     # 부분취소: how much was given back is sure only next to its payment
    settled: bool = False     # a cancellation, or a payment it cancelled whole, that nobody has to look at
    cancelled: bool = False   # the payment of a pair that cancels itself out
    undone_by: "CardRow | None" = None   # the cancellation that took the last of it
    rivals: list["CardRow"] = field(default_factory=list)   # like payments that one, without a number, may be about instead
    also: list[str] = field(default_factory=list)   # the same payment's refs in other statements

    @property
    def net(self) -> int:
        return self.amount - self.refunded

    def as_dict(self) -> dict:
        return {"ref": self.ref, "row": self.row, "date": self.date.isoformat(), "amount": self.net,
                "merchant": self.merchant, "approval_no": self.approval_no, "card_last4": self.card_last4,
                "time": self.time, "refunded": self.refunded}


@dataclass(eq=False)
class Expense:
    path: Path
    data: dict
    state: str = "unmatched"
    ref: str = ""
    rule: str = ""
    changed: bool = field(default=False)

    @property
    def id(self) -> str:
        return str(self.data.get("id"))


# --------------------------------------------------------------------------- reading the card file

def decode(raw: bytes) -> str:
    """UTF-8 (with or without BOM) first, then CP949, which covers EUC-KR."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw.decode("cp949")
        except UnicodeDecodeError:
            raise CardFileError("the file is neither UTF-8 nor CP949 text") from None


def parse_amount(cell: str) -> int | None:
    s = cell.strip().replace("₩", "").replace("원", "").replace(" ", "")
    negative = s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    s = re.sub(r"\.0*$", "", s.strip("()-+"))
    digits = s.replace(",", "")
    if not digits.isdigit():
        return None
    return -int(digits) if negative else int(digits)


WON = {"", "KRW", "WON", "₩", "￦", "원", "원화", "한화", "KRW원", "KRW원화", "원KRW", "원화KRW", "대한민국원", "한국원", "410",
       "0", "국내", "내국", "국내이용", "국내결제", "원화결제"}


def is_won(cell: str) -> bool:
    """Whether a currency cell means won. An empty one does; an unknown word does not."""
    return re.sub(r"[\s()\-]", "", cell).upper() in WON


def is_cancelled(cell: str, column: str) -> bool:
    """Whether the cancel column says 취소. `Y` counts only under a name that asks it (취소여부)."""
    if "취소" in column and cell.upper() in ("Y", "YES", "예", "O"):
        return True
    return "취소" in cell and not re.search(r"미취소|취소\s*(아님|안|없음|불가|가능)", cell)


def parse_date(cell: str) -> dt.date | None:
    s = cell.strip()
    m = (re.match(r"^(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})", s)
         or re.match(r"^(\d{4})(\d{2})(\d{2})(?!\d)", s))
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = re.match(r"^(\d{2})[-./](\d{1,2})[-./](\d{1,2})(?!\d)", s)
        if not m:
            return None
        y, mo, d = (int(x) for x in m.groups())
        y += 2000
    try:
        return dt.date(y, mo, d)
    except ValueError:
        return None


def parse_time(cell: str) -> str | None:
    """'23:14', '23:14:02', '2026.12.05 23:14' -> '23:14' (the time after a date, or the cell itself)."""
    m = re.search(r"(?:^|\s)(\d{1,2}):(\d{2})(?::\d{2})?\s*$", cell.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def card_last4(cell: str) -> str | None:
    """'****-****-****-4821', '신한(4821)', '4821' -> '4821'. Masked endings ('4821-****') -> None."""
    m = re.search(r"(\d{4})[^\d*]*$", cell.strip())
    return m.group(1) if m else None


def full_card_number(cell: str) -> bool:
    """True when a card cell shows more than the last digits ('1234-5678-9012-4821')."""
    return len(re.sub(r"\D", "", cell)) >= 12


_readable = lru_cache(maxsize=100_000)(validate.norm_approval)


def _norm_approval(v) -> str:
    return _readable(str(v or ""))


def _numbers_clash(a, b) -> bool:
    """Whether two approval numbers are surely not one: both can be read and differ, or the digits a masked one shows do."""
    mine, its = _norm_approval(a), _norm_approval(b)
    if mine and its:
        return mine != its
    a, b = (re.sub(r"[^0-9A-Za-z*]", "", str(x or "")) for x in (a, b))
    return bool(re.search(r"\d", a) and re.search(r"\d", b)) and any(x != y and "*" not in (x, y) for x, y in zip(a, b))


def _cancelled_here(header: list[str], r: list[str]) -> bool:
    """Whether any cell of the row says it was cancelled, also in a column aljal.toml does not name (취소금액)."""
    return any(is_cancelled(c.strip(), name) or ("취소" in name and "가능" not in name and re.search(r"[1-9]", c))
               for name, c in zip(header, r))


def _foreign_amount(header: list[str], r: list[str]) -> str:
    """' (해외이용금액(US$): 20.00)' from a column that holds the amount in another currency, else ''."""
    return next((f" ({name.strip()}: {c.strip()})" for name, c in zip(header, r)
                 if re.search(r"(해외|외화|현지|US\$|USD|달러).*금액|금액.*(외화|현지|US\$|USD|달러)|US\$|USD", name)
                 and re.search(r"[1-9]", c)), "")


def _find_header(rows: list[list[str]], names: dict[str, list[str]]) -> tuple[int, dict[str, int]] | None:
    for i, row in enumerate(rows[:30]):
        cells = [c.strip().lstrip("﻿") for c in row]
        cols = {}
        for key, candidates in names.items():
            idx = next((cells.index(c) for c in candidates if c in cells), None)
            if idx is not None:
                cols[key] = idx
        if all(k in cols for k in ("date", "amount", "merchant")):
            return i, cols
    return None


def read_card_file(path: Path, names: dict[str, list[str]], ref_name: str,
                   unread: list[dict] | None = None) -> list[CardRow]:
    """Card rows of a CSV. Totals and blank lines are skipped. A row that is a payment all the same but whose
    date or amount cannot be read, or whose currency is not won, goes into `unread` for a person. So does one with
    a blank or 0 won amount (a foreign payment may have its amount in another column), unless it was cancelled."""
    if path.suffix.lower() in (".xlsx", ".xls"):
        raise CardFileError(f"{path.name}: save the spreadsheet as CSV first (파일 > 다른 이름으로 저장 > CSV)")
    text = decode(path.read_bytes())
    for delimiter in (",", "\t", ";"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        rows, line_numbers = [], []
        try:
            for r in reader:
                rows.append(r)
                line_numbers.append(reader.line_num)
        except csv.Error as e:   # e.g. a quote that never closes
            raise CardFileError(f"{path.name} row {reader.line_num}: broken CSV ({e}), save it as CSV again (CSV로 다시 저장)") from None
        found = _find_header(rows, names)
        if found:
            break
    else:
        wanted = ", ".join(f"{k}: {'/'.join(v)}" for k, v in names.items() if k in ("date", "amount", "merchant"))
        raise CardFileError(f"{path.name}: no header row with the date, amount and merchant columns ({wanted}). "
                            f"Add this card company's column names to aljal.toml [card_csv].")
    header_at, cols = found
    header = rows[header_at]
    out, odd, empty = [], [], []   # empty: (approval number, unread entry) of rows with no won amount
    for r, line in zip(rows[header_at + 1:], line_numbers[header_at + 1:]):
        def cell(key):
            i = cols.get(key)
            return r[i].strip() if i is not None and i < len(r) else ""
        if r == header:   # repeated on every page
            continue
        date, amount = parse_date(cell("date")), parse_amount(cell("amount"))
        why = ("date" if date is None else "currency" if not is_won(cell("currency"))
               else "amount" if amount is None else "")
        payment = (cell("merchant") and cell("amount") and not TOTAL.match(cell("merchant"))
                   and (date or re.search(r"\d", cell("date")) or cell("approval_no")))
        blank = not cell("amount")
        # with nothing but a date and a name beside the blank amount, the line is a heading
        no_won = ((blank or (amount == 0 and not why)) and date and cell("merchant") and not re.search("[~∼〜]", cell("date"))
                  and not TOTAL.match(cell("merchant")) and not SUBTOTAL.search(cell("merchant"))
                  and not _cancelled_here(header, r)
                  and any(c.strip() for i, c in enumerate(r) if i not in (cols["date"], cols["merchant"])))
        note = _foreign_amount(header, r) if no_won else ""
        if no_won and not note and not cell("approval_no") and FREE.search(cell("merchant")):
            continue
        if why and not payment and not no_won:
            continue
        if "card" in cols and full_card_number(cell("card")):
            # card numbers are kept to the last 4 digits only (policy.yaml: secrets)
            raise CardFileError(f"{path.name} row {line}: the card number is not masked. Mask it to the last "
                                f"4 digits (****-****-****-1234) and send the file again (카드번호 가리기)")
        if why or no_won:
            # which unit the amount is in is not known: the cell may name the original currency of a won amount
            if not is_won(cell("currency")):
                note += f" (통화 칸: {cell('currency')})"
            entry = {"ref": f"{ref_name}#{line}", "date": date.isoformat() if date else cell("date"),
                     "merchant": cell("merchant"), "amount": (cell("amount") or "빈칸") + note, "why": why or "amount",
                     "foreign": bool(note)}
            odd.append((line, entry))
            if no_won:
                empty.append((_norm_approval(cell("approval_no")), entry))
            continue
        cancelled = "cancel" in cols and is_cancelled(cell("cancel"), header[cols["cancel"]])
        marked = amount > 0 and cancelled
        out.append(CardRow(ref=f"{ref_name}#{line}", row=line, date=date, amount=-amount if marked else amount,
                           marked=marked, partial=bool(cancelled and re.search("부분|일부", cell("cancel"))),
                           merchant=cell("merchant"), approval_no=cell("approval_no") or None,
                           card_last4=card_last4(cell("card")) if "card" in cols else None,
                           time=parse_time(cell("time")) or parse_time(cell("date"))))
    if unread is not None:
        # another row has this approval's payment or cancellation: nothing is lost with the empty one
        told = {_norm_approval(r.approval_no) for r in out if r.approval_no} - {""}
        explained = {id(entry) for no, entry in empty if no in told}
        unread += [entry for _, entry in odd if id(entry) not in explained]
    return out


def _files(r: CardRow) -> set[str]:
    return {ref.rsplit("#", 1)[0] for ref in (r.ref, *r.also)}


def _cards_clash(a: CardRow, b: CardRow) -> bool:
    return bool(a.card_last4 and b.card_last4 and a.card_last4 != b.card_last4)


def _same_payment(a: CardRow, b: CardRow) -> bool:
    """Whether rows of two files, of one day and amount, are one payment: the same number, or a shop of a similar name
    and nothing that says otherwise (a bill often has no approval numbers, an export of today not yet)."""
    if _cards_clash(a, b) or _numbers_clash(a.approval_no, b.approval_no):
        return False
    return bool(_norm_approval(a.approval_no) and _norm_approval(b.approval_no)) or (
        merchant_similarity(a.merchant, b.merchant) >= SIMILAR)


def may_be_one(a: CardRow, b: CardRow) -> bool:
    """Whether two payments no file holds both of may be one that two statements tell differently: a bill may have the
    company's name for the shop's, and the day the charge was posted, some days later. Only a statement without
    approval numbers leaves that open. A person decides."""
    if a.amount != b.amount or _files(a) & _files(b) or _cards_clash(a, b) or _numbers_clash(a.approval_no, b.approval_no):
        return False
    mine, its = _norm_approval(a.approval_no), _norm_approval(b.approval_no)
    if a.date == b.date:
        return not (mine and its)
    listed, billed = (a, b) if mine else (b, a)
    return bool(mine) != bool(its) and 0 < (billed.date - listed.date).days <= FAR_DAYS


def merge_overlaps(rows: list[CardRow], known: dict[str, str] | None = None) -> list[CardRow]:
    """One row per payment when statements overlap (the same export taken again a week later, an approval list and
    then the month's bill). The first file's row stays, answers to every ref and learns the number and card digits
    it lacks. Two rows inside one file are two payments, so the n-th in one file pairs with the n-th in another: first those
    that say the same, then the others `_same_payment` allows, the likest first. `known`: approval numbers that
    matched expenses have, by ref; they only tell like rows apart."""
    known, by_file = known or {}, defaultdict(list)
    for r in rows:
        by_file[r.ref.rsplit("#", 1)[0]].append(r)
    out: list[CardRow] = []
    seen: dict[tuple, CardRow] = {}
    that_day: dict[tuple, list[CardRow]] = defaultdict(list)

    def number(r: CardRow) -> str:
        return _norm_approval(r.approval_no) or next((known[ref] for ref in (r.ref, *r.also) if known.get(ref)), "")

    def unlike(p: CardRow, r: CardRow) -> tuple:
        mine, its = number(p), number(r)
        return (0 if mine and mine == its else 2 if mine and its else 1, p.card_last4 != r.card_last4,
                -merchant_similarity(p.merchant, r.merchant))

    for its in by_file.values():
        nth: dict[tuple, int] = defaultdict(int)
        keys, joined, taken = [], {}, set()   # joined: id(row) -> its payment
        for r in sorted(its, key=lambda r: not _norm_approval(r.approval_no)):   # a number is the surest
            no = _norm_approval(r.approval_no) or re.sub(r"\s", "", r.approval_no or "")   # two masked ones may still differ
            what = (r.date, r.amount, _norm_merchant(r.merchant), no, r.card_last4)
            nth[what] += 1
            keys.append(((what, nth[what]), r))
            p = seen.get(keys[-1][0])
            if p and id(p) not in taken:
                joined[id(r)] = p
                taken.add(id(p))
        pairs = [(unlike(p, r), i, j, p, r) for j, r in enumerate(its) if id(r) not in joined
                 for i, p in enumerate(that_day.get((r.date, r.amount), ())) if id(p) not in taken and _same_payment(p, r)]
        for *_, p, r in sorted(pairs, key=lambda x: x[:3]):
            if id(p) not in taken and id(r) not in joined:
                joined[id(r)] = p
                taken.add(id(p))
        for r in its:
            if p := joined.get(id(r)):
                p.also.append(r.ref)
                if not _norm_approval(p.approval_no):
                    p.approval_no = r.approval_no or p.approval_no
                p.card_last4, p.time = p.card_last4 or r.card_last4, p.time or r.time
                p.marked, p.partial = p.marked and r.marked, p.partial and r.partial
            else:
                out.append(r)
                that_day[r.date, r.amount].append(r)
        for key, r in keys:
            seen.setdefault(key, joined.get(id(r), r))
    return out


class _Lookup:
    """Rows by approval number and by amount, so that nobody has to look at every row of every past statement."""

    def __init__(self, rows: list[CardRow]):
        self._order = {id(r): i for i, r in enumerate(rows)}
        self._by_no: dict[str, list[CardRow]] = defaultdict(list)
        self._by_amount: dict[int, list[CardRow]] = defaultdict(list)
        for r in rows:
            if no := _norm_approval(r.approval_no):
                self._by_no[no].append(r)
            for amount in {r.amount, r.net}:
                self._by_amount[amount].append(r)

    def numbered(self, approval_no) -> list[CardRow]:
        return self._by_no.get(_norm_approval(approval_no), [])

    def rows(self, approval_no, amount: int) -> list[CardRow]:
        """The rows with this approval number or this amount, in the order given."""
        found = {id(r): r for r in (*self.numbered(approval_no), *self._by_amount.get(amount, []))}
        return sorted(found.values(), key=lambda r: self._order[id(r)])


def _same_card_and_shop(a: CardRow, b: CardRow) -> bool:
    return a.merchant == b.merchant and a.card_last4 == b.card_last4


def _may_cancel(r: CardRow, rows: list[CardRow]) -> list[CardRow]:
    """The last payments (three at most) that a cancellation nobody could pair may be about: no number says otherwise."""
    if r.partial:
        return []
    found = [p for p in rows if p.amount == -r.amount and 0 <= (r.date - p.date).days <= CANCEL_DAYS
             and _same_card_and_shop(p, r) and not _numbers_clash(p.approval_no, r.approval_no)]
    return sorted(found, key=lambda p: p.date, reverse=True)[:3]


def maybe_cancelled(rows: list[CardRow]) -> dict[str, CardRow]:
    """{ref of a payment that stands: the cancellation that may be its own}, from the rows of every statement."""
    stand, left_out = drop_cancellations(merge_overlaps(rows))
    return {ref: r for r in left_out if r.amount < 0 and not r.settled for p in _may_cancel(r, stand) for ref in (p.ref, *p.also)}


def _taken_back(p: CardRow, expenses: list[Expense], root: Path) -> bool:
    """Whether a person settled that payment `p` was cancelled: they deleted the expense matched to it (git has that),
    or changed how it was paid."""
    refs = (p.ref, *p.also)
    if any(e.state == "matched" and e.ref in refs and e.data.get("payment_method") != "corp_card" for e in expenses):
        return True
    for ref in refs:
        try:
            log = subprocess.run(["git", "-C", str(root), "log", "--no-renames", "--diff-filter=D", "--format=", "--name-only", "-1",
                                  f'-S{json.dumps(ref, ensure_ascii=False)}', "--", "."], capture_output=True, text=True, encoding="utf-8")
        except OSError:
            return False
        if log.returncode == 0 and log.stdout.strip():
            return True
    return False


def unpaired_cancellations(left_out: list[CardRow], rows: list[CardRow], expenses: list[Expense]) -> list[dict]:
    """The cancellations no payment was surely found for, each with the payments and expenses it may be about: the
    same amount, card and shop, on or before its day, else the last larger ones (a part was given back). A row its column marks 취소 is the cancelled payment itself, so
    it is listed only when something still stands for it, or when only a part was cancelled. `may`: the expenses of the
    payments it may well have cancelled, for the brief and their cards."""
    out = []
    for r in left_out:
        if r.amount >= 0 or r.settled:
            continue
        payments = [p for p in rows if p.amount == -r.amount and p.date <= r.date and _same_card_and_shop(p, r)]
        refs = {ref for p in (r, *payments) for ref in (p.ref, *p.also)}
        about = [e.id for e in expenses if e.data.get("amount") == -r.amount and (
            e.ref in refs or _same_approval(e, r) or (
                e.data.get("payment_method") == "corp_card" and _card_ok(e, r)
                and str(e.data.get("date")) <= r.date.isoformat()
                and (r.date - dt.timedelta(days=CANCEL_DAYS)).isoformat() <= str(e.data.get("date"))
                and merchant_similarity(e.data.get("merchant") or "", r.merchant) >= SIMILAR))]
        if not payments and not about and (r.partial or not r.marked):   # a part of a larger payment?
            larger = [p for p in rows if p.amount > -r.amount and 0 <= (r.date - p.date).days <= CANCEL_DAYS
                      and _same_card_and_shop(p, r) and not _numbers_clash(p.approval_no, r.approval_no)]
            payments = sorted(larger, key=lambda p: p.date, reverse=True)[:3]
            refs = {ref for p in payments for ref in (p.ref, *p.also)}
            about = [e.id for e in expenses if e.state == "matched" and e.ref in refs]
        if r.marked and not r.partial and not payments and not about:
            r.settled = True
            continue
        out.append({"ref": r.ref, "date": r.date.isoformat(), "amount": -r.amount, "merchant": r.merchant,
                    "partial": r.partial, "payments": [p.ref for p in payments], "expenses": about,
                    "may": [p.used_by for p in _may_cancel(r, payments) if p.used_by]})
    return out


def drop_cancellations(rows: list[CardRow]) -> tuple[list[CardRow], list[CardRow]]:
    """(rows to match, rows left out). A negative row takes its amount off the payment with the same
    approval number; when one of the two has no number, off the last payment with the same card, merchant and
    amount on or before its date. A payment with nothing left is left out; one cancelled in part stays,
    with what was given back in `refunded`. A row whose column says 취소 is often the payment's own: without a number to
    say otherwise it cancels only the same day's payment of a file that does not have this row. A cancellation without such a payment is left out not `settled`,
    unless its column marks the payment's own row (취소 on the only row, or on both). A 부분취소 of the whole
    amount shows the payment's amount, not what was given back: it takes nothing off."""
    keep = [r for r in rows if r.amount > 0]
    out = [r for r in rows if r.amount <= 0]
    left = {id(r) for r in keep}
    near, order, alike, that_day = _Lookup(keep), {id(r): i for i, r in enumerate(keep)}, defaultdict(list), defaultdict(list)
    for r in keep:
        alike[r.amount, r.merchant, r.card_last4].append(r)
        that_day[r.date, r.amount].append(r)
    by_mark: dict[int, CardRow] = {}   # payments whose own row, in some file, is all that says 취소 so far
    # the surest first: a payment's own row, then a number, then what is only alike
    for neg in sorted((r for r in rows if r.amount < 0),
                      key=lambda r: (not r.marked or r.partial, not _norm_approval(r.approval_no))):
        own = neg.marked and not neg.partial

        def same(p: CardRow) -> bool:
            if neg.partial and -neg.amount >= p.amount:
                return False
            its, mine = _norm_approval(p.approval_no), _norm_approval(neg.approval_no)
            if its and mine:
                return (its == mine and (not p.card_last4 or not neg.card_last4 or p.card_last4 == neg.card_last4))
            if own:
                return (p.amount == -neg.amount and p.date == neg.date and not _files(p) & _files(neg)
                        and not _cards_clash(p, neg) and merchant_similarity(p.merchant, neg.merchant) >= SIMILAR)
            return (p.amount == -neg.amount and p.merchant == neg.merchant and p.date <= neg.date
                    and p.card_last4 == neg.card_last4)
        numbered = {id(p): p for p in near.numbered(neg.approval_no)}
        others = that_day[neg.date, -neg.amount] if own else alike[-neg.amount, neg.merchant, neg.card_last4]
        found = {**numbered, **{id(p): p for p in others}}
        its = [p for _, p in sorted(found.items(), key=lambda x: order[x[0]]) if same(p)]
        if not own and (it := next((p for p in its if id(p) in by_mark and not _files(by_mark[id(p)]) & _files(neg)), None)):
            neg.settled = True   # another file tells the same cancellation, with a row of its own
            if id(it) not in numbered:
                del by_mark[id(it)]
            continue
        fits = [p for p in its if id(p) in left]
        # of one number the larger: a bill may show the payment less what was given back
        original = max(fits, key=lambda p: (id(p) in numbered, p.amount, p.date), default=None)
        if own and its:
            it = original or its[0]
            if not _norm_approval(it.approval_no):   # a bill's row: the expense may be known by the number only
                it.approval_no = neg.approval_no
            neg.settled = True
            by_mark[id(it)] = neg
        if original:
            neg.settled = True
            original.refunded -= neg.amount
            if original.net <= 0:
                original.settled = original.cancelled = True
                original.undone_by = neg
                if id(original) not in numbered:
                    original.rivals = [p for p in fits if p is not original and (neg.date - p.date).days <= CANCEL_DAYS]
                left.discard(id(original))
                out.append(original)
    alone = [r for r in out if r.amount < 0 and not r.settled]
    for r in alone:
        if r.marked and not r.partial:
            for twin in alone:
                if twin is not r and not twin.partial and twin.amount == r.amount and _same_card_and_shop(twin, r) and not (
                        # two cancellations of payments that stand, rather than a payment's row and its cancellation
                        twin.marked and not _norm_approval(r.approval_no) and any(
                            id(p) in left and p.date <= r.date and p.card_last4 == r.card_last4
                            for p in alike[-r.amount, r.merchant, r.card_last4])) and (
                        not _norm_approval(r.approval_no) or not _norm_approval(twin.approval_no)
                        or _norm_approval(r.approval_no) == _norm_approval(twin.approval_no)):
                    twin.settled = r.settled = True
                    if not (r.cancelled or twin.cancelled):   # both rows are negative here: the earlier one was the payment
                        min(r, twin, key=lambda x: x.date).cancelled = True
            if not r.settled:   # it took nothing off another payment: it is the cancelled one itself
                r.cancelled = True
    return [r for r in keep if id(r) in left], out


# --------------------------------------------------------------------------- matching

def _norm_merchant(name: str) -> str:
    s = str(name).lower()
    s = re.sub(r"\(주\)|㈜|주식회사|유한회사|\(유\)", "", s)
    return re.sub(r"[^0-9a-z가-힣]", "", s)


def merchant_similarity(a: str, b: str) -> float:
    return _similarity(str(a), str(b))


@lru_cache(maxsize=100_000)
def _similarity(a: str, b: str) -> float:
    a, b = _norm_merchant(a), _norm_merchant(b)
    if not a or not b:
        return 0.0
    if min(len(a), len(b)) >= 2 and (a in b or b in a):
        return 1.0  # card statements cut names short: "하늘전자" for "하늘전자 용산점"
    return SequenceMatcher(None, a, b).ratio()


def _card_ok(e: Expense, r: CardRow) -> bool:
    last4 = e.data.get("card_last4")
    return not (last4 and r.card_last4) or str(last4) == r.card_last4


def _days(e: Expense, r: CardRow) -> int | None:
    try:
        return abs((dt.date.fromisoformat(str(e.data.get("date"))) - r.date).days)
    except ValueError:
        return None


def _numbers(e: Expense, r: CardRow) -> tuple[str, str]:
    return _norm_approval(e.data.get("approval_no")), _norm_approval(r.approval_no)


def _same_approval(e: Expense, r: CardRow) -> bool:
    mine, its = _numbers(e, r)
    if not mine or mine != its:
        return False
    last4 = e.data.get("card_last4")
    if last4 and r.card_last4:
        return r.card_last4 == str(last4)
    # a receipt often hides the card's digits: then the day has to fit too
    return _same_amount(e, r) and (bool(last4) or _near(e, r))


def _number_only(e: Expense, r: CardRow) -> bool:
    """The same number, near, no other card, another amount maybe (points, a refund): probably this payment."""
    mine, its = _numbers(e, r)
    return bool(mine) and mine == its and _near(e, r) and _card_ok(e, r)


def _other_approval(e: Expense, r: CardRow) -> bool:
    """Both have an approval number and they differ: another payment, unless one was misread."""
    mine, its = _numbers(e, r)
    return bool(mine and its and mine != its)


def _near(e: Expense, r: CardRow) -> bool:
    days = _days(e, r)
    return days is not None and days <= NEAR_DAYS


def _same_amount(e: Expense, r: CardRow) -> bool:
    return e.data["amount"] in (abs(r.amount), r.net)   # a row the cancel column marks is negative here


def _refused(e: Expense, r: CardRow, whole_file: bool = False) -> bool:
    """Whether a person said the expense is not this row (`unmatched` with a match_ref), or not one of its file."""
    if e.state != "unmatched" or not e.ref:
        return False
    refs, ref = (r.ref, *r.also), e.ref
    if whole_file:
        refs, ref = [x.rsplit("#", 1)[0] for x in refs], ref.rsplit("#", 1)[0]
    return ref in refs


def _still_its_row(e: Expense, r: CardRow) -> bool:
    """False when the row at a matched expense's ref is another payment now: the file was replaced under
    its name by an export with other rows."""
    if _same_approval(e, r):
        return True
    days = _days(e, r)
    return _same_amount(e, r) and _card_ok(e, r) and (days is None or days <= FAR_DAYS)


def match_rows(expenses: list[Expense], rows: list[CardRow], files: set[str]) -> None:
    """Assign rows to expenses in place (Expense.state/ref/rule/changed, CardRow.used_by). `files`: the
    statements being matched, as match_ref names them; `rows` may hold rows of others, already taken."""
    by_ref = {ref: r for r in rows for ref in (r.ref, *r.also)}
    order = {id(r): i for i, r in enumerate(rows)}
    near = _Lookup(rows)
    open_, moved, elsewhere = [], [], []
    for e in expenses:
        if e.data.get("payment_method") != "corp_card" or not isinstance(e.data.get("amount"), int):
            continue
        if e.state == "matched":
            # already matched: keep it, and its row is taken
            if (r := by_ref.get(e.ref)) and _still_its_row(e, r):
                if _other_approval(e, r) and any(_same_approval(e, x) for x in near.numbered(e.data.get("approval_no"))):
                    moved.append(e)   # a guess among like payments; now a statement has its number on another one
                else:
                    r.used_by = e.id
            elif e.ref.rsplit("#", 1)[0] in files:
                moved.append(e)
            continue
        if e.state == "candidate" and e.ref and e.ref.rsplit("#", 1)[0] not in files:
            elsewhere.append(e)   # a candidate from another statement: left to that file, but for its own number
            continue
        open_.append(e)
    for e in moved:   # to the row that is surely its own; without one the match a person may have made stays
        free_rows = [r for r in near.rows(e.data.get("approval_no"), e.data["amount"]) if not r.used_by]
        sure = [r for r in free_rows if _same_approval(e, r)] or [
            r for r in free_rows if _still_its_row(e, r) and _days(e, r) is not None and _days(e, r) <= NEAR_DAYS
            and merchant_similarity(e.data.get("merchant", ""), r.merchant) >= SIMILAR]
        if len(sure) == 1:
            sure[0].used_by = e.id
            e.ref, e.rule, e.changed = sure[0].ref, "moved", True
    for e in moved:
        if not e.changed and e.ref in by_ref and not by_ref[e.ref].used_by:
            by_ref[e.ref].used_by = e.id
    for e in expenses:   # its amount was corrected; the file is as it was, so the row is still its own
        r = by_ref.get(e.ref) if e.state == "matched" and e not in moved else None
        if r and not r.used_by and _days(e, r) == 0 and _card_ok(e, r) \
                and merchant_similarity(e.data.get("merchant") or "", r.merchant) >= SIMILAR:
            r.used_by = e.id
    for e in expenses:   # recorded and matched in a statement that is not here
        if e.state == "matched" and isinstance(e.data.get("amount"), int):
            for r in near.numbered(e.data.get("approval_no")):
                if not r.used_by and _same_approval(e, r):
                    r.used_by = e.id

    def assign(pairs: list[tuple], state: str, rule: str) -> None:
        for *_, e, r in sorted(pairs, key=lambda p: p[:-2]):
            if e in done or r.used_by:
                continue
            r.used_by = e.id
            done.add(e)
            if (e.state, e.ref) != (state, r.ref):
                e.state, e.ref, e.changed = state, r.ref, True
            e.rule = rule

    done: set = set()
    pairs1 = []
    for e in open_ + elsewhere:
        for r in near.numbered(e.data.get("approval_no")):
            if not r.used_by and _same_approval(e, r):
                pairs1.append((not _same_amount(e, r), e.id, order[id(r)], e, r))
    assign([p for p in pairs1 if not p[0]], "matched", "approval_no")
    # surely this payment, but over another amount: the person decides. One asked about it in another statement is left
    asked = {id(e): by_ref.get(e.ref) for e in elsewhere}
    assign([p for p in pairs1 if p[0] and not _refused(*p[-2:]) and not (
        (now := asked.get(id(p[-2]))) and _same_approval(p[-2], now))], "candidate", "approval_no+date")

    pairs2, pairs3 = [], []
    for e in open_:
        if e in done:
            continue
        for r in near.rows(None, e.data["amount"]):
            if r.used_by or not _same_amount(e, r) or not _card_ok(e, r) or _refused(e, r):
                continue
            days = _days(e, r)
            if days is None or days > FAR_DAYS:
                continue
            sim = merchant_similarity(e.data.get("merchant", ""), r.merchant)
            other = _other_approval(e, r)
            if days <= NEAR_DAYS and sim >= SIMILAR and not other:
                pairs2.append((days, -sim, e.id, order[id(r)], e, r))
            if not _refused(e, r, whole_file=True):   # one no, not one question for every lunch of that price
                pairs3.append((other, days, -sim, e.id, order[id(r)], e, r))
    assign(pairs2, "matched", "amount+date+merchant")
    pairs_no = []   # the number says one payment, the amount says another: the person decides
    for e in open_:
        for r in near.numbered(e.data.get("approval_no")) if e not in done else ():
            if not r.used_by and _number_only(e, r) and not _refused(e, r):
                sim = merchant_similarity(e.data.get("merchant", ""), r.merchant)
                pairs_no.append((_days(e, r), -sim, e.id, order[id(r)], e, r))
    # once the surer matches have their rows: a payment another statement's candidate waits for is no guess for a
    # second expense, and not one without a receipt, also when this statement repeats it
    for e in expenses:
        if e.state == "candidate" and e not in done and e.ref.rsplit("#", 1)[0] not in files and e.ref in by_ref \
                and not by_ref[e.ref].used_by:
            by_ref[e.ref].used_by = e.id
    assign(pairs_no, "candidate", "approval_no+date")
    assign(pairs3, "candidate", "amount+date")

    for e in open_:
        if e not in done and e.state == "candidate":
            # its row is gone from this statement (or taken by a better match): start over
            e.state, e.ref, e.rule, e.changed = "unmatched", "", "", True


def refunded_matched(rows: list[CardRow], expenses: list[Expense]) -> list[dict]:
    """The matched expenses whose payment was given back in part and that do not hold what is left, also when another
    statement only shows the lower amount under the same number. After `match_rows`."""
    by_id = {e.id: e for e in expenses if e.state == "matched" and e.data.get("payment_method") == "corp_card"}
    out = {}
    for r in rows:
        if e := by_id.get(r.used_by):
            amount, own = e.data["amount"], e.ref in (r.ref, *r.also)
            if (r.refunded and amount != r.net) or (not own and r.net < amount and _same_approval(e, r)):
                entry = {"id": e.id, "ref": r.ref, "amount": amount, "refunded": r.refunded or amount - r.net, "net": r.net}
                out[e.id] = entry if own else out.get(e.id, entry)
    return list(out.values())


def same_number_twice(rows: list[CardRow], expenses: list[Expense]) -> list[dict]:
    """The unmatched expenses whose approval number is on a payment another expense without a number stands for: its
    draft came from a bill, and the amounts differ (points). After `match_rows`."""
    by_id = {e.id: e for e in expenses if not _norm_approval(e.data.get("approval_no"))}
    by_no = defaultdict(list)
    for r in rows:
        if r.used_by in by_id and (no := _norm_approval(r.approval_no)):
            by_no[no].append(r)
    return [{"id": e.id, "other": r.used_by, "ref": r.ref} for e in expenses
            if e.state == "unmatched" and e.data.get("payment_method") == "corp_card"
            for r in by_no.get(_norm_approval(e.data.get("approval_no")), ()) if _number_only(e, r) and not _refused(e, r)]


def cancelled_unmatched(gone: list[CardRow], expenses: list[Expense], settled: set[str],
                        rows: list[CardRow]) -> list[dict]:
    """The unmatched expenses whose payment is one of `gone` (payments cancelled whole), one entry per payment: `sure`
    by the approval number, else a possibility naming every expense that fits it equally well. Run after `match_rows`:
    an expense another payment explains is only named beside an unmatched one. `settled`: expenses whose own payment
    was cancelled. `rows`: the payments that stand. While a person is asked whether a new payment at the same shop is
    the expense's, it is not named: their answer settles it."""
    by_id = {e.id: e for e in expenses if e.state == "candidate"}
    asked = {r.used_by for r in rows if (e := by_id.get(r.used_by)) and _other_approval(e, r) and _near(e, r)
             and merchant_similarity(e.data.get("merchant") or "", r.merchant) >= SIMILAR}
    paid = [e for e in expenses if e.data.get("payment_method") == "corp_card" and isinstance(e.data.get("amount"), int)
            and e.id not in settled | asked]
    told: dict[int, dict] = {}
    done: set = set()

    def tell(r: CardRow, found: list[Expense], sure: bool) -> None:
        done.update(found[:1])
        told[id(r)] = {"ref": r.ref, "date": r.date.isoformat(), "amount": abs(r.amount), "merchant": r.merchant,
                       "expenses": sorted(e.id for e in found), "sure": sure}

    def fit(e: Expense, r: CardRow) -> tuple | None:
        """How well the two fit (less is better), None when they do not."""
        named = e.state == "candidate" and e.ref in (r.ref, *r.also)
        days, sim = _days(e, r), merchant_similarity(e.data.get("merchant") or "", r.merchant)
        by_number = _number_only(e, r) and (named or e.state == "unmatched")
        if ((e.data["amount"] != abs(r.amount) and not by_number) or not _card_ok(e, r) or _other_approval(e, r) or days is None
                or _refused(e, r)):
            return None
        return (days, -sim) if (days <= NEAR_DAYS and sim >= SIMILAR) or named or by_number else None

    waiting = [e for e in paid if e.state != "matched"]
    for r in gone:
        if e := next((e for e in waiting if e not in done and _same_approval(e, r)), None):
            tell(r, [e], True)
    pairs = [(how, e.id, i, e, r) for i, r in enumerate(gone) if id(r) not in told
             for e in waiting if (how := fit(e, r))]
    best = []
    for how, _, _, e, r in sorted(pairs, key=lambda p: p[:3]):
        if e not in done and id(r) not in told:
            tell(r, [e], False)
            best.append((how[0], e, r))
    for days, e, r in best:   # once every payment has its expense: who else it may be
        tell(r, [e, *(x for x in paid if x not in done and (how := fit(x, r)) and how[0] <= days)], False)
    return [told[id(r)] for r in gone if id(r) in told]


# --------------------------------------------------------------------------- records

def load_expenses(root: Path) -> list[Expense]:
    out = []
    for f in sorted(root.rglob("*.md")):
        if f.name in validate.SKIP_NAMES or f.parent.name == "templates":
            continue
        try:
            data, _, _ = validate.parse_frontmatter(f.read_text(encoding="utf-8"))
        except (validate.FrontmatterError, UnicodeDecodeError):
            continue
        if data.get("type") == "expense":
            out.append(Expense(f, data, state=data.get("match_state") or "unmatched", ref=data.get("match_ref") or ""))
    return out


def set_frontmatter(text: str, values: dict[str, str]) -> str:
    """Replace (or add) `key: value` lines in the frontmatter. Everything else stays byte-identical,
    line endings and trailing comments included. A missing key goes after the previous one."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].lstrip("\ufeff").strip() != "---":   # Notepad may put a byte order mark first
        raise ValueError("no frontmatter")
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    anchor = None
    for key, value in values.items():
        idx = next((i for i in range(1, end) if re.match(rf"^{re.escape(key)}:", lines[i])), None)
        if idx is not None:
            content = lines[idx].rstrip("\r\n")
            eol = lines[idx][len(content):]
            raw = content.split(":", 1)[1]
            comment = raw[len(validate._strip_comment(raw)):] if " #" in raw else ""
            lines[idx] = f"{key}: {value}{comment}{eol}"
        else:
            idx = (anchor if anchor is not None else end - 1) + 1
            prev = lines[idx - 1]
            eol = prev[len(prev.rstrip("\r\n")):] or "\n"
            lines.insert(idx, f"{key}: {value}{eol}")
            end += 1
        anchor = idx
    return "".join(lines)


def write_result(e: Expense) -> None:
    text = e.path.read_bytes().decode("utf-8")
    new = set_frontmatter(text, {"match_state": e.state, "match_ref": json.dumps(e.ref, ensure_ascii=False)})
    if new != text:
        e.path.write_bytes(new.encode("utf-8"))


def ref_name(csv_path: Path, root: Path) -> str:
    """How match_ref names the file: relative to the folder that holds the records folder."""
    try:
        return csv_path.resolve().relative_to(root.resolve().parent).as_posix()
    except ValueError:
        return csv_path.name


def _other_statements(expenses: list[Expense], root: Path, names: dict, given: set[str]) -> list[CardRow]:
    """Rows of the statements earlier matches (and refusals) point at: an overlapping or later statement repeats or
    cancels payments of theirs. One that is gone or broken now is left out."""
    base, rows = root.resolve().parent, []
    for name in sorted({e.ref.rsplit("#", 1)[0] for e in expenses if "#" in e.ref} - given):
        path = (base / name).resolve()
        if path.is_relative_to(base) and path.is_file():
            try:
                rows += read_card_file(path, names, name)
            except (CardFileError, OSError):
                continue
    return rows


def _rest_of_cards(root: Path, names: dict, read: set[str]) -> list[CardRow]:
    """Rows of the statements in cards/ that nobody gave and no expense names: for the cancellations in them, and
    their payments, so that each cancellation finds its own."""
    rows = []
    for path in sorted((root.resolve().parent / "cards").glob("*.csv")):
        if (name := f"cards/{path.name}") not in read:
            try:
                rows += read_card_file(path, names, name)
            except (CardFileError, OSError):
                continue
    return rows


def run(csv_paths: list[Path], root: Path, cfg: dict | None = None, write: bool = False) -> dict:
    """Match the files together. Returns {"changes": [...], "no_receipt": [...] (`maybe`: expenses whose payment the row
    may be, as another statement tells it), "unasked": the same and the rows
    only a guess explains that is not in the records yet (nobody was asked), "cancelled": n rows left out as cancelled, "cancelled_matched": expenses whose payment was cancelled, "cancelled_unmatched": the same for expenses
    no row matches (`cancelled_unmatched`), and with `sure` false those of like payments one of which was cancelled,
    "refunded_matched": those whose payment was given back in part and whose
    amount is not what is left, "same_number": pairs of expenses one payment has (`same_number_twice`), "cancel_unpaired": cancellations a person has
    to look at, "unread": payments whose date, amount (also blank or 0) or currency (`why`) cannot be read as won}."""
    cfg = cfg or config.load(start=root)
    expenses = load_expenses(root)
    given, unread, all_rows = set(), [], []
    for p in csv_paths:
        name = ref_name(p, root)
        if name not in given:
            given.add(name)
            all_rows += read_card_file(p, cfg["card_csv"], name, unread)
    unread.sort(key=lambda r: not r["foreign"])   # the bot's summary names the first few
    all_rows += _other_statements(expenses, root, cfg["card_csv"], given)
    named = given | {e.ref.rsplit("#", 1)[0] for e in expenses if "#" in e.ref}
    all_rows += _rest_of_cards(root, cfg["card_csv"], named)

    def here(r: CardRow, files: set[str] = given) -> bool:
        return any(ref.rsplit("#", 1)[0] in files for ref in (r.ref, *r.also))

    rows, left_out = drop_cancellations(merge_overlaps(all_rows, {
        e.ref: _norm_approval(e.data.get("approval_no")) for e in expenses if e.state == "matched"}))
    rows = [r for r in rows if here(r, named)]
    gone = {ref: r for r in left_out if r.amount > 0 for ref in (r.ref, *r.also)}
    cancelled_matched = [{"id": e.id, "ref": e.ref} for e in expenses
                         if e.state == "matched" and e.ref in gone and (_still_its_row(e, gone[e.ref]) or _number_only(e, gone[e.ref]))
                         and e.data.get("payment_method") == "corp_card"]   # else paid another way since
    settled = {c["id"] for c in cancelled_matched}
    before = {e.id: e.state for e in expenses}
    waiting = {e.id: e.ref for e in expenses if e.state == "candidate"}
    match_rows([e for e in expenses if e.id not in settled], rows, given)
    stands, maybe, told = {id(r) for r in rows}, [], set()
    by_card = {e.id for e in expenses if e.data.get("payment_method") == "corp_card"}
    for r in left_out:
        if r.amount < 0 and not r.settled:
            if gone_too := next((p for p in _may_cancel(r, rows) if p.used_by not in by_card and id(p) in stands
                                 and _taken_back(p, expenses, root)), None):
                r.settled = True
                stands.discard(id(gone_too))
                told.add(id(r))
    for c in cancelled_matched:
        r = gone[c["ref"]]
        if rivals := [p for p in r.rivals if id(p) in stands]:   # not cancelled themselves
            told.add(id(r))
            if free := next((p for p in rivals if not p.used_by), None):
                # no expense stands for that one (a person deleted it, say): it is the cancelled one, and nothing is left to do
                stands.discard(id(free))
                continue
            about = [c["id"], *(p.used_by for p in rivals if p.used_by)]
            maybe.append({"ref": c["ref"], "date": r.date.isoformat(), "amount": r.amount, "merchant": r.merchant,
                          "expenses": sorted(set(about)), "sure": False})
    rows = [r for r in rows if id(r) in stands]
    cancelled_matched = [c for c in cancelled_matched if id(gone[c["ref"]]) not in told]
    changes = [{"id": e.id, "path": str(e.path), "from": before[e.id], "state": e.state, "ref": e.ref,
                "rule": e.rule} for e in expenses if e.changed]
    if write:
        for e in expenses:
            if e.changed:
                write_result(e)
    guessed = {e.id for e in expenses if e.changed and e.state == "candidate"}
    asked = {waiting[e.id] for e in expenses if e.id in waiting and e.state != "matched"}
    taken = defaultdict(list)
    for r in rows:
        if r.used_by:
            taken[r.amount].append(r)

    def told_of(r: CardRow) -> dict:
        maybe = sorted((p for p in taken[r.amount] if may_be_one(p, r)), key=lambda p: abs((p.date - r.date).days))[:3]
        return {**r.as_dict(), **({"maybe": [p.used_by for p in maybe]} if maybe else {})}

    unasked = [told_of(r) for r in rows if here(r) and (not r.used_by or r.used_by in guessed)
               and asked.isdisjoint((r.ref, *r.also))]
    of_cancelled = maybe + cancelled_unmatched(
        [r for r in left_out if r.cancelled and id(r) not in told and (here(r) or r.undone_by and here(r.undone_by))],
        expenses, settled, rows)
    sure = {c["ref"] for c in of_cancelled if c["sure"]}   # told by its number already
    unpaired = [c for c in unpaired_cancellations([r for r in left_out if here(r)], rows, expenses) if c["ref"] not in sure]
    return {"changes": changes, "no_receipt": [told_of(r) for r in rows if not r.used_by and here(r)],
            "unasked": unasked,
            "cancelled": sum(1 for r in left_out if r.settled and here(r)), "cancelled_matched": cancelled_matched,
            "cancelled_unmatched": of_cancelled,
            "refunded_matched": refunded_matched(rows, expenses), "same_number": same_number_twice(rows, expenses),
            "cancel_unpaired": unpaired, "unread": unread}


UNREAD = {"date": "날짜", "amount": "금액", "currency": "통화"}
RULES = {"approval_no": "승인번호", "amount+date+merchant": "금액·날짜·가맹점", "amount+date": "금액·날짜 ±7일, 확인 필요",
         "approval_no+date": "승인번호, 금액이 다름, 확인 필요", "moved": "파일이 바뀌어 행 번호만 고침"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Match card statement rows to expense records.")
    ap.add_argument("csv", nargs="+", help="card statement CSV file(s)")
    ap.add_argument("--root", default=str(ROOT / "records"), help="records folder (default: records/)")
    ap.add_argument("--dry-run", action="store_true", help="print what would change; write nothing")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--config", help="aljal.toml (default: search from the records folder)")
    args = ap.parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        sys.exit(f"{root} is not a folder")
    try:
        cfg = config.load(args.config, start=root)
        result = run([Path(p) for p in args.csv], root, cfg, write=not args.dry_run)
    except (CardFileError, config.ConfigError, OSError) as e:
        sys.exit(f"error: {e}")
    if args.json:
        print(json.dumps({"dry_run": args.dry_run, **result}, ensure_ascii=False, indent=2))
        return 0
    verb = "바꿀 것" if args.dry_run else "바꾼 것"
    print(f"{verb} ({len(result['changes'])})")
    for c in result["changes"]:
        how = f" ({RULES.get(c['rule'], c['rule'])})" if c["rule"] else ""
        print(f"- {c['id']} {c['from']} -> {c['state']} {c['ref']}{how}")
    print(f"\n영수증 없는 카드 내역 ({len(result['no_receipt'])})")
    for r in result["no_receipt"]:
        part = f", 부분취소 {r['refunded']:,}원 뺌" if r["refunded"] else ""
        same = f", {', '.join(r['maybe'])}의 결제와 같은 것일 수 있음" if r.get("maybe") else ""
        print(f"- {r['date']} {r['amount']:,}원 {r['merchant']} ({r['ref']}{part}{same})")
    if result["unread"]:
        print(f"\n읽지 못한 행 ({len(result['unread'])}, 직접 확인)")
        for r in result["unread"]:
            print(f"- {r['date'] or '날짜 없음'} {r['amount']} {r['merchant']} ({r['ref']}, {UNREAD[r['why']]})")
    gone = [f"{c['id']} ({c['ref']})" for c in result["cancelled_matched"]] + [
        f"{', '.join(c['expenses'])} ({c['ref']}" + (")" if c["sure"] else ", 취소된 결제일 수 있음)" if len(c["expenses"]) == 1
                                                   else ", 이 중 하나가 취소된 결제일 수 있음)")
        for c in result["cancelled_unmatched"]]
    if gone:
        print(f"\n결제가 취소된 지출 ({len(gone)}, 직접 확인)")
        for line in gone:
            print(f"- {line}")
    if result["refunded_matched"]:
        print(f"\n결제가 일부 취소된 지출 ({len(result['refunded_matched'])}, 금액 확인)")
        for c in result["refunded_matched"]:
            print(f"- {c['id']} {c['amount']:,}원 -> {c['net']:,}원 ({c['ref']}, {c['refunded']:,}원 취소됨)")
    if result["same_number"]:
        print(f"\n같은 결제를 두 번 적었을 수 있는 지출 ({len(result['same_number'])}, 직접 확인)")
        for c in result["same_number"]:
            print(f"- {c['id']}, {c['other']} ({c['ref']})")
    if result["cancel_unpaired"]:
        print(f"\n어느 결제의 취소인지 확실하지 않은 행 ({len(result['cancel_unpaired'])}, 직접 확인)")
        for c in result["cancel_unpaired"]:
            about = ", ".join(c["payments"] + c["expenses"]) or "맞는 결제 없음"
            about += ", 부분취소라 남은 금액 확인 필요" if c["partial"] else ""
            print(f"- {c['date']} {c['amount']:,}원 {c['merchant']} ({c['ref']}): {about}")
    if result["cancelled"]:
        print(f"\n취소된 승인 {result['cancelled']}행은 뺐습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
