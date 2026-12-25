"""Tests for scripts/tax_invoices.py (Hometax 전자세금계산서 list -> what it means for the expenses)."""
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import config  # noqa: E402
import tax_invoices  # noqa: E402
import validate  # noqa: E402

CFG = config.load(ROOT / "aljal.toml")
NAMES = CFG["tax_invoice_csv"]
EXAMPLE = ROOT / "examples" / "tax-invoices" / "hometax-2026-12.csv"
HEADER = "작성일자,승인번호,공급자사업자등록번호,상호,공급받는자사업자등록번호,상호,합계금액,공급가액,세액,품목명\n"

EXPENSE = """---
type: expense
id: {id}
title: "{merchant} · 지출"
date: {date}
owner: "{owner}"
status: {status}
created_by: human
reviewed_by: "{reviewed}"
amount: {amount}
merchant: "{merchant}"
{extra}payment_method: transfer
evidence: none
category: 지급수수료
match_state: unmatched
match_ref: ""
---

# {merchant} · 지출

## 용도

외주
"""


def xlsx(rows: list[list], others: dict[str, str] | None = None) -> bytes:
    """A minimal .xlsx, as Excel writes it: shared strings, numbers, a skipped row. `others`: {sheet name: its
    sheetData} after the first."""
    strings: list[str] = []

    def ref(col: int, row: int) -> str:
        return ("ABCDEFGHIJKLMNOPQRSTUVWXYZ"[col]) + str(row)

    body = []
    for r, values in enumerate(rows, start=1):
        if values is None:
            continue    # Excel leaves empty rows out of the file
        cells = []
        for c, v in enumerate(values):
            if v in (None, ""):
                continue
            if isinstance(v, (int, float)):
                cells.append(f'<c r="{ref(c, r)}"><v>{v}</v></c>')
            else:
                strings.append(str(v))
                cells.append(f'<c r="{ref(c, r)}" t="s"><v>{len(strings) - 1}</v></c>')
        body.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    sheet = f'<?xml version="1.0"?><worksheet {ns}><sheetData>{"".join(body)}</sheetData></worksheet>'
    shared = (f'<?xml version="1.0"?><sst {ns}>'
              + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
    workbook = (f'<?xml version="1.0"?><workbook {ns} xmlns:r="http://schemas.openxmlformats.org/officeDocument/'
                '2006/relationships"><sheets><sheet name="목록" sheetId="1" r:id="rId1"/>'
                + "".join(f'<sheet name="{n}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(others or {}, 2))
                + "</sheets></workbook>")
    rels = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>'
            + "".join(f'<Relationship Id="rId{i}" Type="worksheet" Target="worksheets/sheet{i}.xml"/>'
                      for i, _ in enumerate(others or {}, 2)) + "</Relationships>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", rels)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        z.writestr("xl/sharedStrings.xml", shared)
        for i, data in enumerate((others or {}).values(), 2):
            z.writestr(f"xl/worksheets/sheet{i}.xml", f"<worksheet {ns}><sheetData>{data}</sheetData></worksheet>")
    return out.getvalue()


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def file(self, name: str, data: bytes) -> Path:
        p = self.dir / name
        p.write_bytes(data)
        return p

    def test_example_export(self):
        rows = tax_invoices.read_tax_file(EXAMPLE, NAMES)
        self.assertEqual([r.row for r in rows], [5, 6, 7, 8, 9])   # title rows and the header are not invoices
        first = rows[0]
        # 상호 appears twice (supplier, then us): the first one is the supplier
        self.assertEqual((first.supplier, first.supplier_biz_no, first.amount, first.supply, first.vat),
                         ("주식회사 생각공구", "123-45-67891", 120000, 109091, 10909))
        self.assertEqual((first.invoice_no, first.item, first.receipt_type),
                         ("20261203-42000031-0a1b2c3d", "AI 업무 도구 팀 플랜 (12월)", "영수"))
        self.assertEqual(rows[-1].amount, -25000)

    def test_cp949_tabs_and_plain_numbers(self):
        text = ("매입 세금계산서\n" + HEADER.replace(",", "\t")
                + "20261210\t20261210-43000045-9f8e7d6c\t1234567892\t온새미디자인\t1234567800\t예시랩\t"
                  "1,650,000\t1500000\t150000\t디자인\n")
        rows = tax_invoices.read_tax_file(self.file("list.csv", text.encode("cp949")), NAMES)
        self.assertEqual((rows[0].date.isoformat(), rows[0].supplier_biz_no, rows[0].amount),
                         ("2026-12-10", "123-45-67892", 1650000))

    def test_xlsx_without_any_dependency(self):
        data = xlsx([["매입 전자(세금)계산서 목록"], None,
                     HEADER.strip().split(","),
                     [46359, "20261203-42000031-0a1b2c3d", "123-45-67891", "주식회사 생각공구", "123-45-67800",
                      "주식회사 예시랩", 120000, 109091, 10909, "AI 업무 도구"],
                     ["2026-12-08", "20261208-41000012-77c0d1e3", "123-45-67890", "하늘전자", "", "", 89000.0, "", "",
                      "모니터 암"]])
        rows = tax_invoices.read_tax_file(self.file("list.xlsx", data), NAMES)
        self.assertEqual([(r.row, r.date.isoformat(), r.amount, r.supplier) for r in rows],
                         [(4, "2026-12-03", 120000, "주식회사 생각공구"), (5, "2026-12-08", 89000, "하늘전자")])
        self.assertIsNone(rows[1].vat)

    def test_what_is_not_a_tax_invoice_list(self):
        card = ROOT / "examples" / "cards" / "card-2026-12.csv"
        with self.assertRaises(tax_invoices.NotATaxList):
            tax_invoices.read_tax_file(card, NAMES)
        with self.assertRaises(tax_invoices.NotATaxList):
            tax_invoices.read_tax_file(self.file("list.xlsx", b"not a zip"), NAMES)
        with self.assertRaises(tax_invoices.NotATaxList):
            tax_invoices.read_tax_file(self.file("list.xls", b"\xd0\xcf\x11\xe0"), NAMES)
        sales = "매출 전자세금계산서 목록\n" + HEADER + "2026-12-01,20261201-1-1,1234567800,예시랩,,,10000,,,x\n"
        with self.assertRaisesRegex(tax_invoices.TaxFileError, "매입"):
            tax_invoices.read_tax_file(self.file("sales.csv", sales.encode()), NAMES)

    def test_column_names_come_from_the_config(self):
        (self.dir / "aljal.toml").write_text('[tax_invoice_csv]\ndate = "발행일"\n', encoding="utf-8")
        cfg = config.load(start=self.dir)
        self.assertEqual(cfg["tax_invoice_csv"]["date"], ["발행일"])
        self.assertEqual(cfg["tax_invoice_csv"]["amount"], ["합계금액"])     # the rest keep their defaults
        (self.dir / "aljal.toml").write_text("[tax_invoice_csv]\ndate = [1]\n", encoding="utf-8")
        with self.assertRaisesRegex(config.ConfigError, "tax_invoice_csv.date"):
            config.load(start=self.dir)


class XlsxLimitTests(unittest.TestCase):
    """A small .xlsx may unpack to gigabytes, or claim a cell far away: refused or skipped, not filled in."""

    def read(self, sheet: str):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/'
                                                   f'spreadsheetml/2006/main"><sheetData>{sheet}</sheetData></worksheet>')
        return tax_invoices.read_xlsx(out.getvalue())

    def test_a_row_number_far_away(self):
        with self.assertRaises(tax_invoices.TaxFileError):
            self.read('<row r="3000000"><c r="A3000000"><v>1</v></c></row>')

    def test_a_column_far_away(self):
        rows = self.read('<row r="1"><c r="A1"><v>1</v></c><c r="ZZZZ1"><v>2</v></c></row>')
        self.assertEqual(rows, [["1"]])

    def test_a_part_that_unpacks_too_large(self):
        with mock.patch.object(tax_invoices, "MAX_XML_BYTES", 1000), self.assertRaises(tax_invoices.TaxFileError):
            self.read(" " * 2000)


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        shutil.copytree(ROOT / "examples" / "records", self.records)

    def expense(self, id_, merchant, amount, *, date="2026-12-10", owner="@jun", status="needs_info", extra=""):
        path = self.records / "expenses" / f"{id_}.md"
        path.write_text(EXPENSE.format(id=id_, merchant=merchant, amount=amount, date=date, owner=owner,
                                       status=status, reviewed=owner if status == "recorded" else "", extra=extra),
                        encoding="utf-8")

    def run_cli(self, *args) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = tax_invoices.main([*args, "--root", str(self.records), "--config", str(ROOT / "aljal.toml")])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def result(self) -> dict:
        code, out, err = self.run_cli(str(EXAMPLE), "--json")
        self.assertEqual(code, 0, err)
        return {r["row"]: r for r in json.loads(out)["rows"]}

    def test_example_rows(self):
        rows = self.result()
        self.assertEqual({k: r["state"] for k, r in rows.items()},
                         {5: "new", 6: "recorded", 7: "new", 8: "new", 9: "correction"})
        self.assertEqual(rows[6]["expense"], "EXP-20261205-01")          # its invoice_no is recorded
        self.assertEqual(rows[7]["past_owner"], {"value": "@jun", "owners": {"@jun": 1}})   # 하늘전자 by business no.
        self.assertIsNone(rows[8]["past_owner"])

    def test_link_only_one_expense_of_the_same_supplier(self):
        # the design studio's invoice, already recorded from a transfer without the number
        self.expense("EXP-20261211-02", "온새미 디자인", 1650000, date="2026-12-11")
        rows = self.result()
        self.assertEqual((rows[8]["state"], rows[8]["expense"]), ("link", "EXP-20261211-02"))
        # a second expense like it: a person has to choose
        self.expense("EXP-20261212-01", "온새미디자인", 1650000, date="2026-12-12")
        rows = self.result()
        self.assertEqual((rows[8]["state"], rows[8]["candidates"]), ("candidate", ["EXP-20261211-02", "EXP-20261212-01"]))

    def test_same_amount_close_by_from_another_name_is_only_a_candidate(self):
        self.expense("EXP-20261203-02", "생각도구 결제", 120000, date="2026-12-04")
        rows = self.result()
        self.assertEqual((rows[5]["state"], rows[5]["candidates"]), ("candidate", ["EXP-20261203-02"]))

    def test_a_business_number_that_differs_is_another_supplier(self):
        self.expense("EXP-20261211-02", "온새미디자인", 1650000, date="2026-12-20",
                     extra='merchant_biz_no: "999-99-99999"\n')
        self.assertEqual(self.result()[8]["state"], "new")

    def test_a_monthly_fee_goes_to_its_own_month(self):
        nov = self.monthly("2026-11-05")
        for rows, want in ((["2026-12-05", "2026-11-05"], ["new", "link"]),   # Hometax lists the newest first
                           (["2026-12-05"], ["candidate"])):                  # December alone: a person says
            with self.subTest(rows=rows):
                got = tax_invoices.classify([self.row(i, d) for i, d in enumerate(rows)], [nov], [])
                self.assertEqual([r["state"] for r in got], want)

    @staticmethod
    def monthly(date: str) -> dict:
        return {"id": "EXP-20261105-01", "date": date, "amount": 330000, "merchant": "클린오피스"}

    @staticmethod
    def row(n: int, date: str) -> tax_invoices.TaxRow:
        return tax_invoices.TaxRow(row=n, date=tax_invoices.dt.date.fromisoformat(date), invoice_no=f"INV-{n}",
                                   supplier="클린오피스", amount=330000)

    A, B, C = "20261203-10000000-aaaaaaa1", "20261210-10000000-aaaaaaa2", "20261210-10000000-aaaaaaa3"

    def read(self, *rows) -> dict:
        path = self.dir / "list.csv"
        path.write_text("작성일자,승인번호,상호,합계금액\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
        code, out, err = self.run_cli(str(path), "--json")
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_a_cancelled_invoice_is_not_spending(self):
        rows = self.read(f"2026-12-03,{self.A},부품상사,1100000", f"2026-12-03,{self.B},부품상사,-1100000",
                         f"2026-12-03,{self.C},부품상사,990000")["rows"]
        self.assertEqual([r["state"] for r in rows], ["cancelled", "cancelled", "new"])
        self.assertEqual([r.get("rows") for r in rows], [[3], [2], None])

    def test_a_correction_that_is_not_surely_one_invoice_names_the_rows(self):
        cases = {
            "price cut": ([f"2026-12-03,{self.A},부품상사,1100000", f"2026-12-10,{self.B},부품상사,-110000"], 1, []),
            "two alike": ([f"2026-12-03,{self.A},부품상사,1100000", f"2026-12-03,{self.B},부품상사,-1100000",
                           f"2026-12-03,{self.C},부품상사,1100000"], 1, [2, 4]),
            "before it": ([f"2026-12-10,{self.C},부품상사,1100000", f"2026-12-03,{self.A},부품상사,-1100000"], 1, []),
            "another supplier": ([f"2026-12-03,{self.A},다른상사,1100000", f"2026-12-10,{self.B},부품상사,-1100000"], 1, []),
        }
        for name, (rows, at, found) in cases.items():
            with self.subTest(name):
                got = self.read(*rows)["rows"]
                self.assertEqual((got[at]["state"], got[at]["rows"], got[at]["expenses"]), ("correction", found, []))
                self.assertEqual([r["state"] for i, r in enumerate(got) if i != at], ["new"] * (len(got) - 1))

    def test_a_correction_names_the_recorded_expense(self):
        for extra in (f'invoice_no: "{self.A}"\n', ""):    # also one recorded without the number
            with self.subTest(extra=extra):
                self.expense("EXP-20261203-07", "부품상사", 1100000, date="2026-12-03", extra=extra)
                row = self.read(f"2026-12-10,{self.B},부품상사,-1100000")["rows"][0]
                self.assertEqual((row["state"], row["expenses"]), ("correction", ["EXP-20261203-07"]))
                both = self.read(f"2026-12-03,{self.A},부품상사,1100000", f"2026-12-10,{self.B},부품상사,-1100000")["rows"]
                self.assertEqual([r["state"] for r in both], ["recorded" if extra else "link", "correction"])

    def test_rows_that_cannot_be_read_are_reported(self):
        got = self.read(f"12/03,{self.A},부품상사,1100000", f"2026-12-03,{self.B},부품상사,△1100000",
                        f"2026-12-03,{self.C},부품상사,1100.50", "2026-12-04,,부품상사,5000", "합계,,,3300000", ",,,")
        self.assertEqual(got["rows"], [])
        self.assertEqual([(r["row"], r["amount"], r["why"]) for r in got["unread"]],
                         [(2, "1100000", "date"), (3, "△1100000", "amount"), (4, "1100.50", "amount"),
                          (5, "5000", "invoice_no")])

    def test_an_approval_number_excel_rounded_is_unread(self):
        got = self.read("2026-12-10,2.02612E+23,부품상사,11000", "2026-12-17,2.02612E+23,부품상사,22000")
        self.assertEqual((got["rows"], [(r["row"], r["why"]) for r in got["unread"]]),
                         ([], [(2, "invoice_no_rounded"), (3, "invoice_no_rounded")]))

    def test_sheets_that_were_not_read_are_named(self):
        head = ["작성일자", "승인번호", "공급자사업자등록번호", "상호", "합계금액"]
        data = xlsx([head, ["2026-11-30", "20261130-10000000-00000001", "123-45-67890", "부품상사", 11000]],
                    {"12월": '<row r="1"><c r="A1"><v>5</v></c></row>', "빈 시트": '<row r="1"><c r="A1" s="1"/></row>'})
        path = self.dir / "list.xlsx"
        path.write_bytes(data)
        code, out, _ = self.run_cli(str(path), "--json")
        self.assertEqual((code, len(json.loads(out)["rows"]), json.loads(out)["other_sheets"]), (0, 1, ["12월"]))
        self.assertIn("읽지 않은 시트: 12월", self.run_cli(str(path))[1])

    def test_text_output_and_exit_codes(self):
        code, out, _ = self.run_cli(str(EXAMPLE))
        self.assertEqual(code, 0)
        self.assertIn("6행 2026-12-05 하늘전자 3,780,000원 20261205-41000012-5d8e2a71: 이미 기록됨 EXP-20261205-01", out)
        self.assertIn("(지난 기록: @jun)", out)
        code, _, err = self.run_cli(str(ROOT / "examples" / "cards" / "card-2026-12.csv"))
        self.assertEqual(code, tax_invoices.NOT_A_LIST)
        self.assertIn("no header row", err)


class InvoiceDuplicateTests(unittest.TestCase):
    def test_invoice_key(self):
        nts = {"invoice_no": "20261205-41000012-5d8e2a71", "merchant": "하늘전자"}
        # a 국세청 approval number is the same document whoever wrote the merchant, with or without hyphens
        self.assertEqual(validate.invoice_key(nts),
                         validate.invoice_key({"invoice_no": "20261205410000125D8E2A71", "merchant": "하늘전자 용산점"}))
        a = {"invoice_no": "INV-0001", "merchant": "Notion Labs, Inc."}
        self.assertEqual(validate.invoice_key(a), validate.invoice_key({"invoice_no": "inv0001", "merchant": "notion labs inc"}))
        self.assertNotEqual(validate.invoice_key(a), validate.invoice_key({"invoice_no": "INV-0001", "merchant": "Sentry"}))


if __name__ == "__main__":
    unittest.main()
