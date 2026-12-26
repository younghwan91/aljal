import datetime as dt
import json
import unittest
from types import SimpleNamespace

from bot import cards, discord_adapter, task_followups, thread_tasks, triage
from bot.agent import PendingQuestions, RunContext, Toolbox
from bot.expense_chase import ExpenseChase
from bot.people import People
from bot.store import RecordStore
from bot.teams import render as teams
from bot.tests import fakes
from bot.tests.test_actions import APPROVAL, EXPENSE, TASK


class TableLinesTests(unittest.TestCase):
    def test_item_amounts_are_written_as_won(self):
        body = "| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n| 모니터 | 2 | 320000 | 640000 |\n| 배송비 | 1 | 3,000 | 3,000 |"
        self.assertEqual(cards.table_lines(body), ["• 모니터 × 2 = 640,000원", "• 배송비 × 1 = 3,000원"])

    def test_text_amount_is_kept_as_written(self):
        self.assertEqual(cards.table_lines("| 설치 | 1 | 별도 | 견적 후 |"), ["• 설치 × 1 = 견적 후"])


class DisguisedLinkTests(unittest.TestCase):
    """Text from a receipt, a mail or a transcript must not show one name and open another address."""

    def test_record_text_is_no_link_with_another_name(self):
        for evil in ("[홈택스](https://evil.example)", "[홈택스]`(https://evil.example)`"):
            item = {"title": evil, "detail": evil, "quote": evil, "owner": "@jun", "due": "2026-12-11", "due_text": evil}
            body = "".join(f"## {name}\n\n{evil}\n\n" for name in ("용도", "목적", "할 일", "배경"))
            shown = {
                "expense": cards.expense_card({**EXPENSE, "merchant": evil, "counterparty": evil}, body),
                "chase": cards.chase_card({**EXPENSE, "merchant": evil}, body),
                "approval": cards.approval_card({**APPROVAL, "title": evil, "vendor": evil}, body),
                "task": cards.task_card({**TASK, "title": evil, "quote": evil}, body),
                "requester": task_followups.requester_card({**TASK, "title": evil}, body, dt.date(2026, 12, 14)),
                "decision": cards.decision_card({"id": "DEC-0001", "title": evil}, body),
                "triage": triage.triage_card({"id": "MTG-20261207-01", "title": evil},
                                             [triage.Item("MTG-20261207-01", 1, evil, quote=evil)],
                                             dt.date(2026, 12, 8), ["@jun"]),
                "thread": thread_tasks.preview_card({"id": 1, "asker": "@jun", "state": "open", "items": [item]},
                                                    dt.date(2026, 12, 8), People(fakes.make_repo(with_git=False))),
            }
            for name, card in shown.items():
                drawn = {"discord": discord_adapter.render(card), "teams": teams.card_content(card)}
                for platform, data in drawn.items():
                    with self.subTest(name, platform=platform, evil=evil):
                        text = json.dumps(data, ensure_ascii=False)
                        self.assertIn("홈택스", text)
                        self.assertNotRegex(text, r"\]\(")

    def test_a_reply_about_a_receipt_is_no_link_either(self):
        evil = "[홈택스](https://evil.example)"
        from bot.config import Settings, load_app_config
        from bot.main import Secretary
        root = fakes.make_repo(with_git=False)
        for x in (fakes.expense_answer(merchant=evil), fakes.expense_answer(is_expense=False, reason=evil)):
            with self.subTest(is_expense=x["is_expense"]):
                store, people = RecordStore(root), People(root)
                sec = SimpleNamespace(l1=fakes.FakeL1(Settings("", "", root), {"receipt": x}), people=people, store=store,
                                      config=lambda: load_app_config(root))
                ctx = RunContext("receipt", "@jun", "U0JUN", "D1", None, dt.date(2026, 12, 7))
                sec.toolbox = lambda c: Toolbox(store, people, sec.config(), c)
                text = Secretary.l1_expense(sec, ctx, "", lambda x: "@jun", "").text
                self.assertIn("[홈택스] (https://evil.example)", text)
        said = []
        chase = SimpleNamespace(messenger=fakes.FakeSlack(), sec=SimpleNamespace(
            questions=PendingQuestions(), settings=Settings("", "", root, ask_timeout=0.01), say=lambda r, t: said.append(t)))
        chase.messenger.mention = lambda user: user
        ExpenseChase._ask(chase, SimpleNamespace(channel="D1", thread=None, user="U0JUN"), f"`a.pdf` ({evil})은 누구의 지출인가요?")
        said.append(ExpenseChase._summary(chase, "cards/a.csv", {"changes": [], "unread": [
            {"ref": "cards/a.csv#2", "date": "2026-12-05", "merchant": evil, "amount": "3 USD"}]}, 1, {}, 0, [], [], []))
        self.assertEqual([t.count("[홈택스] (https://evil.example)") for t in said], [1, 1])

    def test_links_the_bot_writes_stay(self):
        line = "출처: [공지](https://example.com)"
        card = cards.report_card({"id": "PRJ-0001", "title": "x", "status": "review"}, "", [line])
        self.assertIn(line, discord_adapter.render(card)["description"])


class DecisionCardTests(unittest.TestCase):
    def test_the_line_to_write_by_hand_is_one_validate_can_read(self):
        """A bare @hana is no YAML: the decision would drop out of every search and brief."""
        text = "\n".join(cards.decision_card({"id": "DEC-0001", "title": "가격"}).lines)
        self.assertIn('`reviewed_by: "@핸들"`', text)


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
