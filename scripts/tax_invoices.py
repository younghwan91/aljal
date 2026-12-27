#!/usr/bin/env python3
"""Read a Hometax 전자세금계산서 list export (매입) and say, row by row, what it means for the expenses.

    python3 scripts/tax_invoices.py hometax-2026-12.csv
    python3 scripts/tax_invoices.py examples/tax-invoices/hometax-2026-12.csv --root examples/records --json

For every tax invoice in the list:
  recorded   an expense already has its approval number (invoice_no): nothing to do
  link       exactly one expense without an invoice_no is the same payment: same amount, the same
             supplier (business number, or name), dated within 20 days. Give it the invoice_no
  candidate  more than one such expense, or one dated 21 to 31 days away (a monthly fee's expense may
             be last month's), or one with the same amount within 3 days whose supplier
             name does not match: a person checks; nothing is decided
  new        no expense yet: draft one (needs_info, evidence tax_invoice)
  cancelled  an invoice and the negative one (수정세금계산서) that takes all of it back: the only two of that
             supplier and amount in the file, with no expense like it. Both are left out
  correction any other negative amount: `rows` and `expenses` are those of the same supplier and amount it may
             be about. The person looks; the invoices themselves are read as usual
  skipped    a zero amount, or the same approval number twice in the file
Rows with a date, amount or approval number that cannot be read are listed as `unread`, also a number a
spreadsheet rounded (2.02612E+23). `other_sheets`: the sheets of an .xlsx that hold data and were not read.
A new row also gets `past_owner`: the one person whose confirmed expenses used this supplier, if
exactly one did (scripts/suggest.py's rule for the same merchant).

Read-only: nothing is written. The bot (bot/invoices.py) and the invoice skill act on the result.
What the list says is reported as it is; nothing here judges tax treatment.

Column names come from aljal.toml [tax_invoice_csv]; a name the export uses twice ("상호") means
its first column, the supplier's. The file may be CSV (UTF-8 or CP949) or .xlsx (read with the
standard library: values of the first sheet). Old .xls files: save as CSV or .xlsx first.
Exit code 3 when the file has no tax invoice list header (so a card statement is not mistaken for one).
Standard library only.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import io
import json
import re
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import match  # noqa: E402
import suggest  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REQUIRED = ("date", "invoice_no", "amount", "supplier")
LINK_DAYS, SURE_DAYS, NEAR_DAYS = 31, 20, 3
NOT_A_LIST = 3
MAX_XML_BYTES = 30 * 1024 * 1024   # one unpacked part of an .xlsx: a small file can unpack to gigabytes
MAX_SHEETS, MAX_PEEK_BYTES = 50, 1024 * 1024
MAX_ROWS, MAX_COLS = 100_000, 1_000   # a cell may claim any position; the rows before it are filled in
XLSX_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


# a long approval number a spreadsheet read as a number: its last digits are gone, so many look the same
ROUNDED = re.compile(r"\d([.,]\d+)?[Ee]\+?\d+")


class TaxFileError(ValueError):
    pass


class NotATaxList(TaxFileError):
    pass


@dataclass
class TaxRow:
    row: int                       # the row number a spreadsheet shows
    date: dt.date
    invoice_no: str
    supplier: str
    amount: int
    supplier_biz_no: str | None = None
    supply: int | None = None
    vat: int | None = None
    item: str = ""
    receipt_type: str = ""          # 영수 (paid) or 청구 (billed), as the list says

    def as_dict(self) -> dict:
        return {"row": self.row, "date": self.date.isoformat(), "invoice_no": self.invoice_no,
                "supplier": self.supplier, "supplier_biz_no": self.supplier_biz_no, "amount": self.amount,
                "supply": self.supply, "vat": self.vat, "item": self.item, "receipt_type": self.receipt_type}


# --------------------------------------------------------------------------- reading the file

def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref or "")
    n = 0
    for ch in letters.group(0) if letters else "":
        n = n * 26 + ord(ch) - 64
    return n - 1


def _number(text: str) -> str:
    """Spreadsheet numbers as people write them: 3780000.0 -> 3780000."""
    try:
        f = float(text)
    except ValueError:
        return text
    return str(int(f)) if f.is_integer() and abs(f) < 1e15 else text


def is_xlsx(path: Path, raw: bytes) -> bool:
    return path.suffix.lower() == ".xlsx" or raw[:2] == b"PK"


def _sheets(z: zipfile.ZipFile) -> list[tuple[str, str]]:
    """(name, part) of each sheet in the workbook's order."""
    names = set(z.namelist())
    if "xl/workbook.xml" not in names or "xl/_rels/workbook.xml.rels" not in names:
        return []
    targets = {r.get("Id"): r.get("Target") for r in ElementTree.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    out = []
    for s in ElementTree.fromstring(z.read("xl/workbook.xml")).findall("m:sheets/m:sheet", XLSX_NS):
        if target := targets.get(s.get(REL_NS)):
            out.append((s.get("name") or "", target.lstrip("/") if target.startswith("/") else f"xl/{target}"))
    return out


def other_sheets(raw: bytes) -> list[str]:
    """The names of the sheets after the first that hold a value: `read_xlsx` does not read them. For a file
    `read_xlsx` has read. Only the start of each is looked at: a small file can unpack to gigabytes."""
    z = zipfile.ZipFile(io.BytesIO(raw))
    parts, out = set(z.namelist()), []
    for name, part in _sheets(z)[1:MAX_SHEETS]:
        if part in parts:
            with z.open(part) as f:
                if re.search(rb"<(\w+:)?[vt]( [^>]*)?>[^<]", f.read(MAX_PEEK_BYTES)):
                    out.append(name)
    return out


def read_xlsx(raw: bytes) -> list[list[str]]:
    """The cell values of the first worksheet, as text, rows in order (empty cells as "")."""
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
        names = set(z.namelist())
        if any(i.file_size > MAX_XML_BYTES for i in z.infolist() if i.filename.endswith((".xml", ".rels"))):
            raise TaxFileError("the .xlsx unpacks to more than a tax invoice list holds; save it as CSV")
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in ElementTree.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", XLSX_NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{XLSX_NS['m']}}}t")))
        sheet = next((part for _, part in _sheets(z)), "xl/worksheets/sheet1.xml")
        root = ElementTree.fromstring(z.read(sheet))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as e:
        raise NotATaxList(f"not a readable .xlsx file ({e})") from None
    rows: list[list[str]] = []
    for r in root.iter(f"{{{XLSX_NS['m']}}}row"):
        cells: dict[int, str] = {}
        for i, c in enumerate(r.findall("m:c", XLSX_NS)):
            col = _col_index(c.get("r", "")) if c.get("r") else i
            if col >= MAX_COLS:
                continue
            kind = c.get("t")
            v = c.find("m:v", XLSX_NS)
            if kind == "inlineStr":
                text = "".join(t.text or "" for t in c.iter(f"{{{XLSX_NS['m']}}}t"))
            elif v is None or v.text is None:
                text = ""
            elif kind == "s":
                text = shared[int(v.text)] if v.text.isdigit() and int(v.text) < len(shared) else ""
            elif kind in ("str", "b", "e"):
                text = v.text
            else:
                text = _number(v.text)
            cells[col] = text
        number = int(r.get("r")) if (r.get("r") or "").isdigit() else len(rows) + 1
        if number > MAX_ROWS:
            raise TaxFileError(f"the .xlsx has more than {MAX_ROWS:,} rows; split the list")
        while len(rows) < number - 1:      # rows the sheet skips are empty rows
            rows.append([])
        rows.append([cells.get(i, "") for i in range(max(cells) + 1)] if cells else [])
    return rows


