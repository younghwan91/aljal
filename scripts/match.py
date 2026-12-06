#!/usr/bin/env python3
"""Match a corporate card statement (CSV) against expense records.

For every corp_card expense that is not matched yet, in this order:
  1. same approval number and card last 4 digits        -> matched
  2. same amount, within 3 days, similar merchant name   -> matched
  3. same amount, within 7 days                          -> candidate (a person checks)
A card row is used by one expense at most. Rows already matched stay as they are.
A cancellation (negative amount) cancels its original row; both are left out.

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
import sys
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SIMILAR = 0.6          # merchant-name similarity that counts as "the same shop"
NEAR_DAYS, FAR_DAYS = 3, 7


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

    def as_dict(self) -> dict:
        return {"ref": self.ref, "row": self.row, "date": self.date.isoformat(), "amount": self.amount,
                "merchant": self.merchant, "approval_no": self.approval_no, "card_last4": self.card_last4,
                "time": self.time}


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


def _norm_approval(v) -> str:
    # Excel drops leading zeros when it reads an approval number as a number
    return re.sub(r"\s", "", str(v)).lstrip("0")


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


def read_card_file(path: Path, names: dict[str, list[str]], ref_name: str) -> list[CardRow]:
    """Card rows of a CSV. Rows without a date or amount (totals, blank lines) are skipped."""
    if path.suffix.lower() in (".xlsx", ".xls"):
        raise CardFileError(f"{path.name}: save the spreadsheet as CSV first (파일 > 다른 이름으로 저장 > CSV)")
    text = decode(path.read_bytes())
    for delimiter in (",", "\t", ";"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        rows, line_numbers = [], []
        for r in reader:
            rows.append(r)
            line_numbers.append(reader.line_num)
        found = _find_header(rows, names)
        if found:
            break
    else:
        wanted = ", ".join(f"{k}: {'/'.join(v)}" for k, v in names.items() if k in ("date", "amount", "merchant"))
        raise CardFileError(f"{path.name}: no header row with the date, amount and merchant columns ({wanted}). "
                            f"Add this card company's column names to aljal.toml [card_csv].")
    header_at, cols = found
    out = []
    for r, line in zip(rows[header_at + 1:], line_numbers[header_at + 1:]):
        def cell(key):
            i = cols.get(key)
            return r[i].strip() if i is not None and i < len(r) else ""
        date, amount = parse_date(cell("date")), parse_amount(cell("amount"))
        if date is None or amount is None:
            continue
        if "card" in cols and full_card_number(cell("card")):
            # card numbers are kept to the last 4 digits only (policy.yaml: secrets)
            raise CardFileError(f"{path.name} row {line}: the card number is not masked. Mask it to the last "
                                f"4 digits (****-****-****-1234) and send the file again (카드번호 가리기)")
        out.append(CardRow(ref=f"{ref_name}#{line}", row=line, date=date, amount=amount,
                           merchant=cell("merchant"), approval_no=cell("approval_no") or None,
                           card_last4=card_last4(cell("card")) if "card" in cols else None,
                           time=parse_time(cell("time")) or parse_time(cell("date"))))
    return out


def drop_cancellations(rows: list[CardRow]) -> tuple[list[CardRow], list[CardRow]]:
    """(rows to match, rows left out). A negative row cancels one positive row with the same
    approval number, or failing that the same card, merchant and amount on or before its date."""
    keep = [r for r in rows if r.amount > 0]
    out = [r for r in rows if r.amount <= 0]
    for neg in [r for r in rows if r.amount < 0]:
        def same(p: CardRow) -> bool:
            if neg.approval_no and p.approval_no:
                return _norm_approval(p.approval_no) == _norm_approval(neg.approval_no)
            return (p.amount == -neg.amount and p.merchant == neg.merchant and p.date <= neg.date
                    and p.card_last4 == neg.card_last4)
        original = next((p for p in keep if same(p)), None)
        if original:
            keep.remove(original)
            out.append(original)
    return keep, out


# --------------------------------------------------------------------------- matching

def _norm_merchant(name: str) -> str:
    s = str(name).lower()
    s = re.sub(r"\(주\)|㈜|주식회사|유한회사|\(유\)", "", s)
    return re.sub(r"[^0-9a-z가-힣]", "", s)


def merchant_similarity(a: str, b: str) -> float:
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


def match_rows(expenses: list[Expense], rows: list[CardRow], ref_name: str) -> None:
    """Assign rows to expenses in place (Expense.state/ref/rule/changed, CardRow.used_by)."""
    by_ref = {r.ref: r for r in rows}
    open_ = []
    for e in expenses:
        if e.data.get("payment_method") != "corp_card" or not isinstance(e.data.get("amount"), int):
            continue
        in_this_file = e.ref.startswith(ref_name + "#")
        if e.state == "matched":
            if in_this_file and e.ref in by_ref:
                by_ref[e.ref].used_by = e.id  # already matched: keep it, and its row is taken
            continue
        if e.state == "candidate" and e.ref and not in_this_file:
            continue  # a candidate from another statement: leave it to that file
        open_.append(e)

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
    free = [r for r in rows if not r.used_by]
    pairs1 = []
    for e in open_:
        no, last4 = e.data.get("approval_no"), e.data.get("card_last4")
        if not (no and last4):
            continue
        for r in free:
            if r.approval_no and _norm_approval(r.approval_no) == _norm_approval(no) and (
                    r.card_last4 == str(last4) or (r.card_last4 is None and r.amount == e.data["amount"])):
                pairs1.append((0, e.id, r.row, e, r))
    assign(pairs1, "matched", "approval_no")

    pairs2, pairs3 = [], []
    for e in open_:
        if e in done:
            continue
        for r in free:
            if r.used_by or r.amount != e.data["amount"] or not _card_ok(e, r):
                continue
            days = _days(e, r)
            if days is None or days > FAR_DAYS:
                continue
            sim = merchant_similarity(e.data.get("merchant", ""), r.merchant)
            if days <= NEAR_DAYS and sim >= SIMILAR:
                pairs2.append((days, -sim, e.id, r.row, e, r))
            pairs3.append((days, -sim, e.id, r.row, e, r))
    assign(pairs2, "matched", "amount+date+merchant")
    assign(pairs3, "candidate", "amount+date")

    for e in open_:
        if e not in done and e.state == "candidate":
            # its row is gone from this statement (or taken by a better match): start over
            e.state, e.ref, e.rule, e.changed = "unmatched", "", "", True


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
    if not lines or lines[0].strip() != "---":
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


def run(csv_paths: list[Path], root: Path, cfg: dict | None = None, write: bool = False) -> dict:
    """Match every file in order. Returns {"changes": [...], "no_receipt": [...], "cancelled": n}."""
    cfg = cfg or config.load(start=root)
    expenses = load_expenses(root)
    changes, no_receipt, cancelled = [], [], 0
    for p in csv_paths:
        name = ref_name(p, root)
        rows, left_out = drop_cancellations(read_card_file(p, cfg["card_csv"], name))
        cancelled += len(left_out)
        before = {e.id: (e.state, e.ref) for e in expenses}
        for e in expenses:
            e.changed, e.rule = False, ""
        match_rows(expenses, rows, name)
        for e in expenses:
            if e.changed:
                changes.append({"id": e.id, "path": str(e.path), "from": before[e.id][0],
                                "state": e.state, "ref": e.ref, "rule": e.rule})
        no_receipt += [r.as_dict() for r in rows if not r.used_by]
    if write:
        final = {c["id"] for c in changes}
        for e in expenses:
            if e.id in final:
                write_result(e)
    return {"changes": changes, "no_receipt": no_receipt, "cancelled": cancelled}


RULES = {"approval_no": "승인번호", "amount+date+merchant": "금액·날짜·가맹점", "amount+date": "금액·날짜 ±7일, 확인 필요"}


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
        print(f"- {r['date']} {r['amount']:,}원 {r['merchant']} ({r['ref']})")
    if result["cancelled"]:
        print(f"\n취소된 승인 {result['cancelled']}행은 뺐습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
