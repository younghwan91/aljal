import unittest

from bot import cards


class TableLinesTests(unittest.TestCase):
    def test_item_amounts_are_written_as_won(self):
        body = "| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n| 모니터 | 2 | 320000 | 640000 |\n| 배송비 | 1 | 3,000 | 3,000 |"
        self.assertEqual(cards.table_lines(body), ["• 모니터 × 2 = 640,000원", "• 배송비 × 1 = 3,000원"])

    def test_text_amount_is_kept_as_written(self):
        self.assertEqual(cards.table_lines("| 설치 | 1 | 별도 | 견적 후 |"), ["• 설치 × 1 = 견적 후"])


if __name__ == "__main__":
    unittest.main()
