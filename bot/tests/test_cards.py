import unittest

from bot import cards


class TableLinesTests(unittest.TestCase):
    def test_item_amounts_are_written_as_won(self):
        body = "| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n| 모니터 | 2 | 320000 | 640000 |\n| 배송비 | 1 | 3,000 | 3,000 |"
        self.assertEqual(cards.table_lines(body), ["• 모니터 × 2 = 640,000원", "• 배송비 × 1 = 3,000원"])

    def test_text_amount_is_kept_as_written(self):
        self.assertEqual(cards.table_lines("| 설치 | 1 | 별도 | 견적 후 |"), ["• 설치 × 1 = 견적 후"])


class ExpenseCardTests(unittest.TestCase):
    DOC = {"id": "EXP-20261207-01", "merchant": "한우명가", "amount": 640000, "category": "회의비"}

    def test_missing_fields_rule_warnings_and_late_approval_show_together(self):
        card = cards.expense_card(self.DOC, warnings=["1인당 한도 초과"], missing=["함께한 사람"],
                                  late_approval="@minji")
        labels = [b.label for b in card.buttons]
        self.assertNotIn("맞아요", labels)   # cannot confirm while a required field is missing
        self.assertIn("고칠게요", labels)
        self.assertIn("사후 품의 올리기", labels)
        text = "\n".join(card.lines)
        self.assertIn("확정하려면 필요: 함께한 사람", text)
        self.assertIn("1인당 한도 초과", text)
        self.assertIn("사후 품의", text)

    def test_closed_card_has_no_buttons(self):
        self.assertEqual(cards.expense_card(self.DOC, buttons=False, late_approval="@minji").buttons, ())


if __name__ == "__main__":
    unittest.main()