def read_csv(raw: bytes, names: dict) -> tuple[list[list[str]], list[int]]:
    """(rows, the line number of each row), split with the delimiter that shows a header (comma otherwise)."""
    try:
        text = match.decode(raw)
    except match.CardFileError:
        raise NotATaxList("the file is neither UTF-8 nor CP949 text") from None
    tried = []
    for delimiter in (",", "\t", ";"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        rows, lines = [], []
        for r in reader:
            rows.append(r)
            lines.append(reader.line_num)
        if find_header(rows, names) is not None:
            return rows, lines
        tried.append((rows, lines))
    return tried[0]


def find_header(rows: list[list[str]], names: dict) -> tuple[int, dict[str, int]] | None:
    """(header row index, {key: column}) of the first row naming the REQUIRED columns."""
    for i, row in enumerate(rows[:30]):
        cells = [str(c).strip().lstrip("\ufeff") for c in row]
        cols = {}
        for key, candidates in names.items():
            idx = next((cells.index(c) for c in candidates if c in cells), None)
            if idx is not None:
                cols[key] = idx
        if all(k in cols for k in REQUIRED):
            return i, cols
    return None


def date_cell(cell: str) -> dt.date | None:
    s = str(cell).strip()
    if re.fullmatch(r"\d{5}(\.0+)?", s):          # an Excel date serial
        return dt.date(1899, 12, 30) + dt.timedelta(days=int(float(s)))
    return match.parse_date(s)


def biz_no(cell: str) -> str | None:
    digits = re.sub(r"\D", "", str(cell or ""))
    return f"{digits[:3]}-{digits[3:5]}-{digits[5:]}" if len(digits) == 10 else None


def read_tax_file(path: Path, names: dict, unread: list[dict] | None = None) -> list[TaxRow]:
    """The tax invoices of a list export. Totals and blank lines are skipped; an invoice whose date, amount or
    approval number cannot be read goes into `unread` for a person."""
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix == ".xls":
        raise NotATaxList(f"{path.name}: save the .xls file as CSV or .xlsx first")
    if is_xlsx(path, raw):
        rows = read_xlsx(raw)
        lines = list(range(1, len(rows) + 1))
    else:
        rows, lines = read_csv(raw, names)
    found = find_header(rows, names)
    if found is None:
        wanted = ", ".join(f"{k}: {'/'.join(names.get(k, []))}" for k in REQUIRED)
        raise NotATaxList(f"{path.name}: no header row with the tax invoice list columns ({wanted}). If this is "
                          "a Hometax export, add its column names to aljal.toml [tax_invoice_csv].")
    at, cols = found
    above = " ".join(" ".join(r) for r in rows[:at])
    if "매출" in above and "매입" not in above:
        raise TaxFileError(f"{path.name}: this is a 매출 (sales) list. Send the 매입 (purchase) list: the tax "
                           "invoices the company received")
    out = []
    for r, line in zip(rows[at + 1:], lines[at + 1:]):
        def cell(key):
            i = cols.get(key)
            return str(r[i]).strip() if i is not None and i < len(r) else ""
        date, amount, no = date_cell(cell("date")), match.parse_amount(cell("amount")), cell("invoice_no")
        why = ("date" if date is None else "amount" if amount is None else "invoice_no" if not no
               else "invoice_no_rounded" if ROUNDED.fullmatch(no) else "")
        if why:
            if unread is not None and cell("amount") and (no or (date and cell("supplier"))):
                unread.append({"row": line, "date": date.isoformat() if date else cell("date"), "invoice_no": no,
                               "supplier": cell("supplier"), "amount": cell("amount"), "why": why})
            continue
        out.append(TaxRow(row=line, date=date, invoice_no=re.sub(r"\s", "", no), supplier=cell("supplier"),
                          amount=amount, supplier_biz_no=biz_no(cell("supplier_biz_no")),
                          supply=match.parse_amount(cell("supply")) if cell("supply") else None,
                          vat=match.parse_amount(cell("vat")) if cell("vat") else None,
                          item=cell("item"), receipt_type=cell("receipt_type")))
    return out


# --------------------------------------------------------------------------- against the expenses

def _key(no: str, supplier: str) -> tuple:
    return validate.invoice_key({"invoice_no": no, "merchant": supplier})


def same_supplier(expense: dict, row: TaxRow) -> bool:
    mine = biz_no(expense.get("merchant_biz_no"))
    if mine and row.supplier_biz_no:
        return mine == row.supplier_biz_no
    return suggest.same_merchant(expense.get("merchant"), row.supplier)


def _days(expense: dict, row: TaxRow) -> int | None:
    try:
        return abs((dt.date.fromisoformat(str(expense.get("date"))) - row.date).days)
    except ValueError:
        return None


def _one_supplier(a: TaxRow, b: TaxRow) -> bool:
    if a.supplier_biz_no and b.supplier_biz_no:
        return a.supplier_biz_no == b.supplier_biz_no
    return bool(a.supplier) and match._norm_merchant(a.supplier) == match._norm_merchant(b.supplier)


def past_owner(recorded: list[dict], row: TaxRow) -> dict | None:
    """{"value": the one owner (or None), "owners": {handle: count}} of confirmed expenses at this supplier."""
    owners = collections.Counter(
        str(x["owner"]) for x in recorded if x.get("owner") and (
            (row.supplier_biz_no and biz_no(x.get("merchant_biz_no")) == row.supplier_biz_no)
            or suggest.same_merchant(x.get("merchant"), row.supplier)))
    if not owners:
        return None
    return {"value": next(iter(owners)) if len(owners) == 1 else None, "owners": dict(owners.most_common())}


def classify(rows: list[TaxRow], expenses: list[dict], recorded: list[dict]) -> list[dict]:
    known = {_key(str(e["invoice_no"]), str(e.get("merchant") or "")): e.get("id")
             for e in expenses if e.get("invoice_no")}
    open_ = [e for e in expenses if not e.get("invoice_no") and isinstance(e.get("amount"), int)]
    used: set = set()
    seen: set = set()
    out, unrecorded = [], []

    invoices = [r for r in rows if r.amount > 0]

    def taken_back(r: TaxRow) -> list[TaxRow]:
        """The invoices a negative one may cancel."""
        return [p for p in invoices if p.amount == -r.amount and p.date <= r.date and _one_supplier(p, r)]

    def about(r: TaxRow) -> list[str]:
        """The expenses a negative one may be about, the latest first."""
        found = [e for e in expenses if e.get("amount") == -r.amount and same_supplier(e, r)]
        return [str(e.get("id")) for e in sorted(found, key=lambda e: str(e.get("date")), reverse=True)][:5]

    pairs: dict[int, int] = {}     # row -> the row it goes out with
    corrections = [r for r in rows if r.amount < 0]
    for r in corrections:
        found = taken_back(r)
        if len(found) == 1 and not about(r) and sum(found[0] in taken_back(x) for x in corrections) == 1:
            pairs[r.row], pairs[found[0].row] = found[0].row, r.row

    def same_payment(r: TaxRow) -> list[dict]:
        return [e for e in open_ if e.get("id") not in used and e["amount"] == r.amount and same_supplier(e, r)
                and (_days(e, r) is not None and _days(e, r) <= LINK_DAYS)]

    for r in rows:
        d = r.as_dict()
        key = _key(r.invoice_no, r.supplier)
        if key in seen:
            d.update(state="skipped", why="같은 승인번호가 파일에 또 있음")
        elif r.amount == 0:
            d.update(state="skipped", why="0원")
        elif r.row in pairs:
            d.update(state="cancelled", rows=[pairs[r.row]])
        elif r.amount < 0:
            d.update(state="correction", rows=[p.row for p in taken_back(r)], expenses=about(r))
        elif key in known:
            d.update(state="recorded", expense=known[key])
        else:
            unrecorded.append((min((_days(e, r) for e in same_payment(r)), default=LINK_DAYS + 1), len(out), r, d))
        seen.add(key)
        out.append(d)
    # the closest dates first: a monthly fee's December invoice must not take November's expense
    for _, _, r, d in sorted(unrecorded, key=lambda x: x[:2]):
        same = same_payment(r)
        near = [e for e in open_ if e.get("id") not in used and e["amount"] == r.amount
                and (_days(e, r) is not None and _days(e, r) <= NEAR_DAYS)]
        if len(same) == 1 and _days(same[0], r) <= SURE_DAYS:
            d.update(state="link", expense=same[0].get("id"))
            used.add(same[0].get("id"))
        elif same or near:
            d.update(state="candidate", candidates=[e.get("id") for e in (same or near)])
        else:
            d.update(state="new", past_owner=past_owner(recorded, r))
    return out


def run(path: Path, root: Path, cfg: dict) -> dict:
    unread: list[dict] = []
    rows = read_tax_file(path, cfg["tax_invoice_csv"], unread)
    expenses = [e.data for e in match.load_expenses(root)]
    result = classify(rows, expenses, suggest.load_recorded(root))
    counts = collections.Counter(r["state"] for r in result)
    raw = path.read_bytes()
    return {"file": path.name, "rows": result, "counts": dict(counts), "unread": unread,
            "other_sheets": other_sheets(raw) if is_xlsx(path, raw) else []}


STATES = {"recorded": "이미 기록됨", "link": "기존 지출에 번호 잇기", "candidate": "사람이 확인할 후보",
          "new": "새 지출 초안", "cancelled": "취소되어 뺌", "correction": "수정세금계산서, 직접 확인",
          "skipped": "건너뜀"}


UNREAD = {"date": "작성일자", "amount": "합계금액", "invoice_no": "승인번호",
          "invoice_no_rounded": "승인번호가 엑셀에서 저장하며 깨짐, 목록을 다시 내려받으세요"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read a Hometax tax invoice list (매입) against the expenses.")
    ap.add_argument("file", help="the export: .csv (UTF-8 or CP949) or .xlsx")
    ap.add_argument("--root", default=str(ROOT / "records"), help="records folder (default: records/)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--config", help="aljal.toml (default: search from the records folder)")
    args = ap.parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        sys.exit(f"{root} is not a folder")
    try:
        cfg = config.load(args.config, start=root)
        result = run(Path(args.file), root, cfg)
    except NotATaxList as e:
        print(f"error: {e}", file=sys.stderr)
        return NOT_A_LIST
    except (TaxFileError, config.ConfigError, OSError) as e:
        sys.exit(f"error: {e}")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(f"세금계산서 {len(result['rows'])}건 ({result['file']})")
    for r in result["rows"]:
        what = STATES[r["state"]]
        if r.get("expense"):
            what += f" {r['expense']}"
        if r.get("candidates"):
            what += " " + ", ".join(r["candidates"])
        if r.get("rows") or r.get("expenses"):
            what += " (" + ", ".join([f"{n}행" for n in r.get("rows") or []] + (r.get("expenses") or [])) + ")"
        if r.get("why"):
            what += f" ({r['why']})"
        if (r.get("past_owner") or {}).get("value"):
            what += f" (지난 기록: {r['past_owner']['value']})"
        print(f"- {r['row']}행 {r['date']} {r['supplier']} {r['amount']:,}원 {r['invoice_no']}: {what}")
    if result["unread"]:
        print(f"\n읽지 못한 행 ({len(result['unread'])}, 직접 확인)")
        for r in result["unread"]:
            print(f"- {r['row']}행 {r['date']} {r['supplier']} {r['amount']} {r['invoice_no']}: {UNREAD[r['why']]}")
    if result["other_sheets"]:
        print(f"\n읽지 않은 시트: {', '.join(result['other_sheets'])} (첫 시트만 읽음)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
