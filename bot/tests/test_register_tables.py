"""The `## 목록` table of a register (INV-PEOPLE, INV-SAAS) as its three readers see it:
people.parse_people, invoices.services and transcripts.vocabulary read the same rows of an awkward file."""
import unittest

from bot import invoices, transcripts
from bot.people import parse_people
from bot.store import table_rows
from bot.tests import fakes

# a table before the heading, prose before the header, an aligned separator, a blank line inside the table,
# a short row, prose that ends the table, and rows after it and under the next heading
AWKWARD = """# 제목

| {first} | 이름 |
|---|---|
| {before} | 앞 |

## 목록

표를 설명하는 한 줄.

| {first} | 이름 | {last} |
|:---|---:|:-:|
| {a} | 가 | {a_last} |

| {b} | 나 |
여기서 표가 끝난다.
| {after} | 다 | x |

## 다른 절

| {first} | 이름 | {last} |
|---|---|---|
| {other} | 라 | x |
"""
PEOPLE = AWKWARD.format(first="핸들", last="상태", before="@before", a="@a", a_last="재직", b="@b", after="@after",
                        other="@other")
SAAS = AWKWARD.format(first="서비스", last="관리자", before="앞 서비스", a="위키온", a_last="@seoyeon, @jun",
                      b="회계 서비스", after="뒤 서비스", other="다른 서비스")


class RegisterTable(unittest.TestCase):
    def test_rows(self):
        self.assertEqual(table_rows(PEOPLE), [{"핸들": "@a", "이름": "가", "상태": "재직"},
                                              {"핸들": "@b", "이름": "나"}])
        self.assertEqual(table_rows(PEOPLE, "## 다른 절"), [{"핸들": "@other", "이름": "라", "상태": "x"}])
        self.assertEqual(table_rows(PEOPLE, "## 없는 절"), [])
        self.assertEqual(table_rows("## 목록\n\n표가 없다.\n"), [])

    def test_people(self):
        people = parse_people(PEOPLE)
        self.assertEqual([(p.handle, p.name, p.status) for p in people], [("@a", "가", "재직"), ("@b", "나", "")])
        self.assertEqual(parse_people("# 구성원\n\n| 핸들 |\n|---|\n| @a |\n"), [])      # no `## 목록`

    def test_services_and_vocabulary(self):
        root = fakes._tempdir("aljal-register-")
        (root / invoices.SAAS_PATH).parent.mkdir(parents=True)
        (root / invoices.SAAS_PATH).write_text(SAAS, encoding="utf-8")
        self.assertEqual([(s.name, s.admins) for s in invoices.services(root)],
                         [("위키온", ("@seoyeon", "@jun")), ("회계 서비스", ())])
        self.assertEqual(transcripts.vocabulary(root), ["위키온", "회계 서비스"])


if __name__ == "__main__":
    unittest.main()
